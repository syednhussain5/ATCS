"""
vissim_network_editor.py
=============================================================================
Vissim-style "Network Editor" web UI for a simulation run (replaces the old
live map): a 3D view of the modelled network on the real map of Nagpur.

  * every link drawn lane by lane at its modelled width, with lane markings,
    stop lines (signal heads, coloured by the live signal state), zebra
    crossings, free-left slip lanes, junction areas
  * every vehicle and pedestrian of the Vissim vehicle record as a 3D model at
    its exact simulated position and heading (COORDFRONT / COORDREAR)
  * Network Objects panel, Quick View attributes, result lists (junctions,
    stages, corridors with directions and legs, pedestrians) like PTV Vissim
  * background: plain (Vissim look), street map or satellite imagery

Writes <model>/results/viewer_data.json (data of the 3D viewer) and a
self-contained <model>/results/network_editor.html (data embedded).
Coordinates stay in the model's metric frame; the page converts them to
lat/lon with the model's georeference (the same transform the builder used).
=============================================================================
"""

import os
import glob
import json
import math
from collections import defaultdict
from datetime import datetime, timezone, timedelta

import osm_geometry as og

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(BASE_DIR, "sim_ui", "network_editor.html")
IST = timezone(timedelta(hours=5, minutes=30))
VEH_CLASS = {100: "car", 190: "car", 200: "truck", 300: "bus", 610: "two_wheeler", 620: "two_wheeler",
             700: "two_wheeler", 710: "auto", 510: "ped", 520: "ped"}


def _r1(v):
    return round(float(v), 1)


def _poly(pts):
    return [[_r1(x), _r1(y)] for x, y in pts]


def _ring(left, right):
    ring = list(left) + list(reversed(right))
    return _poly(ring + [ring[0]])


def _rect(c, h, length, width):
    """Rectangle centred on c, long side along unit vector h."""
    n = (-h[1], h[0])
    hl, hw = length / 2.0, width / 2.0
    pts = [(c[0] + h[0] * dl + n[0] * dw, c[1] + h[1] * dl + n[1] * dw)
           for dl, dw in ((-hl, -hw), (hl, -hw), (hl, hw), (-hl, hw), (-hl, -hw))]
    return _poly(pts)


def _lane_offset(n, w, lane):
    """Left offset (m) of the centre of Vissim lane `lane` (1 = rightmost) from the link centreline."""
    return (lane - (n + 1) / 2.0) * w


