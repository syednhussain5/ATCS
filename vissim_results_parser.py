"""
vissim_results_parser.py
=============================================================================
Turns PTV Vissim direct-output files back into Nagpur ATCS junction and
corridor metrics.

Reads (from the model folder written by vissim_model_builder.py):
  *.lsa  signal changes          -> green / amber per stage, cycle lengths
  *.mer  data collection (raw)   -> approach entries (demand), ATCS-zone arrivals,
                                    stop-line discharges per lane, by class
  *.rsr  travel times (raw)      -> control delay, arrivals on green, corridor and
                                    pedestrian travel times
  *.fzp  vehicle record          -> queued vehicles at green start, standstill time
  <model>.results/<run>.db       -> Vissim queue counters, delay measurements
                                    (stops, standstill) and network performance
  model_manifest.json            -> object numbering, geometry, observed input data

Every metric is measured on the simulated vehicles, except the capacity inputs:
  saturation flow = Indo-HCM 2017 width-based value of the approach (road width
                    and dimensions only, capacity_standards.py)
  capacity        = saturation flow x effective green / cycle, with green and
                    cycle measured from the Vissim signal output
Each junction is evaluated over its own recorded ATCS window. Where a value
cannot be measured reliably it is null, with a note.

Produces (in <model>/results/):
  simulation_results.json        clean results: junctions (overall + stages),
                                 corridors (cumulative, per direction, legs)
  report.html                    run report: inputs, outputs, all parameters
  network_editor.html            Vissim-style 3D replay of the run on the map
  vissim_kpis.json               full metric set incl. diagnostics
  atcs_payloads/*.json           'simulation-data' payloads rebuilt from Vissim
  comparison.csv                 recorded ATCS data vs Vissim, per stage
=============================================================================
"""

import os
import re
import sys
import csv
import glob
import json
import math
import bisect
import sqlite3
import argparse
import statistics
from collections import defaultdict
from datetime import datetime, timezone, timedelta

import capacity_standards as cs
import vehicle_emissions as ve

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))
VEH_TYPE_CLASS = {100: "car", 190: "car", 200: "truck", 300: "bus", 610: "two_wheeler", 620: "two_wheeler",
                  630: "two_wheeler", 640: "two_wheeler", 700: "two_wheeler", 710: "auto"}
PED_TYPES = {510, 520}
CLASSES = ["two_wheeler", "car", "auto", "bus", "truck"]
DEFAULT_PCU = {"two_wheeler": 0.4, "car": 1.0, "auto": 0.5, "bus": 1.6, "truck": 1.6}
SERIES_S = 60.0          # bin length of the per-minute series (demand_series, flow_series)
MIN_SAT_HEADWAY_S = 15.0  # measured saturated discharge time needed before an approach reports its Vissim discharge rate
DECEL_MARGIN_M = 30.0    # vehicles slow down this far before the back of a queue
LOS_ORDER = "ABCDEF"


def hcm_los(delay):
    """HCM 6th edition signalised intersection LOS from control delay (s/veh)."""
    if delay is None:
        return None
    for lim, los in ((10, "A"), (20, "B"), (35, "C"), (55, "D"), (80, "E")):
        if delay <= lim:
            return los
    return "F"


def hcm_arrival_type(rp):
    """HCM arrival type 1-6 from the platoon ratio Rp."""
    if rp is None:
        return None
    for lim, at in ((0.50, 1), (0.85, 2), (1.15, 3), (1.50, 4), (2.00, 5)):
        if rp <= lim:
            return at
    return 6


def urban_street_los(pct_ffs, oversaturated=False):
    """HCM 6 urban street LOS from travel speed as % of base free-flow speed; F when a junction on it has v/c > 1."""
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


def _r(x, n=1):
    return round(x, n) if x is not None else None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _veh_no(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def newest(folder, pattern):
    files = glob.glob(os.path.join(folder, "**", pattern), recursive=True)
    return max(files, key=os.path.getmtime) if files else None


# ---------------------------------------------------------------------------
# File parsers
# ---------------------------------------------------------------------------

def parse_lsa(path):
    """Returns list of (t, sc, sg, state) sorted by time."""
    events = []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            if ";" not in line:
                continue
            parts = [p.strip() for p in line.split(";")]
            if len(parts) < 5:
                continue
            t, sc, sg = _num(parts[0]), _num(parts[2]), _num(parts[3])
            if t is None or sc is None or sg is None:
                continue
            events.append((t, int(sc), int(sg), parts[4].lower().replace(" ", "")))
    events.sort(key=lambda e: e[0])
    return events


def parse_mer(path):
    """Returns list of dicts: dcp, t (front passes), veh, type, speed, tqueue."""
    rows = []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip().lower().startswith("measurem")), None)
    if start is None:
        return rows
    tokens = []
    for l in lines[start + 1:]:
        tokens.extend(l.replace(";", " ").split())
    nums = [x for x in (_num(v) for v in tokens) if x is not None]
    # rows have 12 numeric fields
    for i in range(0, len(nums) - 11, 12):
        r = nums[i:i + 12]
        dcp, t_in, veh, vtype = int(r[0]), r[1], int(r[3]), int(r[4])
        if t_in >= 0:
            rows.append({"dcp": dcp, "t": t_in, "veh": veh, "type": vtype, "speed": r[6], "tqueue": r[10]})
    return rows


