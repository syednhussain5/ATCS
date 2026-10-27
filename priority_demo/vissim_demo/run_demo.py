"""
run_demo.py - ambulance preemption and bus priority from GPS, simulated in PTV Vissim and shown in the 3D replay page.

A demo beside the ATCS system: it reads a corridor model built by vissim_scenario_runner.py, works on copies of it, and
uses the system's own modules only to read and write (vissim_model_builder.build_sig_xml, the network editor template).
Nothing of the worker, its queues or its settings is changed.

  1. GPS: ambulances and buses drive the West High Court Road corridor (Ahinsa Chowk - Ladies Club Square - Mohd Rafi
     Square). Their GPS fixes (every 2 s, ~6 m noise, lat/lon) are generated from their motion; their tracking starts
     300 m (ambulance) / 250 m (bus) before the modelled network.
  2. Priority engine, from the GPS fixes only: map matching onto the corridor -> next junction, its stage, distance,
     ETA -> requests -> the ATCS stage timing is changed:
       ambulance  preemption: the running stage ends once it has had its minimum green, the ambulance's stage turns
                  green and is held until it has passed (+8 s), then the plan continues
       bus        green extension or early green up to 10 s, once per junction and cycle, never during a preemption
  3. Two Vissim runs with the same traffic, ambulances and buses (vehicle types 900 Ambulance and 310 City bus (GPS),
     fixed routes along the corridor): without priority (the recorded ATCS timing) and with priority (the changed
     timing). Vissim runs in batch mode, so the Student licence works (it has no COM).
  4. The 3D replay page of each run (sim_ui/network_editor.html) with the ambulances and buses highlighted and labelled,
     a follow camera, the priority decisions and the comparison of both runs.

    priority_demo\\.venv\\Scripts\\python.exe priority_demo\\vissim_demo\\run_demo.py
        [--model priority_demo\\runs\\base]   corridor model to start from (vissim_scenario_runner.py build)
        [--skip-run]                          reuse the last two Vissim runs, rebuild the pages only
    -> priority_demo\\vissim_demo\\output\\with_priority.html and without_priority.html
"""

import os
import re
import sys
import json
import math
import random
import shutil
import argparse
import subprocess
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
import vissim_model_builder as vmb      # noqa: E402  (build_sig_xml, config)
import vissim_network_editor as vne     # noqa: E402  (3D replay page template)

CORRIDOR = "ahinsa_mohd_rafi"
SIM_END = 600.0
MIN_G, AMBER, RED_AMBER = 7.0, 3.0, 1.0
AMB_TYPE, BUS_TYPE = 900, 310
# the ambulances and buses of the demo: direction and the second they reach the modelled network
FLEET = [("bus", "northbound", 168), ("amb", "northbound", 200), ("bus", "southbound", 214),
         ("bus", "northbound", 298), ("amb", "southbound", 330), ("bus", "southbound", 382)]
KIN = {"amb": {"v": 13.0, "pre": 300.0, "checkin": 350.0, "hold": 8.0},
       "bus": {"v": 10.0, "pre": 250.0, "checkin": 250.0, "eta_max": 30.0, "max_change": 10.0}}


def log(msg):
    print(f"[demo] {msg}", flush=True)


