"""
osm_geometry.py
=============================================================================
Real road alignment for the Vissim model from OpenStreetMap.

The OSM road network around all junctions (osm_cache/network_roads.json, fetched
once with fetch_network_roads) is turned into a graph in the same local metric
frame as vissim_model_builder.NetworkLayout (equirectangular around the junction
centroid, true metres). It provides, per junction arm, the road centreline:

  * road_between(A, B)  - shortest path along the OSM roads between two junctions
  * ray(C, angle, L)    - the road leaving a junction in a given direction
  * midline(poly)       - moves a path onto the middle of a divided road
                          (OSM draws each carriageway of a dual road separately)
  * junction_centre(C)  - centre of a junction whose roads are divided

Polyline helpers (length, cut, point_at, offset, simplify) are shared with the
builder and the visuals.
=============================================================================
"""

import os
import json
import math
import heapq

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE_DIR, "osm_cache", "network_roads.json")
R_EARTH = 6371000.0

MAJOR = {"motorway", "trunk", "primary", "secondary", "tertiary"}
COST = {"motorway": 1.0, "trunk": 1.0, "primary": 1.0, "secondary": 1.0, "tertiary": 1.1,
        "unclassified": 2.5, "residential": 3.0}


# ---------------------------------------------------------------------------
# polyline helpers (points are (x, y) tuples in metres)
# ---------------------------------------------------------------------------

def plen(p):
    return sum(math.dist(p[i], p[i + 1]) for i in range(len(p) - 1))


def point_at(p, s):
    """Point and unit tangent at arc length s (clamped to the polyline)."""
    if len(p) < 2:
        return p[0], (1.0, 0.0)
    acc = 0.0
    for i in range(len(p) - 1):
        seg = math.dist(p[i], p[i + 1])
        if seg <= 1e-9:
            continue
        if acc + seg >= s or i == len(p) - 2:
            t = max(0.0, min(1.0, (s - acc) / seg))
            d = ((p[i + 1][0] - p[i][0]) / seg, (p[i + 1][1] - p[i][1]) / seg)
            return (p[i][0] + d[0] * seg * t, p[i][1] + d[1] * seg * t), d
        acc += seg
    return p[-1], (1.0, 0.0)


def cut(p, s0, s1):
    """Sub-polyline between arc lengths s0 < s1."""
    out = [point_at(p, s0)[0]]
    acc = 0.0
    for i in range(len(p) - 1):
        acc += math.dist(p[i], p[i + 1])
        if s0 < acc < s1:
            out.append(p[i + 1])
    out.append(point_at(p, s1)[0])
    return dedupe(out)


def dedupe(p, eps=0.05):
    out = [p[0]]
    for q in p[1:]:
        if math.dist(out[-1], q) > eps:
            out.append(q)
    return out


def left_normal(d):
    return (-d[1], d[0])


def offset(p, d):
    """Parallel polyline d metres to the left of the direction of travel (negative = right), mitred joints."""
    if len(p) < 2:
        return list(p)
    dirs = []
    for i in range(len(p) - 1):
        L = math.dist(p[i], p[i + 1]) or 1.0
        dirs.append(((p[i + 1][0] - p[i][0]) / L, (p[i + 1][1] - p[i][1]) / L))
    out = []
    for i, q in enumerate(p):
        if i == 0:
            n = left_normal(dirs[0])
            k = 1.0
        elif i == len(p) - 1:
            n = left_normal(dirs[-1])
            k = 1.0
        else:
            a, b = left_normal(dirs[i - 1]), left_normal(dirs[i])
            n = (a[0] + b[0], a[1] + b[1])
            L = math.hypot(*n) or 1.0
            n = (n[0] / L, n[1] / L)
            k = 1.0 / max(0.5, a[0] * n[0] + a[1] * n[1])   # mitre length, capped for sharp bends
        out.append((q[0] + n[0] * d * k, q[1] + n[1] * d * k))
    return out


def simplify(p, tol=0.4):
    """Douglas-Peucker."""
    if len(p) < 3:
        return list(p)
    a, b = p[0], p[-1]
    L = math.dist(a, b) or 1e-9
    far, idx = 0.0, 0
    for i in range(1, len(p) - 1):
        q = p[i]
        dd = abs((b[0] - a[0]) * (a[1] - q[1]) - (a[0] - q[0]) * (b[1] - a[1])) / L
        if dd > far:
            far, idx = dd, i
    if far <= tol:
        return [a, b]
    return simplify(p[:idx + 1], tol)[:-1] + simplify(p[idx:], tol)


def resample(p, step=5.0):
    L = plen(p)
    n = max(2, int(math.ceil(L / step)) + 1)
    return [point_at(p, L * i / (n - 1))[0] for i in range(n)]


