"""
vissim_request_publisher.py
=============================================================================
Sends a simulation request to vissim_queue_worker.py the way the ATCS application does: one message
with the network and the ATCS simulation-data (stage timings + vehicles) of each of its junctions.

    python vissim_request_publisher.py --network ladies_gpo                   # local junction files, publish
    python vissim_request_publisher.py --network all --save request.json     # write the message, no RabbitMQ
    python vissim_request_publisher.py --traffic gpo.json lcs.json --request-id REQ-0001
    python vissim_request_publisher.py --network ladies_gpo --junction-info  # also send junction_info.json

--network: corridor (ahinsa_mohd_rafi, ladies_gpo, raja_rani_gpo), 'all', an ATCS corridor id or
'Junction A,Junction B'. Without --traffic the junctions' local files (lcs.json, gpo.json, ...) are sent.
=============================================================================
"""

import os
import sys
import json
import time
import uuid
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the simulation folder
import vissim_model_builder as vmb  # noqa: E402
import vissim_queue_worker as vqw   # noqa: E402


def build_request(args):
    known = list((vmb.load_json(os.path.join(vmb.BASE_DIR, vqw.CFG.get("junction_info", "junction_info.json")))
                  .get("junctions") or {}))
    payloads = []
    if args.traffic:
        for p in args.traffic:
            with open(p, "r", encoding="utf-8") as f:
                payloads.append(json.load(f))
    else:
        net = vqw.resolve_network({"network": args.network or "all"}, known, [])
        for j in net["junctions"]:
            fn = vmb.JUNCTION_FILE_MAP.get(j)
            if not fn or not os.path.exists(os.path.join(vmb.BASE_DIR, fn)):
                raise SystemExit(f"[ERROR] no local traffic file for {j}; give --traffic files")
            with open(os.path.join(vmb.BASE_DIR, fn), "r", encoding="utf-8") as f:
                payloads.append(json.load(f))
    req = {"type": "vissim-simulation-request",
           "request_id": args.request_id or f"REQ-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}",
           "network": args.network, "junctions": payloads}
    if args.network is None:
        del req["network"]              # the worker simulates the junctions whose data is sent
    if args.demand_mode:
        req["options"] = {"demand_mode": args.demand_mode}
    if args.junction_info:
        with open(os.path.join(vmb.BASE_DIR, vqw.CFG.get("junction_info", "junction_info.json")), "r", encoding="utf-8") as f:
            req["junction_info"] = json.load(f)
    return req


def main():
    ap = argparse.ArgumentParser(description="Publish an ATCS simulation request for the Vissim queue worker")
    ap.add_argument("--network", help="corridor id, 'all', ATCS corridor id or 'Junction A,Junction B'")
    ap.add_argument("--traffic", nargs="+", help="ATCS simulation-data files (default: the junctions' local files)")
    ap.add_argument("--junction-info", action="store_true", help="send junction_info.json with the request")
    ap.add_argument("--request-id")
    ap.add_argument("--demand-mode", choices=["continuous", "exact"])
    ap.add_argument("--reply-to", help="queue for the answer (default: the worker's response queue)")
    ap.add_argument("--save", help="write the request message to this file instead of publishing it")
    args = ap.parse_args()
    req = build_request(args)
    body = json.dumps(req, ensure_ascii=False).encode("utf-8")
    info = (f"request {req['request_id']}: network {req.get('network') or '(from the data)'}, "
            + ", ".join(f"{p.get('junction')}" for p in req["junctions"]) + f" ({len(body) / 1024:.0f} KB)")
    if args.save:
        with open(args.save, "wb") as f:
            f.write(body)
        print(f"[SAVED] {info} -> {args.save}")
        return
    if vqw.pika is None:
        raise SystemExit("[ERROR] the 'pika' package is needed: pip install pika")
    pika = vqw.pika
    s = vqw.rabbit_settings()
    conn = pika.BlockingConnection(vqw.connection_parameters(s))
    ch = conn.channel()
    ch = vqw.declare_queue_safely(ch, conn, s["request_queue"])
    ch.confirm_delivery()
    ch.basic_publish(exchange="", routing_key=s["request_queue"], body=body, mandatory=True,
                     properties=pika.BasicProperties(delivery_mode=2, content_type="application/json",
                                                     correlation_id=req["request_id"], message_id=str(uuid.uuid4()),
                                                     timestamp=int(time.time()), type=req["type"],
                                                     reply_to=args.reply_to, app_id="vissim_request_publisher"))
    conn.close()
    print(f"[PUBLISHED] {info} -> '{s['request_queue']}' on {s['host']}:{s['port']}")


if __name__ == "__main__":
    sys.exit(main())