# ---------------------------------------------------------------- corridor geometry from the model manifest
class Route:
    """One direction of the corridor: Vissim links and connectors, polyline (model metres), stop lines along it."""

    def __init__(self, m, direction):
        d = next(x for x in m["corridors"][CORRIDOR]["directions"] if x["direction"] == direction)
        self.direction, self.juncs = direction, d["junctions"]
        link = d["entry"]["link"]
        self.entry, self.seq, self.stops, pts, s0 = link, [], [], [], 0.0
        for i, J in enumerate(self.juncs):
            s_in = next(k.split("|")[1] for k, v in m["arm_in"].items() if v == link and k.startswith(J + "|"))
            L = m["links"][str(link)]
            lp = [tuple(p) for p in L["pts"]]
            seg = sum(math.dist(a, b) for a, b in zip(lp, lp[1:]))
            scale = seg / L["length"] if L["length"] else 1.0
            self.stops.append({"j": J, "s": s_in, "link": link, "pos": s0 + m["detectors"][f"{J}|{s_in}"]["stop_pos"] * scale})
            if pts:
                s0 += math.dist(pts[-1], lp[0])
            pts += lp
            s0 += seg
            if i < len(self.juncs) - 1:
                out = next(int(n) for n, x in m["links"].items() if x.get("kind") == "internal"
                           and x["from_arm"][0] == J and x["to_arm"][0] == self.juncs[i + 1])
                mv = next(v for k, v in m["movements"].items() if k.startswith(f"{J}|{s_in}|") and v["out_link"] == out)
            else:
                mv = m["movements"][f"{J}|{s_in}|{d['exit']['stage']}"]
            self.seq += [link, mv["connector"]]
            link = mv["out_link"]
        self.seq.append(link)
        self.exit = link
        Lx = m["links"][str(link)]
        lp = [tuple(p) for p in Lx["pts"]]
        s0 += math.dist(pts[-1], lp[0]) + sum(math.dist(a, b) for a, b in zip(lp, lp[1:]))
        pts += lp
        self.pts, self.length = pts, s0
        self.cum = [0.0]
        for a, b in zip(pts, pts[1:]):
            self.cum.append(self.cum[-1] + math.dist(a, b))

    def xy(self, s):
        """Point s metres along the route (before the entry: straight back along the first segment)."""
        if s <= 0:
            (x0, y0), (x1, y1) = self.pts[0], self.pts[1]
            L = math.dist(self.pts[0], self.pts[1]) or 1
            return x0 + (x0 - x1) / L * -s, y0 + (y0 - y1) / L * -s
        for i in range(1, len(self.cum)):
            if self.cum[i] >= s or i == len(self.cum) - 1:
                a, b = self.pts[i - 1], self.pts[i]
                f = (s - self.cum[i - 1]) / ((self.cum[i] - self.cum[i - 1]) or 1)
                return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    def match(self, x, y):
        """Map matching: projection of a point on the route polyline -> (metres along, distance off the road)."""
        best = None
        for i in range(1, len(self.pts)):
            (ax, ay), (bx, by) = self.pts[i - 1], self.pts[i]
            vx, vy = bx - ax, by - ay
            L2 = vx * vx + vy * vy or 1
            f = ((x - ax) * vx + (y - ay) * vy) / L2
            fc = min(max(f, 0.0 if i > 1 else -50.0), 1.0)
            px, py = ax + vx * fc, ay + vy * fc
            off = math.hypot(x - px, y - py)
            if best is None or off < best[1]:
                best = (self.cum[i - 1] + fc * math.sqrt(L2), off)
        return best


class Geo:
    def __init__(self, g):
        self.lat0, self.lon0, self.R = g["lat0"], g["lon0"], g.get("earth_radius_m", 6371000.0)

    def ll(self, x, y):
        lat = self.lat0 + math.degrees(y / self.R)
        return lat, self.lon0 + math.degrees(x / (self.R * math.cos(math.radians(self.lat0))))

    def xy(self, lat, lon):
        return (math.radians(lon - self.lon0) * self.R * math.cos(math.radians(self.lat0)),
                math.radians(lat - self.lat0) * self.R)


# ---------------------------------------------------------------- the stage timing of each junction
class Plan:
    """Stage windows [stage, start, end] (s) of one junction, contiguous over the simulation."""

    def __init__(self, windows):
        self.w = [[s, float(a), float(b)] for s, a, b in windows]

    def idx(self, t):
        return next((i for i, (s, a, b) in enumerate(self.w) if a <= t < b), len(self.w) - 1)

    def green(self, stage, t):
        s, a, b = self.w[self.idx(t)]
        return s == stage and t >= a + RED_AMBER

    def shift(self, i, d):
        for k in range(i, len(self.w)):
            self.w[k][1] += d
            self.w[k][2] += d
        self.w = [x for x in self.w if x[1] < SIM_END]
        self.w[-1][2] = max(self.w[-1][2], SIM_END)

    def set_end(self, i, b):
        d = b - self.w[i][2]
        self.w[i][2] = b
        self.shift(i + 1, d)

    def insert_after(self, i, stage, a, b):
        """Window i ends at a, the stage runs a..b, the rest of the plan follows it."""
        old = self.w[i][2]
        self.w[i][2] = a
        self.w.insert(i + 1, [stage, a, b])
        self.shift(i + 2, b - old)


