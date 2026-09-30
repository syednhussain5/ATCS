"""
osm_junction_enrichment.py
=============================================================================
Cross-checks and enriches junction_info.json with OpenStreetMap road data.

For every junction (lat/lon from junction_info.json) it downloads the OSM road
network around it (Overpass API, cached in osm_cache/) and derives per stage:
  * real arm bearing (used to lay out external arms in Vissim)
  * road class, OSM name, maxspeed (or class default), lanes (if tagged)
  * dual carriageway (separate one-way ways in/out  -> median)
  * FREE-LEFT slip lanes (short one-way *_link / slip roads that bypass the
    junction and turn left - left-hand traffic)
and reports data-quality issues (direction labels, median flags, lanes,
connection distances) against junction_info.json.

Output: junction_info_enriched.json (the original file + an "osm" block per
stage + "free_left" flags + "data_quality" notes) - used automatically by
vissim_model_builder.py when present.

  python osm_junction_enrichment.py            # use cache if present
  python osm_junction_enrichment.py --refresh  # re-download from Overpass
=============================================================================
"""

import os
import sys
import json
import math
import time
import argparse
import itertools
import urllib.request
import urllib.parse

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "osm_cache")
OVERPASS_URLS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter"]
ROAD_CLASSES = "motorway|trunk|primary|secondary|tertiary|unclassified|residential"
CLASS_RANK = {"motorway": 7, "trunk": 6, "primary": 5, "secondary": 4, "tertiary": 3, "unclassified": 2, "residential": 1}
CLASS_DEFAULT_SPEED = {"motorway": 80, "trunk": 60, "primary": 50, "secondary": 50, "tertiary": 40,
                       "unclassified": 30, "residential": 30}
COMPASS = {"North": 90.0, "East": 0.0, "South": 270.0, "West": 180.0,
           "North-East": 45.0, "North-West": 135.0, "South-East": 315.0, "South-West": 225.0}
ARM_RADIUS_M = 55.0


