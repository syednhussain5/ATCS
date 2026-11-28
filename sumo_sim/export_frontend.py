"""
sumo_sim.export_frontend - the road model of the 5 Nagpur junctions as GeoJSON, for a front end to draw.

    python -m sumo_sim.export_frontend            # -> frontend_handoff/

Writes frontend_handoff/:
  junction_info.json      the project's junction / stage / connection data with the road model to draw merged in
                          ([lat, lon]); the front end can draw everything from this one file
  road_network.geojson    every lane, carriageway, road centre line, junction area, stop line, turn path and
                          free-left slip of the model SUMO simulates, in WGS84 lon/lat (EPSG:4326)
  README.md               what each feature type and property means

The geometry is the same one the SUMO runs and the replay viewer use (OSM road alignment + junction survey
widths / lanes, built by netconvert), so a front end drawn from it lines up with the simulation results
(junction names, stage ids S1..S4, road names).
"""

import os
import sys
import json
import shutil
import tempfile

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "sumo_sim"

import osm_geometry as G                                                     # noqa: E402
from .common import load_config, load_junction_info, base_path, BASE_DIR     # noqa: E402
from .network import Network                                                 # noqa: E402

KIND = {"internal": "link", "external_in": "external_inbound", "external_out": "external_outbound"}


def _ll(frame, pts):
    out = []
    for x, y in pts:
        lat, lon = frame.latlon(x, y)
        out.append([round(lon, 7), round(lat, 7)])
    return out


def _feature(geom_type, coords, props):
    return {"type": "Feature", "geometry": {"type": geom_type, "coordinates": coords}, "properties": props}


def _misrouted(net, max_diff=60.0):
    """Links whose OSM road leaves a junction in another direction than the stage's surveyed arm (the road found
    between the two junctions is not the one the stages name) - drawn as two outer arms instead."""
    import math
    from .common import angdiff
    bad = []
    for l in net.links:
        for n, s, pts in ((l["from"], l["from_stage"], net.edges[l["edges_ab"][0]]["shape"]),
                          (l["to"], l["to_stage"], net.edges[l["edges_ba"][0]]["shape"])):
            p = G.point_at(pts, min(40.0, G.plen(pts)))[0]
            h = math.degrees(math.atan2(p[1] - pts[0][1], p[0] - pts[0][0]))
            if angdiff(h, net.arms[(n, s)]["angle"]) > max_diff:
                bad.append({"from": l["from"], "from_stage": l["from_stage"], "to": l["to"], "to_stage": l["to_stage"],
                            "road_name": l["road"], "wrong_end": f"{n} {s}"})
                break
    return bad


