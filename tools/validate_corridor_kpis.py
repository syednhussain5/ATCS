"""Independent check of the corridor speed, signal delay and green wave in vissim_kpis.json.

Uses only Vissim's own vehicle record (.fzp, every vehicle every second) and the model manifest (which link is
which); does not import the parser. For each corridor direction:
  through vehicles  = entered on the first junction's corridor approach, drove every road of the corridor in order and
                      left the last junction on the corridor's exit (Mohd Rafi S3 -> Ladies Club S4->S2 -> Ahinsa S3->S1)
  turn-in vehicles  = on the first road of the corridor but did NOT come from the corridor approach (turned in)
  speed             = distance / time from the first junction's stop line to the end of the corridor
  signal delay      = that time minus the free-flow time over the same distance (vehicle's own top speed)
  green wave        = share of through vehicles that never stop after leaving the first junction
usage: python validate_corridor.py <run dir>
"""
import json, math, os, sys, glob, statistics
from collections import defaultdict

run = sys.argv[1]
m = json.load(open(os.path.join(run, "model_manifest.json"), encoding="utf-8"))
k = json.load(open(os.path.join(run, "results", "vissim_kpis.json"), encoding="utf-8"))

# the same Vissim run as the parser (a folder can hold several runs: _001, _002, ...)
def run_file(ext):
    used = (k.get("files") or {}).get(ext)
    if used and os.path.exists(os.path.join(run, os.path.basename(used))):
        return os.path.join(run, os.path.basename(used))
    return sorted(glob.glob(os.path.join(run, f"*.{ext}")))[-1]


rsr = run_file("rsr")
fzp = rsr[:-4] + ".fzp"

# ---- vehicle record
tr = defaultdict(list)     # veh -> [(t, link, pos, speed, x, y)]
with open(fzp, encoding="utf-8", errors="replace") as f:
    for line in f:
        if not line[:1].isdigit():
            continue
        p = line.rstrip("\n").split(";")
        x, y, _ = p[8].split()
        tr[int(p[1])].append((float(p[0]), int(p[3]), float(p[5]), float(p[6]), float(x), float(y)))

# ---- Vissim travel time raw (route sections)
route_veh = defaultdict(set)
with open(rsr, encoding="utf-8", errors="replace") as f:
    for line in f:
        p = [s.strip() for s in line.split(";")]
        if len(p) >= 7 and p[1].isdigit():
            route_veh[p[1]].add(int(p[2]))


def cross_time(seq, link, pos):
    """first time the vehicle's front passes pos on link (linear interpolation)"""
    prev = None
    for r in seq:
        if r[1] == link and r[2] >= pos:
            if prev and prev[1] == link and prev[2] < pos:
                return prev[0] + (r[0] - prev[0]) * (pos - prev[2]) / max(1e-6, r[2] - prev[2])
            return r[0]
        if prev and prev[1] == link and r[1] != link and prev[2] < pos:
            # left the link between two records: it passed pos at its last speed
            return min(r[0], prev[0] + (pos - prev[2]) / max(0.5, prev[3] / 3.6))
        prev = r
    return None


def path_len(seq, t0, t1):
    pts = [(r[4], r[5]) for r in seq if t0 <= r[0] <= t1]
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def stops(seq, t0, t1, rearm=10.0):
    n, armed = 0, True
    for r in seq:
        if t0 <= r[0] <= t1:
            if r[3] <= 0.0:
                if armed:
                    n += 1
                armed = False
            elif r[3] > rearm:
                armed = True
    return n


def first_index(links, target, start=0):
    for i in range(start, len(links)):
        if links[i] == target:
            return i
    return None


