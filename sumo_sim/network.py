"""
sumo_sim.network - builds the SUMO road network of the ATCS junctions.

Input: junction_info.json (junction centres, one stage per approach with its lanes, width, free-left slip and the
roads to the neighbouring junctions) and the OpenStreetMap road cache (osm_cache/network_roads.json) for the real
road alignment.

Every ATCS junction becomes one signalised SUMO node (tl id = junction code). Every approach (stage) becomes an arm:
  * internal arm - the road to a neighbouring modelled junction, following the OSM road; it is split at its middle
    by a hand-over node (edges <A>_<B>_a and <A>_<B>_b in the direction A -> B), so a run can either let vehicles
    drive on (continuous demand) or end / start them there (exact demand)
  * external arm - external_arm_length_m of the OSM road leaving the junction in the stage's direction, ending at
    a fringe node (edges <J>_<S>_in towards the junction, <J>_<S>_out away from it)
Movements: left (kerb lane only), through (all lanes), right (median lane only), no U-turns; left-hand traffic.
The free-left of a stage is a permanently green yielding movement ('g').

Output (in the run folder): plain XML (nodes / edges / connections), net.net.xml built with netconvert, and
network.json with the arms, movements, controlled links and drawing geometry used by the demand, signal, KPI and
viewer steps.
"""

import os
import math
import subprocess
import xml.etree.ElementTree as ET

import osm_geometry as G          # read-only use of the shared OSM helpers
from .common import (Frame, load_junction_info, sumo_binary, save_json, COMPASS_DEG, signed_turn, angdiff)

TURNS = ("left", "through", "right")


def _arm_angle(stage):
    osm = stage.get("osm") or {}
    if osm.get("bearing_deg") is not None:
        return float(osm["bearing_deg"]) % 360.0
    return COMPASS_DEG.get(str(stage.get("approach_direction", "")).strip().lower(), 0.0)


def _lane_width(stage, ncfg):
    lanes = max(1, int(stage.get("inbound_lanes") or 2))
    total = float(stage.get("curb_to_curb_width_m") or 12.0)
    sep = float(ncfg.get("median_width_m", 1.0)) if stage.get("has_median") else 0.3
    w = (total - sep) / 2.0 / lanes
    return max(float(ncfg.get("min_lane_width_m", 3.0)), min(float(ncfg.get("max_lane_width_m", 4.0)), w))


def _fmt_shape(pts):
    return " ".join(f"{x:.2f},{y:.2f}" for x, y in pts)


def _parse_shape(s):
    return [tuple(float(v) for v in p.split(",")[:2]) for p in s.split()] if s else []


