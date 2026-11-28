"""
sumo_sim.run - one SUMO simulation of an ATCS feed, end to end, answered in the Vissim worker's message format.

    # 5-minute data (one simulation-data file per junction)
    python -m sumo_sim.run rafi.json lcs.json rajrani.json gpo.json ahinsa.json
    python -m sumo_sim.run --mode exact gpo.json rajrani.json

    # scenario (simulation_scenario message, or a section-4 scenario file with its junction payloads)
    python -m sumo_sim.run --feed scenario --request vissim_scenarios/rabbitmq_style_request.json

    # forecasts (one simulation-forecast message per junction)
    python -m sumo_sim.run --feed forecast forecast_gpo.json forecast_lcs.json

    # backend forecast-request, answered from the latest forecast of each junction
    python -m sumo_sim.run --feed forecast_request --request forecast_request.json --forecasts forecast_gpo.json forecast_lcs.json

    # direct request (vissim-simulation-request format)
    python -m sumo_sim.run --feed request --request my_request.json

Run folder sumo_sim/runs/<run_id>/:
  responses/<queue>/*.json                    every message the run answers with, one file each, per result queue
  results.json                                every junction and corridor in one message (direct-request format)
  viewer.html                                 self-contained map replay with KPIs
  net.net.xml, routes.rou.xml, tls.add.xml   the SUMO model (sumo-gui -n net.net.xml -r routes.rou.xml -a tls.add.xml)
"""

import os
import sys
import time
import argparse
import datetime

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "sumo_sim"

from .common import load_config, base_path, save_json, load_json, BASE_DIR, sumo_binary, slug   # noqa: E402
from .network import Network                                                  # noqa: E402
from .demand import Demand, load_messages, resolve_junction                   # noqa: E402
from .simulate import Recorder                                                # noqa: E402
from .kpis import KPI, Messages, data_warnings                                # noqa: E402
from . import viewer, feeds                                                   # noqa: E402

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

QUEUE_DIR = {"junction": "junction_performance_queue", "corridor": "corridor_performance_queue"}


def sumo_version():
    import subprocess
    try:
        out = subprocess.run([sumo_binary("sumo"), "--version"], capture_output=True, text=True).stdout
        return out.splitlines()[0].replace("Eclipse SUMO sumo Version", "Eclipse SUMO").replace("Eclipse SUMO sumo", "Eclipse SUMO").strip()
    except Exception:
        return "Eclipse SUMO"


