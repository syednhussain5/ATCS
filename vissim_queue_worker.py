"""
vissim_queue_worker.py
=============================================================================
RabbitMQ worker for the Windows machine with PTV Vissim: every ATCS simulation input is simulated in Vissim.

  feed        input queue (ATCS)            what arrives                         -> response queue(s)
  periodic    simulation_data               5-minute data, one junction at a time   junction_performance_queue
                                            (collected into one network run)        corridor_performance_queue
  scenario    simulation_scenario           one what-if scenario for a corridor     simulation_scenario_response
  forecast    simulation-forecast           forecast counts, one junction at a time forecast-response
                                            (collected per forecast slot; the latest
                                            message of each junction is also kept)
  forecast_request  forecast-request        backend asks for one corridor's forecast forecast-response (or its
                                            at timestamp + horizon: simulated from     'reply_queue')
                                            the kept forecast of its junctions
  request     vissim_simulation_request     direct Vissim request (format below)    vissim_simulation_response
  every run   the 3D replay page (HTML), deleted after queue_worker.viewer.keep_hours   vissim_simulation_viewer
  Queue names: rabbitmq_config.json 'queues' / environment; feeds on/off, demand mode per feed and collection
  waits: vissim_config.json 'queue_worker'.

    python vissim_queue_worker.py                           # consume all feeds until Ctrl+C
                                  [--log]                   #   output to vissim_models/_queue/worker.log (rotated)
    python vissim_queue_worker.py --check                   # check this PC (Vissim, licence, .env, disk), then
                                                            # the RabbitMQ connection and queues
    python vissim_queue_worker.py --request req.json        # one request from a file, without RabbitMQ
                                  [--response resp.json]    #   (and write the response message to a file)

Request (JSON). Only the traffic data is required:
  {"type": "vissim-simulation-request", "request_id": "REQ-0001",
   "network": "ladies_gpo" | "all" | "<ATCS corridor id>" | ["Ladies Club Square", "GPO Square"],
   "junctions": [ <ATCS simulation-data payload of each junction (same format as gpo.json)>
                  | {"junction": "GPO Square", "payload_url": "http://..."} ],
   "junction_info": { <junction_info.json format> },      # default: junction_info.json on this machine
   "options": {"demand_mode": "continuous" | "exact"},
   "scenario": { <vissim_scenario_runner scenario: signal_plan / demand / simulation> }}
  One simulation-data payload, or a list of them, is accepted as a request too (network = those junctions).

Responses (JSON, formats, every metric key and samples: docs/VISSIM_INTEGRATION_GUIDE.md section 8), with the
request's correlation_id (or the request_id); status "completed", or "failed" with "error": {"stage", "message"}.
Each carries every metric the run calculates (results/vissim_kpis.json) for what it describes, and the whole network;
every junction, stage, road, corridor direction and the network also has 'emissions' (fuel, CO2, CO, HC, NOx, PM per
hour; vehicle_emissions.py):
  junction-performance   one per junction of a 5-minute run: junction_id, simulation_id, window, the junction's
                         metrics, stages (volumes, signal, capacity, delay, queues, arrivals, free left), network
  corridor-performance   one per corridor of a 5-minute run: ATCS corridor_id, both directions, each direction
                         (travel time, reliability, LOS, green wave) with its junctions and roads, network
  scenario-simulation    one per scenario (scenario_id): network, its junctions and corridors, as above
  forecast-simulation    one per corridor of a forecast slot (slot_id, corridor_id): the corridor as above, the
                         forecast of each of its junctions, network; 'failed' for a corridor whose junctions did
                         not all send the slot
  forecast-response      every forecast-request: one forecast-simulation message (type "forecast-simulation",
                         same fields as above) per corridor of vissim_config.json, for the slot at the request's
                         timestamp + horizon, on the same queue as the periodic forecast feed
  vissim-simulation-result   a direct request (to its 'reply_to' queue if set), as a scenario
  vissim-simulation-viewer   the 3D replay of every run ("request_id" = the run's request_id / scenario_id):
     {"type", "mode", "request_id", "scenario_id", "run_id", "vissim_run", "simulation_id", "simulation_ids", "corridor_id",
      "corridors": [{"corridor_id", "corridor"}],
      "created_at", "expires_at",
      "files": [{"name": "network_editor.html", "content_type": "text/html; charset=utf-8",
                 "encoding": "gzip+base64", "size_bytes", "sha256", "data"}, {"name": "report.html", ...}]}
     scenario_id: a scenario's scenario_id, as in its scenario-simulation result (else null). run_id: the ATCS run_id of the request (as in its results; else the run folder), vissim_run: the run folder on
     the Vissim PC. simulation_id: the request's (else the one all its junctions share, else null), simulation_ids:
     {junction: simulation_id} of the input data. corridors: every corridor in the replay (ATCS ids); corridor_id: the corridor the run is for (a scenario's
     corridor_id, else the run's only corridor), null when the replay covers several corridors or none.
     RabbitMQ deletes it after viewer.keep_hours (vissim_config.json: 24) if nobody took it; the pages on this PC
     go then too.
  simulation-ack         scenarios: one per junction when the run starts, on the scenario result queue
                         (queue_worker.scenario_ack, default on): {"type": "simulation-ack", "scenario_id",
                         "status": "started", "junction_controller_id", "message": "simulation started"}
  queue_worker.send_ack: also a "vissim-simulation-ack" ("executing") when a run starts (default off).
tools/vissim_result_receiver.py saves the results and pages on the viewing machine and serves them.

Settings: environment > .env > rabbitmq_config.json (RABBITMQ_HOST / PORT / USER / PASS / VHOST, the queue names:
RABBITMQ_JUNCTION_PERFORMANCE_QUEUE, RABBITMQ_CORRIDOR_PERFORMANCE_QUEUE, RABBITMQ_VISSIM_VIEWER_QUEUE, ...);
vissim_config.json 'queue_worker'.
One request at a time (Vissim simulates one model). Delivery is at-least-once: a request interrupted
by a lost connection is answered again from its stored response.
Run folders older than queue_worker.keep_runs_days are deleted (a 5-minute network run leaves ~37 MB).
Run the worker in a logged-in Windows session: Vissim opens its window for the batch run.
=============================================================================
"""

import os
import re
import sys
import json
import time
import gzip
import uuid
import base64
import shutil
import socket
import hashlib
import argparse
import threading
import traceback
import subprocess
import collections
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
import vissim_model_builder as vmb          # noqa: E402
import vissim_scenario_runner as runner     # noqa: E402
import vissim_network_editor as vne         # noqa: E402

try:
    import pika
except ImportError:                          # only the RabbitMQ modes need it (not --request)
    pika = None

IST = timezone(timedelta(hours=5, minutes=30))
SCHEMA_VERSION = "1.0"
CFG = vmb.load_config()
QW = CFG.get("queue_worker") or {}
MODELS_DIR = os.path.join(BASE_DIR, CFG.get("output_root", "vissim_models"))
QUEUE_DIR = os.path.join(MODELS_DIR, "_queue")
SEND_ACK = bool(QW.get("send_ack", False))           # "executing" message when a run starts
SCENARIO_ACK = bool(QW.get("scenario_ack", True))     # scenarios: a "simulation-ack" per junction when the run starts
LATEST_ONLY = bool(QW.get("periodic_latest_only", True))   # 5-minute data: only the newest waiting batch is simulated
FORECAST_SLOT = int(QW["forecast_slot"]) if QW.get("forecast_slot") is not None else -1   # forecasts: the slot simulated, -1 = the last (2 h ahead)
VIEWER = {"delivery": str((QW.get("viewer") or {}).get("delivery", "queue")),       # queue | none
          "keep_hours": float((QW.get("viewer") or {}).get("keep_hours", 2))}       # 0 = no expiry


def now():
    return datetime.now(tz=IST)


def log(msg):
    print(f"[{now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def iso_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000.0, tz=IST).isoformat(timespec="seconds") if ms else None
    except (TypeError, ValueError, OSError):
        return None


def safe_id(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s))[:80] or "request"


# ---------------------------------------------------------------------------
# RabbitMQ settings
# ---------------------------------------------------------------------------

def rabbit_settings():
    """environment > .env > rabbitmq_config.json"""
    rc = {}
    p = os.path.join(BASE_DIR, "rabbitmq_config.json")
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            rc = json.load(f).get("rabbitmq", {})
    q = rc.get("queues", {})
    env = dict(vmb.read_env_file(os.path.join(BASE_DIR, ".env")), **os.environ)
    resp = env.get("RABBITMQ_VISSIM_RESPONSE_QUEUE", q.get("vissim_response_output", "vissim_simulation_response"))
    # the three ATCS feeds (mode -> input queue, {message kind: output queue}); 'request' = direct Vissim requests
    feeds = {
        "request": (env.get("RABBITMQ_VISSIM_REQUEST_QUEUE", q.get("vissim_request_input", "vissim_simulation_request")),
                    {"result": resp}),
        "periodic": (env.get("RABBITMQ_SIMULATION_DATA_QUEUE", q.get("simulation_data_input", "simulation_data")),
                     {"junction": env.get("RABBITMQ_JUNCTION_PERFORMANCE_QUEUE",
                                          q.get("junction_performance_output", "junction_performance_queue")),
                      "corridor": env.get("RABBITMQ_CORRIDOR_PERFORMANCE_QUEUE",
                                          q.get("corridor_performance_output", "corridor_performance_queue"))}),
        "scenario": (env.get("RABBITMQ_SIMULATION_SCENARIO_QUEUE", q.get("simulation_scenario_input", "simulation_scenario")),
                     {"result": env.get("RABBITMQ_SIMULATION_SCENARIO_RESPONSE_QUEUE",
                                        q.get("simulation_scenario_response", "simulation_scenario_response"))}),
        "forecast": (env.get("RABBITMQ_SIMULATION_FORECAST_QUEUE", q.get("simulation_forecast_input", "simulation-forecast")),
                     {"result": env.get("RABBITMQ_SIMULATION_FORECAST_RESPONSE_QUEUE",
                                        q.get("simulation_forecast_output", "forecast-response"))}),
        "forecast_request": (env.get("RABBITMQ_FORECAST_REQUEST_QUEUE", q.get("forecast_request_input", "forecast-request")),
                             {"result": env.get("RABBITMQ_SIMULATION_FORECAST_RESPONSE_QUEUE",
                                                q.get("simulation_forecast_output", "forecast-response"))}),
    }
    enabled = {m: bool(v) for m, v in (QW.get("feeds") or {}).items() if not m.startswith("_")}
    return {
        "feeds": {m: {"queue": a, "outputs": b} for m, (a, b) in feeds.items() if enabled.get(m, True)},
        "host": env.get("RABBITMQ_HOST", rc.get("host", "localhost")),
        "port": int(env.get("RABBITMQ_PORT", rc.get("port", 5672))),
        "vhost": env.get("RABBITMQ_VHOST", rc.get("virtual_host", "/")),
        "user": env.get("RABBITMQ_USER", rc.get("username", "guest")),
        "password": env.get("RABBITMQ_PASS", rc.get("password", "guest")),
        "heartbeat": int(env.get("RABBITMQ_HEARTBEAT", rc.get("heartbeat", 60))),
        "request_queue": env.get("RABBITMQ_VISSIM_REQUEST_QUEUE", q.get("vissim_request_input", "vissim_simulation_request")),
        "response_queue": env.get("RABBITMQ_VISSIM_RESPONSE_QUEUE",
                                  q.get("vissim_response_output", "vissim_simulation_response")),
        "viewer_queue": env.get("RABBITMQ_VISSIM_VIEWER_QUEUE", q.get("vissim_viewer_output", "vissim_simulation_viewer")),
    }


def queue_for(s, mode, kind, props=None):
    """Queue of a message kind of a feed ('result', 'junction', 'corridor'); a request's reply_to gets its result."""
    if kind == "result" and getattr(props, "reply_to", None):
        return props.reply_to
    outs = (s["feeds"].get(mode) or {}).get("outputs") or {}
    return outs.get(kind) or next(iter(outs.values()), None) or s["response_queue"]


def connection_parameters(s):
    return pika.ConnectionParameters(
        host=s["host"], port=s["port"], virtual_host=s["vhost"],
        credentials=pika.PlainCredentials(s["user"], s["password"]),
        heartbeat=s["heartbeat"], blocked_connection_timeout=300,
        client_properties={"connection_name": f"vissim_queue_worker@{socket.gethostname()}"})


def declare_queue_safely(channel, connection, queue_name):
    """Durable queue; an existing queue with other flags is used as it is (same as the other ATCS workers)."""
    try:
        channel.queue_declare(queue=queue_name, durable=True)
        return channel
    except (pika.exceptions.ChannelClosedByBroker, pika.exceptions.AMQPChannelError) as e:
        log(f"[WARN] queue '{queue_name}' exists with other settings ({e}); using it as it is")
        channel = connection.channel()
        channel.queue_declare(queue=queue_name, passive=True)
        return channel


def publish(channel, queue, msg, props=None, expiration_ms=None):
    """Persistent JSON message; with publisher confirms on, raises if the broker cannot route or store it. With
    expiration_ms, RabbitMQ deletes the message if nobody has taken it by then (message TTL)."""
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    headers = {k: v for k, v in (("type", msg["type"]), ("mode", msg.get("mode")), ("status", msg.get("status")),
                                 ("request_id", msg.get("request_id")),
                                 ("network", (msg.get("network") or {}).get("id"))) if v is not None}
    channel.basic_publish(
        exchange="", routing_key=queue, body=body, mandatory=True,
        properties=pika.BasicProperties(
            delivery_mode=2, content_type="application/json",
            correlation_id=getattr(props, "correlation_id", None) or msg.get("request_id"),
            message_id=str(uuid.uuid4()), timestamp=int(time.time()), type=msg["type"],
            expiration=str(max(1, int(expiration_ms))) if expiration_ms is not None else None,
            app_id="vissim_queue_worker", headers=headers))
    return len(body)


# ---------------------------------------------------------------------------
# One request
# ---------------------------------------------------------------------------

class RequestError(Exception):
    """The request cannot be simulated; answered with status 'failed'."""

    def __init__(self, stage, message, log_tail=None):
        super().__init__(message)
        self.stage = stage
        self.log_tail = log_tail


def request_id_of(raw, props, body):
    if isinstance(raw, dict):
        for k in ("request_id", "forecast_id", "scenario_id", "simulation_id"):
            if raw.get(k):
                return str(raw[k])
    for k in ("correlation_id", "message_id"):
        v = getattr(props, k, None)
        if v:
            return str(v)
    return "req-" + hashlib.sha256(body).hexdigest()[:12]


def normalise(raw):
    """Accepted request shapes -> one dict with 'junctions' = list of per-junction items."""
    if isinstance(raw, list):
        return {"junctions": raw}
    if not isinstance(raw, dict):
        raise RequestError("input", "the request must be a JSON object, or a list of ATCS simulation-data payloads")
    if raw.get("type") == "simulation-data" or ("stage_timing" in raw and "junctions" not in raw):
        return {"junctions": [raw]}
    req = dict(raw)
    if "junctions" not in req:
        for k in ("simulation_data", "payloads", "traffic"):
            if isinstance(req.get(k), list):
                req["junctions"] = req[k]
                break
        else:
            if isinstance(req.get("corridor"), dict):
                req["junctions"] = req["corridor"].get("junctions") or []
    return req


def canonical_junction(item, known):
    """Junction name of junction_info for a request item: by name, else by ATCS junction / controller id."""
    name = str(item.get("junction") or item.get("junction_name") or item.get("name") or "")
    key = " ".join(name.lower().split())
    for k in known:
        if key and " ".join(k.lower().split()) == key:
            return k
    ids = " ".join(str(item.get(k) or "") for k in ("junction_id", "junction_controller_id", "controller_id")).lower()
    for prefix, jn in (CFG.get("atcs_junction_ids") or {}).items():
        if not prefix.startswith("_") and prefix.lower() in ids and jn in known:
            return jn
    return None


def fetch_payload(url, name):
    try:
        rq = urllib.request.Request(url, headers={"User-Agent": "Nagpur-ATCS-Vissim-Worker/1.0"})
        with urllib.request.urlopen(rq, timeout=30) as r:
            return json.loads(r.read().decode("utf-8-sig"))
    except Exception as e:
        raise RequestError("input", f"{name}: could not fetch the traffic data from {url}: {e}")


def payload_path_url(path):
    """Download URL of a payload_path on the ATCS server (queue_worker.payload_path_urls: path prefix -> URL prefix)."""
    p = str(path).replace("\\", "/")
    for prefix, base in (QW.get("payload_path_urls") or {}).items():
        if not prefix.startswith("_") and p.startswith(prefix):
            return base + urllib.parse.quote(p[len(prefix):])
    return None


def load_payload(item, name):
    """ATCS simulation-data payload of one junction: embedded, in 'data' / 'payload', or by payload_url / payload_path
    (a file in the simulation folder, or a file on the ATCS server downloaded through queue_worker.payload_path_urls)."""
    if "stage_timing" in item:
        p, src = dict(item), "message"
    elif isinstance(item.get("data"), dict) or isinstance(item.get("payload"), dict):
        p, src = dict(item.get("data") or item.get("payload")), "message"
    elif item.get("payload_url") or item.get("url"):
        src = item.get("payload_url") or item.get("url")
        p = fetch_payload(src, name)
    elif item.get("payload_path") or item.get("local_path"):
        rel = item.get("payload_path") or item.get("local_path")
        src = os.path.realpath(os.path.join(BASE_DIR, rel))
        if src.startswith(os.path.realpath(BASE_DIR) + os.sep) and os.path.isfile(src):
            with open(src, "r", encoding="utf-8-sig") as f:
                p = json.load(f)
        elif payload_path_url(rel):
            src = payload_path_url(rel)
            p = fetch_payload(src, name)
        else:
            raise RequestError("input", f"{name}: payload_path '{rel}' is not a file in the simulation folder (give a "
                                        f"payload_url, or map its folder in vissim_config.json queue_worker.payload_path_urls)")
    else:
        raise RequestError("input", f"{name}: no traffic data (embed its simulation-data payload, or give payload_url)")
    if not isinstance(p, dict):
        raise RequestError("input", f"{name}: the traffic data is not a JSON object")
    if not isinstance(p.get("stage_timing"), dict) or not p["stage_timing"]:
        raise RequestError("input", f"{name}: 'stage_timing' is missing or empty")
    if not count_vehicles(p):
        raise RequestError("input", f"{name}: no vehicles ('vehicle_count' / 'vehicle_info' is empty)")
    p["junction"] = name
    return p, src


def junction_settings(scenario, items):
    """Per-junction settings of an ATCS scenario message ('junctions' entries: offset_s, cycle_time_s, target_speed_kmh)
    -> the scenario's signal plan offsets and cycle times, and target_speed_kmh_by_junction. Settings given in the
    scenario itself (junction_strategies, signal_plan.cycle_time_s) are kept."""
    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    speeds = {n: num(it.get("target_speed_kmh")) for n, it in items.items() if num(it.get("target_speed_kmh")) is not None}
    if speeds:
        scenario["target_speed_kmh_by_junction"] = dict(scenario.get("target_speed_kmh_by_junction") or {}, **speeds)
    given = {str(s.get("name") or s.get("junction")) for s in scenario.get("junction_strategies") or [] if isinstance(s, dict)}
    offsets = [{"name": n, "offset_s": num(it.get("offset_s"))} for n, it in items.items()
               if num(it.get("offset_s")) is not None and n not in given]
    if offsets:
        scenario["junction_strategies"] = list(scenario.get("junction_strategies") or []) + offsets
    cycles = {n: num(it.get("cycle_time_s")) for n, it in items.items() if num(it.get("cycle_time_s"))}
    if cycles:
        plan = scenario.setdefault("signal_plan", {})
        plan["cycle_time_s"] = dict(cycles, **(plan.get("cycle_time_s") or {}))
        plan.setdefault("mode", "plan")


def green_only_share(p):
    """Share of a junction's recorded vehicles whose zone entry falls inside the green of their own stage, or None (fewer
    than 20). Arriving traffic spreads over the cycle (about the stage's share of it); close to 100 % means the
    detector logs vehicles as they discharge during green, not when they arrive."""
    greens = collections.defaultdict(list)
    for stages in (p.get("stage_timing") or {}).values():
        for s, tm in (stages.items() if isinstance(stages, dict) else []):
            if isinstance(tm, dict) and tm.get("start_time") and tm.get("end_time"):
                greens[s].append((int(tm["start_time"]), int(tm["end_time"])))
    n = inside = 0
    for s, vs in (p.get("vehicle_count") or {}).items():
        for v in (vs.values() if isinstance(vs, dict) else []):
            te = v.get("zone_entry_time") if isinstance(v, dict) else None
            if te and greens.get(s):
                n += 1
                inside += any(g0 <= int(te) <= g1 for g0, g1 in greens[s])
    return inside / n if n >= 20 else None


def count_vehicles(p):
    vc = p.get("vehicle_count")
    if isinstance(vc, dict) and vc:
        return sum(len(v) for v in vc.values() if isinstance(v, dict))
    vi = p.get("vehicle_info")
    return len(vi) if isinstance(vi, list) else 0


def stage_entry_times(p):
    """{stage: [zone entry time, epoch s]} of a junction's recorded vehicles (vehicle_count format), else {}."""
    out = {}
    vc = p.get("vehicle_count")
    for s, vs in (vc.items() if isinstance(vc, dict) else []):
        if isinstance(vs, dict):
            out[str(s)] = [t for t in (_epoch_s(v.get("zone_entry_time")) for v in vs.values() if isinstance(v, dict))
                           if t is not None]
    return out


def _iso_epoch_s(t):
    try:
        return datetime.fromisoformat(str(t)).timestamp()
    except (TypeError, ValueError):
        return None


def _scaled(x, f, nd=None):
    """x scaled by f: a count stays a whole number, a total keeps nd decimals."""
    if not isinstance(x, (int, float)) or isinstance(x, bool) or f is None:
        return x
    return int(round(x * f)) if nd is None else round(x * f, nd)


def _scaled_mix(mix, f, total=None):
    """A class mix {class: count} scaled by f, rounded so that it adds up to total (largest remainder)."""
    if not isinstance(mix, dict) or f is None:
        return mix
    raw = {c: (v or 0) * f for c, v in mix.items()}
    out = {c: int(v) for c, v in raw.items()}
    total = int(round(sum(raw.values()))) if total is None else int(total)
    for c in sorted(raw, key=lambda c: raw[c] - out[c], reverse=True)[:max(0, total - sum(out.values()))]:
        out[c] += 1
    return out


def resolve_network(req, known, data_names):
    """-> {"id", "name", "junctions", "arg" (vissim_scenario_runner --corridor)}"""
    presets = runner.corridor_presets(CFG)
    spec = req.get("network") or req.get("corridor_id")
    if not spec:
        c = req.get("corridor")
        spec = (c.get("corridor_id") or c.get("id")) if isinstance(c, dict) else c
    if isinstance(spec, dict):
        spec = spec.get("id") or spec.get("corridor_id") or spec.get("junctions")
    if not spec:
        names = list(data_names)
    elif isinstance(spec, list):
        names = []
        for x in spec:
            n = canonical_junction(x if isinstance(x, dict) else {"junction": x}, known)
            if not n:
                raise RequestError("network", f"unknown junction '{x}' in 'network' (known: {', '.join(known)})")
            names.append(n)
    else:
        s = str(spec).strip()
        atcs = {a: cid for cid, c in (CFG.get("corridors") or {}).items() if isinstance(c, dict)
                for a in (c.get("atcs_corridor_ids") or [])}
        if s == "all":
            names = list(known)
        elif s in presets or s in atcs:
            names = list(presets[s if s in presets else atcs[s]]["junctions"])
        else:
            names = []
            for x in (t.strip() for t in s.split(",") if t.strip()):
                n = canonical_junction({"junction": x}, known)
                if not n:
                    raise RequestError("network", f"unknown network '{s}': not a corridor ({', '.join(presets)}, all) "
                                                  f"or ATCS corridor id, and '{x}' is not a junction ({', '.join(known)})")
                names.append(n)
    bad = [n for n in names if n not in known]
    if bad:
        raise RequestError("network", f"junction(s) {', '.join(bad)} are not in the junction info")
    if not names or len(set(names)) != len(names):
        raise RequestError("network", f"the network must list each junction once: {names}")
    cid = next((c for c, p in presets.items() if set(p["junctions"]) == set(names) and len(p["junctions"]) == len(names)), None)
    if cid:
        return {"id": cid, "name": presets[cid]["name"], "junctions": list(presets[cid]["junctions"]), "arg": cid}
    if set(names) == set(known):
        return {"id": "all", "name": f"All {len(known)} junctions", "junctions": list(known), "arg": "all"}
    return {"id": "custom", "name": " - ".join(names), "junctions": names, "arg": ",".join(names)}


