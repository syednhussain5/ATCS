"""
sumo_sim.demand - ATCS 5-minute data -> SUMO signal programs and vehicles.

Input per junction (the 'simulation-data' message of the ATCS, e.g. rafi.json):
  stage_timing   cycle -> stage -> start / end time (ms)    -> the signal program, stage by stage as recorded
  vehicle_count  stage -> vehicle id -> zone_entry_time, class -> one SUMO vehicle per recorded vehicle

Time: the junction windows are aligned by whole signal cycles (they are often recorded minutes apart), simulation
time 0 = earliest aligned window start - warmup. Before / after its recorded window a junction runs its average
recorded cycle. The warm-up is filled with the recorded traffic of the end of the window (so queues exist when the
measured window starts).

Arrivals: a recorded vehicle passes the ATCS zone (arrival_detector_distance_m before the stop line) at its
zone_entry_time; it is inserted at the start of its approach road early enough to get there at free speed.

Routes (no turning counts in the ATCS feed): turning shares start from default_turning_ratios and, in continuous
mode, are fitted so that each downstream approach receives its recorded count (within turning_ratio_bounds); the
shortfall enters at the mid-block hand-over point. Each approach hands out its movements by the fitted shares
(deterministic, largest-remainder order), so a run is reproducible.
"""

import os
import math
import random
import statistics
import xml.etree.ElementTree as ET

from .common import load_json, save_json

CLASSES = ("car", "two_wheeler", "auto", "bus", "truck")
CLASS_ALIASES = {"motorcycle": "two_wheeler", "bike": "two_wheeler", "2w": "two_wheeler", "three_wheeler": "auto",
                 "auto_rickshaw": "auto", "lcv": "truck", "hcv": "truck", "van": "car", "taxi": "car"}


def norm_class(c):
    c = str(c or "car").strip().lower()
    c = CLASS_ALIASES.get(c, c)
    return c if c in CLASSES else "car"


def resolve_junction(msg, names, atcs_ids):
    j = msg.get("junction")
    if j in names:
        return j
    for k in (msg.get("junction_id"), msg.get("controller_id")):
        if k:
            for prefix, name in atcs_ids.items():
                if not prefix.startswith("_") and str(k).startswith(prefix) and name in names:
                    return name
    low = {n.lower(): n for n in names}
    if j and j.lower() in low:
        return low[j.lower()]
    raise ValueError(f"unknown junction {j!r} ({msg.get('junction_id')})")


class JunctionData:
    def __init__(self, name, msg):
        self.name, self.msg = name, msg
        self.window_start = int(msg["window_start"])
        self.window_end = int(msg.get("window_end") or self.window_start + 1000 * float(msg.get("window_sec", 300)))
        iv = []
        for cyc in sorted(msg.get("stage_timing", {}), key=lambda k: float(k) if str(k).replace(".", "").isdigit() else 0):
            for s, t in msg["stage_timing"][cyc].items():
                iv.append((int(t["start_time"]), int(t["end_time"]), s, cyc))
        iv.sort()
        self.intervals = iv
        # cycles with every stage -> average cycle and stage durations, stage order
        by_cycle = {}
        for a, b, s, cyc in iv:
            by_cycle.setdefault(cyc, []).append((a, b, s))
        stages = sorted({s for _, _, s, _ in iv})
        full = [v for v in by_cycle.values() if len({s for _, _, s in v}) == len(stages)]
        if full:
            self.order = [s for _, _, s in sorted(full[0])]
            self.cycle_s = statistics.mean((max(b for _, b, _ in v) - min(a for a, _, _ in v)) / 1000.0 for v in full)
        else:
            self.order = stages
            self.cycle_s = (iv[-1][1] - iv[0][0]) / 1000.0 if iv else 100.0
        self.avg_stage = {s: statistics.mean([(b - a) / 1000.0 for a, b, ss, _ in iv if ss == s] or [10.0]) for s in self.order}
        self.vehicles = []           # (zone time ms, stage, class, atcs id)
        for s, vs in msg.get("vehicle_count", {}).items():
            for vid, v in vs.items():
                t = v.get("zone_entry_time")
                if t is None:
                    continue
                self.vehicles.append((int(t), s, norm_class(v.get("class")), str(vid)))
        self.vehicles.sort()
        self.recorded = list(self.vehicles)    # as received (the ATCS counts); vehicles = the demand simulated
        self.shift_ms = 0


