"""Trend check: for every forecast run of a corridor, the speed / signal delay / green wave sent to ATCS
(message_2 forecast-simulation) vs vissim_kpis.json vs the independent recomputation from the .fzp."""
import glob, json, os, subprocess, sys

root = sys.argv[1]
pattern = sys.argv[2] if len(sys.argv) > 2 else "forecast_ladies_gpo_*"
here = os.path.dirname(os.path.abspath(__file__))
print(f"{'run':16s} {'slot':12s} | {'sent spd':>8s} {'kpi spd':>7s} {'ind spd':>7s} | {'sent dly':>8s} {'kpi dly':>7s} "
      f"{'ind dly':>7s} | {'sent gw':>7s} {'kpi gw':>6s} {'ind gw':>6s} | n  | gw if turn-ins counted")
for run in sorted(glob.glob(os.path.join(root, pattern))):
    tag = os.path.basename(run).split("_", 3)[-1]
    q = os.path.join(root, "_queue", "forecast_file_" + tag)
    sent = None
    for f in glob.glob(os.path.join(q, "message_*_forecast-simulation.json")):
        msg = json.load(open(f, encoding="utf-8"))
        fc = msg.get("forecast") or (msg.get("data") or {}).get("forecast")
        if isinstance(fc, list):
            fc = fc[0] if fc else None
        if fc and fc.get("speed_kmh") is not None:
            sent = fc
    out = subprocess.run([sys.executable, os.path.join(here, "validate_corridor_kpis.py"), run, "--json"],
                         capture_output=True, text=True).stdout
    ind = json.loads(out)
    k = json.load(open(os.path.join(run, "results", "vissim_kpis.json"), encoding="utf-8"))
    for cid, c in k["corridors"].items():
        cu = c["cumulative"]
        rows = [v for key, v in ind.items() if key.startswith(cid + " ")]
        n = sum(r["independent"]["n"] for r in rows)
        def comb(field, rs, src="independent"):
            xs = [(r[src][field], r[src]["n"]) for r in rs if r[src] and r[src].get(field) is not None and r[src]["n"]]
            w = sum(b for _, b in xs)
            return round(sum(a * b for a, b in xs) / w, 1) if w else None
        # combined speed = total distance / total time of both directions
        D = sum(r["independent"]["distance_m"] * r["independent"]["n"] for r in rows if r["independent"]["n"])
        T = sum(r["independent"]["time_s"] * r["independent"]["n"] for r in rows if r["independent"]["n"])
        spd = round(D / T * 3.6, 1) if T else None
        gw_ti = comb("green_wave_pct", rows, "if_turn_ins_were_counted")
        s = sent or {}
        print(f"{tag:16s} {(s.get('from') or '')[11:16]}-{(s.get('to') or '')[11:16]} | {s.get('speed_kmh')!s:>8} {cu.get('avg_speed_kmh')!s:>7} "
              f"{spd!s:>7} | {s.get('signal_delay')!s:>8} {cu.get('avg_delay_s')!s:>7} {comb('signal_delay_s', rows)!s:>7} | "
              f"{s.get('green_wave')!s:>7} {cu.get('green_wave_efficiency_pct')!s:>6} {comb('green_wave_pct', rows)!s:>6} | {n:<3}| {gw_ti}")

