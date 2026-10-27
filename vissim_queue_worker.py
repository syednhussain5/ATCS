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
  forecast-response      one per forecast-request: the forecast-simulation message of the requested corridor (same
                         fields) for the slot at the request's timestamp + horizon, with its forecast_id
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
     RabbitMQ deletes it after viewer.keep_hours (2) if nobody took it; the pages on this PC go then too.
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
# Units are in the key: _s seconds, _m metres, _kmh km/h, _pct percent, _veh_h / _pcu_h vehicles / PCU per hour,
# _veh_hours vehicle-hours, _veh_km vehicle-km, _l_h / _kg_h / _g_h litres / kilograms / grams per hour (the
# 'emissions' block: fuel and exhaust emissions, vehicle_emissions.py). A metric that could not be measured is null.
# ---------------------------------------------------------------------------

class Metrics:
    """Builds the metric blocks of the result messages from the run's results (vissim_kpis.json: all metrics,
    simulation_results.json: approach and road names, evaluation windows). Junctions carry the ATCS junction_id of
    their input message, corridors the ATCS corridor id."""

    def __init__(self, kpis, results, inputs):
        self.k, self.r = kpis or {}, results or {}
        self.ids = {i["junction"]: i for i in inputs}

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
        out = {
            "demand_veh_h": jk.get("demand_vph"), "demand_pcu_h": jk.get("demand_pcu_h"),
            "throughput_veh_h": jk.get("throughput_vph"), "throughput_pcu_h": jk.get("throughput_pcu_h"),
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
        out["stages"] = [self.stage(s, sd, rst.get(s) or {}) for s, sd in (jk.get("stages") or {}).items()]
        return out

    @staticmethod
    def stage(s, sd, rs):
        fd, rf = sd.get("free_left_detail"), rs.get("free_left") or {}
        out = {
            "stage": s, "approach": rs.get("approach"), "road": rs.get("road_name"), "lanes": rs.get("lanes"),
            "approach_width_m": sd.get("approach_width_m"),
            # traffic
            "demand_veh_h": sd.get("demand_vph"), "demand_pcu_h": sd.get("demand_pcu_h"),
            "recorded_veh_h": sd.get("observed_arrivals_vph"), "arrival_match_pct": sd.get("arrival_match_pct"),
            "arrivals_veh_h": sd.get("arrivals_vph"), "vehicles_arrived": sd.get("vehicles_arrived"),
            "throughput_veh_h": sd.get("discharged_vph"), "throughput_pcu_h": sd.get("discharged_pcu_h"),
            "vehicles_discharged": sd.get("vehicles_discharged"), "vehicle_mix": sd.get("modal_counts"),
            # signal
            "green_s": sd.get("green_s"), "effective_green_s": sd.get("effective_green_s"), "amber_s": sd.get("amber_s"),
            "cycle_s": sd.get("cycle_s"), "green_ratio": sd.get("green_to_cycle_ratio"),
            "avg_stage_duration_s": sd.get("avg_stage_duration_s"),
            "recorded_stage_duration_s": sd.get("observed_avg_stage_duration_s"), "stage_count": sd.get("stage_count"),
            # capacity
            "saturation_flow_pcu_h": sd.get("saturation_flow_pcu_h"),
            "simulated_saturation_flow_pcu_h": sd.get("vissim_discharge_pcu_h"),
            "capacity_pcu_h": sd.get("capacity_pcu_h"), "vc_ratio": sd.get("vc_ratio"),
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
        return {"corridor_id": atcs_corridor_id(c.get("corridor_id")), "corridor": c.get("corridor_name"),
                "junctions": [self.ref(n) for n in c.get("junctions") or []],
                "both_directions": {
                    # ATCS forecast keys: vehicles queued at the corridor's junctions (all approaches, average),
                    # their PCU demand, the highest junction v/c, travel time in s, flow status from the LOS
                    "queued_vehicles": round(sum(queued), 1) if queued else None,
                    "combined_pcu_demand": round(sum(pcu), 1) if pcu else None,
                    "saturation": max(vc) if vc else None, "vc_ratio": max(vc) if vc else None,
                    "travel_time_sec": cum.get("avg_travel_time_s"),
                    "flow_status": {"A": "free", "B": "stable", "C": "stable", "D": "heavy", "E": "congested",
                                    "F": "congested"}.get(str(los or "")[:1].upper()),
                    "vehicles": cum.get("vehicles"), "travel_time_s": cum.get("avg_travel_time_s"),
                    "travel_time_index": cum.get("travel_time_index"), "avg_speed_kmh": cum.get("avg_speed_kmh"),
                    "end_to_end_speed_kmh": cum.get("end_to_end_speed_kmh"),
                    # signal delay after the first signal (as the green wave); the entry signal wait and the
                    # whole trip's delay on their own
                    "avg_delay_s": cum.get("avg_delay_s"), "entry_signal_delay_s": cum.get("entry_signal_delay_s"),
                    "end_to_end_delay_s": cum.get("end_to_end_delay_s"), "stopped_delay_s": cum.get("stopped_delay_s"),
                    "stops_per_vehicle": cum.get("stops_per_vehicle"), "total_delay_veh_hours": cum.get("total_delay_veh_h"),
                    # LOS from the speed after the first signal (HCM facility, as speed / delay / green wave),
                    # both directions together; the worse direction and the whole-trip LOS on their own
                    "los": cum.get("los"), "speed_pct_of_free_flow": cum.get("speed_pct_of_free_flow"),
                    "worst_direction_los": cum.get("worst_direction_los"), "end_to_end_los": cum.get("end_to_end_los"),
                    "arrivals_on_green_pct": cum.get("arrivals_on_green_pct"),
                    "green_band_s": cum.get("green_band_s"), "green_wave_efficiency_pct": cum.get("green_wave_efficiency_pct"),
                    "signal_band_efficiency_pct": cum.get("signal_band_efficiency_pct"),
                    "emissions": (ck.get("cumulative") or {}).get("emissions")},
                "directions": [self.direction(d, kd.get(d.get("direction")) or {}) for d in c.get("directions") or []]}

    def direction(self, d, dk):
        m, t = d.get("metrics") or {}, dk.get("trip") or {}
        n, dl = m.get("vehicles"), m.get("avg_delay_s")
        dl_all = m.get("end_to_end_delay_s", dl)
        return {
            "direction": d.get("direction"),
            "from_junction_id": self.jid(d.get("from_junction")), "from_junction": d.get("from_junction"),
            "to_junction_id": self.jid(d.get("to_junction")), "to_junction": d.get("to_junction"),
            "entry_stage": dk.get("entry_stage"), "exit_stage": dk.get("exit_stage"),
            "length_m": m.get("length_m"), "vehicles": n,
            # vehicles queued (average) on the approaches this direction passes
            "queued_vehicles": self.direction_queue(dk),
            "travel_time_s": m.get("avg_travel_time_s"), "free_flow_travel_time_s": m.get("free_flow_travel_time_s"),
            "travel_time_p95_s": m.get("travel_time_p95_s"), "travel_time_index": m.get("travel_time_index"),
            "buffer_index": m.get("buffer_index"), "planning_time_index": t.get("planning_time_index"),
            "speed_pct_of_free_flow": t.get("speed_pct_of_free_flow"),
            # speed after the first signal (from its stop line to the end); end to end incl. the wait there
            "avg_speed_kmh": m.get("avg_speed_kmh"), "end_to_end_speed_kmh": m.get("end_to_end_speed_kmh"),
            # signal delay after the first signal (as the green wave); entry signal wait and whole trip on their own
            "avg_delay_s": dl, "entry_signal_delay_s": m.get("entry_signal_delay_s"), "end_to_end_delay_s": dl_all,
            "stopped_delay_s": m.get("stopped_delay_s"), "stops_per_vehicle": m.get("stops_per_vehicle"),
            "total_delay_veh_hours": round(dl_all * n / 3600.0, 2) if (dl_all is not None and n) else None,
            "los": m.get("los"), "end_to_end_los": m.get("end_to_end_los"),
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

    def direction_queue(self, dk):
        q = [((((self.k.get("junctions") or {}).get(p.get("junction")) or {}).get("stages") or {})
              .get(p.get("stage")) or {}).get("avg_queued_vehicles") for p in dk.get("junctions_passed") or []]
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
        mx = Metrics(kpis, results, self.inputs)
        ts = now().isoformat(timespec="seconds")
        network = mx.network()

        def about(names):                        # the warnings that name one of these junctions
            return [w for w in self.warnings if any(n in w for n in names)]

        if self.mode == "periodic":
            out = [("junction", {"type": "junction-performance", "status": "completed",
                                 "junction_id": mx.jid(n), **mx.controller(n),
                                 "simulation_id": (mx.ids.get(n) or {}).get("simulation_id"),
                                 "junction": n, "request_id": self.rid, "window": self.window([n]), "timestamp": ts,
                                 **mx.junction(n), "network": network, "warnings": about([n])}) for n in mx.names()]
            for s in self.skipped:               # junctions whose data could not be read: one failed message each
                it = s["item"]
                out.append(("junction", {"type": "junction-performance", "status": "failed", "junction_id": it.get("junction_id"),
                                         "simulation_id": it.get("simulation_id"), "junction": s["junction"],
                                         "request_id": self.rid, "timestamp": ts,
                                         "error": {"stage": "input", "message": s["error"]}, "warnings": []}))
            for c in mx.corridors():
                names = [x["junction"] for x in c["junctions"]]
                out.append(("corridor", {"type": "corridor-performance", "status": "completed",
                                         "corridor_id": c.pop("corridor_id"), "corridor": c.pop("corridor"),
                                         "request_id": self.rid, "window": self.window(names), "timestamp": ts,
                                         **c, "network": network, "warnings": about(names)}))
            return out
        if self.mode == "scenario":
            raw = self.raw if isinstance(self.raw, dict) else {}
            head = {"type": "scenario-simulation", "status": "completed", "scenario_id": self.rid,
                    **({"run_id": raw["run_id"]} if raw.get("run_id") else {}),          # echoed from the ATCS message
                    "corridor_id": self.run_corridors(results)[0],
                    **({"target_speed_kmh": raw["target_speed_kmh"]} if raw.get("target_speed_kmh") is not None else {}),
                    "window": self.window(list(mx.ids)), "timestamp": ts}
        elif self.mode == "forecast":
            slot = self.forecast_slot or {}
            head = {"type": "forecast-simulation", "status": "completed", "slot_id": slot.get("slot_id"),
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
                        c.pop("corridor_id")
                        out.append(("result", dict(head, corridor_id=cid, corridor=c.pop("corridor") or name,
                                                   **dict(c, junctions=js), network=network, warnings=about(names))))
                        continue
                    missing = [n for n in names if n not in blocks]
                    why = (f"no forecast data from {', '.join(missing)}" if missing
                           else "the corridor could not be evaluated in the model")
                    out.append(("result", dict(head, status="failed", corridor_id=cid, corridor=name, junctions=js,
                                               network=network, warnings=about(names),
                                               error={"stage": "input" if missing else "results",
                                                      "message": f"{name}: {why}; corridor not evaluated"})))
                return out
        elif self.mode == "forecast_request":
            # the forecast-simulation message of the requested corridor, typed forecast-response, with its forecast_id
            raw, slot = self.raw, self.forecast_slot or {}
            want = atcs_corridor_id(self.network["id"])
            c = next((c for c in mx.corridors() if c["corridor_id"] == want), None)
            names = list(self.network["junctions"])
            head = {"type": "forecast-response", "status": "completed", "forecast_id": raw.get("forecast_id"),
                    "slot_id": slot.get("slot_id"), "slot": {"start": slot.get("start"), "end": slot.get("end")},
                    "request_id": self.rid, "timestamp": ts,
                    "corridor_id": raw.get("corridor_id") or want,
                    "corridor": raw.get("corridor") or (c or {}).get("corridor") or self.network["name"]}
            blocks = {j["junction"]: j for j in mx.junctions()}
            js = [blocks[n] for n in names if n in blocks]
            if c is None:
                return [("result", dict(head, status="failed", junctions=js, network=network, warnings=self.warnings,
                                        error={"stage": "results",
                                               "message": f"{head['corridor']}: the corridor could not be evaluated "
                                                          f"in the model"}))]
            c = {k: v for k, v in c.items() if k not in ("corridor_id", "corridor")}
            return [("result", dict(head, **dict(c, junctions=js), network=network, warnings=self.warnings))]
        else:                                   # direct request (vissim_simulation_request)
            head = dict(self.message("vissim-simulation-result", "completed"), window=self.window(list(mx.ids)))
        # the job's list: warnings added later still reach the message
        return [("result", dict(head, network=network, junctions=mx.junctions(), corridors=mx.corridors(),
                                warnings=self.warnings))]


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


def forecast_to_payload(msg, name, target_s=None):
    """ATCS 'simulation-forecast' message of one junction -> (simulation-data payload, warnings).

    The counts per stage and vehicle class of the slot simulated (forecast_slot_of) are applied to the junction's
    latest recorded signal timing ('stage'): scaled to the length of that timing window (same hourly volume) and
    spaced evenly over it. The forecast has no arrival times, so in the default 'flow' demand mode Vissim generates
    the arrivals itself from the resulting hourly volumes. The payload's 'forecast' block names the slot simulated:
    the forecast-simulation result gives its slot_id and slot start / end, its junctions the slot's simulation_id."""
    fc = msg.get("forecast") if isinstance(msg.get("forecast"), dict) else {}
    stg = msg.get("stage") if isinstance(msg.get("stage"), dict) else {}
    st = stg.get("stage_timing")
    if not isinstance(st, dict) or not st:
        raise RequestError("input", f"{name}: forecast without 'stage.stage_timing' (the signal timing to simulate)")
    times = [int(v[k]) for c in st.values() if isinstance(c, dict) for v in c.values() if isinstance(v, dict)
             for k in ("start_time", "end_time") if v.get(k)]
    if not times:
        raise RequestError("input", f"{name}: 'stage.stage_timing' has no start/end times")
    ws, we = int(stg.get("window_start") or min(times)), int(stg.get("window_end") or max(times))
    slot, slot_s, where, warnings = forecast_slot_of(fc, name, target_s)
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
                            "signal_timing_from_slot": stg.get("slot_id")}}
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