def angdiff(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def trim_start(p, near=15.0, look=40.0, tol=45.0):
    """Drops the first vertices after p[0] that lie close to it but off to the side (a path from a junction
    centre often starts at an OSM crossing node a few metres away on the other carriageway)."""
    if len(p) < 3 or plen(p) < look + 5.0:
        return p
    a = p[0]
    ref = point_at(p, look)[0]
    ra = ang((ref[0] - a[0], ref[1] - a[1]))
    for i in range(1, len(p)):
        v = p[i]
        if math.dist(a, v) < near and angdiff(ang((v[0] - a[0], v[1] - a[1])), ra) > tol:
            continue
        return [a] + list(p[i:])
    return p


def ang(v):
    return math.degrees(math.atan2(v[1], v[0])) % 360.0


# ---------------------------------------------------------------------------

def fetch_network_roads(junctions, pad_deg=0.006, refresh=False):
    """Downloads (once) every public road around the junctions from OSM Overpass into osm_cache/."""
    if os.path.exists(CACHE) and not refresh:
        return CACHE
    import time
    import osm_junction_enrichment as O
    lats = [j["latitude"] for j in junctions.values()]
    lons = [j["longitude"] for j in junctions.values()]
    bbox = (min(lats) - pad_deg, min(lons) - pad_deg, max(lats) + pad_deg, max(lons) + pad_deg)
    q = (f'[out:json][timeout:60];way({bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]})'
         f'[highway~"^({O.ROAD_CLASSES})(_link)?$"];out tags geom;')
    d = O.overpass(q)
    d["_meta"] = {"fetched": time.strftime("%Y-%m-%d %H:%M:%S"), "bbox": bbox}
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(d, f)
    return CACHE


class OsmRoads:
    def __init__(self, lat0, lon0, path=CACHE):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.lat0, self.lon0 = lat0, lon0
        self.kx = math.radians(1.0) * R_EARTH * math.cos(math.radians(lat0))
        self.ky = math.radians(1.0) * R_EARTH
        self.xy = {}           # node id -> (x, y)
        self.adj = {}          # node id -> [(nbr, length, cost, way index)]
        self.ways = []         # (highway, name, [node ids])
        ids = {}
        for e in data.get("elements", []):
            if e.get("type") != "way" or not e.get("geometry"):
                continue
            hw = e.get("tags", {}).get("highway", "")
            base = hw.replace("_link", "")
            nodes = []
            for g in e["geometry"]:
                key = (round(g["lat"], 7), round(g["lon"], 7))
                if key not in ids:
                    ids[key] = len(ids)
                    self.xy[ids[key]] = self.project(g["lat"], g["lon"])
                nodes.append(ids[key])
            wi = len(self.ways)
            self.ways.append((hw, e.get("tags", {}).get("name", ""), nodes))
            c = COST.get(base, 3.0) * (2.0 if hw.endswith("_link") else 1.0)
            for a, b in zip(nodes, nodes[1:]):
                L = math.dist(self.xy[a], self.xy[b])
                self.adj.setdefault(a, []).append((b, L, L * c, wi))
                self.adj.setdefault(b, []).append((a, L, L * c, wi))
        self.major_nodes = {n for hw, _, ns in self.ways if hw in MAJOR for n in ns}
        # segments of the main carriageways (no slip roads) for the divided-road midline
        self.major_segs = [(self.xy[a], self.xy[b]) for hw, _, ns in self.ways if hw in MAJOR
                           for a, b in zip(ns, ns[1:])]

    def project(self, lat, lon):
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def _near(self, p, radius, major=True):
        pool = self.major_nodes if major else self.xy.keys()
        return [(math.dist(p, self.xy[n]), n) for n in pool if math.dist(p, self.xy[n]) <= radius]

    def junction_centre(self, p, radius=28.0):
        """Middle of the road crossings of a junction (a divided road crosses in up to 4 OSM nodes)."""
        count = {}
        for hw, _, ns in self.ways:
            if hw not in MAJOR:
                continue
            for n in set(ns):
                count[n] = count.get(n, 0) + 1
        pts = [self.xy[n] for d, n in self._near(p, radius) if count.get(n, 0) >= 2]
        if not pts:
            return p
        return (sum(q[0] for q in pts) / len(pts), sum(q[1] for q in pts) / len(pts))

    def road_between(self, a, b, snap=35.0):
        """Shortest path along the roads between two junction centres (None if there is none)."""
        starts = self._near(a, snap) or self._near(a, snap, major=False)
        goals = {n: d for d, n in (self._near(b, snap) or self._near(b, snap, major=False))}
        if not starts or not goals:
            return None
        dist, prev, pq = {}, {}, []
        for d, n in starts:
            dist[n] = d
            heapq.heappush(pq, (d, n))
        best = None
        while pq:
            d, n = heapq.heappop(pq)
            if d > dist.get(n, 1e18):
                continue
            if n in goals:
                tot = d + goals[n]
                if best is None or tot < best[0]:
                    best = (tot, n)
                continue
            if best and d > best[0]:
                break
            for m, L, c, _ in self.adj.get(n, []):
                nd = d + c
                if nd < dist.get(m, 1e18):
                    dist[m], prev[m] = nd, n
                    heapq.heappush(pq, (nd, m))
        if not best:
            return None
        n, path = best[1], []
        while n in prev:
            path.append(self.xy[n])
            n = prev[n]
        path.append(self.xy[n])
        p = dedupe([a] + path[::-1] + [b])
        return trim_start(trim_start(p)[::-1])[::-1]

    def ray(self, c, angle_deg, length, snap=30.0, max_turn=50.0):
        """The road leaving junction centre c in direction angle_deg (math degrees), followed for `length` m
        (continued straight where the OSM road ends)."""
        best = None
        for d0, n in self._near(c, snap) or self._near(c, snap, major=False):
            for m, L, cst, wi in self.adj.get(n, []):
                a = ang((self.xy[m][0] - self.xy[n][0], self.xy[m][1] - self.xy[n][1]))
                # prefer the edge pointing the right way from a node on the same side of the junction
                score = angdiff(a, angle_deg) + 0.5 * d0 + (15.0 if self.ways[wi][0] not in MAJOR else 0.0)
                if angdiff(a, angle_deg) <= 40 and (best is None or score < best[0]):
                    best = (score, n, m, wi)
        pts = [c]
        if best:
            _, n, m, wi = best
            pts += [self.xy[n], self.xy[m]]
            prev, cur, heading = n, m, ang((self.xy[m][0] - self.xy[n][0], self.xy[m][1] - self.xy[n][1]))
            seen = {n, m}
            while plen(pts) < length:
                cand = None
                for k, L, cst, wj in self.adj.get(cur, []):
                    if k in seen:
                        continue
                    a = ang((self.xy[k][0] - self.xy[cur][0], self.xy[k][1] - self.xy[cur][1]))
                    turn = angdiff(a, heading)
                    if turn > max_turn:
                        continue
                    score = turn + (0 if wj == wi else 5.0) + (20.0 if self.ways[wj][0] not in MAJOR else 0.0)
                    if cand is None or score < cand[0]:
                        cand = (score, k, wj, a)
                if not cand:
                    break
                _, k, wi, heading = cand
                seen.add(k)
                pts.append(self.xy[k])
                cur = k
        pts = trim_start(dedupe(pts))
        if plen(pts) < length:
            last = pts[-1]
            d = point_at(pts, plen(pts))[1] if len(pts) > 1 else (math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg)))
            extra = length - plen(pts)
            pts.append((last[0] + d[0] * extra, last[1] + d[1] * extra))
        return cut(pts, 0.0, length)

    def midline(self, p, search=24.0, step=5.0, keep_ends=True):
        """Moves a path running along one carriageway of a divided road onto the middle of the road:
        at every sample, the parallel main-road carriageways within `search` m are found and the path is
        shifted to the middle between the outermost two (unchanged on undivided roads)."""
        if len(p) < 2:
            return p
        smp = resample(p, step)
        out = []
        L = plen(smp)
        for i, q in enumerate(smp):
            _, t = point_at(smp, L * i / max(1, len(smp) - 1))
            n = left_normal(t)
            offs = []
            for a, b in self.major_segs:
                sx, sy = b[0] - a[0], b[1] - a[1]
                sl = math.hypot(sx, sy)
                if sl < 1e-6:
                    continue
                if abs(sx / sl * t[0] + sy / sl * t[1]) < 0.94:      # not parallel (within ~20 deg)
                    continue
                u = ((q[0] - a[0]) * sx + (q[1] - a[1]) * sy) / (sl * sl)
                if u < 0 or u > 1:
                    continue
                px, py = a[0] + sx * u, a[1] + sy * u
                o = (px - q[0]) * n[0] + (py - q[1]) * n[1]
                along = (px - q[0]) * t[0] + (py - q[1]) * t[1]
                if abs(o) <= search and abs(along) < 1.0:
                    offs.append(o)
            shift = 0.0
            # only when the path itself runs on a carriageway (not on a straight fallback line)
            if offs and min(abs(o) for o in offs) <= 2.5:
                lo, hi = min(offs + [0.0]), max(offs + [0.0])
                if 5.0 <= hi - lo <= 2 * search:
                    shift = (lo + hi) / 2.0
            out.append((q[0] + n[0] * shift, q[1] + n[1] * shift))
        # smooth the shift (5-point moving average) so carriageway gaps do not make kinks
        sm = []
        for i in range(len(out)):
            w = out[max(0, i - 2):i + 3]
            sm.append((sum(x for x, _ in w) / len(w), sum(y for _, y in w) / len(w)))
        if keep_ends:
            sm[0] = p[0]
            sm[-1] = p[-1]
        return simplify(sm, 0.3)
