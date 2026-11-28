"""
sumo_sim.kpis - SUMO measurements -> result messages in exactly the format of the Vissim worker.

Every key, its order, nesting and meaning follow vissim_queue_worker.Metrics / vissim_results_parser (definitions:
docs/VISSIM_INTEGRATION_GUIDE.md section 8; samples: docs/samples/). The values are measured the same way, on the
SUMO vehicle records instead of the Vissim ones:

  control delay      SUMO time loss from entering the approach road to leaving the junction; at the network
                     boundary from the vehicle's planned release (so waiting to enter the model counts)
  stops, standstill  each vehicle's speed every step: a stop when it comes to a standstill, again only after it drove
                     faster than 10 km/h (as the Vissim parser's stop_profile)
  arrivals on green  unimpeded arrival time at the stop line (actual stop-line time minus the time lost before it)
  queue              back of queue every second; at the boundary plus the vehicles still waiting to enter
  capacity           Indo-HCM 2017 width-based saturation flow x effective green / cycle (capacity_standards.py)
  corridors          the vehicles that drove the whole corridor (through movements), followed junction by junction
"""

import math
import statistics
import datetime

import capacity_standards as CAP          # read-only use of the shared capacity standards

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
CLASSES = ["two_wheeler", "car", "auto", "bus", "truck"]
MIN_SAT_HEADWAY_S = 15.0
DECEL_MARGIN_M = 30.0
LOS_ORDER = "ABCDEF"


# ---------------------------------------------------------------- helpers (as vissim_results_parser)
def _r(x, n=1):
    return round(x, n) if x is not None else None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def hcm_los(delay):
    if delay is None:
        return None
    for lim, los in ((10, "A"), (20, "B"), (35, "C"), (55, "D"), (80, "E")):
        if delay <= lim:
            return los
    return "F"


def hcm_arrival_type(rp):
    if rp is None:
        return None
    for lim, at in ((0.50, 1), (0.85, 2), (1.15, 3), (1.50, 4), (2.00, 5)):
        if rp <= lim:
            return at
    return 6


def urban_street_los(pct_ffs, oversaturated=False):
    if pct_ffs is None:
        return None
    if oversaturated:
        return "F"
    for lim, los in ((80, "A"), (67, "B"), (50, "C"), (40, "D"), (30, "E")):
        if pct_ffs > lim:
            return los
    return "F"


def worst_los(values):
    vals = [v for v in values if v]
    return max(vals, key=LOS_ORDER.index) if vals else None


def overlap(a, b, windows):
    return sum(max(0.0, min(b, w1) - max(a, w0)) for w0, w1 in windows)


def in_windows(t, windows):
    return any(w0 <= t <= w1 for w0, w1 in windows)


def pctl(vals, p):
    s = sorted(vals)
    return s[min(len(s) - 1, max(0, int(math.ceil(p / 100.0 * len(s))) - 1))]


def iso_ms(ms):
    try:
        return datetime.datetime.fromtimestamp(int(ms) / 1000.0, tz=IST).isoformat(timespec="seconds") if ms else None
    except (TypeError, ValueError, OSError):
        return None


def now_iso():
    return datetime.datetime.now(tz=IST).isoformat(timespec="seconds")


