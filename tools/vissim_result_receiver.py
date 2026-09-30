"""
vissim_result_receiver.py
=============================================================================
Runs on the machine that shows the results (Linux, macOS or Windows; Python 3.8+ and pika only, no other
file of this project is needed). It consumes the Vissim simulation results that vissim_queue_worker.py
publishes, saves every result as files and serves them to any browser:

    python3 vissim_result_receiver.py --serve 8780            # consume + web page http://<this machine>:8780/
    python3 vissim_result_receiver.py                         # consume and save only
    python3 vissim_result_receiver.py --from-file resp.json   # decode a saved response message (no RabbitMQ)

Saved per request (folder = request_id):
    network_editor.html       3D replay of the simulation on the Nagpur map + all result lists (self-contained)
    report.html               run report: inputs, outputs, every junction / stage / corridor parameter
    simulation_results.json   clean results JSON (junctions -> stages, corridors -> directions -> legs)
    response.json             the message without the file data (status, network, run, inputs, warnings)
Web server: /  list of results, /latest  newest visualization, /api/results  the list as JSON,
            /<request_id>/network_editor.html  one result (embed it in the ATCS UI with an <iframe>).

RabbitMQ settings: options, else the environment / a .env file in the current folder:
RABBITMQ_HOST, RABBITMQ_PORT, RABBITMQ_USER, RABBITMQ_PASS, RABBITMQ_VHOST,
RABBITMQ_VISSIM_RESPONSE_QUEUE (default vissim_simulation_response).
Every message on the queue goes to one consumer: give each system that wants every result its own queue
(the worker answers to the queue named in the request's reply_to).
=============================================================================
"""

import os
import re
import sys
import json
import gzip
import time
import base64
import socket
import hashlib
import argparse
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

try:
    import pika
except ImportError:
    pika = None

RESULT, ACK = "vissim-simulation-result", "vissim-simulation-ack"
FILE_NAMES = {"network_editor.html", "report.html", "simulation_results.json"}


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
    env.update(os.environ)
    return env


# ---------------------------------------------------------------------------
# Saving a message
# ---------------------------------------------------------------------------

def save_message(msg, out_root):
    """Writes one worker message to <out_root>/<request_id>/ and returns that folder."""
    if not isinstance(msg, dict) or msg.get("type") not in (RESULT, ACK):
        raise ValueError("not a Vissim simulation message (type must be vissim-simulation-result or -ack)")
    d = os.path.join(out_root, safe_id(msg.get("request_id") or "unknown"))
    os.makedirs(d, exist_ok=True)
    envelope = {k: v for k, v in msg.items() if k not in ("results", "files")}
    envelope["files"] = [{k: v for k, v in f.items() if k != "data"} for f in msg.get("files") or []]
    envelope["received_at"] = datetime.now().isoformat(timespec="seconds")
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