def parse_semicolon_table(path, header_hint):
    """Generic parser for .rsr / .fzp: finds the header line containing header_hint."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    hi = None
    for i, l in enumerate(lines):
        s = l.strip()
        if s.startswith("*"):
            continue
        if header_hint.lower() in s.lower() and ";" in s:
            hi = i
            break
    if hi is None:
        return [], []
    header = lines[hi].strip()
    if ":" in header and header.startswith("$"):
        header = header.split(":", 1)[1]
    cols = [c.strip().upper() for c in header.split(";")]
    rows = []
    for l in lines[hi + 1:]:
        if not l.strip() or l.lstrip().startswith("*") or l.lstrip().startswith("$"):
            continue
        parts = [p.strip() for p in l.split(";")]
        if len(parts) < 3:
            continue
        rows.append(dict(zip(cols, parts)))
    return cols, rows


def col(cols, *names):
    for n in names:
        for c in cols:
            if c == n or c.replace(".", "").replace(" ", "") == n:
                return c
    for n in names:
        for c in cols:
            if n in c:
                return c
    return None


# ---------------------------------------------------------------------------
# KPI computation
# ---------------------------------------------------------------------------

class VissimResults:
    def __init__(self, model_dir):
        self.dir = os.path.abspath(model_dir)
        with open(os.path.join(self.dir, "model_manifest.json"), "r", encoding="utf-8") as f:
            self.m = json.load(f)
        tb = self.m["time_base"]
        self.t0 = tb["t0_epoch_ms"]
        self.warm0 = float(tb["warmup_s"])
        self.end0 = float(tb.get("eval_end_s", tb["sim_period_s"]))
        self.sim_end = float(tb["sim_period_s"])
        self.jwin = {j: (float(w[0]), float(w[1])) for j, w in (tb.get("junction_eval_windows_s") or {}).items()}
        self.t0_of = tb.get("per_junction_t0_ms") or {}
        self.set_window(self.warm0, self.end0)
        ev = self.m.get("evaluation") or {}
        self.q_from, self.q_int = float(ev.get("from_s", self.warm0)), float(ev.get("queue_interval_s") or 0)
        self.files = {ext: newest(self.dir, f"*.{ext}") for ext in ("lsa", "mer", "rsr", "fzp")}
        self.files["db"] = self._results_db()
        self.pcu = self.m.get("pcu_factors") or DEFAULT_PCU
        self.cap_cfg = self.m.get("capacity") or {}

    # -- evaluation windows ------------------------------------------------------------
    def set_window(self, a, b):
        self.warm, self.end = float(a), float(b)
        self.eval_s = max(1.0, self.end - self.warm)

    def window_of(self, *junctions):
        """Evaluation window of one junction (its recorded window) or the common part of several."""
        ws = [self.jwin.get(j, (self.warm0, self.end0)) for j in junctions] or [(self.warm0, self.end0)]
        a, b = max(w[0] for w in ws), min(w[1] for w in ws)
        return (a, b) if b > a + 30 else (self.warm0, self.end0)

    def _results_db(self):
        """Vissim results database of the same run as the text outputs (<model>.results/<run no>.db)."""
        mt = re.search(r"_(\d+)\.rsr$", self.files.get("rsr") or "")
        if not mt:
            return None
        dbs = glob.glob(os.path.join(self.dir, "*.results", f"{int(mt.group(1))}.db"))
        return dbs[0] if dbs else None

    def veh_pcu(self, vtype):
        return self.pcu.get(VEH_TYPE_CLASS.get(vtype, "car"), 1.0)

    def epoch(self, t, junction=None):
        base = self.t0_of.get(junction, self.t0) if junction else self.t0
        return int(base + (t - self.warm0) * 1000.0)

    def check(self):
        return [k for k, v in self.files.items() if not v and k != "db"]

    # -- Vissim results database ------------------------------------------------
    def read_db(self):
        """Queue counters and delay measurements in 10 s slices (aggregated per evaluation window later) and the
        vehicle network performance, as Vissim computed them (every time step, Vissim's queue and stop definitions)."""
        out = {"queue_slices": defaultdict(list), "delay_slices": defaultdict(list), "netperf": None}
        path = self.files.get("db")
        if not path:
            return out
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        except sqlite3.Error:
            return out
        try:
            tables = {n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}

            def rows(table):
                cur = con.execute(f'SELECT * FROM "{table}"')
                cols = [d[0].upper() for d in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]

            def interval(r):
                v = str(r.get("ARG_TIMEINTERVAL", ""))
                return int(v) if v.isdigit() else None

            def all_classes(r):
                return str(r.get("ARG_VEHICLECLASS", "ALL")) in ("ALL", "")

            if "QUEUECOUNTER_EvaluationTimeInterval" in tables:
                for r in rows("QUEUECOUNTER_EvaluationTimeInterval"):
                    k = interval(r)
                    if k is not None:
                        out["queue_slices"][str(r["OBJECT_ID"])].append((k, r.get("QLEN"), r.get("QLENMAX"), r.get("QSTOPS") or 0))
            for t in tables:
                if not t.upper().startswith("DELAYMEASUREMENT"):
                    continue
                for r in rows(t):
                    k = interval(r)
                    if k is None or not all_classes(r) or not r.get("VEHS"):
                        continue
                    out["delay_slices"][str(r["OBJECT_ID"])].append(
                        (k, r["VEHS"], r.get("VEHDELAY") or 0.0, r.get("STOPDELAY") or 0.0, r.get("STOPS") or 0.0))
            nt = "VEHICLENETWORKPERFORMANCEMEASUREMENT_EvaluationTimeIntervalClass"
            if nt in tables:
                for r in rows(nt):
                    if interval(r) is not None and all_classes(r):
                        out["netperf"] = dict(r)
            lt = "VEHICLENETWORKPERFORMANCEMEASUREMENT_EvaluationTimeInterval"
            if lt in tables and out["netperf"] is not None:
                for r in rows(lt):
                    if interval(r) is not None:
                        out["netperf"].update({k: r.get(k) for k in ("DELAYLATENT", "DEMANDLATENT")})
        except sqlite3.Error as e:
            print(f"  [WARN] Could not read Vissim results database {path}: {e}")
        finally:
            con.close()
        return out

    def _slice_span(self, k):
        if not self.q_int:
            return self.warm0, self.sim_end
        return self.q_from + (k - 1) * self.q_int, self.q_from + k * self.q_int

    def db_queue(self, db, no, a, b):
        """Queue counter over [a, b]: time-average and maximum queue length (m), stops in queue."""
        sl = db["queue_slices"].get(str(no))
        if not sl:
            return None
        sel = []
        for k, q, qmax, st in sorted(sl):
            s0, s1 = self._slice_span(k)
            if s0 >= a - 0.5 and s1 <= b + 0.5 * (self.q_int or 0):
                sel.append((q, qmax, st))
        if not sel:
            return None
        qs = [x[0] for x in sel if x[0] is not None]
        qm = [x[1] for x in sel if x[1] is not None]
        return {"avg_m": _mean(qs), "max_m": max(qm) if qm else None, "stops": sum(x[2] for x in sel),
                "series_max_m": qm}

    def db_delay(self, db, no, a, b):
        """Delay measurement for the vehicles that finished their section during [a + 10 s, b + 60 s] (i.e. that
        entered it roughly inside the evaluation window): delay, standstill and stops per vehicle."""
        sl = db["delay_slices"].get(str(no))
        if not sl:
            return None
        acc = [0.0, 0.0, 0.0, 0]
        for k, n, d, sd, st in sl:
            s0, s1 = self._slice_span(k)
            if s1 > a + 10.0 and s0 < b + 60.0:
                acc[0] += d * n
                acc[1] += sd * n
                acc[2] += st * n
                acc[3] += n
        if not acc[3]:
            return None
        n = acc[3]
        return {"veh_delay_s": acc[0] / n, "stop_delay_s": acc[1] / n, "stops_per_veh": acc[2] / n, "vehicles": n}

    # -- signals -------------------------------------------------------------
    def signal_windows(self):
        """{junction: {stage: [{start, g0, g1, red, complete}]}}: start = red/amber (or green) onset,
        g0..g1 = displayed green, red = end of amber."""
        out = defaultdict(lambda: defaultdict(list))
        if not self.files["lsa"]:
            return out
        sc_to_j = {v["sc"]: (j, {n: s for s, n in v["stages"].items()}) for j, v in self.m["signals"].items()}
        cur = {}
        for t, sc, sg, state in parse_lsa(self.files["lsa"]):
            if sc not in sc_to_j:
                continue
            j, sgmap = sc_to_j[sc]
            stage = sgmap.get(sg)
            if not stage:
                continue
            key = (j, stage)
            c = cur.get(key)
            if state in ("red/amber", "redamber"):
                cur[key] = {"start": t}
            elif state == "green":
                cur.setdefault(key, {"start": t}).setdefault("g0", t)
            elif state == "amber":
                if c and "g0" in c:
                    c.setdefault("g1", t)
            elif state == "red":
                if c and "g0" in c:
                    c.setdefault("g1", t)
                    c.update(red=t, complete=True)
                    out[j][stage].append(c)
                cur.pop(key, None)
        for (j, stage), c in cur.items():
            if "g0" in c:
                c.setdefault("g1", self.sim_end)
                c.update(red=self.sim_end, complete=False)
                out[j][stage].append(c)
        for j in out:
            for s in out[j]:
                out[j][s].sort(key=lambda c: c["start"])
        return out

    def eval_cycles(self, windows):
        """Complete signal cycles of one stage inside the evaluation window, each with its own cycle length
        (start of this stage to its next start)."""
        res = []
        for i, c in enumerate(windows):
            if not c.get("complete") or c["start"] < self.warm - 0.5 or c["red"] > self.end + 0.5:
                continue
            nxt = windows[i + 1]["start"] if i + 1 < len(windows) else None
            res.append(dict(c, cycle=(nxt - c["start"]) if nxt is not None and nxt <= self.sim_end else None))
        return res

    def queued_at(self, link, t):
        """Vehicles Vissim flags as queued on a link at the first vehicle-record step at or after t."""
        times = self.snap_times.get(link) or []
        i = bisect.bisect_left(times, t)
        if i >= len(times) or times[i] - t > self.rec_dt + 1e-6:
            return set()
        return self.queued_snap[link][times[i]]

    def stage_intervals(self):
        """{junction: [(stage, start_s, end_s)]} where start = red/amber or green, end = red."""
        out = defaultdict(list)
        if not self.files["lsa"]:
            return out
        sc_to_j = {v["sc"]: (j, {n: s for s, n in v["stages"].items()}) for j, v in self.m["signals"].items()}
        open_ = {}
        for t, sc, sg, state in parse_lsa(self.files["lsa"]):
            if sc not in sc_to_j:
                continue
            j, sgmap = sc_to_j[sc]
            stage = sgmap.get(sg)
            if not stage:
                continue
            key = (j, stage)
            if state in ("green", "red/amber", "redamber") and key not in open_:
                open_[key] = t
            elif state == "red" and key in open_:
                out[j].append((stage, open_.pop(key), t))
        for (j, stage), t in open_.items():
            out[j].append((stage, t, float(self.sim_end)))
        for j in out:
            out[j].sort(key=lambda x: x[1])
        return out

    # -- detectors -------------------------------------------------------------
    def detector_passages(self):
        det = self.m["detectors"]
        by_dcp = {}
        for arm, d in det.items():
            for kind in ("arrival", "stopline", "entry"):
                for n in d.get(kind, []):
                    by_dcp[n] = (arm, kind)
        res = defaultdict(lambda: {"arrival": [], "stopline": [], "entry": []})
        if not self.files["mer"]:
            return res
        for r in parse_mer(self.files["mer"]):
            if r["dcp"] in by_dcp:
                arm, kind = by_dcp[r["dcp"]]
                res[arm][kind].append(r)
        return res

    # -- travel times ----------------------------------------------------------
    def travel_times(self):
        """Raw travel time records: movements, corridor links, corridor routes and pedestrian crossings.
        Records are kept when the vehicle entered its section inside the overall evaluation period (each
        junction / corridor filters its own window later)."""
        mv, cor, route, ped = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
        if not self.files["rsr"]:
            return mv, cor, route, ped
        cols, rows = parse_semicolon_table(self.files["rsr"], "VehType")
        c_t, c_no = col(cols, "TIME", "SIMSEC"), col(cols, "NO", "NO.")
        c_tt, c_dl = col(cols, "TRAVTM", "TRAV"), col(cols, "DELAY")
        c_veh, c_vt, c_ds = col(cols, "VEH"), col(cols, "VEHTYPE"), col(cols, "DIST")
        routes = {str(d.get("route_travel_time_no")) for c in (self.m.get("corridors") or {}).values()
                  for d in c.get("directions", []) if d.get("route_travel_time_no")}
        peds = set((self.m.get("pedestrians") or {}).get("travel_times", {}).keys())
        lo = min([w[0] for w in self.jwin.values()] or [self.warm0])
        hi = max([w[1] for w in self.jwin.values()] or [self.end0])
        for r in rows:
            t, no, tt = _num(r.get(c_t)), _num(r.get(c_no)), _num(r.get(c_tt))
            if t is None or no is None or tt is None:
                continue
            rec = {"t": t, "tt": tt, "delay": _num(r.get(c_dl)) if c_dl else None,
                   "veh": r.get(c_veh), "type": _num(r.get(c_vt)), "dist": _num(r.get(c_ds)) if c_ds else None}
            key = str(int(no))
            if key in self.m["movement_travel_times"]:
                mv[key].append(rec)           # all trips: each junction selects its window (and matches entry waits)
                continue
            # select by entry time: selecting by exit time would drop the most delayed vehicles
            if not (lo <= t - tt <= hi):
                continue
            if key in self.m["corridor_travel_times"]:
                cor[key].append(rec)
            elif key in routes:
                route[key].append(rec)
            elif key in peds:
                ped[key].append(rec)
        return mv, cor, route, ped

    def in_window(self, recs):
        return [r for r in recs if self.warm <= r["t"] - r["tt"] <= self.end]

    # -- fuel and emissions -----------------------------------------------------------------
    def emission_ledger(self, recs):
        """Fuel and emissions of every vehicle record (vehicle_emissions.py), booked per road link, per approach (its
        road, its junction connectors and, for the vehicles coming from it, the junction's exits to the model edge)
        and for the network. Settings: the run's manifest, else vissim_config.json 'emissions'."""
        cfg = self.m.get("emissions")
        if cfg is None:
            with open(os.path.join(BASE_DIR, "vissim_config.json"), "r", encoding="utf-8") as f:
                cfg = json.load(f).get("emissions")
        if not recs or not cfg or not cfg.get("enabled", True):
            return None
        self.emission_model = ve.EmissionModel(cfg)
        m = self.m
        link_arm = {int(l): arm for arm, l in (m.get("arm_in") or {}).items()}
        connector_arm = {int(mv["connector"]): k.rsplit("|", 1)[0] for k, mv in (m.get("movements") or {}).items()}
        exit_junction = {int(no): lk["from_arm"][0] for no, lk in m["links"].items()
                         if lk.get("kind") in ("external_out", "exit_stub") and lk.get("from_arm")}
        return ve.build_ledger(self.emission_model, recs, link_arm, connector_arm, exit_junction)

    def road_links(self, link):
        """The Vissim links of one road between two junctions (in exact replay also the upstream exit stub)."""
        lk = self.m["links"].get(str(link), {})
        stub = next((int(v["no"]) for v in self.m["links"].values() if v.get("kind") == "exit_stub"
                     and v.get("from_arm") == lk.get("from_arm")), None) if lk.get("split") else None
        return [int(link)] + ([stub] if stub else [])

    # -- vehicle record: queued vehicles, standstill time, fallback queue lengths -----
    def queues(self):
        """Per approach: queue lengths from the vehicle record (fallback when the results database is missing).
        Also keeps, for the signal metrics, the vehicles Vissim flags as queued on each approach link per
        record step (self.queued_snap), every vehicle's standstill time per link (self.standstill) and its speed
        every record step (self.trace), from which stops and standstill are counted (stop_profile)."""
        out = {}
        self.queued_snap, self.snap_times = defaultdict(lambda: defaultdict(set)), {}
        self.standstill = defaultdict(lambda: defaultdict(float))
        self.trace, self.trace_t = defaultdict(list), {}     # vehicle -> [(t, speed km/h)], its times
        self.rec_dt = 1.0
        self.emis = None
        if not self.files["fzp"]:
            return out
        cols, rows = parse_semicolon_table(self.files["fzp"], "SIMSEC")
        c_t = col(cols, "SIMSEC")
        c_no = col(cols, "NO")
        c_type = col(cols, "VEHTYPE")
        c_link = col(cols, "LANE\\LINK\\NO", "LANE\\LINK")
        c_pos, c_speed, c_q = col(cols, "POS"), col(cols, "SPEED"), col(cols, "INQUEUE")
        emis_recs = []                     # (t, vehicle, class, link, speed) for the fuel / emission model
        link_arm = {}
        stop_at = {}
        for arm, d in self.m["detectors"].items():
            link_arm[d["link"]] = arm
            stop_at[d["link"]] = float(d.get("stop_pos", 0.0)) - 0.5
        lengths = {int(k): stop_at.get(int(k), v["length"]) for k, v in self.m["links"].items()}
        per_t = defaultdict(lambda: defaultdict(list))  # arm -> t -> [dist from stopline]
        steps, all_times = set(), set()
        standstill_recs = defaultdict(lambda: defaultdict(int))
        ped_links = {int(pl["link"]) for pl in (self.m.get("pedestrians") or {}).get("links", []) if isinstance(pl, dict)}
        for r in rows:
            t = _num(r.get(c_t))
            link = _num(r.get(c_link))
            if t is None or link is None:
                continue
            link = int(link)
            if link in ped_links:
                continue
            spd = _num(r.get(c_speed))
            all_times.add(t)
            veh = r.get(c_no)
            try:
                veh = int(float(veh))
            except (TypeError, ValueError):
                continue
            vtype = _num(r.get(c_type)) if c_type else None
            if spd is not None and vtype is not None and int(vtype) not in PED_TYPES | ve.NON_MOTORISED:
                emis_recs.append((t, veh, VEH_TYPE_CLASS.get(int(vtype), "car"), link, spd))
            if spd is not None and (vtype is None or int(vtype) not in PED_TYPES):
                self.trace[veh].append((t, spd))
            inq = str(r.get(c_q, "0")).strip() in ("1", "true", "True")
            # standstill = speed exactly 0 (matches Vissim's own standstill total to within 0.1%)
            if spd is not None and spd <= 0.0:
                standstill_recs[veh][link] += 1
            if inq and link in link_arm:
                self.queued_snap[link][t].add(veh)
            if t < self.warm0 or t > self.end0:
                continue
            steps.add(t)
            arm = link_arm.get(link)
            if not arm:
                continue
            pos = _num(r.get(c_pos)) or 0.0
            if inq:
                per_t[arm][t].append(lengths.get(link, 0.0) - pos)
        ts = sorted(all_times)
        if len(ts) > 1:
            self.rec_dt = statistics.median(b - a for a, b in zip(ts, ts[1:]))
        for veh, per_link in standstill_recs.items():
            for link, n in per_link.items():
                self.standstill[veh][link] = n * self.rec_dt
        self.snap_times = {link: sorted(v) for link, v in self.queued_snap.items()}
        for veh, tr in self.trace.items():
            tr.sort()
            self.trace_t[veh] = [x[0] for x in tr]
        self.emis = self.emission_ledger(emis_recs)

        def back_of_queue(dists, max_gap=30.0):
            # contiguous from the stop line (Vissim: up to 20 m clear gap between queued vehicles + vehicle length)
            back = 0.0
            for d in sorted(dists):
                if d - back > max_gap:
                    break
                back = d
            return back

        for arm, series in per_t.items():
            qs = [back_of_queue(v) for v in series.values()]
            n_steps = max(1, len(steps))
            out[arm] = {"avg_queue_m": round(sum(qs) / n_steps, 1), "max_queue_m": round(max(qs), 1),
                        "avg_queued_vehicles": round(sum(len(v) for v in series.values()) / n_steps, 1)}
        return out

    def stop_profile(self, veh, t0, t1, armed=True, rearm_kmh=10.0):
        """(stops, standstill s) of one vehicle between t0 and t1, from its speed every record step. Standstill = speed 0
        (Vissim's definition). A stop is counted when the vehicle comes to a standstill, and again only after it has
        driven faster than rearm_kmh (Vissim's queue-end speed): creeping forward in a queue is not a new stop.
        armed=False: the vehicle was already standing (e.g. waiting to enter the model). None without its record."""
        tt = self.trace_t.get(int(veh)) if veh is not None else None
        if not tt:
            return None
        tr = self.trace[int(veh)]
        stops, still = 0, 0.0
        for k in range(bisect.bisect_left(tt, t0 - 1e-6), len(tt)):
            t, spd = tr[k]
            if t > t1 + 1e-6:
                break
            if spd <= 0.0:
                still += self.rec_dt
                if armed:
                    stops += 1
                    armed = False
            elif spd > rearm_kmh:
                armed = True
        return stops, still

    # -- input vehicles vs vehicles seen by Vissim at the ATCS detection zones ------
    def vehicle_match(self, passages):
        ex = (self.m.get("exact_replay") or {}).get("approaches") or {}
        feed = self.m.get("continuous_feed") or {}
        if not ex and not feed:
            return None
        rows, tot_in, tot_sim, tot_cls_ok, errs = [], 0, 0, 0, []
        for arm, a in ex.items():
            self.set_window(*self.window_of(arm.split("|")[0]))
            seen = [r for r in passages.get(arm, {}).get("arrival", []) if r["t"] <= self.sim_end]
            by_cls = {}
            for r in seen:
                by_cls.setdefault(VEH_TYPE_CLASS.get(r["type"], "car"), []).append(r["t"])
            row = {"approach": arm, "kind": "recorded vehicles injected", "input_total": a["input_vehicles"],
                   "vissim_total": sum(1 for r in seen if self.warm - 5 <= r["t"]), "classes": {}}
            for c in sorted(set(a["by_class"]) | set(by_cls)):
                n_in = a["by_class"].get(c, 0)
                exp_t = sorted(a.get("zone_times_s", {}).get(c, []))
                sim_t = sorted(t for t in by_cls.get(c, []) if t >= (exp_t[0] - 5 if exp_t else self.warm))
                k = min(len(exp_t), len(sim_t))
                dt = [abs(sim_t[i] - exp_t[i]) for i in range(k)]
                errs.extend(dt)
                row["classes"][c] = {"input": n_in, "vissim": len(sim_t),
                                     "mean_time_offset_s": round(sum(dt) / k, 1) if k else None}
                tot_cls_ok += min(n_in, len(sim_t))
            row["vissim_total"] = sum(v["vissim"] for v in row["classes"].values())
            tot_in += a["input_vehicles"]
            tot_sim += row["vissim_total"]
            rows.append(row)
        for arm, f in feed.items():
            j = arm.split("|")[0]
            self.set_window(*self.window_of(j))
            seen = [r for r in passages.get(arm, {}).get("arrival", []) if self.warm <= r["t"] <= self.end]
            # recorded vehicles of the evaluated window: the recorded rate over it (the data can be longer than the part
            # simulated, e.g. a 1 h scenario under the Student licence's 600 s)
            rec = round(f["recorded_vph"] * self.eval_s / 3600.0) if f.get("recorded_vph") is not None else f.get("recorded_vehicles")
            rows.append({"approach": arm, "kind": "fed by the upstream junction", "input_total": rec,
                         "vissim_total": len(seen), "classes": {},
                         "midblock_input_vph": f.get("midblock_input_vph")})
        self.set_window(self.warm0, self.end0)
        n_int = sum(r["input_total"] or 0 for r in rows if r["kind"] != "recorded vehicles injected")
        n_int_sim = sum(r["vissim_total"] for r in rows if r["kind"] != "recorded vehicles injected")
        return {"rows": rows,
                "totals": {"input_vehicles": tot_in, "vissim_vehicles": tot_sim,
                           "matched_by_class": tot_cls_ok,
                           "match_pct": round(100.0 * tot_cls_ok / tot_in, 1) if tot_in else None,
                           "median_time_offset_s": round(sorted(errs)[len(errs) // 2], 1) if errs else None,
                           "internal_recorded_vehicles": n_int or None, "internal_vissim_vehicles": n_int_sim or None,
                           "internal_match_pct": round(100.0 * n_int_sim / n_int, 1) if n_int else None}}

    # -- pedestrians -----------------------------------------------------------------
    def pedestrian_kpis(self, ped_tt):
        """Per crossing and junction: pedestrians who crossed during the junction's window, their delay (Vissim
        travel time delay = waiting at the kerb for WALK + giving way), and the walk time the signals offer."""
        pm = self.m.get("pedestrians")
        if not pm:
            return None
        tts = pm.get("travel_times") or {}
        crossings = pm.get("crossings") or {}
        by_arm = defaultdict(list)
        for no, recs in ped_tt.items():
            meta = tts.get(no)
            if meta:
                by_arm[(meta["junction"], meta["arm"])].extend(recs)
        out = {}
        for key, cx in crossings.items():
            j, s = key.split("|")
            self.set_window(*self.window_of(j))
            recs = [r for r in self.in_window(by_arm.get((j, s), [])) if r["delay"] is not None]
            walk = cx.get("walk_windows_s") or []
            walk_in = [(max(a, self.warm), min(b, self.end)) for a, b in walk if b > self.warm and a < self.end]
            d = [max(0.0, r["delay"]) for r in recs]
            jo = out.setdefault(j, {"crossings": {}})
            jo["crossings"][s] = {
                "crossing_length_m": cx.get("length_m"), "marked_zebra": cx.get("marked_zebra"),
                "volume_input_pph": cx.get("volume_pph"), "volume_source": cx.get("volume_source"),
                "clearance_s": cx.get("clearance_s"),
                "walk_time_per_hour_s": _r(sum(b - a for a, b in walk_in) * 3600.0 / self.eval_s) if walk_in else None,
                "pedestrians_crossed": len(recs),
                "pedestrians_per_hour": _r(len(recs) * 3600.0 / self.eval_s),
                "avg_wait_s": _r(_mean(d)), "max_wait_s": _r(max(d)) if d else None}
        for j, jo in out.items():
            cr = list(jo["crossings"].values())
            n = sum(c["pedestrians_crossed"] for c in cr)
            jo["pedestrians_crossed"] = n
            jo["avg_wait_s"] = _r(sum((c["avg_wait_s"] or 0) * c["pedestrians_crossed"] for c in cr) / n) if n else None
            jo["max_wait_s"] = max([c["max_wait_s"] for c in cr if c["max_wait_s"] is not None] or [None]) if n else None
            jo["mode"] = pm.get("mode")
        self.set_window(self.warm0, self.end0)
        return out

    # -- latent demand / warnings from the .err file ---------------------------
    def latent_demand(self):
        """{arm: vehicles still waiting outside the model at the end} + list of other warnings."""
        latent, removed, other = {}, 0, []
        inputs = {str(i["no"]): i for i in (self.m.get("demand") or {}).get("inputs", [])}
        for ef in glob.glob(os.path.join(self.dir, "*.err")):
            with open(ef, "r", encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    txt = line.strip().split("\t")
                    msg = txt[1] if len(txt) > 1 else txt[0]
                    mt = re.search(r"Vehicle input (\d+).*remain:\s*(\d+)", msg)
                    if mt and mt.group(1) in inputs:
                        arm = "|".join(inputs[mt.group(1)]["arm"])
                        latent[arm] = latent.get(arm, 0) + int(mt.group(2))
                    elif "was removed" in msg:
                        removed += 1
                    elif msg:
                        other.append(msg[:300])
        return latent, removed, other

    # -- helpers -------------------------------------------------------------------------
    def _tt_start(self, v):
        """Start position of a movement travel time section on its approach link."""
        if v.get("start_pos") is not None:
            return float(v["start_pos"])
        mv = (self.m.get("movements") or {}).get(f"{v['junction']}|{v['from_stage']}|{v['to_stage']}")
        ln = self.m["links"].get(str(mv["in_link"])) if mv else None
        if not ln:
            return None
        L = float(ln["length"])
        return max(min(5.0, L * 0.3), L - 80.0)   # rule used by models built before start_pos was recorded

    def _dm_index(self):
        idx = {}
        for no, v in (self.m.get("delay_measurements") or {}).items():
            if v.get("kind") == "approach":
                idx[("approach", v["junction"], v["stage"])] = no
            elif v.get("kind") in ("corridor", "corridor_route"):
                idx[("corridor", str(v["travel_time_no"]))] = no
        return idx

    def discharge_samples(self, arm, cycles, crossings):
        """Vissim's own saturated discharge (HCM field method, for validating the width-based saturation flow):
        per lane and green with a standing queue, the stop-line crossings from the 4th vehicle to the last vehicle
        that was queued at the start of green."""
        d = self.m["detectors"][arm]
        fl = d.get("free_left_dcp")
        lane_of = {dcp: i + 1 for i, dcp in enumerate(x for x in d["stopline"] if x != fl)}
        out = []
        for c in cycles:
            q0 = self.queued_at(d["link"], c["g0"])
            if len(q0) < 6:
                continue
            by_lane = defaultdict(list)
            for r in crossings:
                if r["t"] < c["g0"]:
                    continue
                if r["t"] > c["red"]:
                    break
                if r["dcp"] in lane_of:
                    by_lane[lane_of[r["dcp"]]].append(r)
            for lane, rs in by_lane.items():
                last_q = max((i for i, r in enumerate(rs) if r["veh"] in q0), default=-1)
                rs = rs[:last_q + 1]
                n = len(rs)
                if n < 6:
                    continue
                span = rs[-1]["t"] - rs[3]["t"]
                if span > 0:
                    out.append({"lane": lane, "pcu": sum(self.veh_pcu(r["type"]) for r in rs[4:]), "time": span})
        return out

    # -----------------------------------------------------------------------
    # -- per-minute series -----------------------------------------------------------------------------------
    def demand_events(self, j, s, C):
        """[(sim time, class)] of an approach's demand in the window, counted as for its demand_vph: the recorded
        vehicles at their recorded arrival time; an approach fed by an upstream junction: the vehicles entering it,
        at their unimpeded arrival time at the stop line; else the vehicles at the ATCS detection zone. Vehicles that
        could not enter the model have no time and are left out."""
        m, arm, a, b = self.m, f"{j}|{s}", self.warm, self.end
        ex = ((m.get("exact_replay") or {}).get("approaches") or {}).get(arm)
        if ex and ex.get("zone_times_s") is not None:
            return [(float(t), c) for c in CLASSES for t in ex["zone_times_s"].get(c, []) if a <= t <= b]
        d_det = m["detectors"].get(arm) or {}
        pas = C["passages"][arm]
        if pas.get("entry"):
            v_free = max(1.0, float(d_det.get("speed_kmh") or 40.0) / 3.6)
            run = max(0.0, float(d_det.get("stop_pos") or 0.0) - float(d_det.get("entry_pos") or 1.0)) / v_free
            evs = [(r["t"] + run, r["type"]) for r in pas["entry"]]
        else:
            evs = [(r["t"], r["type"]) for r in pas["arrival"]]
        return [(t, VEH_TYPE_CLASS.get(ty, "car")) for t, ty in evs if a <= t <= b]

    def _series_counts(self, events):
        """(bins [(t0, t1)] of SERIES_S over the window, the last one shorter when the window is not whole minutes;
        {class: vehicles} per bin)."""
        edges, t = [], self.warm
        while t < self.end - 0.5:
            edges.append((t, min(t + SERIES_S, self.end)))
            t += SERIES_S
        counts = [{c: 0 for c in CLASSES} for _ in edges]
        for t, c in events:
            if edges and self.warm <= t <= self.end:
                counts[min(len(edges) - 1, int((t - self.warm) // SERIES_S))][c if c in CLASSES else "car"] += 1
        return edges, counts

    def _series_bins(self, edges, counts, junction):
        def num(v):
            return v if isinstance(v, int) else _r(v, 1)
        base = self.t0_of.get(junction, self.t0) if junction else self.t0
        out = []
        for (t0, t1), mix in zip(edges, counts):
            n, dur = sum(mix.values()), t1 - t0
            pcu = sum(v * self.pcu.get(c, 1.0) for c, v in mix.items())
            out.append({"from_ms": self.epoch(t0, junction) if base is not None else None,
                        "to_ms": self.epoch(t1, junction) if base is not None else None,
                        "duration_s": _r(dur), "vehicles": num(n), "pcu": _r(pcu, 1),
                        "vehicles_per_hour": _r(n / dur * 3600.0) if dur > 0 else None,
                        "pcu_per_hour": _r(pcu / dur * 3600.0) if dur > 0 else None,
                        "vehicle_mix": {c: num(v) for c, v in mix.items()}})
        return out

    def series(self, events, junction=None):
        """Per-minute bins of [(sim time, class)] over the window: [{from_ms, to_ms, duration_s, vehicles, pcu (in the
        bin), vehicles_per_hour, pcu_per_hour, vehicle_mix}] (times of the junction's recording)."""
        return self._series_bins(*self._series_counts(events), junction)

    def series_mean(self, lists, junction=None):
        """The per-minute series of several event lists, averaged (a corridor direction over its roads)."""
        if not lists:
            return None
        parts = [self._series_counts(evs) for evs in lists]
        edges = parts[0][0]
        counts = parts[0][1] if len(parts) == 1 else \
            [{c: sum(p[1][i][c] for p in parts) / len(parts) for c in CLASSES} for i in range(len(edges))]
        return self._series_bins(edges, counts, junction)

    @staticmethod
    def series_sum(lists):
        """Per-minute series added bin by bin (the two directions of a corridor: same window, same bins)."""
        out = []
        for bins in zip(*lists):
            add = lambda k: _r(sum(b.get(k) or 0 for b in bins), 1)   # noqa: E731
            out.append(dict(bins[0], vehicles=add("vehicles"), pcu=add("pcu"), vehicles_per_hour=add("vehicles_per_hour"),
                            pcu_per_hour=add("pcu_per_hour"),
                            vehicle_mix={c: _r(sum((b.get("vehicle_mix") or {}).get(c) or 0 for b in bins), 1) for c in CLASSES}))
        return out

    def _stage_kpis(self, j, s, C):
        """All metrics of one approach (stage) over the junction's window (self.warm .. self.end)."""
        m = self.m
        arm = f"{j}|{s}"
        a, b = self.warm, self.end
        hour = 3600.0 / self.eval_s
        pcu = self.pcu
        d_det = m["detectors"].get(arm) or {"stopline": [], "arrival": [], "entry": [], "link": None, "stop_pos": 0.0}
        sd_man = (C["jdet"].get(j, {}).get("stages") or {}).get(s, {})
        mix = (m.get("demand", {}).get("class_mix") or {}).get(arm) or {}
        obs = (m.get("observed") or {}).get(j)
        obs_st = (obs or {}).get("stages", {}).get(s, {})
        notes = []
        pas = C["passages"][arm]

        # ---- flows -------------------------------------------------------------------------------------
        arr = [r for r in pas["arrival"] if a <= r["t"] <= b]            # ATCS detection zone, 60 m before the stop line
        dis = [r for r in pas["stopline"] if a <= r["t"] <= b]
        fl_dcp = d_det.get("free_left_dcp")
        sig_dcps = {x for x in d_det["stopline"] if x != fl_dcp}
        lat_n = C["latent"].get(arm, 0)
        # demand: approaches at the network boundary = the recorded vehicles Vissim's input releases, at their
        # recorded arrival time (a short approach whose queue reaches the model edge delays their entry, so counting
        # entries would move demand out of the window); approaches fed by an upstream junction = vehicles entering
        # the approach, counted at their unimpeded arrival time at the stop line, plus any that could not enter
        ex = ((m.get("exact_replay") or {}).get("approaches") or {}).get(arm)
        if ex and ex.get("zone_times_s") is not None:
            cls = {c: sum(1 for t in ex["zone_times_s"].get(c, []) if a <= t <= b) for c in CLASSES}
            demand_veh = sum(cls.values())
            demand_pcu_h = sum(cls[c] * pcu.get(c, 1.0) for c in CLASSES) * hour
            dem_src = "recorded vehicles released by the Vissim input at their recorded arrival time"
        else:
            if pas.get("entry"):
                v_free = max(1.0, float(d_det.get("speed_kmh") or 40.0) / 3.6)
                run = max(0.0, float(d_det["stop_pos"]) - float(d_det.get("entry_pos") or 1.0)) / v_free
                dem = [r for r in pas["entry"] if a <= r["t"] + run <= b]
                dem_src = "vehicles entering the approach from the upstream junction (unimpeded arrival at the stop line)"
            else:
                dem = arr
                dem_src = "vehicles at the ATCS detection zone"
            cls = {c: 0 for c in CLASSES}
            for r in dem:
                cls[VEH_TYPE_CLASS.get(r["type"], "car")] += 1
            pcu_per_veh = (sum(self.veh_pcu(r["type"]) for r in dem) / len(dem)) if dem else \
                (sum(mix.get(c, 0.0) * pcu.get(c, 1.0) for c in CLASSES) or 1.0)
            demand_veh = len(dem) + lat_n
            demand_pcu_h = (sum(self.veh_pcu(r["type"]) for r in dem) + lat_n * pcu_per_veh) * hour
        all_pcu = sum(self.veh_pcu(r["type"]) for r in dis)
        fl_share = (sum(self.veh_pcu(r["type"]) for r in dis if r["dcp"] == fl_dcp) / all_pcu) if (fl_dcp and all_pcu) else 0.0
        v_sig = demand_pcu_h * (1.0 - fl_share)            # the free-left slip bypasses the signal
        obs_vph = round(obs_st.get("count", 0) / obs["window_sec"] * 3600.0, 1) if obs and obs_st else None

        # ---- signal timing measured in Vissim ------------------------------------------------------------
        wins = C["sw"][j][s]
        cyc = self.eval_cycles(wins)
        greens_disp = [(c["g0"], c["g1"]) for c in wins]
        G = _mean([c["g1"] - c["g0"] for c in cyc])
        Y = _mean([c["red"] - c["g1"] for c in cyc])
        with_c = [c for c in cyc if c["cycle"]]
        gC = (sum(c["g1"] - c["g0"] for c in with_c) / sum(c["cycle"] for c in with_c)) if with_c else None
        C_s = _mean([c["cycle"] for c in with_c])
        stage_dur = [(e - st) for st2, st, e in C["stages_iv"].get(j, [])
                     if st2 == s and a - 0.5 <= st <= b and e > st and e < self.sim_end - 0.5]

        # ---- capacity: Indo-HCM 2017 width-based saturation flow x effective green / cycle ----------------
        w_app = sd_man.get("approach_width_m")
        if w_app is None:
            st_info = ((m.get("junction_details") or {}).get(j, {}).get("stages") or {}).get(s, {})
            w_app = cs.approach_width_m(st_info, self.cap_cfg)
        S = sd_man.get("saturation_flow_pcu_h") or cs.saturation_flow(w_app, self.cap_cfg)
        ext, l1 = float(self.cap_cfg.get("green_extension_s", 2.0)), float(self.cap_cfg.get("startup_lost_time_s", 2.0))
        g_eff = (G + ext - l1) if G is not None else None
        cap = S * g_eff / C_s if (g_eff and C_s) else None
        vc = v_sig / cap if cap else None

        # ---- vehicles at the network boundary: every released vehicle of the Vissim input matched first-in-first-out
        # (per class) with the vehicles entering the approach -> its recorded arrival, unimpeded arrival at the stop
        # line, stop-line discharge and trip record, even when its queue reaches back beyond the model edge
        mv_keys = [k for k, v in m["movement_travel_times"].items() if v["junction"] == j and v["from_stage"] == s]
        recs_all = [x for k in mv_keys for x in C["mv_tt"].get(k, [])]
        boundary = bool(ex and ex.get("inject_times_s") and pas.get("entry"))
        bveh = []
        if boundary:
            by_veh = {}
            for k in mv_keys:
                st0 = self._tt_start(m["movement_travel_times"][k]) or 0.0
                for x in C["mv_tt"].get(k, []):
                    try:
                        by_veh[int(float(x["veh"]))] = (x, st0)
                    except (TypeError, ValueError):
                        pass
            v_link = max(1.0, float(d_det.get("speed_kmh") or 40.0) / 3.6)
            entry_run = float(d_det.get("entry_pos") or 1.0) / v_link     # road start -> entry detector, free flow
            stop_pos = float(d_det["stop_pos"])
            fc = C["first_cross"].get(arm, {})
            for c, sched in ex["inject_times_s"].items():
                lead = float((ex.get("injection_lead_s") or {}).get(c, 0.0))
                first, seen = [], set()
                for r in sorted((r for r in pas["entry"] if VEH_TYPE_CLASS.get(r["type"], "car") == c), key=lambda r: r["t"]):
                    if r["veh"] not in seen:
                        seen.add(r["veh"])
                        first.append(r)
                for i, s_t in enumerate(sorted(sched)):
                    veh = first[i]["veh"] if i < len(first) else None
                    hit = by_veh.get(veh) if veh is not None else None
                    rec, st0 = hit if hit else (None, 0.0)
                    ok = rec is not None and rec["delay"] is not None and rec["dist"] and rec["tt"] > rec["delay"]
                    v_ideal = rec["dist"] / (rec["tt"] - rec["delay"]) if ok else v_link
                    bveh.append({"veh": veh, "t_rel": s_t + 0.5, "t_arr": s_t + 0.5 + stop_pos / v_ideal,
                                 "t_entry": first[i]["t"] if i < len(first) else float("inf"),
                                 # when it could have entered the road (released vehicles wait outside until then)
                                 "t_placed": first[i]["t"] - entry_run if i < len(first) else float("inf"),
                                 "t_exit": rec["t"] if ok else None,
                                 "in_window": a <= s_t + lead <= b, "disch": fc.get(veh, float("inf")) if veh is not None else float("inf"),
                                 # delay from the release at the model edge to the exit of the junction, minus the
                                 # vehicle's own ideal time over that path (covers waiting to enter the model)
                                 "delay": (max(rec["delay"], rec["t"] - (s_t + 0.5) - (rec["tt"] - rec["delay"]) * (1.0 + st0 / rec["dist"]))
                                           if ok else None)})

        # ---- per cycle: failures (a vehicle queued at the start of green still waiting at red) and green use ----
        fails, used_pcu, green_cap = 0, 0.0, 0.0
        for c in cyc:
            served = sum(self.veh_pcu(r["type"]) for r in C["crossings_in"](arm, c["g0"], c["red"]) if r["dcp"] in sig_dcps)
            if boundary:
                # queued at green = arrived (unimpeded) before green and not yet discharged, incl. beyond the model edge
                failed = any(v["t_arr"] < c["g0"] <= v["disch"] and v["disch"] > c["red"] for v in bveh)
            else:
                q0 = self.queued_at(d_det["link"], c["g0"])
                failed = any(C["first_cross"].get(arm, {}).get(v, float("inf")) > c["red"] for v in q0)
            fails += bool(failed)
            used_pcu += served
            green_cap += S * (c["g1"] - c["g0"] + ext - l1) / 3600.0
        # share of the green's width-based capacity that was used (100% = the queue discharged the whole green;
        # the raw ratio can exceed 100% where Vissim discharged faster than the Indo-HCM rate)
        green_use_raw = 100.0 * used_pcu / green_cap if green_cap > 0 else None
        green_util = min(100.0, green_use_raw) if green_use_raw is not None else None

        # ---- control delay: Vissim travel time delay; at the network boundary from the release at the model edge
        # stops and standstill of the same vehicles over the same span (profiles: (stops, standstill s) per vehicle)
        censored, profiles = 0, []
        if boundary:
            delays = []
            for v in bveh:
                if not v["in_window"]:
                    continue
                if v["delay"] is not None:
                    delays.append(v["delay"])
                else:                       # never entered / not through the junction when the run ended: lower bound
                    delays.append(self.sim_end - v["t_rel"])
                    censored += 1
                # waiting to enter the model is standing in the queue beyond the edge: standstill and one stop
                placed = min(v["t_placed"], self.sim_end)
                waited = max(0.0, placed - (v["t_rel"] + 1.0))
                prof = self.stop_profile(v["veh"], placed, v["t_exit"] or self.sim_end, armed=waited < 2.0)
                if prof is not None or waited >= 2.0:
                    n_st, still = prof or (0, 0.0)
                    profiles.append((n_st + (1 if waited >= 2.0 else 0), still + waited))
        else:
            recs_w = [x for x in self.in_window(recs_all) if x["delay"] is not None]
            delays = [x["delay"] for x in recs_w]
            for x in recs_w:
                prof = self.stop_profile(_veh_no(x["veh"]), x["t"] - x["tt"], x["t"])
                if prof is not None:
                    profiles.append(prof)
        delay = sum(delays) / len(delays) if delays else None
        if censored:
            notes.append(f"{censored} vehicles had not passed the junction when the run ended: their delay counts until "
                         f"the end of the run (lower bound)")

        # ---- queue: Vissim queue counter (every time step) ------------------------------------------------
        qc = self.db_queue(C["db"], d_det["link"], a, b) if d_det["link"] is not None else None
        qf = C["queues"].get(arm, {})
        q_avg = qc["avg_m"] if qc else qf.get("avg_queue_m")
        q_max = qc["max_m"] if qc else qf.get("max_queue_m")
        # the queue counter stops at the model edge; at the network boundary the vehicles the Vissim input released
        # but could not yet place on the link are standing beyond it -> extend the queue by them, at the queue
        # spacing Vissim measured on this approach (queue metres per queued vehicle, all lanes)
        beyond_max, beyond_avg, q_beyond = 0, 0.0, False
        if boundary and bveh:
            n_t = int((b - a) / self.rec_dt) + 1
            # waiting outside = released by the input but not yet on the road: until it could have entered the road
            # (its passage at the entry detector minus the drive from the road's start to it), after a 1 s allowance for
            # the release time inside the 1 s input interval
            outside = [sum(1 for v in bveh if v["t_rel"] + 1.0 <= a + i * self.rec_dt < v["t_placed"])
                       for i in range(n_t)]
            beyond_max, beyond_avg = max(outside), sum(outside) / n_t
            if beyond_max:
                q_beyond = True
                sp = (qf["avg_queue_m"] / qf["avg_queued_vehicles"]) if qf.get("avg_queued_vehicles") else None
                if sp and q_avg is not None and q_max is not None:
                    q_avg, q_max = q_avg + beyond_avg * sp, q_max + beyond_max * sp
                    notes.append(f"queue extends beyond the model edge: up to {beyond_max} vehicles waiting outside "
                                 f"(avg {beyond_avg:.1f}), added at the measured {sp:.1f} m per queued vehicle"
                                 + ("" if profiles else "; stops per vehicle do not include stops beyond the edge "
                                                        "(lower bound)"))
                else:
                    notes.append(f"queue extends beyond the model edge (up to {beyond_max} vehicles waiting outside): "
                                 f"queue length is a lower bound")

        # ---- arrivals on green: unimpeded arrival time at the stop line from each vehicle's ideal travel time
        cover, n_arr, n_green = [], 0, 0
        for k, v in m["movement_travel_times"].items():
            if v["junction"] != j or v["from_stage"] != s:
                continue
            start = self._tt_start(v)
            if start is None:
                continue
            d_stop = float(d_det["stop_pos"]) - start
            cover.append(d_stop)
            for x in C["mv_tt"].get(k, []):
                if x["delay"] is None or not x["dist"]:
                    continue
                t_arr = x["t"] - x["tt"] + (x["tt"] - x["delay"]) * d_stop / x["dist"]
                if a <= t_arr <= b:
                    n_arr += 1
                    n_green += in_windows(t_arr, greens_disp)
        coverage = min(cover) if cover else None
        queue_inside = coverage is not None and q_max is not None and q_max <= coverage - DECEL_MARGIN_M and not lat_n
        aog = 100.0 * n_green / n_arr if (queue_inside and n_arr >= 20) else None
        if not queue_inside:
            notes.append("queue reaches the start of the measurement section (or the model edge): arrivals on green not "
                         "measurable" + ("" if boundary else " and control delay is a lower bound"))
        queue_full = q_max is not None and q_max >= float(d_det["stop_pos"]) - 10.0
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

        # ---- stops and standstill: the vehicles of the delay average (vehicle record, stop_profile); else Vissim's
        # delay measurement (which counts every stop when creeping forward in a queue)
        dm = None if profiles else self.db_delay(C["db"], C["dm_idx"].get(("approach", j, s), ""), a, b)
        if profiles:
            stops_pv = sum(p[0] for p in profiles) / len(profiles)
            stop_delay = sum(p[1] for p in profiles) / len(profiles)
            stops_src = "vehicle_record"
        elif dm:
            stops_pv, stop_delay, stops_src = dm["stops_per_veh"], dm["stop_delay_s"], "vissim_delay_measurement"
        else:
            links = ({int(d_det["link"])} if d_det["link"] is not None else set()) | {
                int(mv["connector"]) for key, mv in (m.get("movements") or {}).items() if key.startswith(f"{arm}|")}
            vals = [sum(self.standstill.get(v, {}).get(l, 0.0) for l in links) for v in {r["veh"] for r in dis}]
            stops_pv, stop_delay, stops_src = None, _mean(vals), "vehicle_record"

        # ---- free-left slip lane: every left-turning vehicle of this approach bypasses the signal on it ---------
        fl_detail = None
        fl_mv = next(((k.split("|")[2], v) for k, v in (m.get("movements") or {}).items()
                      if k.startswith(f"{arm}|") and v.get("free_left")), None)
        if fl_mv:
            sb_fl, mvd = fl_mv
            fl_n = sum(1 for r in dis if r["dcp"] == fl_dcp) if fl_dcp else 0
            tt_keys = [k for k, v in m["movement_travel_times"].items()
                       if v["junction"] == j and v["from_stage"] == s and v["to_stage"] == sb_fl]
            fl_recs = [x for k in tt_keys for x in self.in_window(C["mv_tt"].get(k, [])) if x["delay"] is not None]
            routed = (((m.get("demand") or {}).get("turning_ratios") or {}).get(arm) or {}).get(sb_fl)
            fl_detail = {"to_stage": sb_fl, "connector": mvd.get("connector"), "vehicles": fl_n, "veh_h": _r(fl_n * hour),
                         "share_pct": _r(100.0 * fl_n / len(dis)) if dis else None,
                         "turning_share_used_pct": _r(100.0 * routed) if routed is not None else None,
                         "avg_travel_time_s": _r(_mean([x["tt"] for x in fl_recs])),
                         "avg_delay_s": _r(_mean([x["delay"] for x in fl_recs])), "trips_measured": len(fl_recs)}

        # ---- Vissim's own saturated discharge rate (validation of the width-based saturation flow) -----------
        sm = C["discharge"].get(arm, [])
        n_lanes = len(sig_dcps)
        disc = None
        if sm and sum(x["time"] for x in sm) >= MIN_SAT_HEADWAY_S:
            rates = {}
            for ln in {x["lane"] for x in sm}:
                xs = [x for x in sm if x["lane"] == ln]
                rates[ln] = sum(x["pcu"] for x in xs) / sum(x["time"] for x in xs) * 3600.0
            avg = _mean(list(rates.values()))
            disc = sum(rates.get(ln, avg) for ln in range(1, n_lanes + 1))

        return {
            # traffic
            "demand_vph": _r(demand_veh * hour),
            "demand_pcu_h": _r(demand_pcu_h, 0),
            "demand_source": dem_src,
            "observed_arrivals_vph": obs_vph,
            "arrival_match_pct": _r(100.0 * demand_veh * hour / obs_vph) if obs_vph else None,
            "arrivals_vph": _r(len(arr) * hour),
            "vehicles_arrived": len(arr),
            "discharged_vph": _r(len(dis) * hour),
            "discharged_pcu_h": _r(all_pcu * hour, 0),
            "vehicles_discharged": len(dis),
            "modal_counts": cls,
            "free_left_share_pct": _r(100.0 * fl_share) if fl_dcp else None,
            # signal
            "green_s": _r(G), "amber_s": _r(Y), "cycle_s": _r(C_s), "green_to_cycle_ratio": _r(gC, 3),
            "avg_stage_duration_s": _r(_mean(stage_dur)), "stage_count": len(stage_dur),
            "observed_avg_stage_duration_s": _r((obs or {}).get("mean_stage_duration_s", {}).get(s)) if obs else None,
            # capacity
            "approach_width_m": _r(w_app, 2),
            "saturation_flow_pcu_h": _r(S, 0),
            "saturation_flow_source": "Indo-HCM 2017 width-based (w x USF0)",
            "effective_green_s": _r(g_eff),
            "capacity_pcu_h": _r(cap, 0),
            "vc_ratio": _r(vc, 2),
            "vissim_discharge_pcu_h": _r(disc, 0),
            # performance
            "avg_control_delay_s": _r(delay),
            "delay_vehicles": len(delays),
            "delay_measured_from": "release at the model edge" if boundary else "delay section start",
            "delay_is_lower_bound": bool(censored) if boundary else not queue_inside,
            "los": "F" if (vc is not None and vc > 1.0) else hcm_los(delay),
            "avg_queue_m": _r(q_avg), "max_queue_m": _r(q_max),
            "queue_source": "vissim_queue_counter" if qc else "vehicle_record",
            "avg_queued_vehicles": qf.get("avg_queued_vehicles"),
            "queue_includes_beyond_edge": q_beyond,
            "vehicles_beyond_edge_max": beyond_max, "vehicles_beyond_edge_avg": _r(beyond_avg),
            "stops_per_vehicle": _r(stops_pv, 2), "stopped_delay_s": _r(stop_delay), "stops_source": stops_src,
            "stops_is_lower_bound": q_beyond and not profiles,
            "cycles_evaluated": len(cyc), "cycle_failures": fails,
            "cycle_failure_pct": _r(100.0 * fails / len(cyc)) if cyc else None,
            "cycle_failures_lower_bound": queue_full and not boundary,
            "green_utilization_pct": _r(green_util),
            "green_capacity_used_raw_pct": _r(green_use_raw),
            "arrivals_on_green_pct": _r(aog), "platoon_ratio": _r(rp, 2), "arrival_type": hcm_arrival_type(rp),
            "measurement_section_m": _r(coverage),
            "latent_vehicles": lat_n,
            "free_left": bool(sd_man.get("free_left")),
            "free_left_detail": fl_detail,
            # fuel and exhaust emissions of the traffic of this approach: its road, the junction and its exits
            "emissions": self.emis.arms([arm], a, b) if self.emis else None,
            "notes": notes,
        }

    def _junction_kpis(self, j, C):
        m = self.m
        jsig = m["signals"][j]
        stages = list(jsig["stages"].keys())
        j_out = {"signal_type": jsig.get("type"), "window_s": [self.warm, self.end], "stages": {}}
        ref = max(stages, key=lambda s: len(self.eval_cycles(C["sw"][j][s]))) if stages else None
        clen = [c["cycle"] for c in self.eval_cycles(C["sw"][j][ref]) if c["cycle"]] if ref else []
        C_j = _mean(clen)
        j_out["cycle_length_s"] = {"min": _r(min(clen)) if clen else None, "max": _r(max(clen)) if clen else None,
                                   "avg": _r(C_j), "cycles": len(clen)}
        for s in stages:
            j_out["stages"][s] = self._stage_kpis(j, s, C)
        st = list(j_out["stages"].values())
        # demand per minute of all approaches together (demand_vph over time)
        j_out["demand_series"] = self.series([e for s in stages for e in self.demand_events(j, s, C)], j)
        n_d = sum(x["delay_vehicles"] for x in st if x["avg_control_delay_s"] is not None)
        jd = sum(x["avg_control_delay_s"] * x["delay_vehicles"] for x in st if x["avg_control_delay_s"] is not None) / n_d if n_d else None
        j_out["avg_control_delay_s"] = _r(jd)
        # HCM: intersection LOS from control delay only (v/c > 1 makes a stage / lane group F, not the junction)
        j_out["los"] = hcm_los(jd)
        j_out["throughput_vph"] = _r(sum(x["discharged_vph"] or 0 for x in st))
        j_out["throughput_pcu_h"] = _r(sum(x["discharged_pcu_h"] or 0 for x in st), 0)
        j_out["demand_vph"] = _r(sum(x["demand_vph"] or 0 for x in st))
        j_out["demand_pcu_h"] = _r(sum(x["demand_pcu_h"] or 0 for x in st), 0)
        # junction capacity: sum of its stages' capacity (each stage's own green share of the cycle), so the
        # junction-level demand_pcu_h / capacity_pcu_h matches the v/c ratio reported for its busiest stage
        j_out["capacity_pcu_h"] = _r(sum(x["capacity_pcu_h"] or 0 for x in st if x["capacity_pcu_h"] is not None), 0) \
            if any(x["capacity_pcu_h"] is not None for x in st) else None
        w = [(x["delay_vehicles"], x) for x in st]
        n_w = sum(n for n, x in w if x["stopped_delay_s"] is not None)
        j_out["stopped_delay_s"] = _r(sum(n * x["stopped_delay_s"] for n, x in w if x["stopped_delay_s"] is not None) / n_w) if n_w else None
        n_s = sum(n for n, x in w if x["stops_per_vehicle"] is not None)
        j_out["stops_per_vehicle"] = _r(sum(n * x["stops_per_vehicle"] for n, x in w if x["stops_per_vehicle"] is not None) / n_s, 2) if n_s else None
        j_out["max_queue_m"] = max([x["max_queue_m"] for x in st if x["max_queue_m"] is not None] or [None])
        j_out["cycle_failures"] = sum(x["cycle_failures"] for x in st)
        j_out["latent_vehicles"] = sum(x["latent_vehicles"] for x in st)
        # critical degree of saturation (all stages are critical with one stage per approach):
        # X_c = sum(v/s) x C / sum(effective green)
        if C_j and st and all(x["saturation_flow_pcu_h"] and x["effective_green_s"] for x in st):
            y = sum((x["demand_pcu_h"] or 0) * (1.0 - (x["free_left_share_pct"] or 0) / 100.0) / x["saturation_flow_pcu_h"] for x in st)
            j_out["flow_ratio_sum"] = _r(y, 3)
            j_out["critical_vc_ratio"] = _r(y * C_j / sum(x["effective_green_s"] for x in st), 2)
        else:
            j_out["flow_ratio_sum"] = j_out["critical_vc_ratio"] = None
        j_out["emissions"] = self.emis.arms([f"{j}|{s}" for s in stages], self.warm, self.end) if self.emis else None
        return j_out

    def _payload(self, j, C):
        """ATCS 'simulation-data' payload rebuilt from the simulation (junction window)."""
        m = self.m
        obs = (m.get("observed") or {}).get(j) or {}
        stage_timing, cyc, first = {}, 0, None
        for st, a, b in C["stages_iv"].get(j, []):
            if b < self.warm or a > self.end:
                continue
            if first is None:
                first = st
            if st == first:
                cyc += 1
            stage_timing.setdefault(str(max(cyc, 1)), {})[st] = {"start_time": self.epoch(max(a, self.warm), j),
                                                                   "end_time": self.epoch(min(b, self.end), j)}
        vehicle_count = {}
        for s in m["signals"][j]["stages"]:
            arr = [r for r in C["passages"][f"{j}|{s}"]["arrival"] if self.warm <= r["t"] <= self.end]
            vehicle_count[s] = {f"{r['veh']}_{i}": {"zone_entry_time": self.epoch(r["t"], j),
                                                     "class": VEH_TYPE_CLASS.get(r["type"], "car")}
                                for i, r in enumerate(arr)}
        return {"type": "simulation-data", "source": "ptv-vissim",
                "simulation_id": (m.get("scenario") or {}).get("scenario_id") or m.get("model_name"),
                "simulation_no": 1, "junction": j, "junction_id": obs.get("junction_id", ""),
                "window_start": self.epoch(self.warm, j), "window_end": self.epoch(self.end, j),
                "window_sec": round(self.eval_s, 3), "cycles": len(stage_timing),
                "vehicles": sum(len(v) for v in vehicle_count.values()),
                "stage_timing": stage_timing, "vehicle_count": vehicle_count}

    def _trip_metrics(self, recs, dm=None, dist_hint=None):
        """Travel time statistics of a set of trips (Vissim travel time records)."""
        if not recs:
            return {"vehicles": 0}
        tt = [r["tt"] for r in recs]
        tt_m = _mean(tt)
        dist = _mean([r["dist"] for r in recs if r["dist"]]) or dist_hint
        out = {"vehicles": len(recs), "distance_m": _r(dist), "avg_travel_time_s": _r(tt_m)}
        pairs = [(r["tt"], r["tt"] - r["delay"]) for r in recs if r["delay"] is not None and r["tt"] - r["delay"] > 0]
        if pairs:
            ideal = _mean([p[1] for p in pairs])
            out.update(free_flow_travel_time_s=_r(ideal), avg_delay_s=_r(_mean([p[0] - p[1] for p in pairs])),
                       travel_time_index=_r(tt_m / ideal, 2), speed_pct_of_free_flow=_r(100.0 * ideal / tt_m))
        out["avg_speed_kmh"] = _r(dist / tt_m * 3.6) if (dist and tt_m) else None
        if len(recs) >= 20:
            p95 = pctl(tt, 95)
            out.update(travel_time_p95_s=_r(p95), buffer_index=_r((p95 - tt_m) / tt_m, 2),
                       planning_time_index=_r(p95 / out["free_flow_travel_time_s"], 2) if out.get("free_flow_travel_time_s") else None)
        # stops and standstill of the same trips, from the vehicle record (stop_profile); else Vissim's delay measurement
        prof = [p for p in (self.stop_profile(_veh_no(r["veh"]), r["t"] - r["tt"], r["t"]) for r in recs) if p is not None]
        if prof:
            out.update(stops_per_vehicle=_r(sum(p[0] for p in prof) / len(prof), 2),
                       stopped_delay_s=_r(sum(p[1] for p in prof) / len(prof)))
        elif dm:
            out.update(stops_per_vehicle=_r(dm["stops_per_veh"], 2), stopped_delay_s=_r(dm["stop_delay_s"]))
        return out

    def _corridor_link_kpis(self, k, meta, C):
        """One road between two junctions (through movement at the downstream junction): travel time, progression
        (arrivals on green, green band, offsets) and queue storage."""
        m = self.m
        A, B, link = meta["from_junction"], meta["to_junction"], int(meta["link"])
        self.set_window(*self.window_of(A, B))
        recs = self.in_window(C["cor_tt"].get(k, []))
        c_out = dict(meta, window_s=[self.warm, self.end])
        c_out.update(self._trip_metrics(recs, self.db_delay(C["db"], C["dm_idx"].get(("corridor", str(k)), ""), self.warm, self.end),
                                        meta.get("model_distance_m")))
        notes = []
        sb = meta["through"].split("->")[0]
        stB = C["junctions"].get(B, {}).get("stages", {}).get(sb, {})
        detB = m["detectors"].get(f"{B}|{sb}")
        lk = m["links"].get(str(link), {})
        stub = next((v for v in m["links"].values() if v.get("kind") == "exit_stub"
                     and v.get("from_arm") == lk.get("from_arm")), None) if lk.get("split") else None
        if stub:
            c_out["measured_from"] = f"hand-over point {lk.get('handover_m')} m after {A}"
            notes.append(f"exact replay: the travel time covers the last {round(lk.get('length', 0))} m to {B} and "
                         f"junction {B}; vehicles on this road are {B}'s recorded arrivals")
        if c_out.get("speed_pct_of_free_flow") is not None:
            c_out["los"] = urban_street_los(c_out["speed_pct_of_free_flow"], (stB.get("vc_ratio") or 0) > 1.0)
        if 0 < len(recs) < 20:
            notes.append("fewer than 20 vehicles: no travel time percentiles")
        # fuel and exhaust emissions of all traffic on the road
        c_out["emissions"] = self.emis.links(self.road_links(link), self.warm, self.end) if self.emis else None
        if not detB:
            c_out["notes"] = notes
            return c_out
        stop_B = float(detB["stop_pos"])
        start = meta.get("start_pos")
        if start is None:
            start = min(1.0, float(m["links"][str(link)]["length"]) * 0.1)
        greens_B = [(c["g0"], c["g1"]) for c in C["sw"][B][sb]]
        # arrivals on green at B for this platoon: unimpeded arrival at B's stop line from each vehicle's ideal time
        d_stop = stop_B - float(start)
        n_arr = n_green = 0
        for r in recs:
            if r["delay"] is None or not r["dist"]:
                continue
            t_arr = r["t"] - r["tt"] + (r["tt"] - r["delay"]) * d_stop / r["dist"]
            if self.warm <= t_arr <= self.end:
                n_arr += 1
                n_green += in_windows(t_arr, greens_B)
        qB = stB.get("max_queue_m")
        ok = qB is not None and qB <= d_stop - DECEL_MARGIN_M and n_arr >= 20
        aog = 100.0 * n_green / n_arr if ok else None
        if not ok:
            notes.append("too few vehicles or the queue at the downstream junction fills the road: arrivals on green "
                         "not measurable")
        gC = stB.get("green_to_cycle_ratio")
        rp = (aog / 100.0) / gC if (aog is not None and gC) else None
        c_out.update(arrivals_on_green_pct=_r(aog), platoon_ratio=_r(rp, 2), arrival_type=hcm_arrival_type(rp))
        qc = self.db_queue(C["db"], link, self.warm, self.end)
        if qc and qc["max_m"] is not None:
            c_out.update(queue_storage_m=_r(stop_B), avg_queue_m=_r(qc["avg_m"]), max_queue_m=_r(qc["max_m"]),
                         max_queue_storage_ratio=_r(qc["max_m"] / stop_B, 2),
                         avg_queue_storage_ratio=_r(qc["avg_m"] / stop_B, 2) if qc["avg_m"] is not None else None)
            series = qc["series_max_m"]
            if len(series) > 1:
                c_out["time_queue_over_80pct_road_pct"] = _r(100.0 * sum(1 for x in series if x >= 0.8 * stop_B) / len(series))
        # progression: offsets and green band between the upstream stage feeding the road and B's stage, at the
        # speed Vissim vehicles drive without other traffic or signals
        first_link = int(stub["no"]) if stub else link
        feeder = next(((key.split("|")[1], mv) for key, mv in (m.get("movements") or {}).items()
                       if key.startswith(f"{A}|") and int(mv.get("out_link", -1)) == first_link and mv.get("turn") == "through"), None)
        ideal_v = [r["dist"] / (r["tt"] - r["delay"]) for r in recs
                   if r["delay"] is not None and r["dist"] and r["tt"] - r["delay"] > 0]
        C_B = C["junctions"].get(B, {}).get("cycle_length_s", {}).get("avg")
        if feeder and ideal_v and C_B:
            sa, mvA = feeder
            detA = m["detectors"].get(f"{A}|{sa}")
            lenA = float(m["links"][str(detA["link"])]["length"]) if detA else None
            conn_len = float(m["links"][str(mvA["connector"])]["length"]) if str(mvA["connector"]) in m["links"] else None
            stub_len = (float(stub["length"]) + 1.0) if stub else 0.0
            if detA and lenA is not None and conn_len is not None:
                v_prog = statistics.median(ideal_v)
                T = ((lenA - float(detA["stop_pos"])) + conn_len + stub_len + stop_B) / v_prog
                bands, offs, errs, a_green = [], [], [], []
                for c in self.eval_cycles(C["sw"][A][sa]):
                    if c["g1"] + T > self.sim_end:
                        continue
                    a_green.append(c["g1"] - c["g0"])
                    bands.append(overlap(c["g0"] + T, c["g1"] + T, greens_B))
                    nxt = [w["g0"] for w in C["sw"][B][sb] if w["g0"] >= c["g0"]]
                    if nxt:
                        off = min(nxt) - c["g0"]
                        offs.append(off)
                        errs.append(abs(((off - T) + C_B / 2.0) % C_B - C_B / 2.0))
                if bands:
                    c_out["progression"] = {
                        "upstream_stage": sa, "downstream_stage": sb,
                        "progression_speed_kmh": _r(v_prog * 3.6), "progression_time_s": _r(T),
                        "ideal_offset_s": _r(T % C_B), "avg_offset_s": _r(_mean(offs)),
                        "avg_offset_error_s": _r(_mean(errs)), "avg_bandwidth_s": _r(_mean(bands)),
                        "bandwidth_pct_of_upstream_green": _r(100.0 * sum(bands) / sum(a_green)) if sum(a_green) else None,
                        "bandwidth_pct_of_cycle": _r(100.0 * _mean(bands) / C_B), "cycles": len(bands)}
        c_out["notes"] = notes
        self.set_window(self.warm0, self.end0)
        return c_out

    def _corridor_vehicles(self, d, legs, recs, C):
        """The vehicles that drove the whole corridor direction (recs: their end-to-end trips), followed through every
        junction on their own movement travel time records: per junction their delay, stops and arrivals on green;
        per road their trips and the share that reached the next junction without stopping; and the green wave
        efficiency: the share of them that drove on from the first junction to the end of the corridor without
        stopping; and their distance and time after the first signal (crossing its stop line to the end of the
        corridor) for the speed. Other traffic (vehicles turning in or out on the way) is left out."""
        m = self.m
        seq = d["junctions"]
        mv_no = {(v["junction"], v["from_stage"], v["to_stage"]): k for k, v in m["movement_travel_times"].items()}
        # the movement of the corridor traffic at each junction: at the first one from the entry approach onto the
        # road to the second junction, at the others the through movement of the road arriving there
        lk0 = m["corridor_travel_times"].get(str(legs[0]["travel_time_no"])) if legs else None
        out0 = next((k.split("|")[2] for k, mv in (m.get("movements") or {}).items()
                     if k.startswith(f"{seq[0]}|{d['entry']['stage']}|") and lk0
                     and int(mv.get("out_link", -1)) == int(lk0["link"])), None)
        moves = [(seq[0], d["entry"]["stage"], out0)] + [(lg["to_junction"], *(lg.get("through") or "->").split("->"))
                                                         for lg in legs]
        idx, geo = [], []
        for j, a, b in moves:
            k = mv_no.get((j, a, b))
            by_v = defaultdict(list)
            for x in C["mv_tt"].get(k, []) if k else []:
                v = _veh_no(x["veh"])
                if v is not None:
                    by_v[v].append(x)
            idx.append(by_v)
            det = m["detectors"].get(f"{j}|{a}")
            st0 = self._tt_start(m["movement_travel_times"][k]) if k else None
            geo.append((float(det["stop_pos"]) - st0 if det and st0 is not None else None,
                        [(c["g0"], c["g1"]) for c in C["sw"].get(j, {}).get(a, [])]))
        jx = [{"delays": [], "prof": [], "arr": 0, "green": 0} for _ in moves]
        lx = [{"recs": [], "checked": 0, "no_stop": 0} for _ in legs]
        n_wave = n_wave_ok = 0
        after_prof = []                          # (stops, standstill s) after the first signal, as the green wave
        # speed after the first signal: from crossing the first junction's stop line to the end of the corridor
        arm0 = f"{seq[0]}|{d['entry']['stage']}"
        det0, st_r = m["detectors"].get(arm0), d["entry"].get("start_pos")
        d0 = (float(det0["stop_pos"]) - float(st_r)) if det0 and st_r is not None and \
            int(det0["link"]) == int(d["entry"]["link"]) else None
        fc0 = C["first_cross"].get(arm0, {})
        run_d = run_t = 0.0
        n_run = 0
        sig_d = []                               # delay after the first signal (time over its free-flow time)
        for r in recs:
            v = _veh_no(r["veh"])
            t_in, t_out = r["t"] - r["tt"], r["t"]
            t_sl = fc0.get(v)
            if d0 is not None and t_sl is not None and t_in <= t_sl < t_out and r["dist"] and r["dist"] > d0:
                run_d += r["dist"] - d0
                run_t += t_out - t_sl
                n_run += 1
                if r["delay"] is not None and r["tt"] > r["delay"]:
                    ff_rest = (r["tt"] - r["delay"]) * (r["dist"] - d0) / r["dist"]
                    sig_d.append((max(0.0, (t_out - t_sl) - ff_rest), max(0.0, r["delay"]), ff_rest, t_out - t_sl))
            hits = [next((x for x in idx[i].get(v, []) if t_in - 30.0 <= x["t"] - x["tt"] <= t_out + 1.0), None)
                    for i in range(len(moves))]
            for i, x in enumerate(hits):
                if x is None or x["delay"] is None:
                    continue
                jx[i]["delays"].append(x["delay"])
                prof = self.stop_profile(v, x["t"] - x["tt"], x["t"])
                if prof is not None:
                    jx[i]["prof"].append(prof)
                d_stop, greens = geo[i]
                if d_stop and d_stop > 0 and x["dist"] and x["tt"] > x["delay"]:
                    # arrival at the stop line had the vehicle not been held: its own free-flow time over the section
                    jx[i]["arr"] += 1
                    jx[i]["green"] += in_windows(x["t"] - x["tt"] + (x["tt"] - x["delay"]) * d_stop / x["dist"], greens)
            for i, lg in enumerate(legs):        # road i: from junction i to junction i + 1
                lx[i]["recs"].extend(x for x in C["cor_tt"].get(str(lg["travel_time_no"]), [])
                                     if _veh_no(x["veh"]) == v and t_in - 1.0 <= x["t"] - x["tt"] <= t_out + 1.0)
                if hits[i] is not None and hits[i + 1] is not None:
                    prof = self.stop_profile(v, hits[i]["t"], hits[i + 1]["t"])
                    if prof is not None:
                        lx[i]["checked"] += 1
                        lx[i]["no_stop"] += prof[0] == 0
            if hits[0] is not None:              # green wave: no stop after leaving the first junction
                prof = self.stop_profile(v, hits[0]["t"], t_out)
                if prof is not None:
                    n_wave += 1
                    n_wave_ok += prof[0] == 0
                    after_prof.append(prof)
        pct = lambda a, b: _r(100.0 * a / b) if b else None   # noqa: E731
        junctions = [{"corridor_vehicles": len(x["delays"]), "avg_delay_s": _r(_mean(x["delays"])),
                      "stops_per_vehicle": _r(sum(p[0] for p in x["prof"]) / len(x["prof"]), 2) if x["prof"] else None,
                      "stopped_delay_s": _r(sum(p[1] for p in x["prof"]) / len(x["prof"])) if x["prof"] else None,
                      "passed_without_stop_pct": pct(sum(p[0] == 0 for p in x["prof"]), len(x["prof"])),
                      "arrivals_on_green_pct": pct(x["green"], x["arr"])} for x in jx]
        downstream = jx[1:]
        return {"junctions": junctions,
                "legs": [{"recs": x["recs"], "green_wave_efficiency_pct": pct(x["no_stop"], x["checked"])} for x in lx],
                "green_wave_efficiency_pct": pct(n_wave_ok, n_wave), "green_wave_vehicles": n_wave,
                "after_first_signal": (run_d, run_t, n_run),
                # (delay after the first signal, whole-trip delay, free-flow and actual time after the first signal)
                # per vehicle: the same vehicles and the same
                # stretch as the green wave and the speed, so the delay falls when the green wave improves
                "signal_delays": sig_d,
                # stops and standstill after the first signal: the same vehicles and stretch as the green wave
                "stops_after_first_signal": after_prof,
                "arrivals_on_green_pct": pct(sum(x["green"] for x in downstream), sum(x["arr"] for x in downstream))}

    def _corridor_kpis(self, C):
        """Corridors: per direction the end-to-end trip (entry approach of the first junction to the exit of the
        last one) with its legs, and the cumulative result of both directions."""
        out = {}
        for cid, cdef in (self.m.get("corridors") or {}).items():
            names = cdef["junctions"]
            self.set_window(*self.window_of(*names))
            dirs, runs = [], []
            for d in cdef.get("directions", []):
                rno = d.get("route_travel_time_no")
                recs = self.in_window(C["route_tt"].get(str(rno), [])) if rno else []
                dm = self.db_delay(C["db"], C["dm_idx"].get(("corridor", str(rno)), ""), self.warm, self.end) if rno else None
                trip = self._trip_metrics(recs, dm) if rno else {"vehicles": None}
                if rno:
                    # the vehicles that drove this whole direction, by class, and as an hourly rate of the window
                    # (comparable between runs of different length; vehicles is a count)
                    mix = {c: 0 for c in CLASSES}
                    for r in recs:
                        mix[VEH_TYPE_CLASS.get(int(r["type"]) if r["type"] is not None else None, "car")] += 1
                    span = self.end - self.warm
                    trip["vehicle_mix"] = mix
                    trip["vehicles_per_hour"] = _r(len(recs) / span * 3600.0) if span > 0 else None
                legs = []
                for lg in d.get("legs", []):
                    lk = C["corridors"].get(str(lg["travel_time_no"])) or {}
                    legs.append(dict(lg, **{k: v for k, v in lk.items() if k not in ("from_junction", "to_junction")}))
                self.set_window(*self.window_of(*names))
                # junctions passed: delay at each (approach used by the corridor traffic)
                path = []
                for k, jn in enumerate(d["junctions"]):
                    stg = d["entry"]["stage"] if k == 0 else next(
                        (lg.get("through", "").split("->")[0] for lg in legs if lg["to_junction"] == jn), None)
                    sd = (C["junctions"].get(jn, {}).get("stages") or {}).get(stg or "", {})
                    path.append({"junction": jn, "stage": stg, "vc_ratio": sd.get("vc_ratio"),
                                 "avg_control_delay_s": sd.get("avg_control_delay_s"), "los": sd.get("los")})
                if rno:
                    # the corridor's own vehicles: junction delays, roads and green wave of the vehicles that drove the
                    # whole corridor (the approach values above, of all its traffic, are kept as approach_*)
                    cv = self._corridor_vehicles(d, legs, recs, C)
                    for p, cj in zip(path, cv["junctions"]):
                        p.update(approach_avg_control_delay_s=p["avg_control_delay_s"], approach_los=p["los"],
                                 avg_control_delay_s=cj.pop("avg_delay_s"), **cj)
                        p["los"] = hcm_los(p["avg_control_delay_s"])
                    for lg, cl in zip(legs, cv["legs"]):
                        sb = (lg.get("through") or "").split("->")[0]
                        stB = (C["junctions"].get(lg["to_junction"], {}).get("stages") or {}).get(sb, {})
                        for key in ("vehicles", "distance_m", "avg_travel_time_s", "free_flow_travel_time_s", "avg_delay_s",
                                    "travel_time_index", "speed_pct_of_free_flow", "avg_speed_kmh", "travel_time_p95_s",
                                    "buffer_index", "planning_time_index", "stops_per_vehicle", "stopped_delay_s", "los"):
                            lg.pop(key, None)
                        lg.update(self._trip_metrics(cl["recs"], None, lg.get("model_distance_m")))
                        if lg.get("speed_pct_of_free_flow") is not None:
                            lg["los"] = urban_street_los(lg["speed_pct_of_free_flow"], (stB.get("vc_ratio") or 0) > 1.0)
                        aog = next((p.get("arrivals_on_green_pct") for p in path if p["junction"] == lg["to_junction"]), None)
                        gC = stB.get("green_to_cycle_ratio")
                        rp = (aog / 100.0) / gC if (aog is not None and gC) else None
                        lg.update(arrivals_on_green_pct=aog, platoon_ratio=_r(rp, 2), arrival_type=hcm_arrival_type(rp),
                                  green_wave_efficiency_pct=cl["green_wave_efficiency_pct"])
                        lg["notes"] = [n for n in lg.get("notes") or [] if not n.startswith(("fewer than 20", "too few vehicles"))]
                        if 0 < len(cl["recs"]) < 20:
                            lg["notes"].append("fewer than 20 corridor vehicles: no travel time percentiles")
                    trip.update(green_wave_efficiency_pct=cv["green_wave_efficiency_pct"],
                                green_wave_vehicles=cv["green_wave_vehicles"],
                                arrivals_on_green_pct=cv["arrivals_on_green_pct"])
                    # speed after the first signal (the wait there is left out, as for the green wave); the
                    # end-to-end speed (length / travel time, wait included) is kept as end_to_end_speed_kmh
                    run_d, run_t, n_run = cv["after_first_signal"]
                    runs.append((run_d, run_t))
                    trip["end_to_end_speed_kmh"] = trip.get("avg_speed_kmh")
                    trip["avg_speed_kmh"] = _r(run_d / run_t * 3.6) if run_t > 0 else None
                    trip["speed_vehicles"] = n_run
                    # signal delay after the first signal, as the green wave and the speed: the wait at the entry
                    # signal (random arrivals, no coordination can remove it) is reported on its own and the whole
                    # trip's delay is kept as end_to_end_delay_s
                    sd = cv["signal_delays"]
                    trip["end_to_end_delay_s"] = trip.get("avg_delay_s")
                    if sd:
                        after = _mean([x[0] for x in sd])
                        trip["avg_delay_s"] = _r(after)
                        trip["entry_signal_delay_s"] = _r(max(0.0, _mean([x[1] for x in sd]) - after))
                        trip["free_flow_after_first_signal_s"] = _r(_mean([x[2] for x in sd]))
                        trip["time_after_first_signal_s"] = _r(_mean([x[3] for x in sd]))
                    trip["signal_delay_vehicles"] = len(sd)
                    # travel time, distance and stops on the same stretch as the speed, delay, green wave and LOS
                    # (after the first signal), so distance / travel time = speed and the stops agree with the green
                    # wave; the whole trip (entry signal wait included) is kept as end_to_end_*. The travel time
                    # percentiles (p95, buffer and planning time index) stay whole-trip.
                    if sd:
                        tt_a, ff_a = trip["time_after_first_signal_s"], trip["free_flow_after_first_signal_s"]
                        trip.update(end_to_end_travel_time_s=trip.get("avg_travel_time_s"),
                                    end_to_end_free_flow_travel_time_s=trip.get("free_flow_travel_time_s"),
                                    end_to_end_travel_time_index=trip.get("travel_time_index"),
                                    avg_travel_time_s=tt_a, free_flow_travel_time_s=ff_a,
                                    travel_time_index=_r(tt_a / ff_a, 2) if ff_a else None)
                    if n_run:
                        trip["end_to_end_distance_m"] = trip.get("distance_m")
                        trip["distance_m"] = _r(run_d / n_run)
                    st = cv["stops_after_first_signal"]
                    if st:
                        trip.update(end_to_end_stops_per_vehicle=trip.get("stops_per_vehicle"),
                                    end_to_end_stopped_delay_s=trip.get("stopped_delay_s"),
                                    stops_per_vehicle=_r(sum(p[0] for p in st) / len(st), 2),
                                    stopped_delay_s=_r(sum(p[1] for p in st) / len(st)))
                over = any((p["vc_ratio"] or 0) > 1.0 for p in path)
                if trip.get("speed_pct_of_free_flow") is not None:
                    trip["los"] = urban_street_los(trip["speed_pct_of_free_flow"], over)
                # HCM 6 urban street facility LOS: each segment's running time plus the control delay at its
                # downstream junction, so the wait at the first junction (upstream of the facility) is left out -
                # the same stretch as the speed, signal delay and green wave. The whole trip's LOS is kept.
                if trip.get("time_after_first_signal_s"):
                    trip["end_to_end_los"] = trip.get("los")
                    trip["end_to_end_speed_pct_of_free_flow"] = trip.get("speed_pct_of_free_flow")
                    trip["speed_pct_of_free_flow"] = _r(100.0 * trip["free_flow_after_first_signal_s"]
                                                        / trip["time_after_first_signal_s"])
                    over = any((p["vc_ratio"] or 0) > 1.0 for p in path[1:])   # junctions inside the facility
                    trip["los"] = urban_street_los(trip["speed_pct_of_free_flow"], over)
                trip["oversaturated"] = over
                notes = []
                if rno and trip.get("vehicles", 0) < 20:
                    notes.append("fewer than 20 vehicles drove the whole corridor in this direction during the window")
                if not rno:
                    notes.append("no end-to-end trips in exact replay (roads split); see the legs")
                # fuel and exhaust emissions of all traffic on the roads of this direction
                emis = self.emis.links([x for lg in legs for x in self.road_links(lg["link"])], self.warm, self.end) \
                    if self.emis else None
                # traffic on the corridor road per minute (the queue worker's corridor_flow_veh_h over time): the demand
                # of the approach by which the direction enters each junction after the first, averaged over the roads
                roads = [p for p in path[1:] if p.get("stage")] or [p for p in path[:1] if p.get("stage")]
                flow_series = self.series_mean([self.demand_events(p["junction"], p["stage"], C) for p in roads], names[0])
                dirs.append({"direction": d["direction"], "from_junction": d["from_junction"], "to_junction": d["to_junction"],
                             "junctions": d["junctions"], "entry_stage": d["entry"]["stage"], "exit_stage": d["exit"]["stage"],
                             "window_s": [self.warm, self.end], "trip": trip, "junctions_passed": path, "legs": legs,
                             "flow_series": flow_series, "emissions": emis, "notes": notes})
            # cumulative (both directions): vehicle-weighted
            tot = sum((x["trip"].get("vehicles") or 0) for x in dirs)

            def wavg(key):
                pairs = [(x["trip"].get(key), x["trip"].get("vehicles") or 0) for x in dirs if x["trip"].get(key) is not None]
                n = sum(p[1] for p in pairs)
                return sum(v * w for v, w in pairs) / n if n else None

            def ratio_of_sums(num, den):
                """sum(vehicles * num) / sum(vehicles * den) over the directions that have both, e.g. space-mean speed
                = total distance / total travel time, travel time index = total travel time / total free-flow time."""
                ts = [x["trip"] for x in dirs]
                xs = [(t.get("vehicles") or 0, t[num], t[den]) for t in ts if t.get(num) is not None and t.get(den)]
                d = sum(n * b for n, _, b in xs)
                return sum(n * a for n, a, _ in xs) / d if d else None

            def e2e(key):
                """the whole-trip value of key: end_to_end_<key> where the direction has it (after-first-signal
                values replaced key), else key itself"""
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
                       "end_to_end_travel_time_index": _r(ratio_of_sums(e2e("avg_travel_time_s"),
                                                                        e2e("free_flow_travel_time_s")), 2),
                       "end_to_end_stops_per_vehicle": _r(wavg(e2e("stops_per_vehicle")), 2),
                       "end_to_end_stopped_delay_s": _r(wavg(e2e("stopped_delay_s")))}
            for x in dirs:
                for k in [k for k in x["trip"] if k.startswith("_e2e_")]:
                    del x["trip"][k]
            run_t = sum(t for _, t in runs)
            mixes = [x["trip"]["vehicle_mix"] for x in dirs if x["trip"].get("vehicle_mix")]
            rates = [x["trip"]["vehicles_per_hour"] for x in dirs if x["trip"].get("vehicles_per_hour") is not None]
            cum = {"vehicles": tot or None,
                   "vehicle_mix": {c: sum(mx.get(c, 0) for mx in mixes) for c in CLASSES} if mixes else None,
                   "vehicles_per_hour": _r(sum(rates)) if rates else None,
                   "avg_travel_time_s": _r(wavg("avg_travel_time_s")), **e2e_cum,
                   "avg_delay_s": _r(wavg("avg_delay_s")),
                   "entry_signal_delay_s": _r(wavg("entry_signal_delay_s")),
                   "end_to_end_delay_s": _r(wavg("end_to_end_delay_s")),
                   # space-mean speed after the first signal: total distance / total time of both directions
                   "avg_speed_kmh": _r(sum(dd for dd, _ in runs) / run_t * 3.6) if runs and run_t > 0
                   else (_r(sms * 3.6) if sms and not runs else None),
                   "end_to_end_speed_kmh": _r(sms * 3.6) if sms else None,
                   "travel_time_index": _r(ratio_of_sums("avg_travel_time_s", "free_flow_travel_time_s"), 2),
                   "stops_per_vehicle": _r(wavg("stops_per_vehicle"), 2),
                   "stopped_delay_s": _r(wavg("stopped_delay_s")),
                   "total_delay_veh_h": _r(sum((x["trip"].get("end_to_end_delay_s", x["trip"].get("avg_delay_s")) or 0)
                                               * (x["trip"].get("vehicles") or 0)
                                               for x in dirs) / 3600.0, 2) if tot else None,
                   "end_to_end_los": worst_los(x["trip"].get("end_to_end_los", x["trip"].get("los")) for x in dirs)}
            # LOS of both directions from the same totals as the other cumulative values (free-flow time / actual
            # time after the first signal, vehicle-weighted) instead of the worse direction; F when a junction on
            # the corridor is over capacity. The worse direction is kept as worst_direction_los.
            pct_all = ratio_of_sums("free_flow_after_first_signal_s", "time_after_first_signal_s")
            cum["speed_pct_of_free_flow"] = _r(100.0 * pct_all) if pct_all else None
            cum["worst_direction_los"] = worst_los(x["trip"].get("los") for x in dirs)
            cum["los"] = urban_street_los(cum["speed_pct_of_free_flow"], any(x["trip"].get("oversaturated") for x in dirs)) \
                if pct_all else cum["end_to_end_los"]
            legs_all = [lg for x in dirs for lg in x["legs"]]
            aogs = [(lg.get("arrivals_on_green_pct"), lg.get("vehicles") or 0) for lg in legs_all if lg.get("arrivals_on_green_pct") is not None]
            cum["arrivals_on_green_pct"] = _r(sum(a * n for a, n in aogs) / sum(n for _, n in aogs)) if aogs and sum(n for _, n in aogs) else None
            if any(x["trip"].get("green_wave_vehicles") is not None for x in dirs):
                # the corridor's own vehicles (end-to-end trips), as in each direction
                cum["arrivals_on_green_pct"] = _r(wavg("arrivals_on_green_pct"))
                gw = [(x["trip"]["green_wave_efficiency_pct"], x["trip"]["green_wave_vehicles"]) for x in dirs
                      if x["trip"].get("green_wave_efficiency_pct") is not None and x["trip"].get("green_wave_vehicles")]
                cum["green_wave_efficiency_pct"] = _r(sum(p * n for p, n in gw) / sum(n for _, n in gw)) if gw else None
                cum["green_wave_vehicles"] = sum(x["trip"].get("green_wave_vehicles") or 0 for x in dirs)
            cum["emissions"] = self.emis.links([x for lg in legs_all for x in self.road_links(lg["link"])],
                                               *self.window_of(*names)) if self.emis else None
            fs = [x["flow_series"] for x in dirs if x.get("flow_series")]
            cum["flow_series"] = self.series_sum(fs) if fs else None
            out[cid] = {"corridor_id": cid, "name": cdef.get("name"), "junctions": names, "window_s": [self.warm, self.end],
                        "cumulative": cum, "directions": dirs}
        self.set_window(self.warm0, self.end0)
        return out

    # -----------------------------------------------------------------------
    def compute(self):
        m = self.m
        C = {"jdet": m.get("junction_details") or {}}
        C["stages_iv"] = self.stage_intervals()
        C["passages"] = self.detector_passages()
        C["mv_tt"], C["cor_tt"], C["route_tt"], ped_tt = self.travel_times()
        C["queues"] = self.queues()
        latent, removed, other_warn = self.latent_demand()
        C["latent"] = latent
        C["db"] = self.read_db()
        C["sw"] = self.signal_windows()
        C["dm_idx"] = self._dm_index()

        # stop-line crossings per approach, sorted, and each vehicle's first crossing time
        cross, cross_t, first_cross = {}, {}, {}
        for arm in m["detectors"]:
            rs = sorted(C["passages"][arm]["stopline"], key=lambda r: r["t"])
            cross[arm], cross_t[arm] = rs, [r["t"] for r in rs]
            fc = {}
            for r in rs:
                fc.setdefault(r["veh"], r["t"])
            first_cross[arm] = fc
        C["first_cross"] = first_cross
        C["crossings_in"] = lambda arm, a, b: cross.get(arm, [])[bisect.bisect_left(cross_t.get(arm, []), a):
                                                                 bisect.bisect_right(cross_t.get(arm, []), b)]

        junctions, payloads, C["discharge"] = {}, {}, {}
        for j, jsig in m["signals"].items():
            self.set_window(*self.window_of(j))
            for s in jsig["stages"]:
                arm = f"{j}|{s}"
                if arm in cross:
                    C["discharge"][arm] = self.discharge_samples(arm, self.eval_cycles(C["sw"][j][s]), cross[arm])
            junctions[j] = self._junction_kpis(j, C)
            payloads[j] = self._payload(j, C)
        C["junctions"] = junctions
        self.set_window(self.warm0, self.end0)

        corridors_links = {k: self._corridor_link_kpis(k, meta, C) for k, meta in m["corridor_travel_times"].items()}
        C["corridors"] = corridors_links
        corridors = self._corridor_kpis(C)
        peds = self.pedestrian_kpis(ped_tt)
        for j, pk in (peds or {}).items():
            if j in junctions:
                junctions[j]["pedestrians"] = pk

        # network
        w_d = [(sd["avg_control_delay_s"], sd["delay_vehicles"]) for jd in junctions.values() for sd in jd["stages"].values()
               if sd.get("avg_control_delay_s") is not None and sd.get("delay_vehicles")]
        n_d = sum(n for _, n in w_d)
        net_delay = sum(d * n for d, n in w_d) / n_d if n_d else None
        network = {"vehicles_measured": n_d, "avg_control_delay_s": _r(net_delay), "los": hcm_los(net_delay),
                   "eval_window_s": [self.warm0, self.end0], "latent_vehicles_total": sum(latent.values())}
        npf = C["db"]["netperf"]
        if npf:
            h = lambda x: _r(x / 3600.0, 2) if x is not None else None   # noqa: E731  (s -> h)
            ev = m.get("evaluation") or {}
            network["vissim_network_performance"] = {
                "period_s": [ev.get("from_s", int(self.warm0)), ev.get("to_s", int(self.sim_end))],
                "vehicles_arrived": npf.get("VEHARR"), "vehicles_in_network_at_end": npf.get("VEHACT"),
                "avg_delay_s": _r(npf.get("DELAYAVG")), "avg_stops": _r(npf.get("STOPSAVG"), 2),
                "avg_standstill_s": _r(npf.get("DELAYSTOPAVG")), "avg_speed_kmh": _r(npf.get("SPEEDAVG")),
                "total_delay_veh_h": h(npf.get("DELAYTOT")), "total_standstill_veh_h": h(npf.get("DELAYSTOPTOT")),
                "total_stops": npf.get("STOPSTOT"), "total_travel_time_veh_h": h(npf.get("TRAVTMTOT")),
                "total_distance_km": _r((npf.get("DISTTOT") or 0) / 1000.0),
                "latent_demand_veh": npf.get("DEMANDLATENT"), "latent_delay_veh_h": h(npf.get("DELAYLATENT"))}
        # stops of every vehicle in the network during the evaluation period, counted on its vehicle record as at the
        # approaches (Vissim's network total adds a stop every time a vehicle creeps forward in a queue)
        ev = m.get("evaluation") or {}
        f0, f1 = float(ev.get("from_s", self.warm0)), float(ev.get("to_s", self.sim_end))
        prof = []
        for veh, tt in self.trace_t.items():
            i = bisect.bisect_left(tt, f0 - 1e-6)
            if i < len(tt) and tt[i] <= f1 + 1e-6:
                prof.append(self.stop_profile(veh, f0, f1))
        if prof:
            n_st = sum(p[0] for p in prof)
            network["stops_vehicle_record"] = {"vehicles": len(prof), "total_stops": n_st,
                                               "stops_per_vehicle": _r(n_st / len(prof), 2)}
        vc_list = [(sd["vc_ratio"], j, s) for j, jd in junctions.items() for s, sd in jd["stages"].items() if sd.get("vc_ratio") is not None]
        dl_list = [(jd["avg_control_delay_s"], j) for j, jd in junctions.items() if jd.get("avg_control_delay_s") is not None]
        network["bottleneck"] = {
            "highest_vc_approach": ({"junction": max(vc_list)[1], "stage": max(vc_list)[2], "vc_ratio": max(vc_list)[0]} if vc_list else None),
            "highest_delay_junction": ({"junction": max(dl_list)[1], "avg_control_delay_s": max(dl_list)[0]} if dl_list else None)}
        vehicle_match = self.vehicle_match(C["passages"])
        if vehicle_match:
            network["vehicle_match"] = vehicle_match["totals"]
        network["vehicles_removed_lane_change"] = removed
        # validation: Vissim's saturated discharge vs the width-based saturation flow
        pairs = [(sd["vissim_discharge_pcu_h"], sd["saturation_flow_pcu_h"]) for jd in junctions.values()
                 for sd in jd["stages"].values() if sd.get("vissim_discharge_pcu_h") and sd.get("saturation_flow_pcu_h")]
        network["discharge_validation"] = {
            "approaches_with_standing_queues": len(pairs),
            "vissim_discharge_to_width_saturation_ratio": _r(sum(p[0] for p in pairs) / sum(p[1] for p in pairs), 2) if pairs else None}
        network["emissions"] = self.emis.network(self.warm0, self.end0) if self.emis else None
        emission_model = {"method": "power-based instantaneous fuel model per vehicle class (Akcelik / ARRB, as in SIDRA), "
                                    "calibrated to Indian real-world CO2 per km; CO2 from the fuel (India GHG Program); "
                                    "CO, HC, NOx, PM from ARAI emission factors per kg of CO2 (vehicle_emissions.py)",
                          "classes": self.emission_model.calibration} if self.emis else None
        return {"model": m.get("model_name"), "scenario": m.get("scenario"), "signal_mode": m.get("signal_mode"),
                "demand_mode": (m.get("time_base") or {}).get("demand_mode"),
                "files": self.files, "network": network, "junctions": junctions, "corridor_links": corridors_links,
                "corridors": corridors, "latent_demand": latent, "vissim_warnings": other_warn[:50],
                "pedestrians": peds, "vehicle_match": vehicle_match, "emission_model": emission_model,
                "notes": m.get("notes", [])}, payloads


# ---------------------------------------------------------------------------
# Clean results JSON
# ---------------------------------------------------------------------------

def _ist(epoch_ms):
    return datetime.fromtimestamp(epoch_ms / 1000.0, tz=IST).isoformat(timespec="seconds") if epoch_ms else None


def build_clean_results(kpis, manifest, model_dir):
    """simulation_results.json: junctions (overall metrics + one entry per stage) and corridors (cumulative,
    per direction, legs), with clear ids and names only."""
    m = manifest
    tb = m.get("time_base") or {}
    jdet = m.get("junction_details") or {}
    sc = m.get("scenario") or {}
    run = m.get("run") or {}
    t0s = tb.get("per_junction_t0_ms") or {}

    def jwin_ist(j, w):
        base = t0s.get(j, tb.get("t0_epoch_ms"))
        return {"start": _ist(base + (w[0] - tb["warmup_s"]) * 1000), "end": _ist(base + (w[1] - tb["warmup_s"]) * 1000),
                "duration_s": _r(w[1] - w[0])}

    junctions = []
    for j, jd in kpis["junctions"].items():
        jm = jdet.get(j, {})
        peds = jd.get("pedestrians") or {}
        stages = []
        for s, sd in jd["stages"].items():
            st = (jm.get("stages") or {}).get(s, {})
            pc = (peds.get("crossings") or {}).get(s)
            fd = sd.get("free_left_detail")
            to_road = ((jm.get("stages") or {}).get((fd or {}).get("to_stage") or "", {}) or {}).get("road_name")
            stage = {
                "stage_id": s,
                "approach": st.get("osm_direction") or st.get("approach_direction"),
                "road_name": st.get("road_name"),
                "lanes": st.get("inbound_lanes"),
                "approach_width_m": sd.get("approach_width_m"),
                "free_left": ({"to_stage": fd["to_stage"], "to_road": to_road, "type": st.get("free_left_type"),
                               "vehicles_per_hour": fd.get("veh_h"), "share_of_approach_pct": fd.get("share_pct"),
                               "turning_share_used_pct": fd.get("turning_share_used_pct"),
                               "avg_travel_time_s": fd.get("avg_travel_time_s"), "avg_delay_s": fd.get("avg_delay_s")}
                              if fd else None),
                "demand_veh_h": sd.get("demand_vph"),
                "demand_pcu_h": sd.get("demand_pcu_h"),
                "recorded_veh_h": sd.get("observed_arrivals_vph"),
                "throughput_veh_h": sd.get("discharged_vph"),
                "vehicle_mix": sd.get("modal_counts"),
                "green_s": sd.get("green_s"),
                "amber_s": sd.get("amber_s"),
                "cycle_s": sd.get("cycle_s"),
                "green_ratio": sd.get("green_to_cycle_ratio"),
                "saturation_flow_pcu_h": sd.get("saturation_flow_pcu_h"),
                "capacity_pcu_h": sd.get("capacity_pcu_h"),
                "vc_ratio": sd.get("vc_ratio"),
                "avg_control_delay_s": sd.get("avg_control_delay_s"),
                "los": sd.get("los"),
                "avg_queue_m": sd.get("avg_queue_m"),
                "max_queue_m": sd.get("max_queue_m"),
                "queue_includes_beyond_edge": sd.get("queue_includes_beyond_edge"),
                "stops_per_vehicle": sd.get("stops_per_vehicle"),
                "stops_is_lower_bound": sd.get("stops_is_lower_bound"),
                "stopped_delay_s": sd.get("stopped_delay_s"),
                "green_utilization_pct": sd.get("green_utilization_pct"),
                "cycle_failures": sd.get("cycle_failures"),
                "cycles": sd.get("cycles_evaluated"),
                "arrivals_on_green_pct": sd.get("arrivals_on_green_pct"),
                "vehicles_unable_to_enter": sd.get("latent_vehicles") or 0,
                "emissions": sd.get("emissions"),
                "notes": sd.get("notes") or [],
            }
            if pc:          # only when pedestrians were simulated
                stage["pedestrian_crossing"] = {"crossing_length_m": pc.get("crossing_length_m"), "marked_zebra": pc.get("marked_zebra"),
                                                "pedestrians_per_hour": pc.get("pedestrians_per_hour"),
                                                "avg_wait_s": pc.get("avg_wait_s"), "max_wait_s": pc.get("max_wait_s"),
                                                "volume_source": pc.get("volume_source")}
            stages.append(stage)
        w = jd.get("window_s") or [tb.get("warmup_s"), tb.get("eval_end_s")]
        metrics = {
            "demand_veh_h": jd.get("demand_vph"), "demand_pcu_h": jd.get("demand_pcu_h"),
            "throughput_veh_h": jd.get("throughput_vph"), "throughput_pcu_h": jd.get("throughput_pcu_h"),
            "avg_control_delay_s": jd.get("avg_control_delay_s"), "los": jd.get("los"),
            "critical_vc_ratio": jd.get("critical_vc_ratio"),
            "cycle_length_s": jd.get("cycle_length_s"),
            "max_queue_m": jd.get("max_queue_m"),
            "stops_per_vehicle": jd.get("stops_per_vehicle"), "stopped_delay_s": jd.get("stopped_delay_s"),
            "cycle_failures": jd.get("cycle_failures"),
            "vehicles_unable_to_enter": jd.get("latent_vehicles"),
            "emissions": jd.get("emissions"),
        }
        fls = [x["free_left"] for x in stages if x.get("free_left")]
        if fls:
            metrics["free_left_veh_h"] = _r(sum(f.get("vehicles_per_hour") or 0 for f in fls))
        if peds:
            metrics["pedestrians"] = {"crossings": len(peds.get("crossings") or {}), "pedestrians_crossed": peds.get("pedestrians_crossed"),
                                      "avg_wait_s": peds.get("avg_wait_s"), "max_wait_s": peds.get("max_wait_s")}
        junctions.append({
            "junction_id": jm.get("junction_code"),
            "junction_name": j,
            "latitude": jm.get("latitude"),
            "longitude": jm.get("longitude"),
            "evaluation_window": jwin_ist(j, w),
            "metrics": metrics,
            "stages": stages,
        })

    def leg_json(lg):
        pr = lg.get("progression") or {}
        return {"leg_id": lg["leg_id"], "from_junction": lg["from_junction"], "to_junction": lg["to_junction"],
                "road_name": lg.get("road_name"), "road_length_m": lg.get("road_distance_m"),
                "vehicles": lg.get("vehicles"), "avg_travel_time_s": lg.get("avg_travel_time_s"),
                "free_flow_travel_time_s": lg.get("free_flow_travel_time_s"), "avg_delay_s": lg.get("avg_delay_s"),
                "avg_speed_kmh": lg.get("avg_speed_kmh"), "travel_time_index": lg.get("travel_time_index"),
                "stops_per_vehicle": lg.get("stops_per_vehicle"), "los": lg.get("los"),
                "arrivals_on_green_pct": lg.get("arrivals_on_green_pct"),
                "green_band_s": pr.get("avg_bandwidth_s"), "offset_error_s": pr.get("avg_offset_error_s"),
                "green_wave_efficiency_pct": lg.get("green_wave_efficiency_pct"),
                "signal_band_efficiency_pct": pr.get("bandwidth_pct_of_upstream_green"),
                "max_queue_to_road_length": lg.get("max_queue_storage_ratio"), "emissions": lg.get("emissions")}

    def green_wave(legs, own=None):
        """Progression of a corridor direction (or both). own: the values of the corridor's own vehicles (end-to-end
        trips: arrivals on green at the junctions after the first, green wave efficiency = share of them that drove
        from the first junction to the end without stopping); else from the legs, vehicle-weighted. The signal
        timing alone: green band and signal band efficiency (band / green of the upstream stage feeding the road:
        100 = a platoon leaving on green at free-flow speed reaches the next junction on green)."""
        def vw(value):
            pairs = [(v, lg.get("vehicles") or 0) for lg in legs for v in [value(lg)] if v is not None]
            n = sum(w for _, w in pairs)
            return _r(sum(v * w for v, w in pairs) / n) if n else None
        own = own or {}
        mine = own.get("green_wave_vehicles") is not None
        return {"arrivals_on_green_pct": own.get("arrivals_on_green_pct") if mine else vw(lambda lg: lg.get("arrivals_on_green_pct")),
                "green_wave_efficiency_pct": own.get("green_wave_efficiency_pct") if mine else vw(lambda lg: lg.get("green_wave_efficiency_pct")),
                "green_band_s": vw(lambda lg: (lg.get("progression") or {}).get("avg_bandwidth_s")),
                "signal_band_efficiency_pct": vw(lambda lg: (lg.get("progression") or {}).get("bandwidth_pct_of_upstream_green"))}

    corridors = []
    codes = {j: (jdet.get(j) or {}).get("junction_code") for j in jdet}
    for cid, c in (kpis.get("corridors") or {}).items():
        dirs = []
        for d in c["directions"]:
            t = d["trip"]
            dirs.append({"direction": d["direction"], "from_junction": d["from_junction"], "to_junction": d["to_junction"],
                         # length, travel time, speed, delay, stops and LOS after the first signal (one stretch, so
                         # length / travel time = speed); the whole trip as end_to_end_*
                         "metrics": {"vehicles": t.get("vehicles"), "vehicle_mix": t.get("vehicle_mix"),
                                     "vehicles_per_hour": t.get("vehicles_per_hour"), "length_m": t.get("distance_m"),
                                     "end_to_end_length_m": t.get("end_to_end_distance_m", t.get("distance_m")),
                                     "avg_travel_time_s": t.get("avg_travel_time_s"),
                                     "end_to_end_travel_time_s": t.get("end_to_end_travel_time_s", t.get("avg_travel_time_s")),
                                     "free_flow_travel_time_s": t.get("free_flow_travel_time_s"),
                                     "end_to_end_travel_time_index": t.get("end_to_end_travel_time_index",
                                                                           t.get("travel_time_index")),
                                     "end_to_end_stops_per_vehicle": t.get("end_to_end_stops_per_vehicle",
                                                                           t.get("stops_per_vehicle")),
                                     "end_to_end_stopped_delay_s": t.get("end_to_end_stopped_delay_s",
                                                                         t.get("stopped_delay_s")),
                                     "avg_delay_s": t.get("avg_delay_s"), "entry_signal_delay_s": t.get("entry_signal_delay_s"),
                                     "end_to_end_delay_s": t.get("end_to_end_delay_s"), "avg_speed_kmh": t.get("avg_speed_kmh"),
                                     "end_to_end_speed_kmh": t.get("end_to_end_speed_kmh"),
                                     "travel_time_index": t.get("travel_time_index"),
                                     "travel_time_p95_s": t.get("travel_time_p95_s"), "buffer_index": t.get("buffer_index"),
                                     "stops_per_vehicle": t.get("stops_per_vehicle"), "stopped_delay_s": t.get("stopped_delay_s"),
                                     "los": t.get("los"), "end_to_end_los": t.get("end_to_end_los"),
                                     "speed_pct_of_free_flow": t.get("speed_pct_of_free_flow"),
                                     **green_wave(d["legs"], t), "emissions": d.get("emissions")},
                         "legs": [leg_json(lg) for lg in d["legs"]]})
        both = green_wave([lg for d in c["directions"] for lg in d["legs"]], c["cumulative"])
        cum = dict(c["cumulative"], **both)
        corridors.append({"corridor_id": cid, "corridor_name": c.get("name"), "junction_ids": [codes.get(n) for n in c["junctions"]],
                          "junctions": c["junctions"], "cumulative": cum, "directions": dirs})

    net = kpis.get("network") or {}
    npf = net.get("vissim_network_performance") or {}
    return {
        "simulation": {
            "run_id": os.path.basename(os.path.abspath(model_dir)),
            # ATCS ids of the request (vissim_queue_worker.py); a run made by hand: the scenario file's scenario_id
            "scenario_id": (sc["atcs"].get("scenario_id") if isinstance(sc.get("atcs"), dict) else sc.get("scenario_id")),
            "atcs_run_id": (sc.get("atcs") or {}).get("run_id"),
            "simulation_id": (sc.get("atcs") or {}).get("simulation_id"),
            "simulation_ids": (sc.get("atcs") or {}).get("simulation_ids") or {},
            "scenario_name": sc.get("scenario_name"),
            "network": run.get("network") or ("corridor" if sc.get("corridor_id") else "all"),
            "corridor_id": sc.get("corridor_id"),
            "simulator": "PTV Vissim 2026 (Student)" if m.get("license_type") == "student" else "PTV Vissim 2026",
            "signal_control": "replay of the recorded ATCS stage timings" if m.get("signal_mode") == "replay" else "signal plan",
            "demand": {"continuous": "recorded vehicles enter at the network boundary and drive through the network",
                       "exact": "every approach receives exactly its recorded vehicles",
                       "flow": "hourly flows"}.get(tb.get("demand_mode"), tb.get("demand_mode")),
            "simulated_period_s": tb.get("sim_period_s"),
            "warmup_s": tb.get("warmup_s"),
            "recorded_date": _ist(tb.get("t0_epoch_ms"))[:10] if tb.get("t0_epoch_ms") else None,
            "generated_at": datetime.now(tz=IST).isoformat(timespec="seconds"),
            "capacity_method": "Indo-HCM 2017 width-based saturation flow x measured green / cycle",
            "pcu_factors": m.get("pcu_factors"),
        },
        "network_summary": {"vehicles_completed": npf.get("vehicles_arrived"), "avg_delay_s": npf.get("avg_delay_s"),
                            "avg_speed_kmh": npf.get("avg_speed_kmh"), "total_delay_veh_h": npf.get("total_delay_veh_h"),
                            "vehicles_unable_to_enter": net.get("latent_vehicles_total"), "emissions": net.get("emissions")},
        "junctions": junctions,
        "corridors": corridors,
    }


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------

def write_outputs(model_dir, kpis, payloads, observed_payloads=None):
    out = os.path.join(model_dir, "results")
    os.makedirs(os.path.join(out, "atcs_payloads"), exist_ok=True)
    for j, p in payloads.items():
        with open(os.path.join(out, "atcs_payloads", f"{j.replace(' ', '_').lower()}.json"), "w", encoding="utf-8") as f:
            json.dump(p, f, indent=2)
    # the formula-based ATCS engine output is no longer produced: every value now comes from Vissim
    for stale in ("junction_performance_from_vissim.json", "live_map.html", "live_map_data.js"):
        fp = os.path.join(out, stale)
        if os.path.exists(fp):
            os.remove(fp)

    rows = []
    for j, jd in kpis["junctions"].items():
        for s, sd in jd["stages"].items():
            rows.append({
                "junction": j, "stage": s,
                "recorded_veh_h": sd["observed_arrivals_vph"], "vissim_demand_veh_h": sd["demand_vph"],
                "vissim_zone_arrivals_veh_h": sd["arrivals_vph"], "vissim_throughput_veh_h": sd["discharged_vph"],
                "recorded_stage_s": sd["observed_avg_stage_duration_s"], "vissim_stage_s": sd["avg_stage_duration_s"],
                "approach_width_m": sd["approach_width_m"], "saturation_flow_pcu_h": sd["saturation_flow_pcu_h"],
                "vissim_discharge_pcu_h": sd["vissim_discharge_pcu_h"], "capacity_pcu_h": sd["capacity_pcu_h"],
                "demand_pcu_h": sd["demand_pcu_h"], "vc_ratio": sd["vc_ratio"],
                "delay_s": sd["avg_control_delay_s"], "los": sd["los"],
                "avg_queue_m": sd["avg_queue_m"], "max_queue_m": sd["max_queue_m"],
                "stops_per_veh": sd["stops_per_vehicle"], "cycle_failures": sd["cycle_failures"],
                "green_utilization_pct": sd["green_utilization_pct"], "arrivals_on_green_pct": sd["arrivals_on_green_pct"],
            })
    kpis["comparison"] = rows
    with open(os.path.join(out, "comparison.csv"), "w", newline="", encoding="utf-8") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    with open(os.path.join(model_dir, "model_manifest.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)
    clean = build_clean_results(kpis, manifest, model_dir)
    with open(os.path.join(out, "simulation_results.json"), "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2, ensure_ascii=False)
    kpis["results_json"] = os.path.join(out, "simulation_results.json")
    with open(os.path.join(out, "vissim_kpis.json"), "w", encoding="utf-8") as f:
        json.dump(kpis, f, indent=2, default=str)
    try:
        import vissim_network_editor
        kpis["network_editor_html"] = vissim_network_editor.build(model_dir, kpis, clean)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"  [WARN] network editor viewer failed: {e}")
    try:
        import vissim_report
        kpis["report_html"] = vissim_report.build_report(model_dir, kpis, manifest, clean)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"  [WARN] HTML report failed: {e}")
    return out


def print_summary(kpis):
    fmt_ = lambda v, n=1: "-" if v is None else (f"{v:.{n}f}" if isinstance(v, float) else str(v))  # noqa: E731
    n = kpis["network"]
    print("\n" + "=" * 118)
    print(f" VISSIM RESULTS | signals: {kpis.get('signal_mode')} | demand: {kpis.get('demand_mode')} | "
          f"network delay {fmt_(n['avg_control_delay_s'])} s/veh (LOS {n['los'] or '-'})")
    print("=" * 118)
    print(f" {'Junction':20s} {'Stg':5s} {'Rec vph':>7s} {'Dem vph':>7s} {'PCU/h':>6s} {'w m':>5s} {'Sat':>5s} {'Cap':>5s} "
          f"{'v/c':>5s} {'Green':>5s} {'Cyc':>5s} {'Delay':>6s} {'LOS':>3s} {'Qavg':>5s} {'Qmax':>5s} {'Stops':>5s} "
          f"{'Fail':>5s} {'GUtil%':>6s} {'AOG%':>5s} {'Latent':>6s}")
    for j, jd in kpis["junctions"].items():
        for s, d in jd["stages"].items():
            sname = s + ("FL" if d.get("free_left") else "")
            print(f" {j[:20]:20s} {sname:5s} {fmt_(d['observed_arrivals_vph'], 0):>7s} {fmt_(d['demand_vph'], 0):>7s} "
                  f"{fmt_(d['demand_pcu_h'], 0):>6s} {fmt_(d['approach_width_m']):>5s} {fmt_(d['saturation_flow_pcu_h'], 0):>5s} "
                  f"{fmt_(d['capacity_pcu_h'], 0):>5s} {fmt_(d['vc_ratio'], 2):>5s} {fmt_(d['green_s']):>5s} {fmt_(d['cycle_s']):>5s} "
                  f"{fmt_(d['avg_control_delay_s']):>6s} {d['los'] or '-':>3s} {fmt_(d['avg_queue_m']):>5s} {fmt_(d['max_queue_m']):>5s} "
                  f"{('>' if d.get('stops_is_lower_bound') else '') + fmt_(d['stops_per_vehicle'], 2):>5s} {str(d['cycle_failures']) + '/' + str(d['cycles_evaluated']):>5s} "
                  f"{fmt_(d['green_utilization_pct']):>6s} {fmt_(d['arrivals_on_green_pct']):>5s} {fmt_(d.get('latent_vehicles') or None):>6s}")
        cl = jd.get("cycle_length_s") or {}
        pk = jd.get("pedestrians") or {}
        print(f" {'':20s} ALL   throughput {fmt_(jd['throughput_vph'], 0)} veh/h, delay {fmt_(jd['avg_control_delay_s'])} s "
              f"(LOS {jd['los'] or '-'}), critical v/c {fmt_(jd.get('critical_vc_ratio'), 2)}, cycle "
              f"{fmt_(cl.get('min'))}-{fmt_(cl.get('max'))} s, stops {fmt_(jd.get('stops_per_vehicle'), 2)}/veh"
              + (f", pedestrians {pk.get('pedestrians_crossed')} (wait {fmt_(pk.get('avg_wait_s'))} s)" if pk else ""))
        print(" " + "-" * 116)
    dv = n.get("discharge_validation") or {}
    if dv.get("vissim_discharge_to_width_saturation_ratio"):
        print(f" Vissim saturated discharge / Indo-HCM width-based saturation flow = {dv['vissim_discharge_to_width_saturation_ratio']} "
              f"({dv['approaches_with_standing_queues']} approaches with standing queues)")
    vm = kpis.get("vehicle_match")
    if vm:
        t = vm["totals"]
        print(f" Recorded vehicles injected at the boundary: {t['input_vehicles']} -> seen at the ATCS zones {t['vissim_vehicles']} "
              f"({t['match_pct']}% by approach & class, median timing offset {t['median_time_offset_s']} s)"
              + (f"; internal approaches: recorded {t['internal_recorded_vehicles']} vs Vissim {t['internal_vissim_vehicles']}"
                 if t.get("internal_recorded_vehicles") else ""))
    for cid, c in (kpis.get("corridors") or {}).items():
        cu = c["cumulative"]
        print(f"\n CORRIDOR {cid}: {c['name']}  | both directions: {cu['vehicles']} trips, TT {fmt_(cu['avg_travel_time_s'])} s, "
              f"delay {fmt_(cu['avg_delay_s'])} s, {fmt_(cu['avg_speed_kmh'])} km/h, TTI {fmt_(cu['travel_time_index'], 2)}, "
              f"stops {fmt_(cu['stops_per_vehicle'], 2)}, LOS {cu['los'] or '-'}")
        for d in c["directions"]:
            t = d["trip"]
            print(f"   {d['direction']:10s} {d['from_junction']} -> {d['to_junction']}: {t.get('vehicles')} trips, "
                  f"{fmt_(t.get('distance_m'), 0)} m, TT {fmt_(t.get('avg_travel_time_s'))} s (free {fmt_(t.get('free_flow_travel_time_s'))}), "
                  f"delay {fmt_(t.get('avg_delay_s'))} s, {fmt_(t.get('avg_speed_kmh'))} km/h, stops {fmt_(t.get('stops_per_vehicle'), 2)}, "
                  f"LOS {t.get('los') or '-'} (after the first signal)"
                  + (f"; whole trip {fmt_(t.get('end_to_end_distance_m'), 0)} m, TT {fmt_(t.get('end_to_end_travel_time_s'))} s, "
                     f"delay {fmt_(t.get('end_to_end_delay_s'))} s, {fmt_(t.get('end_to_end_speed_kmh'))} km/h, "
                     f"stops {fmt_(t.get('end_to_end_stops_per_vehicle'), 2)}, LOS {t.get('end_to_end_los') or '-'}"
                     if t.get("end_to_end_travel_time_s") is not None else ""))
            for lg in d["legs"]:
                pr = lg.get("progression") or {}
                print(f"      {lg['leg_id']}: {lg['from_junction']} -> {lg['to_junction']}: {lg.get('vehicles')} veh, "
                      f"TT {fmt_(lg.get('avg_travel_time_s'))} s, delay {fmt_(lg.get('avg_delay_s'))} s, "
                      f"{fmt_(lg.get('avg_speed_kmh'))} km/h, AOG {fmt_(lg.get('arrivals_on_green_pct'))}%, "
                      f"band {fmt_(pr.get('avg_bandwidth_s'))} s, LOS {lg.get('los') or '-'}")
    lat = kpis.get("latent_demand") or {}
    if lat:
        print("\n OVERSATURATION (Vissim: 'vehicle input could not be finished completely'):")
        for arm, k in sorted(lat.items(), key=lambda kv: -kv[1]):
            print(f"   {arm.replace('|', ' ')}: {k} vehicles could not enter the model")


def main():
    ap = argparse.ArgumentParser(description="Parse Vissim outputs into ATCS junction and corridor metrics")
    ap.add_argument("model_dir")
    args = ap.parse_args()
    r = VissimResults(args.model_dir)
    missing = r.check()
    if missing:
        print(f"[WARN] Missing Vissim output files: {missing} in {r.dir}")
    kpis, payloads = r.compute()
    out = write_outputs(args.model_dir, kpis, payloads)
    print_summary(kpis)
    print(f"\n[OK] Results written to {out}")


if __name__ == "__main__":
    main()