out = {}
for cid, c in k["corridors"].items():
    md = m["corridors"][cid]
    warm, end = c["window_s"]
    for d, kd in zip(md["directions"], c["directions"]):
        seq_j = d["junctions"]
        L_in = int(d["entry"]["link"])
        start_pos = d["entry"]["start_pos"]
        stop_pos = float(m["detectors"][f"{seq_j[0]}|{d['entry']['stage']}"]["stop_pos"])
        legs = [m["corridor_travel_times"][lg["travel_time_no"]] for lg in d["legs"]]
        leg_links = [int(lg["link"]) for lg in legs]
        a_in, _ = legs[-1]["through"].split("->")
        mvn = m["movements"][f"{seq_j[-1]}|{a_in}|{d['exit']['stage']}"]
        L_out = int(mvn["out_link"])
        out_len = float(m["links"][str(L_out)]["length"])
        end_pos = min(1.5, out_len * 0.5)

        arm_of_link = {int(v): a for a, v in (m.get("arm_in") or {}).items()}
        origins = defaultdict(int)          # where the turn-in vehicles came from (junction|approach)
        thr, turn_in, turn_out = [], [], []
        for v, s in tr.items():
            links = [r[1] for r in s]
            i1 = first_index(links, leg_links[0])
            if i1 is None:
                continue
            came_from_corridor = L_in in links[:i1]
            # drove every road in order and left on the corridor exit
            i, ok = i1, True
            for ll in leg_links[1:] + [L_out]:
                i = first_index(links, ll, i)
                if i is None:
                    ok = False
                    break
            t_leg1 = next(r[0] for r in s if r[1] == leg_links[0])
            if came_from_corridor and ok:
                t_start = cross_time(s, L_in, start_pos)
                if t_start is not None and warm <= t_start <= end:
                    thr.append(v)
            elif not came_from_corridor and warm <= t_leg1 <= end:
                turn_in.append((v, ok))
                if ok:
                    arm = next((arm_of_link[l] for l in reversed(links[:i1]) if l in arm_of_link), "other")
                    origins[arm.replace("|", " ")] += 1
            elif came_from_corridor and not ok:
                turn_out.append(v)

        def metrics(vs, from_stopline=True):
            rows = []
            for v in vs:
                s = tr[v]
                t1 = cross_time(s, L_out, end_pos)
                if t1 is None:
                    continue
                t0 = cross_time(s, L_in, stop_pos) if from_stopline else next(r[0] for r in s if r[1] == leg_links[0])
                t_leave = next(r[0] for r in s if r[1] == leg_links[0])   # on the first road, after junction 1
                if t0 is None:
                    continue
                dist = path_len(s, t0, t1)
                vmax = sorted(r[3] for r in s)[int(0.95 * (len(s) - 1))] / 3.6   # its own top (desired) speed
                rows.append({"veh": v, "dist": dist, "time": t1 - t0, "ff": dist / vmax,
                             "stops_after_j1": stops(s, t_leave, t1)})
            if not rows:
                return {"n": 0}
            D, T = sum(r["dist"] for r in rows), sum(r["time"] for r in rows)
            return {"n": len(rows), "distance_m": round(D / len(rows), 1), "time_s": round(T / len(rows), 1),
                    "speed_kmh": round(D / T * 3.6, 1),
                    "signal_delay_s": round(statistics.mean(r["time"] - r["ff"] for r in rows), 1),
                    "stops_per_veh": round(statistics.mean(r["stops_after_j1"] for r in rows), 2),
                    "green_wave_pct": round(100.0 * sum(r["stops_after_j1"] == 0 for r in rows) / len(rows), 1)}

        t = kd["trip"]
        rsr_set = route_veh.get(str(d["route_travel_time_no"]), set())
        ti_all = [v for v, ok in turn_in if ok]
        key = f"{cid} {d['direction']}"
        out[key] = {
            "path": f"{seq_j[0]} {d['entry']['stage']} -> " + " -> ".join(f"{lg['to_junction']} {lg['through']}" for lg in legs),
            "through_vehicles_fzp": len(thr),
            "turn_in_vehicles_reaching_end": len(ti_all),
            "turn_in_from": dict(origins),
            "turn_in_in_vissim_route_measurement": len(set(ti_all) & rsr_set),
            "independent": metrics(thr),
            "app": {"n": t.get("green_wave_vehicles"), "distance_m": t.get("distance_m"),
                    "time_s": t.get("time_after_first_signal_s"), "speed_kmh": t.get("avg_speed_kmh"),
                    "signal_delay_s": t.get("avg_delay_s"), "stops_per_veh": t.get("stops_per_vehicle"),
                    "green_wave_pct": t.get("green_wave_efficiency_pct")},
            "if_turn_ins_were_counted": metrics(thr + ti_all, from_stopline=False) if ti_all else None,
        }
if "--json" in sys.argv:
    print(json.dumps(out, indent=1))
else:
    print(f"{'direction':30s} {'veh ind/app':>11s} {'turn-in':>7s} {'in route':>8s} | {'speed km/h':>11s} | {'delay s':>11s} | "
          f"{'green wave %':>12s} | {'stops/veh':>10s} || turn-ins counted: gw% speed")
    for key, v in out.items():
        i, a, t = v["independent"], v["app"], v["if_turn_ins_were_counted"] or {}
        print(f"{key:30s} {i['n']:>5}/{a['n']:<5} {v['turn_in_vehicles_reaching_end']:>7} {v['turn_in_in_vissim_route_measurement']:>8} | "
              f"{i.get('speed_kmh')!s:>5}/{a['speed_kmh']!s:<5} | {i.get('signal_delay_s')!s:>5}/{a['signal_delay_s']!s:<5} | "
              f"{i.get('green_wave_pct')!s:>5}/{a['green_wave_pct']!s:<6} | {i.get('stops_per_veh')!s:>4}/{a['stops_per_veh']!s:<5} || "
              f"{t.get('green_wave_pct')} {t.get('speed_kmh')}")
        print(f"{'':30s} path: {v['path']}   excluded turn-ins from: {v['turn_in_from'] or '-'}")
