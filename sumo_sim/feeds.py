"""
sumo_sim.feeds - every ATCS feed of the Vissim worker, simulated in SUMO, answered in the same message format.

  periodic          simulation-data, one per junction (5-minute data)  -> junction-performance + corridor-performance
  scenario          simulation_scenario message                       -> scenario-simulation (+ simulation-ack per junction)
  forecast          simulation-forecast, one per junction              -> forecast-simulation, one per corridor
  forecast_request  backend forecast-request + the latest forecasts    -> forecast-response
  request           vissim-simulation-request (direct, tests)          -> vissim-simulation-result

Reading the ATCS messages (junction matching, payload loading, network resolution, scenario settings, forecast slot
selection and conversion) reuses the Vissim worker's own functions read-only (vissim_queue_worker.py), so both
engines accept exactly the same input. The scenario's signal plan, demand scaling, turning ratios and target speeds,
and the forecast flow demand, are applied by the SUMO model (network.py, demand.py).
"""

import os
import copy

from .common import BASE_DIR, load_json

FEEDS = ("periodic", "scenario", "forecast", "forecast_request", "request")
RESULT_QUEUE = {"scenario": "simulation_scenario_response", "forecast": "forecast-response",
                "forecast_request": "forecast-response", "request": "vissim_simulation_response"}


def _worker():
    import sys
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)
    import vissim_queue_worker as W          # read-only: input handling shared with the Vissim worker
    return W


class FeedError(Exception):
    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


def normalise_scenario(sc):
    """As vissim_scenario_runner.load_scenario: an ATCS common_cycle_time_s / junction_strategies[].offset_s switch the
    scenario to plan mode."""
    plan = sc.setdefault("signal_plan", {})
    if "common_cycle_time_s" in sc and "common_cycle_time_s" not in plan:
        plan["common_cycle_time_s"] = sc["common_cycle_time_s"]
    for st in sc.get("junction_strategies") or []:
        n = st.get("name") or st.get("junction")
        if n and "offset_s" in st:
            plan.setdefault("offsets_s", {}).setdefault(n, st["offset_s"])
    if "mode" not in plan:
        plan["mode"] = "plan" if (plan.get("common_cycle_time_s") or plan.get("offsets_s") or plan.get("green_splits_s")) else "replay"
    return sc