# ---------------------------------------------------------------- GPS -> map matching -> priority decisions
def run_engine(m, routes, priority=True, seed=7):
    rnd = random.Random(seed)
    geo = Geo(m["geo"])
    plans = {J: Plan(s["windows_sim_s"]) for J, s in m["signals"].items()}
    events, gps = [], {}
    vehs = []
    n = {"amb": 0, "bus": 0}
    for kind, d, entry in FLEET:
        n[kind] += 1
        label = f"AMB-{n[kind]}" if kind == "amb" else f"BUS-{20 + n[kind]}"
        k = KIN[kind]
        vehs.append({"label": label, "kind": kind, "route": routes[d], "dir": d, "entry": entry,
                     "t0": entry - k["pre"] / k["v"], "s": -k["pre"], "v": k["v"], "stop": 0, "done": False,
                     "checked": {}, "passed": set()})
    pre = {}           # junction -> active preemption
    used = {}          # junction -> time of the last bus priority
    t = 0.0
    while t < SIM_END:
        t += 1.0
        # motion of the tracked vehicles against the current signal timing (decides when they pass the stop lines)
        for v in vehs:
            if v["done"] or t < v["t0"]:
                continue
            k = KIN[v["kind"]]
            st = next((x for x in v["route"].stops if x["pos"] > v["s"] + 0.5), None)
            if st:
                d = st["pos"] - v["s"]
                g = plans[st["j"]].green(st["s"], t)
                if not g and d <= max(v["v"], 1.0) + 1.0:
                    v["s"], v["v"] = st["pos"] - 1.0, 0.0
                elif not g and d < v["v"] ** 2 / 6.0 + 3.0:
                    v["v"] = max(0.0, v["v"] - 3.0)
                    v["s"] += v["v"]
                else:
                    v["v"] = min(k["v"], v["v"] + 2.0)
                    v["s"] += v["v"]
            else:
                v["v"] = min(k["v"], v["v"] + 2.0)
                v["s"] += v["v"]
            for x in v["route"].stops:
                if x["j"] not in v["passed"] and v["s"] >= x["pos"]:
                    v["passed"].add(x["j"])
            if v["s"] >= v["route"].length:
                v["done"] = True
            # GPS fix every 2 s
            if int(t) % 2 == 0:
                x, y = v["route"].xy(v["s"])
                lat, lon = geo.ll(x + rnd.gauss(0, 6), y + rnd.gauss(0, 6))
                fix = {"t": t, "lat": round(lat, 7), "lon": round(lon, 7), "kmh": round(max(0.0, v["v"] * 3.6 + rnd.gauss(0, 2)), 1)}
                # map matching (the fix only): metres along the corridor, next junction, distance, ETA
                sx, off = v["route"].match(*geo.xy(lat, lon))
                nxt = next((x for x in v["route"].stops if x["pos"] - sx > -6), None)
                fix.update({"s": round(sx, 1), "off": round(off, 1)})
                if nxt:
                    dist = nxt["pos"] - sx
                    eta = dist / max(fix["kmh"] / 3.6, 2.0)
                    fix.update({"next": nxt["j"], "stage": nxt["s"], "dist": round(dist, 1), "eta": round(eta, 1)})
                gps.setdefault(v["label"], []).append(fix)
                v["fix"] = fix
        if not priority:
            continue
        # requests from the latest fixes
        for v in vehs:
            f = v.get("fix")
            if v["done"] or not f or f["t"] != t:
                continue
            J, stage = f.get("next"), f.get("stage")
            # an ambulance that has passed its junction: check out, the plan continues
            for Jp, p in list(pre.items()):
                if p["label"] == v["label"] and Jp != J:
                    pl = plans[Jp]
                    i = pl.idx(t)
                    if pl.w[i][0] == p["s"] and pl.w[i][2] > t + KIN["amb"]["hold"]:
                        pl.set_end(i, max(t + KIN["amb"]["hold"], pl.w[i][1] + MIN_G))
                    events.append({"t": t, "kind": "ok", "j": Jp, "text": f"{v['label']} passed {Jp}: back to the ATCS plan"})
                    del pre[Jp]
            if not J:
                continue
            pl = plans[J]
            if v["kind"] == "amb" and f["dist"] <= KIN["amb"]["checkin"]:
                i = pl.idx(t)
                cur, a, b = pl.w[i]
                need = t + f["eta"] + KIN["amb"]["hold"]
                if J not in pre:
                    pre[J] = {"label": v["label"], "s": stage}
                    events.append({"t": t, "kind": "amb", "j": J, "text": f"{v['label']} checked in at {J}: {stage} requested, "
                                   f"{f['dist']:.0f} m, ETA {f['eta']:.0f} s (GPS {f['kmh']:.0f} km/h)"})
                    if cur == stage:
                        if b < need:
                            pl.set_end(i, need)
                            events.append({"t": t, "kind": "amb", "j": J, "text": f"{J}: {stage} already green, held "
                                           f"{need - b:.0f} s longer for {v['label']}"})
                    else:
                        cut = max(t, a + MIN_G)
                        pl.insert_after(i, stage, cut, max(cut + MIN_G, need))
                        events.append({"t": t, "kind": "amb", "j": J, "text": f"{J}: {cur} cut after {cut - a:.0f} s "
                                       f"(min green {MIN_G:.0f} s) -> {stage} green for {v['label']}"})
                else:
                    i2 = next((k for k, w in enumerate(pl.w) if w[0] == stage and w[2] > t), None)
                    if i2 is not None and pl.w[i2][1] <= t + 2 and pl.w[i2][2] < need:
                        pl.set_end(i2, need)              # hold green until the ambulance is through
            elif (v["kind"] == "bus" and f["dist"] <= KIN["bus"]["checkin"] and f["eta"] <= KIN["bus"]["eta_max"]
                  and J not in v["checked"] and J not in pre):
                v["checked"][J] = t
                lim = KIN["bus"]["max_change"]
                if t - used.get(J, -999) < 90:
                    events.append({"t": t, "kind": "ref", "j": J, "text": f"{v['label']} at {J}: no priority, "
                                   f"already given once this cycle"})
                    continue
                i = pl.idx(t)
                cur, a, b = pl.w[i]
                need = t + f["eta"] + 4.0
                if cur == stage:
                    if b >= need:
                        continue                          # arrives on green
                    ext = math.ceil(need - b)
                    if ext > lim:
                        events.append({"t": t, "kind": "ref", "j": J, "text": f"{v['label']} at {J}: would need "
                                       f"+{ext} s, over the {lim:.0f} s limit"})
                        continue
                    pl.set_end(i, b + ext)
                    used[J] = t
                    events.append({"t": t, "kind": "bus", "j": J, "text": f"{v['label']} at {J}: {stage} green "
                                   f"extended +{ext} s (ETA {f['eta']:.0f} s)"})
                else:
                    k2 = next((k for k in range(i + 1, len(pl.w)) if pl.w[k][0] == stage), None)
                    if k2 is None:
                        continue
                    wait = pl.w[k2][1] + RED_AMBER - t
                    if wait <= f["eta"]:
                        continue                          # its green comes in time
                    want, got = min(wait - f["eta"], lim), 0.0
                    for k in range(i, k2):                # shorten the stages before it, never below minimum green
                        start = max(pl.w[k][1], t) if k == i else pl.w[k][1]
                        give = min(want - got, pl.w[k][2] - max(start, pl.w[k][1] + MIN_G))
                        if give <= 0:
                            continue
                        pl.w[k][2] -= give
                        for k3 in range(k + 1, k2 + 1):
                            pl.w[k3][1] -= give
                            if k3 < k2:
                                pl.w[k3][2] -= give
                        got += give
                        if got >= want:
                            break
                    if got < 1:
                        events.append({"t": t, "kind": "ref", "j": J, "text": f"{v['label']} at {J}: no time to give, "
                                       f"the other stages are at minimum green"})
                        continue
                    used[J] = t
                    events.append({"t": t, "kind": "bus", "j": J, "text": f"{v['label']} at {J}: early green for {stage}, "
                                   f"{got:.0f} s sooner"})
    for v in vehs:
        v.pop("fix", None)
    return plans, events, gps, vehs