def build_geometry(m):
    links = {int(k): v for k, v in m["links"].items()}
    lanes, marks, conns, zebras, stops, roads = [], [], [], [], [], []
    for no, lk in links.items():
        kind = lk.get("kind")
        pts = [tuple(p) for p in (lk.get("pts") or [])]
        if len(pts) < 2 or kind in ("visual",):
            continue
        if kind == "crosswalk":
            continue
        n = int(lk.get("lanes") or 1)
        w = float(lk.get("lane_width") or 3.2)
        if kind == "connector":
            src = links.get(int(lk.get("from_link", 0))) or {}
            w = float(src.get("lane_width") or 3.2)
            width = n * w
            fl = "FREE LEFT" in (lk.get("name") or "")
            conns.append({"id": no, "n": lk.get("name", ""), "fl": fl,
                          "r": _ring(og.offset(pts, width / 2.0), og.offset(pts, -width / 2.0))})
            continue
        roads.append({"id": no, "p": _poly(pts)})       # centreline: keeps roads visible when zoomed out
        for lane in range(1, n + 1):
            c = _lane_offset(n, w, lane)
            lanes.append({"id": no, "ln": lane, "k": kind, "n": lk.get("name", ""),
                          "r": _ring(og.offset(pts, c + w / 2.0), og.offset(pts, c - w / 2.0))})
        for lane in range(1, n):
            marks.append({"k": "dash", "p": _poly(og.offset(pts, _lane_offset(n, w, lane) + w / 2.0))})
        for side in (1.0, -1.0):
            marks.append({"k": "edge", "p": _poly(og.offset(pts, side * n * w / 2.0))})

    # stop lines = signal heads (one bar per lane), coloured by the signal group state
    for arm, d in m["detectors"].items():
        j, s = arm.split("|")
        lk = links.get(int(d["link"]))
        sig = (m.get("signals") or {}).get(j)
        if not lk or not sig:
            continue
        n, w = int(lk["lanes"]), float(lk["lane_width"])
        sl = max(0.5, float(d.get("stop_pos", lk["length"])) - 0.5)
        p, h = og.point_at([tuple(q) for q in lk["pts"]], sl)
        nrm = (-h[1], h[0])
        for lane in range(1, n + 1):
            off = _lane_offset(n, w, lane)
            c = (p[0] + nrm[0] * off, p[1] + nrm[1] * off)
            stops.append({"j": j, "s": s, "ln": lane, "sg": f"{sig['sc']}-{int(s[1:])}", "link": lk["no"],
                          "r": _rect(c, h, 0.7, w - 0.15)})

    # zebra crossings: stripes across the arm between the two walking directions; pedestrian signal bars at the kerbs
    ped = m.get("pedestrians") or {}
    for key, cx in (ped.get("crossings") or {}).items():
        j, s = key.split("|")
        cw = [links[int(no)] for no in cx.get("links", []) if int(no) in links]
        if not cw:
            continue
        a0, a1 = tuple(cw[0]["pts"][0]), tuple(cw[0]["pts"][-1])
        if len(cw) > 1:
            b0, b1 = tuple(cw[1]["pts"][-1]), tuple(cw[1]["pts"][0])
            a0 = ((a0[0] + b0[0]) / 2.0, (a0[1] + b0[1]) / 2.0)
            a1 = ((a1[0] + b1[0]) / 2.0, (a1[1] + b1[1]) / 2.0)
        L = math.dist(a0, a1) or 1.0
        v = ((a1[0] - a0[0]) / L, (a1[1] - a0[1]) / L)
        across = (-v[1], v[0])
        zw = float((ped.get("config") or {}).get("zebra_width_m", 3.0))
        k = 1.0
        while k < L - 1.0:
            c = (a0[0] + v[0] * k, a0[1] + v[1] * k)
            zebras.append({"j": j, "s": s, "r": _rect(c, across, zw, 0.5)})
            k += 1.0
        sc = (m.get("signals") or {}).get(j, {}).get("sc")
        for end in (a0, a1):
            stops.append({"j": j, "s": s, "ped": True, "sg": f"{sc}-{cx.get('signal_group')}", "link": None,
                          "r": _rect(end, v, 0.4, zw * 0.8)})
    return lanes, marks, conns, zebras, stops, roads


def build_objects(m):
    """Network objects that are points or short sections (detectors, queue counters, inputs, routing decisions,
    travel time sections)."""
    links = {int(k): v for k, v in m["links"].items()}

    def at(link_no, pos, lane=None):
        lk = links.get(int(link_no))
        if not lk:
            return None
        p, h = og.point_at([tuple(q) for q in lk["pts"]], min(float(pos), lk["length"]))
        if lane:
            off = _lane_offset(int(lk["lanes"]), float(lk["lane_width"]), lane)
            p = (p[0] - h[1] * off, p[1] + h[0] * off)
        return [_r1(p[0]), _r1(p[1]), round(math.degrees(math.atan2(h[1], h[0])), 1)]

    objs = defaultdict(list)
    for arm, d in m["detectors"].items():
        lk = links.get(int(d["link"]))
        if not lk:
            continue
        for kind, key, pos in (("stopline", "stopline", d.get("stop_pos")), ("arrival", "arrival", d.get("arrival_pos")),
                               ("entry", "entry", d.get("entry_pos"))):
            for i, no in enumerate(d.get(key) or []):
                if no == d.get("free_left_dcp") or pos is None:
                    continue
                objs["dcp"].append({"no": no, "kind": kind, "arm": arm, "lane": i + 1, "p": at(d["link"], pos, i + 1),
                                    "name": f"{arm.replace('|', ' ')} L{i + 1} {kind}"})
        objs["queue"].append({"no": d["link"], "arm": arm, "p": at(d["link"], d.get("stop_pos", 0)),
                              "name": f"{arm.replace('|', ' ')} queue counter"})
        objs["route"].append({"no": d["link"], "arm": arm, "p": at(d["link"], min(4.0, lk["length"] * 0.1)),
                              "name": f"{arm.replace('|', ' ')} routing decision",
                              "shares": ((m.get("demand") or {}).get("turning_ratios") or {}).get(arm)})
    for inp in (m.get("demand") or {}).get("inputs", []):
        lk = links.get(int(inp["link"]))
        if lk and not any(o["no"] == inp["link"] for o in objs["input"]):
            objs["input"].append({"no": inp["link"], "p": at(inp["link"], 0.5), "name": lk.get("name", ""),
                                  "kind": inp.get("kind"), "arm": "|".join(inp.get("arm") or [])})
    for no, v in (m.get("corridor_travel_times") or {}).items():
        objs["tt"].append({"no": no, "name": f"{v['from_junction']} -> {v['to_junction']}",
                           "a": at(v["link"], v.get("start_pos") or 1.0), "len": v.get("model_distance_m")})
    return objs