def prepare(feed, raw=None, files=None, forecasts=None, request_id=None):
    """ATCS input of one feed -> {payloads [simulation-data], scenario, demand_mode, network, warnings, raw}.
    raw: the request / scenario / forecast-request message; files: simulation-data or simulation-forecast files;
    forecasts: the latest simulation-forecast message of each junction (forecast_request)."""
    W = _worker()
    known = list((load_json(os.path.join(BASE_DIR, W.CFG.get("junction_info", "junction_info.json"))).get("junctions") or {}))
    warnings = []
    try:
        if feed == "forecast":
            msgs = [load_json(f) if isinstance(f, str) else f for f in (files or [])]
            items = {}
            for m in msgs:
                n = W.canonical_junction(m, known)
                if not n:
                    raise FeedError("input", f"unknown junction '{m.get('junction') or m.get('junction_id')}'")
                items[n] = {"_forecast_message": m}
            payloads, w = W.settle_forecast_batch(items)
            warnings += w
            if not payloads:
                raise FeedError("input", "; ".join(warnings) or "no forecast with vehicles")
            net = W.resolve_network({"network": list(payloads)}, known, list(payloads))
            return {"payloads": [dict(payloads[n], junction=n) for n in net["junctions"]], "scenario": {},
                    "demand_mode": _mode(W, feed, {}), "network": net, "warnings": warnings, "raw": None}
        if feed == "forecast_request":
            net, target, interval, w = W.forecast_request_target(raw)
            warnings += w
            kept = {}
            for f in forecasts or []:
                m = load_json(f) if isinstance(f, str) else f
                m = m.get("message", m) if isinstance(m, dict) else m
                n = W.canonical_junction(m, known)
                if n:
                    kept[n] = m
            items, missing = [], [n for n in net["junctions"] if n not in kept]
            if missing:
                raise FeedError("input", f"no simulation-forecast received yet from {', '.join(missing)} "
                                         f"(corridor '{net['name']}' needs the forecast of each of its junctions)")
            for n in net["junctions"]:
                p, w = W.forecast_to_payload(kept[n], n, target)
                fc = p["forecast"]
                if interval and fc.get("slot_s") and abs(fc["slot_s"] - interval) > 1:
                    w.append(f"{n}: the forecast slot is {fc['slot_s']:.0f} s, not the {interval:.0f} s interval asked for")
                warnings += w
                items.append(dict(p, junction=n))
            return {"payloads": items, "scenario": {}, "demand_mode": _mode(W, feed, {}), "network": net,
                    "warnings": warnings, "raw": raw}
        # periodic / scenario / request
        if raw is None:
            raw = {"junctions": [load_json(f) for f in files or []]}
        req = W.normalise(raw)
        warnings += [w for w in (req.get("warnings") or []) if isinstance(w, str)]
        items = req.get("junctions")
        if not isinstance(items, list) or not items:
            raise FeedError("input", "no traffic data: 'junctions' must hold the ATCS simulation-data payload of every "
                                     "junction to simulate")
        payloads, item_of = {}, {}
        for it in items:
            it = {"junction": it} if isinstance(it, str) else it
            name = W.canonical_junction(it, known)
            if not name:
                raise FeedError("input", f"unknown junction '{it.get('junction') or it.get('junction_id')}' "
                                         f"(known: {', '.join(known)})")
            given = str(it.get("junction") or it.get("junction_name") or it.get("name") or "")
            if given and " ".join(given.lower().split()) != name.lower():
                warnings.append(f"junction '{given}' taken as {name} (by its ATCS junction id)")
            if name in payloads:
                raise FeedError("input", f"{name}: traffic data given twice")
            item_of[name] = it
            try:
                payloads[name], _ = W.load_payload(it, name)
            except W.RequestError as e:
                if feed != "periodic":
                    raise
                warnings.append(f"{e} - simulated without it")
        if not payloads:
            raise FeedError("input", "no junction data could be read")
        net = W.resolve_network(req, known, list(payloads))
        missing = [n for n in net["junctions"] if n not in payloads]
        if missing and feed == "scenario" and set(payloads) <= set(net["junctions"]):
            warnings.append(f"the scenario has no traffic data for {', '.join(missing)} of network "
                            f"'{net['name']}': simulated without " + ("it" if len(missing) == 1 else "them"))
            net = W.resolve_network({"network": [n for n in net["junctions"] if n in payloads]}, known, list(payloads))
            missing = []
        if missing:
            raise FeedError("input", f"no traffic data for {', '.join(missing)} (network '{net['id']}' needs the "
                                     f"simulation-data of each of its junctions)")
        extra = [n for n in payloads if n not in net["junctions"]]
        if extra:
            warnings.append(f"traffic data of {', '.join(extra)} not used: not in network '{net['id']}'")
        scenario = dict(req.get("scenario") or {}) if isinstance(req.get("scenario"), dict) else {}
        for k in ("signal_plan", "demand", "simulation", "common_cycle_time_s", "junction_strategies", "scenario_name",
                  "from_time", "to_time", "demand_source", "corridor_id", "target_speed_kmh"):
            if k in req and k not in scenario:
                scenario[k] = copy.deepcopy(req[k])
        if feed in ("scenario", "request"):
            W.junction_settings(scenario, {n: item_of[n] for n in net["junctions"] if n in item_of})
        normalise_scenario(scenario)
        out = []
        for n in net["junctions"]:
            p = dict(payloads[n], junction=n)
            cid = p.get("junction_controller_id") or item_of[n].get("junction_controller_id")
            if cid:
                p["junction_controller_id"] = cid
            out.append(p)
        opts = req.get("options") if isinstance(req.get("options"), dict) else {}
        return {"payloads": out, "scenario": scenario, "demand_mode": _mode(W, feed, dict(opts, demand_mode=opts.get("demand_mode") or req.get("demand_mode"))),
                "network": net, "warnings": warnings, "raw": raw}
    except W.RequestError as e:
        raise FeedError(e.stage, str(e))