def angdiff(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def compass_label(math_deg):
    c = (90.0 - math_deg) % 360.0
    return ["North", "North-East", "East", "South-East", "South", "South-West", "West", "North-West"][int(((c + 22.5) % 360) // 45)]


def overpass(query, retries=4):
    last = None
    for attempt in range(retries):
        for url in OVERPASS_URLS:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                             headers={"User-Agent": "Nagpur-ATCS-Vissim/1.0"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    return json.loads(r.read().decode("utf-8"))
            except Exception as e:
                last = e
        time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"Overpass unavailable: {last}")


def fetch_junction(name, lat, lon, refresh=False):
    os.makedirs(CACHE_DIR, exist_ok=True)
    fn = os.path.join(CACHE_DIR, f"{name.replace(' ', '_').lower()}.json")
    if os.path.exists(fn) and not refresh:
        with open(fn, "r", encoding="utf-8") as f:
            return json.load(f), "cache"
    q = (f'[out:json][timeout:25];(way(around:200,{lat},{lon})[highway~"^({ROAD_CLASSES})(_link)?$"];'
         f'node(around:80,{lat},{lon})[highway=traffic_signals];);out tags geom;')
    d = overpass(q)
    d["_meta"] = {"fetched": time.strftime("%Y-%m-%d %H:%M:%S"), "lat": lat, "lon": lon}
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(d, f)
    time.sleep(5)  # be polite to the public Overpass servers
    return d, "overpass"


class JunctionOSM:
    def __init__(self, name, lat, lon, osm):
        self.name, self.lat0, self.lon0 = name, lat, lon
        self.ways = []
        self.signals = 0
        for e in osm.get("elements", []):
            if e["type"] == "node":
                self.signals += 1
                continue
            if e["type"] != "way" or "geometry" not in e:
                continue
            pts = [self.xy(p) for p in e["geometry"]]
            self.ways.append({"id": e["id"], "tags": e.get("tags", {}), "pts": pts,
                              "dists": [math.hypot(*p) for p in pts],
                              "length": sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))})
        self.arms = self._find_arms()
        self.slips = self._find_slip_roads()

    def xy(self, p):
        R = 6371000.0
        return (math.radians(p["lon"] - self.lon0) * R * math.cos(math.radians(self.lat0)),
                math.radians(p["lat"] - self.lat0) * R)

    def _find_arms(self):
        crossings = []
        for w in self.ways:
            hw = w["tags"].get("highway", "")
            if hw.endswith("_link") or min(w["dists"]) > 40:
                continue
            pts, ds = w["pts"], w["dists"]
            for i in range(len(pts) - 1):
                da, db = ds[i], ds[i + 1]
                if (da - ARM_RADIUS_M) * (db - ARM_RADIUS_M) < 0:
                    f = (ARM_RADIUS_M - da) / (db - da)
                    p = (pts[i][0] + f * (pts[i + 1][0] - pts[i][0]), pts[i][1] + f * (pts[i + 1][1] - pts[i][1]))
                    oneway = w["tags"].get("oneway") in ("yes", "true", "1")
                    crossings.append({"angle": math.degrees(math.atan2(p[1], p[0])) % 360.0, "way": w,
                                      "dir": ("out" if db > da else "in") if oneway else "both"})
        arms = []
        for c in sorted(crossings, key=lambda c: c["angle"]):
            for a in arms:
                if angdiff(a["angle"], c["angle"]) < 30:
                    a["crossings"].append(c)
                    xs = sum(math.cos(math.radians(x["angle"])) for x in a["crossings"])
                    ys = sum(math.sin(math.radians(x["angle"])) for x in a["crossings"])
                    a["angle"] = math.degrees(math.atan2(ys, xs)) % 360.0
                    break
            else:
                arms.append({"angle": c["angle"], "crossings": [c]})
        out = []
        for a in arms:
            ways = {c["way"]["id"]: c["way"] for c in a["crossings"]}
            tags = [w["tags"] for w in ways.values()]
            hw = max((t.get("highway", "residential") for t in tags), key=lambda h: CLASS_RANK.get(h, 0))
            dirs = {c["dir"] for c in a["crossings"]}
            inbound = [c["way"]["tags"] for c in a["crossings"] if c["dir"] in ("in", "both")]
            lanes_in = None
            for t in inbound:
                if "lanes:forward" in t or "lanes:backward" in t:
                    lanes_in = lanes_in or _int(t.get("lanes:forward") or t.get("lanes:backward"))
                elif t.get("lanes"):
                    n = _int(t["lanes"])
                    if n:
                        lanes_in = lanes_in or (n if t.get("oneway") in ("yes", "true", "1") else max(1, n // 2))
            speed = next((_int(t.get("maxspeed")) for t in tags if _int(t.get("maxspeed"))), None)
            out.append({
                "bearing_deg": round(a["angle"], 1),
                "compass": compass_label(a["angle"]),
                "highway": hw,
                "name": next((t["name"] for t in tags if t.get("name")), None),
                "way_ids": sorted(ways.keys()),
                "dual_carriageway": "in" in dirs and "out" in dirs,
                "lanes_inbound_tagged": lanes_in,
                "width_tagged_m": next((_float(t.get("width")) for t in tags if _float(t.get("width"))), None),
                "maxspeed_kmh": speed,
                "speed_kmh": speed or CLASS_DEFAULT_SPEED.get(hw.replace("_link", ""), 40),
            })
        return out

    def _find_slip_roads(self):
        slips = []
        for w in self.ways:
            t = w["tags"]
            hw = t.get("highway", "")
            oneway = t.get("oneway") in ("yes", "true", "1")
            ds = w["dists"]
            if not oneway or w["length"] > 120 or min(ds) < 6 or ds[0] > 80 or ds[-1] > 80:
                continue
            if not (hw.endswith("_link") or w["length"] < 80):
                continue
            a0 = math.degrees(math.atan2(w["pts"][0][1], w["pts"][0][0])) % 360.0
            a1 = math.degrees(math.atan2(w["pts"][-1][1], w["pts"][-1][0])) % 360.0
            slips.append({"way_id": w["id"], "highway": hw, "length_m": round(w["length"], 1),
                          "start_angle": a0, "end_angle": a1})
        return slips


def _int(v):
    try:
        return int(str(v).split(";")[0].split()[0])
    except Exception:
        return None


def _float(v):
    try:
        return float(str(v).replace("m", "").strip())
    except Exception:
        return None


def turn_is_left(arm_in_deg, arm_out_deg):
    """Arms are outward bearings (math degrees). Left turn = counter-clockwise heading change."""
    h_in = (arm_in_deg + 180.0) % 360.0
    d = (arm_out_deg - h_in + 540.0) % 360.0 - 180.0
    return d > 30.0


def enrich(jinfo_path, out_path, refresh=False, verbose=True):
    with open(jinfo_path, "r", encoding="utf-8") as f:
        jinfo = json.load(f)
    junctions = jinfo.get("junctions", {})
    conns = jinfo.get("connections", [])

    # expected bearing of internal arms = direction to the connected junction
    R = 6371000.0
    def bearing(a, b):
        ja, jb = junctions[a], junctions[b]
        x = math.radians(jb["longitude"] - ja["longitude"]) * R * math.cos(math.radians(ja["latitude"]))
        y = math.radians(jb["latitude"] - ja["latitude"]) * R
        return math.degrees(math.atan2(y, x)) % 360.0, math.hypot(x, y)

    expected = {}
    dq_global = []
    for c in conns:
        a, b = c.get("from"), c.get("to")
        if a in junctions and b in junctions:
            ang, straight = bearing(a, b)
            road = float(c.get("distance_m") or straight)
            if road > 1.25 * straight:
                # curved/indirect road: the straight line says nothing about the arm direction
                dq_global.append(f"Connection {a} -> {b}: road distance {road:.0f} m vs straight line {straight:.0f} m "
                                 f"(curved road or wrong distance) - direction taken from approach labels / OSM")
                continue
            expected.setdefault((a, c.get("from_stage")), (ang, b))
            expected.setdefault((b, c.get("to_stage")), ((ang + 180) % 360, a))

    report = {}
    for name, j in junctions.items():
        osm, src = fetch_junction(name, j["latitude"], j["longitude"], refresh)
        jo = JunctionOSM(name, j["latitude"], j["longitude"], osm)
        stages = list(j.get("stages", {}).keys())
        dq = []

        # assign OSM arms to stages (minimise weighted bearing error)
        want = {}
        for s in stages:
            if (name, s) in expected:
                want[s] = (expected[(name, s)][0], 3.0)
            else:
                cmp_ = COMPASS.get(j["stages"][s].get("approach_direction"))
                want[s] = (cmp_ if cmp_ is not None else 0.0, 1.0 if cmp_ is not None else 0.0)
        arms = jo.arms
        best, best_cost = {}, None
        if arms:
            k = min(len(arms), len(stages))
            for arm_perm in itertools.permutations(range(len(arms)), k):
                for st_perm in itertools.combinations(stages, k):
                    cost = sum(angdiff(arms[ai]["bearing_deg"], want[s][0]) * want[s][1] for ai, s in zip(arm_perm, st_perm))
                    if best_cost is None or cost < best_cost:
                        best_cost, best = cost, {s: arms[ai] for ai, s in zip(arm_perm, st_perm)}

        for s in stages:
            st = j["stages"][s]
            arm = best.get(s)
            if not arm:
                dq.append(f"{s}: no OSM road found in its direction")
                continue
            if angdiff(arm["bearing_deg"], want[s][0]) > 50 and want[s][1] > 0:
                dq.append(f"{s}: OSM arm bearing {arm['compass']} differs from expected "
                          f"{'direction to ' + expected[(name, s)][1] if (name, s) in expected else st.get('approach_direction')}")
            lbl = COMPASS.get(st.get("approach_direction"))
            if lbl is not None and angdiff(arm["bearing_deg"], lbl) > 60:
                dq.append(f"{s}: approach_direction '{st.get('approach_direction')}' but the road ({st.get('road_name')}) "
                          f"actually leaves the junction towards the {arm['compass']} (OSM)")
            if arm["dual_carriageway"] and not st.get("has_median"):
                dq.append(f"{s}: OSM shows a dual carriageway (separate one-way roads) but has_median=false")
            if arm["lanes_inbound_tagged"] and arm["lanes_inbound_tagged"] != st.get("inbound_lanes"):
                dq.append(f"{s}: inbound_lanes={st.get('inbound_lanes')} but OSM tags {arm['lanes_inbound_tagged']} lanes")
            if arm["width_tagged_m"] and abs(arm["width_tagged_m"] - float(st.get("curb_to_curb_width_m") or 0)) > 3:
                dq.append(f"{s}: width {st.get('curb_to_curb_width_m')} m vs OSM width {arm['width_tagged_m']} m")
            st["osm"] = dict(arm)

        # free-left slip roads: an explicit free_left in junction_info.json (survey / imagery) is authoritative,
        # OSM slip roads only fill stages that do not say anything and are cross-checked otherwise
        arm_of = {id(a): s for s, a in best.items()}
        for sl in jo.slips:
            a_in = min(arms, key=lambda a: angdiff(a["bearing_deg"], sl["start_angle"]))
            a_out = min(arms, key=lambda a: angdiff(a["bearing_deg"], sl["end_angle"]))
            if a_in is a_out or not turn_is_left(a_in["bearing_deg"], a_out["bearing_deg"]):
                continue
            s_in, s_out = arm_of.get(id(a_in)), arm_of.get(id(a_out))
            if s_in and s_out:
                st = j["stages"][s_in]
                if "free_left" not in st:
                    st["free_left"] = True
                    st["free_left_to_stage"] = s_out
                    st["free_left_source"] = f"OSM way {sl['way_id']} ({sl['highway']}, {sl['length_m']} m)"
                elif not st["free_left"] or st.get("free_left_to_stage") != s_out:
                    dq.append(f"{s_in}: OSM maps a free-left slip road to {s_out} (way {sl['way_id']}) but "
                              f"junction_info.json says free_left={st['free_left']} -> {st.get('free_left_to_stage')}")
        for s in stages:
            j["stages"][s].setdefault("free_left", False)
        if jo.signals == 0:
            dq.append("no traffic_signals node tagged in OSM (signal control taken from ATCS data)")
        j["osm_source"] = src
        j["data_quality"] = dq
        report[name] = {"arms": len(arms), "free_left": [s for s in stages if j["stages"][s].get("free_left")], "issues": dq}

    jinfo["osm_meta"] = {"source": "OpenStreetMap contributors (ODbL) via Overpass API",
                         "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                         "note": "junction_info.json values stay authoritative for widths/lanes; OSM supplies arm bearings, "
                                 "free-left slip lanes, road class/speeds and data-quality checks."}
    jinfo["data_quality_global"] = dq_global
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(jinfo, f, indent=2)

    if verbose:
        print("=" * 90)
        print(" OSM JUNCTION ENRICHMENT")
        print("=" * 90)
        for name, j in junctions.items():
            print(f" {name}  (OSM: {j['osm_source']})")
            for s, st in j["stages"].items():
                o = st.get("osm", {})
                fl = f"  FREE LEFT -> {st['free_left_to_stage']}" if st.get("free_left") else ""
                print(f"   {s} {st.get('approach_direction', ''):6s} {st.get('road_name', '')[:28]:28s} "
                      f"lanes {st.get('inbound_lanes')} w {st.get('curb_to_curb_width_m')} m | OSM {o.get('compass', '-'):10s} "
                      f"{o.get('highway', '-'):10s} {'dual' if o.get('dual_carriageway') else 'single':6s} "
                      f"{o.get('speed_kmh', '-')} km/h{fl}")
            for issue in j["data_quality"]:
                print(f"   ! {issue}")
        for g in dq_global:
            print(f" ! {g}")
        print(f"\n[OK] {out_path}")
    return jinfo


def main():
    ap = argparse.ArgumentParser(description="Enrich junction_info.json with OpenStreetMap data")
    ap.add_argument("--junction-info", default=os.path.join(BASE_DIR, "junction_info.json"))
    ap.add_argument("--out", default=os.path.join(BASE_DIR, "junction_info_enriched.json"))
    ap.add_argument("--refresh", action="store_true", help="Re-download OSM data (ignore cache)")
    args = ap.parse_args()
    enrich(args.junction_info, args.out, args.refresh)


if __name__ == "__main__":
    main()