# ---------------------------------------------------------------- KPIs
class KPI:
    def __init__(self, cfg, net, dem, rec):
        self.cfg, self.net, self.dem, self.rec = cfg, net, dem, rec
        self.pcu = cfg.get("pcu_factors", {})
        self.cap_cfg = cfg.get("capacity", {})
        self.info = net.info["junctions"]
        self.step = rec.step
        self.sim_end = rec.end_t
        self.ext = float(self.cap_cfg.get("green_extension_s", 2.0))
        self.l1 = float(self.cap_cfg.get("startup_lost_time_s", 2.0))
        self.planned = {v["id"]: v for v in dem.vehicles}
        # vehicles still on an approach when the run ended
        self.records = list(rec.records)
        for vid, st in rec.state.items():
            tr = rec.trips.get(vid, {})
            self.records.append({"vid": vid, "cls": rec.vtype.get(vid, "car"), "arm": f"{st['arm'][0]}|{st['arm'][1]}",
                                 "t_in": st["t_in"], "zone_t": st["zone_t"], "stop_t": st["stop_t"], "t_out": None,
                                 "exit": None, "delay": tr.get("tl", st["tl_in"]) - st["tl_in"],
                                 "stopped_t": st["stopped_t"], "stops": st["stops"], "dist": 0.0, "complete": False,
                                 "tl_in": st["tl_in"], "dist_in": st["dist_in"], "tl_zone": st["tl_zone"],
                                 "dist_zone": st["dist_zone"], "tl_stop": st["tl_stop"], "dist_stop": st["dist_stop"],
                                 "tl_out": None, "dist_out": None, "d_stop_in": st["d_stop_in"], "v_free": st["v_free"]})
        for r in self.records:
            r["t_arr"] = self._t_arr(r)
        self.by_arm = {}
        for r in self.records:
            self.by_arm.setdefault(r["arm"], []).append(r)
        self.first_rec = {}                       # vehicle -> its first approach record
        for r in sorted(self.records, key=lambda r: r["t_in"]):
            self.first_rec.setdefault(r["vid"], r)
        self.stage_k = {}

    def _t_arr(self, r):
        """Unimpeded arrival at the stop line: the time it crossed it minus the time it lost before it."""
        if r["stop_t"] is not None and r["tl_stop"] is not None:
            return r["stop_t"] - max(0.0, r["tl_stop"] - r["tl_in"])
        return r["t_in"] + r["d_stop_in"] / max(1.0, r["v_free"])

    def window(self, n):
        return self.dem.windows[n]

    def window_of(self, names):
        ws = [self.dem.windows[n] for n in names if n in self.dem.windows]
        return (min(a for a, _ in ws), max(b for _, b in ws)) if ws else self.dem.measure

    # ---------------------------------------------------------------- signals
    def greens(self, n, s):
        """[(g0, g1, red, end)] of every green of the stage in the signal program."""
        return [(a, g, y, b) for st, a, g, y, b in self.dem.plans.get(n, []) if st == s]

    def eval_cycles(self, n, s, a, b):
        gs = self.greens(n, s)
        out = []
        for i, (g0, g1, red, end) in enumerate(gs):
            if a <= g0 <= b:
                nxt = gs[i + 1][0] if i + 1 < len(gs) else None
                out.append({"g0": g0, "g1": g1, "red": red, "cycle": (nxt - g0) if nxt is not None else None})
        return out

    def series(self, ser, a, b):
        return [x for x in ser if a <= x[0] <= b]

    # ---------------------------------------------------------------- stage
    def stage(self, n, s):
        a, b = self.window(n)
        hour = 3600.0 / max(1.0, b - a)
        key = f"{n}|{s}"
        arm = self.net.arms[(n, s)]
        st_info = self.info[n]["stages"][s]
        pcu = lambda c: float(self.pcu.get(c, 1.0))                     # noqa: E731
        recs = self.by_arm.get(key, [])
        notes = []
        moves = self.net.movements.get((n, s), [])
        free_to = next((m["to_stage"] for m in moves if m["free"]), None)
        boundary = (arm["kind"] == "external" or self.dem.mode == "exact"
                    or not (arm["neighbour"] and arm["neighbour"][0] in self.dem.jd))

        # ---- flows
        arr = [r for r in recs if r["zone_t"] is not None and a <= r["zone_t"] <= b]
        dis = [r for r in recs if r["stop_t"] is not None and a <= r["stop_t"] <= b]
        lat_ser = self.series(self.rec.pending_arm.get(key, []), a, b)
        lat_n = next((p for t, p in reversed(self.rec.pending_arm.get(key, [])) if t <= b), 0)
        if boundary:
            released = [v for v in self.dem.vehicles if v["origin"] == [n, s] and a <= v["zone_t"] <= b]
            cls = {c: sum(1 for v in released if v["type"] == c) for c in CLASSES}
            demand_veh = sum(cls.values())
            demand_pcu_h = sum(cls[c] * pcu(c) for c in CLASSES) * hour
        else:
            dem = [r for r in recs if a <= r["t_arr"] <= b]
            cls = {c: sum(1 for r in dem if r["cls"] == c) for c in CLASSES}
            demand_veh = len(dem) + lat_n
            ppv = (sum(pcu(r["cls"]) for r in dem) / len(dem)) if dem else 1.0
            demand_pcu_h = (sum(pcu(r["cls"]) for r in dem) + lat_n * ppv) * hour
        all_pcu = sum(pcu(r["cls"]) for r in dis)
        fl_share = (sum(pcu(r["cls"]) for r in dis if r["exit"] == free_to) / all_pcu) if (free_to and all_pcu) else 0.0
        v_sig = demand_pcu_h * (1.0 - fl_share)
        jd = self.dem.jd.get(n)
        rec_n = sum(1 for v in jd.recorded if v[1] == s) if jd else 0
        obs_vph = round(rec_n / (jd.window_end - jd.window_start) * 3600000.0, 1) if jd and rec_n else None

        # ---- signal timing
        cyc = self.eval_cycles(n, s, a, b)
        greens_disp = [(g0, g1) for g0, g1, _, _ in self.greens(n, s)]
        G = _mean([c["g1"] - c["g0"] for c in cyc])
        Y = _mean([c["red"] - c["g1"] for c in cyc])
        with_c = [c for c in cyc if c["cycle"]]
        gC = (sum(c["g1"] - c["g0"] for c in with_c) / sum(c["cycle"] for c in with_c)) if with_c else None
        C_s = _mean([c["cycle"] for c in with_c])
        stage_dur = [e - st for stg, st, _, _, e in self.dem.plans.get(n, [])
                     if stg == s and a - 0.5 <= st <= b and e < self.sim_end - 0.5]

        # ---- capacity
        w_app = CAP.approach_width_m(st_info, self.cap_cfg)
        S = CAP.saturation_flow(w_app, self.cap_cfg)
        g_eff = (G + self.ext - self.l1) if G is not None else None
        cap = S * g_eff / C_s if (g_eff and C_s) else None
        vc = v_sig / cap if cap else None

        # ---- per cycle: failures and green use (signalised discharges only)
        fails, used, green_cap = 0, 0.0, 0.0
        for c in cyc:
            used += sum(pcu(r["cls"]) for r in recs if r["stop_t"] is not None and c["g0"] <= r["stop_t"] <= c["red"]
                        and r["exit"] != free_to)
            queued = [r for r in recs if r["t_arr"] < c["g0"] and r["exit"] != free_to
                      and (r["stop_t"] is None or r["stop_t"] >= c["g0"])]
            pend0 = next((p for t, p in self.rec.pending_arm.get(key, []) if t >= c["g0"]), 0)
            fails += bool(any((r["stop_t"] or float("inf")) > c["red"] for r in queued) or (boundary and pend0 > 0))
            green_cap += S * (c["g1"] - c["g0"] + self.ext - self.l1) / 3600.0
        green_use_raw = 100.0 * used / green_cap if green_cap > 0 else None
        green_util = min(100.0, green_use_raw) if green_use_raw is not None else None

        # ---- control delay, stops, standstill of the vehicles arriving in the window
        censored, delays, profiles = 0, [], []
        meas = [r for r in recs if r["zone_t"] is not None and a <= r["zone_t"] <= b] if not boundary else \
            [r for r in recs if self.planned.get(r["vid"], {}).get("origin") == [n, s]
             and a <= self.planned[r["vid"]]["zone_t"] <= b and self.first_rec.get(r["vid"]) is r]
        for r in meas:
            wait = 0.0
            if boundary and self.first_rec.get(r["vid"]) is r:
                tr = self.rec.trips.get(r["vid"], {})
                wait = max(0.0, tr.get("depart", 0.0) - tr.get("planned", tr.get("depart", 0.0)))
            if r["complete"]:
                delays.append(r["delay"] + wait)
            else:
                delays.append(r["delay"] + wait)
                censored += 1
            prof = self.rec.stop_profile(r["vid"], r["t_in"], r["t_out"] or self.sim_end, armed=wait < 2.0)
            if prof is not None or wait >= 2.0:
                n_st, still = prof or (0, 0.0)
                profiles.append((n_st + (1 if wait >= 2.0 else 0), still + wait))
        if boundary:                    # released in the window but never entered the model: waited until the end
            entered = {r["vid"] for r in recs}
            for v in self.dem.vehicles:
                if v["origin"] == [n, s] and a <= v["zone_t"] <= b and v["id"] not in entered:
                    delays.append(max(0.0, self.sim_end - v["depart"]))
                    profiles.append((1, max(0.0, self.sim_end - v["depart"])))
                    censored += 1
        delay = _mean(delays)
        if censored:
            notes.append(f"{censored} vehicles had not passed the junction when the run ended: their delay counts until "
                         f"the end of the run (lower bound)")

        # ---- queue
        q = self.series(self.rec.queue.get(key, []), a, b)
        q_avg = _mean([x[1] for x in q])
        q_max = max((x[1] for x in q), default=None)
        q_veh = _mean([x[2] for x in q])
        beyond_max = max((p for _, p in lat_ser), default=0)
        beyond_avg = _mean([p for _, p in lat_ser]) or 0.0
        q_beyond = False
        if boundary and beyond_max:
            q_beyond = True
            sp = (q_avg / q_veh) if q_veh else None
            if sp and q_avg is not None and q_max is not None:
                q_avg, q_max = q_avg + beyond_avg * sp, q_max + beyond_max * sp
                notes.append(f"queue extends beyond the model edge: up to {beyond_max} vehicles waiting outside "
                             f"(avg {beyond_avg:.1f}), added at the measured {sp:.1f} m per queued vehicle")
            else:
                notes.append(f"queue extends beyond the model edge (up to {beyond_max} vehicles waiting outside): "
                             f"queue length is a lower bound")

        # ---- arrivals on green
        coverage = sum(self.net.edge_length.get(e, 0.0) for e in arm["in_edges"])
        n_arr = n_green = 0
        for r in recs:
            if a <= r["t_arr"] <= b and r["exit"] != free_to:
                n_arr += 1
                n_green += in_windows(r["t_arr"], greens_disp)
        queue_inside = q_max is not None and q_max <= coverage - DECEL_MARGIN_M and not lat_n
        aog = 100.0 * n_green / n_arr if (queue_inside and n_arr >= 20) else None
        if not queue_inside:
            notes.append("queue reaches the start of the measurement section (or the model edge): arrivals on green not "
                         "measurable" + ("" if boundary else " and control delay is a lower bound"))
        queue_full = q_max is not None and q_max >= coverage - 10.0
        if queue_full:
            notes.append("queue fills the modelled approach and continues beyond the model edge" + (
                " (delay and cycle failures include the vehicles waiting there)" if boundary else
                ": cycle failures are a lower bound"))
        if lat_n:
            notes.append(f"{lat_n} vehicles could not enter the model (demand above capacity); they are included in the demand")
        if vc is not None and vc > 1.5 and obs_vph:
            notes.append(f"recorded demand is {vc:.1f} x the capacity this approach width allows ({S:.0f} PCU/h x g/C "
                         f"{(g_eff or 0) / (C_s or 1):.2f}): check the ATCS count - a detection zone that counts queued "
                         f"vehicles again, or covers more than this approach, inflates it")
        rp = (aog / 100.0) / gC if (aog is not None and gC) else None

        # ---- stops / standstill
        if profiles:
            stops_pv = sum(p[0] for p in profiles) / len(profiles)
            stop_delay = sum(p[1] for p in profiles) / len(profiles)
        else:
            stops_pv, stop_delay = None, None

        # ---- free-left slip
        fl = None
        if free_to:
            fl_n = sum(1 for r in dis if r["exit"] == free_to)
            fl_recs = [r for r in recs if r["exit"] == free_to and r["complete"] and r["t_out"] is not None
                       and a <= r["t_out"] <= b]
            fl = {"to_stage": free_to, "vehicles": fl_n, "veh_h": _r(fl_n * hour),
                  "share_pct": _r(100.0 * fl_n / len(dis)) if dis else None,
                  "turning_share_used_pct": _r(100.0 * self.dem.shares.get((n, s), {}).get(free_to, 0.0)),
                  "avg_travel_time_s": _r(_mean([r["t_out"] - r["t_in"] for r in fl_recs])),
                  "avg_delay_s": _r(_mean([r["delay"] for r in fl_recs])), "trips_measured": len(fl_recs)}

        # ---- saturated queue discharge measured in SUMO (vehicles queued at the start of green)
        sat_pcu, sat_t = 0.0, 0.0
        for c in cyc:
            qd = sorted(r["stop_t"] for r in recs if r["t_arr"] < c["g0"] and r["exit"] != free_to
                        and r["stop_t"] is not None and c["g0"] <= r["stop_t"] <= c["red"])
            if len(qd) >= 4:
                ql = [r for r in recs if r["stop_t"] in qd]
                sat_pcu += sum(pcu(r["cls"]) for r in ql) - pcu(ql[0]["cls"])
                sat_t += qd[-1] - qd[0]
        disc = sat_pcu / sat_t * 3600.0 if sat_t >= MIN_SAT_HEADWAY_S else None

        emis = self.rec.ledger.arms([key], int(a), int(b)) if self.rec.ledger else None
        k = {
            "demand_vph": _r(demand_veh * hour), "demand_pcu_h": _r(demand_pcu_h, 0),
            "observed_arrivals_vph": obs_vph,
            "arrival_match_pct": _r(100.0 * demand_veh * hour / obs_vph) if obs_vph else None,
            "arrivals_vph": _r(len(arr) * hour), "vehicles_arrived": len(arr),
            "discharged_vph": _r(len(dis) * hour), "discharged_pcu_h": _r(all_pcu * hour, 0),
            "vehicles_discharged": len(dis), "modal_counts": cls,
            "free_left_share_pct": _r(100.0 * fl_share) if free_to else None,
            "green_s": _r(G), "amber_s": _r(Y), "cycle_s": _r(C_s), "green_to_cycle_ratio": _r(gC, 3),
            "avg_stage_duration_s": _r(_mean(stage_dur)), "stage_count": len(stage_dur),
            "observed_avg_stage_duration_s": _r(jd.avg_stage.get(s)) if jd else None,
            "approach_width_m": _r(w_app, 2), "saturation_flow_pcu_h": _r(S, 0),
            "effective_green_s": _r(g_eff), "capacity_pcu_h": _r(cap, 0), "vc_ratio": _r(vc, 2),
            "vissim_discharge_pcu_h": _r(disc, 0),
            "avg_control_delay_s": _r(delay), "delay_vehicles": len(delays),
            "delay_is_lower_bound": bool(censored) if boundary else not queue_inside,
            "los": "F" if (vc is not None and vc > 1.0) else hcm_los(delay),
            "avg_queue_m": _r(q_avg), "max_queue_m": _r(q_max), "avg_queued_vehicles": _r(q_veh),
            "queue_includes_beyond_edge": q_beyond,
            "vehicles_beyond_edge_max": beyond_max, "vehicles_beyond_edge_avg": _r(beyond_avg),
            "stops_per_vehicle": _r(stops_pv, 2), "stopped_delay_s": _r(stop_delay),
            "stops_is_lower_bound": False,
            "cycles_evaluated": len(cyc), "cycle_failures": fails,
            "cycle_failure_pct": _r(100.0 * fails / len(cyc)) if cyc else None,
            "cycle_failures_lower_bound": queue_full and not boundary,
            "green_utilization_pct": _r(green_util), "green_capacity_used_raw_pct": _r(green_use_raw),
            "arrivals_on_green_pct": _r(aog), "platoon_ratio": _r(rp, 2), "arrival_type": hcm_arrival_type(rp),
            "latent_vehicles": lat_n, "free_left_detail": fl, "emissions": emis, "notes": notes,
        }
        self.stage_k[key] = k
        return k

    # ---------------------------------------------------------------- junction
    def junction_k(self, n):
        stages = self.net.junctions[n]["stages"]
        a, b = self.window(n)
        ref = max(stages, key=lambda s: len(self.eval_cycles(n, s, a, b))) if stages else None
        clen = [c["cycle"] for c in self.eval_cycles(n, ref, a, b) if c["cycle"]] if ref else []
        C_j = _mean(clen)
        st = {s: self.stage(n, s) for s in stages}
        xs = list(st.values())
        n_d = sum(x["delay_vehicles"] for x in xs if x["avg_control_delay_s"] is not None)
        jd = (sum(x["avg_control_delay_s"] * x["delay_vehicles"] for x in xs if x["avg_control_delay_s"] is not None) / n_d
              if n_d else None)
        w = [(x["delay_vehicles"], x) for x in xs]
        n_w = sum(k for k, x in w if x["stopped_delay_s"] is not None)
        n_s = sum(k for k, x in w if x["stops_per_vehicle"] is not None)
        out = {"stages": st, "cycle_length_s": {"min": _r(min(clen)) if clen else None, "max": _r(max(clen)) if clen else None,
                                                "avg": _r(C_j), "cycles": len(clen)},
               "avg_control_delay_s": _r(jd), "los": hcm_los(jd), "delay_vehicles": n_d,
               "throughput_vph": _r(sum(x["discharged_vph"] or 0 for x in xs)),
               "throughput_pcu_h": _r(sum(x["discharged_pcu_h"] or 0 for x in xs), 0),
               "demand_vph": _r(sum(x["demand_vph"] or 0 for x in xs)),
               "demand_pcu_h": _r(sum(x["demand_pcu_h"] or 0 for x in xs), 0),
               "stopped_delay_s": _r(sum(k * x["stopped_delay_s"] for k, x in w if x["stopped_delay_s"] is not None) / n_w) if n_w else None,
               "stops_per_vehicle": _r(sum(k * x["stops_per_vehicle"] for k, x in w if x["stops_per_vehicle"] is not None) / n_s, 2) if n_s else None,
               "max_queue_m": max([x["max_queue_m"] for x in xs if x["max_queue_m"] is not None] or [None]),
               "cycle_failures": sum(x["cycle_failures"] for x in xs),
               "latent_vehicles": sum(x["latent_vehicles"] for x in xs)}
        if C_j and xs and all(x["saturation_flow_pcu_h"] and x["effective_green_s"] for x in xs):
            y = sum((x["demand_pcu_h"] or 0) * (1.0 - (x["free_left_share_pct"] or 0) / 100.0) / x["saturation_flow_pcu_h"] for x in xs)
            out["flow_ratio_sum"] = _r(y, 3)
            out["critical_vc_ratio"] = _r(y * C_j / sum(x["effective_green_s"] for x in xs), 2)
        else:
            out["flow_ratio_sum"] = out["critical_vc_ratio"] = None
        out["emissions"] = self.rec.ledger.arms([f"{n}|{s}" for s in stages], int(a), int(b)) if self.rec.ledger else None
        return out

    # ---------------------------------------------------------------- corridors
    def _best_move(self, n, sa=None, sb=None):
        cands = [(s, m) for (j, s), ms in self.net.movements.items() if j == n and (sa is None or s == sa)
                 for m in ms if (sb is None or m["to_stage"] == sb) and not m["free"]]
        if not cands:
            return None
        s, m = min(cands, key=lambda x: (x[1]["turn"] != "through", abs(x[1]["angle"])))
        return s, m["to_stage"]

    def _road_arms(self, A, B):
        """(A's arm towards B, B's arm from A) or None."""
        for (n, s), arm in self.net.arms.items():
            if n == A and arm["kind"] == "internal" and arm["neighbour"][0] == B:
                return s, arm["neighbour"][1]
        return None

    def _compass4(self, A, B):
        ja, jb = self.info[A], self.info[B]
        dx = (jb["longitude"] - ja["longitude"]) * math.cos(math.radians(ja["latitude"]))
        dy = jb["latitude"] - ja["latitude"]
        brg = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
        return ["northbound", "eastbound", "southbound", "westbound"][int(((brg + 45.0) % 360.0) // 90.0)]

    def _trip_metrics(self, trips):
        """trips: (tt, delay, dist, vid, t0, t1) -> travel statistics as the Vissim parser's _trip_metrics."""
        if not trips:
            return {"vehicles": 0}
        tt = [x[0] for x in trips]
        tt_m = _mean(tt)
        dist = _mean([x[2] for x in trips if x[2]])
        out = {"vehicles": len(trips), "distance_m": _r(dist), "avg_travel_time_s": _r(tt_m)}
        pairs = [(x[0], x[0] - x[1]) for x in trips if x[1] is not None and x[0] - x[1] > 0]
        if pairs:
            ideal = _mean([p[1] for p in pairs])
            out.update(free_flow_travel_time_s=_r(ideal), avg_delay_s=_r(_mean([p[0] - p[1] for p in pairs])),
                       travel_time_index=_r(tt_m / ideal, 2), speed_pct_of_free_flow=_r(100.0 * ideal / tt_m))
        out["avg_speed_kmh"] = _r(dist / tt_m * 3.6) if (dist and tt_m) else None
        if len(trips) >= 20:
            p95 = pctl(tt, 95)
            out.update(travel_time_p95_s=_r(p95), buffer_index=_r((p95 - tt_m) / tt_m, 2),
                       planning_time_index=_r(p95 / out["free_flow_travel_time_s"], 2) if out.get("free_flow_travel_time_s") else None)
        prof = [p for p in (self.rec.stop_profile(x[3], x[4], x[5]) for x in trips) if p is not None]
        if prof:
            out.update(stops_per_vehicle=_r(sum(p[0] for p in prof) / len(prof), 2),
                       stopped_delay_s=_r(sum(p[1] for p in prof) / len(prof)))
        return out

    def _road_edges(self, A, B):
        sa, sb = self._road_arms(A, B)
        return list(self.net.arms[(B, sb)]["in_edges"])

    def _crossing_length(self, n, sa, sb):
        """Length of the junction crossing from stage sa to the arm sb (SUMO internal lane)."""
        tl = self.net.junctions[n]["code"]
        lens = {l["id"]: l["length"] for l in self.net.internal_lanes}
        for L in self.net.tl_links.get(tl, {}).values():
            if L["stage"] == sa and L["to_stage"] == sb and L.get("via"):
                return lens.get(L["via"], 15.0)
        return 15.0

    def corridors_k(self):
        out = {}
        recs_by_vid = {}
        for r in self.records:
            recs_by_vid.setdefault(r["vid"], []).append(r)
        for v in recs_by_vid.values():
            v.sort(key=lambda r: r["t_in"])
        for cid, spec in (self.cfg.get("corridors") or {}).items():
            if cid.startswith("_") or not isinstance(spec, dict):
                continue
            names = list(spec.get("junctions") or [])
            if len(names) < 2 or not all(n in self.net.junctions and n in self.dem.jd for n in names):
                continue
            if any(self._road_arms(A, B) is None for A, B in zip(names, names[1:])):
                continue
            a, b = self.window_of(names)
            dirs = []
            for seq in (names, names[::-1]):
                a_out1 = self._road_arms(seq[0], seq[1])[0]
                mv0 = self._best_move(seq[0], sb=a_out1)
                a_in_n = self._road_arms(seq[-2], seq[-1])[1]
                mvn = self._best_move(seq[-1], sa=a_in_n)
                if not mv0 or not mvn:
                    continue
                moves = [(seq[0], mv0[0], mv0[1])]
                legs = []
                for k, (A, B) in enumerate(zip(seq, seq[1:]), start=1):
                    a_out, a_in = self._road_arms(A, B)
                    nxt = self._road_arms(B, seq[k + 1])[0] if k + 1 < len(seq) else None
                    mvB = self._best_move(B, sa=a_in, sb=nxt)
                    moves.append((B, a_in, mvB[1]))
                    con = next((c for c in self.net.info.get("connections", [])
                                if {c["from"], c["to"]} == {A, B}), {})
                    legs.append({"from_junction": A, "to_junction": B, "road_name": con.get("road_name"),
                                 "road_distance_m": con.get("distance_m"), "from_stage": moves[-2][1] if k > 1 else mv0[0],
                                 "up_move": moves[-2], "to_stage": a_in, "through": mvB[1]})
                # the corridor's own vehicles: these movements junction after junction
                trips = []
                if self.dem.mode != "exact":
                    for vid, rs in recs_by_vid.items():
                        for i in range(len(rs) - len(moves) + 1):
                            part = rs[i:i + len(moves)]
                            if all(p["arm"] == f"{j}|{sa}" and p["exit"] == sb and p["complete"]
                                   for p, (j, sa, sb) in zip(part, moves)):
                                if part[0]["zone_t"] is not None and a <= part[-1]["t_out"] <= b:
                                    trips.append(part)
                                break
                whole = [(p[-1]["t_out"] - p[0]["zone_t"], p[-1]["tl_out"] - p[0]["tl_zone"],
                          p[-1]["dist_out"] - p[0]["dist_zone"], p[0]["vid"], p[0]["zone_t"], p[-1]["t_out"])
                         for p in trips]
                trip = self._trip_metrics(whole) if self.dem.mode != "exact" else {"vehicles": None}
                # junctions passed
                path = []
                for (j, sa, sb) in moves:
                    sk = self.stage_k.get(f"{j}|{sa}", {})
                    path.append({"junction": j, "stage": sa, "vc_ratio": sk.get("vc_ratio"),
                                 "avg_control_delay_s": sk.get("avg_control_delay_s"), "los": sk.get("los")})
                # legs (roads)
                leg_out = []
                for i, lg in enumerate(legs):
                    A, B = lg["from_junction"], lg["to_junction"]
                    if self.dem.mode == "exact":
                        lrecs = [r for r in self.by_arm.get(f"{B}|{lg['to_stage']}", []) if r["exit"] == lg["through"]
                                 and r["complete"] and a <= r["t_out"] <= b]
                    else:
                        lrecs = [p[i + 1] for p in trips]
                    ltrips = [(r["t_out"] - r["t_in"], r["delay"], r["dist"], r["vid"], r["t_in"], r["t_out"]) for r in lrecs]
                    lk = dict(self._trip_metrics(ltrips))
                    notes = []
                    if self.dem.mode == "exact":
                        notes.append(f"exact replay: the travel time covers the road from the hand-over point to {B} and "
                                     f"junction {B}; vehicles on this road are {B}'s recorded arrivals")
                    stB = self.stage_k.get(f"{B}|{lg['to_stage']}", {})
                    if lk.get("speed_pct_of_free_flow") is not None:
                        lk["los"] = urban_street_los(lk["speed_pct_of_free_flow"], (stB.get("vc_ratio") or 0) > 1.0)
                    if 0 < len(lrecs) < 20:
                        notes.append("fewer than 20 corridor vehicles: no travel time percentiles")
                    # arrivals on green at B of these vehicles
                    greens_B = [(g0, g1) for g0, g1, _, _ in self.greens(B, lg["to_stage"])]
                    n_arr = sum(1 for r in lrecs if a <= r["t_arr"] <= b)
                    n_g = sum(1 for r in lrecs if a <= r["t_arr"] <= b and in_windows(r["t_arr"], greens_B))
                    road_len = sum(self.net.edge_length.get(e, 0.0) for e in self._road_edges(A, B))
                    qB = stB.get("max_queue_m")
                    ok = qB is not None and qB <= road_len - DECEL_MARGIN_M and n_arr >= 20
                    aog = 100.0 * n_g / n_arr if ok else None
                    if not ok:
                        notes.append("too few vehicles or the queue at the downstream junction fills the road: arrivals on "
                                     "green not measurable")
                    gC = stB.get("green_to_cycle_ratio")
                    rp = (aog / 100.0) / gC if (aog is not None and gC) else None
                    lk.update(arrivals_on_green_pct=_r(aog), platoon_ratio=_r(rp, 2), arrival_type=hcm_arrival_type(rp))
                    # green wave of the road: no stop from leaving A to leaving B
                    if self.dem.mode != "exact":
                        chk = [self.rec.stop_profile(p[i]["vid"], p[i]["t_out"], p[i + 1]["t_out"]) for p in trips]
                        chk = [c for c in chk if c is not None]
                        lk["green_wave_efficiency_pct"] = _r(100.0 * sum(c[0] == 0 for c in chk) / len(chk)) if chk else None
                    else:
                        lk["green_wave_efficiency_pct"] = None
                    # queue storage
                    qser = self.series(self.rec.queue.get(f"{B}|{lg['to_stage']}", []), a, b)
                    if qser:
                        qa, qm = _mean([x[1] for x in qser]), max(x[1] for x in qser)
                        lk.update(queue_storage_m=_r(road_len), avg_queue_m=_r(qa), max_queue_m=_r(qm),
                                  max_queue_storage_ratio=_r(qm / road_len, 2), avg_queue_storage_ratio=_r(qa / road_len, 2),
                                  time_queue_over_80pct_road_pct=_r(100.0 * sum(1 for x in qser if x[1] >= 0.8 * road_len) / len(qser)))
                    # progression between the stage at A feeding the road and B's approach
                    _, sa_up, _ = lg["up_move"]
                    ideal_v = [r["dist"] / (r["t_out"] - r["t_in"] - r["delay"]) for r in lrecs
                               if r["dist"] and (r["t_out"] - r["t_in"] - r["delay"]) > 0]
                    C_B = (self.dem.jd[B].cycle_s if B in self.dem.jd else None)
                    if ideal_v and C_B:
                        v_prog = statistics.median(ideal_v)
                        T = (self._crossing_length(A, sa_up, lg["up_move"][2]) + road_len) / v_prog
                        bands, offs, errs, a_green = [], [], [], []
                        greens_B_all = self.greens(B, lg["to_stage"])
                        for c in self.eval_cycles(A, sa_up, a, b):
                            if c["g1"] + T > self.sim_end:
                                continue
                            a_green.append(c["g1"] - c["g0"])
                            bands.append(overlap(c["g0"] + T, c["g1"] + T, greens_B))
                            nxt = [w[0] for w in greens_B_all if w[0] >= c["g0"]]
                            if nxt:
                                off = min(nxt) - c["g0"]
                                offs.append(off)
                                errs.append(abs(((off - T) + C_B / 2.0) % C_B - C_B / 2.0))
                        if bands:
                            lk["progression"] = {
                                "upstream_stage": sa_up, "downstream_stage": lg["to_stage"],
                                "progression_speed_kmh": _r(v_prog * 3.6), "progression_time_s": _r(T),
                                "ideal_offset_s": _r(T % C_B), "avg_offset_s": _r(_mean(offs)),
                                "avg_offset_error_s": _r(_mean(errs)), "avg_bandwidth_s": _r(_mean(bands)),
                                "bandwidth_pct_of_upstream_green": _r(100.0 * sum(bands) / sum(a_green)) if sum(a_green) else None,
                                "bandwidth_pct_of_cycle": _r(100.0 * _mean(bands) / C_B), "cycles": len(bands)}
                    lk["emissions"] = self.rec.ledger.links(self._road_edges(A, B), int(a), int(b)) if self.rec.ledger else None
                    lk["notes"] = notes
                    leg_out.append(dict(lg, **lk))
                # corridor vehicles at each junction
                if self.dem.mode != "exact":
                    for i, p in enumerate(path):
                        rs = [t[i] for t in trips]
                        prof = [x for x in (self.rec.stop_profile(r["vid"], r["t_in"], r["t_out"]) for r in rs) if x]
                        j, sa, _ = moves[i]
                        greens = [(g0, g1) for g0, g1, _, _ in self.greens(j, sa)]
                        arr_n = sum(1 for r in rs if r["stop_t"] is not None)
                        p.update(approach_avg_control_delay_s=p["avg_control_delay_s"], approach_los=p["los"],
                                 avg_control_delay_s=_r(_mean([r["delay"] for r in rs])),
                                 corridor_vehicles=len(rs),
                                 stops_per_vehicle=_r(sum(x[0] for x in prof) / len(prof), 2) if prof else None,
                                 stopped_delay_s=_r(sum(x[1] for x in prof) / len(prof)) if prof else None,
                                 passed_without_stop_pct=_r(100.0 * sum(x[0] == 0 for x in prof) / len(prof)) if prof else None,
                                 arrivals_on_green_pct=_r(100.0 * sum(1 for r in rs if r["stop_t"] is not None
                                                                      and in_windows(r["t_arr"], greens)) / arr_n) if arr_n else None)
                        p["los"] = hcm_los(p["avg_control_delay_s"])
                    # green wave / after the first signal
                    wave = [self.rec.stop_profile(p[0]["vid"], p[0]["t_out"], p[-1]["t_out"]) for p in trips]
                    wave = [w for w in wave if w is not None]
                    down_arr = sum(1 for t in trips for r in t[1:] if r["stop_t"] is not None)
                    down_g = sum(1 for t in trips for i, r in enumerate(t[1:], start=1) if r["stop_t"] is not None and
                                 in_windows(r["t_arr"], [(g0, g1) for g0, g1, _, _ in self.greens(moves[i][0], moves[i][1])]))
                    trip.update(green_wave_efficiency_pct=_r(100.0 * sum(w[0] == 0 for w in wave) / len(wave)) if wave else None,
                                green_wave_vehicles=len(wave),
                                arrivals_on_green_pct=_r(100.0 * down_g / down_arr) if down_arr else None)
                    after = [(p[-1]["t_out"] - p[0]["stop_t"], p[-1]["tl_out"] - p[0]["tl_stop"],
                              p[-1]["dist_out"] - p[0]["dist_stop"], p[0]["tl_stop"] - p[0]["tl_zone"])
                             for p in trips if p[0]["stop_t"] is not None and p[0]["tl_stop"] is not None]
                    run_d, run_t = sum(x[2] for x in after), sum(x[0] for x in after)
                    trip["end_to_end_speed_kmh"] = trip.get("avg_speed_kmh")
                    trip["avg_speed_kmh"] = _r(run_d / run_t * 3.6) if run_t > 0 else None
                    trip["end_to_end_delay_s"] = trip.get("avg_delay_s")
                    if after:
                        sig = _mean([max(0.0, x[1]) for x in after])
                        ff_rest = _mean([x[0] - x[1] for x in after])
                        tt_after = _mean([x[0] for x in after])
                        trip["avg_delay_s"] = _r(sig)
                        trip["entry_signal_delay_s"] = _r(max(0.0, (_mean([w[1] for w in whole]) or 0) - sig))
                        trip["free_flow_after_first_signal_s"] = _r(ff_rest)
                        trip["time_after_first_signal_s"] = _r(tt_after)
                        trip.update(end_to_end_travel_time_s=trip.get("avg_travel_time_s"),
                                    end_to_end_free_flow_travel_time_s=trip.get("free_flow_travel_time_s"),
                                    end_to_end_travel_time_index=trip.get("travel_time_index"),
                                    avg_travel_time_s=_r(tt_after), free_flow_travel_time_s=_r(ff_rest),
                                    travel_time_index=_r(tt_after / ff_rest, 2) if ff_rest else None)
                        trip["end_to_end_distance_m"] = trip.get("distance_m")
                        trip["distance_m"] = _r(run_d / len(after))
                    if wave:
                        trip.update(end_to_end_stops_per_vehicle=trip.get("stops_per_vehicle"),
                                    end_to_end_stopped_delay_s=trip.get("stopped_delay_s"),
                                    stops_per_vehicle=_r(sum(w[0] for w in wave) / len(wave), 2),
                                    stopped_delay_s=_r(sum(w[1] for w in wave) / len(wave)))
                    trip["_runs"] = (run_d, run_t)
                over = any((p["vc_ratio"] or 0) > 1.0 for p in path)
                if trip.get("speed_pct_of_free_flow") is not None:
                    trip["los"] = urban_street_los(trip["speed_pct_of_free_flow"], over)
                if trip.get("time_after_first_signal_s"):
                    trip["end_to_end_los"] = trip.get("los")
                    trip["speed_pct_of_free_flow"] = _r(100.0 * trip["free_flow_after_first_signal_s"]
                                                        / trip["time_after_first_signal_s"])
                    over = any((p["vc_ratio"] or 0) > 1.0 for p in path[1:])
                    trip["los"] = urban_street_los(trip["speed_pct_of_free_flow"], over)
                trip["oversaturated"] = over
                notes = []
                if self.dem.mode != "exact" and (trip.get("vehicles") or 0) < 20:
                    notes.append("fewer than 20 vehicles drove the whole corridor in this direction during the window")
                if self.dem.mode == "exact":
                    notes.append("no end-to-end trips in exact replay (roads split); see the legs")
                emis = (self.rec.ledger.links([e for lg in legs for e in self._road_edges(lg["from_junction"], lg["to_junction"])],
                                              int(a), int(b)) if self.rec.ledger else None)
                dirs.append({"direction": self._compass4(seq[0], seq[-1]), "from_junction": seq[0], "to_junction": seq[-1],
                             "junctions": seq, "entry_stage": mv0[0], "exit_stage": mvn[1], "trip": trip,
                             "junctions_passed": path, "legs": leg_out, "emissions": emis, "notes": notes})
            if dirs:
                out[cid] = self._cumulative(cid, spec, names, dirs, a, b)
        return out

    def _cumulative(self, cid, spec, names, dirs, a, b):
        tot = sum((x["trip"].get("vehicles") or 0) for x in dirs)

        def wavg(key):
            pairs = [(x["trip"].get(key), x["trip"].get("vehicles") or 0) for x in dirs if x["trip"].get(key) is not None]
            n = sum(p[1] for p in pairs)
            return sum(v * w for v, w in pairs) / n if n else None

        def ratio_of_sums(num, den):
            xs = [(t.get("vehicles") or 0, t[num], t[den]) for t in (x["trip"] for x in dirs)
                  if t.get(num) is not None and t.get(den)]
            d = sum(n * q for n, _, q in xs)
            return sum(n * p for n, p, _ in xs) / d if d else None

        def e2e(key):
            full = "end_to_end_" + key.replace("avg_travel_time_s", "travel_time_s")
            for x in dirs:
                t = x["trip"]
                if t.get(full) is not None:
                    t["_e2e_" + key] = t[full]
                elif t.get(key) is not None:
                    t["_e2e_" + key] = t[key]
            return "_e2e_" + key

        sms = ratio_of_sums(e2e("distance_m"), e2e("avg_travel_time_s"))
        e2e_cum = {"end_to_end_travel_time_s": _r(wavg(e2e("avg_travel_time_s"))),
                   "end_to_end_travel_time_index": _r(ratio_of_sums(e2e("avg_travel_time_s"), e2e("free_flow_travel_time_s")), 2),
                   "end_to_end_stops_per_vehicle": _r(wavg(e2e("stops_per_vehicle")), 2),
                   "end_to_end_stopped_delay_s": _r(wavg(e2e("stopped_delay_s")))}
        runs = [x["trip"].pop("_runs") for x in dirs if "_runs" in x["trip"]]
        for x in dirs:
            for k in [k for k in x["trip"] if k.startswith("_e2e_")]:
                del x["trip"][k]
        run_t = sum(t for _, t in runs)
        cum = {"vehicles": tot or None, "avg_travel_time_s": _r(wavg("avg_travel_time_s")), **e2e_cum,
               "avg_delay_s": _r(wavg("avg_delay_s")), "entry_signal_delay_s": _r(wavg("entry_signal_delay_s")),
               "end_to_end_delay_s": _r(wavg("end_to_end_delay_s")),
               "avg_speed_kmh": _r(sum(d for d, _ in runs) / run_t * 3.6) if runs and run_t > 0
               else (_r(sms * 3.6) if sms and not runs else None),
               "end_to_end_speed_kmh": _r(sms * 3.6) if sms else None,
               "travel_time_index": _r(ratio_of_sums("avg_travel_time_s", "free_flow_travel_time_s"), 2),
               "stops_per_vehicle": _r(wavg("stops_per_vehicle"), 2), "stopped_delay_s": _r(wavg("stopped_delay_s")),
               "total_delay_veh_h": _r(sum((x["trip"].get("end_to_end_delay_s", x["trip"].get("avg_delay_s")) or 0)
                                           * (x["trip"].get("vehicles") or 0) for x in dirs) / 3600.0, 2) if tot else None,
               "end_to_end_los": worst_los(x["trip"].get("end_to_end_los", x["trip"].get("los")) for x in dirs)}
        pct_all = ratio_of_sums("free_flow_after_first_signal_s", "time_after_first_signal_s")
        cum["speed_pct_of_free_flow"] = _r(100.0 * pct_all) if pct_all else None
        cum["worst_direction_los"] = worst_los(x["trip"].get("los") for x in dirs)
        cum["los"] = (urban_street_los(cum["speed_pct_of_free_flow"], any(x["trip"].get("oversaturated") for x in dirs))
                      if pct_all else cum["end_to_end_los"])
        legs_all = [lg for x in dirs for lg in x["legs"]]
        aogs = [(lg.get("arrivals_on_green_pct"), lg.get("vehicles") or 0) for lg in legs_all if lg.get("arrivals_on_green_pct") is not None]
        cum["arrivals_on_green_pct"] = _r(sum(p * n for p, n in aogs) / sum(n for _, n in aogs)) if aogs and sum(n for _, n in aogs) else None
        if any(x["trip"].get("green_wave_vehicles") is not None for x in dirs):
            cum["arrivals_on_green_pct"] = _r(wavg("arrivals_on_green_pct"))
            gw = [(x["trip"]["green_wave_efficiency_pct"], x["trip"]["green_wave_vehicles"]) for x in dirs
                  if x["trip"].get("green_wave_efficiency_pct") is not None and x["trip"].get("green_wave_vehicles")]
            cum["green_wave_efficiency_pct"] = _r(sum(p * n for p, n in gw) / sum(n for _, n in gw)) if gw else None
            cum["green_wave_vehicles"] = sum(x["trip"].get("green_wave_vehicles") or 0 for x in dirs)
        edges = [e for lg in legs_all for e in self._road_edges(lg["from_junction"], lg["to_junction"])]
        cum["emissions"] = self.rec.ledger.links(edges, int(a), int(b)) if self.rec.ledger else None
        return {"corridor_id": cid, "name": spec.get("name"), "junctions": names, "cumulative": cum, "directions": dirs}

    # ---------------------------------------------------------------- network
    def network_k(self, junctions_k):
        m0 = self.dem.measure[0]
        trips = [(vid, t) for vid, t in self.rec.trips.items() if t.get("arrival", self.sim_end) >= m0]
        done = [(vid, t) for vid, t in trips if "arrival" in t]
        tt = [t["arrival"] - t["depart"] for _, t in done]
        prof = [p for p in (self.rec.stop_profile(vid, t["depart"], t["arrival"]) for vid, t in done) if p]
        pend_end = self.rec.pending[-1][1] if self.rec.pending else 0
        latent_wait = sum(max(0.0, self.sim_end - v["depart"]) for v in self.dem.vehicles if v["id"] not in self.rec.trips)
        latent_wait += sum(max(0.0, t["depart"] - t["planned"]) for _, t in trips)
        n_meas = sum(j["delay_vehicles"] for j in junctions_k.values() if j["avg_control_delay_s"] is not None)
        jd = (sum(j["avg_control_delay_s"] * j["delay_vehicles"] for j in junctions_k.values()
                  if j["avg_control_delay_s"] is not None) / n_meas) if n_meas else None
        stages = [(n, s, sd) for n, j in junctions_k.items() for s, sd in j["stages"].items() if sd["vc_ratio"] is not None]
        hv = max(stages, key=lambda x: x[2]["vc_ratio"], default=None)
        hd = max(((n, j) for n, j in junctions_k.items() if j["avg_control_delay_s"] is not None),
                 key=lambda x: x[1]["avg_control_delay_s"], default=None)
        # data quality: recorded vs simulated vehicles at the ATCS zones, boundary and internal approaches
        b_rec = b_sim = b_cls = i_rec = i_sim = 0
        offsets = []
        for n, j in self.dem.jd.items():
            a, b = self.window(n)
            for s in self.net.junctions[n]["stages"]:
                arm = self.net.arms[(n, s)]
                internal = arm["kind"] == "internal" and arm["neighbour"][0] in self.dem.jd and self.dem.mode != "exact"
                rec_cls = {c: 0 for c in CLASSES}
                for t, ss, c, _ in j.vehicles:
                    if ss == s and j.window_start <= t <= j.window_end:
                        rec_cls[c] += 1
                sim = [r for r in self.by_arm.get(f"{n}|{s}", []) if r["zone_t"] is not None and a <= r["zone_t"] <= b]
                sim_cls = {c: sum(1 for r in sim if r["cls"] == c) for c in CLASSES}
                if internal:
                    i_rec += sum(rec_cls.values())
                    i_sim += len(sim)
                else:
                    b_rec += sum(rec_cls.values())
                    b_sim += len(sim)
                    b_cls += sum(min(rec_cls[c], sim_cls[c]) for c in CLASSES)
                    for r in sim:
                        p = self.planned.get(r["vid"])
                        if p and p["origin"] == [n, s] and p["kind"] == "recorded":
                            offsets.append(abs(r["zone_t"] - p["zone_t"]))
        sat = [(sd["vissim_discharge_pcu_h"], sd["saturation_flow_pcu_h"]) for j in junctions_k.values()
               for sd in j["stages"].values() if sd["vissim_discharge_pcu_h"] and sd["saturation_flow_pcu_h"]]
        return {
            "vehicles_arrived": len(done), "vehicles_in_network_at_end": self.rec.in_network_at_end,
            "latent_vehicles_total": pend_end,
            "avg_delay_s": _r(_mean([t.get("tl", 0.0) for _, t in done])),
            "avg_standstill_s": _r(_mean([p[1] for p in prof])),
            "stops_per_vehicle": _r(_mean([p[0] for p in prof]), 2), "total_stops": sum(p[0] for p in prof),
            "avg_speed_kmh": _r(sum(t.get("dist", 0.0) for _, t in done) / sum(tt) * 3.6) if tt and sum(tt) > 0 else None,
            "total_travel_time_veh_h": _r(sum(tt) / 3600.0, 2),
            "total_delay_veh_h": _r(sum(t.get("tl", 0.0) for _, t in done) / 3600.0, 2),
            "total_standstill_veh_h": _r(sum(p[1] for p in prof) / 3600.0, 2),
            "total_distance_km": _r(sum(t.get("dist", 0.0) for _, t in done) / 1000.0),
            "latent_delay_veh_h": _r(latent_wait / 3600.0, 2),
            "emissions": self.rec.ledger.network(int(self.dem.measure[0]), int(self.dem.measure[1])) if self.rec.ledger else None,
            "avg_control_delay_s": _r(jd), "los": hcm_los(jd), "vehicles_measured": n_meas,
            "highest_vc_approach": {"junction": hv[0], "stage": hv[1], "vc_ratio": hv[2]["vc_ratio"]} if hv else None,
            "highest_delay_junction": {"junction": hd[0], "avg_control_delay_s": hd[1]["avg_control_delay_s"]} if hd else None,
            "vehicle_match": {"input_vehicles": b_rec, "vissim_vehicles": b_sim, "matched_by_class": b_cls,
                              "match_pct": _r(100.0 * b_cls / b_rec) if b_rec else None,
                              "median_time_offset_s": _r(statistics.median(offsets)) if offsets else None,
                              "internal_recorded_vehicles": i_rec or None, "internal_vissim_vehicles": i_sim or None,
                              "internal_match_pct": _r(100.0 * i_sim / i_rec) if i_rec else None},
            "vehicles_removed_lane_change": self.rec.teleports,
            "approaches_with_standing_queues": len(sat),
            "discharge_ratio": _r(_mean([d / s for d, s in sat]), 2) if sat else None,
        }

    def compute(self):
        js = {n: self.junction_k(n) for n in self.net.names if n in self.dem.jd}
        return {"junctions": js, "corridors": self.corridors_k(), "network": self.network_k(js)}


# ---------------------------------------------------------------- messages (vissim_queue_worker.Metrics format)
class Messages:
    def __init__(self, cfg, net, dem, k, request_id, warnings):
        self.cfg, self.net, self.dem, self.k = cfg, net, dem, k
        self.rid, self.warnings = request_id, warnings
        self.inputs = {n: {"junction_id": j.msg.get("junction_id"), "simulation_id": j.msg.get("simulation_id"),
                           "junction_controller_id": j.msg.get("junction_controller_id"),
                           "window_start": iso_ms(j.window_start), "window_end": iso_ms(j.window_end)}
                       for n, j in dem.jd.items()}
        self.ts = now_iso()

    def jid(self, n):
        return (self.inputs.get(n) or {}).get("junction_id")

    def ref(self, n):
        return {"junction_id": self.jid(n), "junction": n}

    def controller(self, n):
        cid = (self.inputs.get(n) or {}).get("junction_controller_id")
        return {"junction_controller_id": cid} if cid else {}

    def window(self, names):
        ins = [self.inputs[n] for n in names if n in self.inputs]
        s, e = [i["window_start"] for i in ins if i.get("window_start")], [i["window_end"] for i in ins if i.get("window_end")]
        return {"start": min(s) if s else None, "end": max(e) if e else None}

    def atcs_corridor_id(self, cid):
        c = (self.cfg.get("corridors") or {}).get(cid)
        ids = c.get("atcs_corridor_ids") if isinstance(c, dict) else None
        return ids[0] if ids else cid

    def network(self):
        net = self.k["network"]
        vm = net["vehicle_match"]
        hv, hd = net.get("highest_vc_approach"), net.get("highest_delay_junction")
        return {
            "vehicles_completed": net["vehicles_arrived"], "vehicles_in_network_at_end": net["vehicles_in_network_at_end"],
            "vehicles_unable_to_enter": net["latent_vehicles_total"], "avg_delay_s": net["avg_delay_s"],
            "stopped_delay_s": net["avg_standstill_s"], "stops_per_vehicle": net["stops_per_vehicle"],
            "avg_speed_kmh": net["avg_speed_kmh"], "total_travel_time_veh_hours": net["total_travel_time_veh_h"],
            "total_delay_veh_hours": net["total_delay_veh_h"], "total_stopped_delay_veh_hours": net["total_standstill_veh_h"],
            "total_stops": net["total_stops"], "total_distance_veh_km": net["total_distance_km"],
            "unable_to_enter_delay_veh_hours": net["latent_delay_veh_h"], "emissions": net["emissions"],
            "junction_avg_delay_s": net["avg_control_delay_s"], "junction_los": net["los"],
            "junction_delay_vehicles_measured": net["vehicles_measured"],
            "bottleneck_approach": dict(self.ref(hv["junction"]), stage=hv["stage"], vc_ratio=hv["vc_ratio"]) if hv else None,
            "bottleneck_junction": dict(self.ref(hd["junction"]), avg_delay_s=hd["avg_control_delay_s"],
                                        los=self.k["junctions"][hd["junction"]]["los"]) if hd else None,
            "data_quality": {
                "boundary_recorded_vehicles": vm["input_vehicles"], "boundary_simulated_vehicles": vm["vissim_vehicles"],
                "boundary_matched_by_class": vm["matched_by_class"], "boundary_match_pct": vm["match_pct"],
                "boundary_median_time_offset_s": vm["median_time_offset_s"],
                "internal_recorded_vehicles": vm["internal_recorded_vehicles"],
                "internal_simulated_vehicles": vm["internal_vissim_vehicles"], "internal_match_pct": vm["internal_match_pct"],
                "vehicles_removed_lane_change": net["vehicles_removed_lane_change"],
                "approaches_with_standing_queues": net["approaches_with_standing_queues"],
                "discharge_to_saturation_flow_ratio": net["discharge_ratio"]}}

    def junction(self, n):
        jk = self.k["junctions"][n]
        cl = jk["cycle_length_s"]
        qs = [sd["avg_queue_m"] for sd in jk["stages"].values() if sd["avg_queue_m"] is not None]
        avg_q = round(sum(qs) / len(qs), 1) if qs else None
        fls = [sd["free_left_detail"]["veh_h"] for sd in jk["stages"].values() if sd.get("free_left_detail")]
        out = {
            "demand_veh_h": jk["demand_vph"], "demand_pcu_h": jk["demand_pcu_h"],
            "throughput_veh_h": jk["throughput_vph"], "throughput_pcu_h": jk["throughput_pcu_h"],
            "avg_delay_s": jk["avg_control_delay_s"], "los": jk["los"],
            "stopped_delay_s": jk["stopped_delay_s"], "stops_per_vehicle": jk["stops_per_vehicle"],
            "vc_ratio": jk["critical_vc_ratio"], "flow_ratio_sum": jk["flow_ratio_sum"],
            "avg_queue_length": avg_q, "avg_queue_length_m": avg_q, "max_queue_length_m": jk["max_queue_m"],
            "cycle_s": cl["avg"], "cycle_min_s": cl["min"], "cycle_max_s": cl["max"], "cycles": cl["cycles"],
            "cycle_failures": jk["cycle_failures"], "vehicles_unable_to_enter": jk["latent_vehicles"],
            "free_left_veh_h": _r(sum(f or 0 for f in fls)) if fls else None,
            "emissions": jk["emissions"],
        }
        out["stages"] = [self.stage(n, s, sd) for s, sd in jk["stages"].items()]
        return out

    def stage(self, n, s, sd):
        st = self.net.info["junctions"][n]["stages"][s]
        fd = sd.get("free_left_detail")
        to_road = (self.net.info["junctions"][n]["stages"].get((fd or {}).get("to_stage") or "", {}) or {}).get("road_name")
        osm = st.get("osm") or {}
        return {
            "stage": s, "approach": osm.get("compass") or st.get("approach_direction"), "road": st.get("road_name"),
            "lanes": st.get("inbound_lanes"), "approach_width_m": sd["approach_width_m"],
            "demand_veh_h": sd["demand_vph"], "demand_pcu_h": sd["demand_pcu_h"],
            "recorded_veh_h": sd["observed_arrivals_vph"], "arrival_match_pct": sd["arrival_match_pct"],
            "arrivals_veh_h": sd["arrivals_vph"], "vehicles_arrived": sd["vehicles_arrived"],
            "throughput_veh_h": sd["discharged_vph"], "throughput_pcu_h": sd["discharged_pcu_h"],
            "vehicles_discharged": sd["vehicles_discharged"], "vehicle_mix": sd["modal_counts"],
            "green_s": sd["green_s"], "effective_green_s": sd["effective_green_s"], "amber_s": sd["amber_s"],
            "cycle_s": sd["cycle_s"], "green_ratio": sd["green_to_cycle_ratio"],
            "avg_stage_duration_s": sd["avg_stage_duration_s"],
            "recorded_stage_duration_s": sd["observed_avg_stage_duration_s"], "stage_count": sd["stage_count"],
            "saturation_flow_pcu_h": sd["saturation_flow_pcu_h"],
            "simulated_saturation_flow_pcu_h": sd["vissim_discharge_pcu_h"],
            "capacity_pcu_h": sd["capacity_pcu_h"], "vc_ratio": sd["vc_ratio"],
            "green_utilization_pct": sd["green_utilization_pct"],
            "green_capacity_used_pct": sd["green_capacity_used_raw_pct"],
            "avg_delay_s": sd["avg_control_delay_s"], "los": sd["los"],
            "stopped_delay_s": sd["stopped_delay_s"], "stops_per_vehicle": sd["stops_per_vehicle"],
            "delay_vehicles_measured": sd["delay_vehicles"],
            "avg_queue_length": sd["avg_queue_m"], "avg_queue_length_m": sd["avg_queue_m"],
            "max_queue_length_m": sd["max_queue_m"], "avg_queued_vehicles": sd["avg_queued_vehicles"],
            "queued_beyond_model_edge_max": sd["vehicles_beyond_edge_max"],
            "queued_beyond_model_edge_avg": sd["vehicles_beyond_edge_avg"],
            "cycles": sd["cycles_evaluated"], "cycle_failures": sd["cycle_failures"],
            "cycle_failure_pct": sd["cycle_failure_pct"], "vehicles_unable_to_enter": sd["latent_vehicles"] or 0,
            "arrivals_on_green_pct": sd["arrivals_on_green_pct"], "platoon_ratio": sd["platoon_ratio"],
            "arrival_type": sd["arrival_type"], "emissions": sd["emissions"],
            "free_left": {"to_stage": fd["to_stage"], "to_road": to_road, "type": st.get("free_left_type"),
                          "vehicles": fd["vehicles"], "flow_veh_h": fd["veh_h"], "share_of_approach_pct": fd["share_pct"],
                          "share_of_approach_pcu_pct": sd["free_left_share_pct"],
                          "turning_share_used_pct": fd["turning_share_used_pct"],
                          "avg_travel_time_s": fd["avg_travel_time_s"], "avg_delay_s": fd["avg_delay_s"],
                          "trips_measured": fd["trips_measured"]} if fd else None,
            "delay_is_lower_bound": sd["delay_is_lower_bound"], "stops_is_lower_bound": sd["stops_is_lower_bound"],
            "cycle_failures_is_lower_bound": sd["cycle_failures_lower_bound"],
            "queue_includes_beyond_edge": sd["queue_includes_beyond_edge"],
            "notes": sd["notes"] or [],
            "saturation": sd["vc_ratio"], "avg_flow_rate": sd["arrivals_vph"], "avg_stopped_delay": sd["stopped_delay_s"],
        }

    def corridor(self, cid, ck):
        cum = ck["cumulative"]
        jks = [self.k["junctions"].get(n) or {} for n in ck["junctions"]]
        queued = [sd.get("avg_queued_vehicles") for jk in jks for sd in (jk.get("stages") or {}).values()
                  if sd.get("avg_queued_vehicles") is not None]
        pcu = [jk.get("demand_pcu_h") for jk in jks if jk.get("demand_pcu_h") is not None]
        vc = [jk.get("critical_vc_ratio") for jk in jks if jk.get("critical_vc_ratio") is not None]
        los = cum.get("los")
        return {"corridor_id": self.atcs_corridor_id(cid), "corridor": ck.get("name"),
                "junctions": [self.ref(n) for n in ck["junctions"]],
                "both_directions": {
                    "queued_vehicles": round(sum(queued), 1) if queued else None,
                    "combined_pcu_demand": round(sum(pcu), 1) if pcu else None,
                    "saturation": max(vc) if vc else None, "vc_ratio": max(vc) if vc else None,
                    "travel_time_sec": cum.get("avg_travel_time_s"),
                    "flow_status": {"A": "free", "B": "stable", "C": "stable", "D": "heavy", "E": "congested",
                                    "F": "congested"}.get(str(los or "")[:1].upper()),
                    "vehicles": cum.get("vehicles"), "travel_time_s": cum.get("avg_travel_time_s"),
                    "end_to_end_travel_time_s": cum.get("end_to_end_travel_time_s", cum.get("avg_travel_time_s")),
                    "travel_time_index": cum.get("travel_time_index"), "avg_speed_kmh": cum.get("avg_speed_kmh"),
                    "end_to_end_travel_time_index": cum.get("end_to_end_travel_time_index", cum.get("travel_time_index")),
                    "end_to_end_stops_per_vehicle": cum.get("end_to_end_stops_per_vehicle", cum.get("stops_per_vehicle")),
                    "end_to_end_stopped_delay_s": cum.get("end_to_end_stopped_delay_s", cum.get("stopped_delay_s")),
                    "end_to_end_speed_kmh": cum.get("end_to_end_speed_kmh"),
                    "avg_delay_s": cum.get("avg_delay_s"), "entry_signal_delay_s": cum.get("entry_signal_delay_s"),
                    "end_to_end_delay_s": cum.get("end_to_end_delay_s"), "stopped_delay_s": cum.get("stopped_delay_s"),
                    "stops_per_vehicle": cum.get("stops_per_vehicle"), "total_delay_veh_hours": cum.get("total_delay_veh_h"),
                    "los": cum.get("los"), "speed_pct_of_free_flow": cum.get("speed_pct_of_free_flow"),
                    "worst_direction_los": cum.get("worst_direction_los"), "end_to_end_los": cum.get("end_to_end_los"),
                    "arrivals_on_green_pct": cum.get("arrivals_on_green_pct"),
                    "green_band_s": self._vw(ck, lambda lg: (lg.get("progression") or {}).get("avg_bandwidth_s")),
                    "green_wave_efficiency_pct": cum.get("green_wave_efficiency_pct"),
                    "signal_band_efficiency_pct": self._vw(ck, lambda lg: (lg.get("progression") or {}).get("bandwidth_pct_of_upstream_green")),
                    "emissions": cum.get("emissions")},
                "directions": [self.direction(d) for d in ck["directions"]]}

    @staticmethod
    def _vw(ck_or_dir, value):
        legs = [lg for d in ck_or_dir["directions"] for lg in d["legs"]] if "directions" in ck_or_dir else ck_or_dir["legs"]
        pairs = [(v, lg.get("vehicles") or 0) for lg in legs for v in [value(lg)] if v is not None]
        n = sum(w for _, w in pairs)
        return _r(sum(v * w for v, w in pairs) / n) if n else None

    def direction(self, d):
        t = d["trip"]
        n = t.get("vehicles")
        dl = t.get("avg_delay_s")
        dl_all = t.get("end_to_end_delay_s", dl)
        q = [((self.k["junctions"].get(p["junction"]) or {}).get("stages") or {}).get(p["stage"], {}).get("avg_queued_vehicles")
             for p in d["junctions_passed"]]
        q = [x for x in q if x is not None]
        own = t.get("green_wave_vehicles") is not None
        return {
            "direction": d["direction"],
            "from_junction_id": self.jid(d["from_junction"]), "from_junction": d["from_junction"],
            "to_junction_id": self.jid(d["to_junction"]), "to_junction": d["to_junction"],
            "entry_stage": d["entry_stage"], "exit_stage": d["exit_stage"],
            "length_m": t.get("distance_m"), "end_to_end_length_m": t.get("end_to_end_distance_m", t.get("distance_m")),
            "vehicles": n, "queued_vehicles": round(sum(q), 1) if q else None,
            "travel_time_s": t.get("avg_travel_time_s"), "free_flow_travel_time_s": t.get("free_flow_travel_time_s"),
            "end_to_end_travel_time_s": t.get("end_to_end_travel_time_s", t.get("avg_travel_time_s")),
            "end_to_end_travel_time_index": t.get("end_to_end_travel_time_index", t.get("travel_time_index")),
            "travel_time_p95_s": t.get("travel_time_p95_s"), "travel_time_index": t.get("travel_time_index"),
            "buffer_index": t.get("buffer_index"), "planning_time_index": t.get("planning_time_index"),
            "speed_pct_of_free_flow": t.get("speed_pct_of_free_flow"),
            "avg_speed_kmh": t.get("avg_speed_kmh"), "end_to_end_speed_kmh": t.get("end_to_end_speed_kmh"),
            "avg_delay_s": dl, "entry_signal_delay_s": t.get("entry_signal_delay_s"), "end_to_end_delay_s": dl_all,
            "stopped_delay_s": t.get("stopped_delay_s"), "stops_per_vehicle": t.get("stops_per_vehicle"),
            "end_to_end_stopped_delay_s": t.get("end_to_end_stopped_delay_s", t.get("stopped_delay_s")),
            "end_to_end_stops_per_vehicle": t.get("end_to_end_stops_per_vehicle", t.get("stops_per_vehicle")),
            "total_delay_veh_hours": round(dl_all * n / 3600.0, 2) if (dl_all is not None and n) else None,
            "los": t.get("los"), "end_to_end_los": t.get("end_to_end_los"),
            "arrivals_on_green_pct": t.get("arrivals_on_green_pct") if own else self._vw(d, lambda lg: lg.get("arrivals_on_green_pct")),
            "green_wave_efficiency_pct": t.get("green_wave_efficiency_pct") if own else self._vw(d, lambda lg: lg.get("green_wave_efficiency_pct")),
            "green_band_s": self._vw(d, lambda lg: (lg.get("progression") or {}).get("avg_bandwidth_s")),
            "signal_band_efficiency_pct": self._vw(d, lambda lg: (lg.get("progression") or {}).get("bandwidth_pct_of_upstream_green")),
            "emissions": d["emissions"],
            "junctions_passed": [dict(self.ref(p["junction"]), stage=p["stage"], vc_ratio=p["vc_ratio"],
                                      corridor_vehicles=p.get("corridor_vehicles"),
                                      avg_delay_s=p.get("avg_control_delay_s"), los=p.get("los"),
                                      stopped_delay_s=p.get("stopped_delay_s"), stops_per_vehicle=p.get("stops_per_vehicle"),
                                      passed_without_stop_pct=p.get("passed_without_stop_pct"),
                                      arrivals_on_green_pct=p.get("arrivals_on_green_pct"),
                                      approach_avg_delay_s=p.get("approach_avg_control_delay_s", p.get("avg_control_delay_s")),
                                      approach_los=p.get("approach_los", p.get("los")))
                                 for p in d["junctions_passed"]],
            "roads": [self.road(lg) for lg in d["legs"]],
            "notes": d["notes"] or []}

    def road(self, lg):
        pr = lg.get("progression") or {}
        return {
            "from_junction_id": self.jid(lg["from_junction"]), "from_junction": lg["from_junction"],
            "to_junction_id": self.jid(lg["to_junction"]), "to_junction": lg["to_junction"],
            "road": lg.get("road_name"), "length_m": lg.get("road_distance_m"),
            "from_stage": pr.get("upstream_stage"), "to_stage": lg.get("to_stage"),
            "vehicles": lg.get("vehicles"),
            "travel_time_s": lg.get("avg_travel_time_s"), "free_flow_travel_time_s": lg.get("free_flow_travel_time_s"),
            "travel_time_p95_s": lg.get("travel_time_p95_s"), "travel_time_index": lg.get("travel_time_index"),
            "buffer_index": lg.get("buffer_index"), "planning_time_index": lg.get("planning_time_index"),
            "speed_pct_of_free_flow": lg.get("speed_pct_of_free_flow"), "avg_speed_kmh": lg.get("avg_speed_kmh"),
            "avg_delay_s": lg.get("avg_delay_s"), "stopped_delay_s": lg.get("stopped_delay_s"),
            "stops_per_vehicle": lg.get("stops_per_vehicle"), "los": lg.get("los"),
            "arrivals_on_green_pct": lg.get("arrivals_on_green_pct"), "platoon_ratio": lg.get("platoon_ratio"),
            "arrival_type": lg.get("arrival_type"),
            "green_wave_efficiency_pct": lg.get("green_wave_efficiency_pct"),
            "green_band_s": pr.get("avg_bandwidth_s"), "signal_band_efficiency_pct": pr.get("bandwidth_pct_of_upstream_green"),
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

    def names(self):
        return [n for n in self.k["junctions"]]

    def about(self, names):
        return [w for w in self.warnings if any(n in w for n in names)]

    def periodic(self):
        """The 5-minute feed: one junction-performance message per junction, one corridor-performance per corridor."""
        network = self.network()
        out = [{"type": "junction-performance", "status": "completed", "junction_id": self.jid(n), **self.controller(n),
                "simulation_id": (self.inputs.get(n) or {}).get("simulation_id"), "junction": n,
                "request_id": self.rid, "window": self.window([n]), "timestamp": self.ts,
                **self.junction(n), "network": network, "warnings": self.about([n])} for n in self.names()]
        cors = []
        for cid, ck in self.k["corridors"].items():
            c = self.corridor(cid, ck)
            names = [x["junction"] for x in c["junctions"]]
            cors.append({"type": "corridor-performance", "status": "completed",
                         "corridor_id": c.pop("corridor_id"), "corridor": c.pop("corridor"),
                         "request_id": self.rid, "window": self.window(names), "timestamp": self.ts,
                         **c, "network": network, "warnings": self.about(names)})
        return out, cors

    def junction_blocks(self):
        return [dict({"junction_id": self.jid(n), **self.controller(n),
                      "simulation_id": (self.inputs.get(n) or {}).get("simulation_id"), "junction": n},
                     **self.junction(n)) for n in self.names()]

    def corridors(self):
        return [self.corridor(cid, ck) for cid, ck in self.k["corridors"].items()]

    def direct(self, mode="request"):
        """The direct-request result (vissim_simulation_response): every junction and corridor in one message."""
        return {"type": "vissim-simulation-result", "mode": mode, "status": "completed", "request_id": self.rid,
                "timestamp": self.ts, "window": self.window(self.names()), "network": self.network(),
                "junctions": self.junction_blocks(), "corridors": self.corridors(), "warnings": self.warnings}

    def scenario(self, raw, corridor_id):
        """scenario-simulation (simulation_scenario_response): one message with the network, every junction and
        corridor, as the Vissim worker."""
        raw = raw if isinstance(raw, dict) else {}
        head = {"type": "scenario-simulation", "status": "completed", "scenario_id": self.rid,
                **({"run_id": raw["run_id"]} if raw.get("run_id") else {}),
                "corridor_id": corridor_id,
                **({"target_speed_kmh": raw["target_speed_kmh"]} if raw.get("target_speed_kmh") is not None else {}),
                "window": self.window(self.names()), "timestamp": self.ts}
        return dict(head, network=self.network(), junctions=self.junction_blocks(), corridors=self.corridors(),
                    warnings=self.warnings)

    def scenario_acks(self, raw):
        """One simulation-ack per junction when a scenario run starts (queue_worker.scenario_ack)."""
        raw = raw if isinstance(raw, dict) else {}
        out = []
        for n in self.names():
            cid = (self.inputs.get(n) or {}).get("junction_controller_id") or self.jid(n)
            out.append({"type": "simulation-ack", "scenario_id": self.rid, "status": "started",
                        "junction_controller_id": cid, "message": "simulation started"})
        return out

    def slot(self):
        fc = next((j.msg["forecast"] for j in self.dem.jd.values() if isinstance(j.msg.get("forecast"), dict)), {})
        return {"slot_id": fc.get("slot_id"), "start": iso_ms(fc.get("slot_start")), "end": iso_ms(fc.get("slot_end"))}

    def forecast(self):
        """forecast-simulation (forecast-response queue): one message per corridor of the settings, with the forecast
        of each of its junctions; a corridor whose junctions did not all send the slot: failed."""
        slot = self.slot()
        head = {"type": "forecast-simulation", "status": "completed", "slot_id": slot["slot_id"],
                "slot": {"start": slot["start"], "end": slot["end"]}, "request_id": self.rid, "timestamp": self.ts}
        network = self.network()
        done = {c["corridor_id"]: c for c in self.corridors()}
        blocks = {j["junction"]: j for j in self.junction_blocks()}
        out = []
        for cid, spec in (self.cfg.get("corridors") or {}).items():
            if cid.startswith("_") or not isinstance(spec, dict):
                continue
            acid, name, names = self.atcs_corridor_id(cid), spec.get("name") or cid, list(spec.get("junctions") or [])
            js = [blocks[n] for n in names if n in blocks]
            c = done.get(acid)
            if c:
                c = dict(c)
                c.pop("corridor_id")
                out.append(dict(head, corridor_id=acid, corridor=c.pop("corridor") or name,
                                **dict(c, junctions=js), network=network, warnings=self.about(names)))
                continue
            missing = [n for n in names if n not in blocks]
            why = (f"no forecast data from {', '.join(missing)}" if missing
                   else "the corridor could not be evaluated in the model")
            out.append(dict(head, status="failed", corridor_id=acid, corridor=name, junctions=js, network=network,
                            warnings=self.about(names),
                            error={"stage": "input" if missing else "results",
                                   "message": f"{name}: {why}; corridor not evaluated"}))
        return out

    def forecast_response(self, raw, corridor_id, corridor_name, names):
        """forecast-response: the answer to a backend forecast-request (one corridor)."""
        raw = raw if isinstance(raw, dict) else {}
        slot = self.slot()
        c = next((c for c in self.corridors() if c["corridor_id"] == corridor_id), None)
        head = {"type": "forecast-response", "status": "completed", "forecast_id": raw.get("forecast_id"),
                "slot_id": slot["slot_id"], "slot": {"start": slot["start"], "end": slot["end"]},
                "request_id": self.rid, "timestamp": self.ts,
                "corridor_id": raw.get("corridor_id") or corridor_id,
                "corridor": raw.get("corridor") or (c or {}).get("corridor") or corridor_name}
        blocks = {j["junction"]: j for j in self.junction_blocks()}
        js = [blocks[n] for n in names if n in blocks]
        if c is None:
            return dict(head, status="failed", junctions=js, network=self.network(), warnings=self.warnings,
                        error={"stage": "results", "message": f"{head['corridor']}: the corridor could not be evaluated "
                                                              f"in the model"})
        c = {k: v for k, v in c.items() if k not in ("corridor_id", "corridor")}
        return dict(head, **dict(c, junctions=js), network=self.network(), warnings=self.warnings)


def data_warnings(dem):
    """The data warnings of the Vissim worker (vissim_queue_worker.Job): detector logging at discharge, vehicle count
    mismatch, recordings minutes apart."""
    w = []
    for n, j in dem.jd.items():
        p = j.msg
        greens = {}
        for stages in (p.get("stage_timing") or {}).values():
            for s, tm in (stages.items() if isinstance(stages, dict) else []):
                if isinstance(tm, dict) and tm.get("start_time") and tm.get("end_time"):
                    greens.setdefault(s, []).append((int(tm["start_time"]), int(tm["end_time"])))
        cnt = inside = 0
        for s, vs in (p.get("vehicle_count") or {}).items():
            for v in (vs.values() if isinstance(vs, dict) else []):
                te = v.get("zone_entry_time") if isinstance(v, dict) else None
                if te and greens.get(s):
                    cnt += 1
                    inside += any(g0 <= int(te) <= g1 for g0, g1 in greens[s])
        if cnt >= 20 and inside / cnt >= 0.95:
            w.append(f"{n}: {inside / cnt * 100:.0f} % of the recorded vehicles enter the detection zone while their "
                     f"own stage is green: the detector logs vehicles as they discharge, not when they "
                     f"arrive, so the simulated delays and queues of {n} come out too low")
        nv = sum(len(v) for v in (p.get("vehicle_count") or {}).values() if isinstance(v, dict))
        if isinstance(p.get("vehicles"), (int, float)) and int(p["vehicles"]) != nv:
            w.append(f"{n}: the data says {int(p['vehicles'])} vehicles but holds {nv} vehicle records; "
                     f"the {nv} records are simulated")
    starts = [j.window_start for j in dem.jd.values()]
    if len(starts) > 1 and max(starts) - min(starts) > 15 * 60 * 1000:
        w.append(f"the junction recordings start {(max(starts) - min(starts)) / 60000:.0f} min apart: "
                 f"they are simulated together as one period")
    return w