def free_left_slips(m, kpis=None):
    """Every free-left slip lane of the model: where it is, which roads it joins, and what the vehicles did on it."""
    jd = m.get("junction_details") or {}
    out = []
    for key, mv in (m.get("movements") or {}).items():
        if not mv.get("free_left"):
            continue
        j, sa, sb = key.split("|")
        lk = (m.get("links") or {}).get(str(mv["connector"]))
        if not lk or not lk.get("pts"):
            continue
        pts = [tuple(p) for p in lk["pts"]]
        mid, h = og.point_at(pts, og.plen(pts) / 2.0)
        st = (jd.get(j, {}).get("stages") or {})
        k = ((((kpis or {}).get("junctions") or {}).get(j) or {}).get("stages") or {}).get(sa, {}).get("free_left_detail") or {}
        out.append({"id": int(mv["connector"]), "j": j, "code": jd.get(j, {}).get("junction_code"), "from": sa, "to": sb,
                    "from_road": (st.get(sa) or {}).get("road_name"), "to_road": (st.get(sb) or {}).get("road_name"),
                    "type": (st.get(sa) or {}).get("free_left_type"), "source": (st.get(sa) or {}).get("free_left_source"),
                    "p": [_r1(mid[0]), _r1(mid[1])], "hdg": round(math.degrees(math.atan2(h[1], h[0])), 1),
                    "line": _poly(pts),
                    "k": {x: k.get(x) for x in ("vehicles", "veh_h", "share_pct", "turning_share_used_pct",
                                                 "avg_travel_time_s", "avg_delay_s")}})
    return out


