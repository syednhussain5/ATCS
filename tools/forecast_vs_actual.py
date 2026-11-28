"""Forecast vs actual: why the Live Prediction differs from what happened.

For every forecast slot the worker simulated (vissim_models/_queue/forecast_*), this tool finds the 5-minute data
the worker simulated for the same 5 minutes (vissim_models/_queue/periodic_*) and compares three levels:

  1. INPUT   forecast counts per junction and approach (what ATCS predicted) vs the vehicles the detectors actually
             recorded in that slot (zone entry times inside the slot), by class
  2. TIMING  the signal timing the forecast was simulated with vs the timing the controller actually ran in that slot
             (cycle length, stage durations)
  3. RESULT  the forecast-simulation values (flow, PCU, delay, speed, v/c, LOS) vs the corridor-performance values
             of the 5-minute run covering the slot

If the INPUT differs as much as the RESULT, the forecast counts sent by ATCS are the cause; if the input and timing
agree but the results do not, the difference comes from the simulation / calculation.

Usage (in the worker folder):
    python tools/forecast_vs_actual.py                       # every slot found
    python tools/forecast_vs_actual.py --date 2026-11-24     # one day
    python tools/forecast_vs_actual.py --date 2026-11-24 --csv forecast_vs_actual.csv
"""
import argparse
import csv
import glob
import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLASS = {"motorcycle": "2W", "two_wheeler": "2W", "scooter": "2W", "car": "car", "emergency_vehicle": "car",
         "emergency": "car", "ambulance": "car", "auto": "auto", "auto_rickshaw": "auto", "three_wheeler": "auto",
         "bus": "heavy", "truck": "heavy", "lcv": "heavy", "hcv": "heavy"}
DIR_CODE = {"NB": "northbound", "SB": "southbound", "EB": "eastbound", "WB": "westbound"}


