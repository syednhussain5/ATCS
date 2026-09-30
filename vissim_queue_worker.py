"""
vissim_queue_worker.py
=============================================================================
RabbitMQ worker for the Windows machine with PTV Vissim: every ATCS simulation input is simulated in Vissim.

  feed        input queue (ATCS)            what arrives                         -> response queue
  periodic    simulation_data               5-minute data, one junction at a time   vissim_simulation_response
                                            (collected into one network run)
  scenario    simulation_scenario           one what-if scenario for a corridor     simulation_scenario_response
  forecast    simulation-forecast           forecast counts, one junction at a time forecast-response
                                            (collected per forecast slot)
  request     vissim_simulation_request     direct Vissim request (format below)    vissim_simulation_response
  Every response is the same message (below) with "mode" = the feed. Queue names: rabbitmq_config.json 'queues' /
  environment; feeds on/off, demand mode per feed and collection waits: vissim_config.json 'queue_worker'.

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

Responses (JSON) go to the response queue, or to the request's 'reply_to' queue, with the request's
correlation_id (or the request_id):
  {"type": "vissim-simulation-ack", "status": "executing", ...}             when the simulation starts
  {"type": "vissim-simulation-result", "status": "completed" | "failed", "request_id", "network", "run",
   "inputs", "warnings", "results": <simulation_results.json>,
   "files": [{"name": "network_editor.html", "content_type": "text/html; charset=utf-8",
              "encoding": "gzip+base64", "size_bytes", "sha256", "data"}, {"name": "report.html", ...}],
   "error": {"stage", "message", "log_tail"}}                                 (failed only)
network_editor.html is self-contained (run data and report inside): save it and open it in any browser.
tools/vissim_result_receiver.py does that on the viewing machine (Linux or any OS) and serves the pages.

Settings: environment > .env > rabbitmq_config.json (RABBITMQ_HOST / PORT / USER / PASS / VHOST,
RABBITMQ_VISSIM_REQUEST_QUEUE, RABBITMQ_VISSIM_RESPONSE_QUEUE); vissim_config.json 'queue_worker'.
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
VIEWER_HOSTS = ["unpkg.com (MapLibre GL JS)", "tiles.openfreemap.org (map)", "basemaps.cartocdn.com (street map)",
                "server.arcgisonline.com (satellite)"]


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
    # the three ATCS feeds (mode -> input queue, response queue); 'request' = direct Vissim requests
    feeds = {
        "request": (env.get("RABBITMQ_VISSIM_REQUEST_QUEUE", q.get("vissim_request_input", "vissim_simulation_request")),
                    resp),
        "periodic": (env.get("RABBITMQ_SIMULATION_DATA_QUEUE", q.get("simulation_data_input", "simulation_data")),
                     env.get("RABBITMQ_PERIODIC_RESPONSE_QUEUE", q.get("periodic_response_output", resp))),
        "scenario": (env.get("RABBITMQ_SIMULATION_SCENARIO_QUEUE", q.get("simulation_scenario_input", "simulation_scenario")),
                     env.get("RABBITMQ_SIMULATION_SCENARIO_RESPONSE_QUEUE",
                             q.get("simulation_scenario_response", "simulation_scenario_response"))),
        "forecast": (env.get("RABBITMQ_SIMULATION_FORECAST_QUEUE", q.get("simulation_forecast_input", "simulation-forecast")),
                     env.get("RABBITMQ_SIMULATION_FORECAST_RESPONSE_QUEUE", q.get("simulation_forecast_output", "forecast-response"))),
    }
    enabled = {m: bool(v) for m, v in (QW.get("feeds") or {}).items() if not m.startswith("_")}
    return {
        "feeds": {m: {"queue": a, "response_queue": b} for m, (a, b) in feeds.items() if enabled.get(m, True)},
        "host": env.get("RABBITMQ_HOST", rc.get("host", "localhost")),
        "port": int(env.get("RABBITMQ_PORT", rc.get("port", 5672))),
        "vhost": env.get("RABBITMQ_VHOST", rc.get("virtual_host", "/")),
        "user": env.get("RABBITMQ_USER", rc.get("username", "guest")),
        "password": env.get("RABBITMQ_PASS", rc.get("password", "guest")),
        "heartbeat": int(env.get("RABBITMQ_HEARTBEAT", rc.get("heartbeat", 60))),
        "request_queue": env.get("RABBITMQ_VISSIM_REQUEST_QUEUE", q.get("vissim_request_input", "vissim_simulation_request")),
        "response_queue": env.get("RABBITMQ_VISSIM_RESPONSE_QUEUE",
                                  q.get("vissim_response_output", "vissim_simulation_response")),
    }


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


def publish(channel, queue, msg, props=None):
    """Persistent JSON message; with publisher confirms on, raises if the broker cannot route or store it."""
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    headers = {k: v for k, v in (("type", msg["type"]), ("status", msg["status"]), ("request_id", msg.get("request_id")),
                                 ("network", (msg.get("network") or {}).get("id"))) if v is not None}
    channel.basic_publish(
        exchange="", routing_key=queue, body=body, mandatory=True,
        properties=pika.BasicProperties(
            delivery_mode=2, content_type="application/json",
            correlation_id=getattr(props, "correlation_id", None) or msg.get("request_id"),
            message_id=str(uuid.uuid4()), timestamp=int(time.time()), type=msg["type"],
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
        for k in ("request_id", "scenario_id", "simulation_id"):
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


def load_payload(item, name):
    """ATCS simulation-data payload of one junction: embedded, in 'data' / 'payload', or by payload_url / payload_path."""
    if "stage_timing" in item:
        p, src = dict(item), "message"
    elif isinstance(item.get("data"), dict) or isinstance(item.get("payload"), dict):
        p, src = dict(item.get("data") or item.get("payload")), "message"
    elif item.get("payload_url") or item.get("url"):
        src = item.get("payload_url") or item.get("url")
        try:
            rq = urllib.request.Request(src, headers={"User-Agent": "Nagpur-ATCS-Vissim-Worker/1.0"})
            with urllib.request.urlopen(rq, timeout=30) as r:
                p = json.loads(r.read().decode("utf-8-sig"))
        except Exception as e:
            raise RequestError("input", f"{name}: could not fetch the traffic data from {src}: {e}")
    elif item.get("payload_path") or item.get("local_path"):
        rel = item.get("payload_path") or item.get("local_path")
        src = os.path.realpath(os.path.join(BASE_DIR, rel))
        if not src.startswith(os.path.realpath(BASE_DIR) + os.sep) or not os.path.isfile(src):
            raise RequestError("input", f"{name}: payload_path '{rel}' is not a file in the simulation folder")
        with open(src, "r", encoding="utf-8-sig") as f:
            p = json.load(f)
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
        self.run_id = self.run_dir = self.started = None
        self.proc = None

    # ---- messages
    def message(self, typ, status):
        return {"type": typ, "schema_version": SCHEMA_VERSION, "mode": self.mode, "status": status, "request_id": self.rid,
                "network": {k: v for k, v in self.network.items() if k != "arg"} if self.network else None,
                "timestamp": now().isoformat(timespec="seconds")}

    def ack_message(self):
        m = self.message("vissim-simulation-ack", "executing")
        m.update({"run_id": self.run_id, "inputs": self.inputs,
                  "message": f"PTV Vissim is simulating {len(self.network['junctions'])} junction(s)"})
        return m

    def failed(self, stage, text, log_tail=None):
        m = self.message("vissim-simulation-result", "failed")
        m.update({"run": self.run_info(), "inputs": self.inputs, "warnings": self.warnings,
                  "error": {"stage": stage, "message": text}})
        if log_tail:
            m["error"]["log_tail"] = log_tail
        return m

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
        """prepare -> ack -> simulate -> response message (completed / failed), stored as response.json."""
        try:
            self.prepare()
            if on_ack:
                on_ack(self.ack_message())
            resp = self.simulate()
        except RequestError as e:
            resp = self.failed(e.stage, str(e), e.log_tail)
        except Exception as e:
            traceback.print_exc()
            resp = self.failed("worker", f"{type(e).__name__}: {e}")
        self.save(resp)
        return resp

    def stored_response(self):
        """The response of a redelivered request that was already simulated (the connection was lost)."""
        p, q = os.path.join(self.dir, "response.json"), os.path.join(self.dir, "request.json")
        if not (self.redelivered and os.path.exists(p) and os.path.exists(q)):
            return None
        with open(q, "rb") as f:
            if f.read() != self.body:
                return None
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)

    def save(self, resp):
        os.makedirs(self.dir, exist_ok=True)
        with open(os.path.join(self.dir, "response.json"), "w", encoding="utf-8") as f:
            json.dump(resp, f, ensure_ascii=False)

    def prepare(self):
        if self.parse_error:
            raise RequestError("input", self.parse_error)
        req = normalise(self.raw)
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
        payloads, sources = {}, {}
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
            payloads[name], sources[name] = load_payload(it, name)
        self.network = resolve_network(req, known, list(payloads))
        missing = [n for n in self.network["junctions"] if n not in payloads]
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
            self.inputs.append({"junction": n, "junction_id": p.get("junction_id"), "simulation_id": p.get("simulation_id"),
                                "window_start": iso_ms(p.get("window_start")), "window_end": iso_ms(p.get("window_end")),
                                "cycles": len(p["stage_timing"]), "vehicles": nv, "source": sources[n]})
            if isinstance(p.get("vehicles"), (int, float)) and int(p["vehicles"]) != nv:
                self.warnings.append(f"{n}: the data says {int(p['vehicles'])} vehicles but holds {nv} vehicle records; "
                                     f"the {nv} records are simulated")
        starts = [int(payloads[n]["window_start"]) for n in self.network["junctions"] if payloads[n].get("window_start")]
        if len(starts) > 1 and max(starts) - min(starts) > 15 * 60 * 1000:
            self.warnings.append(f"the junction recordings start {(max(starts) - min(starts)) / 60000:.0f} min apart: "
                                 f"they are simulated together as one period")
        opts = req.get("options") if isinstance(req.get("options"), dict) else {}
        self.demand_mode = str(opts.get("demand_mode") or req.get("demand_mode")
                               or (QW.get("demand_mode_by_feed") or {}).get(self.mode)
                               or QW.get("default_demand_mode", "continuous"))
        if self.demand_mode not in ("continuous", "exact", "flow"):
            raise RequestError("input", f"options.demand_mode '{self.demand_mode}' must be continuous, exact or flow")
        scenario = dict(req.get("scenario") or {}) if isinstance(req.get("scenario"), dict) else {}
        for k in ("signal_plan", "demand", "simulation", "common_cycle_time_s", "junction_strategies", "scenario_name",
                  "from_time", "to_time", "demand_source", "corridor_id"):
            if k in req and k not in scenario:
                scenario[k] = req[k]
        for k in ("junctions", "corridor"):
            scenario.pop(k, None)
        scenario["scenario_id"] = self.rid
        scenario.setdefault("scenario_name", f"{self.network['name']} · ATCS request {self.rid}")
        self.scenario_path = os.path.join(self.dir, "scenario.json")
        with open(self.scenario_path, "w", encoding="utf-8") as f:
            json.dump(scenario, f, indent=2, ensure_ascii=False)
        label = self.network["id"]
        prefix = {"periodic": "5min", "scenario": "scenario", "forecast": "forecast"}.get(self.mode, "rmq")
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
        if not (os.path.exists(os.path.join(res, "simulation_results.json"))
                and os.path.exists(os.path.join(res, "network_editor.html"))):
            raise RequestError("simulation", "PTV Vissim produced no results (see log_tail)", list(tail))
        return self.response(res)

    def response(self, res):
        with open(os.path.join(res, "simulation_results.json"), "r", encoding="utf-8") as f:
            results = json.load(f)
        files = [pack_file("network_editor.html", vne.portable_html(self.run_dir, self.rid).encode("utf-8"),
                           "text/html; charset=utf-8", "visualization")]
        rep = os.path.join(res, "report.html")
        if QW.get("send_report_html", True) and os.path.exists(rep):
            with open(rep, "rb") as f:
                files.append(pack_file("report.html", f.read(), "text/html; charset=utf-8", "report"))
        m = self.message("vissim-simulation-result", "completed")
        m.update({"run": self.run_info(), "inputs": self.inputs, "warnings": self.warnings, "results": results,
                  "files": files, **({"collected": self.collected} if getattr(self, "collected", None) else {}),
                  "viewer": {"file": "network_editor.html", "internet_access": VIEWER_HOSTS,
                             "note": "self-contained page: the simulation replay, results and report are inside; "
                                     "open it in any browser"}})
        limit = float(QW.get("max_message_mb", 15)) * 1024 * 1024
        for f in sorted(files, key=lambda x: -len(x["data"])):
            if len(json.dumps(m, ensure_ascii=False).encode("utf-8")) <= limit:
                break
            f["data"] = None
            m["warnings"].append(f"{f['name']} not sent: the message would exceed {limit / 1048576:.0f} MB; it is on the "
                                 f"simulation machine in {res}")
        return m


# ---------------------------------------------------------------------------
# ATCS feeds that arrive one junction at a time: 5-minute data and forecasts
# ---------------------------------------------------------------------------

FORECAST_CLASS = {"motorcycle": "two_wheeler", "two_wheeler": "two_wheeler", "scooter": "two_wheeler",
                  "car": "car", "emergency_vehicle": "car", "emergency": "car", "ambulance": "car",
                  "auto": "auto", "auto_rickshaw": "auto", "three_wheeler": "auto",
                  "bus": "bus", "truck": "truck", "lcv": "truck", "hcv": "truck"}
PENDING_DIR = os.path.join(QUEUE_DIR, "_pending")      # collected runs waiting for Vissim (survive a restart)
OUTBOX_DIR = os.path.join(QUEUE_DIR, "_outbox")        # results not yet accepted by the broker


def forecast_to_payload(msg, name):
    """ATCS 'simulation-forecast' message of one junction -> (simulation-data payload, warnings).

    The forecast gives counts per stage and vehicle class for the forecast slot; the signal timing to simulate is
    the junction's latest recorded one ('stage'). The counts are scaled to the length of that timing window (same
    hourly volume) and spaced evenly over it: the forecast has no arrival times, so in the default 'flow' demand
    mode Vissim generates the arrivals itself from the resulting hourly volumes."""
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
    slot_ms = int(fc.get("slot_end") or 0) - int(fc.get("slot_start") or 0)
    slot_s = slot_ms / 1000.0 if slot_ms > 0 else 300.0
    scale = (we - ws) / 1000.0 / slot_s
    warnings, vc, n_id = [], {}, 0
    for s, cnt in (fc.get("vehicle_count") or {}).items():
        if not isinstance(cnt, dict):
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
            raise RequestError("input", f"{name} {s}: the forecast gives only a total, no count per vehicle class")
        slots = sorted(((i + 0.5) / m, cls) for cls, n in per.items() for m in [int(round(n * scale))] for i in range(m))
        vc[s] = {}
        for f, cls in slots:
            n_id += 1
            vc[s][str(n_id)] = {"zone_entry_time": int(ws + f * (we - ws)), "class": cls}
    if not n_id:
        raise RequestError("input", f"{name}: the forecast has no vehicles")
    if abs(scale - 1.0) > 0.02:
        warnings.append(f"{name}: forecast counts of the {slot_s:.0f} s slot applied to the {(we - ws) / 1000:.0f} s "
                        f"signal timing window (x{scale:.2f}, same hourly volume)")
    payload = {"type": "simulation-data", "junction": name, "junction_id": msg.get("junction_id"),
               "simulation_id": fc.get("simulation_id") or stg.get("simulation_id"),
               "simulation_no": fc.get("simulation_no"), "window_start": ws, "window_end": we,
               "window_sec": (we - ws) / 1000.0, "cycles": len(st), "vehicles": n_id,
               "stage_timing": st, "vehicle_count": vc,
               "forecast": {"slot_id": fc.get("slot_id"), "slot_start": fc.get("slot_start"), "slot_end": fc.get("slot_end"),
                            "vehicle_count": fc.get("vehicle_count"), "signal_timing_from_slot": stg.get("slot_id")}}
    return payload, warnings


def write_json_atomic(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


class Collector:
    """Per-junction ATCS messages of one period -> one Vissim run of the whole network.

    periodic ('simulation_data'): every junction sends its own 5-minute window on its own clock (minutes apart). A
    batch opens with the first junction and closes when every junction has sent its window, when a junction sends
    its next window, or 'wait_s' after it opened (the junctions that sent data are then simulated without the rest).
    forecast ('simulation-forecast'): the batch is one forecast slot (forecast.slot_id), closed the same way.
    Batches are kept on disk, so the messages can be acknowledged at once and a restart loses nothing."""

    def __init__(self, mode, expected, wait_s, on_close):
        self.mode, self.expected, self.wait_s, self.on_close = mode, list(expected), float(wait_s), on_close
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
        with self.lock:
            b = self.batches.get(key)
            if b is not None and junction in b["items"]:
                self._close(key, f"{junction} sent its next window")
                b = None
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
        missing = [j for j in self.expected if j not in b["items"]]
        names = [j for j in self.expected if j in b["items"]] + [j for j in b["items"] if j not in self.expected]
        warnings = [w for it in b["items"].values() for w in it.pop("_warnings", [])]
        if missing:
            warnings.append(f"no {self.mode} data from {', '.join(missing)} ({why}): simulated without "
                            + ("it" if len(missing) == 1 else "them"))
        req = {"request_id": b["id"], "mode": self.mode, "network": names,
               "junctions": [b["items"][j] for j in names], "warnings": warnings,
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


def prune_old_runs(days):
    """Deletes the worker's run folders (vissim_models/5min_... etc.) and request folders (_queue/<request id>) not
    changed for 'days' days, else the disk fills up; manual runs and the _collect / _pending / _outbox work files are
    kept. days = 0 keeps everything."""
    if days > 0:
        cutoff, n, freed = time.time() - days * 86400, 0, 0
        old = [os.path.join(MODELS_DIR, d) for d in os.listdir(MODELS_DIR) if RUN_FOLDER.match(d)]
        old += [os.path.join(QUEUE_DIR, d) for d in os.listdir(QUEUE_DIR) if not d.startswith("_")]
        for p in old:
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
        self.collectors = {m: Collector(m, expected, waits.get(m, 300 if m == "periodic" else 120), self.wake.set)
                           for m in ("periodic", "forecast") if m in settings["feeds"]}

    # ---- whole requests (scenario, direct Vissim request): acknowledged once their result is published
    def on_request(self, mode):
        def cb(ch, method, props, body):
            threading.Thread(target=self.handle, args=(mode, ch, method.delivery_tag, method.redelivered, props, body),
                             daemon=True).start()
        return cb

    def handle(self, mode, ch, tag, redelivered, props, body):
        queue = props.reply_to or self.s["feeds"][mode]["response_queue"]
        with self.run_lock:
            try:
                job = self.current = Job(body, props, redelivered, mode)
                log(f"{mode.upper()} {job.rid} received ({len(body) / 1024:.0f} KB){' - redelivered' if redelivered else ''}")
                resp = job.stored_response()
                if resp:
                    log(f"  already simulated (run {(resp.get('run') or {}).get('run_id')}): sending the stored response")
                else:
                    def on_ack(m):
                        self.log_inputs(job)
                        self.send(ch, queue, m, props)
                    resp = job.execute(on_ack)
                self.send(ch, queue, resp, props, ack_tag=tag, job=job)
            except Exception as e:           # never leave the request unanswered (prefetch 1 would stall the worker)
                traceback.print_exc()
                self.send(ch, queue, {"type": "vissim-simulation-result", "schema_version": SCHEMA_VERSION, "mode": mode,
                                      "status": "failed", "request_id": request_id_of(None, props, body),
                                      "error": {"stage": "worker", "message": f"{type(e).__name__}: {e}"}},
                          props, ack_tag=tag)
            finally:
                self.current = None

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
        if msg["type"] == "vissim-simulation-ack":
            log(f"  -> '{queue}': {msg['type']} ({msg['status']})")
            return
        sizes = ", ".join(f"{f['name']} {f['size_bytes'] / 1e6:.1f} MB" for f in msg.get("files") or [] if f.get("data"))
        log(f"RESULT {msg['request_id']} {msg['status'].upper()} -> '{queue}' ({n / 1e6:.2f} MB message"
            + (f"; {sizes}" if sizes else "") + ")" + (f": {msg['error']['message']}" if msg.get("error") else ""))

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
            payload, warns = forecast_to_payload(it, name)
            payload["_warnings"] = warns
            fc = it.get("forecast") or {}
            key = str(fc.get("slot_id") or fc.get("slot_start") or "current")
        else:
            payload, key = dict(it, junction=name), "current"
        c = self.collectors[mode]
        n = c.add(key, name, payload)
        log(f"{mode}: {name} received" + (f" (slot {key})" if key != "current" else "")
            + f" - {n}/{len(c.expected)} junctions of the batch")

    def run_pending(self):
        """Collected runs (and scenarios from the data queue), oldest first, one Vissim run at a time; RabbitMQ
        keeps receiving meanwhile. Results go through the outbox, so a broker outage loses none."""
        os.makedirs(PENDING_DIR, exist_ok=True)
        pruned = 0
        while True:
            self.wake.wait(5)
            self.wake.clear()
            if time.time() - pruned >= 3600:             # at the start, then hourly: old runs, free disk space
                pruned = time.time()
                with self.run_lock:
                    try:
                        prune_old_runs(float(QW.get("keep_runs_days", 3)))
                    except Exception as e:
                        log(f"[WARN] could not remove old runs: {type(e).__name__}: {e}")
            for c in self.collectors.values():
                c.tick()
            for fn in sorted(f for f in os.listdir(PENDING_DIR) if f.endswith(".json")):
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
                queue = (self.s["feeds"].get(mode) or {}).get("response_queue") or self.s["response_queue"]
                with self.run_lock:
                    job = self.current = Job(body, mode=mode)
                    log(f"{mode.upper()} RUN {job.rid}")
                    try:
                        def on_ack(m):
                            self.log_inputs(job)
                            self.deliver(queue, m)
                        self.deliver(queue, job.execute(on_ack))
                    finally:
                        self.current = None
                os.remove(path)

    def deliver(self, queue, msg):
        """Stores a message in the outbox and asks the connection thread to publish it."""
        write_json_atomic(os.path.join(OUTBOX_DIR, f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.json"),
                          {"queue": queue, "message": msg})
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
            try:
                n = publish(ch, o["queue"], o["message"])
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
            log(f"  {m:9s}       '{f['queue']}' -> '{f['response_queue']}'")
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
                    ch = declare_queue_safely(ch, conn, f["queue"])
                    ch = declare_queue_safely(ch, conn, f["response_queue"])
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
    for q in dict.fromkeys(q for f in s["feeds"].values() for q in (f["queue"], f["response_queue"])):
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
    resp = job.execute(lambda m: log(f"  {m['type']} ({m['status']}): network {m['network']['id']}, "
                                     + ", ".join(f"{i['junction']} {i['vehicles']} veh" for i in m["inputs"])))
    out = response_path or os.path.join(job.dir, "response.json")
    if response_path:
        with open(response_path, "w", encoding="utf-8") as f:
            json.dump(resp, f, ensure_ascii=False)
    size = os.path.getsize(out) / 1e6
    log(f"RESULT {resp['status'].upper()}: {out} ({size:.2f} MB)"
        + (f" - {resp['error']['stage']}: {resp['error']['message']}" if resp.get("error") else ""))
    for w in resp.get("warnings") or []:
        log(f"  warning: {w}")
    return resp


def main():
    ap = argparse.ArgumentParser(description="ATCS simulation requests from RabbitMQ -> PTV Vissim -> results + HTML back")
    ap.add_argument("--request", help="process one request JSON file without RabbitMQ")
    ap.add_argument("--response", help="with --request: write the response message to this file")
    ap.add_argument("--feed", choices=["periodic", "forecast", "scenario"],
                    help="without RabbitMQ: simulate ATCS messages of this feed from files (periodic / forecast: one "
                         "file per junction message, given after --feed; scenario: use --request)")
    ap.add_argument("files", nargs="*", help="with --feed periodic / forecast: the junction message files")
    ap.add_argument("--check", action="store_true",
                    help="check this PC (Vissim, licence, broker login, disk), then the RabbitMQ connection and the "
                         "feed queues, and exit")
    ap.add_argument("--log", nargs="?", const=os.path.join(QUEUE_DIR, "worker.log"), metavar="FILE",
                    help="write the output to FILE (default vissim_models/_queue/worker.log), rolled over at "
                         "queue_worker.log_max_mb (start_worker_background.bat uses it)")
    args = ap.parse_args()
    if args.request or args.files:
        resp = run_file(args.request, args.response, args.feed or "request",
                        args.files if args.feed in ("periodic", "forecast") else None)
        sys.exit(0 if resp["status"] == "completed" else 1)
    if pika is None:
        raise SystemExit("[ERROR] the 'pika' package is needed: pip install pika")
    s = rabbit_settings()
    if args.check:
        sys.exit(check(s))
    lock = single_instance(args.log)   # noqa: F841 (held while the worker runs)
    if args.log:                    # after the lock: only the running worker writes (and rolls over) the log
        sys.stdout = sys.stderr = RotatingLog(args.log, float(QW.get("log_max_mb", 20)), int(QW.get("log_files_kept", 5)))
    Worker(s).serve()


if __name__ == "__main__":
    main()