def build_tracks(model_dir, m):
    """Per vehicle: class, first second, length, one (x, y, heading) sample per simulation second, and the time it
    spent on a free-left slip lane (fl = [first s, last s, slip connector no])."""
    fzp = sorted(glob.glob(os.path.join(model_dir, "*.fzp")), key=os.path.getmtime)
    tracks = {}
    fl_links = {int(mv["connector"]) for mv in (m.get("movements") or {}).values() if mv.get("free_left")}
    fl_use = {}
    if not fzp:
        return [], []
    cols = None
    with open(fzp[-1], "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            if line.startswith("$VEHICLE:"):
                cols = [c.strip().upper() for c in line.split(":", 1)[1].split(";")]
                idx = {c: i for i, c in enumerate(cols)}
                continue
            if cols is None or not line[:1].strip() or not line.strip()[:1].isdigit():
                continue
            p = line.rstrip("\n").split(";")
            try:
                t = float(p[idx["SIMSEC"]])
                vid = p[idx["NO"]].strip()
                vtype = int(float(p[idx["VEHTYPE"]]))
                if "COORDFRONT" in idx:
                    fx, fy = (float(x) for x in p[idx["COORDFRONT"]].split()[:2])
                    rx, ry = (float(x) for x in p[idx["COORDREAR"]].split()[:2])
                else:
                    continue
            except (KeyError, ValueError, IndexError):
                continue
            sec = int(round(t))
            if fl_links:
                try:
                    link = int(float(p[idx["LANE\\LINK\\NO"]]))
                except (KeyError, ValueError):
                    link = None
                if link in fl_links:
                    u = fl_use.setdefault(vid, [t, t, link])
                    u[1] = t
            cx, cy = (fx + rx) / 2.0, (fy + ry) / 2.0
            hdg = math.degrees(math.atan2(fy - ry, fx - rx))
            tr = tracks.get(vid)
            if tr is None:
                tr = tracks[vid] = {"c": VEH_CLASS.get(vtype, "car"), "t": sec, "L": round(math.hypot(fx - rx, fy - ry), 1),
                                    "p": [], "vt": vtype}
            expected = tr["t"] + len(tr["p"]) // 3
            if sec < expected:
                continue
            while sec > expected:                 # gap: hold the last position
                tr["p"].extend(tr["p"][-3:])
                expected += 1
            tr["p"].extend([int(round(cx * 10)), int(round(cy * 10)), int(round(hdg))])
    vehs, peds = [], []
    for vid, tr in tracks.items():
        if not tr["p"]:
            continue
        rec = {"id": vid, "c": tr["c"], "t": tr["t"], "L": tr["L"] or 4.0, "vt": tr["vt"], "p": tr["p"]}
        if vid in fl_use:
            u = fl_use[vid]
            rec["fl"] = [round(u[0], 1), round(u[1], 1), u[2]]
        (peds if tr["c"] == "ped" else vehs).append(rec)
    return vehs, peds


def build_signals(model_dir):
    lsa = sorted(glob.glob(os.path.join(model_dir, "*.lsa")), key=os.path.getmtime)
    states = defaultdict(list)
    if not lsa:
        return states
    with open(lsa[-1], "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            p = [x.strip() for x in line.split(";")]
            if len(p) < 5:
                continue
            try:
                t, sc, sg = float(p[0]), int(float(p[2])), int(float(p[3]))
            except ValueError:
                continue
            st = p[4].lower().replace(" ", "")
            st = "g" if st.startswith("green") else "a" if st == "amber" else "ra" if "amber" in st else "r"
            states[f"{sc}-{sg}"].append([round(t, 1), st])
    return states


_CONTEXT_CACHE = {}


def network_context(cfg=None):
    """The original Nagpur junctions and the configured corridors for the map view, independent of any run:
    every junction of junction_info.json (position, stages, widths, free left, crossings) and every corridor
    with its route along the real OpenStreetMap roads (lat/lon)."""
    if "ctx" in _CONTEXT_CACHE:
        return _CONTEXT_CACHE["ctx"]
    cfg = cfg or json.load(open(os.path.join(BASE_DIR, "vissim_config.json"), encoding="utf-8"))
    ji_path = os.path.join(BASE_DIR, cfg.get("junction_info", "junction_info.json"))
    enriched = os.path.splitext(ji_path)[0] + "_enriched.json"
    src = enriched if os.path.exists(enriched) and os.path.getmtime(enriched) >= os.path.getmtime(ji_path) else ji_path
    with open(src, "r", encoding="utf-8") as f:
        ji = json.load(f)
    js = ji.get("junctions") or {}
    junctions = []
    for name, j in js.items():
        stages = []
        for s, st in (j.get("stages") or {}).items():
            stages.append({"s": s, "road": st.get("road_name"), "dir": (st.get("osm") or {}).get("compass") or st.get("approach_direction"),
                           "to": st.get("destination_junction"), "lanes": st.get("inbound_lanes"),
                           "width": st.get("curb_to_curb_width_m"), "flare": st.get("stopline_flare_width_m"),
                           "median": st.get("has_median"), "fl": st.get("free_left"), "fl_to": st.get("free_left_to_stage"),
                           "fl_src": st.get("free_left_source"), "fl_type": st.get("free_left_type")})
        junctions.append({"name": name, "code": j.get("junction_code"), "lat": j.get("latitude"), "lon": j.get("longitude"),
                          "stages": stages})
    corridors = []
    osm = None
    if js:
        lat0 = sum(j["latitude"] for j in js.values()) / len(js)
        lon0 = sum(j["longitude"] for j in js.values()) / len(js)
        try:
            osm = og.OsmRoads(lat0, lon0)
        except Exception:
            osm = None
    for cid, spec in (cfg.get("corridors") or {}).items():
        names = list(spec.get("junctions") if isinstance(spec, dict) else spec)
        if not all(n in js for n in names):
            continue
        path = []
        for A, B in zip(names, names[1:]):
            a = (js[A]["latitude"], js[A]["longitude"])
            b = (js[B]["latitude"], js[B]["longitude"])
            seg = None
            if osm:
                pa, pb = osm.junction_centre(osm.project(*a)), osm.junction_centre(osm.project(*b))
                p = osm.road_between(pa, pb)
                if p:
                    seg = [[round(osm.lon0 + x / osm.kx, 6), round(osm.lat0 + y / osm.ky, 6)] for x, y in p]
            seg = seg or [[a[1], a[0]], [b[1], b[0]]]
            path.extend(seg if not path else seg[1:])
        corridors.append({"id": cid, "name": spec.get("name") if isinstance(spec, dict) else cid, "junctions": names,
                          "path": path})
    ctx = {"junctions": junctions, "corridors": corridors,
           "source": os.path.basename(src)}
    _CONTEXT_CACHE["ctx"] = ctx
    return ctx


def build_data(model_dir, kpis=None, clean=None):
    with open(os.path.join(model_dir, "model_manifest.json"), "r", encoding="utf-8") as f:
        m = json.load(f)
    res = os.path.join(model_dir, "results")
    if clean is None and os.path.exists(os.path.join(res, "simulation_results.json")):
        with open(os.path.join(res, "simulation_results.json"), "r", encoding="utf-8") as f:
            clean = json.load(f)
    if kpis is None and os.path.exists(os.path.join(res, "vissim_kpis.json")):
        with open(os.path.join(res, "vissim_kpis.json"), "r", encoding="utf-8") as f:
            kpis = json.load(f)
    tb = m["time_base"]
    lanes, marks, conns, zebras, stops, roads = build_geometry(m)
    vehs, peds = build_tracks(model_dir, m)
    jd = m.get("junction_details") or {}
    junctions = []
    for j, sig in m["signals"].items():
        d = jd.get(j, {})
        jk = ((kpis or {}).get("junctions") or {}).get(j, {})
        stages = []
        for s, st in (d.get("stages") or {}).items():
            sk = (jk.get("stages") or {}).get(s, {})
            stages.append({"s": s, "sg": f"{sig['sc']}-{int(s[1:])}", "road": st.get("road_name"),
                           "dir": st.get("osm_direction") or st.get("approach_direction"), "lanes": st.get("inbound_lanes"),
                           "width": st.get("curb_to_curb_width_m"), "w_app": st.get("approach_width_m"),
                           "median": st.get("has_median"), "fl": st.get("free_left"), "fl_to": st.get("free_left_to_stage"),
                           "fl_src": st.get("free_left_source"), "fl_type": st.get("free_left_type"),
                           "sat": sk.get("saturation_flow_pcu_h") or st.get("saturation_flow_pcu_h"),
                           "k": {x: sk.get(x) for x in ("demand_vph", "demand_pcu_h", "capacity_pcu_h", "vc_ratio",
                                                         "avg_control_delay_s", "los", "avg_queue_m", "max_queue_m",
                                                         "stops_per_vehicle", "green_s", "cycle_s", "cycle_failures",
                                                         "cycles_evaluated", "arrivals_on_green_pct", "green_utilization_pct",
                                                         "observed_arrivals_vph")}})
        junctions.append({"name": j, "code": d.get("junction_code"), "lat": d.get("latitude"), "lon": d.get("longitude"),
                          "sc": sig["sc"], "stages": stages,
                          "k": {x: jk.get(x) for x in ("avg_control_delay_s", "los", "critical_vc_ratio", "throughput_vph",
                                                        "demand_vph", "stops_per_vehicle", "max_queue_m", "cycle_length_s")},
                          "win": (tb.get("junction_eval_windows_s") or {}).get(j), "t0": (tb.get("per_junction_t0_ms") or {}).get(j)})
    sc = m.get("scenario") or {}
    geo = m["geo"]
    data = {
        "meta": {"title": sc.get("scenario_name") or "Vissim simulation", "run": os.path.basename(os.path.abspath(model_dir)),
                 "network": (m.get("run") or {}).get("network"), "corridor": sc.get("corridor_id"),
                 "signal_mode": m.get("signal_mode"), "demand_mode": tb.get("demand_mode"),
                 "warm": tb["warmup_s"], "end": tb.get("eval_end_s"), "simEnd": tb["sim_period_s"], "t0": tb.get("t0_epoch_ms"),
                 "geo": {"lat0": geo["lat0"], "lon0": geo["lon0"], "rot": geo.get("rotation_deg", 0.0),
                         "R": geo.get("earth_radius_m", 6371000.0)},
                 "extent": m.get("extent_m"), "generated": datetime.now(tz=IST).strftime("%d %b %Y %H:%M"),
                 "notes": m.get("notes", [])},
        "lanes": lanes, "marks": marks, "conns": conns, "zebras": zebras, "stops": stops, "roads": roads,
        "objects": build_objects(m), "signals": build_signals(model_dir),
        "vehicles": vehs, "peds": peds if m.get("pedestrians") else [], "junctions": junctions,
        "slips": free_left_slips(m, kpis),
        "pedestrians_simulated": bool(m.get("pedestrians")),
        "context": network_context(),
        "results": clean,
        "files": {"report": "report.html", "json": "simulation_results.json", "kpis": "vissim_kpis.json",
                  "inpx": os.path.basename(m.get("inpx", ""))},
    }
    return data


def build(model_dir, kpis=None, clean=None):
    data = build_data(model_dir, kpis, clean)
    res = os.path.join(model_dir, "results")
    os.makedirs(res, exist_ok=True)
    payload = json.dumps(data, separators=(",", ":"))
    with open(os.path.join(res, "viewer_data.json"), "w", encoding="utf-8") as f:
        f.write(payload)
    with open(TEMPLATE, "r", encoding="utf-8") as f:
        html = f.read()
    html = html.replace("<!--EMBEDDED_DATA-->", "<script>window.SIM = " + payload.replace("</", "<\\/") + ";</script>")
    path = os.path.join(res, "network_editor.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


def portable_html(model_dir, request_id=None, embed=("report.html",), ids=None):
    """network_editor.html of a run as one page for another system (sent over RabbitMQ by vissim_queue_worker.py):
    the run data is already inside; this adds the report and switches the page to viewer-only (no Vissim controls).
    ids: ATCS ids of the run kept in the page (window.SIM_EMBED), e.g. simulation_id, simulation_ids, run_id."""
    res = os.path.join(model_dir, "results")
    with open(os.path.join(res, "network_editor.html"), "r", encoding="utf-8") as f:
        html = f.read()
    files = {}
    for name in embed:
        p = os.path.join(res, name)
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                files[name] = {"type": "text/html" if name.endswith(".html") else "application/json", "text": f.read()}
    extra = json.dumps({"remote": True, "request_id": request_id, **(ids or {}), "files": files}, separators=(",", ":"))
    # "<" escaped so embedded HTML can never end or restart this script element
    tag = "<script>window.SIM_EMBED = " + extra.replace("<", "\\u003c") + ";</script>"
    if "<!--EMBEDDED_EXTRA-->" in html:
        return html.replace("<!--EMBEDDED_EXTRA-->", tag, 1)
    return html.replace('<script>\n"use strict";', tag + '\n<script>\n"use strict";', 1)


if __name__ == "__main__":
    import sys
    print(build(sys.argv[1]))
