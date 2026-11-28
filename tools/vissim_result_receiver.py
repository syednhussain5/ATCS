"""
vissim_result_receiver.py
=============================================================================
Runs on the machine that shows the results (Linux, macOS or Windows; Python 3.8+ and pika only, no other
file of this project is needed). It consumes the Vissim simulation results that vissim_queue_worker.py
publishes, saves every result as files and serves them to any browser:

    python3 vissim_result_receiver.py --serve 8780            # consume + web page http://<this machine>:8780/
    python3 vissim_result_receiver.py                         # consume and save only
    python3 vissim_result_receiver.py --from-file resp.json   # decode a saved response message (no RabbitMQ)

Saved per run (folder = request_id, or scenario_id):
    response.json             a scenario / forecast / direct-request result message
    junction_<name>.json      5-minute runs: the junction-performance message of each junction
    corridor_<id>.json        5-minute runs: the corridor-performance message of each corridor
    forecast_<id>.json        forecast slots: the forecast-simulation message of each corridor
    network_editor.html       3D replay of the simulation on the Nagpur map + all result lists (self-contained)
    report.html               run report: inputs, outputs, every junction / stage / corridor parameter
    viewer.json               the replay message without the file data (expires_at)
The replay pages come from the viewer queue and are deleted here when their message expires (the worker's
queue_worker.viewer.keep_hours, 24 h); the results stay (--keep-days: deleted after that many days).
Web server: /  list of results, /latest  newest visualization, /api/results  the list as JSON,
            /<request_id>/network_editor.html  one result (embed it in the ATCS UI with an <iframe>),
            /health  200 while the RabbitMQ connection is up (503 otherwise).

Settings: options, else the environment / a .env file in the current folder:
RABBITMQ_HOST, RABBITMQ_PORT, RABBITMQ_USER, RABBITMQ_PASS, RABBITMQ_VHOST,
RABBITMQ_RESULT_QUEUES (comma-separated, empty = none; default RABBITMQ_VISSIM_RESPONSE_QUEUE, else
vissim_simulation_response; --queue, repeatable, overrides it), RABBITMQ_VISSIM_VIEWER_QUEUE (default
vissim_simulation_viewer; --viewer-queue "" = results only), VISSIM_RESULTS_DIR (--out), VISSIM_RESULTS_KEEP_DAYS
(--keep-days), VISSIM_RECEIVER_PUBLIC_URL (--public-url). Every message on a queue goes to one consumer: this tool
takes messages away from the ATCS application if both read the same queue - give each system that wants every result
its own queue (the worker answers to the queue named in a direct request's reply_to).
Docker: tools/Dockerfile and tools/compose.yaml run it as a container (docs/VISSIM_INTEGRATION_GUIDE.md section 8).
=============================================================================
"""

import os
import re
import sys
import json
import gzip
import time
import base64
import shutil
import signal
import socket
import hashlib
import argparse
import threading
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

try:
    import pika
except ImportError:
    pika = None

RESULT, ACK, VIEWER = "vissim-simulation-result", "vissim-simulation-ack", "vissim-simulation-viewer"
JUNCTION, CORRIDOR = "junction-performance", "corridor-performance"            # 5-minute runs: one per junction / corridor
SCENARIO, FORECAST = "scenario-simulation", "forecast-simulation"             # one per scenario / corridor of a forecast slot
FORECAST_RESPONSE = "forecast-response"                                         # one per backend forecast-request
TYPES = (RESULT, ACK, VIEWER, JUNCTION, CORRIDOR, SCENARIO, FORECAST, FORECAST_RESPONSE)
FILE_NAMES = {"network_editor.html", "report.html", "simulation_results.json"}
MODE_LABEL = {"periodic": "5-minute data", "scenario": "scenario", "forecast": "forecast", "request": "direct request"}
STATE = {"consuming": False, "connected": False, "queues": [], "last_message_at": None}   # for /health
PUBLIC_URL = ""            # http://<host>:<port> of the web page for other machines (log, links)


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def safe_id(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(s))[:80] or "request"


def env_settings():
    env = {}
    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v.strip() for k, v in os.environ.items()})      # an env file saved with CRLF leaves a '\r'
    return env


# ---------------------------------------------------------------------------
# Saving a message
# ---------------------------------------------------------------------------

