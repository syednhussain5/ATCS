"""
vissim_model_builder.py
=============================================================================
Generates a complete PTV Vissim network (.inpx) for the Nagpur 5-junction ATCS
corridor directly from the ATCS data (junction_info.json + simulation-data
payloads). No COM interface is required, so this works with Vissim Student.

What gets generated:
  * Links / connectors for every junction arm (left-hand traffic, lane counts
    and widths from junction_info.json, inter-junction roads from 'connections').
  * Indian vehicle mix: two-wheeler (motorbike 3D model), auto-rickshaw, car,
    bus, truck, plus a lateral "mixed traffic" driving behaviour.
  * Vehicle inputs + static routes calibrated to the observed stage (approach)
    counts, with per-minute demand profiles from the vehicle arrival times.
  * One signal controller per junction, one signal group per ATCS stage:
      - mode 'replay': Vissig fixed-time program reproducing the observed
        stage start/end timestamps of every cycle (true inter-junction offsets).
      - mode 'plan'  : fixed-time (simple) program from a scenario plan
        (common cycle, green splits observed/Webster/manual, offsets / green wave).
  * Detectors: arrival + stop-line data collection points per lane, queue
    counters, movement and corridor travel-time measurements.
  * Direct-output evaluation (.lsa/.mer/.rsr/.fzp) so vissim_results_parser.py
    can turn the simulation back into ATCS metrics.

A manifest (model_manifest.json) is written next to the .inpx describing every
generated object; the results parser relies on it.
=============================================================================
"""

import os
import sys
import glob
import json
import math
import copy
import base64
import argparse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

import osm_geometry as og
import capacity_standards as cs

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

IST = timezone(timedelta(hours=5, minutes=30))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "vissim_config.json")
JUNCTION_INFO_PATH = os.path.join(BASE_DIR, "junction_info.json")

JUNCTION_FILE_MAP = {
    "Mohd Rafi Square": "rafi.json",
    "Ladies Club Square": "lcs.json",
    "Raja Rani Square": "rajrani.json",
    "GPO Square": "gpo.json",
    "Ahinsa Chowk": "ahinsa.json",
}
CLASSES = ["two_wheeler", "car", "auto", "bus", "truck"]
CHORD_M = 30.0   # the first 30 m of every road at a junction are drawn straight along the arm direction
COMPASS = {"North": 90.0, "East": 0.0, "South": 270.0, "West": 180.0,
           "North-East": 45.0, "North-West": 135.0, "South-East": 315.0, "South-West": 225.0}
SPEED_DISTRIBUTIONS = [5, 12, 15, 20, 25, 30, 40, 50, 60, 70, 80, 85, 90, 100, 120, 130, 140]


def load_json(path, default=None):
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {} if default is None else default


def read_env_file(path):
    """KEY=value lines of a .env file ("value" / 'value' quoted as it is; unquoted: a ' # comment' after it is dropped)."""
    out = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    v = v.strip()
                    if len(v) > 1 and v[0] in "\"'" and v[-1] == v[0]:
                        v = v[1:-1]
                    else:
                        v = v.split(" #", 1)[0].split("\t#", 1)[0].strip()
                    out[k.strip()] = v
    return out


def load_config():
    cfg = load_json(CONFIG_PATH)
    if not cfg:
        raise SystemExit(f"[ERROR] Missing config: {CONFIG_PATH}")
    # this PC's Vissim, from .env / the environment (kept when a new version of the project is copied over):
    # VISSIM_EXE, VISSIM_DEFAULTS_INPX, VISSIM_LICENSE (student | full)
    env = dict(read_env_file(os.path.join(BASE_DIR, ".env")), **os.environ)
    for key, name in (("vissim_exe", "VISSIM_EXE"), ("vissim_defaults_inpx", "VISSIM_DEFAULTS_INPX")):
        if env.get(name):
            cfg[key] = env[name]
    lic = env.get("VISSIM_LICENSE", "").strip().lower()
    if lic:
        if lic not in ("student", "full"):
            raise SystemExit(f"[ERROR] VISSIM_LICENSE must be student or full, not '{env['VISSIM_LICENSE']}' (.env)")
        cfg.setdefault("license", {})["type"] = lic
    return cfg


def vissim_paths(cfg):
    """(Vissim exe, its defaults.inpx): the paths of vissim_config.json, else the PTV Vissim installed on this PC
    (a full version before a Student one, then the newest), so the config also works on a PC with another edition."""
    exe, defaults = cfg.get("vissim_exe") or "", cfg.get("vissim_defaults_inpx") or ""
    if not os.path.exists(exe):
        cands = glob.glob(r"C:\Program Files\PTV Vision\*\Exe\Vissim[0-9]*.exe")
        if cands:
            exe = max(cands, key=lambda p: ("student" not in p.lower(), p))
    if not os.path.exists(defaults) and os.path.exists(os.path.join(os.path.dirname(exe), "defaults.inpx")):
        defaults = os.path.join(os.path.dirname(exe), "defaults.inpx")
    return exe, defaults


def fmt(v, nd=3):
    return f"{round(float(v), nd):g}"


# ============================================================================
# 1. Traffic data (ATCS simulation-data payloads)
# ============================================================================

def resolve_junction_payload(spec, base_dir=BASE_DIR):
    """Resolves one junction payload from a scenario spec (embedded / path / local file)."""
    if isinstance(spec, str):
        spec = {"junction": spec}
    name = spec.get("junction") or spec.get("name")
    if "stage_timing" in spec and ("vehicle_count" in spec or "vehicle_info" in spec):
        return spec
    for key in ("data", "payload"):
        if isinstance(spec.get(key), dict):
            d = dict(spec[key])
            d.setdefault("junction", name)
            return d
    for key in ("payload_path", "local_path"):
        p = spec.get(key)
        if p:
            for cand in (p, os.path.join(base_dir, p)):
                if os.path.isfile(cand):
                    d = load_json(cand)
                    d.setdefault("junction", name)
                    return d
            print(f"  [WARN] payload file not found for {name}: {p}")
    if name in JUNCTION_FILE_MAP:
        p = os.path.join(base_dir, JUNCTION_FILE_MAP[name])
        if os.path.isfile(p):
            return load_json(p)
    return None


def _stage_intervals(payload):
    out = []
    st = payload.get("stage_timing") or {}
    if isinstance(st, dict):
        for cyc, stages in st.items():
            if not isinstance(stages, dict):
                continue
            for s, t in stages.items():
                if isinstance(t, dict) and "start_time" in t and "end_time" in t:
                    a, b = int(t["start_time"]), int(t["end_time"])
                    if b > a:
                        out.append([s, a, b])
    out.sort(key=lambda x: x[1])
    # remove overlaps (clip previous interval)
    for i in range(1, len(out)):
        if out[i][1] < out[i - 1][2]:
            out[i - 1][2] = out[i][1]
    return [tuple(x) for x in out if x[2] - x[1] >= 1000]


def summarize_payload(payload, stage_names):
    """Extracts counts, class mix, arrival times and stage intervals from a payload."""
    ws = int(payload.get("window_start") or 0)
    we = int(payload.get("window_end") or 0)
    intervals = _stage_intervals(payload)
    if not ws and intervals:
        ws = intervals[0][1]
    if not we:
        we = max([b for _, _, b in intervals] or [ws + 300000])
    window_sec = max(30.0, (we - ws) / 1000.0)

    vc = payload.get("vehicle_count") or {}
    if not vc and isinstance(payload.get("vehicle_info"), list):
        vc = {}
        for v in payload["vehicle_info"]:
            s = v.get("stage")
            if s:
                vc.setdefault(s, {})[str(v.get("id", len(vc.get(s, {}))))] = v
    stages = {}
    for s in stage_names:
        vlist = vc.get(s, {}) if isinstance(vc, dict) else {}
        classes = {c: 0 for c in CLASSES}
        arrivals = []
        vehicles = []   # (zone_entry_ms, class, atcs_vehicle_id) - used by the exact replay
        if isinstance(vlist, dict):
            for vid, vdata in vlist.items():
                if not isinstance(vdata, dict):
                    continue
                c = str(vdata.get("class", "car")).lower().replace("-", "_").replace(" ", "_")
                if c in ("2w", "motorcycle", "bike", "twowheeler", "scooter"):
                    c = "two_wheeler"
                if c in ("auto_rickshaw", "rickshaw", "3w", "three_wheeler"):
                    c = "auto"
                if c not in classes:
                    c = "car"
                classes[c] += 1
                t = vdata.get("zone_entry_time")
                if t:
                    arrivals.append(int(t))
                    vehicles.append((int(t), c, str(vid)))
        stages[s] = {"count": sum(classes.values()), "classes": classes, "arrivals_ms": sorted(arrivals),
                     "vehicles": sorted(vehicles)}

    # observed stage order (most common successor) and mean durations
    succ = {}
    for (s1, _, _), (s2, _, _) in zip(intervals, intervals[1:]):
        if s1 != s2:
            succ.setdefault(s1, {}).setdefault(s2, 0)
            succ[s1][s2] += 1
    order = []
    if intervals:
        cur = intervals[0][0]
        while cur and cur not in order:
            order.append(cur)
            nxt = succ.get(cur)
            cur = max(nxt, key=nxt.get) if nxt else None
    for s in stage_names:
        if s not in order:
            order.append(s)
    durations = {}
    for s, a, b in intervals:
        durations.setdefault(s, []).append((b - a) / 1000.0)
    mean_dur = {s: sum(v) / len(v) for s, v in durations.items()}

    return {
        "junction": payload.get("junction"),
        "window_start_ms": ws,
        "window_end_ms": we,
        "window_sec": window_sec,
        "intervals": intervals,
        "stage_order": order,
        "mean_stage_duration_s": mean_dur,
        "stages": stages,
    }


def load_junction_info(path=None, cfg=None, use_osm=None):
    """Loads junction info; prefers the OSM-enriched copy (osm_junction_enrichment.py) when enabled."""
    cfg = cfg or load_config()
    path = path or os.path.join(BASE_DIR, cfg.get("junction_info", "junction_info.json"))
    use_osm = cfg.get("use_osm_enrichment", True) if use_osm is None else use_osm
    if use_osm:
        enriched = os.path.splitext(path)[0] + "_enriched.json"
        try:
            import osm_junction_enrichment as oje
            if not os.path.exists(enriched) or os.path.getmtime(enriched) < os.path.getmtime(path):
                print("  [OSM] enriching junction info with OpenStreetMap (cached in osm_cache/)...")
                oje.enrich(path, enriched, verbose=False)
            return load_json(enriched), enriched
        except Exception as e:
            print(f"  [WARN] OSM enrichment unavailable ({e}); using {os.path.basename(path)} only")
    return load_json(path), path