def _mode(W, feed, opts):
    by_feed = W.QW.get("demand_mode_by_feed") or {}
    m = str(opts.get("demand_mode") or by_feed.get(feed) or (by_feed.get("forecast") if feed == "forecast_request" else None)
            or W.QW.get("default_demand_mode", "continuous"))
    if m not in ("continuous", "exact", "flow"):
        raise FeedError("input", f"options.demand_mode '{m}' must be continuous, exact or flow")
    return m


def outputs(feed, msgs, prep):
    """[(kind, message)] of a completed run in the format of its feed (as vissim_queue_worker.Job.outputs)."""
    W = _worker()
    net = prep["network"]
    if feed == "periodic":
        j, c = msgs.periodic()
        return [("junction", m) for m in j] + [("corridor", m) for m in c]
    if feed == "scenario":
        raw = prep["raw"] if isinstance(prep["raw"], dict) else {}
        cid = raw.get("corridor_id") or W.atcs_corridor_id(net["id"])
        return [("ack", a) for a in msgs.scenario_acks(raw)] + [("result", msgs.scenario(raw, cid))]
    if feed == "forecast":
        return [("result", m) for m in msgs.forecast()]
    if feed == "forecast_request":
        want = W.atcs_corridor_id(net["id"])
        return [("result", msgs.forecast_response(prep["raw"], want, net["name"], list(net["junctions"])))]
    return [("result", msgs.direct(mode="request"))]


def failed(feed, stage, text, raw=None, request_id=None):
    """The failed message(s) of a run that could not be simulated, as the Vissim worker."""
    W = _worker()
    err, ts = {"stage": stage, "message": text}, W.now().isoformat(timespec="seconds")
    raw = raw if isinstance(raw, dict) else {}
    if feed == "periodic":
        items = [it for it in raw.get("junctions") or [] if isinstance(it, dict)] or [{}]
        return [("junction", {"type": "junction-performance", "status": "failed", "junction_id": it.get("junction_id"),
                              "simulation_id": it.get("simulation_id"), "junction": it.get("junction"),
                              "request_id": request_id, "timestamp": ts, "error": err, "warnings": []}) for it in items]
    if feed == "scenario":
        return [("result", {"type": "scenario-simulation", "status": "failed", "scenario_id": request_id,
                            **({"run_id": raw["run_id"]} if raw.get("run_id") else {}), "timestamp": ts,
                            "error": err, "warnings": []})]
    if feed == "forecast_request":
        return [("result", {"type": "forecast-response", "status": "failed", "forecast_id": raw.get("forecast_id"),
                            "request_id": request_id, "timestamp": ts, "corridor_id": raw.get("corridor_id"),
                            "corridor": raw.get("corridor"), "error": err, "warnings": []})]
    if feed == "forecast":
        return [("result", {"type": "forecast-simulation", "status": "failed", "request_id": request_id,
                            "timestamp": ts, "error": err, "warnings": []})]
    return [("result", {"type": "vissim-simulation-result", "mode": "request", "status": "failed",
                        "request_id": request_id, "timestamp": ts, "error": err, "warnings": []})]


def request_id_of(feed, raw, fallback):
    raw = raw if isinstance(raw, dict) else {}
    if feed == "scenario":
        return str(raw.get("scenario_id") or raw.get("request_id") or fallback)
    return str(raw.get("request_id") or raw.get("correlation_id") or raw.get("message_id") or fallback)