def run(messages, cfg=None, run_id=None, mode=None, gui=False, out_root=None, log=print, request_id=None,
        scenario=None, feed="periodic", prep=None):
    """Simulates the simulation-data payloads `messages` (one per junction) and writes the run folder.
    scenario: the scenario settings (signal_plan, demand, simulation, target_speed_kmh); feed / prep: the ATCS feed
    and its prepared input (feeds.prepare), which decide the result messages."""
    cfg = cfg or load_config()
    scenario = scenario or {}
    if mode:
        cfg["demand"]["mode"] = mode
    t_start = time.time()
    run_id = run_id or f"sumo_{feed}_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = os.path.join(base_path(out_root or cfg.get("output_root", "sumo_runs")), run_id)
    os.makedirs(folder, exist_ok=True)

    from .common import load_junction_info
    names = list(load_junction_info(cfg)["junctions"])
    present = []
    for m in messages:
        n = resolve_junction(m, names, cfg.get("atcs_junction_ids", {}))
        if n not in present:
            present.append(n)
    log(f"[{run_id}] {feed}: junctions {', '.join(present)}")

    net = Network(cfg, present)
    probe = Demand.__new__(Demand)
    probe.scenario = scenario
    speeds = net.apply_target_speeds(lambda n: Demand.target_kmh(probe, n))
    net.write(folder)
    log(f"[{run_id}] network: {len(net.edges)} edges, {len(net.links)} roads between junctions"
        + (f"; target speeds {speeds}" if speeds else ""))

    dem = Demand(cfg, net, messages, scenario)
    dem.signal_plans()
    tls = dem.write_signals(os.path.join(folder, "tls.add.xml"))
    dem.build_vehicles()
    routes = dem.write_routes(os.path.join(folder, "routes.rou.xml"))
    save_json(os.path.join(folder, "demand.json"), dict(dem.summary(), scenario=scenario, notes=dem.notes,
                                                       plan=getattr(dem, "plan_info", None)))
    log(f"[{run_id}] demand ({dem.mode}, signals {dem.plan_mode}): {len(dem.vehicles)} vehicles, simulated {dem.end:.0f} s")
    for note in dem.notes:
        log(f"[{run_id}]   {note}")

    rec = Recorder(cfg, net, dem)
    rec.run(folder, net.net_file, routes, tls, gui=gui)
    log(f"[{run_id}] SUMO done: {len(rec.trips)} vehicles inserted, {rec.teleports} teleports")

    kpis = KPI(cfg, net, dem, rec).compute()
    warnings = list((prep or {}).get("warnings") or [])
    warnings += [w for w in data_warnings(dem) if w not in warnings]
    msgs = Messages(cfg, net, dem, kpis, request_id or run_id, warnings)
    direct = msgs.direct()
    save_json(os.path.join(folder, "results.json"), direct)
    out = feeds.outputs(feed, msgs, prep or {"network": {"id": "custom", "name": "", "junctions": present}, "raw": None})
    files = write_responses(folder, feed, out)
    info = {"run_id": run_id, "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "engine": sumo_version(), "demand_mode": dem.mode, "runtime_s": round(time.time() - t_start, 1)}
    page = viewer.build(os.path.join(folder, "viewer.html"), info, net, dem, rec, direct, cfg)
    log(f"[{run_id}] {len(files)} response message(s), results.json and viewer.html in {folder} ({info['runtime_s']} s)")
    return {"folder": folder, "results": direct, "messages": out, "files": files, "viewer": page}


def write_responses(folder, feed, out):
    """Every message to its result queue's folder (responses/<queue>/), one file each."""
    files = []
    for i, (kind, m) in enumerate(out, start=1):
        queue = QUEUE_DIR.get(kind) or ("simulation_scenario_response" if kind == "ack" else feeds.RESULT_QUEUE.get(feed, "results"))
        d = os.path.join(folder, "responses", queue)
        os.makedirs(d, exist_ok=True)
        label = m.get("junction") if kind == "junction" else m.get("corridor") or m.get("corridor_id") or m.get("junction_controller_id") or kind
        name = f"{'ack_' if kind == 'ack' else ''}{slug(str(label or kind))}.json"
        if m.get("status") == "failed":
            name = "failed_" + name
        path = os.path.join(d, name)
        save_json(path, m, indent=2)
        files.append(path)
    return files


def run_feed(feed, raw=None, files=None, forecasts=None, cfg=None, run_id=None, gui=False, log=print, mode=None):
    """One ATCS feed message (or set of messages) -> SUMO run -> result messages, or the failed messages."""
    cfg = cfg or load_config()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    prefix = {"periodic": "5min", "scenario": "scenario", "forecast": "forecast", "forecast_request": "forecast"}.get(feed, "rmq")
    try:
        prep = feeds.prepare(feed, raw=raw, files=files, forecasts=forecasts)
    except feeds.FeedError as e:
        rid = feeds.request_id_of(feed, raw, f"{prefix}_file_{stamp}")
        out = feeds.failed(feed, e.stage, str(e), raw, rid)
        folder = os.path.join(base_path(cfg.get("output_root", "sumo_runs")), run_id or f"{prefix}_failed_{stamp}")
        os.makedirs(folder, exist_ok=True)
        log(f"[{feed}] input rejected: {e}")
        return {"folder": folder, "messages": out, "files": write_responses(folder, feed, out), "results": None, "viewer": None}
    rid = feeds.request_id_of(feed, prep["raw"], f"{prefix}_file_{stamp}")
    run_id = run_id or f"{prefix}_{prep['network']['id']}_{stamp}"
    return run(prep["payloads"], cfg, run_id, mode or prep["demand_mode"], gui, log=log, request_id=rid,
               scenario=prep["scenario"], feed=feed, prep=prep)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Simulate an ATCS feed in Eclipse SUMO (Vissim worker message format)")
    ap.add_argument("inputs", nargs="*", help="simulation-data files (periodic) or simulation-forecast files (forecast)")
    ap.add_argument("--feed", choices=feeds.FEEDS, default="periodic")
    ap.add_argument("--request", help="scenario / direct request / forecast-request message file")
    ap.add_argument("--forecasts", nargs="*", help="forecast_request: the latest simulation-forecast of each junction")
    ap.add_argument("--mode", choices=("continuous", "exact", "flow"), help="demand mode (default: by feed)")
    ap.add_argument("--run-id")
    ap.add_argument("--config", help="settings file (default sumo_sim/sumo_config.json)")
    ap.add_argument("--gui", action="store_true", help="run in sumo-gui")
    ap.add_argument("--open", action="store_true", help="open viewer.html when done")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    raw = load_json(base_path(a.request)) if a.request else None
    files = [base_path(p) for p in a.inputs]
    if a.feed == "periodic" and not raw:
        raw = {"junctions": load_messages(files)}
        files = None
    res = run_feed(a.feed, raw=raw, files=files, forecasts=[base_path(p) for p in a.forecasts or []], cfg=cfg,
                   run_id=a.run_id, gui=a.gui, mode=a.mode)
    for kind, m in res["messages"]:
        what = m.get("junction") or m.get("corridor") or m.get("junction_controller_id") or ""
        print(f"  {m.get('type'):<22} {m.get('status'):<9} {what}"
              + (f"  LOS {m.get('los')} delay {m.get('avg_delay_s')} s" if m.get("type") == "junction-performance" else "")
              + (f"  error: {m['error']['message']}" if m.get("error") else ""))
    j = res["results"]
    if j:
        n = j["network"]
        print(f"  network: junction delay {n['junction_avg_delay_s']} s (LOS {n['junction_los']}), boundary match "
              f"{n['data_quality']['boundary_match_pct']}%, internal match {n['data_quality']['internal_match_pct']}%")
        print("viewer:", res["viewer"])
    print("responses:", os.path.join(res["folder"], "responses"))
    if a.open and res.get("viewer"):
        import webbrowser
        webbrowser.open("file:///" + res["viewer"].replace("\\", "/"))


if __name__ == "__main__":
    main()