def _parse_ist(s):
    s = " ".join(s.replace("Sept", "Sep").split())
    for f in ("%d %b %Y, %I:%M:%S %p", "%d %B %Y, %I:%M:%S %p", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
        try:
            return int(datetime.strptime(s, f).replace(tzinfo=IST).timestamp() * 1000)
        except ValueError:
            continue
    raise ValueError(f"Unrecognised time format: {s}")


def load_stage_timing_csv(paths):
    """Reads ATCS 'stage_timing_report' CSV exports -> {junction: [(stage, start_ms, end_ms, cycle, saturation)]}."""
    import csv
    out = {}
    for p in paths:
        with open(p, "r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                try:
                    a, b = _parse_ist(r["Stage Start"]), _parse_ist(r["Stage End"])
                except (KeyError, ValueError):
                    continue
                sat = r.get("Saturation")
                out.setdefault(r["Junction"].strip(), []).append(
                    (r["Stage"].strip(), a, b, r.get("Cycle No.", ""), float(sat) if sat not in (None, "") else None))
    for j in out:
        out[j].sort(key=lambda x: x[1])
    return out


def apply_stage_timing(payloads, csv_data):
    """
    Replaces the stage_timing of the traffic payloads with the stage-timing report.
    If the report does not overlap the traffic window, the latest part of the report is shifted onto the
    traffic window - one common shift for all junctions, so real inter-junction offsets are preserved.
    """
    have = {j: p for j, p in payloads.items() if p and j in csv_data}
    if not have:
        return []
    notes = []
    t0 = min(int(p["window_start"]) for p in have.values())
    t1 = max(int(p["window_end"]) for p in have.values())
    csv_end = max(iv[2] for j in have for iv in csv_data[j])
    overlap = any(iv[1] < int(p["window_end"]) and iv[2] > int(p["window_start"]) for j, p in have.items() for iv in csv_data[j])
    shift = 0 if overlap else t0 - (csv_end - (t1 - t0) - 120000)  # keep ~2 extra cycles before the window
    if not overlap:
        notes.append(f"Stage-timing report does not overlap the traffic data window; its last "
                     f"{(t1 - t0) / 1000 + 120:.0f} s were shifted by {shift / 3600000:.1f} h onto the traffic window "
                     f"(same shift for every junction, offsets preserved)")
    for j, p in have.items():
        ivs = [(s, a + shift, b + shift, c, sat) for s, a, b, c, sat in csv_data[j]]
        ivs = [iv for iv in ivs if iv[2] > int(p["window_start"]) - 120000 and iv[1] < int(p["window_end"])]
        st, sats = {}, {}
        for s, a, b, c, sat in ivs:
            st.setdefault(str(c or len(st) + 1), {})[s] = {"start_time": a, "end_time": b}
            if sat is not None:
                sats.setdefault(s, []).append(sat)
        if st:
            p["stage_timing"] = st
            p["_stage_timing_source"] = "stage timing report (CSV)" + ("" if overlap else ", time-shifted")
            p["_atcs_stage_saturation"] = {s: round(sum(v) / len(v), 3) for s, v in sats.items()}
            notes.append(f"{j}: {len(ivs)} stage intervals taken from the stage-timing report")
    return notes


# ============================================================================
# 2. Geometry
# ============================================================================

def unit(v):
    n = math.hypot(v[0], v[1]) or 1.0
    return (v[0] / n, v[1] / n)


def add(*vs):
    return (sum(v[0] for v in vs), sum(v[1] for v in vs))


def mul(v, k):
    return (v[0] * k, v[1] * k)


def right_normal(h):
    return (h[1], -h[0])


def ang_of(v):
    return math.degrees(math.atan2(v[1], v[0])) % 360.0


def vec_of(deg):
    r = math.radians(deg)
    return (math.cos(r), math.sin(r))


def angdiff(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def rotate(p, deg):
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def project_on(pts, q):
    """Distance along a polyline to its point closest to q."""
    best, s0 = (float("inf"), 0.0), 0.0
    for a, b in zip(pts, pts[1:]):
        ab = (b[0] - a[0], b[1] - a[1])
        seg = math.hypot(*ab)
        t = max(0.0, min(1.0, ((q[0] - a[0]) * ab[0] + (q[1] - a[1]) * ab[1]) / (seg * seg))) if seg else 0.0
        d = math.dist((a[0] + ab[0] * t, a[1] + ab[1] * t), q)
        if d < best[0]:
            best = (d, s0 + seg * t)
        s0 += seg
    return best[1]


def corner_curve(p0, h0, p3, h3, n=12):
    """Cubic Bezier from p0 (heading h0) to p3 (heading h3), tangent to both: a smooth turn around the corner where
    the two heading lines meet (handles 0.55 of the distances to that point: close to a circular arc)."""
    cross = h0[0] * h3[1] - h0[1] * h3[0]
    dx, dy = p3[0] - p0[0], p3[1] - p0[1]
    t = u = math.hypot(dx, dy) / 3.0
    if abs(cross) > 0.2:
        tt, uu = (dx * h3[1] - dy * h3[0]) / cross, (h0[0] * dy - h0[1] * dx) / cross   # p0 + tt h0 = p3 - uu h3
        if tt > 0 and uu > 0:
            t, u = 0.55 * tt, 0.55 * uu
    c1, c2 = add(p0, mul(h0, t)), add(p3, mul(h3, -u))
    out = []
    for i in range(n + 1):
        a = i / n
        b = 1 - a
        out.append(tuple(b ** 3 * p0[k] + 3 * b * b * a * c1[k] + 3 * b * a * a * c2[k] + a ** 3 * p3[k] for k in (0, 1)))
    return out


def blend_path(path, p0, p3, step=2.0):
    """A traced polyline with its ends moved onto p0 and p3 (the shift fades along the line), smoothed (Catmull-Rom)
    and resampled every ~step metres."""
    L = sum(math.dist(path[i], path[i + 1]) for i in range(len(path) - 1)) or 1.0
    d0, d3 = (p0[0] - path[0][0], p0[1] - path[0][1]), (p3[0] - path[-1][0], p3[1] - path[-1][1])
    pts, s = [], 0.0
    for i, q in enumerate(path):
        s += math.dist(path[i - 1], q) if i else 0.0
        f = s / L
        pts.append((q[0] + d0[0] * (1 - f) + d3[0] * f, q[1] + d0[1] * (1 - f) + d3[1] * f))
    P = [pts[0]] + pts + [pts[-1]]
    out = [pts[0]]
    for i in range(1, len(P) - 2):
        a, b, c, d = P[i - 1], P[i], P[i + 1], P[i + 2]
        n = max(1, int(math.dist(b, c) / step))
        for k in range(1, n + 1):
            t = k / n
            out.append(tuple(0.5 * (2 * b[j] + (c[j] - a[j]) * t + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * t * t
                                    + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * t ** 3) for j in (0, 1)))
    return out


class NetworkLayout:
    """Computes junction positions, arm directions, rotation and link geometry."""

    def __init__(self, jinfo, cfg, license_type="student"):
        self.cfg = cfg
        self.ncfg = cfg["network"]
        self.license_type = license_type
        self.junctions = jinfo.get("junctions", {})
        self.connections = jinfo.get("connections", [])
        self.lht = bool(self.ncfg.get("left_hand_traffic", True))
        self.notes = []

        # junction index from code J1..J5 (fallback: order)
        self.jidx = {}
        for i, (name, j) in enumerate(self.junctions.items(), start=1):
            code = str(j.get("junction_code", ""))
            n = int(code[1:]) if code[:1].upper() == "J" and code[1:].isdigit() else i
            self.jidx[name] = n
        # local metric coordinates (equirectangular around centroid)
        lats = [j["latitude"] for j in self.junctions.values()]
        lons = [j["longitude"] for j in self.junctions.values()]
        self.lat0, self.lon0 = sum(lats) / len(lats), sum(lons) / len(lons)
        R = 6371000.0
        self.pos0 = {}
        for name, j in self.junctions.items():
            x = math.radians(j["longitude"] - self.lon0) * R * math.cos(math.radians(self.lat0))
            y = math.radians(j["latitude"] - self.lat0) * R
            self.pos0[name] = (x, y)

        # real road alignment from OpenStreetMap: junction centres in the middle of divided-road crossings,
        # roads following their true centreline (osm_geometry.py)
        self.osm = None
        self.center_path = {}   # arm key -> centreline from the junction centre outward (unrotated, metres)
        if self.ncfg.get("use_osm_geometry", True):
            try:
                import osm_geometry
                osm_geometry.fetch_network_roads(self.junctions)
                self.osm = osm_geometry.OsmRoads(self.lat0, self.lon0)
                for name in self.junctions:
                    self.pos0[name] = self.osm.junction_centre(self.pos0[name])
            except Exception as e:
                self.osm = None
                self.notes.append(f"OSM road geometry not used ({e}); roads drawn as straight lines")

        self._build_roads()
        self._place_arms()
        self._choose_rotation()

    # --- roads between junctions -------------------------------------------
    def _build_roads(self):
        excluded = {(e["from"], e["to"]) for e in self.ncfg.get("excluded_connections", [])}
        if self.license_type != "student":
            excluded = set()
        self.roads = {}  # frozenset of arm keys -> road meta
        for c in self.connections:
            a, b = c.get("from"), c.get("to")
            if a not in self.junctions or b not in self.junctions:
                continue
            if (a, b) in excluded or (b, a) in excluded:
                continue
            ka, kb = (a, c.get("from_stage")), (b, c.get("to_stage"))
            if ka[1] not in self.junctions[a].get("stages", {}) or kb[1] not in self.junctions[b].get("stages", {}):
                continue
            key = frozenset([ka, kb])
            if key not in self.roads:
                self.roads[key] = {"arms": (ka, kb), "distance_m": c.get("distance_m"),
                                   "speed_limit_kmh": c.get("speed_limit_kmh", 50),
                                   "road_name": c.get("road_name", ""),
                                   "free_flow_sec": c.get("free_flow_sec")}
        for e in self.ncfg.get("excluded_connections", []):
            if self.license_type == "student" and e["from"] in self.junctions and e["to"] in self.junctions:
                self.notes.append(f"Excluded road {e['from']} -> {e['to']}: {e.get('reason', '')}")

        self.arm_neighbor = {}
        for r in self.roads.values():
            ka, kb = r["arms"]
            self.arm_neighbor[ka] = kb
            self.arm_neighbor[kb] = ka
            a, b = self.pos0[ka[0]], self.pos0[kb[0]]
            path = None
            if self.osm:
                p = self.osm.road_between(a, b)
                # accept the OSM route only if it is the same road (length close to the surveyed distance)
                ref = r.get("distance_m") or math.dist(a, b)
                if p and abs(og.plen(p) - ref) <= max(40.0, 0.12 * ref):
                    path = self.osm.midline(p)
                elif p:
                    self.notes.append(f"OSM route {ka[0]} -> {kb[0]} is {og.plen(p):.0f} m vs {ref:.0f} m surveyed; "
                                      f"straight road used")
            path = path or [a, b]
            self.center_path[ka] = path
            self.center_path[kb] = path[::-1]

    # --- arm directions -----------------------------------------------------
    def _place_arms(self):
        min_sep = float(self.ncfg.get("min_arm_separation_deg", 55.0))
        self.arm_angle = {}
        for name, j in self.junctions.items():
            placed = {}
            externals = []
            for s, st in j.get("stages", {}).items():
                key = (name, s)
                if key in self.arm_neighbor:
                    # direction in which the real road leaves the junction
                    q = self._chord_point(key)
                    placed[s] = ang_of((q[0] - self.pos0[name][0], q[1] - self.pos0[name][1]))
                else:
                    externals.append(s)
            for s in externals:
                key = (name, s)
                st = j["stages"][s]
                want = COMPASS.get(st.get("approach_direction", ""), None)
                osm_b = (st.get("osm") or {}).get("bearing_deg")
                if osm_b is not None and self.ncfg.get("use_osm_bearings", True):
                    if want is not None and angdiff(osm_b, want) > 60:
                        self.notes.append(f"{name} {s}: using OSM arm direction ({st['osm'].get('compass')}) instead of "
                                          f"approach_direction '{st.get('approach_direction')}'")
                    want = float(osm_b)
                if want is None:
                    want = (len(placed) * 90.0) % 360.0
                best, best_score = want, None
                sep = min_sep
                while best_score is None and sep >= 20:
                    for cand in range(0, 360, 1):
                        if placed and min(angdiff(cand, a) for a in placed.values()) < sep:
                            continue
                        score = angdiff(cand, want)
                        if best_score is None or score < best_score:
                            best, best_score = float(cand), score
                    sep -= 5
                if best_score is not None and best_score > 1:
                    self.notes.append(f"{name} {s} ({j['stages'][s].get('approach_direction')}) external arm "
                                      f"placed at {best:.0f} deg (compass {want:.0f}) to avoid overlapping arms")
                placed[s] = best
                # external arm: follow the real road leaving in that direction
                if self.osm:
                    far = self.junction_radius(name) + float(self.ncfg.get("max_external_arm_length_m", 300.0)) + 20.0
                    far = max(far, self.junction_radius(name) + float(self.ncfg.get("full_license_external_arm_length_m", 250.0)) + 20.0)
                    ray = self.osm.ray(self.pos0[name], best, far)
                    q = og.point_at(ray, min(CHORD_M, 0.5 * far))[0]
                    qa = ang_of((q[0] - self.pos0[name][0], q[1] - self.pos0[name][1]))
                    others = [a for s2, a in placed.items() if s2 != s]
                    # the traced road must keep roughly the arm's direction and not run onto another arm's road
                    if angdiff(qa, best) <= 40 and all(angdiff(qa, a) >= 35 for a in others):
                        self.center_path[key] = self.osm.midline(ray)
                        q = self._chord_point(key)
                        placed[s] = ang_of((q[0] - self.pos0[name][0], q[1] - self.pos0[name][1]))
                    else:
                        self.notes.append(f"{name} {s}: no OSM road found leaving at {best:.0f} deg; arm drawn straight")
            for s, a in placed.items():
                self.arm_angle[(name, s)] = a

    def _arm_width(self, key):
        st = self.junctions[key[0]]["stages"][key[1]]
        return float(st.get("curb_to_curb_width_m") or 12.0)

    # --- real road centrelines ---------------------------------------------------
    def _chord(self, key, total):
        return max(self.junction_radius(key[0]) + 2.0, min(CHORD_M, 0.35 * total))

    def _chord_point(self, key):
        p = self.center_path[key]
        return og.point_at(p, self._chord(key, og.plen(p)))[0]

    def arm_centerline(self, key, far=None):
        """Rotated centreline of an arm from the junction mouth (radius r) to `far` m along the road: straight
        along the arm direction up to the chord point, then following the real road. `far` defaults to half
        way to the neighbouring junction (internal roads) or the modelled arm length (external arms)."""
        name = key[0]
        c, u, r = self.center(name), self.arm_dir(key), self.junction_radius(name)
        p = self.center_path.get(key)
        if far is None:
            far = og.plen(p) / 2.0 if (p and key in self.arm_neighbor) else r + self.arm_len.get(key, self.ext_len)
        a0 = add(c, mul(u, r))
        if not p:
            return [a0, add(c, mul(u, far))]
        rp = [rotate(q, self.rotation_deg) for q in p]
        ch = self._chord(key, og.plen(rp))
        if far <= ch + 1.0:
            return [a0, add(c, mul(u, far))]
        return og.dedupe([a0] + og.cut(rp, ch, min(far, og.plen(rp))))

    def road_centerline(self, ka):
        """Rotated centreline of the road from junction mouth A (arm ka) to junction mouth B."""
        kb = self.arm_neighbor[ka]
        a0 = add(self.center(ka[0]), mul(self.arm_dir(ka), self.junction_radius(ka[0])))
        b0 = add(self.center(kb[0]), mul(self.arm_dir(kb), self.junction_radius(kb[0])))
        p = self.center_path.get(ka)
        if not p:
            return [a0, b0]
        rp = [rotate(q, self.rotation_deg) for q in p]
        total = og.plen(rp)
        cha, chb = self._chord(ka, total), self._chord(kb, total)
        if cha + chb >= total - 1.0:
            return [a0, b0]
        return og.dedupe([a0] + og.cut(rp, cha, total - chb) + [b0])

    def junction_radius(self, name):
        widths = [self._arm_width((name, s)) for s in self.junctions[name].get("stages", {})]
        return max(9.0, max(widths or [12.0]) / 2.0 + 3.0)

    def external_arms(self):
        return [(n, s) for n in self.junctions for s in self.junctions[n].get("stages", {}) if (n, s) not in self.arm_neighbor]

    def _key_points(self, ext_len=None, lens=None):
        pts = []
        for name in self.junctions:
            pts.append(self.pos0[name])
            r = self.junction_radius(name)
            for s in self.junctions[name].get("stages", {}):
                key = (name, s)
                if key in self.arm_neighbor:
                    pts.extend(self.center_path.get(key, []))      # a curved road can bulge outwards
                    continue
                length = lens[key] if lens else ext_len
                w = self._arm_width(key)
                p = self.center_path.get(key)
                if p:
                    q, t = og.point_at(p, r + length)
                    pts.extend(og.cut(p, 0.0, r + length))
                    pts.append(add(q, mul(right_normal(t), w / 2)))
                    pts.append(add(q, mul(right_normal(t), -w / 2)))
                    continue
                u = vec_of(self.arm_angle[key])
                pts.append(add(self.pos0[name], mul(u, r + length), mul(right_normal(u), w / 2)))
                pts.append(add(self.pos0[name], mul(u, r + length), mul(right_normal(u), -w / 2)))
        return pts

    def grow_external_arms(self, priority=None):
        """Lengthens external arms (busiest first) as far as the Student extent limit allows, so approach
        queues fit inside the model instead of becoming latent demand."""
        if self.license_type != "student":
            return
        limit = float(self.cfg["license"].get("student_max_extent_m", 990.0))
        max_len = float(self.ncfg.get("max_external_arm_length_m", 300.0))
        min_len = float(self.ncfg.get("min_external_arm_length_m", 40.0))
        priority = priority or {}
        order = sorted(self.external_arms(), key=lambda k: -priority.get(k, 0.0))

        def grow(rot):
            lens = {k: min_len for k in order}
            w, h = self._extent(self._key_points(lens=lens), rot)
            if max(w, h) > limit:
                return None
            for step in (40.0, 10.0):
                active = set(order)
                while active:
                    for key in order:
                        if key not in active:
                            continue
                        trial = dict(lens)
                        trial[key] = min(max_len, trial[key] + step)
                        tw, th = self._extent(self._key_points(lens=trial), rot)
                        if max(tw, th) <= limit and trial[key] > lens[key]:
                            lens, w, h = trial, tw, th
                        else:
                            active.discard(key)
            score = sum((priority.get(k, 0.0) + 1e-3) * lens[k] for k in order)
            return score, lens, (w, h)

        best = None
        if self.ncfg.get("georeference", True):
            # north-up + real coordinates -> Vissim can show the live background map under the network
            r = grow(0.0)
            if r:
                best = (r[0], r[1], r[2], 0.0)
            else:
                self.notes.append("Network does not fit the Student 1 km box north-up, so it is rotated and the Vissim "
                                  "background map cannot be shown (the web live map still shows it at its true position)")
        if best is None:
            # choose the rotation that gives the busiest approaches the most queue storage
            for rot in range(0, 180, 3):
                r = grow(float(rot))
                if r and (best is None or r[0] > best[0] + 1e-6):
                    best = (r[0], r[1], r[2], float(rot))
        if not best:
            return
        _, self.arm_len, self.extent, self.rotation_deg = best
        grown = {f"{k[0]} {k[1]}": round(v) for k, v in self.arm_len.items()}
        if self.rotation_deg:
            self.notes.append(f"Network rotated {self.rotation_deg:.0f} deg to fit the Student 1 km x 1 km box "
                              f"({self.extent[0]:.0f} x {self.extent[1]:.0f} m) while giving the busiest approaches the most "
                              f"queue storage. External approach lengths (m): {grown}")
        else:
            self.notes.append(f"Network is north-up and georeferenced ({self.extent[0]:.0f} x {self.extent[1]:.0f} m); "
                              f"external approach lengths (m): {grown}")

    @staticmethod
    def _extent(pts, deg):
        rp = [rotate(p, deg) for p in pts]
        xs, ys = [p[0] for p in rp], [p[1] for p in rp]
        return max(xs) - min(xs), max(ys) - min(ys)

    def _choose_rotation(self):
        lic = self.cfg["license"]
        if self.license_type != "student":
            self.rotation_deg = 0.0
            self.ext_len = float(self.ncfg.get("full_license_external_arm_length_m", 250.0))
            w, h = self._extent(self._key_points(self.ext_len), 0.0)
            self.extent = (w, h)
            self.arm_len = {k: self.ext_len for k in self.external_arms()}
            return
        limit = float(lic.get("student_max_extent_m", 990.0))
        ext = float(self.ncfg.get("external_arm_length_m", 100.0))
        min_ext = float(self.ncfg.get("min_external_arm_length_m", 40.0))
        while True:
            pts = self._key_points(ext)
            best = None
            for deg in range(0, 180):
                w, h = self._extent(pts, deg)
                m = max(w, h)
                # prefer north-up (0 deg) when it already fits
                if deg == 0 and m <= limit:
                    best = (m, 0, w, h)
                    break
                if best is None or m < best[0]:
                    best = (m, deg, w, h)
            if best[0] <= limit or ext <= min_ext:
                break
            ext -= 5.0
        if best[0] > limit:
            raise SystemExit(f"[ERROR] Network extent {best[0]:.0f} m exceeds the Student limit {limit:.0f} m even "
                             f"with {ext:.0f} m external arms. Exclude more connections in vissim_config.json.")
        self.rotation_deg = float(best[1])
        self.ext_len = ext
        self.extent = (best[2], best[3])
        self.arm_len = {k: ext for k in self.external_arms()}
        # (final rotation / arm lengths are optimised in grow_external_arms once traffic volumes are known)

    # --- final (rotated) coordinates ---------------------------------------
    def center(self, name):
        return rotate(self.pos0[name], self.rotation_deg)

    def arm_dir(self, key):
        return vec_of(self.arm_angle[key] + self.rotation_deg)

    def xy(self, lat, lon):
        """Model coordinates (rotated local metres) of a latitude / longitude."""
        R = 6371000.0
        return rotate((math.radians(lon - self.lon0) * R * math.cos(math.radians(self.lat0)),
                       math.radians(lat - self.lat0) * R), self.rotation_deg)


# ============================================================================
# 3. Demand model (inputs, compositions, turning ratios)
# ============================================================================

def turn_type(u_in, u_out, lht=True):
    """u_in / u_out are outward arm vectors. Returns 'left', 'through' or 'right'."""
    h_in = (-u_in[0], -u_in[1])
    h_out = u_out
    cross = h_in[0] * h_out[1] - h_in[1] * h_out[0]
    dot = h_in[0] * h_out[0] + h_in[1] * h_out[1]
    a = math.degrees(math.atan2(cross, dot))
    if abs(a) <= 40.0:
        return "through", a
    return ("left" if a > 0 else "right"), a


def nearest_speed_distr(kmh):
    return min(SPEED_DISTRIBUTIONS, key=lambda s: abs(s - kmh))


# ============================================================================
# 4. XML helpers
# ============================================================================

LINK_ATTRS = dict(alc_v_limit="130", assumSpeedOncom="60", consVehInDynPot="false", costPerKm="0",
                  desSpeedFact="1", direction="ALL", displayType="1", emergStopDist="5", emiCalcAct="true",
                  gradient="0", hasOvtLn="false", isPedArea="false", level="1", linkBehavType="10",
                  linkEvalAct="false", linkEvalSegLen="10", lnChgDist="200", lnChgDistIsPerLn="false",
                  lnChgEvalAct="true", lookAheadDistOvt="250", mesoFollowUpGap="0", mesoSpeed="50",
                  mesoSpeedModel="VEHICLEBASED", name="", netPerfEvalAct="true", ovtOnlyPT="false",
                  ovtSpeedFact="1.3", rvsPark="false", showClsfValues="true", showLinkBar="true",
                  showVeh="true", surch1="0", surch2="0", thickness="0", vehDynPotG="3", vehRecAct="true")

PED_SG = 9   # signal group of the exclusive pedestrian stage
PED_SG_BASE = 10   # concurrent pedestrian signal group of arm Sx = 10 + x

SG_ATTRS = dict(actuationType="UNDEFINED", callDetPortNo="0", chkOutDetPortNo="0", clearTm="0",
                greenFlsh="0", maxGreen="0", minGreen="0", minRed="0", type="NORMAL")

SC_ATTRS = dict(active="true", debug="false", guiFile="", progFile="", scDetRecLabelDet="PORTNUMBER",
                scDetRecLabelSG="NUMBER", scDetRecShortNam="false", sigTmsTabAutoConfig="true",
                sigTmsTabLabelDet="PORTNUMBER", sigTmsTabLabelSG="NUMBER", supplyFile1="", supplyFile2="",
                supplyFile3="")

SIG_HEAD_ATTRS = dict(allPedTypes="true", allVehTypes="true", anmFlag="false", complRate="1",
                      dischRecAct="false", isBlockSig="false", scndSGTyp="ORSG", slowDownDist="3",
                      type="CIRCULAR", vAmberBlock="0")


def sub(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})


def ensure_section(root, tag):
    el = root.find(tag)
    if el is None:
        el = ET.SubElement(root, tag)
    return el


def build_sig_xml(sc_no, sg_list, cycle_ms, cmds_by_sg, amber_ms, red_amber_ms, ped_sgs=()):
    """Builds a Vissig (.sig) fixed-time supply with arbitrary green windows per signal group.
    ped_sgs: pedestrian signal groups (sequence red - green, no amber)."""
    sc = ET.Element("sc", {"version": "202001", "id": str(sc_no), "name": "", "frequency": "1", "steps": "0",
                           "defaultIntergreenMatrix": "0", "interstagesUsingMinDurations": "true"})
    disp = sub(sc, "signaldisplays")
    for did, nm, state, pats in [
        ("1", "Red", "RED", [("MINUS", "#FF0000", "true")]),
        ("2", "Red/Amber", "REDAMBER", [("FRAME", "#CCCC00", "true"), ("SLASH", "#CC0000", "false"), ("MINUS", "#CC0000", "false")]),
        ("3", "Green", "GREEN", [("FRAME", "#00CC00", "true"), ("SOLID", "#00CC00", "false")]),
        ("4", "Amber", "AMBER", [("FRAME", "#CCCC00", "true"), ("SLASH", "#CCCC00", "false")]),
    ]:
        d = sub(disp, "display", id=did, name=nm, state=state)
        ps = sub(d, "patterns")
        for p, col, bold in pats:
            sub(ps, "pattern", pattern=p, color=col, isBold=bold)
    seqs = sub(sc, "signalsequences")
    seq = sub(seqs, "signalsequence", id="3", name="Red-Red/Amber-Green-Amber")
    sub(seq, "state", display="1", isFixedDuration="false", isClosed="true", defaultDuration="1000")
    sub(seq, "state", display="2", isFixedDuration="true", isClosed="true", defaultDuration=str(red_amber_ms))
    sub(seq, "state", display="3", isFixedDuration="false", isClosed="false", defaultDuration="5000")
    sub(seq, "state", display="4", isFixedDuration="true", isClosed="true", defaultDuration=str(amber_ms))
    if ped_sgs:
        pseq = sub(seqs, "signalsequence", id="1", name="Red-Green")
        sub(pseq, "state", display="1", isFixedDuration="false", isClosed="true", defaultDuration="1000")
        sub(pseq, "state", display="3", isFixedDuration="false", isClosed="false", defaultDuration="5000")
    sgs = sub(sc, "sgs")
    for sg_no, sg_name in sg_list:
        sg = sub(sgs, "sg", id=sg_no, name=sg_name, defaultSignalSequence="3")
        dd = sub(sg, "defaultDurations")
        sub(dd, "defaultDuration", display="2", duration=red_amber_ms)
        sub(dd, "defaultDuration", display="4", duration=amber_ms)
        sub(dd, "defaultDuration", display="1", duration="0")
        sub(dd, "defaultDuration", display="3", duration="0")
    for sg_no, sg_name in ped_sgs:
        sg = sub(sgs, "sg", id=sg_no, name=sg_name, defaultSignalSequence="1")
        dd = sub(sg, "defaultDurations")
        sub(dd, "defaultDuration", display="1", duration="0")
        sub(dd, "defaultDuration", display="3", duration="0")
    sub(sc, "intergreenmatrices")
    progs = sub(sc, "progs")
    prog = sub(progs, "prog", id="1", cycletime=int(cycle_ms), switchpoint="0", offset="0", intergreens="0",
               fitness="0.000000", vehicleCount="0", name="ATCS replay")
    psgs = sub(prog, "sgs")
    for sg_no, _ in sg_list:
        psg = sub(psgs, "sg", sg_id=sg_no, signal_sequence="3")
        cmds = sub(psg, "cmds")
        for display, begin in cmds_by_sg.get(sg_no, []):
            sub(cmds, "cmd", display=display, begin=int(begin))
        fx = sub(psg, "fixedstates")
        sub(fx, "fixedstate", display="2", duration=red_amber_ms)
        sub(fx, "fixedstate", display="4", duration=amber_ms)
    for sg_no, _ in ped_sgs:
        psg = sub(psgs, "sg", sg_id=sg_no, signal_sequence="1")
        cmds = sub(psg, "cmds")
        for display, begin in cmds_by_sg.get(sg_no, []):
            sub(cmds, "cmd", display=display, begin=int(begin))
        sub(psg, "fixedstates")
    for tag in ("stages", "interstageProgs", "stageProgs", "dailyProgLists"):
        sub(sc, tag)
    ET.indent(sc, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(sc, encoding="unicode")


# ============================================================================
# 5. Model builder
# ============================================================================

class VissimModelBuilder:
    def __init__(self, cfg=None, jinfo=None, license_type=None):
        self.cfg = cfg or load_config()
        self.jinfo = jinfo or load_junction_info(cfg=self.cfg)[0]
        self.license_type = license_type or self.cfg.get("license", {}).get("type", "student")
        self.layout = NetworkLayout(self.jinfo, self.cfg, self.license_type)
        self.junctions = self.layout.junctions
        self.manifest = {"notes": list(self.layout.notes)}
        self._sig_files = {}

    # ------------------------------------------------------------------
    def build(self, payloads, scenario, out_dir, model_name="nagpur_atcs"):
        """
        payloads : {junction_name: simulation-data payload or None}
        scenario : dict (see vissim_scenario_runner.py for the schema)
        """
        cfg = self.cfg
        os.makedirs(out_dir, exist_ok=True)
        sim_cfg = dict(cfg["simulation"])
        sim_cfg.update(scenario.get("simulation", {}))
        signal_plan = scenario.get("signal_plan", {}) or {}
        mode = signal_plan.get("mode", "replay")
        demand_cfg = scenario.get("demand", {}) or {}

        # ---- summarize traffic data --------------------------------------
        summaries = {}
        for name, j in self.junctions.items():
            p = payloads.get(name)
            if p:
                summaries[name] = summarize_payload(p, list(j.get("stages", {}).keys()))
        if not summaries:
            raise SystemExit("[ERROR] No junction traffic data available.")
        if mode == "replay" and len(summaries) < len(self.junctions):
            missing = [n for n in self.junctions if n not in summaries]
            print(f"  [WARN] No stage timing data for {missing}; those junctions run the default plan.")

        # continuous = every recorded vehicle enters at its external approach (class + zone entry time) and the traffic
        # flows on from junction to junction; exact = every approach (also internal ones) gets exactly its recorded
        # vehicles, the roads between junctions are split at a hand-over point
        self.demand_mode = demand_cfg.get("mode") or ("continuous" if mode == "replay" else "flow")
        self.ped_cfg = dict(cfg.get("pedestrians") or {})
        self.ped_cfg.update(scenario.get("pedestrians") or {})
        self.split_internal = self.demand_mode == "exact"

        # ---- XML skeleton from the Vissim defaults -----------------------
        defaults_path = vissim_paths(cfg)[1]
        if not os.path.exists(defaults_path):
            raise SystemExit(f"[ERROR] Vissim defaults.inpx not found: {defaults_path} (check vissim_config.json)")
        tree = ET.parse(defaults_path)
        root = tree.getroot()
        self.root = root
        # free-flow speed set by the scenario (target_speed_kmh), else the defaults of vissim_config.json / junction_info
        self.target_speeds = self._scenario_speeds(scenario)
        self._custom_distr = set()

        # longer external arms for the busiest approaches (queue storage inside the 1 km box)
        priority = {}
        for name, s_sum in summaries.items():
            for s, st in s_sum["stages"].items():
                priority[(name, s)] = st["count"] / s_sum["window_sec"]
        n_before = len(self.layout.notes)
        self.layout.grow_external_arms(priority)
        self.manifest["notes"].extend(self.layout.notes[n_before:])

        self._setup_base_data(root)
        self._build_links(root)

        # ---- time base ----------------------------------------------------
        max_period = float(cfg["license"]["student_max_sim_period_s"]) if self.license_type == "student" else 1e9
        t0 = min(s["window_start_ms"] for s in summaries.values())
        t1 = max(s["window_end_ms"] for s in summaries.values())
        tail = 0.0
        self.eval_shift_s = {n: 0.0 for n in summaries}
        if self.demand_mode in ("exact", "continuous"):
            # the junction captures are a few minutes apart: all windows start within one cycle of each other.
            # Phase-preserving alignment shifts each window by whole signal cycles only, so the real offsets
            # between the junction signals are kept (exact replay without it: all windows start together)
            align = bool(sim_cfg.get("align_junction_windows", True))
            keep_phase = align and bool(sim_cfg.get("phase_preserving_alignment", True)) and len(summaries) > 1
            if keep_phase:
                self.eval_shift_s = self._phase_shifts(summaries)
            self.t0_of = {n: (s["window_start_ms"] - self.eval_shift_s[n] * 1000.0 if align else t0)
                          for n, s in summaries.items()}
            warmup = max(float(sim_cfg.get("exact_min_warmup_s", 20)), self._exact_lead(summaries))
            if self.demand_mode == "continuous":
                # the roads between junctions must fill before the first recorded minute: one signal cycle plus
                # the longest free-flow trip between two junctions (vehicles of the first cycles are repeated)
                cyc = max(self._cycle_s(s) for s in summaries.values())
                trip = max([lk["length"] / max(1.0, lk.get("speed_kmh", 40) / 3.6) for lk in self.links.values()
                            if lk.get("kind") == "internal"] or [0.0])
                warmup = max(warmup, min(float(cfg["demand"].get("continuous_max_warmup_s", 160)), cyc + trip + 10.0))
            warmup = float(math.ceil(warmup))
            eval_s = (max(self.eval_shift_s[n] + s["window_sec"] for n, s in summaries.items()) if align
                      else (t1 - t0) / 1000.0)
            tail_cfg = sim_cfg.get("exact_tail_s", "max")
            # after the recorded window the signals keep cycling so queued input vehicles can still reach their zone
            tail = max(0.0, max_period - warmup - eval_s) if tail_cfg == "max" else float(tail_cfg)
            tail = min(tail, float(sim_cfg.get("exact_tail_max_s", 300)))
            if align and len(summaries) > 1:
                real_gap = (t1 - t0) / 1000.0 - max(s["window_sec"] for s in summaries.values())
                if keep_phase:
                    self.manifest["notes"].append(
                        f"The junction captures were recorded up to {real_gap:.0f} s apart; each window is shifted by whole "
                        f"signal cycles so the real offsets between the junction signals are kept (window starts in "
                        f"simulation: " + ", ".join(f"{n} +{v:.0f} s" for n, v in self.eval_shift_s.items()) + ")")
                else:
                    self.manifest["notes"].append(
                        "Exact replay: each junction's 5-min capture window starts at the same simulation second "
                        f"(windows were captured up to {real_gap:.0f} s apart); vehicles and stage timings "
                        "of a junction stay exactly aligned with each other")
        elif mode == "replay":
            # flow demand (the forecasts): vehicles start at the model's edge, so measuring waits until the
            # roads are full (_flow_warmup); other demand modes keep simulation.warmup_s
            warmup = self._flow_warmup(summaries, sim_cfg, cfg)
            eval_s = float(sim_cfg.get("duration_s", (t1 - t0) / 1000.0))
        else:
            warmup = float(sim_cfg.get("warmup_s", 60))
            eval_s = float(sim_cfg.get("duration_s", sim_cfg.get("plan_eval_s", 480)))
        if not hasattr(self, "t0_of") or self.demand_mode not in ("exact", "continuous"):
            self.t0_of = {n: t0 for n in self.junctions}
        for n in self.junctions:
            self.t0_of.setdefault(n, t0)
        if warmup + eval_s + tail > max_period:
            cap = max_period - warmup - tail
            self.manifest["notes"].append(f"Evaluation window capped from {eval_s:.0f} s to {cap:.0f} s (Student licence 600 s limit)")
            eval_s = cap
        sim_period = int(math.ceil(warmup + eval_s + tail))
        # every junction is evaluated over its own recorded window
        eval_windows = {}
        for n in self.junctions:
            s = summaries.get(n)
            if s and self.demand_mode in ("exact", "continuous"):
                a = warmup + self.eval_shift_s.get(n, 0.0)
                eval_windows[n] = [round(a, 1), round(min(warmup + eval_s, a + s["window_sec"]), 1)]
            else:
                eval_windows[n] = [warmup, round(warmup + eval_s, 1)]
        self.time_base = {"t0_epoch_ms": int(t0), "warmup_s": warmup, "eval_s": eval_s,
                          "eval_end_s": round(warmup + eval_s, 1), "sim_period_s": sim_period,
                          "per_junction_t0_ms": {n: int(v) for n, v in self.t0_of.items()},
                          "junction_eval_windows_s": eval_windows,
                          "demand_mode": self.demand_mode}

        self._build_demand(root, summaries, demand_cfg, sim_period, warmup, t0)
        self._build_signals(root, summaries, mode, signal_plan, sim_period, warmup, t0)
        self._build_measurements(root)
        self._build_free_left_merges(root)
        if self._peds_enabled():
            self._build_pedestrians(root)
        self._build_corridor_routes(root)
        try:
            import vissim_visuals
            vissim_visuals.build_visuals(self, root)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.manifest["notes"].append(f"Visual road design skipped: {e}")
        self._setup_evaluation(root, sim_period, warmup, sim_cfg)
        self._build_background(root, out_dir)

        sim = root.find("simulation")
        sim.set("simPeriod", str(sim_period))
        sim.set("randSeed", str(int(sim_cfg.get("random_seed", 42))))
        sim.set("simRes", str(int(sim_cfg.get("sim_resolution", 10))))
        sim.set("numRuns", "1")
        sim.set("comment", (scenario.get("scenario_name") or "Nagpur ATCS")[:200])

        # sort sections alphabetically like Vissim does
        children = list(root)
        for c in children:
            root.remove(c)
        for c in sorted(children, key=lambda e: e.tag.lower()):
            root.append(c)

        ET.indent(tree, space="\t")
        inpx_path = os.path.join(out_dir, f"{model_name}.inpx")
        tree.write(inpx_path, encoding="UTF-8", xml_declaration=True)

        # refresh: pedestrian crosswalks and visual elements are added after _build_links
        self.manifest["links"] = {str(k): {kk: (list(vv) if isinstance(vv, tuple) else vv) for kk, vv in v.items()}
                                  for k, v in self.links.items()}
        self.manifest.update({
            "model_name": model_name,
            "inpx": os.path.abspath(inpx_path),
            "generated_at": datetime.now(tz=IST).isoformat(),
            "scenario": {k: v for k, v in scenario.items() if k != "junctions"},
            "signal_mode": mode,
            "license_type": self.license_type,
            "rotation_deg": self.layout.rotation_deg,
            "geo": {"lat0": self.layout.lat0, "lon0": self.layout.lon0, "rotation_deg": self.layout.rotation_deg,
                    "earth_radius_m": 6371000.0, "georeferenced": getattr(self, "georeferenced", False),
                    "junctions": {n: {"lat": j.get("latitude"), "lon": j.get("longitude"),
                                      "code": j.get("junction_code")} for n, j in self.junctions.items()}},
            "extent_m": [round(self.layout.extent[0], 1), round(self.layout.extent[1], 1)],
            "external_arm_length_m": self.layout.ext_len,
            "external_arm_lengths_m": {f"{k[0]}|{k[1]}": round(v, 1) for k, v in self.layout.arm_len.items()},
            "junction_details": self._junction_details(),
            "data_quality": {n: j.get("data_quality", []) for n, j in self.junctions.items()},
            "data_quality_global": self.jinfo.get("data_quality_global", []),
            "osm_meta": self.jinfo.get("osm_meta"),
            "pcu_factors": self.cfg.get("pcu_factors"),
            "pcu_source": self.cfg.get("pcu_source"),
            "capacity": {k: v for k, v in (self.cfg.get("capacity") or {}).items() if not k.startswith("_")},
            "emissions": self.cfg.get("emissions"),           # fuel / emission model of the results (vehicle_emissions.py)
            "stage_timing_sources": {n: (payloads.get(n) or {}).get("_stage_timing_source", "traffic payload")
                                     for n in self.junctions},
            "atcs_stage_saturation": {n: (payloads.get(n) or {}).get("_atcs_stage_saturation")
                                      for n in self.junctions if (payloads.get(n) or {}).get("_atcs_stage_saturation")},
            "time_base": self.time_base,
            "observed": {n: {k: v for k, v in s.items() if k != "intervals"} | {
                "intervals": s["intervals"]} for n, s in summaries.items()},
        })
        for n, s in self.manifest["observed"].items():
            s["stages"] = {k: {kk: vv for kk, vv in st.items() if kk not in ("arrivals_ms", "vehicles")}
                           for k, st in s["stages"].items()}
        try:
            import vissim_visuals
            self.manifest["layout_file"] = vissim_visuals.write_layout(self, out_dir, model_name)
        except Exception as e:
            self.manifest["notes"].append(f"Styled layout (.layx) not written: {e}")
        with open(os.path.join(out_dir, "model_manifest.json"), "w", encoding="utf-8") as f:
            json.dump(self.manifest, f, indent=2)
        return inpx_path

    def _junction_details(self):
        out = {}
        for name, j in self.junctions.items():
            jd = {"junction_code": j.get("junction_code"), "latitude": j.get("latitude"),
                  "longitude": j.get("longitude"), "stages": {}}
            for s, st in j.get("stages", {}).items():
                key = (name, s)
                o = st.get("osm") or {}
                link = self.links.get(self.arm_in.get(key)) if hasattr(self, "links") else None
                cap_cfg = self.cfg.get("capacity", {})
                w_app = cs.approach_width_m(st, cap_cfg)
                jd["stages"][s] = {
                    "road_name": st.get("road_name"), "approach_direction": st.get("approach_direction"),
                    "destination_junction": st.get("destination_junction"),
                    "inbound_lanes": st.get("inbound_lanes"), "curb_to_curb_width_m": st.get("curb_to_curb_width_m"),
                    "stopline_flare_width_m": st.get("stopline_flare_width_m"), "has_median": st.get("has_median"),
                    "approach_width_m": round(w_app, 2),
                    "saturation_flow_pcu_h": round(cs.saturation_flow(w_app, cap_cfg)),
                    "saturation_flow_irc_sp41_pcu_h": round(cs.irc_sp41_saturation_flow(w_app)),
                    "free_left": bool(st.get("free_left")), "free_left_to_stage": st.get("free_left_to_stage"),
                    "free_left_type": st.get("free_left_type"), "free_left_source": st.get("free_left_source"),
                    "pedestrian_crossing": ((self.manifest.get("pedestrians") or {}).get("crossings") or {}).get(f"{name}|{s}")
                    or st.get("pedestrian_crossing"),
                    "osm_direction": o.get("compass"), "osm_highway": o.get("highway"), "osm_name": o.get("name"),
                    "osm_dual_carriageway": o.get("dual_carriageway"), "speed_kmh": self._arm_speed(key),
                    "model_lanes": link["lanes"] if link else None,
                    "model_lane_width_m": round(link["lane_width"], 2) if link else None,
                    "model_approach_length_m": round(link["length"], 1) if link else None,
                    "arm_type": "internal" if key in self.layout.arm_neighbor else "external",
                }
            out[name] = jd
        return out

    def stopline_pos(self, link):
        """Stop line / signal head position: set back from the junction to leave room for the zebra crossing."""
        return max(0.5, link["length"] - float(self.cfg["network"].get("stopline_setback_m", 7.0)))

    def _scenario_speeds(self, scenario):
        """Free-flow speeds of a scenario: target_speed_kmh for the whole network and target_speed_kmh_by_junction for
        the approaches of single junctions (5-130 km/h; other values are ignored with a note)."""
        def kmh(v, what):
            try:
                v = float(v)
            except (TypeError, ValueError):
                v = None
            if v is not None and 5.0 <= v <= 130.0:
                return v
            self.manifest["notes"].append(f"Scenario {what} '{v}' ignored: a free-flow speed must be 5-130 km/h")
            return None
        out = {"all": None, "junctions": {}}
        if scenario.get("target_speed_kmh") not in (None, ""):
            out["all"] = kmh(scenario["target_speed_kmh"], "target_speed_kmh")
        for name, v in (scenario.get("target_speed_kmh_by_junction") or {}).items():
            if name in self.junctions and v not in (None, ""):
                s = kmh(v, f"target_speed_kmh of {name}")
                if s is not None:
                    out["junctions"][name] = s
        if out["all"] is not None or out["junctions"]:
            per = ", ".join(f"{n} {s:g} km/h" for n, s in out["junctions"].items())
            self.manifest["notes"].append(
                "Scenario target speed: every vehicle class drives at "
                + (f"{out['all']:g} km/h" if out["all"] is not None else "its default speed")
                + (f" ({per} on the approaches of these junctions)" if per else "")
                + " when the road is free (desired speed)")
            self.manifest["target_speeds"] = {"target_speed_kmh": out["all"], "by_junction": out["junctions"]}
        return out

    def _target_kmh(self, junction):
        """Free-flow speed the scenario sets for the approaches of a junction, else None (the defaults apply)."""
        t = getattr(self, "target_speeds", None) or {}
        return (t.get("junctions") or {}).get(junction, t.get("all"))

    def _class_speed(self, cls, key):
        """Free-flow (desired) speed of a vehicle class on an approach: the scenario's target speed there, else the lower
        of the class speed (vissim_config.json vehicle_types) and the road speed."""
        t = self._target_kmh(key[0])
        return t if t is not None else min(float(self.cfg["vehicle_types"][cls]["des_speed_kmh"]), self._arm_speed(key))

    def _speed_distr(self, kmh):
        """Vissim desired speed distribution of a speed: Vissim's own one when it exists (40 = 40-45 km/h), else one made
        for it with the same shape (from the speed to 12.5 % above)."""
        near = nearest_speed_distr(kmh)
        if abs(near - kmh) < 0.5:
            return near
        no = 2000 + int(round(kmh * 10))
        if no not in self._custom_distr:
            sds = ensure_section(self.root, "speedDistributions")
            d = sub(sds, "speedDistribution", name=f"{kmh:g} km/h (scenario)", no=no)
            pts = sub(d, "speedDistrDatPts")
            sub(pts, "speedDistributionDataPoint", fx="0", x=fmt(kmh, 2))
            sub(pts, "speedDistributionDataPoint", fx="1", x=fmt(kmh * 1.125, 2))
            self._custom_distr.add(no)
        return no

    def _arm_speed(self, key):
        """Road speed (km/h) for an approach: the scenario's target speed for its junction, else the connection speed
        limit, else OSM maxspeed/class default, else 40."""
        t = self._target_kmh(key[0])
        if t is not None:
            return float(t)
        road = next((r for r in self.layout.roads.values() if key in r["arms"]), None)
        if road and road.get("speed_limit_kmh"):
            return float(road["speed_limit_kmh"])
        o = self.junctions[key[0]]["stages"][key[1]].get("osm") or {}
        return float(o.get("speed_kmh") or 40)

    # ------------------------------------------------------------------
    def _setup_base_data(self, root):
        cfg = self.cfg
        netpara = root.find("netPara")
        netpara.set("trafReg", "LEFTHANDTRAFFIC" if self.layout.lht else "RIGHTHANDTRAFFIC")
        # georeference: network origin = centroid of the junctions, mapped onto PTV spherical Mercator (R = 6371 km)
        if not self.layout.rotation_deg:
            for tag in ("refPointMap", "refPointNet"):
                old_el = netpara.find(tag)
                if old_el is not None:
                    netpara.remove(old_el)
            R = 6371000.0
            mx = R * math.radians(self.layout.lon0)
            my = R * math.log(math.tan(math.pi / 4 + math.radians(self.layout.lat0) / 2))
            sub(netpara, "refPointMap", x=repr(mx), y=repr(my))
            sub(netpara, "refPointNet", x="0", y="0")
            self.georeferenced = True
        else:
            self.georeferenced = False

        # driving behaviour for Indian mixed traffic (lateral movement / filtering)
        dbs = root.find("drivingBehaviors")
        base = next(d for d in dbs if d.get("no") == "1")
        db = copy.deepcopy(base)
        db.attrib.update({"no": "10", "name": "Nagpur urban mixed traffic (lateral)"})
        db.attrib.update({k: str(v).lower() if isinstance(v, bool) else str(v)
                          for k, v in cfg.get("driving_behavior", {}).items() if not k.startswith("_")})
        dbs.append(db)
        lbts = root.find("linkBehaviorTypes")
        sub(lbts, "linkBehaviorType", anmFlag="false", drivBehavDef="10", name="Nagpur urban mixed traffic", no="10")

        # 3D models + distributions for two-wheeler / auto-rickshaw
        models = root.find("models2D3D")
        bike_model = next(m for m in models if m.get("no") == "61")
        car_model = next(m for m in models if m.get("no") == "1") if any(m.get("no") == "1" for m in models) else bike_model
        new_models = [
            ("700", "Motorbike (two-wheeler)", bike_model, "#3dmodels#Vehicles\\Road\\Bike - Motorbike Yamaha MT 07 (2022).u3dm",
             # dimensions exactly as Vissim reads them from the 3D files (otherwise a modal prompt blocks batch runs)
             dict(length=2.0981955528259277, width=0.90660943255260706, height=1.8584439506629806, axleFront=0.3, axleRear=1.7)),
            ("710", "Auto-rickshaw", car_model, "#3dmodels#Vehicles\\Road\\Other - Auto Rickshaw.fbx",
             dict(length=2.295, width=1.2000000476837158, height=1.7999999539966742, axleFront=0.22, axleRear=1.94)),
        ]
        vissim_exe_dir = os.path.dirname(cfg["vissim_exe"])
        for no, name, tmpl, file3d, dims in new_models:
            local_file = os.path.join(vissim_exe_dir, "3DModels", file3d.replace("#3dmodels#", ""))
            m = copy.deepcopy(tmpl)
            m.set("no", no)
            m.set("name", name)
            segs = m.find("model2D3DSegs")
            for extra in list(segs)[1:]:
                segs.remove(extra)
            seg = segs[0]
            if os.path.exists(local_file):
                seg.set("file3D", file3d)
            seg.set("length", repr(dims["length"]))
            seg.set("jointRear", repr(round(dims["length"], 3)))
            seg.set("width", repr(dims["width"]))
            seg.set("height", repr(dims["height"]))
            seg.set("axleFront", str(dims["axleFront"]))
            seg.set("axleRear", str(dims["axleRear"]))
            models.append(m)
        mdist = root.find("model2D3DDistributions")
        for no, name in (("700", "Two-wheeler"), ("710", "Auto-rickshaw")):
            d = sub(mdist, "model2D3DDistribution", name=name, no=no)
            el = sub(d, "model2D3DDistrEl")
            sub(el, "model2D3DDistributionElement", model2D3D=no, share="1")

        vts = root.find("vehicleTypes")
        bike_vt = next(v for v in vts if v.get("no") == "610")
        car_vt = next(v for v in vts if v.get("no") == "100")
        tw = copy.deepcopy(bike_vt)
        tw.attrib.update({"no": "700", "name": "Two-wheeler", "model2D3DDistr": "700", "capacity": "2",
                          "maxAccelFunc": "1", "desAccelFunc": "1", "maxDecelFunc": "1", "desDecelFunc": "1",
                          "colorDistr1": "1"})
        au = copy.deepcopy(car_vt)
        au.attrib.update({"no": "710", "name": "Auto-rickshaw", "model2D3DDistr": "710", "capacity": "4"})
        vts.append(tw)
        vts.append(au)
        vcs = root.find("vehicleClasses")
        for no, name, vt in (("70", "Two-wheeler", "700"), ("71", "Auto-rickshaw", "710")):
            c = sub(vcs, "vehicleClass", anmid="", color="ff000000", name=name, no=no, useVehTypeColor="true")
            v = sub(c, "vehTypes")
            sub(v, "intObjectRef", key=vt)

    # ------------------------------------------------------------------
    def _build_links(self, root):
        L = self.layout
        ncfg = self.cfg["network"]
        links = ensure_section(root, "links")
        self.links = {}      # no -> meta
        self.arm_in = {}     # (J,s) -> inbound link no
        self.arm_out = {}    # (J,s) -> outbound link no
        side = 1.0 if L.lht else -1.0

        def lane_geom(key):
            st = self.junctions[key[0]]["stages"][key[1]]
            n = max(1, int(st.get("inbound_lanes") or 2))
            cc = float(st.get("curb_to_curb_width_m") or 12.0)
            med = 1.0 if st.get("has_median") else 0.3
            w = (cc - med) / (2.0 * n)
            w = max(float(ncfg["min_lane_width_m"]), min(float(ncfg["max_lane_width_m"]), w))
            return n, w, med

        def make_link(no, pts, n, w, name, meta):
            el = sub(links, "link", **{**LINK_ATTRS, "no": no, "name": name})
            geo = sub(el, "geometry")
            pp = sub(geo, "linkPolyPts")
            for x, y in pts:
                sub(pp, "linkPolyPoint", radiusEffect="BRAKE", radiusSrc="CALCULATED", x=fmt(x), y=fmt(y), zOffset="0")
            lanes = sub(el, "lanes")
            for _ in range(n):
                sub(lanes, "lane", markingType="1", width=fmt(w, 2))
            length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
            # head_start / head_end: direction at each end (links follow the real, curved road)
            self.links[no] = dict(meta, no=no, name=name, lanes=n, lane_width=w, length=length,
                                  start=pts[0], end=pts[-1], heading=unit((pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])),
                                  head_start=unit((pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])),
                                  head_end=unit((pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])),
                                  pts=[[round(x, 3), round(y, 3)] for x, y in pts])
            return el

        # internal roads: one link per direction
        for road in L.roads.values():
            for (ka, kb) in (road["arms"], road["arms"][::-1]):
                # vehicles leave junction A on arm ka and arrive at junction B on arm kb (stage kb[1])
                n, w, med = lane_geom(kb)
                d = n * w / 2.0 + med / 2.0
                # carriageway of this direction: the real road centreline shifted to the left (LHT) / right side
                pts = og.offset(L.road_centerline(ka), side * d)
                no = L.jidx[kb[0]] * 100 + int(kb[1][1:]) * 10 + 1
                nm = f"{ka[0]} -> {kb[0]} ({road['road_name']})"
                meta = dict(kind="internal", from_arm=list(ka), to_arm=list(kb),
                            speed_kmh=self._target_kmh(kb[0]) or road.get("speed_limit_kmh", 50),
                            road_distance_m=road.get("distance_m"))
                if getattr(self, "split_internal", False):
                    # exact replay: vehicles leaving junction A exit the model at the hand-over point; junction B's
                    # recorded vehicles enter there -> every approach carries exactly the vehicles of the input file
                    total = og.plen(pts)
                    h = min(max(15.0, float(ncfg.get("handover_after_junction_m", 45.0))), 0.4 * total)
                    exit_no = L.jidx[ka[0]] * 100 + int(ka[1][1:]) * 10 + 2
                    make_link(exit_no, og.cut(pts, 0.0, h), n, w, f"{ka[0]} {ka[1]} exit towards {kb[0]}",
                              dict(kind="exit_stub", from_arm=list(ka), speed_kmh=meta["speed_kmh"]))
                    make_link(no, og.cut(pts, h + 1.0, total), n, w, nm, dict(meta, split=True, handover_m=round(h + 1.0, 1)))
                    self.arm_out[ka] = exit_no
                else:
                    make_link(no, pts, n, w, nm, meta)
                    self.arm_out[ka] = no
                self.arm_in[kb] = no

        # external arms
        for name, j in self.junctions.items():
            for s, st in j.get("stages", {}).items():
                key = (name, s)
                if key in L.arm_neighbor:
                    continue
                n, w, med = lane_geom(key)
                d = n * w / 2.0 + med / 2.0
                u = L.arm_dir(key)
                c = L.center(name)
                r = L.junction_radius(name)
                far = r + L.arm_len.get(key, L.ext_len)
                speed = self._arm_speed(key)
                in_no = L.jidx[name] * 100 + int(s[1:]) * 10 + 1
                out_no = L.jidx[name] * 100 + int(s[1:]) * 10 + 2
                cl = L.arm_centerline(key, far)                  # junction mouth -> outer end, real road
                in_pts = og.offset(cl[::-1], side * d)           # left (LHT) of the inbound direction
                out_pts = og.offset(cl, side * d)                # left (LHT) of the outbound direction
                road = st.get("road_name", "")
                make_link(in_no, in_pts, n, w, f"{name} {s} in ({road})", dict(kind="external_in", to_arm=list(key), speed_kmh=speed))
                make_link(out_no, out_pts, n, w, f"{name} {s} out ({road})", dict(kind="external_out", from_arm=list(key), speed_kmh=speed))
                self.arm_in[key] = in_no
                self.arm_out[key] = out_no

        # connectors (turning movements) inside each junction
        self.movements = {}  # (J, s_from, s_to) -> meta
        for name, j in self.junctions.items():
            stages = list(j.get("stages", {}).keys())
            for sa in stages:
                for sb in stages:
                    if sa == sb or (name, sa) not in self.arm_in or (name, sb) not in self.arm_out:
                        continue
                    lin, lout = self.links[self.arm_in[(name, sa)]], self.links[self.arm_out[(name, sb)]]
                    tt, ang = turn_type(L.arm_dir((name, sa)), L.arm_dir((name, sb)), L.lht)
                    n_in, n_out = lin["lanes"], lout["lanes"]
                    # Each ATCS stage serves one whole approach (split phasing), so every lane may carry
                    # every movement - this avoids lane-change deadlocks on the short arms.
                    # Vissim lane 1 = rightmost lane; with fewer outbound lanes, near-side turns use the
                    # kerb-side lanes (leftmost under LHT) and far-side turns the median-side lanes.
                    near = "left" if L.lht else "right"
                    k = min(n_in, n_out)
                    tl = list(range(1, k + 1))
                    if tt == near and L.lht:
                        fl = list(range(n_in - k + 1, n_in + 1))
                        tl = list(range(n_out - k + 1, n_out + 1))
                    elif tt == near:
                        fl = list(range(1, k + 1))
                    elif L.lht:
                        fl = list(range(1, k + 1))
                    else:
                        fl = list(range(n_in - k + 1, n_in + 1))
                        tl = list(range(n_out - k + 1, n_out + 1))
                    if ncfg.get("turn_lane_discipline", False) and n_in > 1 and tt != "through":
                        # Turns only from their own side of the approach: near-side turns from the kerb-side half
                        # of the lanes, far-side turns from the median-side half (straight-on from every lane).
                        # With every lane carrying every turn, a car turning from the far lane cut across one
                        # going straight from the near lane; vehicles on different connectors do not see each
                        # other, so they drove through each other in the junction box.
                        m = max(1, min(n_in // 2, n_out))
                        kerb = (tt == near)              # LHT: kerb side = left = high Vissim lane numbers
                        if kerb == L.lht:
                            fl = list(range(n_in - m + 1, n_in + 1))
                            tl = list(range(n_out - m + 1, n_out + 1))
                        else:
                            fl, tl = list(range(1, m + 1)), list(range(1, m + 1))
                    no = 10000 + L.jidx[name] * 100 + int(sa[1:]) * 10 + int(sb[1:])
                    st_a = j["stages"][sa]
                    free_left = (st_a.get("free_left") and st_a.get("free_left_to_stage") == sb and tt == near
                                 and ncfg.get("model_free_left", True))
                    if st_a.get("free_left") and st_a.get("free_left_to_stage") == sb and tt != near:
                        self.manifest["notes"].append(f"{name} {sa}->{sb}: free-left flag ignored (movement is '{tt}' in the model)")
                    if free_left:
                        # slip lane: leaves the kerb lane upstream of the stop line, bypassing the signal head, sweeps
                        # around the corner outside the junction and joins the kerb lane of the exit road downstream -
                        # along the real slip road where junction_info gives it (free_left_path, [lat, lon] points)
                        setback = min(float(ncfg.get("free_left_setback_m", 25.0)), lin["length"] - 12.0)
                        join = min(float(ncfg.get("free_left_join_m", 15.0)), max(0.001, lout["length"] - 10.0))
                        path = [L.xy(float(p[0]), float(p[1])) for p in st_a.get("free_left_path") or []]
                        self._make_connector(links, no, lin, lout, [n_in if L.lht else 1], [n_out if L.lht else 1],
                                             f"{name} {sa}->{sb} FREE LEFT", from_pos=lin["length"] - setback,
                                             to_pos=join, path=path if len(path) >= 2 else None)
                    else:
                        self._make_connector(links, no, lin, lout, fl, tl, f"{name} {sa}->{sb} {tt}")
                    self.movements[(name, sa, sb)] = dict(connector=no, turn=tt, angle=round(ang, 1),
                                                          in_link=lin["no"], out_link=lout["no"],
                                                          free_left=bool(free_left))

        self.manifest["links"] = {str(k): {kk: (list(vv) if isinstance(vv, tuple) else vv) for kk, vv in v.items()}
                                  for k, v in self.links.items()}
        self.manifest["arm_in"] = {f"{k[0]}|{k[1]}": v for k, v in self.arm_in.items()}
        self.manifest["arm_out"] = {f"{k[0]}|{k[1]}": v for k, v in self.arm_out.items()}
        self.manifest["movements"] = {f"{k[0]}|{k[1]}|{k[2]}": v for k, v in self.movements.items()}
        self.manifest["junction_index"] = L.jidx

    def _make_connector(self, links, no, lin, lout, from_lanes, to_lanes, name, from_pos=None, to_pos=None, path=None):
        """Connector from from_lanes of lin (at its end, or at from_pos) to to_lanes of lout (at its start, or at
        to_pos). path: a traced course (model points) - it then also sets where the connector leaves and joins."""
        def end_dir(link, at_end, pos=None):
            if pos is not None and link.get("pts"):
                return og.point_at(link["pts"], pos)
            if at_end:
                return link["end"], link.get("head_end", link["heading"])
            return link["start"], link.get("head_start", link["heading"])

        def lane_center(link, lanes, at_end, pos=None):
            n, w = link["lanes"], link["lane_width"]
            base, h = end_dir(link, at_end, pos)
            k = sum(lanes) / len(lanes)
            off = ((n + 1) / 2.0 - k) * w
            return add(base, mul(right_normal(h), off))

        if path:
            from_pos = min(max(project_on(lin["pts"], path[0]), 5.0), lin["length"] - 5.0)
            to_pos = min(max(project_on(lout["pts"], path[-1]), 1.0), max(1.0, lout["length"] - 5.0))
        start_pos = lin["length"] - 0.001 if from_pos is None else from_pos
        end_pos = to_pos or 0.001
        p0 = lane_center(lin, from_lanes, True, from_pos)
        p3 = lane_center(lout, to_lanes, False, to_pos or None)
        h0, h3 = end_dir(lin, True, from_pos)[1], end_dir(lout, False, to_pos or None)[1]
        if path:                        # the real course, its two ends moved onto the lanes it connects
            pts = blend_path(path, p0, p3)
        elif to_pos:                    # joins the exit road downstream: smooth turn around the corner
            pts = corner_curve(p0, h0, p3, h3)
        else:
            cross = h0[0] * h3[1] - h0[1] * h3[0]
            pts = [p0]
            if abs(cross) > 0.2:
                # control point = intersection of the two heading rays
                dx, dy = p3[0] - p0[0], p3[1] - p0[1]
                t = (dx * h3[1] - dy * h3[0]) / cross
                ctrl = add(p0, mul(h0, t))
                if t > 0:
                    for i in range(1, 8):
                        a = i / 8.0
                        x = (1 - a) ** 2 * p0[0] + 2 * (1 - a) * a * ctrl[0] + a * a * p3[0]
                        y = (1 - a) ** 2 * p0[1] + 2 * (1 - a) * a * ctrl[1] + a * a * p3[1]
                        pts.append((x, y))
            pts.append(p3)
        # connectors must not carry the 'level' attribute (Vissim rejects the whole file)
        conn_attrs = {k: v for k, v in LINK_ATTRS.items() if k != "level"}
        el = sub(links, "link", **{**conn_attrs, "no": no, "name": name})
        sub(el, "fromLinkEndPt", link=lin["no"], pos=fmt(start_pos))
        geo = sub(el, "geometry")
        pp = sub(geo, "linkPolyPts")
        for x, y in pts:
            sub(pp, "linkPolyPoint", radiusEffect="BRAKE", radiusSrc="CALCULATED", x=fmt(x), y=fmt(y), zOffset="0")
        lanes = sub(el, "lanes")
        for fl, tl in zip(from_lanes, to_lanes):
            ln = sub(lanes, "lane", markingType="1")
            f = sub(ln, "fromLanes")
            sub(f, "objectRef", key=f"{lin['no']} {fl}")
            t = sub(ln, "toLanes")
            sub(t, "objectRef", key=f"{lout['no']} {tl}")
        sub(el, "toLinkEndPt", link=lout["no"], pos=fmt(end_pos))
        if end_pos > 1.0:       # joins the road downstream: routing decisions / counters there must come after it
            lout["slip_join_m"] = max(lout.get("slip_join_m", 0.0), end_pos)
        length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
        self.links[no] = dict(kind="connector", no=no, name=name, lanes=len(from_lanes), length=length,
                              from_link=lin["no"], to_link=lout["no"], from_pos=start_pos, to_pos=end_pos,
                              from_lanes=list(from_lanes), to_lanes=list(to_lanes),
                              start=pts[0], end=pts[-1], pts=[[round(x, 3), round(y, 3)] for x, y in pts])

    # ------------------------------------------------------------------
    def _build_demand(self, root, summaries, demand_cfg, sim_period, warmup, t0):
        cfg = self.cfg
        dcfg = cfg["demand"]
        L = self.layout
        g_scale = float(demand_cfg.get("global_scale", 1.0))
        j_scale = demand_cfg.get("junction_scale", {}) or {}
        s_scale = demand_cfg.get("stage_scale", {}) or {}
        fallback_vph = float(dcfg.get("fallback_approach_volume_vph", 600))

        # observed approach volumes (veh/h) and class mix
        q, mix, arrivals = {}, {}, {}
        for name, j in self.junctions.items():
            s_sum = summaries.get(name)
            for s in j.get("stages", {}):
                key = (name, s)
                scale = g_scale * float(j_scale.get(name, 1.0)) * float((s_scale.get(name) or {}).get(s, 1.0))
                if s_sum and s in s_sum["stages"]:
                    st = s_sum["stages"][s]
                    q[key] = st["count"] / s_sum["window_sec"] * 3600.0 * scale
                    tot = max(1, st["count"])
                    mix[key] = {c: st["classes"][c] / tot for c in CLASSES} if st["count"] else None
                    arrivals[key] = (st["arrivals_ms"], s_sum["window_start_ms"], s_sum["window_end_ms"], scale)
                else:
                    q[key] = fallback_vph * scale
                    mix[key] = None
        default_mix = {"two_wheeler": 0.55, "car": 0.30, "auto": 0.08, "bus": 0.03, "truck": 0.04}
        for k in mix:
            if not mix[k]:
                mix[k] = dict(default_mix)

        # ---- turning ratios -------------------------------------------------
        tr_default = dcfg["default_turning_ratios"]
        lo, hi = dcfg.get("turning_ratio_bounds", [0.03, 0.9])
        # realistic range per movement type (the feed has no turning counts: the fit may not push, e.g., the
        # free-left share of an approach to 70 %)
        by_turn = dcfg.get("turning_ratio_bounds_by_turn") or {}
        manual_tr = demand_cfg.get("turning_ratios", {}) or {}

        def clamp_shares(name, sa, pa):
            for _ in range(6):
                for sb in pa:
                    b = by_turn.get(self.movements[(name, sa, sb)]["turn"], (lo, hi))
                    pa[sb] = min(b[1], max(b[0], pa[sb]))
                tot = sum(pa.values()) or 1.0
                for sb in pa:
                    pa[sb] /= tot
        p = {}  # (J, s_from) -> {s_to: share}
        for name, j in self.junctions.items():
            for sa in j.get("stages", {}):
                outs = {sb: m["turn"] for (jn, a, sb), m in self.movements.items() if jn == name and a == sa}
                if not outs:
                    continue
                w = {}
                for sb, tt in outs.items():
                    same = [x for x in outs.values() if x == tt]
                    w[sb] = float(tr_default.get(tt, 0.2)) / len(same)
                man = (manual_tr.get(name) or {}).get(sa)
                if isinstance(man, dict):
                    for sb, v in man.items():
                        if sb in w:
                            w[sb] = float(v)
                tot = sum(w.values()) or 1.0
                p[(name, sa)] = {sb: v / tot for sb, v in w.items()}

        internal_links = {no: m for no, m in self.links.items() if m.get("kind") == "internal"}
        # what an upstream approach can pass on: its recorded demand, limited by its capacity (Indo-HCM
        # width-based saturation flow x recorded green / cycle) - an oversaturated junction cannot deliver
        # its whole demand to the next one, the rest of the next junction's recorded arrivals enters mid-block
        scfg, cap_cfg, pcu = cfg["signals"], cfg.get("capacity", {}), cfg["pcu_factors"]
        lost = float(scfg.get("amber_s", 3)) + float(scfg.get("red_amber_s", 1))
        eff = float(cap_cfg.get("green_extension_s", 2.0)) - float(cap_cfg.get("startup_lost_time_s", 2.0))
        src = dict(q)
        self.capacity_estimate_vph = {}
        for name, j in self.junctions.items():
            s_sum = summaries.get(name)
            if not s_sum:
                continue
            cyc = self._cycle_s(s_sum)
            for s, st in j.get("stages", {}).items():
                dur = (s_sum.get("mean_stage_duration_s") or {}).get(s)
                if not dur or (name, s) not in q:
                    continue
                sat = cs.saturation_flow(cs.approach_width_m(st, cap_cfg), cap_cfg)
                pcu_v = sum((mix.get((name, s)) or {}).get(c, 0.0) * pcu.get(c, 1.0) for c in CLASSES) or 1.0
                cap_v = sat * max(1.0, dur - lost + eff) / cyc / pcu_v
                self.capacity_estimate_vph[(name, s)] = cap_v
                src[(name, s)] = min(q[(name, s)], cap_v)
        supply = {}
        if dcfg.get("fit_internal_flows", True) and not self.split_internal:
            for _ in range(40):
                for no, m in internal_links.items():
                    A, sa = m["from_arm"]
                    target = q[tuple(m["to_arm"])]
                    sup = sum(src[(A, a)] * p[(A, a)].get(sa, 0.0) for a in self.junctions[A]["stages"] if (A, a) in p)
                    if sup <= 0:
                        continue
                    f = max(0.5, min(2.0, (target / sup) ** 0.5))
                    for a in self.junctions[A]["stages"]:
                        pa = p.get((A, a))
                        if not pa or sa not in pa or (manual_tr.get(A) or {}).get(a):
                            continue
                        pa[sa] = min(hi, max(lo, pa[sa] * f))
                        tot = sum(pa.values())
                        for k in pa:
                            pa[k] /= tot
                        if by_turn:
                            clamp_shares(A, a, pa)
        for no, m in internal_links.items():
            A, sa = m["from_arm"]
            supply[no] = sum(src[(A, a)] * p[(A, a)].get(sa, 0.0) for a in self.junctions[A]["stages"] if (A, a) in p)

        # ---- vehicle compositions -----------------------------------------
        vt = cfg["vehicle_types"]
        comps = ensure_section(root, "vehicleCompositions")
        comp_no = {}
        for i, key in enumerate(sorted(q.keys(), key=lambda k: (L.jidx[k[0]], k[1])), start=1):
            no = 100 + L.jidx[key[0]] * 10 + int(key[1][1:])
            vc = sub(comps, "vehicleComposition", name=f"{key[0]} {key[1]} observed mix", no=no)
            rf = sub(vc, "vehCompRelFlows")
            m = mix[key]
            for c in CLASSES:
                share = m.get(c, 0.0)
                if share <= 0:
                    continue
                sub(rf, "vehicleCompositionRelativeFlow",
                    desSpeedDistr=self._speed_distr(self._class_speed(c, key)),
                    relFlow=fmt(share, 4), vehType=vt[c]["no"])
            if not len(rf):
                sub(rf, "vehicleCompositionRelativeFlow", desSpeedDistr=50, relFlow="1", vehType=vt["car"]["no"])
            comp_no[key] = no

        if self.demand_mode == "exact":
            self._build_exact_inputs(root, summaries, sim_period, warmup)
        elif self.demand_mode == "continuous":
            self._build_continuous_inputs(root, summaries, sim_period, warmup, q, supply, comp_no)
        else:
            self._build_flow_inputs(root, summaries, sim_period, warmup, t0, q, arrivals, supply, comp_no)
        self._build_routes(root, p)
        self.manifest["demand"] = {
            "mode": self.demand_mode,
            "approach_volume_vph": {f"{k[0]}|{k[1]}": round(v, 1) for k, v in q.items()},
            "class_mix": {f"{k[0]}|{k[1]}": {c: round(x, 3) for c, x in m.items()} for k, m in mix.items()},
            "turning_ratios": {f"{k[0]}|{k[1]}": {sb: round(x, 3) for sb, x in v.items()} for k, v in p.items()},
            "default_turning_ratios": tr_default,
            "turning_ratio_bounds_by_turn": by_turn,
            "internal_supply_vph": {str(k): round(v, 1) for k, v in supply.items()},
            "inputs": self.inputs,
            "scale": {"global": g_scale, "junction": j_scale, "stage": s_scale},
        }

    def _build_flow_inputs(self, root, summaries, sim_period, warmup, t0, q, arrivals, supply, comp_no):
        dcfg = self.cfg["demand"]
        step = int(dcfg.get("input_interval_s", 60))
        starts = list(range(0, int(sim_period), step))
        tis = root.find("timeIntervalSets")
        vset = next(t for t in tis if t.get("no") == "VEHICLEINPUT")
        tints = vset.find("timeInts")
        for c in list(tints):
            tints.remove(c)
        for s0 in starts:
            sub(tints, "timeInterval", start=s0)

        def interval_volumes(key):
            base = q[key]
            if key not in arrivals or not arrivals[key][0]:
                return [base] * len(starts)
            arr, ws, we, scale = arrivals[key]
            vols = []
            for s0 in starts:
                a_ms = self.t0_of.get(key[0], t0) + (s0 - warmup) * 1000.0
                b_ms = a_ms + step * 1000.0
                lo_ms, hi_ms = max(a_ms, ws), min(b_ms, we)
                if hi_ms - lo_ms < step * 500.0:   # interval mostly outside observed window
                    vols.append(base)
                    continue
                n = sum(1 for t in arr if lo_ms <= t < hi_ms)
                vols.append(n / ((hi_ms - lo_ms) / 1000.0) * 3600.0 * scale)
            return vols

        inputs = ensure_section(root, "vehicleInputs")
        self.inputs = []
        in_no = 1
        for key, link_no in sorted(self.arm_in.items(), key=lambda kv: kv[1]):
            m = self.links[link_no]
            if m["kind"] == "external_in":
                vols = interval_volumes(key)
                kind = "boundary"
            else:
                deficit = max(0.0, q[key] - supply.get(link_no, 0.0))
                if deficit < 1.0:
                    continue
                vols = [deficit] * len(starts)
                kind = "midblock_deficit"
            vi = sub(inputs, "vehicleInput", anmFlag="false", link=link_no, name=f"{key[0]} {key[1]} {kind}", no=in_no)
            tv = sub(vi, "timeIntVehVols")
            for s0, v in zip(starts, vols):
                sub(tv, "timeIntervalVehVolume", cont="false", timeInt=f"1 {s0 * 1000}", vehComp=comp_no[key],
                    volType="STOCHASTIC", volume=fmt(max(0.0, v), 1))
            self.inputs.append(dict(no=in_no, link=link_no, arm=list(key), kind=kind,
                                    mean_vph=round(sum(vols) / len(vols), 1)))
            in_no += 1

    # ---- exact (vehicle-by-vehicle) replay -------------------------------------
    def _approach_injection(self, key, cls):
        """Link where the approach's vehicles are injected and their free-flow time to the ATCS detection zone."""
        link_no = self.arm_in[key]
        lk = self.links[link_no]
        arr_dist = float(self.cfg.get("arrival_detector_distance_m", 60.0))
        det_pos = max(min(6.0, lk["length"] * 0.5), lk["length"] - arr_dist)
        v = self._class_speed(cls, key) / 3.6
        return link_no, det_pos / max(v, 1.0)

    def _exact_lead(self, summaries):
        lead = 0.0
        for name, s_sum in summaries.items():
            for s, st in s_sum["stages"].items():
                if (name, s) not in self.arm_in:
                    continue
                for t, c, _ in st.get("vehicles", []):
                    rel = (t - self.t0_of[name]) / 1000.0
                    if rel < -60:          # far outside the capture window - ignored in the lead
                        continue
                    lead = max(lead, self._approach_injection((name, s), c)[1] - rel)
        return float(math.ceil(min(lead, 120.0) + 3.0))

    def _build_continuous_inputs(self, root, summaries, sim_period, warmup, q, supply, comp_no):
        """Recorded vehicles enter at the external approaches (class + time, earlier cycles repeated during the
        warm-up); internal approaches are fed by the upstream junction through the fitted turning ratios. Where the
        upstream junction cannot supply the recorded count, the difference enters at the start of the road."""
        ext = {k for k, no in self.arm_in.items() if self.links[no]["kind"] == "external_in"}
        self._build_exact_inputs(root, summaries, sim_period, warmup, arms=ext, prefill=True)
        inputs = root.find("vehicleInputs")
        in_no = max([int(v.get("no")) for v in inputs] or [0]) + 1
        starts_ms = [int(round(float(t.get("start")) * 1000))
                     for t in next(t for t in root.find("timeIntervalSets") if t.get("no") == "VEHICLEINPUT").find("timeInts")]
        feed = {}
        for key, link_no in sorted(self.arm_in.items(), key=lambda kv: kv[1]):
            if key in ext:
                continue
            s_sum = summaries.get(key[0])
            rec = s_sum["stages"][key[1]]["count"] if s_sum and key[1] in s_sum["stages"] else None
            up = supply.get(link_no, 0.0)
            deficit = max(0.0, q[key] - up)
            feed[f"{key[0]}|{key[1]}"] = {"recorded_vehicles": rec, "recorded_vph": round(q[key], 1),
                                          "upstream_supply_vph": round(up, 1), "midblock_input_vph": round(deficit, 1)}
            if deficit < 1.0:
                continue
            vi = sub(inputs, "vehicleInput", anmFlag="false", link=link_no, name=f"{key[0]} {key[1]} mid-block", no=in_no)
            tv = sub(vi, "timeIntVehVols")
            for st_ms in starts_ms:
                sub(tv, "timeIntervalVehVolume", cont="false", timeInt=f"1 {st_ms}", vehComp=comp_no[key],
                    volType="STOCHASTIC", volume=fmt(deficit, 1))
            self.inputs.append(dict(no=in_no, link=link_no, arm=list(key), kind="midblock_deficit", mean_vph=round(deficit, 1)))
            in_no += 1
        self.manifest["continuous_feed"] = feed
        big = [k for k, v in feed.items() if v["midblock_input_vph"] > 0.25 * max(1.0, v["recorded_vph"])]
        if big:
            self.manifest["notes"].append(
                "Continuous traffic: the upstream junction supplies less than the recorded count on " + ", ".join(big) +
                " even at the turning-ratio bounds; the difference enters at the start of the road (side streets / parking)")

    def _build_exact_inputs(self, root, summaries, sim_period, warmup, arms=None, prefill=False):
        cfg = self.cfg
        vt = cfg["vehicle_types"]
        step = float(cfg["demand"].get("exact_interval_s", 1))
        n_int = int(math.ceil(sim_period / step))
        tis = root.find("timeIntervalSets")
        vset = next(t for t in tis if t.get("no") == "VEHICLEINPUT")
        tints = vset.find("timeInts")
        for c in list(tints):
            tints.remove(c)
        for i in range(n_int):
            sub(tints, "timeInterval", start=fmt(i * step, 3))

        comps = ensure_section(root, "vehicleCompositions")
        comp_cache = {}

        def single_class_comp(cls, speed):
            k = (cls, speed)
            if k not in comp_cache:
                no = 300 + len(comp_cache) + 1
                vc = sub(comps, "vehicleComposition", name=f"Exact replay {cls} (speed distribution {speed})", no=no)
                rf = sub(vc, "vehCompRelFlows")
                sub(rf, "vehicleCompositionRelativeFlow", desSpeedDistr=speed, relFlow="1", vehType=vt[cls]["no"])
                comp_cache[k] = no
            return comp_cache[k]

        inputs = ensure_section(root, "vehicleInputs")
        self.inputs = []
        exact = {}
        in_no = 1
        early = late = n_pre = 0
        for key, link_no in sorted(self.arm_in.items(), key=lambda kv: kv[1]):
            s_sum = summaries.get(key[0])
            if not s_sum or key[1] not in s_sum["stages"] or (arms is not None and key not in arms):
                continue
            buckets, zone_times, inject = {}, {}, {}
            vehs = [(t, c, vid, False) for t, c, vid in s_sum["stages"][key[1]].get("vehicles", [])]
            if prefill:
                # warm-up: the recorded arrivals of the first cycle(s) repeated whole cycles earlier, so the network
                # holds realistic traffic (queues, platoons on the roads) when the recorded window starts
                cyc_ms = self._cycle_s(s_sum) * 1000.0
                ws = s_sum["window_start_ms"]
                first = [(t, c, vid) for t, c, vid, _ in vehs if ws <= t < ws + cyc_ms]
                k = 1
                while first and ws - k * cyc_ms > self.t0_of[key[0]] - warmup * 1000.0 - cyc_ms:
                    vehs.extend((t - k * cyc_ms, c, f"{vid}_pre{k}", True) for t, c, vid in first)
                    k += 1
            for t, c, vid, is_pre in vehs:
                t_zone = warmup + (t - self.t0_of[key[0]]) / 1000.0
                t_inj = t_zone - self._approach_injection(key, c)[1]
                if is_pre and (t_inj < 0 or t_zone >= warmup + self.eval_shift_s.get(key[0], 0.0)):
                    continue
                if t_inj < 0:
                    early += 1
                    t_inj = 0.0
                if t_inj >= sim_period - 1:
                    late += 1
                    continue
                b = int(t_inj // step)
                buckets.setdefault(c, {}).setdefault(b, 0)
                buckets[c][b] += 1
                inject.setdefault(c, []).append(round(b * step, 2))
                if is_pre:
                    n_pre += 1
                else:
                    zone_times.setdefault(c, []).append(round(t_zone, 2))
            for c, bk in buckets.items():
                speed = self._speed_distr(self._class_speed(c, key))
                comp = single_class_comp(c, speed)
                vi = sub(inputs, "vehicleInput", anmFlag="false", link=link_no, name=f"{key[0]} {key[1]} {c} (exact replay)", no=in_no)
                tv = sub(vi, "timeIntVehVols")
                for i in range(n_int):
                    n = bk.get(i, 0)
                    sub(tv, "timeIntervalVehVolume", cont="false", timeInt=f"1 {int(round(i * step * 1000))}",
                        vehComp=comp, volType="EXACT", volume=fmt(n * 3600.0 / step, 1))
                self.inputs.append(dict(no=in_no, link=link_no, arm=list(key), kind="exact", vehicle_class=c,
                                        vehicles=sum(bk.values()), mean_vph=round(sum(bk.values()) / sim_period * 3600, 1)))
                in_no += 1
            # inject_times_s: release second of every vehicle of the input (incl. warm-up repeats) - the parser
            # matches them first-in-first-out with the vehicles entering the approach to measure the entry wait
            exact[f"{key[0]}|{key[1]}"] = {"input_vehicles": sum(len(v) for v in zone_times.values()),
                                           "by_class": {c: len(v) for c, v in zone_times.items()},
                                           "zone_times_s": {c: sorted(v) for c, v in zone_times.items()},
                                           "inject_times_s": {c: sorted(v) for c, v in inject.items()},
                                           "injection_lead_s": {c: round(self._approach_injection(key, c)[1], 2) for c in inject},
                                           "injection_link": link_no}
        self.manifest["exact_replay"] = {"interval_s": step, "approaches": exact,
                                         "vehicles_total": sum(a["input_vehicles"] for a in exact.values()),
                                         "injected_at_time_zero": early, "dropped_after_end": late,
                                         "warmup_prefill_vehicles": n_pre}
        if n_pre:
            self.manifest["notes"].append(f"Warm-up: {n_pre} vehicles repeat the recorded arrivals of the first signal cycle "
                                          f"at each external approach, so queues and platoons exist when the recorded window "
                                          f"starts (they are not part of the evaluation)")
        if early:
            self.manifest["notes"].append(f"Exact replay: {early} vehicles were recorded so early that they are injected at t=0")
        if late:
            self.manifest["notes"].append(f"Exact replay: {late} vehicles fall after the simulation end (600 s cap) and were not injected")

    def _build_routes(self, root, p):
        # ---- static routes ----------------------------------------------------
        rds = ensure_section(root, "vehicleRoutingDecisionsStatic")
        for key, link_no in sorted(self.arm_in.items(), key=lambda kv: kv[1]):
            if key not in p:
                continue
            lin = self.links[link_no]
            pos = min(4.0, lin["length"] * 0.1)
            if lin.get("slip_join_m"):        # after the point where a free-left slip joins this road
                pos = min(max(pos, lin["slip_join_m"] + 3.0), lin["length"] - 10.0)
            dec = sub(rds, "vehicleRoutingDecisionStatic", allVehTypes="true", anmFlag="false", combineStaRoutDec="false",
                      link=link_no, name=f"{key[0]} {key[1]} turning", no=link_no, pos=fmt(pos),
                      routeChoiceMeth="STATIC")
            vrs = sub(dec, "vehRoutSta")
            for r_no, (sb, share) in enumerate(sorted(p[key].items()), start=1):
                mv = self.movements[(key[0], key[1], sb)]
                lout = self.links[mv["out_link"]]
                dest = min(2.0, lout["length"] * 0.05) if lout["kind"] == "internal" else max(1.0, lout["length"] - 5.0)
                join = self.links[mv["connector"]].get("to_pos") or 0.0
                if join > 1.0:                # a slip joining downstream: the route ends just after the join
                    dest = min(max(dest, join + 1.0), lout["length"] - 0.5)
                rt = sub(vrs, "vehicleRouteStatic", destLink=lout["no"], destPos=fmt(dest), formula="", name=f"{sb} {mv['turn']}",
                         no=r_no, relFlow=f"2 0:{fmt(share * 100.0, 3)}")
                seq = sub(rt, "linkSeq")
                sub(seq, "intObjectRef", key=mv["connector"])

    # ------------------------------------------------------------------
    def _plan_for_junction(self, name, summary, plan, cycle_default):
        """Returns (cycle_s, offset_s, {stage: (green_start, green_end_incl_amber)}) for plan mode."""
        scfg = self.cfg["signals"]
        amber, ra = float(scfg["amber_s"]), 0.0
        stages = list(self.junctions[name].get("stages", {}).keys())
        order = (plan.get("stage_order", {}) or {}).get(name) or (summary["stage_order"] if summary else stages)
        order = [s for s in order if s in stages] + [s for s in stages if s not in order]
        cycle = float((plan.get("cycle_time_s", {}) or {}).get(name) or plan.get("common_cycle_time_s") or 0)
        split_mode = plan.get("green_splits", "observed")
        manual = (plan.get("green_splits_s", {}) or {}).get(name)
        min_g = float(scfg["min_green_s"])
        lost = amber + 1.0  # amber + all-red per stage

        if manual:
            dur = {s: float(manual.get(s, min_g + lost)) for s in order}
            if not cycle:
                cycle = sum(dur.values())
        elif split_mode == "webster" and summary:
            pcu = self.cfg["pcu_factors"]
            cap_cfg = self.cfg.get("capacity", {})
            y = {}
            for s in order:
                st = summary["stages"].get(s, {"classes": {}})
                flow = sum(st["classes"].get(c, 0) * pcu.get(c, 1.0) for c in CLASSES) / summary["window_sec"] * 3600.0
                w = cs.approach_width_m(self.junctions[name]["stages"][s], cap_cfg)
                sat = cs.saturation_flow(w, cap_cfg)          # Indo-HCM 2017, from the approach width
                y[s] = max(0.01, flow / sat)
            Y = min(0.95, sum(y.values()))
            Ltot = lost * len(order)
            if not cycle:
                cycle = max(60.0, min(180.0, (1.5 * Ltot + 5.0) / (1.0 - Y)))
            eff = max(len(order) * min_g, cycle - Ltot)
            dur = {s: max(min_g, eff * y[s] / sum(y.values())) + lost for s in order}
        else:
            obs = summary["mean_stage_duration_s"] if summary else {}
            dur = {s: float(obs.get(s, 25.0)) for s in order}
            if not cycle:
                cycle = sum(dur.values()) or cycle_default
        tot = sum(dur.values())
        k = cycle / tot
        dur = {s: max(min_g + lost, d * k) for s, d in dur.items()}
        # renormalise exactly to the cycle
        k = cycle / sum(dur.values())
        windows, t = {}, 0.0
        for s in order:
            d = dur[s] * k
            windows[s] = (round(t, 1), round(t + d, 1))
            t += d
        offsets = plan.get("offsets_s", {}) or {}
        offset = float(offsets.get(name, 0.0)) if isinstance(offsets, dict) else 0.0
        ped = self._ped_phase_for(name)
        if ped:
            w = ped["phase_s"]
            if ped.get("cycle", "extend") == "fixed":
                # keep the cycle length: vehicle stages are compressed to make room for the pedestrian stage
                k2 = (cycle - w) / cycle
                windows = {s: (round(a * k2, 1), round(b * k2, 1)) for s, (a, b) in windows.items()}
                windows["PED"] = (round(cycle - w, 1), round(cycle, 1))
            else:
                windows["PED"] = (round(cycle, 1), round(cycle + w, 1))
                cycle += w
        return round(cycle, 1), offset, windows, order

    def _flow_warmup(self, summaries, sim_cfg, cfg):
        """Warm-up (s) of a run whose vehicles Vissim generates from hourly volumes ('flow' demand: the forecasts).
        They start at the model's edge, so measuring waits until the roads are full: the longest drive in from the
        edge + one signal cycle (the wait for green at the first junction) + the longest drive between two junctions
        + a margin (vissim_config.json demand.flow_warmup_margin_s), at most demand.flow_max_warmup_s and never less
        than simulation.warmup_s. With 60 s the roads between junctions were still filling during the first ~2
        minutes measured, so forecast runs came out 2-7 % low at junctions and up to 18 % low on roads between them.
        Other demand modes: simulation.warmup_s, as before."""
        base = float(sim_cfg.get("warmup_s", 60))
        if self.demand_mode != "flow":
            return base
        dcfg = cfg.get("demand") or {}
        secs = lambda lk: lk["length"] / max(1.0, lk.get("speed_kmh", 40) / 3.6)      # noqa: E731
        edge = max([secs(lk) for lk in self.links.values() if lk.get("kind") == "external_in"] or [0.0])
        trip = max([secs(lk) for lk in self.links.values() if lk.get("kind") == "internal"] or [0.0])
        cyc = max([self._cycle_s(s) for s in summaries.values()] or [0.0])
        margin = float(dcfg.get("flow_warmup_margin_s", 10))
        cap = float(dcfg.get("flow_max_warmup_s", 220))
        warmup = float(math.ceil(min(cap, max(base, edge + cyc + trip + margin))))
        self.manifest["notes"].append(
            f"Warm-up {warmup:.0f} s (flow demand: the roads fill before measuring starts): longest drive in from the "
            f"model edge {edge:.0f} s + signal cycle {cyc:.0f} s + longest drive between junctions {trip:.0f} s + "
            f"margin {margin:.0f} s (at most {cap:.0f} s)")
        return warmup

    def _cycle_s(self, summary):
        """Typical signal cycle of a junction: median start-to-start time of its first stage in the recorded data."""
        ivs = (summary or {}).get("intervals") or []
        order = (summary or {}).get("stage_order") or []
        if ivs and order:
            starts = [a for s, a, _ in ivs if s == order[0]]
            cyc = sorted((b - a) / 1000.0 for a, b in zip(starts, starts[1:]))
            cyc = [c for c in cyc if 20.0 <= c <= 300.0]
            if cyc:
                return cyc[len(cyc) // 2]
        mean = sum(((summary or {}).get("mean_stage_duration_s") or {}).values())
        return mean if mean > 20 else float(self.cfg["signals"].get("default_cycle_s", 100))

    def _phase_shifts(self, summaries):
        """Seconds by which each junction's window starts after the earliest one in the simulation: the real gap
        between the captures minus whole cycles of that junction (keeps the real signal offsets)."""
        ref = min(summaries.values(), key=lambda s: s["window_start_ms"])["window_start_ms"]
        raw = {}
        for n, s in summaries.items():
            d = (s["window_start_ms"] - ref) / 1000.0
            c = self._cycle_s(s)
            raw[n] = d - round(d / c) * c
        lo = min(raw.values())
        return {n: round(v - lo, 1) for n, v in raw.items()}

    def _peds_enabled(self):
        pc = self.ped_cfg or {}
        return bool(pc.get("enabled", True)) and pc.get("agents", True) is not False and \
            pc.get("mode", "concurrent") in ("concurrent", "exclusive_phase")

    def _ped_crossing(self, name, s):
        """Pedestrian crossing of one arm: length, volume (surveyed or assumed) and walk-time parameters."""
        st = self.junctions[name]["stages"][s]
        pcx = st.get("pedestrian_crossing") or {}
        pc = self.ped_cfg or {}
        length = float(pcx.get("crossing_length_m") or st.get("curb_to_curb_width_m") or 12.0)
        vol = pcx.get("volume_pph")
        return {"length_m": length, "volume_pph": float(vol if vol is not None else pc.get("default_volume_pph", 100)),
                "volume_source": "surveyed" if vol is not None else "assumed",
                "marked_zebra": pcx.get("marked_zebra"), "refuge_island": pcx.get("refuge_island"),
                "clearance_s": round(length / float(pc.get("design_crossing_speed_mps", 0.95)), 1)}

    def _ped_walk_windows(self, open_ms, clearance_ms, end_ms):
        """Walk intervals on one arm (ms) between the times its approach is open to vehicles: after an all-red,
        ending early enough that a pedestrian who starts at the end of the walk clears before the next green."""
        pc = self.ped_cfg or {}
        all_red, min_walk = float(pc.get("all_red_s", 2)) * 1000.0, float(pc.get("min_walk_s", 7)) * 1000.0
        gaps, t = [], 0.0
        for a, b in sorted(open_ms):
            gaps.append((t, a))
            t = max(t, b + all_red)
        gaps.append((t, end_ms + clearance_ms))
        out = []
        for g0, g1 in gaps:
            w0, w1 = g0, min(end_ms, g1 - clearance_ms)
            if w1 - w0 >= min_walk:
                out.append((int(w0), int(w1)))
        return out

    def _ped_phase_for(self, name):
        """Exclusive pedestrian stage (all vehicle signals red) for a junction, or None."""
        pc = getattr(self, "ped_cfg", {}) or {}
        if pc.get("mode") != "exclusive_phase":
            return None
        only = pc.get("junctions")
        if only and name not in only:
            return None
        speed = float(pc.get("walk_speed_mps", 1.2))
        widest = max(float(st.get("curb_to_curb_width_m") or 12.0) for st in self.junctions[name]["stages"].values())
        auto = round(float(pc.get("initial_walk_s", 7.0)) + widest / speed)
        phase = pc.get("phase_s", "auto")
        return {"phase_s": float(auto if phase in (None, "auto") else phase), "cycle": pc.get("cycle", "extend"),
                "crossing_m": widest, "walk_speed_mps": speed}

    def _green_wave_offsets(self, plans, route, directions="both"):
        """Offsets for a green wave along the route. "forward": the through stage turns green when the platoon from
        the previous junction arrives (the reverse direction gets whatever band is left). "both": each junction's
        offset is searched in 1 s steps for the widest through band of the route and its reverse together, so one
        direction is not bought with stops in the other. Returns (offsets, {"forward_arrivals_on_green_pct",
        "reverse_arrivals_on_green_pct"}): share of each direction's upstream green that reaches the next signal on green."""
        L = self.layout
        amber = float(self.cfg["signals"]["amber_s"])

        def feed(J, arm_stage):                    # stage at J whose through movement exits on arm_stage
            f = [sa for (jn, sa, sb), m in self.movements.items() if jn == J and sb == arm_stage and m["turn"] == "through"]
            return f[0] if f else next(iter(plans[J]["windows"]))

        def tt_to(road, B):                        # the scenario's free-flow speed on B's approach, else the road's
            tB = self._target_kmh(B)
            if tB:
                return float(road.get("distance_m") or 400) / (tB / 3.6)
            return float(road.get("free_flow_sec") or (road.get("distance_m", 400) / (road.get("speed_limit_kmh", 40) / 3.6)))

        legs = []                                  # per road: stages and travel times in both directions
        for A, B in zip(route, route[1:]):
            road = next((r for r in L.roads.values() if {r["arms"][0][0], r["arms"][1][0]} == {A, B}), None)
            if not road:
                print(f"  [WARN] green wave: no modelled road between {A} and {B}")
                route = route[:len(legs) + 1]
                break
            arm_A = next(a for a in road["arms"] if a[0] == A)
            arm_B = next(a for a in road["arms"] if a[0] == B)
            legs.append({"fwd": (feed(A, arm_A[1]), arm_B[1], tt_to(road, B)),
                         "rev": (feed(B, arm_B[1]), arm_A[1], tt_to(road, A))})

        offsets = {route[0]: plans[route[0]]["offset"]}
        for (A, B), lg in zip(zip(route, route[1:]), legs):      # one-way solution (also the tie-break below)
            sa, sb, tt = lg["fwd"]
            offsets[B] = round((offsets[A] + plans[A]["windows"][sa][0] + tt - plans[B]["windows"][sb][0])
                               % plans[B]["cycle"], 1)

        def green(J, s, offs, t):                  # stage s of J shows green at time t
            C = plans[J]["cycle"]
            a, b = plans[J]["windows"][s]
            return (t - offs[J] - a) % C < max(1.0, b - a - amber)

        def band(chain, offs, step=0.5):           # chain [(junction, stage, travel time to it)], first tt unused
            J0, s0, _ = chain[0]
            a, b = plans[J0]["windows"][s0]
            n = int(max(1.0, b - a - amber) / step)
            ok = 0
            for i in range(n):
                t = offs[J0] + a + (i + 0.5) * step
                for J, s, tt in chain[1:]:
                    t += tt
                    if not green(J, s, offs, t):
                        break
                else:
                    ok += 1
            return ok * step

        def green_s(J, s):
            a, b = plans[J]["windows"][s]
            return max(1.0, b - a - amber)

        def bands(offs):                           # per road: green of the upstream stage that arrives on green
            f = r = 0.0                            # at the next signal, summed per direction (seconds per cycle)
            for (A, B), lg in zip(zip(route, route[1:]), legs):
                f += band([(A, lg["fwd"][0], 0.0), (B, lg["fwd"][1], lg["fwd"][2])], offs)
                r += band([(B, lg["rev"][0], 0.0), (A, lg["rev"][1], lg["rev"][2])], offs)
            return f, r

        if not legs:
            return offsets, {}
        if directions == "both" and len({plans[J]["cycle"] for J in route}) > 1:
            print("  [WARN] green wave: junction cycles differ, two-way offsets need a common cycle - one-way offsets used")
            directions = "forward"
        if directions == "both":
            # A band through every junction in both directions is often impossible with the given stage orders,
            # so each road counts on its own: widest total band, then the more even split between directions,
            # then the offset nearest the one-way solution. Coordinate search, junction by junction.
            ideal = dict(offsets)
            for _ in range(3):
                moved = False
                for B in route[1:]:
                    C, best, prev = plans[B]["cycle"], None, offsets[B]
                    for o in [prev] + list(range(int(C))):   # the current offset first: kept unless beaten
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
        f, r = bands(offsets)
        fg = sum(green_s(A, lg["fwd"][0]) for A, lg in zip(route, legs))
        rg = sum(green_s(B, lg["rev"][0]) for B, lg in zip(route[1:], legs))
        return offsets, {"forward_arrivals_on_green_pct": round(100 * f / fg, 1),
                         "reverse_arrivals_on_green_pct": round(100 * r / rg, 1)}

    def _build_signals(self, root, summaries, mode, plan, sim_period, warmup, t0):
        scfg = self.cfg["signals"]
        amber_ms, ra_ms = int(scfg["amber_s"] * 1000), int(scfg["red_amber_s"] * 1000)
        scs = ensure_section(root, "signalControllers")
        heads = ensure_section(root, "signalHeads")
        L = self.layout
        self.signal_info = {}
        cycle_default = float(scfg["default_cycle_s"])

        plans = {}
        for name in self.junctions:
            summ = summaries.get(name)
            if mode == "plan" or not summ:
                c, off, win, order = self._plan_for_junction(name, summ, plan, cycle_default)
                plans[name] = {"cycle": c, "offset": off, "windows": win, "order": order}
        coord = plan.get("coordination") or {}
        if mode == "plan" and coord.get("route"):
            offs, bw = self._green_wave_offsets(plans, coord["route"], coord.get("directions", "both"))
            for n, o in offs.items():
                plans[n]["offset"] = o
            self.manifest["notes"].append(f"Green-wave offsets along {' -> '.join(coord['route'])} "
                                          f"({coord.get('directions', 'both')}): {offs}, green-band arrivals {bw}")

        concurrent_peds = self._peds_enabled() and (self.ped_cfg or {}).get("mode", "concurrent") == "concurrent"
        for name, j in self.junctions.items():
            sc_no = L.jidx[name]
            stages = list(j.get("stages", {}).keys())
            sg_list = [(str(int(s[1:])), s) for s in stages]
            info = {"sc": sc_no, "stages": {s: int(s[1:]) for s in stages}}
            ped_sgs = {s: PED_SG_BASE + int(s[1:]) for s in stages if (name, s) in self.arm_in} if concurrent_peds else {}
            if ped_sgs:
                info["ped_sgs"] = ped_sgs
            if mode == "replay" and name in summaries:
                summ = summaries[name]
                windows = self._replay_windows(summ, sim_period, warmup, self.t0_of.get(name, t0))
                cmds = {}
                for s, a, b in windows:
                    g_on = a + ra_ms
                    if b - g_on < 2000:
                        continue
                    cmds.setdefault(str(int(s[1:])), []).extend([("3", g_on), ("1", b)])
                # pedestrians walk across an arm while its approach is closed (red): stage start (red/amber) to red
                ped_walk = {}
                for s, psg in ped_sgs.items():
                    open_ms = [(a, b) for s2, a, b in windows if s2 == s]
                    walk = self._ped_walk_windows(open_ms, self._ped_crossing(name, s)["clearance_s"] * 1000.0,
                                                  sim_period * 1000.0)
                    ped_walk[s] = [[w0 / 1000.0, w1 / 1000.0] for w0, w1 in walk]
                    cmds[str(psg)] = [x for w0, w1 in walk for x in (("3", w0), ("1", w1))]
                for k in cmds:
                    cmds[k].sort(key=lambda x: x[1])
                    # cmds must lie inside [0, cycle]
                    cmds[k] = [(d, min(max(0, t), sim_period * 1000)) for d, t in cmds[k]]
                sig = build_sig_xml(sc_no, sg_list, sim_period * 1000, cmds, amber_ms, ra_ms,
                                    ped_sgs=[(str(v), f"Pedestrians {s}") for s, v in ped_sgs.items()])
                if ped_walk:
                    info["ped_walk_windows_s"] = ped_walk
                sc = sub(scs, "signalController", **SC_ATTRS, cycTm="0", cycTmIsVar="true",
                         intSupplyData=base64.b64encode(sig.encode("utf-8")).decode("ascii"),
                         name=f"{name} (ATCS replay)", no=sc_no, offset="0", progNo="1", type="FIXEDTIME")
                sub(sc, "rampMeterPara", metEvalInt="60", metRateQDisp="0.25", occupDes="0.25", occupQDispAct="0.5",
                    occupQDispDeact="0.1", regPara="0.019444444444444441")
                sgs = sub(sc, "sgs")
                for sg_no, s in sg_list:
                    sub(sgs, "signalGroup", **SG_ATTRS, amber=int(scfg["amber_s"]), endGreen="0", endRed="0",
                        name=s, no=sg_no, redAmber=int(scfg["red_amber_s"]))
                for s, psg in ped_sgs.items():
                    sub(sgs, "signalGroup", **SG_ATTRS, amber="0", endGreen="0", endRed="0",
                        name=f"Pedestrians {s}", no=psg, redAmber="0")
                info.update(type="FIXEDTIME (Vissig replay)", windows_sim_s=[[s, a / 1000.0, b / 1000.0] for s, a, b in windows])
                self._sig_files[f"sc{sc_no}_{name.replace(' ', '_')}.sig"] = sig
            else:
                pl = plans[name]
                # Fixed time (simple) controllers only accept whole seconds
                cyc = int(round(pl["cycle"]))
                pl["cycle"], pl["offset"] = cyc, int(round(pl["offset"])) % cyc
                pl["windows"] = {s: (int(round(a)) % cyc, int(round(b))) for s, (a, b) in pl["windows"].items()}
                sc = sub(scs, "signalController", **SC_ATTRS, cycTm=cyc, cycTmIsVar="false",
                         name=f"{name} (plan)", no=sc_no, offset=pl["offset"], progNo="1", type="FIXEDTIMESIMPLE")
                sub(sc, "rampMeterPara", metEvalInt="60", metRateQDisp="0.25", occupDes="0.25", occupQDispAct="0.5",
                    occupQDispDeact="0.1", regPara="0.019444444444444441")
                sgs = sub(sc, "sgs")
                amber = int(scfg["amber_s"])
                for sg_no, s in sg_list:
                    a, b = pl["windows"][s]
                    sub(sgs, "signalGroup", **SG_ATTRS, amber=amber, endGreen=max(a + 1, b - amber) % cyc,
                        endRed=a, name=s, no=sg_no, redAmber="0")
                if "PED" in pl["windows"]:
                    a, b = pl["windows"]["PED"]
                    clear = int(self.cfg.get("pedestrians", {}).get("clearance_s", 3))
                    sub(sgs, "signalGroup", **SG_ATTRS, amber="0", endGreen=max(a + 1, b - clear) % cyc,
                        endRed=a % cyc, name="Pedestrians (exclusive)", no=PED_SG, redAmber="0")
                pc = self.ped_cfg or {}
                ped_walk = {}
                for s, psg in ped_sgs.items():
                    a, b = pl["windows"][s]
                    w0 = b + float(pc.get("all_red_s", 2))
                    w1 = a + cyc - self._ped_crossing(name, s)["clearance_s"]
                    if w1 - w0 < float(pc.get("min_walk_s", 7)):
                        continue
                    w0, w1 = int(round(w0)) % cyc, int(round(w1)) % cyc
                    sub(sgs, "signalGroup", **SG_ATTRS, amber="0", endGreen=w1, endRed=w0,
                        name=f"Pedestrians {s}", no=psg, redAmber="0")
                    ped_walk[s] = [w0, w1]
                info["ped_sgs"] = {s: v for s, v in ped_sgs.items() if s in ped_walk}
                if ped_walk:
                    info["ped_walk_windows_cycle_s"] = ped_walk
                info.update(type="FIXEDTIMESIMPLE (plan)", cycle_s=pl["cycle"], offset_s=pl["offset"],
                            stage_windows_s=pl["windows"], stage_order=pl["order"])
            # signal heads on every lane of the inbound link
            for s in stages:
                link_no = self.arm_in.get((name, s))
                if not link_no:
                    continue
                lk = self.links[link_no]
                for lane in range(1, lk["lanes"] + 1):
                    sub(heads, "signalHead", **SIG_HEAD_ATTRS, lane=f"{link_no} {lane}", localNo=lane,
                        name=f"{name} {s} L{lane}", no=sc_no * 100 + int(s[1:]) * 10 + lane,
                        pos=fmt(self.stopline_pos(lk)), sg=f"{sc_no} {int(s[1:])}")
            self.signal_info[name] = info
        self.manifest["signals"] = self.signal_info

    def _build_free_left_merges(self, root):
        """Free-left vehicles give way where their slip joins the exit road: to the through / right-turning traffic that
        the signal releases onto the same exit lane (Vissim conflict area, the signalised connector has right of way)."""
        cas = ensure_section(root, "conflictAreas")
        no = max([int(c.get("no")) for c in cas] or [0]) + 1
        merges = []
        for (jn, sa, sb), mv in sorted(self.movements.items(), key=lambda kv: kv[1]["connector"]):
            if not mv.get("free_left"):
                continue
            slip = self.links[mv["connector"]]
            if (slip.get("to_pos") or 0.0) > 1.0:
                # the slip joins the exit road downstream of the junction: it gives way to the traffic on that road
                sub(cas, "conflictArea", addStopDist="0", anticipRout="0", avoidBlockMajor="true", avoidBlockMinor="1",
                    conflTypDetmAuto="true", conflTypMan="MERGING", frontGapDef="0.5", linkA=mv["out_link"],
                    linkB=slip["no"], mesoCritGap="3", minGapBlockDef="2", no=no, obsAdjLns="false", rearGapDef="0.5",
                    safDistFactDef="1.5", status="AHASRIGHTOFWAY", visibLinkA="100", visibLinkB="100")
                merges.append({"no": no, "junction": jn, "slip": f"{sa}->{sb}", "slip_connector": slip["no"],
                               "gives_way_to": f"the traffic on the exit road ({sb})", "priority_link": mv["out_link"],
                               "joins_at_m": round(slip["to_pos"], 1)})
                no += 1
                continue
            for (jn2, sa2, sb2), mv2 in sorted(self.movements.items(), key=lambda kv: kv[1]["connector"]):
                if jn2 != jn or mv2 is mv or mv2["out_link"] != mv["out_link"] or mv2.get("free_left"):
                    continue
                other = self.links[mv2["connector"]]
                if not set(other.get("to_lanes") or []) & set(slip.get("to_lanes") or []):
                    continue            # they end on different lanes of the exit road: no merge
                sub(cas, "conflictArea", addStopDist="0", anticipRout="0", avoidBlockMajor="true", avoidBlockMinor="1",
                    conflTypDetmAuto="true", conflTypMan="MERGING", frontGapDef="0.5", linkA=other["no"], linkB=slip["no"],
                    mesoCritGap="3", minGapBlockDef="2", no=no, obsAdjLns="false", rearGapDef="0.5", safDistFactDef="1.5",
                    status="AHASRIGHTOFWAY", visibLinkA="100", visibLinkB="100")
                merges.append({"no": no, "junction": jn, "slip": f"{sa}->{sb}", "slip_connector": slip["no"],
                               "gives_way_to": f"{sa2}->{sb2} ({mv2['turn']})", "priority_connector": other["no"]})
                no += 1
        self.manifest["free_left_merges"] = merges
        if merges:
            self.manifest["notes"].append(f"Free-left slips: vehicles give way where the slip joins the exit road to the traffic "
                                          f"on it ({len(merges)} merge points)")

    def _build_pedestrians(self, root):
        """Pedestrians walking across every arm on its zebra crossing (both directions).
        concurrent (default): each arm has its own pedestrian signal group that shows WALK while the arm's approach
        is red; vehicles turning into the arm (and free-left vehicles) give way to pedestrians at the zebra
        (Vissim conflict areas). exclusive_phase: all crossings walk in the exclusive pedestrian stage."""
        pc = self.ped_cfg
        L = self.layout
        links = root.find("links")
        inputs = root.find("vehicleInputs")
        heads = root.find("signalHeads")
        tts = root.find("vehicleTravelTimeMeasurements")
        comps = root.find("vehicleCompositions")
        cas = ensure_section(root, "conflictAreas")
        tints = next(t for t in root.find("timeIntervalSets") if t.get("no") == "VEHICLEINPUT").find("timeInts")
        starts_ms = [int(round(float(t.get("start")) * 1000)) for t in tints]
        exclusive = pc.get("mode") == "exclusive_phase"
        speed_distr = int(pc.get("walk_speed_distribution", pc.get("speed_distribution", 1007)))   # 4.32 km/h
        comp = sub(comps, "vehicleComposition", name="Pedestrians", no=399)
        rf = sub(comp, "vehCompRelFlows")
        sub(rf, "vehicleCompositionRelativeFlow", desSpeedDistr=speed_distr, relFlow="0.5", vehType="510")
        sub(rf, "vehicleCompositionRelativeFlow", desSpeedDistr=speed_distr, relFlow="0.5", vehType="520")
        zebra_w = float(pc.get("zebra_width_m", 3.0))
        in_no = max([int(v.get("no")) for v in inputs] or [0]) + 1
        link_no, tt_no = 70000, 300000
        ca_no = max([int(c.get("no")) for c in cas] or [0]) + 1
        ped_tt, ped_links, crossings, conflicts = {}, [], {}, []

        def crosses(p0, p1, pts):
            def ccw(a, b, c):
                return (c[1] - a[1]) * (b[0] - a[0]) - (b[1] - a[1]) * (c[0] - a[0])
            for a, b in zip(pts, pts[1:]):
                if (ccw(p0, p1, a) > 0) != (ccw(p0, p1, b) > 0) and (ccw(a, b, p0) > 0) != (ccw(a, b, p1) > 0):
                    return True
            return False

        for name, j in self.junctions.items():
            info = self.signal_info.get(name, {})
            sc = info.get("sc")
            if exclusive and not self._ped_phase_for(name):
                continue
            c = L.center(name)
            r = L.junction_radius(name)
            for s, st in j.get("stages", {}).items():
                key = (name, s)
                if key not in self.arm_in or key not in self.arm_out:
                    continue
                sg = PED_SG if exclusive else (info.get("ped_sgs") or {}).get(s)
                if not sg:
                    continue
                cx = self._ped_crossing(name, s)
                u = L.arm_dir(key)
                lin = self.links[self.arm_in[key]]
                lout = self.links[self.arm_out[key]]
                med = 1.0 if st.get("has_median") else 0.3
                half = (lin["lanes"] * lin["lane_width"] + lout["lanes"] * lout["lane_width"] + med) / 2.0
                rc = r + 3.8                                      # centre of the zebra crossing
                vol = cx["volume_pph"] / 2.0                      # per walking direction
                arm_links = []
                for sgn in (1.0, -1.0):                           # one walking direction per link
                    base = add(c, mul(u, rc + 0.25 * zebra_w * sgn))
                    p0 = add(base, mul(right_normal(u), sgn * (half + 1.5)))
                    p1 = add(base, mul(right_normal(u), -sgn * (half + 1.5)))
                    link_no += 1
                    el = sub(links, "link", **{**LINK_ATTRS, "no": link_no, "name": "", "linkBehavType": "4",
                                               "displayType": "104"})
                    geo = sub(el, "geometry")
                    pp = sub(geo, "linkPolyPts")
                    for x, y in (p0, p1):
                        sub(pp, "linkPolyPoint", radiusEffect="BRAKE", radiusSrc="CALCULATED", x=fmt(x), y=fmt(y), zOffset="0")
                    lab = sub(el, "label", showLabel="false")
                    sub(lab, "labPosRel", x="0", y="0")
                    lanes = sub(el, "lanes")
                    sub(lanes, "lane", width=fmt(zebra_w / 2.0, 2))
                    length = math.dist(p0, p1)
                    self.links[link_no] = dict(kind="crosswalk", no=link_no, name=f"{name} {s} crosswalk", lanes=1,
                                               lane_width=zebra_w / 2.0, length=length, start=p0, end=p1, arm=[name, s],
                                               pts=[[round(p0[0], 3), round(p0[1], 3)], [round(p1[0], 3), round(p1[1], 3)]])
                    vi = sub(inputs, "vehicleInput", anmFlag="false", link=link_no, name=f"{name} {s} pedestrians", no=in_no)
                    tv = sub(vi, "timeIntVehVols")
                    for st_ms in starts_ms:
                        sub(tv, "timeIntervalVehVolume", cont="false", timeInt=f"1 {st_ms}", vehComp=399,
                            volType="STOCHASTIC", volume=fmt(vol, 1))
                    in_no += 1
                    # pedestrians wait on the footpath, 1.2 m before the kerb
                    sub(heads, "signalHead", **SIG_HEAD_ATTRS, lane=f"{link_no} 1", localNo=1,
                        name=f"{name} {s} pedestrian signal", no=90000 + link_no % 10000, pos="1.2", sg=f"{sc} {sg}")
                    tt_no += 1
                    tt = sub(tts, "vehicleTravelTimeMeasurement", name=f"{name} {s} pedestrian crossing", no=tt_no)
                    sub(tt, "end", link=link_no, pos=fmt(length - 0.3))
                    sub(tt, "start", link=link_no, pos="0.3")
                    ped_tt[str(tt_no)] = {"junction": name, "arm": s, "crossing_m": round(length, 1),
                                          "free_walk_s": round((length - 0.6) / 1.2, 1)}
                    ped_links.append({"link": link_no, "junction": name, "arm": s})
                    arm_links.append(link_no)
                    if not exclusive:
                        # vehicles entering this arm (from the other stages or a free-left slip) give way at the zebra
                        others = [lout] + [self.links[mv["connector"]] for (jn, a, _), mv in self.movements.items()
                                           if jn == name and a == s and mv.get("free_left")]
                        for ol in others:
                            if not crosses(p0, p1, ol["pts"]):
                                continue
                            sub(cas, "conflictArea", addStopDist="0", anticipRout="0", avoidBlockMajor="true",
                                avoidBlockMinor="1", conflTypDetmAuto="true", conflTypMan="CROSSING", frontGapDef="0.5",
                                linkA=link_no, linkB=ol["no"], mesoCritGap="3", minGapBlockDef="2", no=ca_no,
                                obsAdjLns="false", rearGapDef="0.5", safDistFactDef="1.5", status="AHASRIGHTOFWAY",
                                visibLinkA="100", visibLinkB="100")
                            conflicts.append({"no": ca_no, "crosswalk": link_no, "yielding_link": ol["no"],
                                              "yielding": "free-left slip" if ol.get("kind") == "connector"
                                              else "vehicles entering the arm"})
                            ca_no += 1
                crossings[f"{name}|{s}"] = dict(cx, links=arm_links, signal_group=sg,
                                                walk_windows_s=(info.get("ped_walk_windows_s") or {}).get(s),
                                                walk_windows_cycle_s=(info.get("ped_walk_windows_cycle_s") or {}).get(s))
        self.manifest["pedestrians"] = {"config": {k: v for k, v in pc.items() if not k.startswith("_")},
                                        "mode": "exclusive_phase" if exclusive else "concurrent",
                                        "phases": {n: self._ped_phase_for(n) for n in self.junctions if self._ped_phase_for(n)},
                                        "crossings": crossings, "conflict_areas": conflicts,
                                        "travel_times": ped_tt, "links": ped_links,
                                        "volume_pph_per_direction": float(pc.get("default_volume_pph", 100)) / 2.0}
        n_assumed = sum(1 for v in crossings.values() if v["volume_source"] == "assumed")
        how = ("exclusive pedestrian stage" if exclusive
               else "walk while the approach is red; turning and free-left vehicles give way at the zebra")
        self.manifest["notes"].append(
            f"Pedestrians: {len(crossings)} signalised zebra crossings ({how}); design crossing speed "
            f"{pc.get('design_crossing_speed_mps', 0.95)} m/s (IRC:103-2012) sets the clearance time"
            + (f"; {n_assumed} crossings use the assumed volume of {pc.get('default_volume_pph', 100)} ped/h "
               f"(no pedestrian counts in the ATCS data)" if n_assumed else ""))

    def _replay_windows(self, summ, sim_period, warmup, t0):
        """Maps observed stage intervals to sim time (ms) and extends them over warm-up / gaps by repeating cycles."""
        ivs = [(s, (a - t0) + warmup * 1000.0, (b - t0) + warmup * 1000.0) for s, a, b in summ["intervals"]]
        if not ivs:
            return []
        end_ms = sim_period * 1000.0
        # typical cycle pattern (last complete cycle in stage order)
        order = summ["stage_order"]
        mean = summ["mean_stage_duration_s"]
        pattern = [(s, mean.get(s, 25.0) * 1000.0) for s in order if s in mean] or [(ivs[0][0], 25000.0)]
        cyc = sum(d for _, d in pattern)

        # backward extension (warm-up / before window)
        pre = []
        t = ivs[0][1]
        idx = next((i for i, (s, _) in enumerate(pattern) if s == ivs[0][0]), 0)
        while t > 0:
            idx = (idx - 1) % len(pattern)
            s, d = pattern[idx]
            pre.append((s, max(0.0, t - d), t))
            t -= d
        # forward extension
        post = []
        t = ivs[-1][2]
        idx = next((i for i, (s, _) in enumerate(pattern) if s == ivs[-1][0]), 0)
        while t < end_ms:
            idx = (idx + 1) % len(pattern)
            s, d = pattern[idx]
            post.append((s, t, min(end_ms, t + d)))
            t += d
        out = list(reversed(pre)) + ivs + post
        return [(s, int(max(0, a)), int(min(end_ms, b))) for s, a, b in out if min(end_ms, b) - max(0, a) >= 1000 and cyc > 0]

    # ------------------------------------------------------------------
    def _build_measurements(self, root):
        dcps = ensure_section(root, "dataCollectionPoints")
        qcs = ensure_section(root, "queueCounters")
        tts = ensure_section(root, "vehicleTravelTimeMeasurements")
        arr_dist = float(self.cfg.get("arrival_detector_distance_m", 60.0))
        tt_dist = float(self.cfg.get("movement_tt_start_distance_m", 80.0))
        # on links between junctions, start the movement sections just past the upstream junction's
        # acceleration zone so queues longer than tt_dist are still inside the delay measurement
        tt_internal = float(self.cfg.get("movement_tt_internal_start_m", 60.0))
        L = self.layout
        det = {}
        for key, link_no in sorted(self.arm_in.items(), key=lambda kv: kv[1]):
            lk = self.links[link_no]
            j, s = L.jidx[key[0]], int(key[1][1:])
            stop_pos = min(lk["length"] - 0.5, self.stopline_pos(lk) + 0.5)
            arr_pos = max(min(6.0, lk["length"] * 0.5), lk["length"] - arr_dist)
            ids = {"stopline": [], "arrival": [], "entry": []}
            entry_pos = min(1.0, lk["length"] * 0.05)
            if lk.get("slip_join_m"):         # after the join of a free-left slip, so its vehicles count as demand too
                entry_pos = min(max(entry_pos, lk["slip_join_m"] + 2.0), arr_pos - 1.0)
            for lane in range(1, lk["lanes"] + 1):
                no_stop = j * 1000 + s * 100 + lane
                no_arr = j * 1000 + s * 100 + 50 + lane
                no_ent = j * 1000 + s * 100 + 70 + lane
                sub(dcps, "dataCollectionPoint", lane=f"{link_no} {lane}", name=f"{key[0]} {key[1]} L{lane} stopline",
                    no=no_stop, pos=fmt(stop_pos))
                sub(dcps, "dataCollectionPoint", lane=f"{link_no} {lane}", name=f"{key[0]} {key[1]} L{lane} arrival",
                    no=no_arr, pos=fmt(arr_pos))
                # entry of the approach (furthest upstream point): demand = unimpeded arrivals at the stop line
                sub(dcps, "dataCollectionPoint", lane=f"{link_no} {lane}", name=f"{key[0]} {key[1]} L{lane} entry",
                    no=no_ent, pos=fmt(entry_pos))
                ids["stopline"].append(no_stop)
                ids["arrival"].append(no_arr)
                ids["entry"].append(no_ent)
            ids["entry_pos"] = round(entry_pos, 2)
            ids["speed_kmh"] = lk.get("speed_kmh") or self._arm_speed(key)
            # free-left slip lanes bypass the stop line: count their discharge on the slip connector
            for (jn, sa, sb), mv in self.movements.items():
                if jn == key[0] and sa == key[1] and mv.get("free_left"):
                    no_fl = j * 1000 + s * 100 + 49
                    conn = self.links[mv["connector"]]
                    sub(dcps, "dataCollectionPoint", lane=f"{mv['connector']} 1", name=f"{key[0]} {key[1]} free-left discharge",
                        no=no_fl, pos=fmt(min(2.0, conn["length"] * 0.2)))
                    ids["stopline"].append(no_fl)
                    ids["free_left_dcp"] = no_fl
            sub(qcs, "queueCounter", link=link_no, name=f"{key[0]} {key[1]} queue", no=link_no, pos=fmt(self.stopline_pos(lk)))
            det[f"{key[0]}|{key[1]}"] = dict(ids, link=link_no, stop_pos=stop_pos, arrival_pos=arr_pos)

        movement_tt = {}
        for (name, sa, sb), mv in sorted(self.movements.items(), key=lambda kv: kv[1]["connector"]):
            lin, lout = self.links[mv["in_link"]], self.links[mv["out_link"]]
            start = max(min(5.0, lin["length"] * 0.3), lin["length"] - tt_dist)
            if lin.get("kind") == "internal":
                start = min(start, tt_internal)
            if lin.get("slip_join_m"):        # vehicles joining from a free-left slip are measured too
                start = min(max(start, lin["slip_join_m"] + 2.0), lin["length"] - 5.0)
            no = 100000 + L.jidx[name] * 100 + int(sa[1:]) * 10 + int(sb[1:])
            conn = self.links[mv["connector"]]
            # the section ends just after the connector joins the exit road (a free-left slip joins it downstream)
            join = conn.get("to_pos") or 0.001
            end = min(join + 1.5, lout["length"] - 0.5) if join > 1.0 else min(1.5, lout["length"] * 0.5)
            tt = sub(tts, "vehicleTravelTimeMeasurement", name=f"{name} {sa}->{sb} {mv['turn']}", no=no)
            sub(tt, "end", link=lout["no"], pos=fmt(end))
            sub(tt, "start", link=lin["no"], pos=fmt(start))
            movement_tt[str(no)] = dict(junction=name, from_stage=sa, to_stage=sb, turn=mv["turn"],
                                        in_link=lin["no"], start_pos=round(start, 2),
                                        ideal_distance_m=round(min(conn.get("from_pos") or lin["length"], lin["length"])
                                                               - start + conn["length"] + max(0.0, end - join), 1))

        corridor_tt = {}
        k = 1
        for no, m in sorted(self.links.items()):
            if m.get("kind") != "internal":
                continue
            B, sb = m["to_arm"]
            thr = [(sb2, mv) for (jn, a, sb2), mv in self.movements.items() if jn == B and a == sb and mv["turn"] == "through"]
            if not thr:
                continue
            sb2, mv = thr[0]
            lout = self.links[mv["out_link"]]
            tno = 200000 + k
            k += 1
            tt = sub(tts, "vehicleTravelTimeMeasurement", name=f"Corridor {m['from_arm'][0]} -> {B} (through {B} {sb}->{sb2})", no=tno)
            sub(tt, "end", link=lout["no"], pos=fmt(min(1.5, lout["length"] * 0.5)))
            sub(tt, "start", link=no, pos=fmt(min(1.0, m["length"] * 0.1)))
            corridor_tt[str(tno)] = dict(from_junction=m["from_arm"][0], to_junction=B, link=no,
                                         through=f"{sb}->{sb2}", road_distance_m=m.get("road_distance_m"),
                                         start_pos=round(min(1.0, m["length"] * 0.1), 2),
                                         model_distance_m=round(m["length"] + self.links[mv["connector"]]["length"], 1))

        # Vissim delay measurements over the travel time sections: native stops and standstill time per
        # vehicle, counted every time step (the 1 s vehicle record misses short stops)
        dms = ensure_section(root, "delayMeasurements")
        delay_meas = {}
        by_arm = {}
        for tno, v in movement_tt.items():
            by_arm.setdefault((v["junction"], v["from_stage"]), []).append(int(tno))
        for (name, sa), nos in sorted(by_arm.items(), key=lambda kv: (L.jidx[kv[0][0]], kv[0][1])):
            dno = 300000 + L.jidx[name] * 100 + int(sa[1:]) * 10
            dm = sub(dms, "delayMeasurement", name=f"{name} {sa} approach", no=dno)
            refs = sub(dm, "vehTravTmMeas")
            for tno in sorted(nos):
                sub(refs, "intObjectRef", key=tno)
            delay_meas[str(dno)] = {"kind": "approach", "junction": name, "stage": sa}
        for tno in sorted(corridor_tt, key=int):
            dno = 400000 + int(tno) % 1000
            dm = sub(dms, "delayMeasurement", name=f"Corridor {corridor_tt[tno]['from_junction']} -> {corridor_tt[tno]['to_junction']}", no=dno)
            sub(sub(dm, "vehTravTmMeas"), "intObjectRef", key=tno)
            delay_meas[str(dno)] = {"kind": "corridor", "travel_time_no": tno}
        self.manifest["detectors"] = det
        self.manifest["movement_travel_times"] = movement_tt
        self.manifest["corridor_travel_times"] = corridor_tt
        self.manifest["delay_measurements"] = delay_meas

    def _build_corridor_routes(self, root):
        """Corridors (vissim_config.json 'corridors') whose junctions are all in the model: per direction an
        end-to-end travel time + delay section (entry approach of the first junction to the exit of the last one)
        and one leg per pair of consecutive junctions (start of the road after junction k to the exit of k+1)."""
        L = self.layout
        tts = root.find("vehicleTravelTimeMeasurements")
        dms = root.find("delayMeasurements")
        ctt = self.manifest.setdefault("corridor_travel_times", {})
        tt_dist = float(self.cfg.get("movement_tt_start_distance_m", 80.0))
        route_no, leg_no = 250000, 260000
        out = {}

        def road_arms(A, B):
            road = next((r for r in L.roads.values() if {r["arms"][0][0], r["arms"][1][0]} == {A, B}), None)
            if not road:
                return None
            return next(a for a in road["arms"] if a[0] == A), next(a for a in road["arms"] if a[0] == B), road

        def best_move(jn, sa=None, sb=None):
            """Through movement (or the straightest one) from approach sa or into exit arm sb."""
            cands = [(k, mv) for k, mv in self.movements.items() if k[0] == jn and (sa is None or k[1] == sa)
                     and (sb is None or k[2] == sb) and not mv.get("free_left")]
            if not cands:
                return None
            return min(cands, key=lambda kv: (kv[1]["turn"] != "through", abs(kv[1]["angle"])))

        def compass4(A, B):
            ja, jb = self.junctions[A], self.junctions[B]
            dx = (jb["longitude"] - ja["longitude"]) * math.cos(math.radians(ja["latitude"]))
            dy = jb["latitude"] - ja["latitude"]
            brg = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0      # 0 = north, clockwise
            return ["northbound", "eastbound", "southbound", "westbound"][int(((brg + 45.0) % 360.0) // 90.0)]

        for cid, spec in (self.cfg.get("corridors") or {}).items():
            names = list(spec["junctions"] if isinstance(spec, dict) else spec)
            if len(names) < 2 or not all(n in self.junctions for n in names):
                continue
            if any(road_arms(A, B) is None for A, B in zip(names, names[1:])):
                self.manifest["notes"].append(f"Corridor {cid}: a road between its junctions is not modelled; skipped")
                continue
            directions = []
            for seq in (names, names[::-1]):
                legs, ok = [], True
                # entry approach at the first junction: the one that goes straight on towards the second junction
                a_out1 = road_arms(seq[0], seq[1])[0]
                mv0 = best_move(seq[0], sb=a_out1[1])
                # exit at the last junction: straight on from the arm coming from the previous junction
                a_in_n = road_arms(seq[-2], seq[-1])[1]
                mvn = best_move(seq[-1], sa=a_in_n[1])
                if not mv0 or not mvn:
                    continue
                for k, (A, B) in enumerate(zip(seq, seq[1:]), start=1):
                    a_out, a_in, road = road_arms(A, B)
                    nxt = road_arms(B, seq[k + 1])[0][1] if k + 1 < len(seq) else None
                    mvB = best_move(B, sa=a_in[1], sb=nxt)
                    int_link = self.arm_in.get(a_in)
                    if not mvB or not int_link:
                        ok = False
                        break
                    # reuse the corridor-link section when it ends on the same exit, else add one
                    key = next((t for t, v in ctt.items() if v.get("link") == int_link
                                and v.get("through") == f"{a_in[1]}->{mvB[0][2]}"), None)
                    if key is None:
                        leg_no += 1
                        lk = self.links[int_link]
                        lout = self.links[mvB[1]["out_link"]]
                        tt = sub(tts, "vehicleTravelTimeMeasurement", name=f"Corridor {cid} leg {A} -> {B}", no=leg_no)
                        sub(tt, "end", link=lout["no"], pos=fmt(min(1.5, lout["length"] * 0.5)))
                        sub(tt, "start", link=int_link, pos=fmt(min(1.0, lk["length"] * 0.1)))
                        key = str(leg_no)
                        ctt[key] = dict(from_junction=A, to_junction=B, link=int_link, through=f"{a_in[1]}->{mvB[0][2]}",
                                        road_distance_m=road.get("distance_m"), start_pos=round(min(1.0, lk["length"] * 0.1), 2),
                                        model_distance_m=round(lk["length"] + self.links[mvB[1]["connector"]]["length"], 1))
                        dno = 400000 + leg_no % 1000 + 500
                        dm = sub(dms, "delayMeasurement", name=f"Corridor {cid} leg {A} -> {B}", no=dno)
                        sub(sub(dm, "vehTravTmMeas"), "intObjectRef", key=leg_no)
                        self.manifest.setdefault("delay_measurements", {})[str(dno)] = {"kind": "corridor", "travel_time_no": key}
                    legs.append({"leg_id": f"leg_{k}", "from_junction": A, "to_junction": B, "road_name": road.get("road_name"),
                                 "road_distance_m": road.get("distance_m"), "travel_time_no": key})
                if not ok:
                    continue
                route_tt = None
                if not self.split_internal:
                    route_no += 1
                    lin = self.links[self.arm_in[(seq[0], mv0[0][1])]]
                    lout = self.links[mvn[1]["out_link"]]
                    start = max(min(5.0, lin["length"] * 0.3), lin["length"] - tt_dist)
                    tt = sub(tts, "vehicleTravelTimeMeasurement", name=f"Corridor {cid} {' -> '.join(seq)}", no=route_no)
                    sub(tt, "end", link=lout["no"], pos=fmt(min(1.5, lout["length"] * 0.5)))
                    sub(tt, "start", link=lin["no"], pos=fmt(start))
                    route_tt = str(route_no)
                    dno = 450000 + route_no % 1000
                    dm = sub(dms, "delayMeasurement", name=f"Corridor {cid} {seq[0]} -> {seq[-1]}", no=dno)
                    sub(sub(dm, "vehTravTmMeas"), "intObjectRef", key=route_no)
                    self.manifest.setdefault("delay_measurements", {})[str(dno)] = {"kind": "corridor_route", "travel_time_no": route_tt}
                directions.append({
                    "direction": compass4(seq[0], seq[-1]), "from_junction": seq[0], "to_junction": seq[-1],
                    "junctions": seq, "entry": {"junction": seq[0], "stage": mv0[0][1], "link": self.arm_in[(seq[0], mv0[0][1])],
                                               "start_pos": round(start, 2) if route_tt else None},
                    "exit": {"junction": seq[-1], "stage": mvn[0][2]},
                    "route_travel_time_no": route_tt, "legs": legs})
            if directions:
                out[cid] = {"corridor_id": cid, "name": spec.get("name") if isinstance(spec, dict) else cid,
                            "junctions": names, "directions": directions}
        self.manifest["corridors"] = out
        if self.split_internal and out:
            self.manifest["notes"].append("Exact replay splits the roads between junctions, so no vehicle drives a whole "
                                          "corridor: corridor results are per leg only (use the continuous mode for "
                                          "end-to-end corridor travel times)")

    # ------------------------------------------------------------------
    def _setup_evaluation(self, root, sim_period, warmup, sim_cfg):
        ev = root.find("evaluation")
        ev.set("evalOutDir", "#data#")
        # Evaluations not covered by Student licences pop up a modal warning that blocks batch (-s) runs
        for tag in ("managedLanes",):
            el = ev.find(tag)
            if el is not None:
                ev.remove(el)
        frm, to = str(int(warmup)), str(int(sim_period))
        # queue counters in short slices give a queue time series (share of time a link is close to full)
        # and let the parser keep only the slices inside the evaluation window
        q_int = str(int(self.cfg.get("queue_interval_s", 10)))
        self.manifest["evaluation"] = {"from_s": int(warmup), "to_s": int(sim_period), "queue_interval_s": int(q_int)}
        for tag, attrs in [
            ("dataCollRawData", {"writeFile": "true", "fromTime": "0", "toTime": to}),
            ("vehTravTmRawData", {"writeFile": "true", "fromTime": "0", "toTime": to}),
            ("sigChgs", {"writeFile": "true"}),
            ("dataColl", {"collectData": "true", "fromTime": frm, "toTime": to, "interval": to}),
            ("queues", {"collectData": "true", "fromTime": frm, "toTime": to, "interval": q_int}),
            ("vehTravTms", {"collectData": "true", "fromTime": frm, "toTime": to, "interval": to}),
            # delay measurement slices: every junction / corridor is evaluated over its own recorded window
            ("delays", {"collectData": "true", "fromTime": frm, "toTime": to, "interval": q_int}),
            ("vehNetPerf", {"collectData": "true", "fromTime": frm, "toTime": to, "interval": to}),
        ]:
            el = ev.find(tag)
            if el is None:
                el = sub(ev, tag)
            for k, v in attrs.items():
                el.set(k, v)
        vr = ev.find("vehRec")
        if vr is not None:
            vr.set("writeFile", "true")
            vr.set("fromTime", "0")
            vr.set("toTime", to)
            # resolution = time steps per record -> one record per simulation second
            vr.set("resolution", str(int(sim_cfg.get("sim_resolution", 10))))
            sel = vr.find("selectedAttributes")
            for c in list(sel):
                sel.remove(c)
            # COORDFRONT / COORDREAR: exact position and heading of every vehicle for the 3D network viewer
            for aid, dec in [("SIMSEC", 2), ("NO", 0), ("VEHTYPE", 0), ("LANE\\LINK\\NO", 0), ("LANE\\INDEX", 0),
                             ("POS", 2), ("SPEED", 2), ("INQUEUE", 0), ("COORDFRONT", 2), ("COORDREAR", 2)]:
                sub(sel, "attributeSelection", attributeID=aid, decimals=dec,
                    format="SECONDS" if aid == "SIMSEC" else "DEFAULT", showUnits="false")

    def _build_background(self, root, out_dir):
        """True-scale satellite image under the network (map_background.py). Unlike Vissim's Mercator background
        map it does not drift away from the links far from the reference point, and it also works when the
        network is rotated."""
        self.satellite_background = False
        if not self.cfg["network"].get("satellite_background", False):
            return
        pts = [q for lk in self.links.values() for q in (lk.get("pts") or [lk["start"], lk["end"]])]
        if not pts:
            return
        margin = 60.0
        bbox = (min(p[0] for p in pts) - margin, min(p[1] for p in pts) - margin,
                max(p[0] for p in pts) + margin, max(p[1] for p in pts) + margin)
        try:
            import map_background
            fn = "background_satellite.jpg"
            map_background.build(os.path.join(out_dir, fn), bbox, self.layout.lat0, self.layout.lon0,
                                 self.layout.rotation_deg)
        except Exception as e:
            self.manifest["notes"].append(f"Satellite background image skipped: {e}")
            return
        bis = ensure_section(root, "backgroundImages")
        el = sub(bis, "backgroundImage", anisoFilt="true", level="1", no=str(len(bis) + 1), pathFilename=f"#data#{fn}",
                 res3D="TILES", tileSizeHoriz="4096", tileSizeVert="4096", type="FROMFILE", zOffset="-0.2")
        sub(el, "coordBL", x=fmt(bbox[0]), y=fmt(bbox[1]))
        sub(el, "coordTR", x=fmt(bbox[2]), y=fmt(bbox[3]))
        self.satellite_background = True
        self.manifest["background_image"] = {"file": fn, "bbox": [round(v, 2) for v in bbox],
                                             "attribution": map_background.ATTRIBUTION}
        self.manifest["notes"].append(f"True-scale satellite background ({map_background.ATTRIBUTION}); "
                                      f"Vissim's own Mercator map is switched off because it drifts from the network")

    def write_sig_files(self, out_dir):
        for fn, sig in (getattr(self, "_sig_files", {}) or {}).items():
            with open(os.path.join(out_dir, fn), "w", encoding="utf-8") as f:
                f.write(sig)


# ============================================================================
# CLI
# ============================================================================

def main():
    ap = argparse.ArgumentParser(description="Generate a PTV Vissim .inpx for the Nagpur ATCS corridor")
    ap.add_argument("--out", default=None, help="Output directory (default: vissim_models/replay_<timestamp>)")
    ap.add_argument("--mode", choices=["replay", "plan"], default="replay")
    ap.add_argument("--cycle", type=float, default=None, help="Common cycle time for plan mode")
    ap.add_argument("--license", choices=["student", "full"], default=None)
    args = ap.parse_args()

    cfg = load_config()
    b = VissimModelBuilder(cfg, license_type=args.license)
    payloads = {n: resolve_junction_payload({"junction": n}) for n in b.junctions}
    scen = {"scenario_name": f"ATCS {args.mode}", "signal_plan": {"mode": args.mode}}
    if args.cycle:
        scen["signal_plan"]["common_cycle_time_s"] = args.cycle
    out = args.out or os.path.join(BASE_DIR, cfg["output_root"], f"{args.mode}_{datetime.now(tz=IST).strftime('%Y%m%d_%H%M%S')}")
    path = b.build(payloads, scen, out)
    b.write_sig_files(out)
    print(f"[OK] Vissim network written: {path}")
    for n in b.manifest["notes"]:
        print(f"  - {n}")


if __name__ == "__main__":
    main()