# ---------------------------------------------------------------- the Vissim model copies
def sig_for(sc_no, stages, windows):
    ra_ms, amber_ms = int(RED_AMBER * 1000), int(AMBER * 1000)
    cmds = {}
    for s, a, b in windows:
        g_on, end = a * 1000 + ra_ms, b * 1000
        if end - g_on < 2000:
            continue
        cmds.setdefault(str(int(s[1:])), []).extend([("3", g_on), ("1", end)])
    for k in cmds:
        cmds[k] = sorted((d, int(min(max(0, t), SIM_END * 1000))) for d, t in cmds[k])
    return vmb.build_sig_xml(sc_no, [(str(int(s[1:])), s) for s in stages], int(SIM_END * 1000), cmds, amber_ms, ra_ms)


def edit_model(model_dir, m, routes, vehs, plans=None, label=""):
    import base64
    p = os.path.join(model_dir, "nagpur_atcs.inpx")
    with open(p, "r", encoding="utf-8") as f:
        x = f.read()

    def add(close, xml):
        nonlocal x
        assert x.count(close) == 1, close
        x = x.replace(close, xml + close, 1)

    def copy_type(no, new, name):
        el = re.search(rf'<vehicleType [^>]*no="{no}".*?</vehicleType>', x, re.S).group(0)
        el = re.sub(r'name="[^"]*"', f'name="{name}"', el, count=1).replace(f'no="{no}"', f'no="{new}"', 1)
        add("</vehicleTypes>", "\t" + el + "\n\t")

    copy_type(100, AMB_TYPE, "Ambulance")
    copy_type(300, BUS_TYPE, "City bus (GPS)")
    add("</vehicleClasses>", f'\t<vehicleClass anmid="" color="ffe02020" name="Ambulance" no="90" useVehTypeColor="false">'
        f'<vehTypes><intObjectRef key="{AMB_TYPE}" /></vehTypes></vehicleClass>\n\t'
        f'\t<vehicleClass anmid="" color="ff1565c0" name="City bus (GPS)" no="31" useVehTypeColor="false">'
        f'<vehTypes><intObjectRef key="{BUS_TYPE}" /></vehTypes></vehicleClass>\n\t')
    add("</vehicleCompositions>", f'\t<vehicleComposition name="Ambulance (60 km/h)" no="900"><vehCompRelFlows>'
        f'<vehicleCompositionRelativeFlow desSpeedDistr="60" relFlow="1" vehType="{AMB_TYPE}" /></vehCompRelFlows></vehicleComposition>\n\t'
        f'\t<vehicleComposition name="City bus GPS (40 km/h)" no="910"><vehCompRelFlows>'
        f'<vehicleCompositionRelativeFlow desSpeedDistr="40" relFlow="1" vehType="{BUS_TYPE}" /></vehCompRelFlows></vehicleComposition>\n\t')
    # one exact input per entry link and kind: one vehicle in the second it reaches the network
    no = 900
    for d, r in routes.items():
        for kind, comp in (("amb", 900), ("bus", 910)):
            secs = {int(round(v["entry"])) for v in vehs if v["dir"] == d and v["kind"] == kind}
            if not secs:
                continue
            no += 1
            rows = "".join(f'<timeIntervalVehVolume cont="false" timeInt="1 {k * 1000}" vehComp="{comp}" volType="EXACT" '
                           f'volume="{3600 if k in secs else 0}" />' for k in range(int(SIM_END)))
            add("</vehicleInputs>", f'\t<vehicleInput anmFlag="false" link="{r.entry}" name="Demo {kind} {d}" no="{no}">'
                f'<timeIntVehVols>{rows}</timeIntVehVols></vehicleInput>\n\t')
    # a fixed route along the corridor for both demo classes, before the turning decisions (position 4 m)
    for k, (d, r) in enumerate(routes.items()):
        inner = "".join(f'<intObjectRef key="{n}" />' for n in r.seq[1:-1])
        dest = m["links"][str(r.exit)]["length"] - 5
        add("</vehicleRoutingDecisionsStatic>",
            f'\t<vehicleRoutingDecisionStatic allVehTypes="false" anmFlag="false" combineStaRoutDec="false" link="{r.entry}" '
            f'name="Demo corridor route {d}" no="{9001 + k}" pos="1" routeChoiceMeth="STATIC"><vehClasses>'
            f'<intObjectRef key="90" /><intObjectRef key="31" /></vehClasses><vehRoutSta>'
            f'<vehicleRouteStatic destLink="{r.exit}" destPos="{dest:.1f}" formula="" name="{d}" no="1" relFlow="2 0:1">'
            f'<linkSeq>{inner}</linkSeq></vehicleRouteStatic></vehRoutSta></vehicleRoutingDecisionStatic>\n\t')
    if plans:
        for J, s in m["signals"].items():
            sig = sig_for(s["sc"], list(s["stages"]), plans[J].w)
            tag = re.search(rf'<signalController [^>]*\bno="{s["sc"]}"[^>]*>', x).group(0)
            x = x.replace(tag, re.sub(r'intSupplyData="[^"]*"', 'intSupplyData="'
                                      + base64.b64encode(sig.encode("utf-8")).decode("ascii") + '"', tag), 1)
            with open(os.path.join(model_dir, f"sc{s['sc']}_{J.replace(' ', '_')}.sig"), "w", encoding="utf-8") as f:
                f.write(sig)
    with open(p, "w", encoding="utf-8") as f:
        f.write(x)
    mp = os.path.join(model_dir, "model_manifest.json")
    man = json.load(open(mp, encoding="utf-8"))
    man["scenario"]["scenario_name"] = f"{man['scenario']['scenario_name'].split(' · ')[0]} · {label}"
    if plans:
        for J in man["signals"]:
            man["signals"][J]["windows_sim_s"] = [[s, round(a, 3), round(b, 3)] for s, a, b in plans[J].w]
    json.dump(man, open(mp, "w", encoding="utf-8"), indent=2)