def ms(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 1e12 else v * 1000.0 if v > 1e9 else None


def hm(t_ms):
    return datetime.fromtimestamp(t_ms / 1000.0, tz=IST).strftime("%Y-%m-%d %H:%M")


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def messages(resp):
    """response.json: [[kind, msg], ...] or [msg, ...] or one msg -> [msg]"""
    if isinstance(resp, dict):
        return [resp]
    out = []
    for x in resp or []:
        m = x[1] if isinstance(x, list) and len(x) == 2 and isinstance(x[1], dict) else x
        if isinstance(m, dict):
            out.append(m)
    return out


def timing_summary(st, t0=None, t1=None):
    """(avg cycle s, {stage: avg duration s}) of a stage_timing block, inside [t0, t1] (ms) when given."""
    per, starts = {}, []
    for cyc in (st or {}).values():
        if not isinstance(cyc, dict):
            continue
        for s, v in cyc.items():
            a, b = ms((v or {}).get("start_time")), ms((v or {}).get("end_time"))
            if a is None or b is None or (t0 is not None and (b < t0 or a > t1)):
                continue
            per.setdefault(s, []).append((b - a) / 1000.0)
            starts.append((a, s))
    starts.sort()
    first = starts[0][1] if starts else None
    cyc_starts = [a for a, s in starts if s == first]
    cycle = statistics.mean([b - a for a, b in zip(cyc_starts, cyc_starts[1:])]) / 1000.0 if len(cyc_starts) > 1 else None
    return cycle, {s: statistics.mean(v) for s, v in per.items()}


def pcu_per_h(block, key="corridor_pcu"):
    """PCU/h of a message block: key_h, else key x 3600 / pcu_window_s; forecast short format: pcu_h, else pcu x 12."""
    if block.get(key + "_h") is not None:
        return num(block[key + "_h"])
    if block.get("pcu_h") is not None:
        return num(block["pcu_h"])
    if block.get(key) is not None and block.get("pcu_window_s"):
        return num(block[key]) * 3600.0 / float(block["pcu_window_s"])
    return None


# ---------------------------------------------------------------------------
def read_forecasts(qdir, day=None):
    """[{slot_start, slot_end, slot_id, junctions: {name: {counts, timing}}, corridors: {cid: {...}}}]
    day: only batches opened that day or the day before (a slot is forecast ~2 h ahead)."""
    out = []
    tags = None
    if day:
        d0 = datetime.strptime(day, "%Y-%m-%d")
        tags = (d0.strftime("%Y%m%d"), (d0 - timedelta(days=1)).strftime("%Y%m%d"))
    for d in sorted(glob.glob(os.path.join(qdir, "forecast_*"))):
        if tags and not any(t in os.path.basename(d) for t in tags):
            continue
        req, resp = load(os.path.join(d, "request.json")), load(os.path.join(d, "response.json"))
        if not isinstance(req, dict):
            continue
        slot, js = None, {}
        for it in req.get("junctions") or []:
            fc = (it or {}).get("forecast") or {}
            if not isinstance(fc, dict) or not fc.get("vehicle_count"):
                continue
            slot = slot or (ms(fc.get("slot_start")), ms(fc.get("slot_end")), fc.get("slot_id"))
            counts = {}
            for s, cnt in fc["vehicle_count"].items():
                if isinstance(cnt, dict):
                    c = {}
                    for k, n in cnt.items():
                        if k != "total" and CLASS.get(str(k).lower()):
                            c[CLASS[str(k).lower()]] = c.get(CLASS[str(k).lower()], 0) + int(n or 0)
                    counts[s] = c
            cyc, stages = timing_summary(it.get("stage_timing"))
            js[it.get("junction")] = {"counts": counts, "cycle": cyc, "stages": stages,
                                      "timing_from": fc.get("signal_timing_from_slot")}
        if not slot or not slot[0]:
            continue
        cors = {}
        for m in messages(resp):
            if m.get("status") != "completed" or not m.get("corridor_id"):
                continue
            f = (m.get("forecast") or [{}])[0] if isinstance(m.get("forecast"), list) else None
            if f:      # short client format
                dirs = {}
                for dd in f.get("direction") or []:
                    for code, v in dd.items():
                        dirs[DIR_CODE.get(code, code)] = v
                cors[m["corridor_id"]] = {"name": m.get("corridor"), "both": f, "dirs": dirs, "short": True}
            else:      # full format
                cors[m["corridor_id"]] = {"name": m.get("corridor"), "both": m.get("both_directions") or {},
                                          "dirs": {x.get("direction"): x for x in m.get("directions") or []},
                                          "short": False}
        out.append({"folder": os.path.basename(d), "slot_start": slot[0], "slot_end": slot[1] or slot[0] + 300000,
                    "slot_id": slot[2], "junctions": js, "corridors": cors})
    return out


def read_periodic(qdir, day=None):
    """[{folder, junctions: {name: {t0, t1, entries: {stage: [(t_ms, class)]}, stage_timing}}, corridors: {cid: msg}}]
    day (YYYY-MM-DD): only the batches opened that day (folder periodic_YYYYMMDD_...), the others are not read."""
    out = []
    tag = day.replace("-", "") if day else None
    for d in sorted(glob.glob(os.path.join(qdir, "periodic_*"))):
        if tag and tag not in os.path.basename(d):
            continue
        req, resp = load(os.path.join(d, "request.json")), load(os.path.join(d, "response.json"))
        if not isinstance(req, dict):
            continue
        js = {}
        for it in req.get("junctions") or []:
            if not isinstance(it, dict) or not isinstance(it.get("vehicle_count"), dict):
                continue
            ent = {}
            for s, vs in it["vehicle_count"].items():
                if isinstance(vs, dict):
                    ent[s] = [(ms(v.get("zone_entry_time")), CLASS.get(str(v.get("class")).lower(), "car"))
                              for v in vs.values() if isinstance(v, dict) and ms(v.get("zone_entry_time"))]
            js[it.get("junction")] = {"t0": ms(it.get("window_start")), "t1": ms(it.get("window_end")),
                                      "entries": ent, "stage_timing": it.get("stage_timing")}
        cors = {m["corridor_id"]: m for m in messages(resp)
                if m.get("type") == "corridor-performance" and m.get("status") == "completed" and m.get("corridor_id")}
        # the junction-performance results: recorded flow per approach (veh/h of the recorded data) and the timing
        # run, for batches whose request holds only a link to the data (url / local_path, no vehicle records)
        jp = {}
        for m in messages(resp):
            if m.get("type") != "junction-performance" or m.get("status") != "completed":
                continue
            w = m.get("window") or {}
            try:
                w0 = datetime.fromisoformat(w["start"]).timestamp() * 1000
                w1 = datetime.fromisoformat(w["end"]).timestamp() * 1000
            except (KeyError, TypeError, ValueError):
                continue
            jp[m.get("junction")] = {"t0": w0, "t1": w1, "cycle": num(m.get("cycle_s")),
                                     "rec": {s["stage"]: num(s.get("recorded_veh_h")) for s in m.get("stages") or []},
                                     "mix": {s["stage"]: s.get("vehicle_mix") or {} for s in m.get("stages") or []},
                                     "stage_s": {s["stage"]: num(s.get("avg_stage_duration_s")) for s in m.get("stages") or []}}
        out.append({"folder": os.path.basename(d), "junctions": js, "corridors": cors, "jp": jp})
    return out


def recorded_rates(periodic, name, a, b):
    """From the junction-performance results: recorded veh/h per approach over [a, b] (overlap-weighted), the cycle
    and stage durations run, and the covered seconds; ({stage: veh/h}, cycle, {stage: s}, covered)."""
    acc, cyc, st, cov = {}, [], {}, 0.0
    for p in periodic:
        j = p.get("jp", {}).get(name)
        if not j:
            continue
        o = (min(b, j["t1"]) - max(a, j["t0"])) / 1000.0
        if o <= 0:
            continue
        cov += o
        for s, r in j["rec"].items():
            if r is not None:
                acc.setdefault(s, []).append((r, o))
        if j["cycle"]:
            cyc.append((j["cycle"], o))
        for s, v in j["stage_s"].items():
            if v is not None:
                st.setdefault(s, []).append((v, o))
    wm = lambda xs: sum(v * w for v, w in xs) / sum(w for _, w in xs) if xs else None   # noqa: E731
    return {s: wm(v) for s, v in acc.items()}, wm(cyc), {s: wm(v) for s, v in st.items()}, cov


def actual_counts(periodic, name, a, b):
    """Recorded vehicles of junction 'name' with zone entry in [a, b] (ms), from every 5-minute batch covering it:
    ({stage: {class: n}}, covered seconds, stage_timing pieces)."""
    seen, counts, cover, timing = set(), {}, [], []
    for p in periodic:
        j = p["junctions"].get(name)
        if not j or j["t0"] is None or j["t1"] is None or j["t1"] <= a or j["t0"] >= b:
            continue
        cover.append((max(a, j["t0"]), min(b, j["t1"])))
        timing.append(j["stage_timing"])
        for s, vs in j["entries"].items():
            for t, c in vs:
                if a <= t < b and (s, t, c) not in seen:
                    seen.add((s, t, c))
                    counts.setdefault(s, {}).setdefault(c, 0)
                    counts[s][c] += 1
    cover.sort()
    covered, end = 0.0, a
    for x, y in cover:
        x = max(x, end)
        if y > x:
            covered += (y - x) / 1000.0
            end = y
    return counts, covered, timing


def actual_corridor(periodic, cid, a, b):
    """corridor-performance message whose window overlaps [a, b] the most."""
    best, ov = None, 0.0
    for p in periodic:
        m = p["corridors"].get(cid)
        w = (m or {}).get("window") or {}
        try:
            w0 = datetime.fromisoformat(w["start"]).timestamp() * 1000
            w1 = datetime.fromisoformat(w["end"]).timestamp() * 1000
        except (KeyError, TypeError, ValueError):
            continue
        o = min(b, w1) - max(a, w0)
        if o > ov:
            best, ov = m, o
    return best, ov / 1000.0


def pct(f, a):
    return None if f is None or a in (None, 0) else round(100.0 * (f - a) / a, 1)


def fmt(v, nd=1):
    return "-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else str(v))


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--queue", default=os.path.join(BASE, "vissim_models", "_queue"))
    ap.add_argument("--date", help="only slots of this day (YYYY-MM-DD, IST)")
    ap.add_argument("--csv", help="write every compared value to this CSV file")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    fcs = [f for f in read_forecasts(args.queue, args.date) if not args.date or hm(f["slot_start"]).startswith(args.date)]
    per = read_periodic(args.queue, args.date)
    print(f"forecast slots: {len(fcs)}   5-minute batches: {len(per)}   (queue: {args.queue})")
    rows, in_ratio, out_ratio = [], {}, {}
    for f in sorted(fcs, key=lambda x: x["slot_start"]):
        a, b = f["slot_start"], f["slot_end"]
        print(f"\n=== slot {hm(a)}-{hm(b)[11:]}  ({f['folder']})")
        # 1 + 2: input counts and signal timing per junction
        for name, fj in f["junctions"].items():
            act, covered, timing = actual_counts(per, name, a, b)
            if covered < 0.8 * (b - a) / 1000.0:
                # no vehicle records in the batches (the request links to the data): the recorded flow per approach
                # of the junction-performance results, as vehicles in the slot
                rates, rcyc, rst, rcov = recorded_rates(per, name, a, b)
                if rcov < 0.5 * (b - a) / 1000.0 or not rates:
                    print(f"  {name}: no 5-minute data covering the slot ({max(covered, rcov):.0f} of {(b - a) / 1000:.0f} s)")
                    continue
                slot_h = (b - a) / 3600000.0
                ft = sum(sum(c.values()) for c in fj["counts"].values())
                at = sum(r * slot_h for r in rates.values())
                in_ratio.setdefault(name, []).append(ft / at if at else None)
                print(f"  {name}: INPUT forecast {ft} veh vs recorded {at:.0f} ({fmt(pct(ft, at))}%)"
                      f" | TIMING cycle forecast {fmt(fj['cycle'])} s (from {fj['timing_from']}) vs actual {fmt(rcyc)} s"
                      f"   [recorded flow of the 5-minute results]")
                for s in sorted(set(fj["counts"]) | set(rates)):
                    fs = sum(fj["counts"].get(s, {}).values())
                    as_ = (rates.get(s) or 0) * slot_h
                    print(f"      {s}: forecast {fs:4d}  recorded {as_:5.0f}  {fmt(pct(fs, as_))}%"
                          f"   stage {fmt(fj['stages'].get(s))} s vs {fmt(rst.get(s))} s")
                    rows.append({"slot": hm(a), "level": "input", "junction": name, "item": s, "metric": "vehicles",
                                 "forecast": fs, "actual": round(as_, 1), "diff_pct": pct(fs, as_)})
                    rows.append({"slot": hm(a), "level": "timing", "junction": name, "item": s, "metric": "stage_s",
                                 "forecast": fj["stages"].get(s), "actual": rst.get(s),
                                 "diff_pct": pct(fj["stages"].get(s), rst.get(s))})
                rows.append({"slot": hm(a), "level": "timing", "junction": name, "item": "cycle", "metric": "cycle_s",
                             "forecast": fj["cycle"], "actual": rcyc, "diff_pct": pct(fj["cycle"], rcyc)})
                continue
            scale = (b - a) / 1000.0 / covered        # a slot partly covered: counts to the full slot
            ft = sum(sum(c.values()) for c in fj["counts"].values())
            at = sum(sum(c.values()) for c in act.values()) * scale
            in_ratio.setdefault(name, []).append(ft / at if at else None)
            acyc, ast = None, {}
            for st in timing:
                c, s_ = timing_summary(st, a, b)
                acyc = acyc or c
                for k, v in s_.items():
                    ast.setdefault(k, v)
            print(f"  {name}: INPUT forecast {ft} veh vs recorded {at:.0f} ({fmt(pct(ft, at))}%)"
                  f" | TIMING cycle forecast {fmt(fj['cycle'])} s (from {fj['timing_from']}) vs actual {fmt(acyc)} s")
            for s in sorted(set(fj["counts"]) | set(act)):
                fc_ = fj["counts"].get(s, {})
                ac_ = {k: v * scale for k, v in act.get(s, {}).items()}
                fs, as_ = sum(fc_.values()), sum(ac_.values())
                print(f"      {s}: forecast {fs:4d} (2W {fc_.get('2W', 0)}, car {fc_.get('car', 0)}, heavy {fc_.get('heavy', 0)})"
                      f"  recorded {as_:5.0f} (2W {ac_.get('2W', 0):.0f}, car {ac_.get('car', 0):.0f}, heavy {ac_.get('heavy', 0):.0f})"
                      f"  {fmt(pct(fs, as_))}%   stage {fmt(fj['stages'].get(s))} s vs {fmt(ast.get(s))} s")
                rows.append({"slot": hm(a), "level": "input", "junction": name, "item": s, "metric": "vehicles",
                             "forecast": fs, "actual": round(as_, 1), "diff_pct": pct(fs, as_)})
                rows.append({"slot": hm(a), "level": "timing", "junction": name, "item": s, "metric": "stage_s",
                             "forecast": fj["stages"].get(s), "actual": ast.get(s),
                             "diff_pct": pct(fj["stages"].get(s), ast.get(s))})
        # 3: results per corridor and direction
        for cid, fc in f["corridors"].items():
            am, ov = actual_corridor(per, cid, a, b)
            if not am:
                print(f"  {fc['name']}: no corridor-performance message covering the slot")
                continue
            print(f"  RESULT {fc['name']}  (actual window overlap {ov:.0f} s)")
            pairs = [("both", fc["both"], am.get("both_directions") or {})]
            adirs = {x.get("direction"): x for x in am.get("directions") or []}
            pairs += [(d, v, adirs.get(d) or {}) for d, v in fc["dirs"].items()]
            for tag, fb, ab in pairs:
                vals = [("flow veh/h", num(fb.get("flow", fb.get("corridor_flow_veh_h"))), num(ab.get("corridor_flow_veh_h"))),
                        ("PCU/h", pcu_per_h(fb), pcu_per_h(ab)),
                        ("delay s", num(fb.get("signal_delay", fb.get("avg_delay_s"))), num(ab.get("avg_delay_s"))),
                        ("speed km/h", num(fb.get("speed_kmh", fb.get("avg_speed_kmh"))), num(ab.get("avg_speed_kmh"))),
                        ("travel s", num(fb.get("travel_time_sec", fb.get("travel_time_s"))), num(ab.get("travel_time_s"))),
                        ("v/c", num(fb.get("saturation", fb.get("vc_ratio"))), num(ab.get("vc_ratio", ab.get("saturation"))))]
                los = (fb.get("overall_los", fb.get("los")), ab.get("los"))
                print(f"     {tag:11} " + "  ".join(f"{k} {fmt(x)}/{fmt(y)} ({fmt(pct(x, y))}%)" for k, x, y in vals)
                      + f"  LOS {los[0]}/{los[1]}")
                for k, x, y in vals:
                    rows.append({"slot": hm(a), "level": "result", "junction": fc["name"], "item": tag, "metric": k,
                                 "forecast": x, "actual": y, "diff_pct": pct(x, y)})
                    if k in ("flow veh/h", "PCU/h") and tag == "both" and x and y:
                        out_ratio.setdefault(fc["name"], []).append(x / y)
                rows.append({"slot": hm(a), "level": "result", "junction": fc["name"], "item": tag, "metric": "LOS",
                             "forecast": los[0], "actual": los[1], "diff_pct": None})

    # summary and diagnosis
    print("\n=== SUMMARY (forecast / actual, median over the slots compared; 1.00 = equal)")
    for name, r in sorted(in_ratio.items()):
        r = [x for x in r if x]
        if r:
            print(f"  INPUT  {name:20} vehicles x{statistics.median(r):.2f}  ({len(r)} slots)")
    for name, r in sorted(out_ratio.items()):
        print(f"  RESULT {name[:40]:40} flow/PCU x{statistics.median(r):.2f}  ({len(r)} values)")
    ins = [x for r in in_ratio.values() for x in r if x]
    outs = [x for r in out_ratio.values() for x in r]
    if ins and outs:
        mi, mo = statistics.median(ins), statistics.median(outs)
        print(f"\n  input x{mi:.2f}, result x{mo:.2f}:")
        if abs(mi - 1) > 0.15 and abs(mo - mi) < 0.15:
            print("  -> the results differ about as much as the forecast counts do: the FORECAST INPUT from ATCS is the cause")
        elif abs(mi - 1) <= 0.15 and abs(mo - 1) > 0.15:
            print("  -> the forecast counts are close to what was recorded but the results are not: check the SIGNAL TIMING "
                  "lines above (forecast vs actual), then the simulation / calculation")
        elif abs(mi - 1) > 0.15:
            print("  -> the forecast counts are off AND the results differ further: input first, then timing / simulation")
        else:
            print("  -> input and results agree within 15 %")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["slot", "level", "junction", "item", "metric", "forecast", "actual", "diff_pct"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nCSV: {args.csv} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