class Demand:
    def __init__(self, cfg, network, messages, scenario=None):
        self.cfg, self.net = cfg, network
        self.dcfg, self.scfg, self.simcfg = cfg.get("demand", {}), cfg.get("signals", {}), dict(cfg.get("simulation", {}))
        self.scenario = scenario or {}
        # scenario: simulation settings, signal plan (replay / plan), demand scaling and turning ratios
        sim = self.scenario.get("simulation") or {}
        if sim.get("warmup_s") is not None:
            self.simcfg["warmup_s"] = float(sim["warmup_s"])
        if sim.get("random_seed") is not None:
            self.simcfg["seed"] = int(sim["random_seed"])
        self.plan = self.scenario.get("signal_plan") or {}
        self.plan_mode = self.plan.get("mode", "replay")
        self.sdem = self.scenario.get("demand") or {}
        self.mode = self.sdem.get("mode") or self.dcfg.get("mode", "continuous")
        if self.mode not in ("continuous", "exact", "flow"):
            raise ValueError(f"demand mode '{self.mode}' must be continuous, exact or flow")
        self.step = float(self.simcfg.get("step_length_s", 0.5))
        self.notes = []
        names = network.names
        self.jd = {}
        for msg in messages:
            n = resolve_junction(msg, names, cfg.get("atcs_junction_ids", {}))
            self.jd[n] = JunctionData(n, msg)
        if not self.jd:
            raise ValueError("no ATCS junction data")
        self._align()
        self._timeline()
        self._scale_demand()
        if self.mode == "flow":
            self._flow_arrivals()

    # ------------------------------------------------------------------ scenario demand
    def scale_of(self, n, s):
        g = float(self.sdem.get("global_scale", 1.0))
        j = float((self.sdem.get("junction_scale") or {}).get(n, 1.0))
        st = float(((self.sdem.get("stage_scale") or {}).get(n) or {}).get(s, 1.0))
        return g * j * st

    def _scale_demand(self):
        """Scenario demand scaling: extra vehicles are copies of recorded ones 1.5 s later, fewer are left out evenly
        (deterministic, so a scenario and its baseline differ only by the scaling)."""
        if not any(abs(self.scale_of(n, s) - 1.0) > 1e-9 for n, j in self.jd.items() for s in {v[1] for v in j.vehicles}):
            return
        for n, j in self.jd.items():
            out = []
            for s in sorted({v[1] for v in j.vehicles}):
                k, acc = self.scale_of(n, s), 0.0
                for t, ss, c, vid in (v for v in j.vehicles if v[1] == s):
                    acc += k
                    copies = int(acc + 1e-9)
                    acc -= copies
                    for i in range(copies):
                        out.append((t + i * 1500, ss, c, vid if i == 0 else f"{vid}x{i}"))
            j.vehicles = sorted(out)
        self.notes.append("demand scaled: global x{:g}{}{}".format(
            float(self.sdem.get("global_scale", 1.0)),
            "".join(f", {n} x{v:g}" for n, v in (self.sdem.get("junction_scale") or {}).items()),
            "".join(f", {n} {s} x{v:g}" for n, d in (self.sdem.get("stage_scale") or {}).items() for s, v in d.items())))

    def _flow_arrivals(self):
        """Flow demand (forecasts: counts, no arrival times): random arrivals at each approach's hourly volume and class
        mix from the start of the run (warm-up included) to the end of the window, as Vissim's vehicle inputs."""
        warm = float(self.simcfg.get("warmup_s", 90))
        rng = random.Random(int(self.simcfg.get("seed", 42)))
        for n, j in self.jd.items():
            span = (j.window_end - j.window_start) / 1000.0
            t0 = (self.T0 - j.shift_ms)                     # simulation time 0 in this junction's ATCS time
            out = []
            for s in sorted({v[1] for v in j.vehicles}):
                vs = [v for v in j.vehicles if v[1] == s and j.window_start <= v[0] <= j.window_end] or \
                     [v for v in j.vehicles if v[1] == s]
                rate = len(vs) / max(1.0, span)                         # vehicles per second
                mix = {}
                for v in vs:
                    mix[v[2]] = mix.get(v[2], 0) + 1
                classes, weights = list(mix), list(mix.values())
                t, k = float(t0), 0
                while rate > 0:
                    t += rng.expovariate(rate) * 1000.0
                    if t > j.window_end:
                        break
                    k += 1
                    out.append((int(t), s, rng.choices(classes, weights)[0], f"f{k}"))
            j.vehicles = sorted(out)

    # ------------------------------------------------------------------ time
    def _align(self):
        if not self.scfg.get("align_junction_windows", True) or len(self.jd) < 2:
            return
        ref = statistics.median(j.window_start for j in self.jd.values())
        for j in self.jd.values():
            c = j.cycle_s * 1000.0
            j.shift_ms = int(round(round((ref - j.window_start) / c) * c)) if c > 0 else 0

    def _timeline(self):
        warm = float(self.simcfg.get("warmup_s", 90))
        self.T0 = min(j.window_start + j.shift_ms for j in self.jd.values()) - int(warm * 1000)
        self.windows = {n: (self.t(j.window_start, j), self.t(j.window_end, j)) for n, j in self.jd.items()}
        self.measure = (min(a for a, _ in self.windows.values()), max(b for _, b in self.windows.values()))
        self.end = self.measure[1] + float(self.simcfg.get("tail_s", 120))

    def t(self, ms, j):
        """ATCS time (ms) of junction j -> simulation time (s)."""
        return (ms + j.shift_ms - self.T0) / 1000.0

    # ------------------------------------------------------------------ scenario signal plan
    def _plan_for_junction(self, name):
        """(cycle, offset, {stage: (start, end incl. amber)}, order) of a scenario plan, as the Vissim builder:
        cycle_time_s / common_cycle_time_s, green splits observed (recorded averages), webster (Indo-HCM saturation
        flow from the approach width) or green_splits_s (seconds), stage_order, offsets_s."""
        plan = self.plan
        amber = float(self.scfg.get("amber_s", 3.0))
        min_g = float(self.scfg.get("min_green_s", 7.0))
        lost = amber + 1.0
        stages = list(self.net.junctions[name]["stages"])
        j = self.jd.get(name)
        order = (plan.get("stage_order") or {}).get(name) or (j.order if j else stages)
        order = [s for s in order if s in stages] + [s for s in stages if s not in order]
        cycle = float((plan.get("cycle_time_s") or {}).get(name) or plan.get("common_cycle_time_s") or 0)
        manual = (plan.get("green_splits_s") or {}).get(name)
        split_mode = plan.get("green_splits", "observed")
        if manual:
            dur = {s: float(manual.get(s, min_g + lost)) for s in order}
            cycle = cycle or sum(dur.values())
        elif split_mode == "webster" and j:
            import capacity_standards as CAP
            pcu, cap_cfg = self.cfg.get("pcu_factors", {}), self.cfg.get("capacity", {})
            span = (j.window_end - j.window_start) / 1000.0
            y = {}
            for s in order:
                flow = sum(pcu.get(c, 1.0) for _, ss, c, _ in j.recorded if ss == s) / max(1.0, span) * 3600.0
                sat = CAP.saturation_flow(CAP.approach_width_m(self.net.info["junctions"][name]["stages"][s], cap_cfg), cap_cfg)
                y[s] = max(0.01, flow / sat)
            Y = min(0.95, sum(y.values()))
            Ltot = lost * len(order)
            if not cycle:
                cycle = max(60.0, min(180.0, (1.5 * Ltot + 5.0) / (1.0 - Y)))
            eff = max(len(order) * min_g, cycle - Ltot)
            dur = {s: max(min_g, eff * y[s] / sum(y.values())) + lost for s in order}
        else:
            obs = j.avg_stage if j else {}
            dur = {s: float(obs.get(s, 25.0)) for s in order}
            cycle = cycle or sum(dur.values()) or float(self.scfg.get("default_cycle_s", 100))
        k = cycle / sum(dur.values())
        dur = {s: max(min_g + lost, d * k) for s, d in dur.items()}
        k = cycle / sum(dur.values())
        windows, t = {}, 0.0
        for s in order:
            windows[s] = (round(t, 1), round(t + dur[s] * k, 1))
            t += dur[s] * k
        offs = plan.get("offsets_s") or {}
        offset = float(offs.get(name, 0.0)) if isinstance(offs, dict) else 0.0
        return round(cycle, 1), offset, windows, order

    def _green_wave_offsets(self, plans, route, directions="both"):
        """Offsets for a green wave along route, as the Vissim builder: one-way from the platoon travel time, or
        ("both") a 1 s search per junction for the widest through band of the route and its reverse together."""
        amber = float(self.scfg.get("amber_s", 3.0))
        net = self.net
        route = [r for r in route if r in plans]

        def road_arms(A, B):
            for (n, s), arm in net.arms.items():
                if n == A and arm["kind"] == "internal" and arm["neighbour"][0] == B:
                    return s, arm["neighbour"][1]
            return None

        def feed(J, arm_stage):
            f = [s for (jn, s), ms in net.movements.items() if jn == J
                 for m in ms if m["to_stage"] == arm_stage and m["turn"] == "through"]
            return f[0] if f else next(iter(plans[J]["windows"]))

        def tt_to(A, B):
            con = next((c for c in net.info.get("connections", []) if {c["from"], c["to"]} == {A, B}), {})
            tB = self.target_kmh(B)
            if tB:
                return float(con.get("distance_m") or 400) / (tB / 3.6)
            return float(con.get("free_flow_sec") or (float(con.get("distance_m", 400)) / (float(con.get("speed_limit_kmh", 40)) / 3.6)))

        legs = []
        for A, B in zip(route, route[1:]):
            ra = road_arms(A, B)
            if not ra:
                self.notes.append(f"green wave: no modelled road between {A} and {B}")
                route = route[:len(legs) + 1]
                break
            legs.append({"fwd": (feed(A, ra[0]), ra[1], tt_to(A, B)), "rev": (feed(B, ra[1]), ra[0], tt_to(B, A))})
        offsets = {route[0]: plans[route[0]]["offset"]} if route else {}
        for (A, B), lg in zip(zip(route, route[1:]), legs):
            sa, sb, tt = lg["fwd"]
            offsets[B] = round((offsets[A] + plans[A]["windows"][sa][0] + tt - plans[B]["windows"][sb][0]) % plans[B]["cycle"], 1)

        def green(J, s, offs, t):
            C = plans[J]["cycle"]
            a, b = plans[J]["windows"][s]
            return (t - offs[J] - a) % C < max(1.0, b - a - amber)

        def band(chain, offs, step=0.5):
            J0, s0, _ = chain[0]
            a, b = plans[J0]["windows"][s0]
            ok = 0
            for i in range(int(max(1.0, b - a - amber) / step)):
                t = offs[J0] + a + (i + 0.5) * step
                for J, s, tt in chain[1:]:
                    t += tt
                    if not green(J, s, offs, t):
                        break
                else:
                    ok += 1
            return ok * step

        def bands(offs):
            f = r = 0.0
            for (A, B), lg in zip(zip(route, route[1:]), legs):
                f += band([(A, lg["fwd"][0], 0.0), (B, lg["fwd"][1], lg["fwd"][2])], offs)
                r += band([(B, lg["rev"][0], 0.0), (A, lg["rev"][1], lg["rev"][2])], offs)
            return f, r

        if not legs:
            return offsets
        if directions == "both" and len({plans[J]["cycle"] for J in route}) > 1:
            self.notes.append("green wave: junction cycles differ, two-way offsets need a common cycle - one-way offsets used")
            directions = "forward"
        if directions == "both":
            ideal = dict(offsets)
            for _ in range(3):
                moved = False
                for B in route[1:]:
                    C, best, prev = plans[B]["cycle"], None, offsets[B]
                    for o in [prev] + list(range(int(C))):
                        offsets[B] = float(o)
                        f, r = bands(offsets)
                        d = abs((o - ideal[B] + C / 2) % C - C / 2)
                        key = (f + r, min(f, r), -d)
                        if best is None or key > best[0]:
                            best = (key, float(o))
                    offsets[B] = best[1]
                    moved |= best[1] != prev
                if not moved:
                    break
        self.notes.append(f"green-wave offsets along {' -> '.join(route)} ({directions}): "
                          + ", ".join(f"{n} {o:g} s" for n, o in offsets.items()))
        return offsets

    def target_kmh(self, junction):
        t = self.scenario.get("target_speed_kmh_by_junction") or {}
        v = t.get(junction, self.scenario.get("target_speed_kmh"))
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if 5.0 <= v <= 130.0 else None

    def _plan_signals(self):
        """Scenario plan mode: fixed-time plans (whole seconds, as Vissim's fixed-time controller) repeated over the
        whole run, the cycle starting at its offset from simulation time 0."""
        plans = {}
        for n in self.net.names:
            c, off, win, order = self._plan_for_junction(n)
            plans[n] = {"cycle": c, "offset": off, "windows": win, "order": order}
        coord = self.plan.get("coordination") or {}
        if coord.get("route"):
            for n, o in self._green_wave_offsets(plans, list(coord["route"]), coord.get("directions", "both")).items():
                plans[n]["offset"] = o
        amber = float(self.scfg.get("amber_s", 3.0))
        out = {}
        for n, pl in plans.items():
            C = int(round(pl["cycle"]))
            off = int(round(pl["offset"])) % C
            win = {s: (int(round(a)), int(round(b))) for s, (a, b) in pl["windows"].items()}
            seq = []
            k = -1
            while True:
                base = off + k * C
                if base > self.end + 1.0:
                    break
                for s in pl["order"]:
                    a, b = win[s]
                    A, B = base + a, base + b
                    if B <= 0 or A > self.end + 1.0:
                        continue
                    A = max(0.0, A)
                    G = max(A, B - amber)
                    seq.append((s, float(A), float(G), float(B), float(B)))
                k += 1
            out[n] = sorted(seq, key=lambda x: x[1])
        self.plan_info = {n: {"cycle_s": int(round(p["cycle"])), "offset_s": int(round(p["offset"])) % int(round(p["cycle"])),
                              "windows": p["windows"]} for n, p in plans.items()}
        self.plans = out
        return out

    # ------------------------------------------------------------------ signals
    def signal_plans(self):
        """junction -> [(stage, start, green_end, amber_end, end)] covering [0, end]."""
        if self.plan_mode == "plan":
            return self._plan_signals()
        amber, allred = float(self.scfg.get("amber_s", 3.0)), float(self.scfg.get("all_red_s", 1.0))
        plans = {}
        for n in self.net.names:
            j = self.jd.get(n)
            if j is None or not j.intervals:
                stages = self.net.junctions[n]["stages"]
                order, avg = stages, {s: 25.0 for s in stages}
                seq, t0 = [], 0.0
            else:
                order, avg = j.order, j.avg_stage
                seq = []
                for i, (a, b, s, _) in enumerate(j.intervals):
                    nb = j.intervals[i + 1][0] if i + 1 < len(j.intervals) else b
                    seq.append([s, self.t(a, j), self.t(max(b, nb), j)])
                # before the record: average cycle backwards
                k = order.index(seq[0][0]) if seq[0][0] in order else 0
                while seq[0][1] > 0:
                    k = (k - 1) % len(order)
                    s = order[k]
                    seq.insert(0, [s, seq[0][1] - avg[s], seq[0][1]])
                seq[0][1] = 0.0
                t0 = seq[-1][2]
            # after the record (or the whole run for a junction without data): average cycle forwards
            k = order.index(seq[-1][0]) if seq and seq[-1][0] in order else -1
            while t0 < self.end + 1.0:
                k = (k + 1) % len(order)
                s = order[k]
                seq.append([s, t0, t0 + avg[s]])
                t0 += avg[s]
            out = []
            for s, a, b in seq:
                a, b = self._q(a), self._q(b)
                if b - a < self.step:
                    continue
                d = b - a
                am = min(amber, max(0.0, d - 2.0))
                ar = min(allred, max(0.0, d - am - 2.0))
                out.append((s, a, self._q(b - am - ar), self._q(b - ar), b))
            plans[n] = out
        self.plans = plans
        return plans

    def _q(self, t):
        return round(t / self.step) * self.step

    def write_signals(self, path):
        plans = self.plans if hasattr(self, "plans") else self.signal_plans()
        root = ET.Element("additional")
        for n, plan in plans.items():
            tl = self.net.junctions[n]["code"]
            links = self.net.tl_links.get(tl, {})
            nl = max(links) + 1 if links else 0

            def state(stage, part):
                ch = []
                for i in range(nl):
                    L = links.get(i)
                    if L is None:
                        ch.append("r")
                    elif L["free"]:
                        ch.append("g")
                    elif L["stage"] == stage:
                        ch.append({"green": "G", "amber": "y", "red": "r"}[part])
                    else:
                        ch.append("r")
                return "".join(ch)

            el = ET.SubElement(root, "tlLogic", id=tl, type="static", programID="atcs", offset="0")
            for s, a, g, y, b in plan:
                for part, d in (("green", g - a), ("amber", y - g), ("red", b - y)):
                    if d >= self.step - 1e-9:
                        ET.SubElement(el, "phase", duration=f"{d:.2f}", state=state(s, part), name=f"{s} {part}")
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        return path

    # ------------------------------------------------------------------ vehicles
    def _shares_init(self):
        self.manual = set()
        base = self.dcfg.get("default_turning_ratios", {"left": 0.18, "through": 0.65, "right": 0.17})
        shares = {}
        for key, moves in self.net.movements.items():
            w = {m["to_stage"]: float(base.get(m["turn"], 0.2)) for m in moves}
            man = ((self.sdem.get("turning_ratios") or {}).get(key[0]) or {}).get(key[1])
            if isinstance(man, dict):
                for e, v in man.items():
                    if e in w:
                        w[e] = float(v)
                self.manual.add(key)
            tot = sum(w.values()) or 1.0
            shares[key] = {e: v / tot for e, v in w.items()}
        return shares

    def _bounds(self, key, e):
        b = self.dcfg.get("turning_ratio_bounds_by_turn", {})
        turn = next(m["turn"] for m in self.net.movements[key] if m["to_stage"] == e)
        lo, hi = b.get(turn, [0.02, 0.95])
        return float(lo), float(hi)

    def _normalise(self, key, p):
        for _ in range(6):
            tot = sum(p.values()) or 1.0
            for e in p:
                lo, hi = self._bounds(key, e)
                p[e] = min(hi, max(lo, p[e] / tot))
        tot = sum(p.values()) or 1.0
        for e in p:
            p[e] /= tot

    def recorded_counts(self):
        """Demand per approach inside its junction's window (recorded, scaled or generated vehicles)."""
        cnt = {}
        for n, j in self.jd.items():
            for t, s, _, _ in j.vehicles:
                if j.window_start <= t <= j.window_end:
                    cnt[(n, s)] = cnt.get((n, s), 0) + 1
        return cnt

    def fit_shares(self):
        shares = self._shares_init()
        cnt = self.recorded_counts()
        if self.mode == "exact":
            self.shares, self.supply = shares, {}
            return shares
        targets = {}          # (J, exit stage) -> recorded count at the downstream approach
        for (k, sb), arm in self.net.arms.items():
            if arm["kind"] == "internal" and k in self.jd and arm["neighbour"]:
                j, sa = arm["neighbour"]
                if j in self.jd:
                    targets[(j, sa)] = cnt.get((k, sb), 0)

        def supply():
            sup = {}
            for (j, a), p in shares.items():
                for e, v in p.items():
                    sup[(j, e)] = sup.get((j, e), 0.0) + cnt.get((j, a), 0) * v
            return sup

        for _ in range(60):
            sup = supply()
            for (j, e), T in targets.items():
                s = sup.get((j, e), 0.0)
                if s <= 0:
                    continue
                r = max(0.25, min(4.0, T / s)) ** 0.7
                for (jj, a), p in shares.items():
                    if jj == j and e in p and (jj, a) not in self.manual:
                        p[e] *= r
            for key, p in shares.items():
                if key not in self.manual:
                    self._normalise(key, p)
        self.shares, self.supply, self.targets = shares, supply(), targets
        # what the bounded shares still over-deliver leaves at the mid-block hand-over point (side roads)
        self.pass_ratio = {k: min(1.0, T / self.supply[k]) for k, T in targets.items() if self.supply.get(k, 0) > 0}
        return shares

    def build_vehicles(self):
        if not hasattr(self, "plans"):
            self.signal_plans()
        shares = self.fit_shares()
        zone = float(self.dcfg.get("arrival_detector_distance_m", 60.0))
        warm = float(self.simcfg.get("warmup_s", 90))
        sched = {k: {e: 0 for e in p} for k, p in shares.items()}
        handed = {k: 0 for k in shares}
        acc = {}
        cnt = self.recorded_counts()
        arms = self.net.arms
        max_j = int(self.dcfg.get("max_junctions_per_route", 6))

        def choose(key, banned):
            p = shares[key]
            n = handed[key] + 1
            opts = [e for e in p if e not in banned] or list(p)
            e = max(opts, key=lambda x: p[x] * n - sched[key][x])
            sched[key][e] += 1
            handed[key] += 1
            return e

        def route(n, s, start_edge_idx):
            arm = arms[(n, s)]
            edges = list(arm["in_edges"][start_edge_idx:])
            visited, path = [n], []
            while True:
                nxt_banned = {e for e in shares[(n, s)] if arms[(n, e)]["kind"] == "internal"
                              and arms[(n, e)]["neighbour"][0] in visited}
                if len(visited) >= max_j:
                    nxt_banned |= {e for e in shares[(n, s)] if arms[(n, e)]["kind"] == "internal"}
                e = choose((n, s), nxt_banned)
                move = next(m for m in self.net.movements[(n, s)] if m["to_stage"] == e)
                path.append([n, s, e, move["turn"]])
                out = arms[(n, e)]
                if out["kind"] == "external":
                    edges += out["out_edges"]
                    return edges, path
                k, sb = out["neighbour"]
                leave = self.mode == "exact" or k not in self.jd or k in visited or len(visited) >= max_j
                if not leave:
                    acc[(n, e)] = acc.get((n, e), 0.0) + getattr(self, "pass_ratio", {}).get((n, e), 1.0)
                    if acc[(n, e)] >= 1.0 - 1e-9:
                        acc[(n, e)] -= 1.0
                    else:
                        leave = True                        # turns off into a side road mid-block
                if leave:
                    edges.append(out["out_edges"][0])       # leaves at the hand-over point
                    return edges, path
                edges += out["out_edges"]
                n, s = k, sb
                visited.append(n)

        def free_speed(edge):
            return self.net.edges[edge]["speed"]

        raw = []      # (zone sim time, junction, stage, class, id, kind)
        for n, j in self.jd.items():
            ws, we = self.windows[n]
            for ms, s, c, vid in j.vehicles:
                if (n, s) in arms:
                    raw.append((self.t(ms, j), n, s, c, vid, "recorded" if ms >= j.window_start else "warmup"))
            # warm-up: the end of the window replayed before its start
            span = we - ws
            if span > 30 and warm > 0 and self.mode != "flow":
                for ms, s, c, vid in j.vehicles:
                    t = self.t(ms, j) - span
                    if ws - warm <= t < ws and (n, s) in arms:
                        raw.append((t, n, s, c, vid + "w", "warmup"))

        vehicles = []
        for tz, n, s, c, vid, kind in sorted(raw):
            arm = arms[(n, s)]
            internal = arm["kind"] == "internal" and arm["neighbour"] and arm["neighbour"][0] in self.jd
            if internal and self.mode in ("continuous", "flow"):
                continue                                 # comes from the upstream junction
            idx = len(arm["in_edges"]) - 1               # external: its only edge; exact internal: hand-over half
            e0 = arm["in_edges"][idx]
            L = self.net.edge_length.get(e0, 100.0)
            dep = tz - max(0.0, L - zone) / free_speed(e0)
            edges, path = route(n, s, idx)
            vehicles.append({"id": f"{self.net.junctions[n]['code']}_{s}_{vid}", "type": c, "depart": max(0.0, dep),
                             "edges": edges, "origin": [n, s], "kind": kind, "zone_t": tz, "path": path})

        # continuous: shortfall of each internal approach enters at its hand-over point
        self.deficit = {}
        if self.mode in ("continuous", "flow"):
            for (k, sb), arm in arms.items():
                if not (arm["kind"] == "internal" and k in self.jd and arm["neighbour"]
                        and arm["neighbour"][0] in self.jd):
                    continue
                j, sa = arm["neighbour"]
                need = cnt.get((k, sb), 0) - self.supply.get((j, sa), 0.0)
                D = int(round(need))
                self.deficit[f"{k}|{sb}"] = max(0, D)
                if D <= 0:
                    continue
                jk = self.jd[k]
                rec = [v for v in jk.vehicles if v[1] == sb and jk.window_start <= v[0] <= jk.window_end]
                e0 = arm["in_edges"][-1]
                L = self.net.edge_length.get(e0, 100.0)
                for i in range(D):
                    ms, s, c, vid = rec[min(len(rec) - 1, int((i + 0.5) * len(rec) / D))]
                    tz = self.t(ms, self.jd[k])
                    dep = tz - max(0.0, L - zone) / free_speed(e0)
                    edges, path = route(k, sb, len(arm["in_edges"]) - 1)
                    vehicles.append({"id": f"{self.net.junctions[k]['code']}_{sb}_{vid}d", "type": c,
                                     "depart": max(0.0, dep), "edges": edges, "origin": [k, sb], "kind": "handover",
                                     "zone_t": tz, "path": path})
        vehicles.sort(key=lambda v: v["depart"])
        self.vehicles = vehicles
        return vehicles

    def write_routes(self, path):
        vt = self.cfg.get("vehicle_types", {})
        root = ET.Element("routes")
        for name in CLASSES:
            p = dict(vt.get(name, {}))
            el = ET.SubElement(root, "vType", id=name)
            for k, v in p.items():
                el.set(k, str(v))
            el.set("color", {"car": "0.8,0.8,0.8", "two_wheeler": "0.2,0.5,1", "auto": "0.9,0.8,0.1",
                             "bus": "0.9,0.3,0.1", "truck": "0.5,0.4,0.3"}[name])
        for v in self.vehicles:
            el = ET.SubElement(root, "vehicle", id=v["id"], type=v["type"], depart=f"{v['depart']:.2f}",
                               departLane="best", departSpeed="max", departPos="base")
            if v["type"] in ("two_wheeler", "auto"):
                el.set("departPosLat", "random")
            ET.SubElement(el, "route", edges=" ".join(v["edges"]))
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        return path

    def summary(self):
        cnt = self.recorded_counts()
        return {
            "mode": self.mode, "T0_ms": self.T0, "end_s": self.end, "measure": self.measure,
            "windows": {n: {"start_s": a, "end_s": b, "shift_s": self.jd[n].shift_ms / 1000.0,
                            "window_start_ms": self.jd[n].window_start, "window_end_ms": self.jd[n].window_end,
                            "cycle_s": round(self.jd[n].cycle_s, 1), "stage_order": self.jd[n].order,
                            "avg_stage_s": {s: round(v, 1) for s, v in self.jd[n].avg_stage.items()},
                            "junction_id": self.jd[n].msg.get("junction_id"),
                            "simulation_id": self.jd[n].msg.get("simulation_id")}
                        for n, (a, b) in self.windows.items()},
            "recorded": {f"{n}|{s}": c for (n, s), c in cnt.items()},
            "recorded_mix": {f"{n}|{s}": {c: sum(1 for _, ss, cc, _ in j.vehicles if ss == s and cc == c) for c in CLASSES}
                             for n, j in self.jd.items() for s in {v[1] for v in j.vehicles}},
            "shares": {f"{n}|{s}": {e: round(v, 3) for e, v in p.items()} for (n, s), p in self.shares.items()},
            "deficit": getattr(self, "deficit", {}),
            "plans": {n: [[s, a, g, y, b] for s, a, g, y, b in p] for n, p in self.plans.items()},
            "vehicles": len(self.vehicles),
        }


def load_messages(paths):
    out = []
    for p in paths:
        d = load_json(p)
        if isinstance(d, list):
            out += d
        elif isinstance(d, dict) and "junctions_data" in d:
            out += d["junctions_data"]
        else:
            out.append(d)
    return out