class Network:
    def __init__(self, cfg, junction_names=None):
        self.cfg = cfg
        self.ncfg = cfg.get("network", {})
        info = load_junction_info(cfg)
        self.info = info
        allj = info["junctions"]
        names = [n for n in allj if junction_names is None or n in junction_names]
        if not names:
            raise ValueError("no junction to model")
        self.names = names
        lat0 = sum(allj[n]["latitude"] for n in names) / len(names)
        lon0 = sum(allj[n]["longitude"] for n in names) / len(names)
        self.frame = Frame(lat0, lon0)
        self.roads = None
        if self.ncfg.get("use_osm_geometry", True):
            try:
                self.roads = G.OsmRoads(lat0, lon0)
            except (OSError, ValueError):
                self.roads = None
        self.nodes, self.edges, self.arms, self.junctions = {}, {}, {}, {}
        self.links = []          # internal roads: (J, sa, K, sb, length)
        self._build()

    # ------------------------------------------------------------------ geometry
    def _centre(self, j):
        p = self.frame.xy(j["latitude"], j["longitude"])
        return self.roads.junction_centre(p) if self.roads else p

    def _road(self, a, b):
        straight = [a, b]
        if not self.roads:
            return straight
        p = self.roads.road_between(a, b)
        if not p or G.plen(p) > float(self.ncfg.get("max_detour_ratio", 1.6)) * math.dist(a, b):
            return straight
        p = self.roads.midline(p)
        p[0], p[-1] = a, b
        return G.simplify(p, 0.3)

    def _ray(self, c, angle, length):
        if not self.roads:
            return [c, (c[0] + length * math.cos(math.radians(angle)), c[1] + length * math.sin(math.radians(angle)))]
        p = self.roads.midline(self.roads.ray(c, angle, length))
        p[0] = c
        return G.simplify(p, 0.3)

    # ------------------------------------------------------------------ build
    def _edge(self, eid, frm, to, shape, lanes, width, speed, name, kind):
        self.edges[eid] = {"id": eid, "from": frm, "to": to, "shape": shape, "lanes": int(lanes),
                           "width": round(width, 2), "speed": speed, "name": name or "", "kind": kind}

    def _build(self):
        allj = self.info["junctions"]
        excluded = {frozenset((c["from"], c["to"])) for c in self.ncfg.get("excluded_connections", [])}
        default_speed = float(self.ncfg.get("default_speed_kmh", 40)) / 3.6

        for n in self.names:
            j = allj[n]
            code = j.get("junction_code") or n
            c = self._centre(j)
            self.junctions[n] = {"name": n, "code": code, "node": code, "x": c[0], "y": c[1],
                                 "lat": j["latitude"], "lon": j["longitude"], "stages": list(j["stages"].keys())}
            self.nodes[code] = {"id": code, "x": c[0], "y": c[1], "type": "traffic_light", "tl": code}
            for s, st in j["stages"].items():
                self.arms[(n, s)] = {"junction": n, "stage": s, "angle": _arm_angle(st),
                                     "lanes": max(1, int(st.get("inbound_lanes") or 2)),
                                     "lane_width": _lane_width(st, self.ncfg), "road": st.get("road_name", ""),
                                     "direction": st.get("approach_direction", ""), "free_left": bool(st.get("free_left")),
                                     "free_left_to": st.get("free_left_to_stage"), "kind": "external",
                                     "neighbour": None, "in_edges": [], "out_edges": [], "speed": default_speed,
                                     "destination": st.get("destination_junction", "")}

        # internal roads (one per junction pair and stage pair)
        seen = set()
        for con in self.info.get("connections", []):
            a, b = con["from"], con["to"]
            if a not in self.junctions or b not in self.junctions or frozenset((a, b)) in excluded:
                continue
            sa, sb = con.get("from_stage"), con.get("to_stage")
            if (a, sa) not in self.arms or (b, sb) not in self.arms:
                continue
            key = frozenset(((a, sa), (b, sb)))
            if key in seen:
                continue
            seen.add(key)
            speed = float(con.get("speed_limit_kmh") or self.ncfg.get("default_speed_kmh", 40)) / 3.6
            A, B = self.junctions[a], self.junctions[b]
            path = self._road((A["x"], A["y"]), (B["x"], B["y"]))
            L = G.plen(path)
            mid = G.point_at(path, L / 2.0)[0]
            p1, p2 = G.cut(path, 0.0, L / 2.0), G.cut(path, L / 2.0, L)
            p1[-1] = p2[0] = mid
            mid_id = f"M_{A['code']}_{B['code']}"
            self.nodes[mid_id] = {"id": mid_id, "x": mid[0], "y": mid[1], "type": "priority"}
            arm_a, arm_b = self.arms[(a, sa)], self.arms[(b, sb)]
            name = con.get("road_name", "")
            # A -> B is inbound at B's approach sb
            ab = [f"{A['code']}_{B['code']}_a", f"{A['code']}_{B['code']}_b"]
            self._edge(ab[0], A["code"], mid_id, p1, arm_b["lanes"], arm_b["lane_width"], speed, name, "internal")
            self._edge(ab[1], mid_id, B["code"], p2, arm_b["lanes"], arm_b["lane_width"], speed, name, "internal")
            ba = [f"{B['code']}_{A['code']}_a", f"{B['code']}_{A['code']}_b"]
            self._edge(ba[0], B["code"], mid_id, p2[::-1], arm_a["lanes"], arm_a["lane_width"], speed, name, "internal")
            self._edge(ba[1], mid_id, A["code"], p1[::-1], arm_a["lanes"], arm_a["lane_width"], speed, name, "internal")
            arm_b.update(kind="internal", neighbour=[a, sa], in_edges=ab, speed=speed)
            arm_a["out_edges"] = ab
            arm_a.update(kind="internal", neighbour=[b, sb], in_edges=ba, speed=speed)
            arm_b["out_edges"] = ba
            self.links.append({"from": a, "from_stage": sa, "to": b, "to_stage": sb, "length_m": round(L, 1),
                               "road": name, "edges_ab": ab, "edges_ba": ba})

        # external arms
        L_ext = float(self.ncfg.get("external_arm_length_m", 250.0))
        for (n, s), arm in self.arms.items():
            if arm["kind"] != "external":
                continue
            J = self.junctions[n]
            path = self._ray((J["x"], J["y"]), arm["angle"], L_ext)
            fid = f"F_{J['code']}_{s}"
            self.nodes[fid] = {"id": fid, "x": path[-1][0], "y": path[-1][1], "type": "priority"}
            ein, eout = f"{J['code']}_{s}_in", f"{J['code']}_{s}_out"
            self._edge(ein, fid, J["code"], path[::-1], arm["lanes"], arm["lane_width"], arm["speed"], arm["road"], "external_in")
            self._edge(eout, J["code"], fid, path, arm["lanes"], arm["lane_width"], arm["speed"], arm["road"], "external_out")
            arm["in_edges"], arm["out_edges"] = [ein], [eout]

        self.movements = self._movements()

    def _movements(self):
        """(junction, stage) -> [{to_stage, turn, free}] from the arm directions."""
        moves = {}
        for n in self.names:
            stages = self.junctions[n]["stages"]
            for s in stages:
                a = self.arms[(n, s)]
                heading_in = (a["angle"] + 180.0) % 360.0
                exits = []
                for e in stages:
                    if e == s:
                        continue
                    t = signed_turn(heading_in, self.arms[(n, e)]["angle"])
                    if abs(t) > 165.0:          # U-turn-like (two arms almost on top of each other)
                        continue
                    exits.append((t, e))
                if not exits:
                    continue
                thr = min(exits, key=lambda x: abs(x[0]))
                out = []
                for t, e in exits:
                    if (t, e) == thr and abs(t) <= 50.0:
                        turn = "through"
                    else:
                        turn = "left" if t > 0 else "right"
                    out.append({"to_stage": e, "turn": turn, "angle": round(t, 1)})
                # free left: the stage's slip (named exit if given, else its left turn)
                arm = self.arms[(n, s)]
                if arm["free_left"]:
                    target = arm["free_left_to"]
                    for m in out:
                        if m["turn"] == "left" and (not target or m["to_stage"] == target or
                                                    not any(x["to_stage"] == target for x in out)):
                            m["free"] = True
                for m in out:
                    m.setdefault("free", False)
                moves[(n, s)] = out
        return moves

    def apply_target_speeds(self, target_kmh):
        """Scenario target_speed_kmh: free-flow speed on the approaches of each junction (target_kmh(junction) -> km/h
        or None for the default)."""
        changed = {}
        for (n, st), arm in self.arms.items():
            v = target_kmh(n)
            if v:
                for e in arm["in_edges"]:
                    self.edges[e]["speed"] = v / 3.6
                arm["speed"] = v / 3.6
                changed[n] = v
        return changed

    # ------------------------------------------------------------------ SUMO files
    def write(self, folder):
        os.makedirs(folder, exist_ok=True)
        nod, edg, con = (os.path.join(folder, f) for f in ("network.nod.xml", "network.edg.xml", "network.con.xml"))
        root = ET.Element("nodes")
        for n in self.nodes.values():
            el = ET.SubElement(root, "node", id=n["id"], x=f"{n['x']:.2f}", y=f"{n['y']:.2f}", type=n["type"])
            if n.get("tl"):
                el.set("tl", n["tl"])
                el.set("tlType", "static")
        ET.ElementTree(root).write(nod, encoding="utf-8", xml_declaration=True)

        root = ET.Element("edges")
        for e in self.edges.values():
            ET.SubElement(root, "edge", id=e["id"], attrib={"from": e["from"]}, to=e["to"], numLanes=str(e["lanes"]),
                          speed=f"{e['speed']:.2f}", width=f"{e['width']:.2f}", shape=_fmt_shape(e["shape"]),
                          name=e["name"], priority="2" if e["kind"] == "internal" else "1",
                          allow="passenger motorcycle bus truck")
        ET.ElementTree(root).write(edg, encoding="utf-8", xml_declaration=True)

        root = ET.Element("connections")
        for (n, s), moves in self.movements.items():
            a = self.arms[(n, s)]
            frm = a["in_edges"][-1]
            nin = self.edges[frm]["lanes"]
            for m in moves:
                to = self.arms[(n, m["to_stage"])]["out_edges"][0]
                nout = self.edges[to]["lanes"]
                if m["turn"] == "left":
                    pairs = [(0, 0)]
                elif m["turn"] == "right":
                    pairs = [(nin - 1, nout - 1)]
                else:
                    pairs = [(i, min(i, nout - 1)) for i in range(nin)]
                for fl, tl in pairs:
                    ET.SubElement(root, "connection", attrib={"from": frm}, to=to, fromLane=str(fl), toLane=str(tl))
        # hand-over nodes: straight on lane by lane
        for l in self.links:
            for pair in (l["edges_ab"], l["edges_ba"]):
                n = self.edges[pair[0]]["lanes"]
                for i in range(n):
                    ET.SubElement(root, "connection", attrib={"from": pair[0]}, to=pair[1], fromLane=str(i), toLane=str(i))
        ET.ElementTree(root).write(con, encoding="utf-8", xml_declaration=True)

        net = os.path.join(folder, "net.net.xml")
        cmd = [sumo_binary("netconvert"), "-n", nod, "-e", edg, "-x", con, "-o", net,
               "--offset.disable-normalization", "true", "--no-turnarounds", "true",
               "--junctions.corner-detail", "8", "--junctions.internal-link-detail", "8",
               "--junctions.limit-turn-speed", "5.5", "--tls.default-type", "static",
               "--no-warnings", "true", "--geometry.avoid-overlap", "true"]
        if self.ncfg.get("left_hand_traffic", True):
            cmd.append("--lefthand")
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(net):
            raise RuntimeError("netconvert failed:\n" + r.stdout + r.stderr)
        self.net_file = net
        self._read_net(net)
        save_json(os.path.join(folder, "network.json"), self.summary())
        return net

    def _read_net(self, net):
        """Lane lengths / shapes, junction outlines and the controlled links (tl, link index) from the SUMO net."""
        tree = ET.parse(net)
        self.lanes, self.junction_shapes, self.tl_links, self.internal_lanes = {}, {}, {}, []
        self.edge_length = {}
        for e in tree.getroot().iter("edge"):
            internal = e.get("function") == "internal"
            for ln in e.iter("lane"):
                shape = _parse_shape(ln.get("shape"))
                rec = {"id": ln.get("id"), "edge": e.get("id"), "index": int(ln.get("index")),
                       "length": float(ln.get("length")), "width": float(ln.get("width") or 3.2), "shape": shape}
                if internal:
                    self.internal_lanes.append(rec)
                else:
                    self.lanes[rec["id"]] = rec
                    self.edge_length[e.get("id")] = rec["length"]
        for jn in tree.getroot().iter("junction"):
            if jn.get("type") != "internal" and jn.get("shape"):
                self.junction_shapes[jn.get("id")] = _parse_shape(jn.get("shape"))
        edge_arm = {}
        for (n, s), a in self.arms.items():
            edge_arm[a["in_edges"][-1]] = (n, s)
        out_arm = {}
        for (n, s), a in self.arms.items():
            out_arm[a["out_edges"][0]] = (n, s)
        for c in tree.getroot().iter("connection"):
            tl = c.get("tl")
            if not tl:
                continue
            frm, to = c.get("from"), c.get("to")
            n, s = edge_arm.get(frm, (None, None))
            e = out_arm.get(to, (None, None))[1]
            move = next((m for m in self.movements.get((n, s), []) if m["to_stage"] == e), None)
            self.tl_links.setdefault(tl, {})[int(c.get("linkIndex"))] = {
                "junction": n, "stage": s, "to_stage": e, "turn": move["turn"] if move else None,
                "free": bool(move and move["free"]), "from_lane": int(c.get("fromLane")), "via": c.get("via")}

    def summary(self):
        arms = {f"{n}|{s}": a for (n, s), a in self.arms.items()}
        return {"frame": self.frame.to_dict(), "junctions": self.junctions, "arms": arms,
                "movements": {f"{n}|{s}": m for (n, s), m in self.movements.items()}, "links": self.links,
                "edges": {k: {kk: vv for kk, vv in e.items() if kk != "shape"} for k, e in self.edges.items()},
                "edge_length": self.edge_length,
                "tl_links": {tl: {str(i): v for i, v in d.items()} for tl, d in self.tl_links.items()}}

    def stopline(self, n, s):
        """Stop-line segment of an approach (kerb end, median end) and the travel direction."""
        e = self.arms[(n, s)]["in_edges"][-1]
        lanes = sorted((l for l in self.lanes.values() if l["edge"] == e), key=lambda l: l["index"])
        ends = []
        for l in lanes:
            p = l["shape"]
            d = (p[-1][0] - p[-2][0], p[-1][1] - p[-2][1])
            L = math.hypot(*d) or 1.0
            ends.append((p[-1], (d[0] / L, d[1] / L), l["width"]))
        return ends