def pack_file(name, data, content_type, role):
    return {"name": name, "role": role, "content_type": content_type, "encoding": "gzip+base64",
            "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "data": base64.b64encode(gzip.compress(data, 9, mtime=0)).decode("ascii")}


def atcs_corridor_id(cid):
    """ATCS id of a corridor of vissim_config.json (its first atcs_corridor_ids entry), else its own id."""
    c = (CFG.get("corridors") or {}).get(cid)
    ids = c.get("atcs_corridor_ids") if isinstance(c, dict) else None
    return ids[0] if ids else cid


def config_corridors():
    """[(ATCS corridor id, name, [junction names])] of every corridor of vissim_config.json."""
    out = []
    for cid, spec in (CFG.get("corridors") or {}).items():
        names = list(spec.get("junctions") or []) if isinstance(spec, dict) else list(spec or [])
        out.append((atcs_corridor_id(cid), (spec.get("name") if isinstance(spec, dict) else None) or cid, names))
    return out


# ---------------------------------------------------------------------------
# Result messages: every metric of the run (results/vissim_kpis.json), named alike at every level.
# Units are in the key: _s seconds, _m metres, _kmh km/h, _pct percent, _veh_h vehicles per hour, _pcu PCU in the
# block's own window, not per hour (pcu_window_s: a 5-minute run's window, a forecast's 5-minute slot, a series'
# minute; 15 cars in 5 minutes = 15), saturation flow _pcu_h per hour of green, _veh_hours vehicle-hours, _veh_km vehicle-km, _l_h / _kg_h / _g_h litres / kilograms / grams per hour (the
# 'emissions' block: fuel and exhaust emissions, vehicle_emissions.py). A metric that could not be measured is null.
# ---------------------------------------------------------------------------

def pcu_in(rate_h, dur_s):
    """PCU in a window of dur_s seconds, from a rate in PCU/h (the results are per hour; the messages give the PCU of
    their own window: 15 cars in 5 minutes = 15 PCU, not 180)."""
    return round(rate_h * dur_s / 3600.0, 1) if rate_h is not None and dur_s else None


def vc_of(pcu, cap):
    """v/c of the corridor road: its PCU / its capacity (same window), so vc_ratio = corridor_pcu / capacity_pcu."""
    return round(pcu / cap, 2) if pcu is not None and cap else None


def signal_vc(dk):
    """Highest approach v/c of the junctions a corridor direction passes after the first (junctions_passed[1:]),
    signalised traffic only (free-left turners left out): signal_vc_ratio of the full corridor block (for a direction
    of one road it equals vc_ratio = corridor_pcu / capacity_pcu)."""
    vc = [p.get("vc_ratio") for p in (dk.get("junctions_passed") or [])[1:] if p.get("vc_ratio") is not None]
    return max(vc) if vc else None


def street_los(pct_ffs, oversaturated=False):
    """HCM 6 urban street LOS from the speed as % of free-flow speed (after the first signal); F when oversaturated
    (the block's vc_ratio above 1). None when the speed share is unknown."""
    if pct_ffs is None:
        return None
    if oversaturated:
        return "F"
    for lim, los in ((80, "A"), (67, "B"), (50, "C"), (40, "D"), (30, "E")):
        if pct_ffs > lim:
            return los
    return "F"


def pcu_h(rate_h):
    """A PCU/h rate as sent next to the PCU of the window (*_pcu): the hourly value the reports average."""
    return round(rate_h, 1) if rate_h is not None else None


def series_msg(bins):
    """A per-minute series of the results (vissim_kpis.json: demand_series, flow_series) for the messages:
    [{from, to (IST), duration_s, vehicles, vehicles_per_hour, pcu (in that minute), vehicle_mix}] over the simulated
    window; None when the run has none (results of an older parser)."""
    if not bins:
        return None
    return [{"from": iso_ms(b.get("from_ms")), "to": iso_ms(b.get("to_ms")), "duration_s": b.get("duration_s"),
             "vehicles": b.get("vehicles"), "vehicles_per_hour": b.get("vehicles_per_hour"),
             "pcu": b["pcu"] if b.get("pcu") is not None else pcu_in(b.get("pcu_per_hour"), b.get("duration_s")),
             "vehicle_mix": b.get("vehicle_mix")} for b in bins]


class Metrics:
    """Builds the metric blocks of the result messages from the run's results (vissim_kpis.json: all metrics,
    simulation_results.json: approach and road names, evaluation windows). Junctions carry the ATCS junction_id of
    their input message, corridors the ATCS corridor id."""

    def __init__(self, kpis, results, inputs, pcu_window_s=None):
        self.k, self.r = kpis or {}, results or {}
        self.ids = {i["junction"]: i for i in inputs}
        self.pcu_window_s = pcu_window_s          # forecast: the slot (300 s); else each block's own window

    def win(self, window_s):
        """Seconds the PCU of a block are given for: the forecast slot, else the block's window [start, end] (s)."""
        if self.pcu_window_s:
            return self.pcu_window_s
        try:
            return round(max(0.0, float(window_s[1]) - float(window_s[0])), 1) or None
        except (TypeError, ValueError, IndexError):
            return None

    def jid(self, name):
        return (self.ids.get(name) or {}).get("junction_id")

    def ref(self, name):
        return {"junction_id": self.jid(name), "junction": name}

    def controller(self, name):
        """{"junction_controller_id"} when the junction's input message gives one (ATCS scenarios do: their junction_id
        is the junction's, while the 5-minute data's junction_id is the controller's)."""
        cid = (self.ids.get(name) or {}).get("junction_controller_id")
        return {"junction_controller_id": cid} if cid else {}

    def network(self):
        """Whole network: every vehicle of the simulation (PTV Vissim network performance), the junctions together,
        the bottleneck and the data quality (how closely the simulation reproduced the recorded vehicles)."""
        net = self.k.get("network") or {}
        npf, bn = net.get("vissim_network_performance") or {}, net.get("bottleneck") or {}
        vm, dv = net.get("vehicle_match") or {}, net.get("discharge_validation") or {}
        hv, hd = bn.get("highest_vc_approach"), bn.get("highest_delay_junction")
        return {
            "vehicles_completed": npf.get("vehicles_arrived"),
            "vehicles_in_network_at_end": npf.get("vehicles_in_network_at_end"),
            "vehicles_unable_to_enter": net.get("latent_vehicles_total"),
            "avg_delay_s": npf.get("avg_delay_s"),
            "stopped_delay_s": npf.get("avg_standstill_s"),
            "stops_per_vehicle": (net.get("stops_vehicle_record") or {}).get("stops_per_vehicle", npf.get("avg_stops")),
            "avg_speed_kmh": npf.get("avg_speed_kmh"),
            "total_travel_time_veh_hours": npf.get("total_travel_time_veh_h"),
            "total_delay_veh_hours": npf.get("total_delay_veh_h"),
            "total_stopped_delay_veh_hours": npf.get("total_standstill_veh_h"),
            "total_stops": (net.get("stops_vehicle_record") or {}).get("total_stops", npf.get("total_stops")),
            "total_distance_veh_km": npf.get("total_distance_km"),
            "unable_to_enter_delay_veh_hours": npf.get("latent_delay_veh_h"),
            "emissions": net.get("emissions"),
            "junction_avg_delay_s": net.get("avg_control_delay_s"),
            "junction_los": net.get("los"),
            "junction_delay_vehicles_measured": net.get("vehicles_measured"),
            "bottleneck_approach": dict(self.ref(hv.get("junction")), stage=hv.get("stage"), vc_ratio=hv.get("vc_ratio"))
            if hv else None,
            "bottleneck_junction": dict(self.ref(hd.get("junction")), avg_delay_s=hd.get("avg_control_delay_s"),
                                        los=((self.k.get("junctions") or {}).get(hd.get("junction")) or {}).get("los"))
            if hd else None,
            "data_quality": {
                "boundary_recorded_vehicles": vm.get("input_vehicles"),
                "boundary_simulated_vehicles": vm.get("vissim_vehicles"),
                "boundary_matched_by_class": vm.get("matched_by_class"),
                "boundary_match_pct": vm.get("match_pct"),
                "boundary_median_time_offset_s": vm.get("median_time_offset_s"),
                "internal_recorded_vehicles": vm.get("internal_recorded_vehicles"),
                "internal_simulated_vehicles": vm.get("internal_vissim_vehicles"),
                "internal_match_pct": vm.get("internal_match_pct"),
                "vehicles_removed_lane_change": net.get("vehicles_removed_lane_change"),
                "approaches_with_standing_queues": dv.get("approaches_with_standing_queues"),
                "discharge_to_saturation_flow_ratio": dv.get("vissim_discharge_to_width_saturation_ratio")}}

    def junction(self, name):
        """One junction: its overall performance and one entry per stage (approach)."""
        jk = (self.k.get("junctions") or {}).get(name) or {}
        jr = next((j for j in self.r.get("junctions") or [] if j.get("junction_name") == name), {})
        cl, rm = jk.get("cycle_length_s") or {}, jr.get("metrics") or {}
        qs = [sd.get("avg_queue_m") for sd in (jk.get("stages") or {}).values() if sd.get("avg_queue_m") is not None]
        avg_q = round(sum(qs) / len(qs), 1) if qs else None
        rst = {s.get("stage_id"): s for s in jr.get("stages") or []}
        dur = self.win(jk.get("window_s"))
        out = {
            # PCU of the junction's window (pcu_window_s seconds), not per hour
            "pcu_window_s": dur,
            "demand_veh_h": jk.get("demand_vph"), "demand_pcu": pcu_in(jk.get("demand_pcu_h"), dur),
            "capacity_pcu": pcu_in(jk.get("capacity_pcu_h"), dur),
            # the same per hour (PCU/h): the junction flow rate to average over time (demand_pcu is the window's PCU)
            "demand_pcu_h": pcu_h(jk.get("demand_pcu_h")), "capacity_pcu_h": pcu_h(jk.get("capacity_pcu_h")),
            "throughput_pcu_h": pcu_h(jk.get("throughput_pcu_h")),
            # demand of all approaches per minute of the simulated window, by vehicle class
            "demand_series": series_msg(jk.get("demand_series")),
            "throughput_veh_h": jk.get("throughput_vph"), "throughput_pcu": pcu_in(jk.get("throughput_pcu_h"), dur),
            "avg_delay_s": jk.get("avg_control_delay_s"), "los": jk.get("los"),
            "stopped_delay_s": jk.get("stopped_delay_s"), "stops_per_vehicle": jk.get("stops_per_vehicle"),
            "vc_ratio": jk.get("critical_vc_ratio"), "flow_ratio_sum": jk.get("flow_ratio_sum"),
            # queue length, with the key names of the ATCS junction-performance format: the junction average is the
            # mean of its approaches' average queues
            "avg_queue_length": avg_q, "avg_queue_length_m": avg_q, "max_queue_length_m": jk.get("max_queue_m"),
            "cycle_s": cl.get("avg"), "cycle_min_s": cl.get("min"), "cycle_max_s": cl.get("max"), "cycles": cl.get("cycles"),
            "cycle_failures": jk.get("cycle_failures"),
            "vehicles_unable_to_enter": jk.get("latent_vehicles"),
            "free_left_veh_h": rm.get("free_left_veh_h"),
            "emissions": jk.get("emissions"),
        }
        if rm.get("pedestrians"):                # only when pedestrians are simulated (vissim_config.json)
            out["pedestrians"] = rm["pedestrians"]
        out["stages"] = [self.stage(s, sd, rst.get(s) or {}, dur) for s, sd in (jk.get("stages") or {}).items()]
        return out

    @staticmethod
    def stage(s, sd, rs, dur=None):
        fd, rf = sd.get("free_left_detail"), rs.get("free_left") or {}
        out = {
            "stage": s, "approach": rs.get("approach"), "road": rs.get("road_name"), "lanes": rs.get("lanes"),
            "approach_width_m": sd.get("approach_width_m"),
            # traffic
            "demand_veh_h": sd.get("demand_vph"), "demand_pcu": pcu_in(sd.get("demand_pcu_h"), dur),
            "recorded_veh_h": sd.get("observed_arrivals_vph"), "arrival_match_pct": sd.get("arrival_match_pct"),
            "arrivals_veh_h": sd.get("arrivals_vph"), "vehicles_arrived": sd.get("vehicles_arrived"),
            "throughput_veh_h": sd.get("discharged_vph"), "throughput_pcu": pcu_in(sd.get("discharged_pcu_h"), dur),
            "vehicles_discharged": sd.get("vehicles_discharged"), "vehicle_mix": sd.get("modal_counts"),
            # signal
            "green_s": sd.get("green_s"), "effective_green_s": sd.get("effective_green_s"), "amber_s": sd.get("amber_s"),
            "cycle_s": sd.get("cycle_s"), "green_ratio": sd.get("green_to_cycle_ratio"),
            "avg_stage_duration_s": sd.get("avg_stage_duration_s"),
            "recorded_stage_duration_s": sd.get("observed_avg_stage_duration_s"), "stage_count": sd.get("stage_count"),
            # capacity
            "saturation_flow_pcu_h": sd.get("saturation_flow_pcu_h"),
            "simulated_saturation_flow_pcu_h": sd.get("vissim_discharge_pcu_h"),
            "capacity_pcu": pcu_in(sd.get("capacity_pcu_h"), dur), "vc_ratio": sd.get("vc_ratio"),
            # demand, throughput and capacity per hour (PCU/h), next to the PCU of the window above
            "demand_pcu_h": pcu_h(sd.get("demand_pcu_h")), "throughput_pcu_h": pcu_h(sd.get("discharged_pcu_h")),
            "capacity_pcu_h": pcu_h(sd.get("capacity_pcu_h")),
            "green_utilization_pct": sd.get("green_utilization_pct"),
            "green_capacity_used_pct": sd.get("green_capacity_used_raw_pct"),
            # delay, stops, queue
            "avg_delay_s": sd.get("avg_control_delay_s"), "los": sd.get("los"),
            "stopped_delay_s": sd.get("stopped_delay_s"), "stops_per_vehicle": sd.get("stops_per_vehicle"),
            "delay_vehicles_measured": sd.get("delay_vehicles"),
            "avg_queue_length": sd.get("avg_queue_m"), "avg_queue_length_m": sd.get("avg_queue_m"),
            "max_queue_length_m": sd.get("max_queue_m"),
            "avg_queued_vehicles": sd.get("avg_queued_vehicles"),
            "queued_beyond_model_edge_max": sd.get("vehicles_beyond_edge_max"),
            "queued_beyond_model_edge_avg": sd.get("vehicles_beyond_edge_avg"),
            "cycles": sd.get("cycles_evaluated"), "cycle_failures": sd.get("cycle_failures"),
            "cycle_failure_pct": sd.get("cycle_failure_pct"),
            "vehicles_unable_to_enter": sd.get("latent_vehicles") or 0,
            # arrivals at the stop line
            "arrivals_on_green_pct": sd.get("arrivals_on_green_pct"), "platoon_ratio": sd.get("platoon_ratio"),
            "arrival_type": sd.get("arrival_type"),
            "emissions": sd.get("emissions"),
            # the free-left slip of this approach (null: none)
            "free_left": {"to_stage": fd.get("to_stage"), "to_road": rf.get("to_road"), "type": rf.get("type"),
                          "vehicles": fd.get("vehicles"), "flow_veh_h": fd.get("veh_h"),
                          "share_of_approach_pct": fd.get("share_pct"),
                          "share_of_approach_pcu_pct": sd.get("free_left_share_pct"),
                          "turning_share_used_pct": fd.get("turning_share_used_pct"),
                          "avg_travel_time_s": fd.get("avg_travel_time_s"), "avg_delay_s": fd.get("avg_delay_s"),
                          "trips_measured": fd.get("trips_measured")} if fd else None,
            # how far a value can be trusted
            "delay_is_lower_bound": sd.get("delay_is_lower_bound"),
            "stops_is_lower_bound": sd.get("stops_is_lower_bound"),
            "cycle_failures_is_lower_bound": sd.get("cycle_failures_lower_bound"),
            "queue_includes_beyond_edge": sd.get("queue_includes_beyond_edge"),
            "notes": sd.get("notes") or [],
            # the same values with the key names of the ATCS junction-performance format: saturation = degree of
            # saturation (v/c), avg_flow_rate = arrival flow at the stop line (veh/h), avg_stopped_delay = stopped
            # delay per vehicle (s), avg_queue_length = average queue (m, above)
            "saturation": sd.get("vc_ratio"), "avg_flow_rate": sd.get("arrivals_vph"),
            "avg_stopped_delay": sd.get("stopped_delay_s"),
        }
        if rs.get("pedestrian_crossing"):
            out["pedestrian_crossing"] = rs["pedestrian_crossing"]
        return out

    def corridor(self, c):
        """One corridor: its junctions, both directions together, each direction with the junctions it passes and
        each road between two junctions (travel, reliability, green wave, queue storage)."""
        ck = (self.k.get("corridors") or {}).get(c.get("corridor_id")) or {}
        kd = {d.get("direction"): d for d in ck.get("directions") or []}
        cum = c.get("cumulative") or {}
        jks = [(self.k.get("junctions") or {}).get(n) or {} for n in c.get("junctions") or []]
        queued = [sd.get("avg_queued_vehicles") for jk in jks for sd in (jk.get("stages") or {}).values()
                  if sd.get("avg_queued_vehicles") is not None]
        pcu = [jk.get("demand_pcu_h") for jk in jks if jk.get("demand_pcu_h") is not None]
        vc = [jk.get("critical_vc_ratio") for jk in jks if jk.get("critical_vc_ratio") is not None]
        los = cum.get("los")
        # traffic on the corridor road, both directions added (direction_road): unlike combined_pcu_demand, no
        # side streets and no junction counted twice
        roads = [self.direction_road(kd.get(d.get("direction")) or {}) for d in c.get("directions") or []]
        r_veh = [r[0] for r in roads if r[0] is not None]
        r_pcu = [r[1] for r in roads if r[1] is not None]
        r_cap = [r[3] for r in roads if r[3] is not None]
        dur = self.win(ck.get("window_s"))        # PCU of the corridor's window, not per hour
        dirs = [self.direction(d, kd.get(d.get("direction")) or {}) for d in c.get("directions") or []]
        # both directions: road PCU of the two directions / their capacity, LOS from the combined speed (F above 1)
        both_vc = vc_of(pcu_in(sum(r_pcu), dur), pcu_in(sum(r_cap), dur)) if r_pcu and r_cap else None
        # "los" = end-to-end grade (incl. the wait at the first signal, same stretch as the delay shown); F above v/c 1
        los = "F" if (both_vc or 0) > 1.0 else (cum.get("end_to_end_los") or street_los(cum.get("speed_pct_of_free_flow")) or los)
        return {"corridor_id": atcs_corridor_id(c.get("corridor_id")), "corridor": c.get("corridor_name"),
                "junctions": [self.ref(n) for n in c.get("junctions") or []],
                "both_directions": {
                    # ATCS forecast keys: vehicles queued at the corridor's junctions (all approaches, average),
                    # their PCU demand, the highest junction v/c, travel time in s, flow status from the LOS
                    "queued_vehicles": round(sum(queued), 1) if queued else None,
                    "pcu_window_s": dur,
                    "combined_pcu_demand": pcu_in(sum(pcu), dur) if pcu else None,
                    "corridor_flow_veh_h": round(sum(r_veh), 1) if r_veh else None,
                    "corridor_pcu": pcu_in(sum(r_pcu), dur) if r_pcu else None,
                    "flow_series": series_msg((ck.get("cumulative") or {}).get("flow_series")),
                    # capacity of the corridor road (both directions added, as corridor_pcu): corridor_pcu /
                    # combined_capacity_pcu is its v/c; the junctions' side streets are not in it
                    "combined_capacity_pcu": pcu_in(sum(r_cap), dur) if r_cap else None,
                    # the same per hour (PCU/h): average these over time, not the PCU of the window
                    "combined_pcu_demand_h": pcu_h(sum(pcu)) if pcu else None,
                    "corridor_pcu_h": pcu_h(sum(r_pcu)) if r_pcu else None,
                    "combined_capacity_pcu_h": pcu_h(sum(r_cap)) if r_cap else None,
                    # v/c = corridor_pcu / combined_capacity_pcu (capacity incl. the free-left turners); LOS F <=> > 1
                    "saturation": both_vc, "vc_ratio": both_vc, "road_vc_ratio": both_vc,
                    "travel_time_sec": cum.get("avg_travel_time_s"),
                    "flow_status": {"A": "free", "B": "stable", "C": "stable", "D": "heavy", "E": "congested",
                                    "F": "congested"}.get(str(los or "")[:1].upper()),
                    # travel time, speed, delay, stops and LOS all after the first signal (the green wave's
                    # stretch); the whole trip, entry signal wait included, as end_to_end_*
                    "vehicles": cum.get("vehicles"), "vehicle_mix": cum.get("vehicle_mix"),
                    "vehicles_per_hour": cum.get("vehicles_per_hour"), "travel_time_s": cum.get("avg_travel_time_s"),
                    "end_to_end_travel_time_s": cum.get("end_to_end_travel_time_s", cum.get("avg_travel_time_s")),
                    "travel_time_index": cum.get("travel_time_index"), "avg_speed_kmh": cum.get("avg_speed_kmh"),
                    "end_to_end_travel_time_index": cum.get("end_to_end_travel_time_index", cum.get("travel_time_index")),
                    "end_to_end_stops_per_vehicle": cum.get("end_to_end_stops_per_vehicle", cum.get("stops_per_vehicle")),
                    "end_to_end_stopped_delay_s": cum.get("end_to_end_stopped_delay_s", cum.get("stopped_delay_s")),
                    "end_to_end_speed_kmh": cum.get("end_to_end_speed_kmh"),
                    # signal delay after the first signal (as the green wave); the entry signal wait and the
                    # whole trip's delay on their own
                    "avg_delay_s": cum.get("avg_delay_s"), "entry_signal_delay_s": cum.get("entry_signal_delay_s"),
                    "end_to_end_delay_s": cum.get("end_to_end_delay_s"), "stopped_delay_s": cum.get("stopped_delay_s"),
                    "stops_per_vehicle": cum.get("stops_per_vehicle"), "total_delay_veh_hours": cum.get("total_delay_veh_h"),
                    # LOS from the speed after the first signal (HCM facility, as speed / delay / green wave),
                    # both directions together; the worse direction and the whole-trip LOS on their own
                    "los": los, "speed_pct_of_free_flow": cum.get("speed_pct_of_free_flow"),
                    "worst_direction_los": cum.get("worst_direction_los"), "end_to_end_los": cum.get("end_to_end_los"),
                    "oversaturated": (both_vc or 0) > 1.0,
                    "signal_vc_ratio": max([v for v in (signal_vc(x) for x in kd.values()) if v is not None], default=None),
                    "arrivals_on_green_pct": cum.get("arrivals_on_green_pct"),
                    "green_band_s": cum.get("green_band_s"), "green_wave_efficiency_pct": cum.get("green_wave_efficiency_pct"),
                    "signal_band_efficiency_pct": cum.get("signal_band_efficiency_pct"),
                    "emissions": (ck.get("cumulative") or {}).get("emissions")},
                "directions": dirs}

    def direction(self, d, dk):
        m, t = d.get("metrics") or {}, dk.get("trip") or {}
        n, dl = m.get("vehicles"), m.get("avg_delay_s")
        dl_all = m.get("end_to_end_delay_s", dl)
        r_veh, r_pcu, r_vc, r_cap = self.direction_road(dk)
        dur = self.win(dk.get("window_s"))        # PCU of the corridor's window, not per hour
        road_vc = vc_of(pcu_in(r_pcu, dur), pcu_in(r_cap, dur))
        sig_vc = signal_vc(dk)
        # v/c shown = corridor_pcu / capacity_pcu (capacity incl. the free-left turners: = the signalised v/c of the
        # approach), and the LOS rule uses that same v/c: LOS F <=> vc_ratio > 1, else from the speed
        vc_shown = road_vc if road_vc is not None else sig_vc
        # "los" = end-to-end grade (speed share incl. the wait at the first signal); F when vc_ratio > 1
        los = street_los(t.get("end_to_end_speed_pct_of_free_flow", t.get("speed_pct_of_free_flow")),
                         (vc_shown or 0) > 1.0) or m.get("end_to_end_los") or m.get("los")
        return {
            "direction": d.get("direction"),
            "from_junction_id": self.jid(d.get("from_junction")), "from_junction": d.get("from_junction"),
            "to_junction_id": self.jid(d.get("to_junction")), "to_junction": d.get("to_junction"),
            "entry_stage": dk.get("entry_stage"), "exit_stage": dk.get("exit_stage"),
            # length, travel time, speed, delay, stops and LOS after the first signal: one stretch, so
            # length_m / travel_time_s = avg_speed_kmh; the whole trip (entry signal wait included) as end_to_end_*
            "length_m": m.get("length_m"), "end_to_end_length_m": m.get("end_to_end_length_m", m.get("length_m")),
            "vehicles": n,
            # the vehicles that drove this whole direction by class (they add up to vehicles), and as an hourly
            # rate of the simulated window: compare runs by vehicles_per_hour, vehicles is a count of the window
            "vehicle_mix": m.get("vehicle_mix"), "vehicles_per_hour": m.get("vehicles_per_hour"),
            # vehicles queued (average) on the approaches this direction passes
            "queued_vehicles": self.direction_queue(dk),
            # traffic on the corridor road in this direction (all vehicles on it, not only the end-to-end ones):
            # veh/h and PCU/h arriving at each junction from the previous one, averaged over the roads; the
            # highest v/c of the approaches this direction passes (direction_road)
            "corridor_flow_veh_h": r_veh, "corridor_pcu": pcu_in(r_pcu, dur), "capacity_pcu": pcu_in(r_cap, dur),
            # the same per hour (PCU/h): average these over time, not corridor_pcu (PCU of a pcu_window_s window)
            "pcu_window_s": dur, "corridor_pcu_h": pcu_h(r_pcu), "capacity_pcu_h": pcu_h(r_cap),
            # v/c = corridor_pcu / capacity_pcu (capacity incl. the free-left turners = the approach's signalised v/c),
            # the v/c of the LOS rule: LOS F <=> vc_ratio > 1
            "vc_ratio": vc_shown, "saturation": vc_shown, "road_vc_ratio": road_vc,
            # the same traffic per minute of the simulated window, by vehicle class
            "flow_series": series_msg(dk.get("flow_series")),
            "travel_time_s": m.get("avg_travel_time_s"), "free_flow_travel_time_s": m.get("free_flow_travel_time_s"),
            "end_to_end_travel_time_s": m.get("end_to_end_travel_time_s", m.get("avg_travel_time_s")),
            "end_to_end_travel_time_index": m.get("end_to_end_travel_time_index", m.get("travel_time_index")),
            # percentiles of the whole trip
            "travel_time_p95_s": m.get("travel_time_p95_s"), "travel_time_index": m.get("travel_time_index"),
            "buffer_index": m.get("buffer_index"), "planning_time_index": t.get("planning_time_index"),
            "speed_pct_of_free_flow": t.get("speed_pct_of_free_flow"),
            # speed after the first signal (from its stop line to the end); end to end incl. the wait there
            "avg_speed_kmh": m.get("avg_speed_kmh"), "end_to_end_speed_kmh": m.get("end_to_end_speed_kmh"),
            # signal delay after the first signal (as the green wave); entry signal wait and whole trip on their own
            "avg_delay_s": dl, "entry_signal_delay_s": m.get("entry_signal_delay_s"), "end_to_end_delay_s": dl_all,
            "stopped_delay_s": m.get("stopped_delay_s"), "stops_per_vehicle": m.get("stops_per_vehicle"),
            "end_to_end_stopped_delay_s": m.get("end_to_end_stopped_delay_s", m.get("stopped_delay_s")),
            "end_to_end_stops_per_vehicle": m.get("end_to_end_stops_per_vehicle", m.get("stops_per_vehicle")),
            "total_delay_veh_hours": round(dl_all * n / 3600.0, 2) if (dl_all is not None and n) else None,
            "los": los, "end_to_end_los": m.get("end_to_end_los"),
            # why the LOS is F: oversaturated = a junction after the first is over capacity (signal_vc_ratio = vc_ratio
            # above 1, free-left traffic left out)
            "oversaturated": (vc_shown or 0) > 1.0,
            "signal_vc_ratio": sig_vc,
            # the corridor's own vehicles (end-to-end trips): arrivals on green at the junctions after the first, and the
            # share of them that drove from the first junction to the end without stopping
            "arrivals_on_green_pct": m.get("arrivals_on_green_pct"),
            "green_wave_efficiency_pct": m.get("green_wave_efficiency_pct"),
            # the signal timing alone: green band at free-flow speed and its share of the upstream green
            "green_band_s": m.get("green_band_s"), "signal_band_efficiency_pct": m.get("signal_band_efficiency_pct"),
            "emissions": dk.get("emissions"),
            # each junction for the corridor's own vehicles; approach_*: all traffic of that approach
            "junctions_passed": [dict(self.ref(p.get("junction")), stage=p.get("stage"), vc_ratio=p.get("vc_ratio"),
                                      corridor_vehicles=p.get("corridor_vehicles"),
                                      avg_delay_s=p.get("avg_control_delay_s"), los=p.get("los"),
                                      stopped_delay_s=p.get("stopped_delay_s"), stops_per_vehicle=p.get("stops_per_vehicle"),
                                      passed_without_stop_pct=p.get("passed_without_stop_pct"),
                                      arrivals_on_green_pct=p.get("arrivals_on_green_pct"),
                                      approach_avg_delay_s=p.get("approach_avg_control_delay_s", p.get("avg_control_delay_s")),
                                      approach_los=p.get("approach_los", p.get("los")))
                                 for p in dk.get("junctions_passed") or []],
            "roads": [self.road(lg) for lg in dk.get("legs") or []],
            "notes": dk.get("notes") or []}

    def direction_road(self, dk):
        """(veh/h, PCU/h, highest v/c, capacity PCU/h) of a corridor direction. Flow and PCU: the demand of the approach by which
        the direction enters each junction after the first, i.e. every vehicle arriving there on the corridor road
        from the previous junction (also those that joined or will leave the corridor; the junctions' side
        streets are left out), averaged over the roads of the direction; a corridor of one junction: its entry
        approach. v/c: the highest of the approaches the direction passes, the first junction's included. Capacity:
        of the same approaches as flow and PCU (saturation flow x effective green / cycle), averaged over the roads."""
        js = self.k.get("junctions") or {}
        passed = dk.get("junctions_passed") or []
        vc = [p["vc_ratio"] for p in passed if p.get("vc_ratio") is not None]
        sds = [((js.get(p.get("junction")) or {}).get("stages") or {}).get(p.get("stage")) or {} for p in passed]
        road = sds[1:] or sds[:1]
        # capacity of the approach for all the traffic on the road: its signal capacity, plus the free-left
        # turners that do not need its green (capacity / (1 - free-left PCU share)); so corridor PCU / capacity =
        # the approach's signalised v/c, and the corridor v/c, its LOS F (v/c > 1) and the PCU shown agree
        caps = [x["capacity_pcu_h"] / max(0.05, 1.0 - (x.get("free_left_share_pct") or 0.0) / 100.0)
                for x in road if x.get("capacity_pcu_h") is not None]
        cap = round(sum(caps) / len(caps), 1) if caps else None
        fs = dk.get("flow_series") or []
        dur = sum(b.get("duration_s") or 0 for b in fs)
        if dur > 0:
            # from the per-minute series, over the corridor's window: flow / pcu and flow_series always agree
            return (round(sum(b.get("vehicles") or 0 for b in fs) / dur * 3600.0, 1),
                    round(sum((b.get("pcu_per_hour") or 0) * (b.get("duration_s") or 0) for b in fs) / dur, 1),
                    max(vc) if vc else None, cap)
        # results without the series (older parser): the approaches' demand over each junction's own window
        veh = [x["demand_vph"] for x in road if x.get("demand_vph") is not None]
        pcu = [x["demand_pcu_h"] for x in road if x.get("demand_pcu_h") is not None]
        return (round(sum(veh) / len(veh), 1) if veh else None, round(sum(pcu) / len(pcu), 1) if pcu else None,
                max(vc) if vc else None, cap)

    def direction_queue(self, dk):
        """Vehicles queued (average) on the corridor road of a direction: at the downstream approach of each of its
        roads (the junctions after the first; a corridor of one junction: its entry approach), added - the same
        approaches as its corridor_pcu and its roads' queue lengths."""
        passed = dk.get("junctions_passed") or []
        q = [((((self.k.get("junctions") or {}).get(p.get("junction")) or {}).get("stages") or {})
              .get(p.get("stage")) or {}).get("avg_queued_vehicles") for p in (passed[1:] or passed[:1])]
        q = [x for x in q if x is not None]
        return round(sum(q), 1) if q else None

    def road(self, lg):
        """One road between two junctions of a corridor direction (the through traffic from one to the next)."""
        pr = lg.get("progression") or {}
        return {
            "from_junction_id": self.jid(lg.get("from_junction")), "from_junction": lg.get("from_junction"),
            "to_junction_id": self.jid(lg.get("to_junction")), "to_junction": lg.get("to_junction"),
            "road": lg.get("road_name"), "length_m": lg.get("road_distance_m"),
            "from_stage": pr.get("upstream_stage"), "to_stage": (lg.get("through") or "").split("->")[0] or None,
            "vehicles": lg.get("vehicles"),
            "travel_time_s": lg.get("avg_travel_time_s"), "free_flow_travel_time_s": lg.get("free_flow_travel_time_s"),
            "travel_time_p95_s": lg.get("travel_time_p95_s"), "travel_time_index": lg.get("travel_time_index"),
            "buffer_index": lg.get("buffer_index"), "planning_time_index": lg.get("planning_time_index"),
            "speed_pct_of_free_flow": lg.get("speed_pct_of_free_flow"), "avg_speed_kmh": lg.get("avg_speed_kmh"),
            "avg_delay_s": lg.get("avg_delay_s"), "stopped_delay_s": lg.get("stopped_delay_s"),
            "stops_per_vehicle": lg.get("stops_per_vehicle"), "los": lg.get("los"),
            "arrivals_on_green_pct": lg.get("arrivals_on_green_pct"), "platoon_ratio": lg.get("platoon_ratio"),
            "arrival_type": lg.get("arrival_type"),
            # corridor vehicles that reached the next junction without stopping; the signal timing alone (band)
            "green_wave_efficiency_pct": lg.get("green_wave_efficiency_pct"),
            "green_band_s": pr.get("avg_bandwidth_s"), "signal_band_efficiency_pct": pr.get("bandwidth_pct_of_upstream_green"),
            # signal coordination of the two junctions for this road (null: not measurable)
            "progression": {"progression_speed_kmh": pr.get("progression_speed_kmh"),
                            "progression_time_s": pr.get("progression_time_s"), "ideal_offset_s": pr.get("ideal_offset_s"),
                            "actual_offset_s": pr.get("avg_offset_s"), "offset_error_s": pr.get("avg_offset_error_s"),
                            "green_band_pct_of_cycle": pr.get("bandwidth_pct_of_cycle"), "cycles": pr.get("cycles")}
            if pr else None,
            "queue_storage_m": lg.get("queue_storage_m"), "avg_queue_length_m": lg.get("avg_queue_m"),
            "max_queue_length_m": lg.get("max_queue_m"),
            "max_queue_to_storage_ratio": lg.get("max_queue_storage_ratio"),
            "avg_queue_to_storage_ratio": lg.get("avg_queue_storage_ratio"),
            "time_queue_over_80pct_storage_pct": lg.get("time_queue_over_80pct_road_pct"),
            "emissions": lg.get("emissions"),
            "notes": lg.get("notes") or []}

    def junctions(self):
        """Every junction of the run, with the ATCS ids of its input message."""
        return [dict({"junction_id": self.jid(n), **self.controller(n), "simulation_id": (self.ids.get(n) or {}).get("simulation_id"),
                      "junction": n}, **self.junction(n)) for n in self.names()]

    def corridors(self):
        return [self.corridor(c) for c in self.r.get("corridors") or []]

    def names(self):
        return [j.get("junction_name") for j in self.r.get("junctions") or []]


# ---------------------------------------------------------------------------
# Simplified client-facing forecast format: {"forecast": [ {<one 5-minute slot>} ]}, with a short code per
# direction (NB/SB/EB/WB) instead of the full both_directions / directions / junctions blocks above.
# ---------------------------------------------------------------------------

COMPASS_CODE = {"northbound": "NB", "southbound": "SB", "eastbound": "EB", "westbound": "WB"}


def _s(v):
    """Stringifies a metric for the simplified format (None -> None, kept as JSON null, not the text "None")."""
    return None if v is None else str(v)


def _num(v, nd=1):
    """A metric rounded to nd decimals (None stays None)."""
    return None if v is None else round(float(v), nd)


def _pick(d, keys):
    return {k: (d or {}).get(k) for k in keys}


def window_vehicles(flow_veh_h, dur_s):
    """Vehicles in a window of dur_s seconds from a flow in veh/h (the corridor road's traffic in the window)."""
    return int(round(flow_veh_h * dur_s / 3600.0)) if flow_veh_h is not None and dur_s else None


def period_summary(window, cycles, title=None):
    """{time_range "HH:MM:SS - HH:MM:SS", duration_minutes, cycles_aggregated[, title]} of a message window."""
    try:
        a, b = datetime.fromisoformat(window["start"]), datetime.fromisoformat(window["end"])
        tr, dm = a.strftime("%H:%M:%S") + " - " + b.strftime("%H:%M:%S"), int(round((b - a).total_seconds() / 60.0))
    except (KeyError, TypeError, ValueError):
        tr, dm = None, None
    out = {"time_range": tr, "duration_minutes": dm, "cycles_aggregated": cycles}
    if title:
        out["title"] = title
    return out


FLOW_STATUS = {"A": "free", "B": "stable", "C": "stable", "D": "heavy", "E": "congested", "F": "congested"}


def flow_status(los):
    return FLOW_STATUS.get(str(los or "")[:1].upper())


# Meaning of the values in every format below (one rule for all messages):
#   vehicles                 vehicles that drove the whole corridor in that direction (both: the two added)
#   total_vehicles / total_flow_volume   all vehicles on the corridor road in the window (flow x window)
#   flow                     all vehicles on the corridor road, veh/h
#   pcu / pcu_demand / corridor_pcu      PCU on the corridor road in the window (junction pcu: all its approaches)
#   capacity_pcu             PCU the road's downstream approach(es) can take in the window (signal capacity, plus
#                            the free-left turners that do not need the green)
#   vc_ratio / saturation    pcu / capacity of the same block; LOS is F whenever it is above 1, else from the speed
#   *_h                      per hour; everything else: in the message window
#   travel time, delay, speed, stops, LOS, green wave: the corridor vehicles after the first signal

FORECAST_EMPTY_BAND = {"confidence_low": None, "confidence_high": None}   # no confidence band computed yet


def forecast_direction(d):
    dur = d.get("pcu_window_s")
    return {
        "travel_time_sec": _s(d.get("travel_time_s")),
        "signal_delay": _s(d.get("avg_delay_s")),
        "speed_kmh": _s(d.get("avg_speed_kmh")),
        "green_wave": _s(d.get("green_wave_efficiency_pct")),
        "queue_length": _s(d.get("queued_vehicles")),                 # vehicles queued on its approaches (average)
        "total_flow_volume": _s(window_vehicles(d.get("corridor_flow_veh_h"), dur)),
        "overall_los": d.get("los"),
        "pcu": _s(d.get("corridor_pcu")),
        **FORECAST_EMPTY_BAND,
        "saturation": _s(d.get("vc_ratio")),
        "flow": _s(d.get("corridor_flow_veh_h")),
    }


def forecast_junction(j):
    # stages: one entry per stage (approach), keyed s1, s2, ... as the junction's own values: pcu = its PCU demand in
    # the window (as the junction pcu), flow = its demand veh/h (as the junction flow), saturation = its v/c
    stages = {str(st.get("stage") or "").lower(): {"pcu": _s(st.get("demand_pcu")), "flow": _s(st.get("demand_veh_h")),
                                                   "saturation": _s(st.get("vc_ratio"))}
              for st in j.get("stages") or [] if st.get("stage")}
    return {"junction_name": j.get("junction"), "flow": _s(j.get("demand_veh_h")), "pcu": _s(j.get("demand_pcu")),
            "delay": _s(j.get("avg_delay_s")), "saturation": _s(j.get("vc_ratio")), "los": j.get("los"),
            "stages": [stages] if stages else []}


def simple_forecast_slot(slot, c, js):
    """The forecast-simulation "forecast" element (format of the ATCS Live Prediction): slot (start_ms / end_ms),
    c (Metrics.corridor) and js (Metrics.junctions of the corridor)."""
    fmt = lambda ms: datetime.fromtimestamp(ms / 1000.0, tz=IST).strftime("%Y-%m-%d %H:%M:%S") if ms else None  # noqa: E731
    bd, dirs = c.get("both_directions") or {}, c.get("directions") or []
    blocks = [forecast_direction(d) for d in dirs]

    def tot(k):
        vals = [float(b[k]) for b in blocks if b[k] is not None]
        return sum(vals) if vals else None
    qs, vol = tot("queue_length"), tot("total_flow_volume")
    return {
        "from": fmt(slot.get("start_ms")), "to": fmt(slot.get("end_ms")), "interval": "5mins",
        "travel_time_sec": _s(bd.get("travel_time_s")),
        "signal_delay": _s(bd.get("avg_delay_s")),
        "speed_kmh": _s(bd.get("avg_speed_kmh")),
        "green_wave": _s(bd.get("green_wave_efficiency_pct")),
        "queue_length": _s(_num(qs)),                                  # the two directions added
        "total_flow_volume": _s(int(vol) if vol is not None else None),
        "overall_los": bd.get("los"),
        "direction": [{COMPASS_CODE.get(d.get("direction"), d.get("direction")): b} for d, b in zip(dirs, blocks)],
        "pcu": _s(bd.get("corridor_pcu")),
        **FORECAST_EMPTY_BAND,
        "saturation": _s(bd.get("vc_ratio")),
        "flow": _s(bd.get("corridor_flow_veh_h")),
        "avarage_delay": _s(bd.get("avg_delay_s")),
        "junctions": [forecast_junction(j) for j in js],
    }


# ---------------------------------------------------------------------------
# corridor-performance (5-minute data), junction-performance and scenario-simulation: the ATCS formats, only their keys
# ---------------------------------------------------------------------------

EMISSIONS_6 = ("co_g_h", "nox_g_h", "pm_g_h", "co2_kg_h", "fuel_l_h", "idling_co2_pct")
EMISSIONS_8 = ("co2_kg_h", "fuel_l_h", "nox_g_h", "co_g_h", "pm_g_h", "hc_g_h", "idling_co2_pct", "vehicle_km_h")
SCENARIO_EMISSIONS = EMISSIONS_6
PERF_PROGRESSION = ("cycles", "ideal_offset_s", "actual_offset_s", "offset_error_s", "progression_time_s",
                    "progression_speed_kmh", "green_band_pct_of_cycle")
SCENARIO_PROGRESSION = ("ideal_offset_s", "actual_offset_s", "offset_error_s")


def _emis(e, keys):
    return _pick(e, keys) if e else None


def road_queue(roads):
    """Queue on the corridor road(s) of a direction, from its roads (each road: the queue at its downstream
    approach): (total of the roads' average queues m, their average m, longest queue m, storage m)."""
    avg = [r["avg_queue_length_m"] for r in roads if r.get("avg_queue_length_m") is not None]
    mx = [r["max_queue_length_m"] for r in roads if r.get("max_queue_length_m") is not None]
    sto = [r["queue_storage_m"] for r in roads if r.get("queue_storage_m") is not None]
    return (_num(sum(avg)) if avg else None, _num(sum(avg) / len(avg)) if avg else None,
            _num(max(mx)) if mx else None, _num(sum(sto)) if sto else None)


def queue_fields(d, storage=True):
    """queued_vehicles, total_queue_length_meters, avg_queue_length_meters, queue_analytics of a direction."""
    tot, avg, mx, sto = road_queue(d.get("roads") or [])
    qa = {"source": "roads", "total_queue_length_meters": tot, "avg_queue_length_meters": avg, "max_queue_meters": mx}
    if storage:
        qa["queue_storage_m"] = sto
    qa["total_queued_vehicles"] = d.get("queued_vehicles")
    return {"queued_vehicles": d.get("queued_vehicles"), "total_queue_length_meters": tot,
            "avg_queue_length_meters": avg, "queue_analytics": qa}


def _sum(vals):
    vals = [v for v in vals if v is not None]
    return _num(sum(vals)) if vals else None


def corridor_performance_message(head, window, c, cycles, warnings):
    """corridor-performance of a 5-minute run (Metrics.corridor c) in the ATCS format; head: type, status,
    request_id, timestamp."""
    bd, dirs = c.get("both_directions") or {}, c.get("directions") or []

    def road(r):
        q = r.get("avg_queue_length_m")
        return {"road": r.get("road"), "from_junction": r.get("from_junction"),
                "from_junction_id": r.get("from_junction_id"), "to_junction": r.get("to_junction"),
                "to_junction_id": r.get("to_junction_id"),
                "from_stage": r.get("from_stage"), "to_stage": r.get("to_stage"), "length_m": r.get("length_m"),
                "vehicles": r.get("vehicles"), "los": r.get("los"), "avg_delay_s": r.get("avg_delay_s"),
                "avg_speed_kmh": r.get("avg_speed_kmh"), "travel_time_s": r.get("travel_time_s"),
                "free_flow_travel_time_s": r.get("free_flow_travel_time_s"),
                "travel_time_index": r.get("travel_time_index"),
                "speed_pct_of_free_flow": r.get("speed_pct_of_free_flow"),
                "arrivals_on_green_pct": r.get("arrivals_on_green_pct"),
                "avg_queue_length_m": q, "max_queue_length_m": r.get("max_queue_length_m"),
                "queue_length_meters": q, "queue_length_m": q, "queue_storage_m": r.get("queue_storage_m"),
                "green_wave_efficiency_pct": r.get("green_wave_efficiency_pct"),
                "green_band_s": r.get("green_band_s"),
                "emissions": _emis(r.get("emissions"), EMISSIONS_8),
                "progression": _pick(r["progression"], PERF_PROGRESSION) if r.get("progression") else None}

    def direction(d):
        code = COMPASS_CODE.get(d.get("direction"), d.get("direction"))
        return {
            "direction": d.get("direction"), "dir_code": code, "route_key": code,
            "from_junction": d.get("from_junction"), "from_junction_id": d.get("from_junction_id"),
            "to_junction": d.get("to_junction"), "to_junction_id": d.get("to_junction_id"),
            "entry_stage": d.get("entry_stage"), "exit_stage": d.get("exit_stage"),
            "length_m": d.get("length_m"),
            "vehicles": d.get("vehicles"),
            "total_vehicles": window_vehicles(d.get("corridor_flow_veh_h"), d.get("pcu_window_s")),
            "travel_time_s": d.get("travel_time_s"), "avg_delay_s": d.get("avg_delay_s"),
            "avg_speed_kmh": d.get("avg_speed_kmh"), "green_wave_efficiency_pct": d.get("green_wave_efficiency_pct"),
            "corridor_pcu": d.get("corridor_pcu"), "capacity_pcu": d.get("capacity_pcu"),
            "pcu_demand": d.get("corridor_pcu"), "vc_ratio": d.get("vc_ratio"),
            "los": d.get("los"), "level_of_service": d.get("los"),
            **queue_fields(d),
            # how well the offsets let a platoon through (green band / upstream green), from the signal timing
            "progression_efficiency_pct": d.get("signal_band_efficiency_pct"),
            "green_band_s": d.get("green_band_s"),
            "stopped_delay_s": d.get("stopped_delay_s"), "stops_per_vehicle": d.get("stops_per_vehicle"),
            "free_flow_travel_time_s": d.get("free_flow_travel_time_s"),
            "speed_pct_of_free_flow": d.get("speed_pct_of_free_flow"),
            "travel_time_index": d.get("travel_time_index"),
            "arrivals_on_green_pct": d.get("arrivals_on_green_pct"),
            "notes": d.get("notes") or [],
            "roads": [road(r) for r in d.get("roads") or []],
            "junctions_passed": [{"junction": p.get("junction"), "junction_id": p.get("junction_id"),
                                  "stage": p.get("stage"), "los": p.get("los"), "vc_ratio": p.get("vc_ratio"),
                                  "avg_delay_s": p.get("avg_delay_s")} for p in d.get("junctions_passed") or []],
        }

    out_dirs = [direction(d) for d in dirs]
    tv = [x["total_vehicles"] for x in out_dirs if x["total_vehicles"] is not None]
    lengths = [d.get("length_m") for d in dirs if d.get("length_m")]
    return dict(head, **{
        "corridor_id": c.get("corridor_id"), "corridor_name": c.get("corridor"),
        "total_corridor_length_m": max(lengths) if lengths else None,
        "window": window,
        "period_summary": period_summary(window or {}, cycles, "5-minute corridor performance"),
        "both_directions": {
            "direction": "BOTH", "los": bd.get("los"), "vehicles": bd.get("vehicles"),
            "total_vehicles": sum(tv) if tv else None,
            "travel_time_s": bd.get("travel_time_s"), "avg_delay_s": bd.get("avg_delay_s"),
            "avg_speed_kmh": bd.get("avg_speed_kmh"), "green_wave_efficiency_pct": bd.get("green_wave_efficiency_pct"),
            "corridor_pcu": bd.get("corridor_pcu"), "combined_capacity_pcu": bd.get("combined_capacity_pcu"),
            "pcu_demand": bd.get("corridor_pcu"), "capacity_pcu": bd.get("combined_capacity_pcu"),
            "vc_ratio": bd.get("vc_ratio"),
            "queued_vehicles": _sum(d.get("queued_vehicles") for d in dirs),
            "stopped_delay_s": bd.get("stopped_delay_s"), "stops_per_vehicle": bd.get("stops_per_vehicle"),
            "green_band_s": bd.get("green_band_s"), "flow_status": flow_status(bd.get("los")),
            "emissions": _emis(bd.get("emissions"), EMISSIONS_8)},
        "directions": out_dirs,
        "junctions": [{"junction": j.get("junction"), "junction_id": j.get("junction_id")} for j in c.get("junctions") or []],
        "warnings": warnings})


JP_STAGE = ("stage", "road", "approach", "arrives_from", "lanes", "lane_width_m", "green_s", "amber_s", "vc_ratio", "los",
            "avg_delay_s", "avg_queue_length_m", "max_queue_length_m", "avg_queued_vehicles", "demand_veh_h",
            "throughput_veh_h", "free_left_flow_veh_per_hr", "saturation_flow_pcu_per_hr", "turn_split_pct", "free_left",
            "vehicle_mix")
DATA_QUALITY = ("boundary_match_pct", "internal_match_pct")
JP_MIX = ("car", "two_wheeler", "auto", "bus", "truck")              # junction vehicle_mix, in the format's order
JP_STAGE_MIX = ("bus", "car", "auto", "truck", "two_wheeler")        # stage vehicle_mix, in the format's order


def junction_capacity_h(stages):
    """Capacity of a junction (PCU/h): the sum of its approaches' capacity, free-left turners included (signal capacity
    / (1 - free-left share)), so the junction's vc_ratio = pcu / capacity_pcu is the volume-weighted v/c of its
    stages (each stage: vc_ratio = its PCU / its capacity, the same rule as the corridor v/c)."""
    caps = []
    for s in stages:
        if s.get("capacity_pcu_h") is None:
            continue
        fl = (s.get("free_left") or {}).get("share_of_approach_pcu_pct") or 0.0
        caps.append(s["capacity_pcu_h"] / max(0.05, 1.0 - fl / 100.0))
    return sum(caps) if caps else None


def junction_geometry(name, manifest=None):
    """Survey data of a junction for the junction-performance format: {"latitude", "longitude", "stages": {stage:
    {approach, arrives_from, lane_width_m, free_left, turn_split_pct}}} from junction_info.json, and turn_split_pct
    from the run's fitted turning shares (model_manifest.json: demand.turning_ratios + movements; the free-left turn
    counts as left). Missing data -> None."""
    ji = vmb.load_json(os.path.join(BASE_DIR, CFG.get("junction_info", "junction_info.json"))).get("junctions") or {}
    jd = ji.get(name) or {}
    ncfg, cap, out = CFG.get("network") or {}, CFG.get("capacity") or {}, {}
    tr = ((manifest or {}).get("demand") or {}).get("turning_ratios") or {}
    mv = (manifest or {}).get("movements") or {}
    for s, st in (jd.get("stages") or {}).items():
        side = str(st.get("approach_direction") or "").strip().lower() or None
        lanes, w = st.get("inbound_lanes"), st.get("curb_to_curb_width_m")
        lw = None
        if lanes and w:
            mid = float(cap.get("median_width_m", 1.0)) if st.get("has_median") else float(cap.get("centre_line_width_m", 0.3))
            lw = (float(w) - mid) / 2.0 / float(lanes)
            lw = round(min(float(ncfg.get("max_lane_width_m", 4.5)), max(float(ncfg.get("min_lane_width_m", 3.0)), lw)), 2)
        typ = str(st.get("free_left_type") or "").lower()
        fl = {"to_stage_id": st.get("free_left_to_stage"),
              "has_raised_island": "island" in typ and "no raised island" not in typ} if st.get("free_left") else None
        split, acc = None, {"left": 0.0, "straight": 0.0, "right": 0.0}
        for to, x in (tr.get(f"{name}|{s}") or {}).items():
            key = {"left": "left", "through": "straight", "right": "right"}.get((mv.get(f"{name}|{s}|{to}") or {}).get("turn"))
            if key:
                acc[key] += float(x)
        if sum(acc.values()) > 0:
            tot = sum(acc.values())
            split = {k: int(round(100.0 * v / tot)) for k, v in acc.items()}
        out[s] = {"approach": side, "arrives_from": side, "lane_width_m": lw, "free_left": fl, "turn_split_pct": split}
    return {"latitude": jd.get("latitude"), "longitude": jd.get("longitude"), "stages": out}


def junction_block(j, cycle_id, geo=None):
    """One junction of a junction-performance message (Metrics.junction j with its ids). pcu, capacity_pcu and
    vehicle_mix are the window's (pcu = the PCU of vehicle_mix); demand_pcu_h is the same demand per hour."""
    st = j.get("stages") or []
    cap = pcu_in(junction_capacity_h(st), j.get("pcu_window_s"))
    pcu = j.get("demand_pcu")                             # PCU arriving at all its approaches in the window
    vc = vc_of(pcu, cap)
    mixes = [s.get("vehicle_mix") for s in st if s.get("vehicle_mix")]
    mix = {c: sum(m.get(c) or 0 for m in mixes) for c in JP_MIX} if mixes else None
    stages = []
    gs = (geo or {}).get("stages") or {}
    for s in st:
        g = gs.get(s.get("stage")) or {}
        b = _pick(dict(s, **dict(g, approach=g.get("approach") or s.get("approach")),
                       free_left_flow_veh_per_hr=(s.get("free_left") or {}).get("flow_veh_h"),
                       saturation_flow_pcu_per_hr=s.get("saturation_flow_pcu_h")), JP_STAGE)
        b["free_left"] = g.get("free_left")
        if s.get("vehicle_mix"):
            b["vehicle_mix"] = {c: s["vehicle_mix"].get(c) or 0 for c in JP_STAGE_MIX}
        stages.append(b)
    return {
        "junction_id": j.get("junction_id"),
        "junction_controller_id": j.get("junction_controller_id") or j.get("junction_id"),
        "junction_name": j.get("junction"), "junction": j.get("junction"), "cycle_id": cycle_id,
        "pcu": pcu, "capacity_pcu": cap,
        "vc_ratio": vc, "saturation_pct": int(round(vc * 100)) if vc is not None else None,
        "los": j.get("los"), "level_of_service": j.get("los"),
        "avg_queue_length_m": j.get("avg_queue_length_m"), "max_queue_length_m": j.get("max_queue_length_m"),
        "vehicle_mix": mix,
        "overall_junction_performance": {
            "overall_degree_of_saturation_vc": vc, "level_of_service_los": j.get("los"),
            "average_control_delay_sec_veh": j.get("avg_delay_s"),
            "capacity_pcu": cap,
            "demand_pcu_h": j.get("demand_pcu_h")},       # per hour (pcu x 3600 / window), for flow-rate averages
        "cycle_s": j.get("cycle_s"),                      # average cycle length measured in the run
        "latitude": (geo or {}).get("latitude"), "longitude": (geo or {}).get("longitude"),
        "stages": stages,
    }


def junction_performance_message(head, window, j, network, warnings, manifest=None):
    """junction-performance of one junction of a 5-minute run in the ATCS format (junctions: a list of one);
    head: type, status, request_id, timestamp."""
    return dict(head, **{
        "report_title": "Junction Performance Feed",
        "window": window,
        "period_summary": period_summary(window or {}, j.get("cycles")),
        "junctions": [junction_block(j, head.get("request_id"), junction_geometry(j.get("junction"), manifest))],
        "network": {"data_quality": _pick((network or {}).get("data_quality"), DATA_QUALITY)},
        "warnings": warnings})


def scenario_both(bd, dirs, full=True):
    """both_directions of scenario-simulation (full: the top-level block; else: the corridors[] block)."""
    out = {"direction": "BOTH", "los": bd.get("los"), "vehicles": bd.get("vehicles"),
           "travel_time_s": bd.get("travel_time_s"), "avg_delay_s": bd.get("avg_delay_s"),
           "avg_speed_kmh": bd.get("avg_speed_kmh"), "green_wave_efficiency_pct": bd.get("green_wave_efficiency_pct"),
           "corridor_pcu": bd.get("corridor_pcu"), "combined_capacity_pcu": bd.get("combined_capacity_pcu")}
    if full:
        out["pcu_demand"] = bd.get("corridor_pcu")
    out.update(capacity_pcu=bd.get("combined_capacity_pcu"), vc_ratio=bd.get("vc_ratio"),
               queued_vehicles=_sum(d.get("queued_vehicles") for d in dirs),
               stops_per_vehicle=bd.get("stops_per_vehicle"), green_band_s=bd.get("green_band_s"))
    if full:
        out["vehicle_mix"] = bd.get("vehicle_mix")
    out["emissions"] = _emis(bd.get("emissions"), EMISSIONS_8)
    return out


def scenario_road(r, full=True):
    q = r.get("avg_queue_length_m")
    if not full:
        return {"road": r.get("road"), "avg_queue_length_m": q, "emissions": _emis(r.get("emissions"), EMISSIONS_8)}
    return {"road": r.get("road"), "from_junction": r.get("from_junction"), "to_junction": r.get("to_junction"),
            "from_stage": r.get("from_stage"), "to_stage": r.get("to_stage"), "length_m": r.get("length_m"),
            "los": r.get("los"), "avg_delay_s": r.get("avg_delay_s"), "avg_speed_kmh": r.get("avg_speed_kmh"),
            "avg_queue_length_m": q, "max_queue_length_m": r.get("max_queue_length_m"),
            "queue_length_meters": q, "queue_length_m": q, "emissions": _emis(r.get("emissions"), EMISSIONS_8),
            "progression": _pick(r["progression"], SCENARIO_PROGRESSION) if r.get("progression") else None}


def scenario_direction(d, full=True):
    """directions[] of scenario-simulation (full: the top-level list; else: the corridors[] list)."""
    code = COMPASS_CODE.get(d.get("direction"), d.get("direction"))
    roads = d.get("roads") or []
    if not full:
        return {"direction": d.get("direction"), "dir_code": code, "los": d.get("los"), "vehicles": d.get("vehicles"),
                "travel_time_s": d.get("travel_time_s"), "avg_delay_s": d.get("avg_delay_s"),
                "avg_speed_kmh": d.get("avg_speed_kmh"), "green_wave_efficiency_pct": d.get("green_wave_efficiency_pct"),
                "corridor_pcu": d.get("corridor_pcu"), "capacity_pcu": d.get("capacity_pcu"),
                "vc_ratio": d.get("vc_ratio"), "queued_vehicles": d.get("queued_vehicles"),
                "roads": [scenario_road(r, full=False) for r in roads]}
    return {"direction": d.get("direction"), "dir_code": code, "route_key": code, "los": d.get("los"),
            "vehicles": d.get("vehicles"), "travel_time_s": d.get("travel_time_s"), "avg_delay_s": d.get("avg_delay_s"),
            "avg_speed_kmh": d.get("avg_speed_kmh"), "stops_per_vehicle": d.get("stops_per_vehicle"),
            "green_band_s": d.get("green_band_s"), "green_wave_efficiency_pct": d.get("green_wave_efficiency_pct"),
            "pcu_demand": d.get("corridor_pcu"), "corridor_pcu": d.get("corridor_pcu"),
            "capacity_pcu": d.get("capacity_pcu"), "vc_ratio": d.get("vc_ratio"),
            **queue_fields(d, storage=False),
            "from_junction": d.get("from_junction"), "from_junction_id": d.get("from_junction_id"),
            "to_junction": d.get("to_junction"), "to_junction_id": d.get("to_junction_id"),
            "vehicle_mix": d.get("vehicle_mix"),
            "roads": [scenario_road(r) for r in roads]}


def scenario_corridor(c):
    """corridors[] element of scenario-simulation: both_directions and directions with the full key set, the same as
    the top-level blocks (the ATCS run results page reads corridors[0]: vehicle mix, per-direction stops, roads with
    from/to, length, LOS, delay, speed and offsets - bug T8-09)."""
    dirs = c.get("directions") or []
    return {"corridor_id": c.get("corridor_id"), "corridor": c.get("corridor"),
            "both_directions": scenario_both(c.get("both_directions") or {}, dirs, full=True),
            "directions": [scenario_direction(d, full=True) for d in dirs]}


SCENARIO_NETWORK = ("avg_speed_kmh", "avg_delay_s", "avg_travel_time_s", "stopped_delay_s", "stops_per_vehicle",
                    "junction_los", "junction_avg_delay_s", "vehicles_completed", "vehicles_unable_to_enter",
                    "vehicles_in_network_at_end", "total_delay_veh_hours", "total_distance_veh_km",
                    "total_travel_time_veh_hours", "total_stopped_delay_veh_hours", "flow_status", "emissions")


SC_MIX = ("car", "two_wheeler", "auto", "bus", "truck")     # vehicle_mix order of the scenario format


def scenario_stage(s, g):
    """One stage of a scenario-simulation junction (s: Metrics.stage, g: junction_geometry stage) and its replay copy."""
    mix = {c: (s.get("vehicle_mix") or {}).get(c) or 0 for c in SC_MIX} if s.get("vehicle_mix") else None
    res = {"los": s.get("los"), "vc_ratio": s.get("vc_ratio"), "avg_delay_sec": s.get("avg_delay_s"),
           "avg_queue_m": s.get("avg_queue_length_m"), "max_queue_m": s.get("max_queue_length_m"),
           "throughput_veh_per_hr": s.get("throughput_veh_h")}
    common = {"lanes": s.get("lanes"), "lane_width_m": g.get("lane_width_m")}
    tail = {"arrivals_veh_per_hr": s.get("demand_veh_h"),
            "free_left_flow_veh_per_hr": (s.get("free_left") or {}).get("flow_veh_h"),
            "saturation_flow_pcu_per_hr": s.get("saturation_flow_pcu_h"), "turn_split_pct": g.get("turn_split_pct")}
    full = dict({"stage": s.get("stage"), "stage_id": s.get("stage")}, **common,
                green_s=s.get("green_s"), amber_s=s.get("amber_s"), **tail,
                los=s.get("los"), vc_ratio=s.get("vc_ratio"), avg_delay_s=s.get("avg_delay_s"),
                avg_queue_length_m=s.get("avg_queue_length_m"), max_queue_length_m=s.get("max_queue_length_m"),
                throughput_veh_h=s.get("throughput_veh_h"), avg_queued_vehicles=s.get("avg_queued_vehicles"),
                vehicle_mix=mix, result=res)
    replay = dict({"stage_id": s.get("stage")}, **common, green_sec=s.get("green_s"), amber_sec=s.get("amber_s"),
                  **tail, vehicle_mix=mix, result=dict(res))
    return full, replay


def scenario_junctions(js, order, manifest):
    """junctions[] and replay.junctions[] of scenario-simulation. position = order along the corridor (1 = first);
    pcu / vc_ratio as in junction-performance (pcu in the window, vc_ratio = pcu / capacity incl. free-left)."""
    pos = {n: i + 1 for i, n in enumerate(order)}
    js = sorted(js, key=lambda j: pos.get(j.get("junction"), 99))
    out, rep_out = [], []
    for k, j in enumerate(js, start=1):
        geo = junction_geometry(j.get("junction"), manifest)
        gs = geo.get("stages") or {}
        st = j.get("stages") or []
        cap = pcu_in(junction_capacity_h(st), j.get("pcu_window_s"))
        pcu = j.get("demand_pcu")
        vc = vc_of(pcu, cap)
        pairs = [scenario_stage(s, gs.get(s.get("stage")) or {}) for s in st]
        n = pos.get(j.get("junction"), k)
        out.append({"junction_id": j.get("junction_id"),
                    "junction_controller_id": j.get("junction_controller_id") or j.get("junction_id"),
                    "junction_name": j.get("junction"), "junction": j.get("junction"), "position": n,
                    "cycle_s": j.get("cycle_s"), "pcu": pcu, "vc_ratio": vc, "los": j.get("los"),
                    "level_of_service": j.get("los"), "avg_delay_s": j.get("avg_delay_s"),
                    "avg_queue_length_m": j.get("avg_queue_length_m"), "max_queue_length_m": j.get("max_queue_length_m"),
                    "throughput_veh_h": j.get("throughput_veh_h"), "demand_veh_h": j.get("demand_veh_h"),
                    "stages": [a for a, _ in pairs]})
        rep_out.append({"junction_id": j.get("junction_id"), "junction_name": j.get("junction"), "position": n,
                        "cycle_sec": j.get("cycle_s"),
                        "summary": {"los": j.get("los"), "vc_ratio": vc, "pcu": pcu, "avg_delay_sec": j.get("avg_delay_s"),
                                    "avg_queue_m": j.get("avg_queue_length_m"), "max_queue_m": j.get("max_queue_length_m")},
                        "stages": [b for _, b in pairs]})
    return out, rep_out


def scenario_message(head, window, msg, manifest=None):
    """scenario-simulation in the ATCS format from the full message (after the scaling of a partly simulated
    period): head (type .. corridor_id), window (the simulated part), msg (network, junctions, corridors, warnings,
    extrapolation). A partly simulated period: window and period_summary are the requested period, as its counts."""
    cors = msg.get("corridors") or []
    main = next((c for c in cors if c.get("corridor_id") == head.get("corridor_id")), cors[0] if cors else {})
    ex = msg.get("extrapolation") or {}
    window = {k: ex["requested_window"].get(k) for k in ("start", "end")} if ex.get("requested_window") else window
    js = msg.get("junctions") or []
    cyc = max([j["cycles"] for j in js if j.get("cycles") is not None] or [None]) if js else None
    net = dict(msg.get("network") or {})
    n_veh = (net.get("vehicles_completed") or 0) + (net.get("vehicles_in_network_at_end") or 0)
    net["avg_travel_time_s"] = _num(net["total_travel_time_veh_hours"] * 3600.0 / n_veh) \
        if net.get("total_travel_time_veh_hours") is not None and n_veh else None
    net["flow_status"] = flow_status(net.get("junction_los"))
    net = _pick(net, SCENARIO_NETWORK)
    net["emissions"] = _emis(net.get("emissions"), EMISSIONS_6)
    order = [x.get("junction") for x in (main.get("junctions") or [])] or [j.get("junction") for j in js]
    jout, jrep = scenario_junctions(js, order, manifest)
    sim_w = msg.get("window") or {}
    try:
        dur = int(round((datetime.fromisoformat(window["end"]) - datetime.fromisoformat(window["start"])).total_seconds()))
    except (KeyError, TypeError, ValueError):
        dur = None
    return dict(head, **{
        "corridor": main.get("corridor") or head.get("corridor"), "window": window,
        "period_summary": period_summary(window or {}, cyc, "Scenario simulation result"),
        "network": net,
        "both_directions": scenario_both(main.get("both_directions") or {}, main.get("directions") or []),
        "directions": [scenario_direction(d) for d in main.get("directions") or []],
        "corridors": [scenario_corridor(c) for c in cors],
        "junctions": jout,
        "replay": {"window_start": (window or {}).get("start"), "window_end": (window or {}).get("end"),
                   "duration_sec": dur, "network_los": net.get("junction_los"), "junctions": jrep},
        "warnings": msg.get("warnings") or []})


def kill_tree(proc):
    """Stops a run started by this worker (the runner and the Vissim process it started)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


class Job:
    """One request: inputs -> Vissim run (vissim_scenario_runner.py all) -> response message."""

    def __init__(self, body, props=None, redelivered=False, mode="request"):
        self.body, self.props, self.redelivered, self.mode = body, props, redelivered, mode
        self.received = now()
        try:
            self.raw, self.parse_error = json.loads(body.decode("utf-8-sig")), None
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            self.raw, self.parse_error = None, f"the request is not valid JSON: {e}"
        self.rid = request_id_of(self.raw, props, body)
        self.dir = os.path.join(QUEUE_DIR, safe_id(self.rid))
        self.network, self.inputs, self.warnings = None, [], []
        self.skipped = []          # collected batches: junctions whose data could not be read (simulated without them)
        self.run_id = self.run_dir = self.started = None
        self.proc = None
        self.forecast_slot = None
        self.viewer = self.viewer_expires = None   # 3D replay message for the viewer queue (viewer.delivery 'queue')
        rq = self.raw.get("reply_queue") if isinstance(self.raw, dict) else None
        self.reply_queue = rq if mode == "forecast_request" and isinstance(rq, str) and rq.strip() else None

    # ---- messages
    def message(self, typ, status):
        if typ == "vissim-simulation-result":          # result of a direct request
            return {"type": typ, "mode": self.mode, "status": status, "request_id": self.rid,
                    "timestamp": now().isoformat(timespec="seconds")}
        return {"type": typ, "schema_version": SCHEMA_VERSION, "mode": self.mode, "status": status, "request_id": self.rid,
                "network": {k: v for k, v in self.network.items() if k != "arg"} if self.network else None,
                "timestamp": now().isoformat(timespec="seconds")}

    def ack_message(self):
        m = self.message("vissim-simulation-ack", "executing")
        m.update({"run_id": self.run_id, "inputs": self.inputs,
                  "message": f"PTV Vissim is simulating {len(self.network['junctions'])} junction(s)"})
        return m

    def scenario_acks(self):
        """Scenario runs (queue_worker.scenario_ack): one "simulation-ack" per junction controller when the run starts,
        on the scenario result queue."""
        if self.mode != "scenario" or not SCENARIO_ACK:
            return []
        return [{"type": "simulation-ack", "scenario_id": self.rid, "status": "started",
                 "junction_controller_id": i.get("junction_controller_id"), "message": "simulation started"}
                for i in self.inputs]

    def window(self, names):
        """Window of the recorded data of these junctions (their input messages; data without one: the part simulated)."""
        ins = [i for i in self.inputs if i["junction"] in names]
        s, e = [i["window_start"] for i in ins if i.get("window_start")], [i["window_end"] for i in ins if i.get("window_end")]
        return {"start": min(s) if s else None, "end": max(e) if e else None}

    def failed(self, stage, text, log_tail=None):
        """[(kind, message)] of a run that could not be simulated, in the format of its feed. 5-minute data: one
        failed junction-performance message per junction of the batch."""
        err, ts = {"stage": stage, "message": text}, now().isoformat(timespec="seconds")
        items = [it for it in ((self.raw if isinstance(self.raw, dict) else {}).get("junctions") or []) if isinstance(it, dict)]
        if self.mode == "periodic":
            return [("junction", {"type": "junction-performance", "status": "failed", "junction_id": it.get("junction_id"),
                                  "simulation_id": it.get("simulation_id"), "junction": it.get("junction"),
                                  "request_id": self.rid, "timestamp": ts, "error": err,
                                  "warnings": [w for w in self.warnings if it.get("junction") and it["junction"] in w]})
                    for it in items or [{}]]
        if self.mode == "scenario":
            m = {"type": "scenario-simulation", "status": "failed", "scenario_id": self.rid,
                 **({"run_id": self.raw["run_id"]} if isinstance(self.raw, dict) and self.raw.get("run_id") else {}),
                 "timestamp": ts}
        elif self.mode == "forecast":
            slot = (self.forecast_slot or {}).get("slot_id") or next(
                (it["forecast"].get("slot_id") for it in items if isinstance(it.get("forecast"), dict)), None)
            m = {"type": "forecast-simulation", "status": "failed", "slot_id": slot, "request_id": self.rid, "timestamp": ts}
            if config_corridors():           # one failed message per corridor, like the completed ones
                return [("result", dict(m, corridor_id=cid, corridor=name, warnings=self.warnings, error=err))
                        for cid, name, _ in config_corridors()]
        elif self.mode == "forecast_request":
            raw = self.raw if isinstance(self.raw, dict) else {}
            m = {"type": "forecast-response", "status": "failed", "forecast_id": raw.get("forecast_id"),
                 "slot_id": (self.forecast_slot or {}).get("slot_id"), "request_id": self.rid, "timestamp": ts,
                 "corridor_id": raw.get("corridor_id"), "corridor": raw.get("corridor")}
        else:
            m = self.message("vissim-simulation-result", "failed")
        m.update({"warnings": self.warnings, "error": err})
        return [("result", m)]

    def run_info(self):
        exe = vmb.vissim_paths(CFG)[0]
        fin = now()
        return {"run_id": self.run_id, "simulator": os.path.basename(os.path.dirname(os.path.dirname(exe))) or "PTV Vissim",
                "demand_mode": getattr(self, "demand_mode", None), "worker_host": socket.gethostname(),
                "received_at": self.received.isoformat(timespec="seconds"),
                "started_at": self.started.isoformat(timespec="seconds") if self.started else None,
                "finished_at": fin.isoformat(timespec="seconds"),
                "duration_s": round((fin - self.started).total_seconds(), 1) if self.started else None}

    # ---- stages
    def execute(self, on_ack=None):
        """prepare -> ack -> simulate -> the messages to publish, [(kind, message)] with kind 'result', 'junction' or
        'corridor' (completed / failed), stored as response.json."""
        try:
            self.prepare()
            if on_ack:
                on_ack(self.ack_message())
            out = self.simulate()
        except RequestError as e:
            out = self.failed(e.stage, str(e), e.log_tail)
        except Exception as e:
            traceback.print_exc()
            out = self.failed("worker", f"{type(e).__name__}: {e}")
        self.save(out)
        keep_forecast_results(self, out)          # forecast slots: for instant forecast-request answers
        return out

    def stored_response(self):
        """The messages of a redelivered request that was already simulated (the connection was lost)."""
        p, q = os.path.join(self.dir, "response.json"), os.path.join(self.dir, "request.json")
        if not (self.redelivered and os.path.exists(p) and os.path.exists(q)):
            return None
        with open(q, "rb") as f:
            if f.read() != self.body:
                return None
        with open(p, "r", encoding="utf-8") as f:
            out = json.load(f)
        return [tuple(x) for x in out] if isinstance(out, list) else [("result", out)]

    def save(self, out):
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, "response.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)

    def prepare(self):
        if self.parse_error:
            raise RequestError("input", self.parse_error)
        req = forecast_request_inputs(self.raw) if self.mode == "forecast_request" else normalise(self.raw)
        self.warnings.extend(w for w in (req.get("warnings") or []) if isinstance(w, str))
        self.collected = req.get("collected")
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, "request.json"), "wb") as f:
            f.write(self.body)
        # junction geometry: from the request, else junction_info.json of this machine
        self.ji_path = None
        ji = req.get("junction_info")
        if ji is not None:
            if not isinstance(ji, dict) or not isinstance(ji.get("junctions"), dict) or not ji["junctions"]:
                raise RequestError("input", "'junction_info' must be an object with a non-empty 'junctions' map "
                                            "(junction_info.json format)")
            self.ji_path = os.path.join(self.dir, "junction_info.json")
            with open(self.ji_path, "w", encoding="utf-8") as f:
                json.dump(ji, f, indent=2, ensure_ascii=False)
            known = list(ji["junctions"])
        else:
            known = list((vmb.load_json(os.path.join(BASE_DIR, CFG.get("junction_info", "junction_info.json")))
                          .get("junctions") or {}))
        # traffic data (stage timings + vehicles) of every junction
        items = req.get("junctions")
        if not isinstance(items, list) or not items:
            raise RequestError("input", "no traffic data: 'junctions' must hold the ATCS simulation-data payload of "
                                        "every junction to simulate")
        payloads, sources, item_of = {}, {}, {}
        # collected per-junction messages (5-minute data, forecasts): a junction whose data cannot be read is left out,
        # the others are simulated; a scenario or a direct request needs the data of every junction it names
        tolerant = self.mode in ("periodic", "forecast")
        for it in items:
            it = {"junction": it} if isinstance(it, str) else it
            if not isinstance(it, dict):
                raise RequestError("input", "every item of 'junctions' must be a JSON object")
            name = canonical_junction(it, known)
            if not name:
                raise RequestError("input", f"unknown junction '{it.get('junction') or it.get('junction_id')}' "
                                            f"(known: {', '.join(known)})")
            given = str(it.get("junction") or it.get("junction_name") or it.get("name") or "")
            if given and " ".join(given.lower().split()) != name.lower():
                self.warnings.append(f"junction '{given}' taken as {name} (by its ATCS junction id)")
            if name in payloads:
                raise RequestError("input", f"{name}: traffic data given twice")
            item_of[name] = it
            try:
                payloads[name], sources[name] = load_payload(it, name)
            except RequestError as e:
                if not tolerant:
                    raise
                self.skipped.append({"junction": name, "item": it, "error": str(e)})
                self.warnings.append(f"{e} - simulated without it")
        if self.skipped:
            if not payloads:
                raise RequestError("input", "; ".join(s["error"] for s in self.skipped))
            if isinstance(req.get("network"), list):
                req["network"] = [n for n in req["network"] if n in payloads]
        self.network = resolve_network(req, known, list(payloads))
        missing = [n for n in self.network["junctions"] if n not in payloads]
        if missing and self.mode == "scenario" and payloads and set(payloads) <= set(self.network["junctions"]):
            # an ATCS scenario names its corridor and sends the junctions it wants simulated: simulate those
            self.warnings.append(f"the scenario has no traffic data for {', '.join(missing)} of network "
                                 f"'{self.network['name']}': simulated without " + ("it" if len(missing) == 1 else "them"))
            self.network = resolve_network({"network": [n for n in self.network["junctions"] if n in payloads]},
                                           known, list(payloads))
            missing = []
        if missing:
            raise RequestError("input", f"no traffic data for {', '.join(missing)} (network '{self.network['id']}' "
                                        f"needs the simulation-data of each of its junctions)")
        extra = [n for n in payloads if n not in self.network["junctions"]]
        if extra:
            self.warnings.append(f"traffic data of {', '.join(extra)} not used: not in network '{self.network['id']}'")
        self.traffic_files = []
        for n in self.network["junctions"]:
            p = payloads[n]
            path = os.path.join(self.dir, "traffic_" + safe_id(n.lower().replace(" ", "_")) + ".json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(p, f, ensure_ascii=False)
            self.traffic_files.append(path)
            if self.mode == "periodic":
                # the signal timing of the 5-minute data, kept for the forecasts of the following days
                # (timing_of_earlier_day). Kept here, from the loaded payload: an ATCS message that only links to its
                # data (url / local_path / payload_url) has no stage_timing of its own when it arrives (collect)
                try:
                    keep_signal_timing(n, p)
                except Exception as e:
                    log(f"[WARN] periodic: signal timing of {n} not kept for the forecasts ({type(e).__name__}: {e})")
            nv = count_vehicles(p)
            d0, d1 = data_span(p)
            self.inputs.append({"junction": n, "junction_id": p.get("junction_id"), "simulation_id": p.get("simulation_id"),
                                "junction_controller_id": p.get("junction_controller_id") or item_of[n].get("junction_controller_id"),
                                "window_start": iso_ms(p.get("window_start")), "window_end": iso_ms(p.get("window_end")),
                                "data_start": d0, "data_end": d1,
                                "cycles": len(p["stage_timing"]), "vehicles": nv, "source": sources[n]})
            share = green_only_share(p)
            if share is not None and share >= 0.95:
                self.warnings.append(f"{n}: {share * 100:.0f} % of the recorded vehicles enter the detection zone while their "
                                     f"own stage is green: the detector logs vehicles as they discharge, not when they "
                                     f"arrive, so the simulated delays and queues of {n} come out too low")
            per_stage = {s: len(v) for s, v in (p.get("vehicle_count") or {}).items() if isinstance(v, dict)}
            if self.mode in ("scenario", "request") and len(per_stage) >= 3 and len(set(per_stage.values())) == 1 \
                    and next(iter(per_stage.values())) > 0:
                # recorded traffic is never exactly equal on every approach: the sender filled in default demand
                # (e.g. a historic replay of a date without data) - the results are not those of the real traffic
                self.warnings.append(f"{n}: every approach has exactly {next(iter(per_stage.values()))} vehicles in the "
                                     f"data - placeholder demand, not recorded traffic (check the scenario's historic "
                                     f"date / demand source); the results describe that placeholder demand")
            if isinstance(p.get("vehicles"), (int, float)) and int(p["vehicles"]) != nv:
                self.warnings.append(f"{n}: the data says {int(p['vehicles'])} vehicles but holds {nv} vehicle records; "
                                     f"the {nv} records are simulated")
        fc = next((payloads[n]["forecast"] for n in self.network["junctions"] if isinstance(payloads[n].get("forecast"), dict)),
                  None)
        if fc:
            self.forecast_slot = {"slot_id": fc.get("slot_id"), "start": iso_ms(fc.get("slot_start")),
                                  "end": iso_ms(fc.get("slot_end")),
                                  "start_ms": fc.get("slot_start"), "end_ms": fc.get("slot_end")}
        starts = [int(payloads[n]["window_start"]) for n in self.network["junctions"] if payloads[n].get("window_start")]
        if len(starts) > 1 and max(starts) - min(starts) > 15 * 60 * 1000:
            self.warnings.append(f"the junction recordings start {(max(starts) - min(starts)) / 60000:.0f} min apart: "
                                 f"they are simulated together as one period")
        opts = req.get("options") if isinstance(req.get("options"), dict) else {}
        by_feed = QW.get("demand_mode_by_feed") or {}
        self.demand_mode = str(opts.get("demand_mode") or req.get("demand_mode")
                               or by_feed.get(self.mode) or (by_feed.get("forecast") if self.mode == "forecast_request" else None)
                               or QW.get("default_demand_mode", "continuous"))
        if self.demand_mode not in ("continuous", "exact", "flow"):
            raise RequestError("input", f"options.demand_mode '{self.demand_mode}' must be continuous, exact or flow")
        scenario = dict(req.get("scenario") or {}) if isinstance(req.get("scenario"), dict) else {}
        for k in ("signal_plan", "demand", "simulation", "common_cycle_time_s", "junction_strategies", "scenario_name",
                  "from_time", "to_time", "demand_source", "corridor_id", "target_speed_kmh"):
            if k in req and k not in scenario:
                scenario[k] = req[k]
        if self.mode in ("scenario", "request"):
            junction_settings(scenario, {n: item_of[n] for n in self.network["junctions"] if n in item_of})
        for k in ("junctions", "corridor"):
            scenario.pop(k, None)
        scenario["scenario_id"] = self.rid
        scenario["atcs"] = self.atcs_ids()      # ATCS scenario_id / run_id / simulation_id(s): into simulation_results.json
        scenario.setdefault("scenario_name", f"{self.network['name']} · ATCS request {self.rid}")
        self.scenario_path = os.path.join(self.dir, "scenario.json")
        with open(self.scenario_path, "w", encoding="utf-8") as f:
            json.dump(scenario, f, indent=2, ensure_ascii=False)
        label = self.network["id"]
        prefix = {"periodic": "5min", "scenario": "scenario", "forecast": "forecast",
                  "forecast_request": "forecast"}.get(self.mode, "rmq")
        self.run_id = f"{prefix}_{label}_{now().strftime('%Y%m%d_%H%M%S')}"
        self.run_dir = os.path.join(MODELS_DIR, self.run_id)

    def simulate(self):
        cmd = [sys.executable, "-u", os.path.join(BASE_DIR, "vissim_scenario_runner.py"), "all",
               "--corridor", self.network["arg"], "--traffic", *self.traffic_files, "--scenario", self.scenario_path,
               "--out", self.run_dir, "--demand-mode", self.demand_mode]
        if self.ji_path:
            cmd += ["--junction-info", self.ji_path]
        timeout = int(QW.get("run_timeout_s", 1200))
        self.started = now()
        log(f"  simulating: build model -> PTV Vissim (batch) -> results   [log: {os.path.join(self.dir, 'runner.log')}]")
        tail, timed_out = collections.deque(maxlen=40), []
        with open(os.path.join(self.dir, "runner.log"), "w", encoding="utf-8") as logf:
            self.proc = subprocess.Popen(cmd, cwd=BASE_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            timer = threading.Timer(timeout, lambda: (timed_out.append(1), kill_tree(self.proc)))
            timer.start()
            try:
                for line in self.proc.stdout:
                    logf.write(line)
                    line = line.rstrip()
                    if line:
                        tail.append(line[:300])
                        print("    | " + line[:160], flush=True)
                self.proc.wait()
            finally:
                timer.cancel()
        if timed_out:
            raise RequestError("simulation", f"the simulation did not finish within {timeout} s", list(tail))
        res = os.path.join(self.run_dir, "results")
        if not all(os.path.exists(os.path.join(res, f))
                   for f in ("simulation_results.json", "vissim_kpis.json", "network_editor.html")):
            raise RequestError("simulation", "PTV Vissim produced no results (see log_tail)", list(tail))
        # Vissim errors of a run that still produced results (e.g. no results database: no stops / delays)
        for fn in sorted(f for f in os.listdir(self.run_dir) if f.endswith(".err")):
            with open(os.path.join(self.run_dir, fn), "r", encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    kind, text = (line.split(None, 1) + ["", ""])[:2]         # "<tabs>Error<tab>message"
                    w = f"PTV Vissim error: {' '.join(text.split())[:200]}"
                    if kind == "Error" and w not in self.warnings:
                        self.warnings.append(w)
        return self.response(res)

    def response(self, res):
        """[(kind, message)] of a completed run (outputs) and, with viewer.delivery 'queue', self.viewer: the 3D replay
        page as its own message that expires after viewer.keep_hours."""
        with open(os.path.join(res, "simulation_results.json"), "r", encoding="utf-8") as f:
            results = json.load(f)
        with open(os.path.join(res, "vissim_kpis.json"), "r", encoding="utf-8") as f:
            kpis = json.load(f)
        if VIEWER["delivery"] == "queue":
            ids = self.atcs_ids()
            files = [pack_file("network_editor.html", vne.portable_html(self.run_dir, self.rid, ids=ids).encode("utf-8"),
                               "text/html; charset=utf-8", "visualization")]
            rep = os.path.join(res, "report.html")
            if QW.get("send_report_html", True) and os.path.exists(rep):
                with open(rep, "rb") as f:
                    files.append(pack_file("report.html", f.read(), "text/html; charset=utf-8", "report"))
            created, hours = now(), VIEWER["keep_hours"]
            cid, cors = self.run_corridors(results)
            self.viewer = {"type": "vissim-simulation-viewer", "mode": self.mode, "request_id": self.rid,
                           "scenario_id": ids["scenario_id"],
                           # run_id: the ATCS run_id, as in the run's results (else the run folder); vissim_run: the run folder
                           "run_id": (self.raw.get("run_id") if isinstance(self.raw, dict) else None) or self.run_id,
                           "vissim_run": self.run_id, "simulation_id": ids["simulation_id"],
                           "simulation_ids": ids["simulation_ids"], "corridor_id": cid, "corridors": cors,
                           "created_at": created.isoformat(timespec="seconds"),
                           "expires_at": (created + timedelta(hours=hours)).isoformat(timespec="seconds") if hours > 0 else None,
                           "files": files}
            self.viewer_expires = created.timestamp() + hours * 3600 if hours > 0 else None
            limit = float(QW.get("max_message_mb", 15)) * 1024 * 1024
            for f in sorted(files, key=lambda x: -len(x["data"])):
                if len(json.dumps(self.viewer, ensure_ascii=False).encode("utf-8")) <= limit:
                    break
                f["data"] = None
                self.warnings.append(f"{f['name']} not sent: the message would exceed {limit / 1048576:.0f} MB; it is on "
                                     f"the simulation machine in {res}")
            if not any(f["data"] for f in files):
                self.viewer = None
        return self.outputs(results, kpis)

    def simulated_part(self, results):
        """Data without a window of its own (an ATCS scenario sends only stage timings and vehicles) gets the part of it
        that was simulated as its window. A warning when that part is shorter than the data (Student licence: 600 s per
        run, so a 1 h scenario is simulated as its first minutes)."""
        ev = {j.get("junction_name"): j.get("evaluation_window") or {} for j in results.get("junctions") or []}
        part, data = [], []
        for i in self.inputs:
            w = ev.get(i["junction"]) or {}
            if not (i.get("window_start") and i.get("window_end")) and w.get("start") and w.get("end"):
                i["window_start"], i["window_end"] = w["start"], w["end"]
            if i.get("data_start") is not None and i.get("data_end") is not None and w.get("duration_s"):
                part.append((w["start"], w["end"], float(w["duration_s"])))
                data.append((i["data_start"], i["data_end"]))
        if part and any(d < 0.9 * (e - s) for (_, _, d), (s, e) in zip(part, data)):
            hm = lambda t: str(t)[11:19]                                  # noqa: E731  (ISO -> HH:MM:SS)
            d0, d1 = min(s for s, _ in data), max(e for _, e in data)
            w = (f"only {hm(min(p[0] for p in part))}-{hm(max(p[1] for p in part))} of the {hm(iso_ms(d0 * 1000))}-"
                 f"{hm(iso_ms(d1 * 1000))} data was simulated ({max(p[2] for p in part):.0f} of {d1 - d0:.0f} s; PTV Vissim "
                 f"Student licence: 600 s per run): the results are rates per hour of that part")
            if w not in self.warnings:
                self.warnings.append(w)

    def count_scale(self, results):
        """Scale factors from the simulated part to the whole recorded period, when a scenario or request was simulated
        only in part (Student licence: 600 s per run). Per approach: its recorded vehicles in the whole period / in the
        simulated part (so a peak outside the simulated part is counted); an approach with fewer than 5 recorded vehicles
        in the part, and data without vehicle records, use the time ratio. None when the whole period was simulated."""
        if self.mode not in ("scenario", "request") or not QW.get("extrapolate_counts", True):
            return None
        ev = {j.get("junction_name"): j.get("evaluation_window") or {} for j in results.get("junctions") or []}
        files = dict(zip(self.network["junctions"], self.traffic_files))
        per, full_all, part_all, spans = {}, 0, 0, []
        for i in self.inputs:
            n, w = i["junction"], ev.get(i["junction"]) or {}
            w0, w1 = _iso_epoch_s(w.get("start")), _iso_epoch_s(w.get("end"))
            d0, d1 = i.get("data_start"), i.get("data_end")
            if None in (w0, w1, d0, d1) or w1 <= w0:
                continue
            spans.append((w0, w1, d0, d1))
            tr = (d1 - d0) / (w1 - w0)
            try:
                with open(files[n], "r", encoding="utf-8") as f:
                    times = stage_entry_times(json.load(f))
            except (KeyError, OSError, ValueError):
                times = {}
            stages, jf, jp = {}, 0, 0
            for s, ts in times.items():
                full = sum(1 for t in ts if d0 <= t <= d1)
                part = sum(1 for t in ts if w0 <= t <= w1)
                stages[s] = round(full / part, 3) if part >= 5 else round(tr, 3)
                jf, jp = jf + full, jp + part
            full_all, part_all = full_all + jf, part_all + jp
            per[n] = {"junction": round(jf / jp, 3) if jp >= 5 else round(tr, 3), "time_ratio": round(tr, 3),
                      "stages": stages}
        if not spans or max(v["time_ratio"] for v in per.values()) < 1.1:
            return None
        w0, w1 = min(s[0] for s in spans), max(s[1] for s in spans)
        d0, d1 = min(s[2] for s in spans), max(s[3] for s in spans)
        tr = (d1 - d0) / (w1 - w0)
        return {"network": round(full_all / part_all, 3) if part_all >= 5 else round(tr, 3), "time_ratio": round(tr, 3),
                "junctions": per, "requested": (d0, d1), "simulated": (w0, w1)}

    def extrapolate(self, msg, results):
        """Counts and totals of a partly simulated scenario / request scaled to the whole recorded period (count_scale);
        averages, percentages, LOS, per-hour rates, queue lengths and emissions (per hour) stay those of the simulated
        part. The factors, both windows and the values before scaling (simulated_vehicles) go in the message."""
        sc = self.count_scale(results)
        if not sc:
            return msg
        per, d0, d1 = sc["junctions"], *sc["requested"]
        hours = (d1 - d0) / 3600.0

        def sf(j, s):
            p = per.get(j) or {}
            return (p.get("stages") or {}).get(s, p.get("junction", sc["network"]))

        def put(obj, k, f, nd=None):            # scale obj[k] in place, only where the message has it
            if k in obj:
                obj[k] = _scaled(obj[k], f, nd)

        net, fn = msg.get("network") or {}, sc["network"]
        for k in ("vehicles_completed", "vehicles_unable_to_enter", "total_stops"):
            put(net, k, fn)
        for k, nd in (("total_travel_time_veh_hours", 2), ("total_delay_veh_hours", 2), ("total_stopped_delay_veh_hours", 2),
                      ("total_distance_veh_km", 1), ("unable_to_enter_delay_veh_hours", 2)):
            put(net, k, fn, nd)
        for j in msg.get("junctions") or []:
            n = j.get("junction")
            p = per.get(n) or {}
            # cycles in the requested period (from the cycle length), cycle failures in proportion
            cyc = j.get("cycles")
            new_cyc = int(round((d1 - d0) / j["cycle_s"])) if j.get("cycle_s") else _scaled(cyc, p.get("time_ratio"))
            put(j, "vehicles_unable_to_enter", p.get("junction", fn))
            for k in ("demand_pcu", "throughput_pcu"):
                put(j, k, p.get("junction", fn), 1)
            put(j, "capacity_pcu", p.get("time_ratio"), 1)
            if "pcu_window_s" in j:
                j["pcu_window_s"] = round(d1 - d0)
            if "cycles" in j:
                put(j, "cycle_failures", (new_cyc / cyc) if (cyc and new_cyc) else p.get("time_ratio"))
                j["cycles"] = new_cyc
            for st in j.get("stages") or []:
                f = sf(n, st.get("stage"))
                for k in ("vehicles_arrived", "vehicles_discharged", "vehicles_unable_to_enter"):
                    put(st, k, f)
                for k in ("demand_pcu", "throughput_pcu"):
                    put(st, k, f, 1)
                put(st, "capacity_pcu", p.get("time_ratio"), 1)
                if isinstance(st.get("vehicle_mix"), dict):
                    st["vehicle_mix"] = _scaled_mix(st["vehicle_mix"], f)
                if "cycles" in st:
                    sc_ = st.get("cycles")
                    put(st, "cycle_failures", (new_cyc / sc_) if (sc_ and new_cyc) else p.get("time_ratio"))
                    st["cycles"] = new_cyc
                if isinstance(st.get("free_left"), dict):
                    st["free_left"]["vehicles"] = _scaled(st["free_left"].get("vehicles"), f)
        for c in msg.get("corridors") or []:
            dirs = c.get("directions") or []
            for d in dirs:
                f, n0 = sf(d.get("from_junction"), d.get("entry_stage")), d.get("vehicles")
                d["simulated_vehicles"] = n0
                d["vehicles"] = _scaled(n0, f)
                d["vehicle_mix"] = _scaled_mix(d.get("vehicle_mix"), f, d["vehicles"])
                d["vehicles_per_hour"] = round(d["vehicles"] / hours, 1) if (d["vehicles"] is not None and hours) \
                    else d.get("vehicles_per_hour")
                d["total_delay_veh_hours"] = _scaled(d.get("total_delay_veh_hours"), f, 2)
                d["corridor_pcu"] = _scaled(d.get("corridor_pcu"), f, 1)
                d["capacity_pcu"] = _scaled(d.get("capacity_pcu"), sc["time_ratio"], 1)
                # v/c of the whole requested period (its PCU over its capacity) and the LOS rule on it
                d["vc_ratio"] = d["saturation"] = d["road_vc_ratio"] = vc_of(d.get("corridor_pcu"), d.get("capacity_pcu"))
                if (d["vc_ratio"] or 0) > 1.0 and d.get("los"):
                    d["los"], d["oversaturated"] = "F", True
                for p in d.get("junctions_passed") or []:
                    p["corridor_vehicles"] = _scaled(p.get("corridor_vehicles"), f)
                for r in d.get("roads") or []:
                    r["vehicles"] = _scaled(r.get("vehicles"), f)
            b = c.get("both_directions")
            if isinstance(b, dict) and dirs:
                tot = lambda k: sum(d.get(k) or 0 for d in dirs) if any(d.get(k) is not None for d in dirs) else None  # noqa: E731
                b["simulated_vehicles"] = tot("simulated_vehicles")
                b["vehicles"] = tot("vehicles")
                mixes = [d["vehicle_mix"] for d in dirs if isinstance(d.get("vehicle_mix"), dict)]
                if mixes:
                    b["vehicle_mix"] = {k: sum(m.get(k, 0) for m in mixes) for k in mixes[0]}
                b["vehicles_per_hour"] = round(b["vehicles"] / hours, 1) if (b["vehicles"] is not None and hours) \
                    else b.get("vehicles_per_hour")
                td = tot("total_delay_veh_hours")
                b["total_delay_veh_hours"] = round(td, 2) if td is not None else b.get("total_delay_veh_hours")
                for k, kd in (("corridor_pcu", "corridor_pcu"), ("combined_capacity_pcu", "capacity_pcu")):
                    v = tot(kd)
                    if v is not None:
                        b[k] = round(v, 1)
                b["combined_pcu_demand"] = _scaled(b.get("combined_pcu_demand"), fn, 1)
                b["vc_ratio"] = b["saturation"] = b["road_vc_ratio"] = vc_of(b.get("corridor_pcu"),
                                                                             b.get("combined_capacity_pcu"))
                if (b["vc_ratio"] or 0) > 1.0 and b.get("los"):
                    b["los"], b["oversaturated"] = "F", True
                if "pcu_window_s" in b:
                    b["pcu_window_s"] = round(d1 - d0)
        w0, w1 = sc["simulated"]
        msg["extrapolation"] = {
            "applied": True,
            "requested_window": {"start": iso_ms(d0 * 1000), "end": iso_ms(d1 * 1000), "duration_s": round(d1 - d0)},
            "simulated_window": {"start": iso_ms(w0 * 1000), "end": iso_ms(w1 * 1000), "duration_s": round(w1 - w0)},
            "method": "counts, PCU and totals x (recorded vehicles of the approach in the requested window / in the "
                      "simulated window), capacity in PCU x (requested / simulated duration); averages, percentages, LOS, per-hour rates, queue lengths and emissions per hour are those "
                      "of the simulated window",
            "network_factor": sc["network"], "time_ratio": sc["time_ratio"],
            "factors": {n: {"junction": p["junction"], "stages": p["stages"]} for n, p in per.items()}}
        w = (f"counts, PCU and totals (vehicles, vehicle_mix, *_pcu, total_* hours, stops, distance, cycles) are scaled from the "
             f"{round(w1 - w0)} s simulated to the whole {round(d1 - d0)} s requested by the recorded vehicles of each "
             f"approach (network x{sc['network']}): estimates, see extrapolation")
        if w not in self.warnings:
            self.warnings.append(w)
        return msg

    def atcs_ids(self):
        """ATCS ids kept in the 3D replay page: simulation_id (the request's, else the one all its junctions share),
        simulation_ids {junction: simulation_id} of the input messages, the ATCS run_id and scenario_id."""
        raw = self.raw if isinstance(self.raw, dict) else {}
        per = {i["junction"]: i["simulation_id"] for i in self.inputs if i.get("simulation_id")}
        one = set(per.values())
        return {"simulation_id": raw.get("simulation_id") or (next(iter(one)) if len(one) == 1 else None),
                "simulation_ids": per, "run_id": raw.get("run_id"),
                "scenario_id": self.rid if self.mode == "scenario" else raw.get("scenario_id")}   # as in the result

    def run_corridors(self, results):
        """(corridor_id, corridors) of the run. corridors: every corridor the run simulated, [{corridor_id, corridor}]
        with the ATCS ids. corridor_id: the corridor the run is for: a scenario's corridor_id (else its network), else
        the request's corridor_id, else the run's only corridor; None when the run covers several corridors or none."""
        cors = [{"corridor_id": atcs_corridor_id(c.get("corridor_id")), "corridor": c.get("corridor_name")}
                for c in results.get("corridors") or []]
        raw = self.raw if isinstance(self.raw, dict) else {}
        if self.mode == "scenario":
            return raw.get("corridor_id") or atcs_corridor_id(self.network["id"]), cors
        return raw.get("corridor_id") or (cors[0]["corridor_id"] if len(cors) == 1 else None), cors

    def outputs(self, results, kpis):
        """Results of the run -> [(kind, message)], each with every metric of what it describes and the whole-network
        block. 5-minute data: one junction-performance message per junction ('junction') and one corridor-performance
        message per corridor ('corridor'); a forecast slot: one message ('result') per corridor with the forecast of
        its junctions; a scenario or a direct request: one message ('result') with all junctions and corridors."""
        self.simulated_part(results)
        slot = self.forecast_slot or {}
        slot_s = (slot["end_ms"] - slot["start_ms"]) / 1000.0 \
            if self.mode in ("forecast", "forecast_request") and slot.get("start_ms") and slot.get("end_ms") else None
        mx = Metrics(kpis, results, self.inputs, pcu_window_s=slot_s)   # forecast: PCU of the slot
        ts = now().isoformat(timespec="seconds")
        network = mx.network()

        def about(names):                        # the warnings that name one of these junctions
            return [w for w in self.warnings if any(n in w for n in names)]

        if self.mode == "periodic":
            # the ATCS formats (junction_performance.json / corridor_performance.json): only their keys
            jblocks = {j["junction"]: j for j in mx.junctions()}
            manifest = vmb.load_json(os.path.join(self.run_dir, "model_manifest.json")) if self.run_dir else {}
            out = []
            for n in mx.names():
                head = {"type": "junction-performance", "status": "completed", "request_id": self.rid, "timestamp": ts}
                out.append(("junction", junction_performance_message(head, self.window([n]), jblocks[n], network,
                                                                     about([n]), manifest)))
            for s in self.skipped:               # junctions whose data could not be read: one failed message each
                it = s["item"]
                out.append(("junction", {"type": "junction-performance", "status": "failed", "request_id": self.rid,
                                         "timestamp": ts,
                                         "junctions": [{"junction_id": it.get("junction_id"),
                                                        "junction_controller_id": it.get("junction_controller_id")
                                                        or it.get("junction_id"),
                                                        "junction_name": s["junction"], "junction": s["junction"]}],
                                         "error": {"stage": "input", "message": s["error"]}, "warnings": []}))
            for c in mx.corridors():
                names = [x["junction"] for x in c["junctions"]]
                cyc = max([jblocks[x]["cycles"] for x in names if x in jblocks and jblocks[x].get("cycles") is not None]
                          or [None])
                head = {"type": "corridor-performance", "status": "completed", "request_id": self.rid, "timestamp": ts}
                out.append(("corridor", corridor_performance_message(head, self.window(names), c, cyc, about(names))))
            return out
        if self.mode == "scenario":
            raw = self.raw if isinstance(self.raw, dict) else {}
            # the ATCS format (scenario_response.json): ids echoed from the scenario message, then the results
            head = {"type": "scenario-simulation", "status": "completed",
                    "request_id": raw.get("request_id") or self.rid, "run_id": raw.get("run_id"),
                    "scenario_id": self.rid,
                    "simulation_scenario_id": raw.get("simulation_scenario_id") or self.rid,
                    "timestamp": ts, "corridor_id": self.run_corridors(results)[0]}
            full = self.extrapolate(dict(head, network=network, junctions=mx.junctions(), corridors=mx.corridors(),
                                         warnings=self.warnings), results)
            return [("result", scenario_message(head, self.window(list(mx.ids)), full,
                                                    vmb.load_json(os.path.join(self.run_dir, "model_manifest.json")) if self.run_dir else {}))]
        elif self.mode == "forecast":
            slot = self.forecast_slot or {}
            head = {"type": "forecast-simulation", "status": "completed", "slot_id": slot.get("slot_id"),
                    # every forecast slot is a fixed 5-minute step (the ATCS forecast feed lists 5-minute slots
                    # only; see parse_forecast / slot_has_counts), so this is always "5mins", never derived
                    "interval": "5mins",
                    "slot": {"start": slot.get("start"), "end": slot.get("end")}, "request_id": self.rid, "timestamp": ts}
            corridors = config_corridors()
            if corridors:
                # one message per corridor of vissim_config.json: the corridor and the forecast of each of its junctions;
                # a corridor whose junctions did not all send the slot: failed, with the junctions that did
                done = {c["corridor_id"]: c for c in mx.corridors()}
                blocks = {j["junction"]: j for j in mx.junctions()}
                out = []
                for cid, name, names in corridors:
                    js = [blocks[n] for n in names if n in blocks]
                    c = done.get(cid)
                    if c:
                        out.append(("result", dict(head, corridor_id=cid, corridor=c.get("corridor") or name,
                                                   forecast=[simple_forecast_slot(slot, c, js)],
                                                   warnings=about(names))))
                        continue
                    missing = [n for n in names if n not in blocks]
                    why = (f"no forecast data from {', '.join(missing)}" if missing
                           else "the corridor could not be evaluated in the model")
                    out.append(("result", dict(head, status="failed", corridor_id=cid, corridor=name, forecast=[],
                                               warnings=about(names),
                                               error={"stage": "input" if missing else "results",
                                                      "message": f"{name}: {why}; corridor not evaluated"})))
                return out
        elif self.mode == "forecast_request":
            # one message per corridor of vissim_config.json (every corridor, not only the one the request named),
            # in the same per-corridor format as a periodic forecast slot (type "forecast-simulation"), published
            # on the same forecast-response queue; a corridor whose junctions did not all send the slot: failed,
            # with the junctions that did (same per-corridor logic as the "forecast" feed above)
            slot = self.forecast_slot or {}
            head = {"type": "forecast-simulation", "status": "completed", "slot_id": slot.get("slot_id"),
                    "interval": "5mins",
                    "slot": {"start": slot.get("start"), "end": slot.get("end")}, "request_id": self.rid, "timestamp": ts}
            corridors = config_corridors()
            if corridors:
                done = {c["corridor_id"]: c for c in mx.corridors()}
                blocks = {j["junction"]: j for j in mx.junctions()}
                out = []
                for cid, name, names in corridors:
                    js = [blocks[n] for n in names if n in blocks]
                    c = done.get(cid)
                    if c:
                        out.append(("result", dict(head, corridor_id=cid, corridor=c.get("corridor") or name,
                                                   forecast=[simple_forecast_slot(slot, c, js)],
                                                   warnings=about(names))))
                        continue
                    missing = [n for n in names if n not in blocks]
                    why = (f"no forecast data from {', '.join(missing)}" if missing
                           else "the corridor could not be evaluated in the model")
                    out.append(("result", dict(head, status="failed", corridor_id=cid, corridor=name, forecast=[],
                                               warnings=about(names),
                                               error={"stage": "input" if missing else "results",
                                                      "message": f"{name}: {why}; corridor not evaluated"})))
                return out
        else:                                   # direct request (vissim_simulation_request)
            head = dict(self.message("vissim-simulation-result", "completed"), window=self.window(list(mx.ids)))
        # the job's list: warnings added later still reach the message. A scenario / request simulated only in part:
        # its counts and totals scaled to the whole requested period (extrapolate)
        msg = self.extrapolate(dict(head, network=network, junctions=mx.junctions(), corridors=mx.corridors(),
                                    warnings=self.warnings), results)
        return [("result", msg)]


# ---------------------------------------------------------------------------
# ATCS feeds that arrive one junction at a time: 5-minute data and forecasts
# ---------------------------------------------------------------------------

FORECAST_CLASS = {"motorcycle": "two_wheeler", "two_wheeler": "two_wheeler", "scooter": "two_wheeler",
                  "car": "car", "emergency_vehicle": "car", "emergency": "car", "ambulance": "car",
                  "auto": "auto", "auto_rickshaw": "auto", "three_wheeler": "auto",
                  "bus": "bus", "truck": "truck", "lcv": "truck", "hcv": "truck"}
PENDING_DIR = os.path.join(QUEUE_DIR, "_pending")      # collected runs waiting for Vissim (survive a restart)
PERIODIC_FILE = re.compile(r"^\d+_periodic_\d{8}_\d{6}_[0-9a-f]{6}\.json$")   # a closed 5-minute batch in PENDING_DIR
OUTBOX_DIR = os.path.join(QUEUE_DIR, "_outbox")        # results not yet accepted by the broker
SKIPPED_DIR = os.path.join(QUEUE_DIR, "_skipped")      # the last messages of a feed that could not be used
FORECAST_CACHE_DIR = os.path.join(QUEUE_DIR, "_forecast")   # latest simulation-forecast message per junction
FORECAST_RESULTS_DIR = os.path.join(QUEUE_DIR, "_forecast_results")   # simulated forecast slots per corridor


def _span(d, a, b):
    """(start, end) epoch seconds of the ATCS times d[a] .. d[b] when both are given and end > start, else None."""
    s, e = _epoch_s(d.get(a)), _epoch_s(d.get(b))
    return (s, e) if s is not None and e is not None and e > s else None


def pick_slot(slots, target_s, name):
    """Index of the slot (sorted by slot_start) holding the time target_s (epoch s), else the one starting nearest
    to it with a warning; RequestError when target_s is more than three slots outside the slots' span (the kept
    forecast is too old or does not reach that far: the ATCS forecast covers 2 h from its own start, which is a few
    minutes behind a request's timestamp, so a 2 h horizon lands just past it). -> (index, warnings)"""
    spans = [_span(s, "slot_start", "slot_end") for s in slots]
    for i, sp in enumerate(spans):
        if sp and sp[0] <= target_s < sp[1]:
            return i, []
    timed = [(i, sp) for i, sp in enumerate(spans) if sp]
    if not timed:
        raise RequestError("input", f"{name}: the kept forecast has no slot times (slot_start / slot_end)")
    first, last = timed[0][1], timed[-1][1]
    hm = lambda t: datetime.fromtimestamp(t, tz=IST).strftime("%Y-%m-%d %H:%M")      # noqa: E731
    if target_s < first[0] - 3 * (first[1] - first[0]) or target_s >= last[1] + 3 * (last[1] - last[0]):
        raise RequestError("input", f"{name}: the latest forecast received covers {hm(first[0])} - {hm(last[1])}, "
                                    f"not {hm(target_s)} (request timestamp + horizon)")
    i, sp = min(timed, key=lambda x: abs(x[1][0] - target_s))
    return i, [f"{name}: no forecast slot holds {hm(target_s)}: the nearest one, {hm(sp[0])}, is simulated"]


def slot_has_counts(slot):
    """A forecast slot not marked 'available': false with a vehicle count above 0 in it."""
    vc = slot.get("vehicle_count")
    if slot.get("available") is False or not isinstance(vc, dict):
        return False
    return any(int(n or 0) > 0 for cnt in vc.values() if isinstance(cnt, dict)
               for k, n in cnt.items() if isinstance(n, (int, float)))


def forecast_slot_of(fc, name, target_s=None):
    """The slot of one junction's 'simulation-forecast' message to simulate -> (slot, its length in s, where in the
    message it is, warnings). slot: that slot's fields, with slot_start / slot_end in epoch ms (None when unknown).
    With target_s (epoch s; a forecast-request), the slot holding that time instead of queue_worker.forecast_slot.

    The ATCS lists the coming 5-minute slots in forecast.slots (24 = 2 h ahead), each with slot_id, slot_start /
    slot_end (epoch ms), available, vehicle_count per stage and vehicle class, simulation_id and simulation_no. The
    slot simulated is number queue_worker.forecast_slot of them in time order, counted from the end when negative:
    -1 (the default) = the last, the farthest ahead (a message starting 19:30 lists 19:30-19:35 ... 21:25-21:30);
    0 = the first, the 5 minutes right after the signal timing the message sends. forecast.vehicle_count beside the
    list is the total of all its slots and is not used. A message without 'slots' is one slot: its vehicle_count
    over forecast.slot_start - slot_end, else window_start - window_end, else horizon_sec; without any of them a
    300 s slot is assumed, with a warning."""
    warnings = []
    slots = [s for s in (fc.get("slots") if isinstance(fc.get("slots"), list) else []) if isinstance(s, dict)]
    if slots:
        slots.sort(key=lambda s: _epoch_s(s.get("slot_start")) or 0)
        if target_s is not None:
            i, w = pick_slot(slots, target_s, name)
            warnings += w
        else:
            i = FORECAST_SLOT if FORECAST_SLOT >= 0 else len(slots) + FORECAST_SLOT
        if not 0 <= i < len(slots):
            i = min(max(i, 0), len(slots) - 1)
            warnings.append(f"{name}: the forecast lists {len(slots)} slot(s), so there is no slot {FORECAST_SLOT} "
                            f"(queue_worker.forecast_slot: 0 = the first, -1 = the last): slot {i} is simulated")
        if target_s is None and not slot_has_counts(slots[i]):
            # the ATCS marks the slots its model does not reach yet 'available': false (no counts): the farthest
            # slot before the configured one that has counts is simulated instead
            j = next((k for k in range(i - 1, -1, -1) if slot_has_counts(slots[k])), None)
            if j is not None:
                warnings.append(f"{name}: forecast.slots[{i}] ({slots[i].get('slot_id')}) has no counts (not available): "
                                f"slots[{j}] ({slots[j].get('slot_id')}), the farthest one with counts, is simulated")
                i = j
        slot, where = dict(slots[i]), f"forecast.slots[{i}]"
        span, default_s = _span(slot, "slot_start", "slot_end"), fc.get("interval_sec")
    else:
        slot, where = dict(fc), "forecast"
        span = _span(fc, "slot_start", "slot_end") or _span(fc, "window_start", "window_end")
        default_s = fc.get("horizon_sec")
        if target_s is not None and span:
            pick_slot([fc], target_s, name)          # raises when the one slot is far from the requested time
    try:
        slot_s = span[1] - span[0] if span else max(float(default_s or 0), 0.0)
    except (TypeError, ValueError):
        slot_s = 0.0
    if not slot_s:
        warnings.append(f"{name}: the forecast gives no slot length ({where}.slot_start / slot_end): "
                        f"a 300 s slot is assumed")
        slot_s = 300.0
    slot["slot_start"], slot["slot_end"] = ((int(round(span[0] * 1000)), int(round(span[1] * 1000))) if span
                                            else (None, None))
    return slot, slot_s, where, warnings


# ---- signal timing of forecast runs ---------------------------------------------------------------------------
# A forecast slot lies 2 h ahead, but the ATCS message carries the signal timing recorded when it was sent (its
# 'stage' block, ~2 h 05 min before the slot). The controllers change plan at fixed times of day (07:00, 10:05,
# 18:00, ~21:00), so after every change two hours of forecasts were simulated with the previous plan: delay, speed,
# green wave and LOS far off (21 Nov 10:05-11:45: delay 2-9x too high; 20 Nov 18:05-20:10: 86-91 % too low).
# Forecasts now simulate the timing recorded at the slot's time of day on an earlier day: every 5-minute payload's
# timing is kept per junction and time of day (SIGNAL_TIMING_DIR, keep_signal_timing), filled at the first start from
# the 5-minute runs still on this PC (build_signal_timing_library); queue_worker.forecast_signal_timing picks the day.
SIGNAL_TIMING_DIR = os.path.join(QUEUE_DIR, "_signal_timing")
_FST = QW.get("forecast_signal_timing") or {}
FORECAST_TIMING = {"source": str(_FST.get("source", "same_time_earlier_day")),   # or "latest": the message's own
                   "match": str(_FST.get("match", "same_day_type")),            # same_weekday | previous_day
                   "max_age_days": float(_FST.get("max_age_days", 8)),
                   "keep_days": int(_FST.get("keep_days", 8))}
_TIMING_LOCK = threading.Lock()


def _timing_times(st):
    """Every start / end time (epoch ms) of a stage_timing block {cycle: {stage: {start_time, end_time}}}."""
    return [int(v[k]) for c in st.values() if isinstance(c, dict) for v in c.values() if isinstance(v, dict)
            for k in ("start_time", "end_time") if v.get(k)]


def _slot_day_clock(slot_id, start_ms):
    """(date 'YYYY-MM-DD', time of day 'HHMM') of a 5-minute slot: from its ATCS slot_id ('2026-11-21 09:55:00', local
    time), else from its start in epoch ms (IST, rounded down to 5 minutes); (None, None) when neither is known."""
    m = re.match(r"^\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})", str(slot_id or ""))
    if m:
        return m.group(1), m.group(2) + m.group(3)
    t = _epoch_s(start_ms)
    if t is None:
        return None, None
    d = datetime.fromtimestamp(t, tz=IST)
    return d.strftime("%Y-%m-%d"), f"{d.hour:02d}{d.minute - d.minute % 5:02d}"


def keep_signal_timing(name, p, only_if_missing=False):
    """Keeps the recorded signal timing of one junction's 5-minute payload by time of day, one entry per day for the
    last forecast_signal_timing.keep_days days (SIGNAL_TIMING_DIR/<junction>/<HHMM>.json), for the forecasts of the
    following days (timing_of_earlier_day). only_if_missing: a day already kept is left as it is. -> True when kept."""
    st = p.get("stage_timing") if isinstance(p, dict) else None
    if not isinstance(st, dict) or not st:
        return False
    times = _timing_times(st)
    if not times:
        return False
    ws, we = int(p.get("window_start") or min(times)), int(p.get("window_end") or max(times))
    start_s = _epoch_s(p.get("slot_start")) or ws / 1000.0
    day, clock = _slot_day_clock(p.get("slot_id"), start_s * 1000.0)
    if not day:
        return False
    path = os.path.join(SIGNAL_TIMING_DIR, safe_id(name), clock + ".json")
    entry = {"date": day, "slot_id": p.get("slot_id"), "slot_start": int(start_s * 1000), "window_start": ws,
             "window_end": we, "stage_timing": st}
    with _TIMING_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as f:
                entries = json.load(f).get("entries") or []
        except (OSError, ValueError, AttributeError):
            entries = []
        if only_if_missing and any(e.get("date") == day for e in entries):
            return False
        entries = sorted([e for e in entries if isinstance(e, dict) and e.get("date") and e.get("date") != day] + [entry],
                         key=lambda e: e["date"], reverse=True)[:max(1, FORECAST_TIMING["keep_days"])]
        write_json_atomic(path, {"junction": name, "time_of_day": f"{clock[:2]}:{clock[2:]}", "entries": entries})
    return True


def timing_of_earlier_day(name, slot):
    """The signal timing recorded at forecast slot 'slot's time of day on an earlier day (at most
    forecast_signal_timing.max_age_days back), moved onto the slot's day -> (stage_timing, window_start, window_end,
    slot_id it was recorded in, description), else None. forecast_signal_timing.match picks the day:
    same_day_type (default) the latest earlier day of the same kind, weekday or weekend, else the latest earlier day;
    same_weekday the same weekday, else as same_day_type; previous_day the latest earlier day."""
    start = slot.get("slot_start")
    day, clock = _slot_day_clock(slot.get("slot_id"), start)
    if not day or _epoch_s(start) is None:
        return None
    try:
        with open(os.path.join(SIGNAL_TIMING_DIR, safe_id(name), clock + ".json"), "r", encoding="utf-8") as f:
            entries = json.load(f).get("entries") or []
    except (OSError, ValueError, AttributeError):
        return None
    d0 = datetime.strptime(day, "%Y-%m-%d").date()
    cands = []
    for e in entries:
        try:
            d = datetime.strptime(str(e["date"]), "%Y-%m-%d").date()
            ok = 0 < (d0 - d).days <= FORECAST_TIMING["max_age_days"] and _timing_times(e["stage_timing"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if ok:
            cands.append((d, e))
    if not cands:
        return None
    weekend = lambda d: d.weekday() >= 5                                                    # noqa: E731
    rules = ([lambda d: d.weekday() == d0.weekday()] if FORECAST_TIMING["match"] == "same_weekday" else []) + \
            ([lambda d: weekend(d) == weekend(d0)] if FORECAST_TIMING["match"] in ("same_weekday", "same_day_type") else []) + \
            [lambda d: True]
    pick = next(c for c in ([x for x in cands if r(x[0])] for r in rules) if c)
    d, e = max(pick, key=lambda x: x[0])
    shift = int(round((int(_epoch_s(start) * 1000) - int(e["slot_start"])) / 86400000.0)) * 86400000
    st = {c: ({s: (dict(v, **{k: int(v[k]) + shift for k in ("start_time", "end_time") if v.get(k)})
                   if isinstance(v, dict) else v) for s, v in cyc.items()} if isinstance(cyc, dict) else cyc)
          for c, cyc in e["stage_timing"].items()}
    return (st, int(e["window_start"]) + shift, int(e["window_end"]) + shift, e.get("slot_id"),
            f"recorded at {clock[:2]}:{clock[2:]} on {e['date']} ({d.strftime('%A')})")


def build_signal_timing_library():
    """Fills SIGNAL_TIMING_DIR from the 5-minute runs still on this PC (vissim_models/5min_*/input_*.json, kept
    queue_worker.keep_runs_days days), so the forecasts use an earlier day's timing from the first day; days already
    kept are not changed. Runs once (marker file _built_from_runs)."""
    marker = os.path.join(SIGNAL_TIMING_DIR, "_built_from_runs")
    if os.path.exists(marker):
        return
    n, runs = 0, []
    try:
        runs = sorted(d for d in os.listdir(MODELS_DIR) if d.startswith("5min_") and RUN_FOLDER.match(d))
        for d in runs:
            rd = os.path.join(MODELS_DIR, d)
            try:
                files = [f for f in os.listdir(rd) if f.startswith("input_") and f.endswith(".json")]
            except OSError:
                continue
            for f in files:
                try:
                    with open(os.path.join(rd, f), "r", encoding="utf-8") as fh:
                        p = json.load(fh)
                    if isinstance(p, dict) and p.get("junction") and keep_signal_timing(p["junction"], p, only_if_missing=True):
                        n += 1
                except Exception:
                    continue
        write_json_atomic(marker, {"built_at": now().isoformat(timespec="seconds"), "runs_read": len(runs),
                                   "timings_added": n})
        log(f"forecast signal timing: {n} recorded timing(s) kept from {len(runs)} 5-minute run(s) on this PC")
    except Exception as e:
        log(f"[WARN] forecast signal timing: could not read the 5-minute runs ({type(e).__name__}: {e})")


def forecast_to_payload(msg, name, target_s=None):
    """ATCS 'simulation-forecast' message of one junction -> (simulation-data payload, warnings).

    The counts per stage and vehicle class of the slot simulated (forecast_slot_of) are applied to the signal timing
    recorded at the slot's time of day on an earlier day (timing_of_earlier_day; the controllers change plan at fixed
    times), else, until one is kept or with forecast_signal_timing.source "latest", to the junction's latest recorded
    timing in the message ('stage'): scaled to the length of that timing window (same hourly volume) and
    spaced evenly over it. The forecast has no arrival times, so in the default 'flow' demand mode Vissim generates
    the arrivals itself from the resulting hourly volumes. The payload's 'forecast' block names the slot simulated:
    the forecast-simulation result gives its slot_id and slot start / end, its junctions the slot's simulation_id."""
    fc = msg.get("forecast") if isinstance(msg.get("forecast"), dict) else {}
    stg = msg.get("stage") if isinstance(msg.get("stage"), dict) else {}
    slot, slot_s, where, warnings = forecast_slot_of(fc, name, target_s)
    earlier = timing_of_earlier_day(name, slot) if FORECAST_TIMING["source"] != "latest" else None
    if earlier:
        st, ws, we, timing_slot, timing_note = earlier
    else:
        st = stg.get("stage_timing")
        if not isinstance(st, dict) or not st:
            raise RequestError("input", f"{name}: forecast without 'stage.stage_timing' (the signal timing to simulate)")
        times = _timing_times(st)
        if not times:
            raise RequestError("input", f"{name}: 'stage.stage_timing' has no start/end times")
        ws, we = int(stg.get("window_start") or min(times)), int(stg.get("window_end") or max(times))
        timing_slot, timing_note = stg.get("slot_id"), "the latest timing, recorded when the forecast was sent"
        if FORECAST_TIMING["source"] != "latest":
            clock = _slot_day_clock(slot.get("slot_id"), slot.get("slot_start"))[1]
            warnings.append(f"{name}: no signal timing recorded at "
                            + (f"{clock[:2]}:{clock[2:]}" if clock else "the slot's time of day")
                            + f" on an earlier day yet - the latest recorded timing (slot {timing_slot}) is simulated")
    scale = (we - ws) / 1000.0 / slot_s
    label = f"forecast slot {slot['slot_id']}" if slot.get("slot_id") else "the forecast"
    vcs = slot.get("vehicle_count")
    vc, n_id, not_by_class = {}, 0, []
    for s, cnt in (vcs.items() if isinstance(vcs, dict) else []):
        if not isinstance(cnt, dict):
            not_by_class.append(str(s))
            continue
        per = collections.Counter()
        for k, n in cnt.items():
            if k == "total":
                continue
            cls = FORECAST_CLASS.get(str(k).lower())
            if cls is None:
                warnings.append(f"{name} {s}: vehicle class '{k}' unknown - not simulated")
                continue
            per[cls] += int(n or 0)
        if not per and int(cnt.get("total") or 0):
            raise RequestError("input", f"{name} {s}: {label} gives only a total, no count per vehicle class")
        arrivals = sorted(((i + 0.5) / m, cls) for cls, n in per.items() for m in [int(round(n * scale))]
                          for i in range(m))
        vc[s] = {}
        for f, cls in arrivals:
            n_id += 1
            vc[s][str(n_id)] = {"zone_entry_time": int(ws + f * (we - ws)), "class": cls}
    if not n_id:
        available = slot.get("available", fc.get("available"))
        why = (f"it is marked not available ('{where}.available': false)" if available is False else
               f"'{where}.vehicle_count' is missing" if not isinstance(vcs, dict) or not vcs else
               f"'{where}.vehicle_count' of {', '.join(not_by_class)} is not counted per vehicle class" if not_by_class else
               "; ".join(warnings[:3]) if warnings else f"every count in '{where}.vehicle_count' is 0")
        raise RequestError("input", f"{name}: {label} has no vehicles - {why}")
    if abs(scale - 1.0) > 0.02:
        warnings.append(f"{name}: forecast counts of the {slot_s:.0f} s slot applied to the {(we - ws) / 1000:.0f} s "
                        f"signal timing window (x{scale:.2f}, same hourly volume)")
    payload = {"type": "simulation-data", "junction": name, "junction_id": msg.get("junction_id"),
               "simulation_id": slot.get("simulation_id") or fc.get("simulation_id") or stg.get("simulation_id"),
               "simulation_no": next((d["simulation_no"] for d in (slot, fc) if d.get("simulation_no") is not None), None),
               "window_start": ws, "window_end": we,
               "window_sec": (we - ws) / 1000.0, "cycles": len(st), "vehicles": n_id,
               "stage_timing": st, "vehicle_count": vc,
               "forecast": {"slot_id": slot.get("slot_id"), "slot_start": slot["slot_start"], "slot_end": slot["slot_end"],
                            "slot_s": slot_s, "slot_from": where, "vehicle_count": vcs,
                            "signal_timing_from_slot": timing_slot, "signal_timing": timing_note}}
    return payload, warnings


def forecast_batch_key(msg):
    """Batch of a 'simulation-forecast' message: the slot_id of slot queue_worker.forecast_slot of its list, whether
    or not that slot has counts yet, so every junction's message of the same 5 minutes lands in the same batch."""
    fc = msg.get("forecast") if isinstance(msg.get("forecast"), dict) else {}
    slots = sorted((s for s in fc.get("slots") or [] if isinstance(s, dict)),
                   key=lambda s: _epoch_s(s.get("slot_start")) or 0)
    if slots:
        i = min(max(FORECAST_SLOT if FORECAST_SLOT >= 0 else len(slots) + FORECAST_SLOT, 0), len(slots) - 1)
        fc = slots[i]
    return str(fc.get("slot_id") or fc.get("slot_start") or "current")


def settle_forecast_batch(items):
    """Closed forecast batch {junction: {"_forecast_message"}} -> ({junction: simulation-data payload}, warnings).
    Every junction simulates the same slot: the latest one up to the batch's slot that has counts in all of their
    messages (the ATCS fills in the far slots over time, junction by junction); without one in common, each its
    own farthest slot with counts. Items an older worker version stored as payloads are kept as they are."""
    raw = {n: it["_forecast_message"] for n, it in items.items() if isinstance(it, dict) and "_forecast_message" in it}
    out = {n: it for n, it in items.items() if n not in raw}
    warnings = []

    def counted(msg):
        fc = msg.get("forecast") if isinstance(msg.get("forecast"), dict) else {}
        return {int(_epoch_s(s.get("slot_start"))) for s in fc.get("slots") or []
                if isinstance(s, dict) and _epoch_s(s.get("slot_start")) and slot_has_counts(s)}

    sets = [counted(m) for m in raw.values()]
    common = set.intersection(*sets) if sets and all(sets) else set()
    target = max(common) + 1 if common else None          # inside that slot
    if len(raw) > 1 and not common and any(sets):
        warnings.append("the junctions' forecasts have no slot with counts in common: each junction's own farthest "
                        "slot with counts is simulated")
    for n, msg in raw.items():
        try:
            p, w = forecast_to_payload(msg, n, target)
        except RequestError as e:
            warnings.append(f"{e} - simulated without it")
            continue
        out[n] = dict(p, junction=n)
        warnings += w
    return out, warnings


def duration_s(v, unit_s=60.0):
    """'30m', '2h', '90s', '30' / 30 (in unit_s, default minutes) -> seconds, else None."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr)?\s*", str(v if v is not None else "").lower())
    if not m:
        return None
    return float(m.group(1)) * {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600}.get(m.group(2), unit_s)


def keep_forecast(name, msg):
    """The latest 'simulation-forecast' message of a junction, kept for forecast-requests (FORECAST_CACHE_DIR)."""
    try:
        write_json_atomic(os.path.join(FORECAST_CACHE_DIR, safe_id(name) + ".json"),
                          {"junction": name, "received_at": now().isoformat(timespec="seconds"), "message": msg})
    except OSError as e:
        log(f"[WARN] could not keep the forecast of {name}: {e}")


def forecast_request_target(raw):
    """Backend 'forecast-request' -> (network of its corridor (corridor_id, else corridor), the time asked for =
    timestamp + horizon in epoch s, slot length asked for in s, warnings). horizon: '30m', '2h', or minutes;
    interval: minutes, default 5."""
    if not isinstance(raw, dict):
        raise RequestError("input", "the forecast-request must be a JSON object")
    known = list((vmb.load_json(os.path.join(BASE_DIR, CFG.get("junction_info", "junction_info.json")))
                  .get("junctions") or {}))
    spec = raw.get("corridor_id") or raw.get("corridor")
    if not spec:
        raise RequestError("input", "the forecast-request names no corridor ('corridor_id')")
    try:
        net = resolve_network({"network": spec}, known, [])
    except RequestError:
        if not raw.get("corridor_id") or not raw.get("corridor"):
            raise
        net = resolve_network({"network": raw["corridor"]}, known, [])
    horizon = duration_s(raw.get("horizon"))
    if horizon is None:
        raise RequestError("input", f"horizon '{raw.get('horizon')}' must be like '30m', '2h' or minutes")
    t0 = None
    if raw.get("timestamp"):
        try:
            t0 = datetime.fromisoformat(str(raw["timestamp"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            t0 = _epoch_s(raw["timestamp"])
    warnings = [] if t0 is not None else [f"timestamp '{raw.get('timestamp')}' not readable: the time received is used"]
    return net, (t0 if t0 is not None else time.time()) + horizon, duration_s(raw.get("interval") or 5), warnings


def forecast_request_inputs(raw):
    """Backend 'forecast-request' -> the request to simulate: for each junction of its corridor, the slot holding
    timestamp + horizon of the latest 'simulation-forecast' message received from it (keep_forecast)."""
    net, target, interval, warnings = forecast_request_target(raw)
    items, missing = [], []
    for n in net["junctions"]:
        p = os.path.join(FORECAST_CACHE_DIR, safe_id(n) + ".json")
        if not os.path.exists(p):
            missing.append(n)
            continue
        with open(p, "r", encoding="utf-8") as f:
            kept = json.load(f)
        payload, w = forecast_to_payload(kept["message"], n, target)
        fc = payload["forecast"]
        if interval and fc.get("slot_s") and abs(fc["slot_s"] - interval) > 1:
            w.append(f"{n}: the forecast slot is {fc['slot_s']:.0f} s, not the {interval:.0f} s interval asked for")
        warnings += w
        items.append(dict(payload, junction=n))
    if missing:
        raise RequestError("input", f"no simulation-forecast received yet from {', '.join(missing)} "
                                    f"(corridor '{net['name']}' needs the forecast of each of its junctions)")
    return {"network": net["id"] if net["id"] != "custom" else net["junctions"], "junctions": items,
            "warnings": warnings}


def keep_forecast_results(job, out):
    """The completed corridor results of a forecast run (the feed's forecast-simulation messages, a forecast-request's
    forecast-response), kept per ATCS corridor id and slot start in FORECAST_RESULTS_DIR, so a forecast-request for
    that slot is answered at once (stored_forecast_reply). A newer run of the same slot replaces it; slots that
    ended over queue_worker.forecast_results_keep_h (default 1) hours ago are deleted."""
    slot = job.forecast_slot or {}
    if job.mode not in ("forecast", "forecast_request") or not slot.get("start_ms") or not slot.get("end_ms"):
        return
    for _, m in out:
        if m.get("status") != "completed" or not m.get("corridor_id"):
            continue
        cid = atcs_corridor_id(job.network["id"]) if job.mode == "forecast_request" else m["corridor_id"]
        try:
            write_json_atomic(os.path.join(FORECAST_RESULTS_DIR, safe_id(cid), f"{slot['start_ms']}.json"),
                              {"slot_start_ms": slot["start_ms"], "slot_end_ms": slot["end_ms"], "message": m})
        except OSError as e:
            log(f"[WARN] could not keep the forecast result of {cid}: {e}")
    cutoff = (time.time() - float(QW.get("forecast_results_keep_h", 1)) * 3600) * 1000
    for d in os.listdir(FORECAST_RESULTS_DIR) if os.path.isdir(FORECAST_RESULTS_DIR) else []:
        for fn in os.listdir(os.path.join(FORECAST_RESULTS_DIR, d)):
            try:
                if fn.endswith(".json") and int(fn[:-5]) + 300000 < cutoff:
                    os.remove(os.path.join(FORECAST_RESULTS_DIR, d, fn))
            except (ValueError, OSError):
                continue


def stored_forecast_reply(job):
    """The forecast-response of a forecast-request answered from a kept result (keep_forecast_results) whose slot
    holds the time asked for, else None (then Vissim simulates it). Raises RequestError for a request that cannot
    be read (answered by the normal path, with the reason)."""
    raw = job.raw
    net, target, _, warnings = forecast_request_target(raw)
    cid = atcs_corridor_id(net["id"])
    d = os.path.join(FORECAST_RESULTS_DIR, safe_id(cid))
    best = None
    for fn in os.listdir(d) if os.path.isdir(d) else []:
        try:
            with open(os.path.join(d, fn), "r", encoding="utf-8") as f:
                kept = json.load(f)
        except (OSError, ValueError):
            continue
        if kept["slot_start_ms"] / 1000.0 <= target < kept["slot_end_ms"] / 1000.0:
            best = kept
            break
    if best is None:
        return None
    m = dict(best["message"])
    m.update({"type": "forecast-response", "status": "completed", "forecast_id": raw.get("forecast_id"),
              "request_id": job.rid, "timestamp": now().isoformat(timespec="seconds"),
              "corridor_id": raw.get("corridor_id") or cid, "corridor": raw.get("corridor") or m.get("corridor"),
              "simulated_at": best["message"].get("timestamp"),
              "warnings": warnings + list(m.get("warnings") or [])})
    return m


def write_json_atomic(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def save_skipped(mode, item, reason, keep=100):
    """Keeps the last 'keep' messages of a feed that could not be used, with the reason, so their format can be
    checked: vissim_models/_queue/_skipped/<feed>/."""
    try:
        d = os.path.join(SKIPPED_DIR, mode)
        who = safe_id((item.get("junction") or item.get("junction_id") or "unknown") if isinstance(item, dict) else "unknown")
        write_json_atomic(os.path.join(d, f"{now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}_{who}.json"),
                          {"received_at": now().isoformat(timespec="seconds"), "reason": reason, "message": item})
        for old in sorted(f for f in os.listdir(d) if f.endswith(".json"))[:-keep]:
            os.remove(os.path.join(d, old))
    except Exception as e:
        log(f"[WARN] could not keep the skipped {mode} message: {e}")


def _epoch_s(v):
    """Epoch seconds of an ATCS time (epoch ms or s), else None."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v / 1000.0 if v > 1e12 else v if v > 1e9 else None


def data_span(p):
    """(start, end) epoch seconds of a junction's traffic data: window_start / window_end, else the span of its stage
    timing (an ATCS scenario sends no window)."""
    s, e = _epoch_s(p.get("window_start")), _epoch_s(p.get("window_end"))
    if s is not None and e is not None:
        return s, e
    ts = [t for cyc in (p.get("stage_timing") or {}).values() if isinstance(cyc, dict)
          for v in cyc.values() if isinstance(v, dict)
          for t in (_epoch_s(v.get("start_time")), _epoch_s(v.get("end_time"))) if t is not None]
    return (min(ts), max(ts)) if ts else (None, None)


def data_period(item, period_s):
    """Period of a 5-minute message: the end of its recorded window (window_end, else window_start + window_sec)
    rounded to the nearest period_s boundary; the time it arrived when the message has no window times (the ATCS
    sends every window right after it ends). -> key: the period end in units of period_s, as a string."""
    end = _epoch_s(item.get("window_end"))
    if end is None and _epoch_s(item.get("window_start")) is not None:
        end = _epoch_s(item.get("window_start")) + float(item.get("window_sec") or period_s)
    return str(int(round((end if end is not None else time.time()) / period_s)))


def period_label(key, period_s):
    try:
        return datetime.fromtimestamp(int(key) * period_s, tz=IST).strftime("%H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return str(key)


def _order(key):
    try:
        return int(key)
    except (TypeError, ValueError):
        return -1          # batch of an older worker version (key 'current'): closed by the next period


class Collector:
    """Per-junction ATCS messages of one period -> one Vissim run of the whole network.

    periodic ('simulation_data'): every junction sends its 5-minute window right after it ends, seconds apart. The
    messages are grouped by their period (data_period); a batch closes when every junction has sent its window, when
    data of a later period arrives, or 'wait_s' after it opened (the junctions that sent data are then simulated
    without the rest). Data arriving after its period was closed is left out.
    forecast ('simulation-forecast'): the batch is one forecast slot (the slot_id of the slot simulated,
    forecast_slot_of), closed when every junction has sent it or 'wait_s' after it opened. A junction sending the
    same period / slot again replaces its data.
    Batches are kept on disk, so the messages can be acknowledged at once and a restart loses nothing."""

    def __init__(self, mode, expected, wait_s, on_close, ordered=False):
        self.mode, self.expected, self.wait_s, self.on_close = mode, list(expected), float(wait_s), on_close
        self.ordered = ordered           # keys are periods: a later period closes the earlier batches
        self.closed_upto = None          # latest period closed (ordered)
        self.closed = collections.deque(maxlen=100)   # keys closed (unordered: forecast slots), late messages left out
        self.dir = os.path.join(QUEUE_DIR, "_collect", mode)
        self.lock = threading.Lock()
        self.batches = {}
        for bid in sorted(os.listdir(self.dir)) if os.path.isdir(self.dir) else []:
            try:
                with open(os.path.join(self.dir, bid, "_batch.json"), "r", encoding="utf-8") as f:
                    b = json.load(f)
                b["items"] = {}
                for fn in os.listdir(os.path.join(self.dir, bid)):
                    if fn != "_batch.json" and fn.endswith(".json"):
                        with open(os.path.join(self.dir, bid, fn), "r", encoding="utf-8") as f:
                            it = json.load(f)
                        b["items"][it["junction"]] = it
                self.batches[b["key"]] = b
                log(f"{mode}: restored batch {bid} ({', '.join(b['items']) or 'empty'})")
            except (OSError, ValueError, KeyError) as e:
                log(f"[WARN] {mode}: could not restore batch {bid}: {e}")

    def add(self, key, junction, item):
        """-> junctions in the batch, or None when the data arrived after its period had been closed."""
        with self.lock:
            if self.ordered:
                if self.closed_upto is not None and _order(key) <= self.closed_upto:
                    return None
                for old in [k for k in self.batches if _order(k) < _order(key)]:
                    self._close(old, "data of the next period arrived")
            elif key in self.closed:
                return None              # a junction re-sending a slot already simulated
            b = self.batches.get(key)
            if b is None:
                bid = f"{self.mode}_{now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
                b = self.batches[key] = {"id": bid, "key": key, "opened": time.time(), "items": {}}
                write_json_atomic(os.path.join(self.dir, bid, "_batch.json"), {k: v for k, v in b.items() if k != "items"})
            b["items"][junction] = item
            write_json_atomic(os.path.join(self.dir, b["id"], safe_id(junction) + ".json"), item)
            n = len(b["items"])
            if set(self.expected) <= set(b["items"]):
                self._close(key, "every junction sent its data")
            return n

    def tick(self):
        with self.lock:
            for key, b in list(self.batches.items()):
                if time.time() - b["opened"] >= self.wait_s:
                    self._close(key, f"waited {self.wait_s:.0f} s for the other junctions")

    def _close(self, key, why):
        b = self.batches.pop(key)
        self.closed.append(key)
        if self.ordered:
            self.closed_upto = max(_order(key), self.closed_upto if self.closed_upto is not None else _order(key))
        items, warnings = b["items"], []
        if self.mode == "forecast":
            items, warnings = settle_forecast_batch(items)
        missing = [j for j in self.expected if j not in items]
        names = [j for j in self.expected if j in items] + [j for j in items if j not in self.expected]
        warnings = [w for it in items.values() for w in it.pop("_warnings", [])] + warnings
        if missing:
            warnings.append(f"no {self.mode} data from {', '.join(missing)} ({why}): simulated without "
                            + ("it" if len(missing) == 1 else "them"))
        req = {"request_id": b["id"], "mode": self.mode, "network": names,
               "junctions": [items[j] for j in names], "warnings": warnings,
               "collected": {"opened_at": datetime.fromtimestamp(b["opened"], tz=IST).isoformat(timespec="seconds"),
                             "closed_because": why, "junctions": names, "missing": missing}}
        write_json_atomic(os.path.join(PENDING_DIR, f"{int(time.time() * 1000)}_{b['id']}.json"), req)
        shutil.rmtree(os.path.join(self.dir, b["id"]), ignore_errors=True)
        log(f"{self.mode}: batch {b['id']} closed ({why}): {', '.join(names)} -> queued for Vissim")
        self.on_close()


# ---------------------------------------------------------------------------
# Housekeeping: old runs, log file
# ---------------------------------------------------------------------------

RUN_FOLDER = re.compile(r"^(5min|scenario|forecast|rmq)_.+_\d{8}_\d{6}$")   # run folders made by this worker
GB_PER_DAY = 11          # 288 five-minute network runs a day at ~37 MB each (Vissim model, outputs, vehicle record)


def prune_old_runs(days, viewer_hours=0):
    """Deletes the worker's run folders (vissim_models/5min_... etc.) and request folders (_queue/<request id>) not
    changed for 'days' days, else the disk fills up; manual runs and the _collect / _pending / _outbox work files are
    kept. days = 0 keeps everything. The 3D replay pages of those runs (results/network_editor.html, viewer.json of
    an offline request) are deleted after viewer_hours (0 = kept with the run)."""
    runs = [os.path.join(MODELS_DIR, d) for d in os.listdir(MODELS_DIR) if RUN_FOLDER.match(d)]
    requests = [os.path.join(QUEUE_DIR, d) for d in os.listdir(QUEUE_DIR) if not d.startswith("_")]
    if days > 0:
        cutoff, n, freed = time.time() - days * 86400, 0, 0
        for p in runs + requests:
            try:
                if not os.path.isdir(p) or os.path.getmtime(p) >= cutoff:
                    continue
                size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(p) for f in fs)
            except OSError:
                continue
            shutil.rmtree(p, ignore_errors=True)
            if not os.path.exists(p):
                n, freed = n + 1, freed + size
        if n:
            log(f"removed {n} run folder(s) older than {days:g} day(s) ({freed / 1e9:.1f} GB; queue_worker.keep_runs_days)")
    if viewer_hours > 0:
        cutoff, n = time.time() - viewer_hours * 3600, 0
        pages = [os.path.join(p, "results", "network_editor.html") for p in runs] + \
                [os.path.join(p, "viewer.json") for p in requests]
        for f in pages:
            try:
                if os.path.getmtime(f) < cutoff:
                    os.remove(f)
                    n += 1
            except OSError:
                continue                 # no page (deleted with its run, or never made)
        if n:
            log(f"removed {n} 3D replay page(s) older than {viewer_hours:g} h (queue_worker.viewer.keep_hours)")
    free = shutil.disk_usage(MODELS_DIR).free / 1e9
    if free < 10:
        log(f"[WARN] only {free:.1f} GB free on the disk of {MODELS_DIR}: lower queue_worker.keep_runs_days "
            f"or free up space (Vissim runs fail on a full disk)")


class RotatingLog:
    """stdout / stderr of the background worker -> worker.log, rolled over to worker.log.1 .. .N at max_mb."""

    encoding = "utf-8"

    def __init__(self, path, max_mb=20, keep=5):
        self.path, self.max_bytes, self.keep = path, int(max_mb * 1024 * 1024), max(1, int(keep))
        self.lock = threading.Lock()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "a", encoding="utf-8", errors="replace")
        self.size = os.path.getsize(path)

    def write(self, s):
        with self.lock:
            self.f.write(s)
            self.f.flush()
            self.size += len(s.encode("utf-8", "replace"))
            if self.size >= self.max_bytes:
                self.f.close()
                try:
                    for i in range(self.keep - 1, 0, -1):
                        if os.path.exists(f"{self.path}.{i}"):
                            os.replace(f"{self.path}.{i}", f"{self.path}.{i + 1}")
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass                     # the log is open elsewhere: keep writing, retried after max_mb more
                self.f = open(self.path, "a", encoding="utf-8", errors="replace")
                self.size = 0
        return len(s)

    def flush(self):
        with self.lock:
            self.f.flush()

    def isatty(self):
        return False


# ---------------------------------------------------------------------------
# RabbitMQ consumer
# ---------------------------------------------------------------------------

class Worker:
    def __init__(self, settings):
        self.s = settings
        self.run_lock = threading.Lock()       # one Vissim run at a time, also across a reconnect
        self.current = None
        self.ch = None                         # channel of the live connection (None while disconnected)
        self.wake = threading.Event()
        self.known = list((vmb.load_json(os.path.join(BASE_DIR, CFG.get("junction_info", "junction_info.json")))
                           .get("junctions") or {}))
        net = QW.get("collect_network", "all")
        expected = self.known if net == "all" else list(runner.corridor_presets(CFG)[net]["junctions"])
        waits = QW.get("collect_wait_s") or {}
        self.period_s = float(QW.get("period_s", 300))
        self.collectors = {m: Collector(m, expected, waits.get(m, 300 if m == "periodic" else 120), self.wake.set,
                                        ordered=(m == "periodic"))
                           for m in ("periodic", "forecast") if m in settings["feeds"]}

    # ---- whole requests (scenario, direct Vissim request): acknowledged once their result is published
    def on_request(self, mode):
        def cb(ch, method, props, body):
            threading.Thread(target=self.handle, args=(mode, ch, method.delivery_tag, method.redelivered, props, body),
                             daemon=True).start()
        return cb

    def output_queue(self, mode, kind, props=None):
        return queue_for(self.s, mode, kind, props)

    def handle(self, mode, ch, tag, redelivered, props, body):
        if mode == "forecast_request":
            self.forecast_ack(ch, props, body)
            if self.answer_stored(ch, tag, props, body):
                return
        with self.run_lock:
            try:
                job = self.current = Job(body, props, redelivered, mode)
                log(f"{mode.upper()} {job.rid} received ({len(body) / 1024:.0f} KB){' - redelivered' if redelivered else ''}")
                out = job.stored_response()
                if out:
                    log("  already simulated: sending the stored response")
                else:
                    def on_ack(m):
                        self.log_inputs(job)
                        for a in job.scenario_acks():
                            self.send(ch, self.output_queue(mode, "result", props), a, props)
                        if SEND_ACK:
                            self.send(ch, self.output_queue(mode, "result", props), m, props)
                    out = job.execute(on_ack)
                    if job.viewer is not None:       # via the outbox: sent after a lost connection too
                        self.deliver_viewer(job)
            except Exception as e:           # never leave the request unanswered (prefetch 1 would stall the worker)
                traceback.print_exc()
                spare = Job(body, props, redelivered, mode)
                job, out, reply = None, spare.failed("worker", f"{type(e).__name__}: {e}"), spare.reply_queue
            else:
                reply = job.reply_queue          # a forecast-request's 'reply_queue'
            finally:
                self.current = None
            for i, (kind, m) in enumerate(out):      # the last message acknowledges the request
                last = i == len(out) - 1
                q = reply if reply and kind == "result" else self.output_queue(mode, kind, props)
                self.send(ch, q, m, props, ack_tag=tag if last else None, job=job if last else None)

    def forecast_ack(self, ch, props, body):
        """queue_worker.forecast_ack (default on): a "forecast-ack" as soon as a forecast-request arrives, on its
        reply queue, like the scenario "simulation-ack": the backend shows the forecast as processing once it has it."""
        if not QW.get("forecast_ack", True):
            return
        job = Job(body, props, mode="forecast_request")
        raw = job.raw if isinstance(job.raw, dict) else {}
        m = {"type": "forecast-ack", "forecast_id": raw.get("forecast_id") or job.rid, "request_id": job.rid,
             "corridor_id": raw.get("corridor_id"), "status": "started", "ack": True,
             "timestamp": now().isoformat(timespec="seconds"), "message": "forecast started"}
        self.send(ch, job.reply_queue or self.output_queue("forecast_request", "result", props), m, props)

    def answer_stored(self, ch, tag, props, body):
        """A forecast-request whose slot was already simulated (keep_forecast_results): answered at once from that
        result, without waiting for Vissim. -> False when there is none (the request is then simulated)."""
        job = Job(body, props, mode="forecast_request")
        try:
            m = stored_forecast_reply(job)
        except RequestError:
            return False                     # answered by the normal path, with the reason
        except Exception as e:
            log(f"[WARN] forecast-request {job.rid}: stored results not readable ({type(e).__name__}: {e})")
            return False
        if m is None:
            return False
        log(f"FORECAST_REQUEST {job.rid} answered from the simulation of slot {m.get('slot_id')} "
            f"made at {str(m.get('simulated_at'))[11:19]}")
        self.send(ch, job.reply_queue or self.output_queue("forecast_request", "result", props), m, props, ack_tag=tag)
        return True

    def send(self, ch, queue, msg, props, ack_tag=None, job=None):
        """Publishes from the connection's own thread; the request is acknowledged after its response is stored
        by the broker."""
        def cb():
            try:
                n = publish(ch, queue, msg, props)
                self.log_sent(queue, msg, n)
            except (pika.exceptions.UnroutableError, pika.exceptions.NackError) as e:
                log(f"[ERROR] '{queue}' did not accept the {msg['type']} of {msg.get('request_id')}: {e}"
                    + (f"; it is kept in {job.dir}" if job else ""))
            except Exception as e:
                log(f"[ERROR] could not publish the {msg['type']} of {msg.get('request_id')}: {e}")
                return                      # connection lost: the request is redelivered and answered again
            if ack_tag is not None:
                ch.basic_ack(delivery_tag=ack_tag)
        try:
            ch.connection.add_callback_threadsafe(cb)
        except Exception as e:
            log(f"[WARN] RabbitMQ connection lost during the run ({e}); the response is stored"
                + (f" in {job.dir}" if job else "") + " and sent when the request is redelivered")

    @staticmethod
    def log_inputs(job):
        for i in job.inputs:
            log(f"  {i['junction']:20s} {i['cycles']} cycles, {i['vehicles']} vehicles, "
                f"{(i['window_start'] or '')[11:19]}-{(i['window_end'] or '')[11:19]} IST  <- {str(i['source'])[:60]}")

    @staticmethod
    def log_sent(queue, msg, n):
        size = f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.1f} KB"
        if msg["type"] == "simulation-ack":
            log(f"  -> '{queue}': simulation-ack {msg.get('scenario_id')} ({msg.get('status')}) "
                f"controller {msg.get('junction_controller_id')}")
            return
        if msg["type"] == "forecast-ack":
            log(f"  -> '{queue}': forecast-ack {msg.get('forecast_id')} ({msg.get('status')})")
            return
        if msg["type"] == "vissim-simulation-ack":
            log(f"  -> '{queue}': {msg['type']} ({msg['status']})")
            return
        if msg["type"] == "vissim-simulation-viewer":
            log(f"  -> '{queue}': 3D replay of {msg.get('request_id')} ({size} message"
                + (f", expires {str(msg['expires_at'])[:16].replace('T', ' ')}" if msg.get("expires_at") else "") + ")")
            return
        key = {"junction-performance": "junction", "corridor-performance": "corridor_id", "scenario-simulation": "scenario_id",
               "forecast-simulation": "slot_id", "forecast-response": "forecast_id"}.get(msg["type"], "request_id")
        what = msg.get(key) if msg["type"] not in ("forecast-simulation", "forecast-response") or not msg.get("corridor_id") \
            else f"{msg.get(key)} corridor {msg.get('corridor_id')}"
        log(f"RESULT {msg['type']} {what} {str(msg.get('status')).upper()} -> '{queue}' ({size})"
            + (f": {msg['error']['message']}" if msg.get("error") else ""))

    # ---- one junction per message (5-minute data, forecasts): stored in a batch, acknowledged at once
    def on_feed(self, mode):
        def cb(ch, method, props, body):
            try:
                raw = json.loads(body.decode("utf-8-sig"))
                if isinstance(raw, dict) and raw.get("type") == "simulation-scenario":
                    # the ATCS also sends scenario runs on the data queue: simulate them as scenarios
                    rid = safe_id(request_id_of(raw, props, body))
                    write_json_atomic(os.path.join(PENDING_DIR, f"{int(time.time() * 1000)}_{rid}.json"),
                                      dict(raw, request_id=rid, mode="scenario"))
                    log(f"{mode}: scenario {rid} received on the data queue -> queued for Vissim")
                    self.wake.set()
                else:
                    for it in (raw if isinstance(raw, list) else [raw]):
                        try:
                            self.collect(mode, it)
                        except RequestError as e:
                            log(f"[WARN] {mode}: junction data skipped - {e}")
                            save_skipped(mode, it, str(e))
            except Exception as e:
                log(f"[WARN] {mode}: message dropped ({type(e).__name__}: {e})")
            ch.basic_ack(delivery_tag=method.delivery_tag)
        return cb

    def collect(self, mode, it):
        if not isinstance(it, dict):
            raise RequestError("input", "not a JSON object")
        name = canonical_junction(it, self.known)
        if not name:
            raise RequestError("input", f"unknown junction '{it.get('junction') or it.get('junction_id')}' "
                                        f"(known: {', '.join(self.known)})")
        if mode == "forecast":
            keep_forecast(name, it)                  # for forecast-requests, whatever slot the batch simulates
            forecast_to_payload(it, name)            # a message without any usable slot is skipped here
            # grouped by the slot asked for (queue_worker.forecast_slot), the same for every junction; the slot
            # simulated is chosen when the batch closes (settle_forecast_batch)
            payload, key = {"junction": name, "_forecast_message": it}, forecast_batch_key(it)
            what = f" (slot {key})"
        else:
            payload, key = dict(it, junction=name), data_period(it, self.period_s)
            what = f" (period ending {period_label(key, self.period_s)})"
            try:
                # for the forecasts of the following days (timing_of_earlier_day); a message that only links to its
                # data has no stage_timing yet - its timing is kept when the batch loads it (Job.prepare)
                keep_signal_timing(name, it)
            except Exception as e:
                log(f"[WARN] {mode}: signal timing of {name} not kept for the forecasts ({type(e).__name__}: {e})")
        c = self.collectors[mode]
        n = c.add(key, name, payload)
        if n is None:
            log(f"[WARN] {mode}: {name}{what} arrived after its period had been simulated - left out")
            return
        log(f"{mode}: {name} received{what} - {n}/{len(c.expected)} junctions of the batch")

    def run_pending(self):
        """Collected runs (and scenarios from the data queue), oldest first, one Vissim run at a time; RabbitMQ
        keeps receiving meanwhile. Results go through the outbox, so a broker outage loses none. The folder is read
        again after every run, so 5-minute batches that closed meanwhile are seen (skip_outdated)."""
        os.makedirs(PENDING_DIR, exist_ok=True)
        pruned = 0
        while True:
            self.wake.wait(5)
            self.wake.clear()
            if time.time() - pruned >= 600:              # at the start, then every 10 min: old runs and replay pages
                pruned = time.time()
                with self.run_lock:
                    try:
                        prune_old_runs(float(QW.get("keep_runs_days", 3)), VIEWER["keep_hours"])
                    except Exception as e:
                        log(f"[WARN] could not remove old runs: {type(e).__name__}: {e}")
            for c in self.collectors.values():
                c.tick()
            while True:
                files = self.skip_outdated(sorted(f for f in os.listdir(PENDING_DIR) if f.endswith(".json")))
                if not files:
                    break
                fn = files[0]
                path = os.path.join(PENDING_DIR, fn)
                try:
                    with open(path, "rb") as f:
                        body = f.read()
                    mode = json.loads(body.decode("utf-8")).get("mode") or "periodic"
                except (OSError, ValueError) as e:
                    log(f"[ERROR] unreadable queued run {fn}: {e}; moved to _pending/bad")
                    os.makedirs(os.path.join(PENDING_DIR, "bad"), exist_ok=True)
                    os.replace(path, os.path.join(PENDING_DIR, "bad", fn))
                    continue
                with self.run_lock:
                    job = self.current = Job(body, mode=mode)
                    log(f"{mode.upper()} RUN {job.rid}")
                    try:
                        def on_ack(m):
                            self.log_inputs(job)
                            for a in job.scenario_acks():
                                self.deliver(self.output_queue(mode, "result"), a)
                            if SEND_ACK:
                                self.deliver(self.output_queue(mode, "result"), m)
                        out = job.execute(on_ack)
                        if job.viewer is not None:
                            self.deliver_viewer(job)
                        for kind, m in out:          # junction + corridor performance, or one result
                            self.deliver(self.output_queue(mode, kind), m)
                    finally:
                        self.current = None
                os.remove(path)

    def skip_outdated(self, files):
        """queue_worker.periodic_latest_only: when several 5-minute batches wait (a run takes longer than the 5-minute
        period, or a backlog after a stop), only the newest is simulated; each older one is answered with a failed
        junction-performance message per junction (error stage 'skipped'), so the results stay current instead of
        falling further behind. -> the files still to run."""
        per = [f for f in files if PERIODIC_FILE.match(f)]
        if not LATEST_ONLY or len(per) < 2:
            return files
        newest = per[-1][per[-1].index("_") + 1:-5]
        for fn in per[:-1]:
            path = os.path.join(PENDING_DIR, fn)
            try:
                with open(path, "rb") as f:
                    job = Job(f.read(), mode="periodic")
                for kind, m in job.failed("skipped", f"not simulated: the newer 5-minute batch {newest} was already "
                                                     "waiting, and only the newest is simulated when the worker is behind"):
                    self.deliver(self.output_queue("periodic", kind), m)
                os.remove(path)
                log(f"periodic: batch {job.rid} skipped (out of date: {newest} is newer)")
            except (OSError, ValueError) as e:
                log(f"[WARN] could not skip the out-of-date batch {fn}: {e}")
        return [f for f in files if f not in per[:-1]]

    def deliver_viewer(self, job):
        """Sends the 3D replay message and keeps a copy of it, without the file data, as viewer_message.json in the
        request folder (_queue/<request id>), next to response.json: what the viewer queue received, minus the pages."""
        try:
            write_json_atomic(os.path.join(job.dir, "viewer_message.json"),
                              dict(job.viewer, files=[dict(f, data=f"<{f.get('encoding')} data of {f.get('size_bytes')} bytes, "
                                                                     "not kept here>" if f.get("data") else None)
                                                      for f in job.viewer.get("files") or []]))
        except OSError as e:
            log(f"[WARN] could not keep a copy of the 3D replay message: {e}")
        self.deliver(self.s["viewer_queue"], job.viewer, job.viewer_expires)

    def deliver(self, queue, msg, expires=None):
        """Stores a message in the outbox and asks the connection thread to publish it. expires (epoch s): not sent
        after that, and RabbitMQ deletes it then if nobody has taken it."""
        write_json_atomic(os.path.join(OUTBOX_DIR, f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.json"),
                          {"queue": queue, "message": msg, **({"expires": expires} if expires else {})})
        ch = self.ch
        if ch is not None:
            try:
                ch.connection.add_callback_threadsafe(self.flush_outbox)
            except Exception:
                pass                         # sent after the reconnect

    def flush_outbox(self):
        """Publishes the outbox, oldest first (on the connection thread)."""
        ch = self.ch
        if ch is None or not os.path.isdir(OUTBOX_DIR):
            return
        for fn in sorted(f for f in os.listdir(OUTBOX_DIR) if f.endswith(".json")):
            p = os.path.join(OUTBOX_DIR, fn)
            with open(p, "r", encoding="utf-8") as f:
                o = json.load(f)
            ttl_ms = (o["expires"] - time.time()) * 1000 if o.get("expires") else None
            if ttl_ms is not None and ttl_ms <= 0:
                log(f"{o['message']['type']} of {o['message'].get('request_id')} expired before the broker took it: dropped")
                os.remove(p)
                continue
            try:
                n = publish(ch, o["queue"], o["message"], expiration_ms=ttl_ms)
            except (pika.exceptions.UnroutableError, pika.exceptions.NackError) as e:
                log(f"[ERROR] '{o['queue']}' did not accept the {o['message']['type']} of "
                    f"{o['message'].get('request_id')}: {e}; moved to _outbox/refused")
                os.makedirs(os.path.join(OUTBOX_DIR, "refused"), exist_ok=True)
                os.replace(p, os.path.join(OUTBOX_DIR, "refused", fn))
                continue
            except Exception as e:
                log(f"[WARN] outbox not sent yet ({e}); retried after the reconnect")
                return
            os.remove(p)
            self.log_sent(o["queue"], o["message"], n)

    def serve(self):
        s = self.s
        log("=" * 78)
        log("NAGPUR ATCS - PTV VISSIM SIMULATION WORKER (RabbitMQ)")
        log(f"  broker          {s['host']}:{s['port']} vhost '{s['vhost']}' user '{s['user']}'")
        for m, f in s["feeds"].items():
            log(f"  {m:9s}       '{f['queue']}' -> " + " + ".join(f"'{q}'" for q in f["outputs"].values()))
        hours = VIEWER["keep_hours"]
        log("  3D replay       " + (f"'{s['viewer_queue']}'" + (f", deleted after {hours:g} h" if hours > 0 else "")
                                    if VIEWER["delivery"] == "queue" else "not sent (viewer.delivery none)"))
        log(f"  Vissim          {vmb.vissim_paths(CFG)[0]}   licence: {(CFG.get('license') or {}).get('type', 'student')}")
        log(f"  runs            {MODELS_DIR}   work files: {QUEUE_DIR}")
        days = float(QW.get("keep_runs_days", 3))
        log("  kept            " + (f"{days:g} day(s), older runs are deleted" if days > 0 else "every run (keep_runs_days 0)"))
        log("=" * 78)
        threading.Thread(target=build_signal_timing_library, daemon=True).start()   # once: timings of the runs on this PC
        threading.Thread(target=self.run_pending, daemon=True).start()
        delay = 3
        while True:
            conn = None
            try:
                log(f"connecting to {s['host']}:{s['port']} ...")
                conn = pika.BlockingConnection(connection_parameters(s))
                ch = conn.channel()
                for f in s["feeds"].values():
                    for q in (f["queue"], *f["outputs"].values()):
                        ch = declare_queue_safely(ch, conn, q)
                if VIEWER["delivery"] == "queue":
                    ch = declare_queue_safely(ch, conn, s["viewer_queue"])
                ch.confirm_delivery()
                ch.basic_qos(prefetch_count=1)
                for m, f in s["feeds"].items():
                    ch.basic_consume(queue=f["queue"],
                                     on_message_callback=self.on_feed(m) if m in self.collectors else self.on_request(m))
                self.ch = ch
                self.flush_outbox()
                delay = 3
                log(f"READY - waiting on {', '.join(repr(f['queue']) for f in s['feeds'].values())} (Ctrl+C to stop)")
                ch.start_consuming()
            except KeyboardInterrupt:
                log("stopping")
                break
            except pika.exceptions.AMQPConnectionError as e:
                log(f"[CONN] RabbitMQ not reachable / connection lost: {e!r}; retrying in {delay} s")
            except Exception as e:
                traceback.print_exc()
                log(f"[ERROR] {type(e).__name__}: {e}; reconnecting in {delay} s")
            finally:
                self.ch = None
                if conn is not None and conn.is_open:
                    try:
                        conn.close()
                    except Exception:
                        pass
            try:
                time.sleep(delay)
            except KeyboardInterrupt:
                break
            delay = min(delay * 2, 60)
        job = self.current
        if job is not None and job.proc is not None and job.proc.poll() is None:
            log(f"stopping the running simulation of {job.rid} (it runs again at the next start)")
            kill_tree(job.proc)


def single_instance(log_path=None):
    """Only one worker per machine: Vissim runs one model at a time. A second one stops with exit code 3."""
    os.makedirs(QUEUE_DIR, exist_ok=True)
    f = open(os.path.join(QUEUE_DIR, "worker.lock"), "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        msg = "[ERROR] another vissim_queue_worker.py is already running on this machine: this one stops"
        print(msg, file=sys.stderr, flush=True)
        if log_path:                 # the running worker has the log open: Python can still append to it (cmd cannot)
            try:
                with open(log_path, "a", encoding="utf-8") as lf:
                    lf.write(f"[{now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
            except OSError:
                pass
        sys.exit(3)                  # start_worker_background.bat: this copy stops instead of restarting
    return f


def preflight(s):
    """This PC before the broker: Python, PTV Vissim and its licence, junction info, broker login, disk. -> errors"""
    errors = []

    def note(level, text):
        log(f"  [{level}] {text}")
        if level == "ERROR":
            errors.append(text)

    def same(a, b):
        return os.path.normcase(os.path.normpath(a or "-")) == os.path.normcase(os.path.normpath(b or "-"))

    log(f"checking {socket.gethostname()}: {BASE_DIR}")
    ok_py = sys.version_info >= (3, 8)
    note("OK" if ok_py else "ERROR", f"Python {sys.version.split()[0]} ({sys.executable})"
         + ("" if ok_py else ": Python 3.8 or newer is needed (tested with 3.10)"))
    exe, defaults = vmb.vissim_paths(CFG)
    if not os.path.exists(exe):
        note("ERROR", f"PTV Vissim not found ({exe or 'no path set'}): install it, or set VISSIM_EXE in .env")
    else:
        note("OK", f"PTV Vissim {exe}"
             + ("" if same(exe, CFG.get("vissim_exe")) else " (found on this PC; VISSIM_EXE in .env picks another)"))
    if not os.path.exists(defaults):
        note("ERROR", f"Vissim defaults.inpx not found ({defaults or 'no path set'}): set VISSIM_DEFAULTS_INPX in .env")
    lic, student_exe = CFG.get("license") or {}, "student" in exe.lower()
    if lic.get("type", "student") == "student":
        note("WARN", f"Student licence limits (network <= {lic.get('student_max_extent_m', 990):g} m, simulation <= "
                     f"{lic.get('student_max_sim_period_s', 600):g} s, <= {lic.get('student_max_signal_controllers', 10)} "
                     f"signal controllers); a production deployment normally needs a full PTV Vissim licence"
                     + ("" if student_exe or not os.path.exists(exe) else
                        " - this Vissim is a full version: set VISSIM_LICENSE=full in .env"))
    elif student_exe:
        note("ERROR", f"the licence is set to '{lic.get('type')}' but this Vissim is a Student version: set "
                      f"VISSIM_LICENSE=student in .env")
    else:
        note("OK", "full PTV Vissim licence (no Student limits)")
    if VIEWER["delivery"] not in ("queue", "none"):
        note("ERROR", f"vissim_config.json queue_worker.viewer.delivery '{VIEWER['delivery']}' must be queue or none")
    else:
        outs = [q for f in s["feeds"].values() for q in f["outputs"].values()]
        note("OK", "results to " + ", ".join(f"'{q}'" for q in dict.fromkeys(outs)) + "; 3D replay " + (
            f"to '{s['viewer_queue']}'" + (f", deleted after {VIEWER['keep_hours']:g} h" if VIEWER["keep_hours"] > 0 else "")
            if VIEWER["delivery"] == "queue" else "not sent"))
    ji = CFG.get("junction_info", "junction_info.json")
    known = vmb.load_json(os.path.join(BASE_DIR, ji)).get("junctions") or {}
    note("OK" if known else "ERROR", f"{ji}: {len(known)} junction(s)" if known else f"{ji} is missing or has no junctions")
    if s["password"] == "change_me":
        note("ERROR", "RABBITMQ_PASS in .env is still 'change_me' (from .env.example): set the broker password")
    elif s["user"] == "guest" or s["password"] == "guest":
        note("WARN" if s["host"] in ("localhost", "127.0.0.1") else "ERROR",
             "no broker login (RabbitMQ refuses 'guest' from other PCs): copy .env.example to .env and set "
             "RABBITMQ_HOST / RABBITMQ_USER / RABBITMQ_PASS")
    else:
        note("OK", f"broker login '{s['user']}' for {s['host']}:{s['port']}")
    if len(MODELS_DIR) > 150:
        note("WARN", f"the run folders are in a {len(MODELS_DIR)}-character path ({MODELS_DIR}): Vissim cannot write its "
                     f"results database (stops, queues, delays) past the Windows 260-character path limit; use a short "
                     f"folder such as C:\\ATCS_Vissim (make_deploy_package.bat)")
    if any(x == "onedrive" or x.startswith("onedrive - ") for x in os.path.normcase(MODELS_DIR).split(os.sep)):
        note("WARN", f"the runs are written into OneDrive ({MODELS_DIR}): syncing locks the Vissim files and uploads "
                     f"~{GB_PER_DAY} GB a day; copy the project to a local folder (make_deploy_package.bat)")
    days = float(QW.get("keep_runs_days", 3))
    free = shutil.disk_usage(MODELS_DIR if os.path.isdir(MODELS_DIR) else BASE_DIR).free / 1e9
    if days <= 0:
        note("WARN", f"{free:.0f} GB free; queue_worker.keep_runs_days = 0 keeps every run (~{GB_PER_DAY} GB a day)")
    else:
        enough = free >= days * GB_PER_DAY + 10
        note("OK" if enough else "WARN", f"{free:.0f} GB free; the runs of the last {days:g} day(s) take about "
                                         f"{days * GB_PER_DAY:.0f} GB (queue_worker.keep_runs_days)"
             + ("" if enough else ": free up space or keep fewer days"))
    return errors


def check(s):
    errors = preflight(s)
    log(f"connecting to {s['host']}:{s['port']} vhost '{s['vhost']}' as '{s['user']}' ...")
    try:
        conn = pika.BlockingConnection(connection_parameters(s))
    except pika.exceptions.AMQPError as e:
        log(f"[ERROR] RabbitMQ not reachable: {e!r}")
        return 1
    ch = conn.channel()
    queues = [q for f in s["feeds"].values() for q in (f["queue"], *f["outputs"].values())]
    if VIEWER["delivery"] == "queue":
        queues.append(s["viewer_queue"])
    for q in dict.fromkeys(queues):
        ch = declare_queue_safely(ch, conn, q)
        r = ch.queue_declare(queue=q, passive=True)
        log(f"  queue '{q}': {r.method.message_count} message(s) waiting, {r.method.consumer_count} consumer(s)")
    conn.close()
    log("RabbitMQ OK")
    if errors:
        log(f"[ERROR] {len(errors)} problem(s) on this PC (above): fix them before starting the worker")
        return 1
    return 0


def feed_files_request(mode, paths):
    """ATCS messages of the periodic / forecast feed read from files -> the request their batch would give."""
    known = list((vmb.load_json(os.path.join(BASE_DIR, CFG.get("junction_info", "junction_info.json")))
                  .get("junctions") or {}))
    names, payloads, warnings = [], [], []
    for p in paths:
        with open(p, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
        for it in (raw if isinstance(raw, list) else [raw]):
            name = canonical_junction(it, known)
            if not name:
                raise SystemExit(f"[ERROR] {p}: unknown junction '{it.get('junction') or it.get('junction_id')}'")
            if mode == "forecast":
                it, w = forecast_to_payload(it, name)
                warnings += w
            names.append(name)
            payloads.append(dict(it, junction=name))
    rid = f"{mode}_file_{now().strftime('%Y%m%d_%H%M%S')}"
    return json.dumps({"request_id": rid, "network": names, "junctions": payloads, "warnings": warnings}).encode("utf-8")


def run_file(path, response_path=None, mode="request", feed_files=None):
    if feed_files:
        body = feed_files_request(mode, feed_files)
    else:
        with open(path, "rb") as f:
            body = f.read()
    job = Job(body, mode=mode)
    log(f"{mode.upper()} {job.rid} from {path or ', '.join(feed_files)} (no RabbitMQ)")
    out = job.execute(lambda m: log(f"  {m['type']} ({m['status']}): network {m['network']['id']}, "
                                    + ", ".join(f"{i['junction']} {i['vehicles']} veh" for i in m["inputs"])))
    if response_path:
        with open(response_path, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
    s = rabbit_settings()
    for n, (kind, m) in enumerate(out, 1):   # every message as a file, and the queue it would go to
        p = os.path.join(job.dir, f"message_{n}_{m['type']}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=2)
        Worker.log_sent(queue_for(s, mode, kind), m, len(json.dumps(m, ensure_ascii=False).encode("utf-8")))
    if job.viewer is not None:               # what the viewer queue would get
        vp = os.path.join(job.dir, "viewer.json")
        with open(vp, "w", encoding="utf-8") as f:
            json.dump(job.viewer, f, ensure_ascii=False)
        Worker.log_sent(s["viewer_queue"], job.viewer, os.path.getsize(vp))
    log(f"messages: {job.dir}")
    for w in job.warnings:
        log(f"  warning: {w}")
    return out


def main():
    ap = argparse.ArgumentParser(description="ATCS simulation requests from RabbitMQ -> PTV Vissim -> results + HTML back")
    ap.add_argument("--request", help="process one request JSON file without RabbitMQ")
    ap.add_argument("--response", help="with --request: write the response message to this file")
    ap.add_argument("--feed", choices=["periodic", "forecast", "scenario", "forecast_request"],
                    help="without RabbitMQ: simulate ATCS messages of this feed from files (periodic / forecast: one "
                         "file per junction message, given after --feed; scenario / forecast_request: use --request; "
                         "a forecast_request uses the forecasts kept in vissim_models/_queue/_forecast)")
    ap.add_argument("files", nargs="*", help="with --feed periodic / forecast: the junction message files")
    ap.add_argument("--check", action="store_true",
                    help="check this PC (Vissim, licence, broker login, disk), then the RabbitMQ connection and the "
                         "feed queues, and exit")
    ap.add_argument("--log", nargs="?", const=os.path.join(QUEUE_DIR, "worker.log"), metavar="FILE",
                    help="write the output to FILE (default vissim_models/_queue/worker.log), rolled over at "
                         "queue_worker.log_max_mb (start_worker_background.bat uses it)")
    args = ap.parse_args()
    if args.request or args.files:
        out = run_file(args.request, args.response, args.feed or "request",
                       args.files if args.feed in ("periodic", "forecast") else None)
        sys.exit(0 if out and all(m.get("status") == "completed" for _, m in out) else 1)
    if pika is None:
        raise SystemExit("[ERROR] the 'pika' package is missing: run setup_windows.bat (it installs it into .venv)")
    s = rabbit_settings()
    if args.check:
        sys.exit(check(s))
    lock = single_instance(args.log)   # noqa: F841 (held while the worker runs)
    if args.log:                    # after the lock: only the running worker writes (and rolls over) the log
        sys.stdout = sys.stderr = RotatingLog(args.log, float(QW.get("log_max_mb", 20)), int(QW.get("log_files_kept", 5)))
    Worker(s).serve()


if __name__ == "__main__":
    main()