def save_message(msg, out_root):
    """Writes one worker message to <out_root>/<request_id>/ and returns that folder."""
    if not isinstance(msg, dict) or msg.get("type") not in TYPES:
        raise ValueError(f"not a Vissim simulation message (type must be one of {', '.join(TYPES)})")
    d = os.path.join(out_root, safe_id(msg.get("request_id") or msg.get("scenario_id") or "unknown"))
    os.makedirs(d, exist_ok=True)
    if msg["type"] in (JUNCTION, CORRIDOR) or (msg["type"] == FORECAST and msg.get("corridor_id")):
        # one file per junction / corridor of the 5-minute run, per corridor of the forecast slot
        key = msg.get("junction") if msg["type"] == JUNCTION else msg.get("corridor_id")
        write(os.path.join(d, f"{msg['type'].split('-')[0]}_{safe_id(key)}.json"),
              json.dumps(msg, indent=2, ensure_ascii=False).encode("utf-8"))
        return d
    envelope = {k: v for k, v in msg.items() if k not in ("results", "files")}
    envelope["files"] = [{k: v for k, v in f.items() if k != "data"} for f in msg.get("files") or []]
    envelope["received_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if msg["type"] == ACK:
        if not os.path.exists(os.path.join(d, "response.json")):      # a result that came first is kept
            write(os.path.join(d, "status.json"), json.dumps(envelope, indent=2, ensure_ascii=False).encode("utf-8"))
        return d
    for f in msg.get("files") or []:
        name = os.path.basename(str(f.get("name") or ""))
        if name not in FILE_NAMES or not f.get("data"):
            continue
        raw = base64.b64decode(f["data"])
        if str(f.get("encoding", "")).startswith("gzip"):
            raw = gzip.decompress(raw)
        if f.get("sha256") and hashlib.sha256(raw).hexdigest() != f["sha256"]:
            raise ValueError(f"{name}: checksum mismatch (message damaged)")
        write(os.path.join(d, name), raw)
    if msg["type"] == VIEWER:                 # the 3D replay of a result: kept until its expires_at
        write(os.path.join(d, "viewer.json"), json.dumps(envelope, indent=2, ensure_ascii=False).encode("utf-8"))
        return d
    if msg.get("results") is not None:
        write(os.path.join(d, "simulation_results.json"),
              json.dumps(msg["results"], indent=2, ensure_ascii=False).encode("utf-8"))
    write(os.path.join(d, "response.json"), json.dumps(envelope, indent=2, ensure_ascii=False).encode("utf-8"))
    st = os.path.join(d, "status.json")
    if os.path.exists(st):
        os.remove(st)
    return d


def write(path, data):
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def purge_expired(out_root):
    """Deletes the files of every replay message whose expires_at has passed; the results stay (a folder that held
    only the replay goes too)."""
    for rid in os.listdir(out_root) if os.path.isdir(out_root) else []:
        vj = os.path.join(out_root, rid, "viewer.json")
        try:
            with open(vj, "r", encoding="utf-8") as f:
                v = json.load(f)
            if not v.get("expires_at") or datetime.fromisoformat(v["expires_at"]) > datetime.now(timezone.utc):
                continue
        except (OSError, ValueError, TypeError):
            continue
        for name in [os.path.basename(str(f.get("name") or "")) for f in v.get("files") or []] + ["viewer.json"]:
            if name in FILE_NAMES or name == "viewer.json":
                try:
                    os.remove(os.path.join(out_root, rid, name))
                except OSError:
                    pass
        try:
            os.rmdir(os.path.join(out_root, rid))          # only when no result is in it
        except OSError:
            pass
        log(f"{rid}: 3D replay expired ({v['expires_at']}): deleted")


def purge_old(out_root, keep_days):
    """Deletes the folders that received nothing for keep_days days (0 = keep everything)."""
    if keep_days <= 0 or not os.path.isdir(out_root):
        return
    cutoff = time.time() - keep_days * 86400
    for rid in os.listdir(out_root):
        d = os.path.join(out_root, rid)
        try:
            if not os.path.isdir(d) or max([os.path.getmtime(os.path.join(d, n)) for n in os.listdir(d)]
                                           or [os.path.getmtime(d)]) >= cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(d, ignore_errors=True)
        log(f"{rid}: nothing received for {keep_days:g} days: deleted")


def purge_loop(out_root, keep_days=0):
    while True:
        try:
            purge_expired(out_root)
            purge_old(out_root, keep_days)
        except Exception as e:
            log(f"[WARN] could not delete expired replays / old results: {e}")
        time.sleep(300)


def results_list(out_root):
    out = []
    if not os.path.isdir(out_root):
        return out
    for rid in os.listdir(out_root):
        d = os.path.join(out_root, rid)
        if not os.path.isdir(d):
            continue
        names = os.listdir(d)
        main = next((n for n in ("response.json", "status.json") if n in names), None)
        parts = sorted((n for n in names if n.startswith(("junction_", "corridor_", "forecast_")) and n.endswith(".json")),
                       key=lambda n: (not n.startswith("junction_"), n))          # junction messages first
        msgs, used = [], []
        for n in ([main] if main else []) + parts:
            try:
                with open(os.path.join(d, n), "r", encoding="utf-8") as f:
                    msgs.append(json.load(f))
                used.append(n)
            except (OSError, ValueError):
                continue
        try:
            with open(os.path.join(d, "viewer.json"), "r", encoding="utf-8") as f:
                viewer = json.load(f)
        except (OSError, ValueError):
            viewer = None
        viewer = viewer if isinstance(viewer, dict) else {}
        if not msgs and viewer:            # only the replay is here: the results went to the ATCS application
            msgs, used = [dict(viewer, status="completed", timestamp=viewer.get("created_at"))], ["viewer.json"]
        if not msgs:
            continue
        m = msgs[0]
        run, net = m.get("run") or {}, m.get("network") or {}
        replay_until = viewer.get("expires_at")
        failed = [x for x in msgs if x.get("status") == "failed"]
        label = {SCENARIO: f"scenario, corridor {m.get('corridor_id')}", FORECAST: f"forecast slot {m.get('slot_id')}",
                 JUNCTION: "5-minute data", CORRIDOR: "5-minute data", VIEWER: MODE_LABEL.get(m.get("mode"))
                 }.get(m.get("type"))
        out.append({"request_id": m.get("request_id") or m.get("scenario_id") or rid, "folder": rid,
                    "status": "failed" if failed else m.get("status"), "mode": m.get("mode"),
                    "network": net.get("name") or net.get("id") or label or m.get("mode"),
                    # names: the junction messages of a 5-minute run, the junction list of an ack, or a result's junctions
                    "junctions": [x.get("junction") for x in msgs if x.get("type") == JUNCTION] or net.get("junctions")
                    or [j.get("junction") or j.get("name") for j in m.get("junctions") or [] if isinstance(j, dict)],
                    # corridors of the run (ATCS ids): from the 3D replay message, else the results
                    "corridor_id": m.get("corridor_id") or viewer.get("corridor_id"),
                    "corridors": viewer.get("corridors") or [{"corridor_id": x.get("corridor_id"), "corridor": x.get("corridor")}
                                                             for x in msgs if x.get("type") == CORRIDOR
                                                             or (x.get("type") == FORECAST and x.get("corridor_id"))],
                    "run_id": run.get("run_id") or m.get("run_id"),
                    "finished_at": run.get("finished_at") or (m.get("timestamp") if m.get("type") != ACK else None),
                    "duration_s": run.get("duration_s"), "received_at": m.get("received_at"),
                    "error": ((failed or [m])[0].get("error") or {}).get("message"),
                    "warnings": sorted({w for x in msgs for w in x.get("warnings") or []}),
                    "files": sorted(n for n in FILE_NAMES | {"response.json"} if n in names) + parts,
                    "replay_until": replay_until,
                    "mtime": max(os.path.getmtime(os.path.join(d, n)) for n in used)})
    out.sort(key=lambda r: -r["mtime"])
    return out


# ---------------------------------------------------------------------------
# Web server: list of results + the saved pages
# ---------------------------------------------------------------------------

def esc(v):
    return "" if v is None else str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def index_html(rows):
    body = []
    for r in rows:
        f = r["folder"]
        links = []
        if "network_editor.html" in r["files"]:
            until = f' <small>until {esc(r["replay_until"][11:16])}</small>' if r.get("replay_until") else ""
            links.append(f'<a href="/{esc(f)}/network_editor.html" target="_blank"><b>3D visualization</b></a>{until}')
        if "report.html" in r["files"]:
            links.append(f'<a href="/{esc(f)}/report.html" target="_blank">report</a>')
        js = next((n for n in ("simulation_results.json", "response.json") if n in r["files"]), None)
        if js:                               # compact results: the values are in response.json
            links.append(f'<a href="/{esc(f)}/{js}" target="_blank">JSON</a>')
        parts = [n for n in r["files"] if n.startswith(("junction_", "corridor_", "forecast_"))]
        if parts:                            # 5-minute run / forecast slot: one message per junction and per corridor
            links.append(f'<a href="/{esc(f)}/" target="_blank">{len(parts)} JSON messages</a>')
        st = r["status"] or ""
        note = r["error"] or "; ".join(r["warnings"])
        cors = "<br>".join(f'<small>{esc(c.get("corridor") or "corridor")} <code>{esc(c.get("corridor_id"))}</code></small>'
                           for c in r["corridors"] or []) or \
            (f'<small>corridor <code>{esc(r["corridor_id"])}</code></small>' if r.get("corridor_id") else "")
        jns = " → ".join(r["junctions"])
        body.append(f'<tr><td>{esc(r["request_id"])}</td><td class="st {esc(st)}">{esc(st)}</td>'
                    f'<td>{esc(r["network"])}{"<br><small>" + esc(jns) + "</small>" if jns else ""}'
                    f'{"<br>" + cors if cors else ""}</td>'
                    f'<td>{esc((r["finished_at"] or r["received_at"] or "")[:19].replace("T", " "))}</td>'
                    f'<td>{esc(r["duration_s"])}</td><td>{" · ".join(links)}</td><td><small>{esc(note)}</small></td></tr>')
    rows_html = "".join(body) or '<tr><td colspan="7">No results yet: waiting for the simulation worker.</td></tr>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="15">
<title>Vissim Simulation Results</title><style>
:root{{--bg:#f4f5f7;--card:#fff;--text:#1d2330;--muted:#687083;--line:#dfe3ea;--ok:#1a7f37;--run:#9a6700;--bad:#cf222e;--link:#1f5fbf}}
@media (prefers-color-scheme:dark){{:root{{--bg:#15181e;--card:#1d2129;--text:#e6e9ef;--muted:#9aa3b2;--line:#2e3440;
--ok:#3fb950;--run:#d29922;--bad:#f85149;--link:#79a8ff}}}}
body{{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:20px 16px}} h1{{font-size:20px;margin:0 0 4px}} p{{color:var(--muted);margin:0 0 16px}}
.wrap{{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:8px}}
table{{border-collapse:collapse;width:100%;min-width:760px}} th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}}
th{{font-size:12px;color:var(--muted);font-weight:600}} small{{color:var(--muted)}} a{{color:var(--link)}}
.st{{font-weight:600}} .completed{{color:var(--ok)}} .executing{{color:var(--run)}} .failed{{color:var(--bad)}}
</style></head><body><main><h1>Vissim simulation results</h1>
<p>Received from the simulation worker over RabbitMQ · this page refreshes every 15 s · host {esc(socket.gethostname())}</p>
<div class="wrap"><table><tr><th>Request</th><th>Status</th><th>Network</th><th>Finished</th><th>Run s</th><th>Open</th><th>Notes</th></tr>
{rows_html}</table></div></main></body></html>"""


def make_handler(out_root):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=out_root, **kw)

        def log_message(self, fmt, *args):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def send_body(self, code, ctype, data):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                return self.send_body(200, "text/html; charset=utf-8", index_html(results_list(out_root)).encode("utf-8"))
            if path == "/api/results":
                rows = [{k: v for k, v in r.items() if k != "mtime"} for r in results_list(out_root)]
                for r in rows:
                    r["urls"] = {n: f"/{r['folder']}/{n}" for n in r["files"]}
                return self.send_body(200, "application/json", json.dumps(rows, ensure_ascii=False).encode("utf-8"))
            if path == "/health":                # Docker HEALTHCHECK / monitoring
                ok = STATE["connected"] or not STATE["consuming"]
                body = {"status": "ok" if ok else "unavailable",
                        "rabbitmq": ("connected" if STATE["connected"] else "disconnected") if STATE["consuming"] else "not used",
                        "queues": STATE["queues"], "last_message_at": STATE["last_message_at"]}
                return self.send_body(200 if ok else 503, "application/json", json.dumps(body).encode("utf-8"))
            if path == "/latest":
                done = [r for r in results_list(out_root) if "network_editor.html" in r["files"]]
                if not done:
                    return self.send_body(404, "text/plain; charset=utf-8", b"no visualization received yet")
                self.send_response(302)
                self.send_header("Location", f"/{done[0]['folder']}/network_editor.html")
                self.end_headers()
                return None
            return super().do_GET()
    return Handler


def serve(out_root, bind, port):
    srv = ThreadingHTTPServer((bind, port), make_handler(out_root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"results web page: {PUBLIC_URL or f'http://{socket.gethostname()}:{port}'}/   "
        f"(also http://127.0.0.1:{port}/ on this machine)")
    return srv


# ---------------------------------------------------------------------------
# RabbitMQ consumer
# ---------------------------------------------------------------------------

def page_url(d, port):
    return f"{PUBLIC_URL or f'http://{socket.gethostname()}:{port}'}/{os.path.basename(d)}/network_editor.html" if port \
        else os.path.join(d, "network_editor.html")


def on_message(out_root, port, once):
    def cb(ch, method, props, body):
        final = False
        STATE["last_message_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            msg = json.loads(body.decode("utf-8"))
            d = save_message(msg, out_root)
            final = msg["type"] in (RESULT, SCENARIO, FORECAST, FORECAST_RESPONSE)
            rid = msg.get("request_id")
            if msg["type"] == ACK:
                log(f"{rid}: simulation started on {msg.get('run_id') or 'the Vissim machine'} "
                    f"({(msg.get('network') or {}).get('name')})")
            elif msg["type"] == VIEWER:
                log(f"{rid}: 3D replay until {msg.get('expires_at') or '(no expiry)'} -> {page_url(d, port)}")
            elif msg["type"] in (JUNCTION, CORRIDOR) or (msg["type"] == FORECAST and msg.get("corridor_id")):
                what = msg.get("junction") or f"corridor {msg.get('corridor')}"
                log(f"{rid}: {msg['type']} {what}: {str(msg.get('status')).upper()}"
                    + (f" - {(msg.get('error') or {}).get('message')}" if msg.get("status") == "failed" else ""))
            elif msg.get("status") == "completed":
                dur = (msg.get("run") or {}).get("duration_s")
                inline = any(f.get("name") == "network_editor.html" and f.get("data") for f in msg.get("files") or [])
                log(f"{rid}: COMPLETED{f' ({dur} s)' if dur is not None else ''} -> "
                    + (page_url(d, port) if inline else os.path.join(d, "response.json")))
                for w in msg.get("warnings") or []:
                    log(f"    warning: {w}")
            else:
                log(f"{rid}: FAILED - {(msg.get('error') or {}).get('stage')}: {(msg.get('error') or {}).get('message')}")
        except Exception as e:
            bad = os.path.join(out_root, "_unreadable")
            os.makedirs(bad, exist_ok=True)
            p = os.path.join(bad, f"{int(time.time() * 1000)}.bin")
            write(p, body)
            log(f"[WARN] message could not be saved ({e}); raw copy: {p}")
        ch.basic_ack(delivery_tag=method.delivery_tag)
        if once and final:
            ch.stop_consuming()
    return cb


def consume(a, out_root):
    params = pika.ConnectionParameters(host=a.host, port=a.port, virtual_host=a.vhost,
                                       credentials=pika.PlainCredentials(a.user, a.password), heartbeat=60,
                                       blocked_connection_timeout=300,
                                       client_properties={"connection_name": f"vissim_result_receiver@{socket.gethostname()}"})
    delay = 3
    queues = list(dict.fromkeys(a.queue + ([a.viewer_queue] if a.viewer_queue else [])))
    if not queues:
        raise SystemExit("[ERROR] no queue to consume: set RABBITMQ_RESULT_QUEUES / --queue or RABBITMQ_VISSIM_VIEWER_QUEUE")
    STATE.update(consuming=True, queues=queues)
    while True:
        conn = None
        try:
            log(f"connecting to {a.host}:{a.port} vhost '{a.vhost}' ...")
            conn = pika.BlockingConnection(params)
            ch = conn.channel()
            for q in queues:
                try:
                    ch.queue_declare(queue=q, durable=True)
                except (pika.exceptions.ChannelClosedByBroker, pika.exceptions.AMQPChannelError):
                    ch = conn.channel()
                    ch.queue_declare(queue=q, passive=True)
            ch.basic_qos(prefetch_count=2)
            for q in queues:
                ch.basic_consume(queue=q, on_message_callback=on_message(out_root, a.serve, a.once))
            delay = 3
            STATE["connected"] = True
            log(f"READY - receiving Vissim results from {', '.join(repr(q) for q in queues)} into {out_root} "
                f"(Ctrl+C to stop)")
            ch.start_consuming()
            if a.once:
                return
        except KeyboardInterrupt:
            log("stopping")
            return
        except pika.exceptions.AMQPConnectionError as e:
            log(f"[CONN] RabbitMQ not reachable / connection lost: {e!r}; retrying in {delay} s")
        except Exception as e:
            log(f"[ERROR] {type(e).__name__}: {e}; reconnecting in {delay} s")
        finally:
            STATE["connected"] = False
            if conn is not None and conn.is_open:
                try:
                    conn.close()
                except Exception:
                    pass
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            log("stopping")
            return
        delay = min(delay * 2, 60)


def stop_on_sigterm(signum, frame):
    """SIGTERM (docker stop, systemd) stops the receiver like Ctrl+C: the connection is closed and a message not yet
    saved goes back to its queue."""
    raise KeyboardInterrupt


def main():
    env = env_settings()
    ap = argparse.ArgumentParser(description="Receive PTV Vissim simulation results (HTML + JSON) from RabbitMQ")
    ap.add_argument("--host", default=env.get("RABBITMQ_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("RABBITMQ_PORT", 5672)))
    ap.add_argument("--vhost", default=env.get("RABBITMQ_VHOST", "/"))
    ap.add_argument("--user", default=env.get("RABBITMQ_USER", "guest"))
    ap.add_argument("--password", default=env.get("RABBITMQ_PASS", "guest"),
                    help="better set RABBITMQ_PASS in the environment or .env")
    ap.add_argument("--queue", action="append",
                    help="result queue to consume, repeatable (default RABBITMQ_RESULT_QUEUES, comma-separated, else "
                         "RABBITMQ_VISSIM_RESPONSE_QUEUE, vissim_simulation_response); e.g. --queue "
                         "junction_performance_queue --queue corridor_performance_queue")
    ap.add_argument("--viewer-queue", default=env.get("RABBITMQ_VISSIM_VIEWER_QUEUE", "vissim_simulation_viewer"),
                    help="queue of the 3D replay pages ('' = results only)")
    ap.add_argument("--out", default=env.get("VISSIM_RESULTS_DIR", "vissim_results"), help="folder for the results")
    ap.add_argument("--keep-days", type=float, default=float(env.get("VISSIM_RESULTS_KEEP_DAYS") or 0),
                    help="delete result folders that received nothing for this many days (default 0 = keep all; "
                         "the replay pages go at their expires_at anyway)")
    ap.add_argument("--serve", type=int, nargs="?", const=8780, default=0, metavar="PORT",
                    help="serve the results as web pages on this port (default 8780)")
    ap.add_argument("--bind", default="0.0.0.0", help="web server address (0.0.0.0 = reachable from other machines)")
    ap.add_argument("--public-url", default=env.get("VISSIM_RECEIVER_PUBLIC_URL", ""),
                    help="address of the web page for other machines, e.g. http://10.11.50.20:8780, used in the log "
                         "(default http://<host name>:<port>; in Docker the host name is the container's)")
    ap.add_argument("--once", action="store_true", help="stop after the first result")
    ap.add_argument("--from-file", help="decode a saved response message file instead of consuming")
    a = ap.parse_args()
    if a.queue is None:
        rq = env.get("RABBITMQ_RESULT_QUEUES")
        rq = env.get("RABBITMQ_VISSIM_RESPONSE_QUEUE", "vissim_simulation_response") if rq is None else rq
        a.queue = [q.strip() for q in rq.split(",") if q.strip()]
    global PUBLIC_URL
    PUBLIC_URL = a.public_url.rstrip("/")
    signal.signal(signal.SIGTERM, stop_on_sigterm)      # docker stop: like Ctrl+C
    out_root = os.path.abspath(a.out)
    os.makedirs(out_root, exist_ok=True)
    # replays past their expires_at, and with --keep-days old results
    threading.Thread(target=purge_loop, args=(out_root, a.keep_days), daemon=True).start()
    if a.from_file:
        with open(a.from_file, "r", encoding="utf-8") as f:
            msg = json.load(f)
        d = save_message(msg, out_root)
        log(f"{msg.get('request_id')}: {msg.get('status') or msg.get('type')} -> {d}")
        for n in sorted(os.listdir(d)):
            log(f"    {n:26s} {os.path.getsize(os.path.join(d, n)) / 1e6:.2f} MB")
        if not a.serve:
            return
    srv = serve(out_root, a.bind, a.serve) if a.serve else None
    if a.from_file:
        log("serving (Ctrl+C to stop)")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    if pika is None:
        raise SystemExit("[ERROR] the 'pika' package is needed: pip install pika")
    try:
        consume(a, out_root)
    finally:
        if srv:
            srv.shutdown()


if __name__ == "__main__":
    main()