def vissim(model_dir):
    py = sys.executable
    for cmd in ("run", "parse"):
        r = subprocess.run([py, os.path.join(ROOT, "vissim_scenario_runner.py"), cmd, model_dir], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = [l for l in (r.stdout + r.stderr).splitlines() if l.strip()][-3:]
        log(f"  {cmd}: " + " | ".join(tail))
        if r.returncode != 0:
            raise SystemExit(f"[demo] vissim_scenario_runner.py {cmd} failed for {model_dir}")


# ---------------------------------------------------------------- results
def demo_trips(model_dir, vehs, routes):
    """The ambulances and buses in the Vissim vehicle record: travel time, stopped time, stops, route kept."""
    fzp = max((os.path.join(model_dir, f) for f in os.listdir(model_dir) if f.endswith(".fzp")), key=os.path.getmtime)
    cols, rec = None, {}
    with open(fzp, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if cols is None:
                if line.startswith("$VEHICLE:"):
                    cols = [c.strip().upper() for c in line[9:].strip().split(";")]
                    iT, iN, iV, iL, iS = (cols.index(c) for c in ("SIMSEC", "NO", "VEHTYPE", "LANE\\LINK\\NO", "SPEED"))
                continue
            p = line.split(";")
            if len(p) < len(cols) or p[iV].strip() not in (str(AMB_TYPE), str(BUS_TYPE)):
                continue
            r = rec.setdefault(p[iN].strip(), {"vt": int(p[iV]), "t": [], "links": [], "v": []})
            r["t"].append(float(p[iT]))
            r["links"].append(p[iL].strip())
            r["v"].append(float(p[iS]))
    out, taken = {}, set()
    for v in vehs:
        vt = AMB_TYPE if v["kind"] == "amb" else BUS_TYPE
        cand = [(abs(r["t"][0] - v["entry"]), no) for no, r in rec.items()
                if r["vt"] == vt and no not in taken and r["links"][0] == str(routes[v["dir"]].entry)]
        if not cand:
            continue
        no = min(cand)[1]
        taken.add(no)
        r = rec[no]
        dt = (r["t"][-1] - r["t"][0]) / max(1, len(r["t"]) - 1) if len(r["t"]) > 1 else 1.0
        stopped = sum(dt for s in r["v"] if s < 2.0)
        stops = sum(1 for a, b in zip(r["v"], r["v"][1:]) if a >= 2.0 > b)
        seen = [l for i, l in enumerate(r["links"]) if i == 0 or l != r["links"][i - 1]]
        out[v["label"]] = {"no": no, "kind": v["kind"], "dir": v["dir"], "enter": r["t"][0], "leave": r["t"][-1],
                           "tt": round(r["t"][-1] - r["t"][0], 1), "stopped": round(stopped, 1), "stops": stops,
                           "completed": seen[-1] == str(routes[v["dir"]].exit), "links": seen}
    return out


def traffic_kpis(model_dir, routes):
    k = json.load(open(os.path.join(model_dir, "results", "vissim_kpis.json"), encoding="utf-8"))
    corr = {(s["j"], s["s"]) for r in routes.values() for s in r.stops}
    agg = {"corridor": [0.0, 0.0], "side": [0.0, 0.0]}
    for J, jk in (k.get("junctions") or {}).items():
        for s, sd in (jk.get("stages") or {}).items():
            d, q = sd.get("avg_control_delay_s"), sd.get("demand_vph") or 0
            if d is None or not q:
                continue
            a = agg["corridor" if (J, s) in corr else "side"]
            a[0] += d * q
            a[1] += q
    net = ((k.get("network") or {}).get("vissim_network_performance") or {})
    return {"corridor_delay_s": round(agg["corridor"][0] / agg["corridor"][1], 1) if agg["corridor"][1] else None,
            "side_delay_s": round(agg["side"][0] / agg["side"][1], 1) if agg["side"][1] else None,
            "network_delay_s": net.get("avg_delay_s"),
            "junction_delay_s": {J: jk.get("avg_control_delay_s") for J, jk in (k.get("junctions") or {}).items()}}


# ---------------------------------------------------------------- the 3D replay pages
PATCHES = [   # (original text of sim_ui/network_editor.html, demo text): colour and halo for the demo vehicles
    ('if (pn === "paint") mesh.setColorAt(i, color(onSlip ? FL : pal[hv % pal.length]));',
     'if (pn === "paint") mesh.setColorAt(i, color(v.pri ? v.pri.col : onSlip ? FL : pal[hv % pal.length]));'),
    ("const nfl = SIM.vehicles.filter((v) => v.fl).length;", "const nfl = SIM.vehicles.filter((v) => v.fl || v.pri).length;"),
    ("halo: new T.MeshBasicMaterial({color: FL_LIGHT,", "halo: new T.MeshBasicMaterial({color: 0xffffff,"),
    ("if (halo) { halo.frustumCulled = false;",
     "if (halo) { halo.instanceColor = new T.InstancedBufferAttribute(new Float32Array(nfl * 3), 3); halo.frustumCulled = false;"),
    ("if (onSlip && halo) {", "if ((onSlip || v.pri) && halo) { halo.setColorAt(this.h, color(v.pri ? v.pri.halo : FL_LIGHT));"),
    ("if (halo) { halo.count = this.h; halo.instanceMatrix.needsUpdate = true; }",
     "if (halo) { halo.count = this.h; halo.instanceMatrix.needsUpdate = true; if (halo.instanceColor) halo.instanceColor.needsUpdate = true; }"),
    ("    if (onSlip) {           // vehicle taking the free left",
     "    if (v.pri) parts[0].properties.c = v.pri.col;\n    if (onSlip) {           // vehicle taking the free left"),
]
STYLE = {"amb": {"col": "#f4f4f4", "halo": "#ff2a2a"}, "bus": {"col": "#1565c0", "halo": "#3ea0ff"}}


def build_page(model_dir, out_html, run, other_html, demo):
    with open(os.path.join(model_dir, "results", "viewer_data.json"), "r", encoding="utf-8") as f:
        data = json.load(f)
    by_no = {t["no"]: (lbl, t) for lbl, t in demo["runs"][run]["trips"].items()}
    for v in data["vehicles"]:
        if v.get("vt") in (AMB_TYPE, BUS_TYPE) and v["id"] in by_no:
            lbl, t = by_no[v["id"]]
            v["c"] = "bus" if t["kind"] == "bus" else "car"
            v["pri"] = dict(STYLE[t["kind"]], label=lbl, kind=t["kind"])
    data["meta"]["title"] = f"Priority demo · {'with' if run == 'with' else 'without'} ambulance & bus priority"
    data["demo"] = dict(demo, run=run, other=other_html)
    with open(vne.TEMPLATE, "r", encoding="utf-8") as f:
        html = f.read()
    for a, b in PATCHES:
        assert html.count(a) == 1, f"viewer template changed, cannot place: {a[:60]}"
        html = html.replace(a, b, 1)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace("<!--EMBEDDED_DATA-->", "<script>window.SIM = " + payload + ";</script>")
    with open(os.path.join(HERE, "overlay.html"), "r", encoding="utf-8") as f:
        html = html.replace("</body>", f.read() + "\n</body>", 1)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(html)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Ambulance preemption and bus priority from GPS in PTV Vissim (demo)")
    ap.add_argument("--model", default=os.path.join(ROOT, "priority_demo", "runs", "base"))
    ap.add_argument("--skip-run", action="store_true")
    a = ap.parse_args()
    base = os.path.abspath(a.model)
    m = json.load(open(os.path.join(base, "model_manifest.json"), encoding="utf-8"))
    routes = {d: Route(m, d) for d in ("northbound", "southbound")}
    for d, r in routes.items():
        log(f"{d}: links {r.seq}, stop lines " + ", ".join(f"{s['j']} {s['s']} at {s['pos']:.0f} m" for s in r.stops)
            + f", {r.length:.0f} m")
    plans, events, gps, vehs = run_engine(m, routes, priority=True)
    _, _, gps0, _ = run_engine(m, routes, priority=False)
    log(f"priority engine: {len(events)} decisions")
    for e in events:
        log(f"  {e['t']:5.0f} s  {e['text']}")
    runs = {"without": os.path.join(ROOT, "priority_demo", "runs", "without"),
            "with": os.path.join(ROOT, "priority_demo", "runs", "with")}
    if not a.skip_run:
        for run, d in runs.items():
            shutil.rmtree(d, ignore_errors=True)
            shutil.copytree(base, d, ignore=shutil.ignore_patterns("*.fzp", "*.lsa", "*.mer", "*.rsr", "*.err", "results",
                                                                   "*.results", "*.inpx.bak"))
            edit_model(d, m, routes, vehs, plans if run == "with" else None,
                       "with ambulance & bus priority" if run == "with" else "without priority (ATCS timing)")
            log(f"Vissim: {run} priority ...")
            vissim(d)
    demo = {"junctions": m["corridors"][CORRIDOR]["junctions"], "events": events, "runs": {},
            "generated": datetime.now().strftime("%d %b %Y %H:%M"),
            "fleet": [{"label": v["label"], "kind": v["kind"], "dir": v["dir"], "entry": v["entry"]} for v in vehs]}
    for run, d in runs.items():
        demo["runs"][run] = {"trips": demo_trips(d, vehs, routes), "traffic": traffic_kpis(d, routes),
                             "gps": gps if run == "with" else gps0}
    out = os.path.join(HERE, "output")
    os.makedirs(out, exist_ok=True)
    for run, other in (("with", "without_priority.html"), ("without", "with_priority.html")):
        build_page(runs[run], os.path.join(out, f"{run}_priority.html"), run, other, demo)
    for lbl in sorted(demo["runs"]["with"]["trips"]):
        w, o = demo["runs"]["with"]["trips"][lbl], demo["runs"]["without"]["trips"].get(lbl, {})
        log(f"  {lbl:7s} travel {o.get('tt', '-')} s -> {w['tt']} s, stopped {o.get('stopped', '-')} s -> {w['stopped']} s"
            + ("" if w["completed"] else "  (did not reach the corridor end)"))
    for run in runs:
        log(f"  traffic {run}: {demo['runs'][run]['traffic']}")
    log(f"pages: {os.path.join(out, 'with_priority.html')}")


if __name__ == "__main__":
    main()