def results_list(out_root):
    out = []
    if not os.path.isdir(out_root):
        return out
    for rid in os.listdir(out_root):
        d = os.path.join(out_root, rid)
        for name in ("response.json", "status.json"):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        m = json.load(f)
                except (OSError, ValueError):
                    continue
                run = m.get("run") or {}
                out.append({"request_id": m.get("request_id") or rid, "folder": rid, "status": m.get("status"),
                            "network": (m.get("network") or {}).get("name") or (m.get("network") or {}).get("id"),
                            "junctions": (m.get("network") or {}).get("junctions") or [],
                            "run_id": run.get("run_id") or m.get("run_id"), "finished_at": run.get("finished_at"),
                            "duration_s": run.get("duration_s"), "received_at": m.get("received_at"),
                            "error": (m.get("error") or {}).get("message"), "warnings": m.get("warnings") or [],
                            "files": sorted(n for n in FILE_NAMES if os.path.isfile(os.path.join(d, n))),
                            "mtime": os.path.getmtime(p)})
                break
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
            links.append(f'<a href="/{esc(f)}/network_editor.html" target="_blank"><b>3D visualization</b></a>')
        if "report.html" in r["files"]:
            links.append(f'<a href="/{esc(f)}/report.html" target="_blank">report</a>')
        if "simulation_results.json" in r["files"]:
            links.append(f'<a href="/{esc(f)}/simulation_results.json" target="_blank">JSON</a>')
        st = r["status"] or ""
        note = r["error"] or "; ".join(r["warnings"])
        body.append(f'<tr><td>{esc(r["request_id"])}</td><td class="st {esc(st)}">{esc(st)}</td>'
                    f'<td>{esc(r["network"])}<br><small>{esc(" → ".join(r["junctions"]))}</small></td>'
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
    host = socket.gethostname()
    log(f"results web page: http://{host}:{port}/   (also http://127.0.0.1:{port}/ on this machine)")
    return srv


# ---------------------------------------------------------------------------
# RabbitMQ consumer
# ---------------------------------------------------------------------------

def on_message(out_root, port, once):
    def cb(ch, method, props, body):
        final = False
        try:
            msg = json.loads(body.decode("utf-8"))
            d = save_message(msg, out_root)
            final = msg["type"] == RESULT
            rid = msg.get("request_id")
            if msg["type"] == ACK:
                log(f"{rid}: simulation started on {msg.get('run_id') or 'the Vissim machine'} "
                    f"({(msg.get('network') or {}).get('name')})")
            elif msg.get("status") == "completed":
                url = f"http://{socket.gethostname()}:{port}/{os.path.basename(d)}/network_editor.html" if port else \
                    os.path.join(d, "network_editor.html")
                log(f"{rid}: COMPLETED ({(msg.get('run') or {}).get('duration_s')} s) -> {url}")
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
    while True:
        conn = None
        try:
            log(f"connecting to {a.host}:{a.port} vhost '{a.vhost}' ...")
            conn = pika.BlockingConnection(params)
            ch = conn.channel()
            try:
                ch.queue_declare(queue=a.queue, durable=True)
            except (pika.exceptions.ChannelClosedByBroker, pika.exceptions.AMQPChannelError):
                ch = conn.channel()
                ch.queue_declare(queue=a.queue, passive=True)
            ch.basic_qos(prefetch_count=2)
            ch.basic_consume(queue=a.queue, on_message_callback=on_message(out_root, a.serve, a.once))
            delay = 3
            log(f"READY - receiving Vissim results from '{a.queue}' into {out_root} (Ctrl+C to stop)")
            ch.start_consuming()
            if a.once:
                return
        except KeyboardInterrupt:
            return
        except pika.exceptions.AMQPConnectionError as e:
            log(f"[CONN] RabbitMQ not reachable / connection lost: {e!r}; retrying in {delay} s")
        except Exception as e:
            log(f"[ERROR] {type(e).__name__}: {e}; reconnecting in {delay} s")
        finally:
            if conn is not None and conn.is_open:
                try:
                    conn.close()
                except Exception:
                    pass
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            return
        delay = min(delay * 2, 60)


def main():
    env = env_settings()
    ap = argparse.ArgumentParser(description="Receive PTV Vissim simulation results (HTML + JSON) from RabbitMQ")
    ap.add_argument("--host", default=env.get("RABBITMQ_HOST", "localhost"))
    ap.add_argument("--port", type=int, default=int(env.get("RABBITMQ_PORT", 5672)))
    ap.add_argument("--vhost", default=env.get("RABBITMQ_VHOST", "/"))
    ap.add_argument("--user", default=env.get("RABBITMQ_USER", "guest"))
    ap.add_argument("--password", default=env.get("RABBITMQ_PASS", "guest"),
                    help="better set RABBITMQ_PASS in the environment or .env")
    ap.add_argument("--queue", default=env.get("RABBITMQ_VISSIM_RESPONSE_QUEUE", "vissim_simulation_response"))
    ap.add_argument("--out", default=env.get("VISSIM_RESULTS_DIR", "vissim_results"), help="folder for the results")
    ap.add_argument("--serve", type=int, nargs="?", const=8780, default=0, metavar="PORT",
                    help="serve the results as web pages on this port (default 8780)")
    ap.add_argument("--bind", default="0.0.0.0", help="web server address (0.0.0.0 = reachable from other machines)")
    ap.add_argument("--once", action="store_true", help="stop after the first result")
    ap.add_argument("--from-file", help="decode a saved response message file instead of consuming")
    a = ap.parse_args()
    out_root = os.path.abspath(a.out)
    os.makedirs(out_root, exist_ok=True)
    if a.from_file:
        with open(a.from_file, "r", encoding="utf-8") as f:
            msg = json.load(f)
        d = save_message(msg, out_root)
        log(f"{msg.get('request_id')}: {msg.get('status')} -> {d}")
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
