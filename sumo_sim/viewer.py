"""
sumo_sim.viewer - writes the self-contained replay page (viewer.html) of a SUMO run.

The page draws the simulated road model (lanes, markings, stop lines, zebras), every vehicle (by class, second
by second from the SUMO trajectories), the signal heads with their live state, the back of queue of every
approach, and the junction / stage / corridor KPIs, on top of a map: Google Maps (satellite / hybrid / road) when
an API key is configured, otherwise Esri World Imagery or Carto basemaps through Leaflet.
"""

import os
import json
import math

import osm_geometry as G
from .common import PKG_DIR

TEMPLATE = os.path.join(PKG_DIR, "viewer_template.html")


def _r(pts, nd=1):
    return [[round(x, nd), round(y, nd)] for x, y in pts]


def geometry(net):
    lanes, seps, centre, internal = [], [], [], []
    by_edge = {}
    for l in net.lanes.values():
        by_edge.setdefault(l["edge"], []).append(l)
    edge_kind = {e: d["kind"] for e, d in net.edges.items()}
    for e, ls in by_edge.items():
        ls.sort(key=lambda l: l["index"])
        for l in ls:
            lanes.append({"s": _r(l["shape"]), "w": round(l["width"], 2)})
        for a in ls[:-1]:
            seps.append(_r(G.offset(a["shape"], -a["width"] / 2.0)))
        # centre line on the median side of the innermost lane, only where the road is two-way
        if edge_kind.get(e) in ("internal", "external_in", "external_out"):
            last = ls[-1]
            centre.append(_r(G.offset(last["shape"], -last["width"] / 2.0)))
    for l in net.internal_lanes:
        if len(l["shape"]) >= 2:
            internal.append({"s": _r(l["shape"]), "w": round(l["width"], 2)})
    junctions = [{"id": k, "p": _r(v)} for k, v in net.junction_shapes.items() if len(v) >= 3]
    return {"lanes": lanes, "internal": internal, "separators": seps, "centre": centre, "junctions": junctions}


def arms(net):
    out = {}
    for (n, s), a in net.arms.items():
        ends = net.stopline(n, s)
        if not ends:
            continue
        # approach centre line from the start of the approach road to the stop line (for the queue strip)
        pts = []
        for e in a["in_edges"]:
            ls = sorted((l for l in net.lanes.values() if l["edge"] == e), key=lambda l: l["index"])
            if not ls:
                continue
            k = len(ls)
            if k % 2 == 1:
                mid = ls[k // 2]["shape"]
            else:
                mid = G.offset(ls[k // 2 - 1]["shape"], -ls[k // 2 - 1]["width"] / 2.0)
            pts += mid
        st = net.info["junctions"][n]["stages"][s]
        ped = st.get("pedestrian_crossing") or {}
        out[f"{n}|{s}"] = {
            "junction": n, "stage": s, "road": a["road"], "direction": a["direction"], "kind": a["kind"],
            "lanes": a["lanes"], "free_left": a["free_left"],
            "stop": [[round(p[0], 2), round(p[1], 2), round(d[0], 4), round(d[1], 4), round(w, 2)] for p, d, w in ends],
            "path": _r(G.dedupe(pts) if pts else []),
            "width": round(sum(w for _, _, w in ends), 2),
            "zebra": bool(ped.get("marked_zebra")),
        }
    return out


def build(path, run, net, dem, rec, results, cfg, title=None):
    vcfg = cfg.get("viewer", {})
    key = vcfg.get("google_maps_api_key") or os.environ.get("GOOGLE_MAPS_API_KEY", "")
    every = int(vcfg.get("record_every_steps", 1))
    dsum = dem.summary()
    queue = {k: [[round(t, 1), q, c] for t, q, c in v] for k, v in rec.queue.items()}
    data = {
        "meta": {"title": title or "Nagpur ATCS - SUMO simulation", "run_id": run["run_id"], "created": run["created"],
                 "engine": run.get("engine", "Eclipse SUMO"), "mode": dem.mode, "T0_ms": dem.T0,
                 "measure": dem.measure, "end_s": rec.end_t, "windows": dsum["windows"],
                 "recorded_vehicles": sum(dem.recorded_counts().values())},
        "frame": net.frame.to_dict(),
        "junctions": net.junctions,
        "geometry": geometry(net),
        "arms": arms(net),
        "plans": dsum["plans"],
        "queue": queue,
        "traj": rec.trajectories(every),
        "vehicle_types": {k: {"length": v.get("length", 4.5), "width": v.get("width", 1.8)}
                          for k, v in cfg.get("vehicle_types", {}).items()},
        "results": results,
        "map": {"google_key": key, "default_basemap": vcfg.get("default_basemap", "satellite")},
    }
    with open(TEMPLATE, "r", encoding="utf-8") as f:
        html = f.read()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    html = html.replace("/*__SIM_DATA__*/null", blob)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path