def model(cfg=None):
    import copy
    cfg = copy.deepcopy(cfg or load_config())
    info = load_junction_info(cfg)
    net = Network(cfg, list(info["junctions"]))
    bad = _misrouted(net)
    if bad:
        cfg["network"]["excluded_connections"] = list(cfg["network"].get("excluded_connections", [])) +             [{"from": b["from"], "to": b["to"]} for b in bad]
        net = Network(cfg, list(info["junctions"]))
    net.misrouted = bad
    tmp = tempfile.mkdtemp(prefix="sumo_export_")
    try:
        net.write(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return info, net


def build(cfg=None, info=None, net=None):
    if net is None:
        info, net = model(cfg)
    fr = net.frame
    code_to_name = {j["code"]: n for n, j in net.junctions.items()}
    feats = []

    # junctions: centre point + paved area outline
    for n, j in net.junctions.items():
        src = info["junctions"][n]
        feats.append(_feature("Point", _ll(fr, [(j["x"], j["y"])])[0], {
            "feature": "junction", "junction": n, "junction_code": j["code"],
            "stages": {s: {"road_name": st.get("road_name"), "approach_direction": st.get("approach_direction"),
                           "inbound_lanes": st.get("inbound_lanes"), "free_left": bool(st.get("free_left"))}
                       for s, st in src["stages"].items()}}))
        shape = net.junction_shapes.get(j["code"])
        if shape and len(shape) >= 3:
            ring = _ll(fr, shape)
            if ring[0] != ring[-1]:
                ring.append(ring[0])
            feats.append(_feature("Polygon", [ring], {"feature": "junction_area", "junction": n,
                                                       "junction_code": j["code"]}))

    # which approach / exit each edge belongs to
    edge_role = {}
    for (n, s), a in net.arms.items():
        for e in a["in_edges"]:
            edge_role.setdefault(e, {})["to_junction"], edge_role[e]["to_stage"] = n, s
        for e in a["out_edges"]:
            edge_role.setdefault(e, {})["from_junction"], edge_role[e]["from_stage"] = n, s

    # lanes + one carriageway line per directed edge
    by_edge = {}
    for l in net.lanes.values():
        by_edge.setdefault(l["edge"], []).append(l)
    for eid, ls in by_edge.items():
        e = net.edges.get(eid)
        if not e:
            continue
        ls.sort(key=lambda l: l["index"])
        role = edge_role.get(eid, {})
        base = {"edge_id": eid, "road_name": e["name"], "kind": KIND.get(e["kind"], e["kind"]),
                "from_junction": role.get("from_junction") or code_to_name.get(e["from"]),
                "from_stage": role.get("from_stage"),
                "to_junction": role.get("to_junction") or code_to_name.get(e["to"]), "to_stage": role.get("to_stage"),
                "speed_kmh": round(e["speed"] * 3.6, 1)}
        for l in ls:
            feats.append(_feature("LineString", _ll(fr, l["shape"]), dict(base, feature="lane", lane_index=l["index"],
                                                                         lane_count=len(ls), width_m=round(l["width"], 2),
                                                                         length_m=round(l["length"], 1))))
        if len(ls) == 1:
            mid = ls[0]["shape"]
        elif len(ls) % 2 == 1:
            mid = ls[len(ls) // 2]["shape"]
        else:
            k = len(ls) // 2 - 1
            mid = G.offset(ls[k]["shape"], -ls[k]["width"] / 2.0)
        feats.append(_feature("LineString", _ll(fr, mid), dict(base, feature="carriageway", lane_count=len(ls),
                                                               width_m=round(sum(l["width"] for l in ls), 2),
                                                               length_m=round(ls[0]["length"], 1))))

    # road centre lines (both directions together), between junctions and on the outer arms
    done = set()
    for l in net.links:
        A, B = net.junctions[l["from"]], net.junctions[l["to"]]
        pts = net.edges[l["edges_ab"][0]]["shape"] + net.edges[l["edges_ab"][1]]["shape"][1:]
        feats.append(_feature("LineString", _ll(fr, pts), {
            "feature": "road_centreline", "road_name": l["road"], "kind": "link",
            "junction_a": l["from"], "stage_a": l["from_stage"], "junction_b": l["to"], "stage_b": l["to_stage"],
            "length_m": l["length_m"], "two_way": True}))
        done.add((l["from"], l["from_stage"]))
        done.add((l["to"], l["to_stage"]))
    for (n, s), a in net.arms.items():
        if (n, s) in done or a["kind"] != "external":
            continue
        pts = net.edges[a["out_edges"][0]]["shape"]
        feats.append(_feature("LineString", _ll(fr, pts), {
            "feature": "road_centreline", "road_name": a["road"], "kind": "external", "junction_a": n, "stage_a": s,
            "destination": a.get("destination"), "length_m": round(G.plen(pts), 1), "two_way": True}))

    # stop lines (also where the signal head of the stage stands)
    for (n, s), a in net.arms.items():
        ends = net.stopline(n, s)
        if not ends:
            continue
        pts = []
        for p, d, w in ends:
            nx, ny = -d[1], d[0]
            pts += [(p[0] + nx * w / 2, p[1] + ny * w / 2), (p[0] - nx * w / 2, p[1] - ny * w / 2)]
        p0, d0, _ = ends[0]
        nx, ny = -d0[1], d0[0]
        pts.sort(key=lambda q: (q[0] - p0[0]) * nx + (q[1] - p0[1]) * ny)
        seg = [pts[0], pts[-1]]
        st = info["junctions"][n]["stages"][s]
        ped = st.get("pedestrian_crossing") or {}
        feats.append(_feature("LineString", _ll(fr, seg), {
            "feature": "stop_line", "junction": n, "stage": s, "road_name": a["road"],
            "approach_direction": a["direction"], "lanes": a["lanes"],
            "width_m": round(sum(w for _, _, w in ends), 2), "free_left": a["free_left"],
            "pedestrian_crossing_m": ped.get("crossing_length_m"), "marked_zebra": ped.get("marked_zebra"),
            "signal_head": _ll(fr, [((seg[0][0] + seg[1][0]) / 2, (seg[0][1] + seg[1][1]) / 2)])[0]}))

    # turn paths inside the junctions (one per connection lane), with their movement
    via = {}
    for tl, links in net.tl_links.items():
        for idx, v in links.items():
            if v.get("via"):
                via[v["via"]] = dict(v, link_index=idx)
    for l in net.internal_lanes:
        if len(l["shape"]) < 2:
            continue
        v = via.get(l["id"])
        if not v:
            continue
        feats.append(_feature("LineString", _ll(fr, l["shape"]), {
            "feature": "turn", "junction": v["junction"], "from_stage": v["stage"], "to_stage": v["to_stage"],
            "turn": v["turn"], "free_left": v["free"], "from_lane": v["from_lane"], "width_m": round(l["width"], 2)}))

    # surveyed free-left slip roads (OSM geometry, given in junction_info.json)
    for n, j in info["junctions"].items():
        for s, st in j["stages"].items():
            path = st.get("free_left_path")
            if path and len(path) >= 2:
                feats.append(_feature("LineString", [[round(p[1], 7), round(p[0], 7)] for p in path], {
                    "feature": "free_left_slip", "junction": n, "from_stage": s, "to_stage": st.get("free_left_to_stage"),
                    "source": st.get("free_left_path_source")}))

    order = ["junction_area", "road_centreline", "carriageway", "lane", "free_left_slip", "turn", "stop_line", "junction"]
    feats.sort(key=lambda f: order.index(f["properties"]["feature"]))
    lons = [c[0] for f in feats for c in _coords(f["geometry"])]
    lats = [c[1] for f in feats for c in _coords(f["geometry"])]
    return {"type": "FeatureCollection", "name": "nagpur_atcs_road_network", "misrouted": getattr(net, "misrouted", []),
            "crs_note": "WGS84 longitude, latitude (EPSG:4326), GeoJSON order [lon, lat]",
            "bbox": [min(lons), min(lats), max(lons), max(lats)],
            "traffic_side": "left-hand (India)", "features": feats}


def _flip(pts):
    return [[c[1], c[0]] for c in pts]


def _join(parts):
    out = []
    for p in parts:
        out += p[1:] if out and p and out[-1] == p[0] else p
    return out


def junction_info_for_ui(info, gj):
    """junction_info.json with the drawable road model merged in (all coordinates [lat, lon])."""
    F = [f for f in gj["features"]]
    by = lambda k: [f for f in F if f["properties"]["feature"] == k]

    def lanes_of(match):
        groups = {}
        for f in by("lane"):
            p = f["properties"]
            if match(p):
                groups.setdefault(p["lane_index"], []).append((p["edge_id"], f))
        out = []
        for idx in sorted(groups):
            parts = sorted(groups[idx], key=lambda t: t[0])
            out.append({"index": idx, "width_m": parts[0][1]["properties"]["width_m"],
                        "path": _flip(_join([f["geometry"]["coordinates"] for _, f in parts]))})
        return out

    def centre_of(match):
        parts = sorted(((f["properties"]["edge_id"], f) for f in by("carriageway") if match(f["properties"])),
                       key=lambda t: t[0])
        return _flip(_join([f["geometry"]["coordinates"] for _, f in parts]))

    out = {
        "_about": "Nagpur ATCS junctions with the road model to draw them (same geometry the SUMO simulation uses). "
                  "All coordinates are [latitude, longitude] in WGS84. Traffic is left-hand: lane index 0 = kerb-side lane. "
                  "Draw order: road_centreline -> lanes (stroke width = width_m metres) -> junction area_polygon -> "
                  "free_left_path -> turns -> stop_line + signal_head -> junction label.",
        "coordinate_order": "[lat, lon]",
        "traffic_side": "left",
        "bbox": {"south": gj["bbox"][1], "west": gj["bbox"][0], "north": gj["bbox"][3], "east": gj["bbox"][2]},
        "junctions": {},
    }
    for n, j in info["junctions"].items():
        jp = next(f for f in by("junction") if f["properties"]["junction"] == n)
        area = next((f for f in by("junction_area") if f["properties"]["junction"] == n), None)
        J = {k: v for k, v in j.items() if k != "stages"}
        J["center"] = [jp["geometry"]["coordinates"][1], jp["geometry"]["coordinates"][0]]
        J["area_polygon"] = _flip(area["geometry"]["coordinates"][0]) if area else []
        J["stages"] = {}
        for s, st in j["stages"].items():
            S = dict(st)
            sl = next((f for f in by("stop_line") if f["properties"]["junction"] == n and f["properties"]["stage"] == s), None)
            into = lambda p, n=n, s=s: p.get("to_junction") == n and p.get("to_stage") == s
            away = lambda p, n=n, s=s: p.get("from_junction") == n and p.get("from_stage") == s
            S["stop_line"] = _flip(sl["geometry"]["coordinates"]) if sl else []
            S["signal_head"] = [sl["properties"]["signal_head"][1], sl["properties"]["signal_head"][0]] if sl else None
            S["approach"] = {"_note": "traffic driving INTO the junction on this arm, path ends at the stop line",
                             "centreline": centre_of(into), "lanes": lanes_of(into)}
            S["exit"] = {"_note": "traffic LEAVING the junction on this arm, path starts at the junction",
                         "centreline": centre_of(away), "lanes": lanes_of(away)}
            S["turns"] = [{"to_stage": f["properties"]["to_stage"], "turn": f["properties"]["turn"],
                           "free_left": f["properties"]["free_left"], "from_lane": f["properties"]["from_lane"],
                           "width_m": f["properties"]["width_m"], "path": _flip(f["geometry"]["coordinates"])}
                          for f in by("turn") if f["properties"]["junction"] == n and f["properties"]["from_stage"] == s]
            J["stages"][s] = S
        out["junctions"][n] = J
    out["roads"] = [dict({k: v for k, v in f["properties"].items() if k != "feature"},
                         centreline=_flip(f["geometry"]["coordinates"])) for f in by("road_centreline")]
    out["_roads_note"] = ("road centre lines: kind 'link' joins junction_a/stage_a to junction_b/stage_b; kind 'external' "
                          "is the outer arm of junction_a/stage_a (250 m drawn)")
    out["connections"] = info.get("connections", [])
    for b in getattr(gj, "get", lambda k, d=None: d)("misrouted", []) or []:
        out.setdefault("_route_not_drawn", []).append(
            f"{b['road_name']} ({b['from']} {b['from_stage']} <-> {b['to']} {b['to_stage']}): the map road between the two "
            f"junctions could not be traced from the stage directions, so both ends are drawn as outer arms along their "
            f"surveyed direction; the connection (distance, speed) is still listed in 'connections'")
    out["data_sources"] = info.get("data_sources", {})
    return out


def _coords(g):
    c = g["coordinates"]
    if g["type"] == "Point":
        return [c]
    if g["type"] == "LineString":
        return c
    return [p for ring in c for p in ring]


def main(out_dir="frontend_handoff"):
    cfg = load_config()
    out = base_path(out_dir)
    os.makedirs(out, exist_ok=True)
    info, net = model(cfg)
    gj = build(cfg, info, net)
    with open(os.path.join(out, "road_network.geojson"), "w", encoding="utf-8") as f:
        json.dump(gj, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out, "junction_info.json"), "w", encoding="utf-8") as f:
        json.dump(junction_info_for_ui(info, gj), f, ensure_ascii=False, indent=1)
    counts = {}
    for f in gj["features"]:
        counts[f["properties"]["feature"]] = counts.get(f["properties"]["feature"], 0) + 1
    print("wrote", out, counts)


if __name__ == "__main__":
    main(*(sys.argv[1:2]))
