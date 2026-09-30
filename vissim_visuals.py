"""
vissim_visuals.py
=============================================================================
Presentation layer for the generated Vissim network - a clean, professional
road design built from the junction information:

  * dark asphalt carriageways, slightly lighter junction surface
  * raised landscaped medians (divided roads) or a solid centre line
  * footpaths on both sides, stop lines, zebra crossings, lane arrows
  * 3D signal masts with 3-lens heads driven by the ATCS stage signal groups
  * 3D information signs: junction name / controller, and per approach the
    stage, road, lanes, width, median, speed and the input vehicle counts
  * camera positions (corridor overview + one oblique view per junction)
  * a styled .layx layout: calm colours, road-name labels, simulation clock,
    technical objects (detectors, inputs, routes, measurements) hidden

Visual-only objects are links without traffic (no inputs/connectors) and are
listed as kind="visual" in the model manifest.
=============================================================================
"""

import os
import math
import copy
import xml.etree.ElementTree as ET

import osm_geometry as og

# ARGB colours
ASPHALT = "ff2f3237"
JUNCTION = "ff393c42"
MEDIAN = "ff6f8a5b"
KERB = "ffd9d4c7"
FOOTPATH = "ffd3cec3"
PAINT = "fff2f2ee"
LAND = "ffe7e5dd"

DT_ASPHALT, DT_JUNCTION, DT_MEDIAN, DT_FOOTPATH, DT_PAINT = 101, 102, 103, 104, 105


def _fmt(v, nd=3):
    return f"{round(float(v), nd):g}"


def _sub(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})


def _unit(v):
    n = math.hypot(v[0], v[1]) or 1.0
    return (v[0] / n, v[1] / n)


def _add(*vs):
    return (sum(v[0] for v in vs), sum(v[1] for v in vs))


def _mul(v, k):
    return (v[0] * k, v[1] * k)


def _rn(h):
    return (h[1], -h[0])


def _ang(v):
    return math.degrees(math.atan2(v[1], v[0])) % 360.0


def _display_types(root):
    dts = root.find("displayTypes")
    tmpl = next(d for d in dts if d.get("no") == "1")
    for no, name, fill, border in [(DT_ASPHALT, "Asphalt (carriageway)", ASPHALT, ASPHALT),
                                   (DT_JUNCTION, "Asphalt (junction)", JUNCTION, JUNCTION),
                                   (DT_MEDIAN, "Median (landscaped, kerbed)", MEDIAN, KERB),
                                   (DT_FOOTPATH, "Footpath", FOOTPATH, KERB),
                                   (DT_PAINT, "Road paint (white)", PAINT, PAINT)]:
        d = copy.deepcopy(tmpl)
        d.attrib.update({"no": str(no), "name": name, "fillColor": fill, "borderColor": border,
                         "textureFilename": "", "invisible": "false"})
        dts.append(d)


class _Strips:
    """Visual-only links (no traffic): medians, footpaths, junction surfaces, stop lines."""

    def __init__(self, builder, links_el):
        self.b = builder
        self.links_el = links_el
        self.no = 60000
        self.count = 0

    def add(self, p0, p1, width, display, thickness=0.0, what="visual", label=None):
        if math.dist(p0, p1) < 0.2 or width <= 0.02:
            return
        from vissim_model_builder import LINK_ATTRS
        self.no += 1
        attrs = dict(LINK_ATTRS)
        attrs.update({"no": self.no, "name": label or "", "displayType": display, "thickness": _fmt(thickness, 2),
                      "netPerfEvalAct": "false", "vehRecAct": "false", "linkEvalAct": "false", "lnChgEvalAct": "false",
                      "emiCalcAct": "false", "showVeh": "false"})
        el = _sub(self.links_el, "link", **attrs)
        geo = _sub(el, "geometry")
        pp = _sub(geo, "linkPolyPts")
        for x, y in (p0, p1):
            _sub(pp, "linkPolyPoint", radiusEffect="BRAKE", radiusSrc="CALCULATED", x=_fmt(x), y=_fmt(y), zOffset="0")
        lab = _sub(el, "label", showLabel="true" if label else "false")
        _sub(lab, "labPosRel", x="0", y="0")
        lanes = _sub(el, "lanes")
        _sub(lanes, "lane", width=_fmt(width, 2))
        self.b.links[self.no] = dict(kind="visual", no=self.no, name=what, lanes=1, lane_width=width,
                                     length=math.dist(p0, p1), start=p0, end=p1)
        self.count += 1


def _arm_geometry(b, key):
    """Cross-section of an arm: centreline start/end, direction, inbound/outbound carriageway widths, median."""
    L = b.layout
    name, s = key
    st = b.junctions[name]["stages"][s]
    u = L.arm_dir(key)
    c = L.center(name)
    r = L.junction_radius(name)
    lin = b.links.get(b.arm_in.get(key))
    n, w = (lin["lanes"], lin["lane_width"]) if lin else (int(st.get("inbound_lanes") or 2), 3.2)
    med = 1.0 if st.get("has_median") else 0.3
    carriage = n * w
    return dict(u=u, c=c, r=r, n=n, w=w, med=med, has_median=bool(st.get("has_median")), carriage=carriage,
                half_total=med / 2.0 + carriage)


def _arm_extent(b, key):
    """Distance from the junction centre to the far end of the modelled arm."""
    L = b.layout
    if key in L.arm_neighbor:
        p = getattr(L, "center_path", {}).get(key)
        if p:
            return og.plen(p) / 2.0                                   # half-way along the real road
        other = L.arm_neighbor[key]
        return math.dist(L.center(key[0]), L.center(other[0])) / 2.0   # half-way: the other junction draws the rest
    return L.junction_radius(key[0]) + L.arm_len.get(key, L.ext_len)


def build_visuals(b, root):
    cfg = b.cfg.get("visuals", {})
    if cfg.get("enabled", True) is False:
        return
    L = b.layout
    side = 1.0 if L.lht else -1.0
    _display_types(root)
    links_el = root.find("links")

    # --- carriageway / connector appearance and road-name labels ------------------------------
    approach_links = {no: key for key, no in b.arm_in.items()}
    for el in links_el:
        no = int(el.get("no"))
        meta = b.links.get(no, {})
        kind = meta.get("kind")
        if kind == "connector":
            el.set("displayType", str(DT_JUNCTION))
            el.set("name", "")
        elif kind in ("internal", "external_in", "external_out", "exit_stub"):
            el.set("displayType", str(DT_ASPHALT))
            show = no in approach_links
            if show:
                key = approach_links[no]
                st = b.junctions[key[0]]["stages"][key[1]]
                el.set("name", f"{key[1]} · {st.get('road_name', '')}")
            else:
                el.set("name", "")
            # label element sits between geometry and lanes
            children = list(el)
            idx = next((i for i, c in enumerate(children) if c.tag == "lanes"), len(children))
            lab = ET.Element("label", {"showLabel": "true" if show else "false"})
            _sub(lab, "labPosRel", x="0", y="0")
            el.insert(idx, lab)
            for ln in el.find("lanes"):
                ln.set("markingType", "1")

    strips = _Strips(b, links_el)

    # --- cross-section furniture per arm ----------------------------------------------------------
    for name, j in b.junctions.items():
        for s in j.get("stages", {}):
            key = (name, s)
            g = _arm_geometry(b, key)
            u, c, r = g["u"], g["c"], g["r"]
            far = _arm_extent(b, key)
            if far - r < 3:
                continue
            # centreline of the arm along the real road (straight where the road is straight)
            cl = L.arm_centerline(key, far) if hasattr(L, "arm_centerline") else [_add(c, _mul(u, r)), _add(c, _mul(u, far))]
            # median or centre line
            for p0, p1 in zip(cl, cl[1:]):
                if g["has_median"]:
                    strips.add(p0, p1, g["med"], DT_MEDIAN, 0.18, "median")
                else:
                    strips.add(p0, p1, 0.15, DT_PAINT, 0.0, "centre line")
            # footpaths (both kerbs)
            fp = float(cfg.get("footpath_width_m", 2.5))
            for sgn in (1.0, -1.0):
                off = sgn * (g["half_total"] + fp / 2.0 + 0.25)
                line = og.offset(cl, -off)                      # offset() is positive to the left, _rn() is right
                line = og.cut(line, min(1.5, og.plen(line) / 3.0), og.plen(line))
                for p0, p1 in zip(line, line[1:]):
                    strips.add(p0, p1, fp, DT_FOOTPATH, 0.15, "footpath")
            # junction surface: from the centre to the mouth of the arm, full road width
            first_arm = s == next(iter(j.get("stages", {})))
            strips.add(c, _add(c, _mul(u, r - 0.2)), 2 * g["half_total"] + 1.0, DT_JUNCTION, 0.0, "junction surface",
                       label=f"{name} ({j.get('junction_code', '')})" if first_arm else None)

    # --- stop lines, zebra crossings, lane arrows on each approach -----------------------------------
    pms = root.find("pavementMarkings")
    if pms is None:
        pms = _sub(root, "pavementMarkings")
    pm_no = 1
    for key, link_no in b.arm_in.items():
        lk = b.links[link_no]
        sl = b.stopline_pos(lk)
        n, w = lk["lanes"], lk["lane_width"]
        p_sl, h = og.point_at(lk["pts"], sl)
        strips.add(_add(p_sl, _mul(h, -0.25)), _add(p_sl, _mul(h, 0.25)), n * w, DT_PAINT, 0.0, "stop line")
        zebra_len = float(cfg.get("zebra_length_m", 4.0))
        zebra_pos = min(lk["length"] - zebra_len - 0.5, sl + 1.2)
        free_left = any(mv.get("free_left") for (jn, a, _), mv in b.movements.items() if jn == key[0] and a == key[1])
        for lane in range(1, n + 1):
            _sub(pms, "pavementMarking", anmFlag="false", arrowDir="", lane=f"{link_no} {lane}", length=_fmt(zebra_len),
                 name="", no=pm_no, pos=_fmt(zebra_pos), rndDir="", texFile="", type="ZEBRACROSSING", width=_fmt(w))
            pm_no += 1
            kerb_lane = n if L.lht else 1
            median_lane = 1 if L.lht else n
            if n == 1:
                dirs = ["STRAIGHT"]
            elif lane == kerb_lane:
                dirs = ["STRAIGHT"] if free_left else ["LEFT" if L.lht else "RIGHT"]
            elif lane == median_lane:
                dirs = ["RIGHT" if L.lht else "LEFT"]
            else:
                dirs = ["STRAIGHT"]
            for pos in (sl - 10.0, sl - 35.0):
                if pos < 8:
                    continue
                d = dirs[0] if pos == sl - 10.0 else "STRAIGHT"
                _sub(pms, "pavementMarking", anmFlag="false", arrowDir=d, lane=f"{link_no} {lane}", length="5",
                     name="", no=pm_no, pos=_fmt(pos), rndDir="", texFile="", type="ARROW", width=_fmt(min(1.2, w * 0.4)))
                pm_no += 1
    # zebra on the exit side of every arm as well
    for key, link_no in b.arm_out.items():
        lk = b.links[link_no]
        if lk["length"] < 8:
            continue
        for lane in range(1, lk["lanes"] + 1):
            _sub(pms, "pavementMarking", anmFlag="false", arrowDir="", lane=f"{link_no} {lane}", length=_fmt(4.0),
                 name="", no=pm_no, pos=_fmt(1.2), rndDir="", texFile="", type="ZEBRACROSSING", width=_fmt(lk["lane_width"]))
            pm_no += 1

    # --- 3D signal masts --------------------------------------------------------------------------------
    s3d = root.find("signals3D")
    if s3d is None:
        s3d = _sub(root, "signals3D")
    rot_off = float(cfg.get("signal3d_rotation_offset_deg", 0.0))
    t_no = 1
    for key, link_no in sorted(b.arm_in.items(), key=lambda kv: kv[1]):
        lk = b.links[link_no]
        sc = b.signal_info.get(key[0], {}).get("sc")
        if not sc:
            continue
        sl = b.stopline_pos(lk)
        n, w = lk["lanes"], lk["lane_width"]
        p_head, h = og.point_at(lk["pts"], sl + 0.8)
        kerb_dir = _mul(_rn(h), -side)           # towards the kerb (left side under LHT)
        base = _add(p_head, _mul(kerb_dir, n * w / 2.0 + 0.9))
        arm_dir = _mul(kerb_dir, -1.0)           # arm reaches over the carriageway
        ts = _sub(s3d, "trafficSignal3D", level="1", name=f"{key[0]} {key[1]}", no=t_no,
                  rotation=_fmt((_ang(arm_dir) + rot_off) % 360.0), scale="1")
        _sub(ts, "coord", x=_fmt(base[0]), y=_fmt(base[1]), zOffset="0")
        mast = _sub(ts, "mast", color="ff4a4f57", diam="0.18", height="6", length="0.6", regAsObst="true", scale="1",
                    style="ROUND", visible="true", width="0.3")
        _sub(mast, "posRel", xOffset="0", yOffset="0", zOffset="0")
        arms = _sub(ts, "sigArms")
        arm_len = max(3.0, n * w - 0.5)
        sa = _sub(arms, "signalArm3D", color="ff4a4f57", flipped="false", height="0.35", length=_fmt(arm_len), no="1",
                  rotHoriz="0", rotVert="0", scale="1", style="SINGLEFRAMED" if False else "DOUBLEFRAMEDDOWN",
                  visible="true", width="0.35")
        _sub(sa, "posRel", xOffset="0", yOffset="0", zOffset="5.2")
        heads = _sub(ts, "sigHeads")
        sg = f"{sc} {int(key[1][1:])}"
        # Vissim convention (checked on PTV's Karlsruhe example): 'rotation' = direction of the arm; heads face the
        # arm's left side, which is oncoming traffic under right-hand traffic -> turn them 180 deg for left-hand traffic
        face = "180" if L.lht else "0"
        ysgn = -1.0 if L.lht else 1.0
        for off in (arm_len - 0.6, arm_len / 2.0):
            hd = _sub(heads, "signalHead3D", assocSGThr=sg, flipped="false", layout="THREELENSCIRCULARVERTICAL",
                      rotHoriz="0", rotVert=face, scale="1", signalArm=f"{t_no} 1", visible="true")
            _sub(hd, "posRel", xOffset=_fmt(off), yOffset=_fmt(0.14 * ysgn), zOffset="-0.3")
        pole = _sub(heads, "signalHead3D", assocSGThr=sg, flipped="false", layout="THREELENSCIRCULARVERTICAL",
                    rotHoriz="0", rotVert=face, scale="1", visible="true")
        _sub(pole, "posRel", xOffset="0", yOffset=_fmt(0.22 * ysgn), zOffset="2.6")
        t_no += 1

    # --- 3D information signs -------------------------------------------------------------------------------
    infos = root.find("informationSigns3D")
    if infos is None:
        infos = _sub(root, "informationSigns3D")
    i_no = 1

    def sign(obj_type, obj_key, rows, font, colour, z, dx=0.0, dy=0.0):
        nonlocal i_no
        el = _sub(infos, "informationSign3D", backgroundColor=colour, fontColor="ff1d2025", fontFamily="Segoe UI",
                  fontSize=_fmt(font, 2), fontSlopeItalic="false", fontWeightBold="false", frameColor="ffffffff",
                  frameWidth="0.05", name="", no=i_no, objKey=obj_key, objType=obj_type, orientation="ROTATIONTOCAMERA",
                  rotAngleZ="0", widthMax="60", xOffset=_fmt(dx), yOffset=_fmt(dy), zOffset=_fmt(z))
        content = _sub(el, "content")
        for text in rows:
            _sub(content, "informationSign3DContentRow", alignLeftCol="CENTER", alignRightCol="LEFT", attr="",
                 contentType="TEXT", decimals="0", showUnits="false", text=text)
        i_no += 1

    exact = (b.manifest.get("exact_replay") or {}).get("approaches", {})
    labels = {"two_wheeler": "2W", "car": "car", "auto": "auto", "bus": "bus", "truck": "truck"}
    for name, j in b.junctions.items():
        info = b.signal_info.get(name, {})
        first = next((b.arm_in[(name, s)] for s in j.get("stages", {}) if (name, s) in b.arm_in), None)
        if first is None:
            continue
        lk = b.links[first]
        c = L.center(name)
        # sign anchored on the first approach link, shifted to the junction centre
        mid = og.point_at(lk["pts"], lk["length"] / 2.0)[0]
        sign("LINK", first, [name, f"{j.get('junction_code', '')} · Signal controller {info.get('sc', '')} · "
                                   f"{len(j.get('stages', {}))} stages"],
             2.2, "e6ffffff", 16, c[0] - mid[0], c[1] - mid[1])
        for s, st in j.get("stages", {}).items():
            key = (name, s)
            if key not in b.arm_in:
                continue
            ex = exact.get(f"{name}|{s}")
            rows = [f"{s} · {st.get('road_name', '')}",
                    f"{st.get('inbound_lanes')} lanes · {st.get('curb_to_curb_width_m')} m · "
                    f"{'median' if st.get('has_median') else 'undivided'} · {int(b._arm_speed(key))} km/h"
                    + (" · free left" if st.get("free_left") else "")]
            if ex:
                mix = ", ".join(f"{v} {labels.get(c, c)}" for c, v in sorted(ex["by_class"].items(), key=lambda kv: -kv[1]))
                rows.append(f"Input: {ex['input_vehicles']} vehicles ({mix})")
            sign("LINK", b.arm_in[key], rows, 1.1, "d9f4f1ea", 7)

    # --- camera positions (3D) ---------------------------------------------------------------------------------
    cams = root.find("cameraPositions")
    if cams is None:
        cams = _sub(root, "cameraPositions")
    cxs = [L.center(n)[0] for n in b.junctions]
    cys = [L.center(n)[1] for n in b.junctions]
    cx, cy = sum(cxs) / len(cxs), sum(cys) / len(cys)
    span = max(max(cxs) - min(cxs), max(cys) - min(cys), 200)
    c_no = 1
    cam = _sub(cams, "cameraPosition", extentY=_fmt(span * 1.2), fov="45", graphicsMode="3D", name="Corridor overview",
               no=c_no, pedNo="0", pitchAngle="90", rollAngle="0", vehNo="0", yawAngle="90")
    _sub(cam, "coord", x=_fmt(cx), y=_fmt(cy), z=_fmt(span * 1.25))
    for name in b.junctions:
        c_no += 1
        c = L.center(name)
        view = _unit((c[0] - cx, c[1] - cy)) if math.dist(c, (cx, cy)) > 1 else (0.0, 1.0)
        pos = _add(c, _mul(view, -70.0))
        cam = _sub(cams, "cameraPosition", extentY="120", fov="45", graphicsMode="3D", name=f"{name} (3D)", no=c_no,
                   pedNo="0", pitchAngle="38", rollAngle="0", vehNo="0", yawAngle=_fmt(_ang(view), 1))
        _sub(cam, "coord", x=_fmt(pos[0]), y=_fmt(pos[1]), z="55")

    b.manifest.setdefault("notes", []).append(
        f"Road design: {strips.count} visual elements (medians/centre lines, footpaths, junction surfaces, stop lines), "
        f"{pm_no - 1} pavement markings (zebra crossings, lane arrows), {t_no - 1} 3D signal masts, "
        f"{i_no - 1} information signs, {c_no} camera views")


def write_layout(b, out_dir, model_name):
    """Styled .layx next to the .inpx (Vissim loads it automatically)."""
    src = os.path.join(os.path.dirname(b.cfg["vissim_defaults_inpx"]), "defaults.layx")
    if not os.path.exists(src):
        return None
    tree = ET.parse(src)
    root = tree.getroot()
    L = b.layout
    pts = [L.center(n) for n in b.junctions]
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    zoom = float(b.cfg.get("visuals", {}).get("layout_zoom2D", 0.0))
    cx0, cy0 = cx, cy
    if not zoom:
        # zoom2D ~ metres per screen pixel: fit the whole modelled network (incl. approaches) into the editor
        xs = [p[0] for lk in b.links.values() for p in (lk.get("start"), lk.get("end")) if p]
        ys = [p[1] for lk in b.links.values() for p in (lk.get("start"), lk.get("end")) if p]
        if xs:
            cx, cy = (max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0
            m_per_px = max((max(xs) - min(xs)) / 1450.0, (max(ys) - min(ys)) / 860.0) * 1.08
            zoom = m_per_px / 0.1752      # calibrated on Vissim 2026: 1 zoom2D unit = 0.1752 m per screen pixel
            # coord2D is the lower-left corner of the view: shift so the network is centred
            cx0, cy0 = cx - 1450.0 * m_per_px / 2.0, cy - 860.0 * m_per_px / 2.0
    hide = ("dataCollectionPointGPars", "vehicleInputGPars", "vehicleRoutingDecisionGPars", "desiredSpeedDecisionGPars",
            "vehicleTravelTimeMeasurementsGPars", "queueCounterGPars", "detectorGPars", "nodeGPars", "sectionGPars",
            "vehAttrDecGPars", "reducedSpeedAreaGPars", "priorityRulesGPars", "stopSignGPars", "conflictAreaGPars")
    for nel in root.find("networkEditorLayouts"):
        cam = nel.find("camera")
        if cam is not None:
            cam.set("coord2DX", _fmt(cx0))
            cam.set("coord2DY", _fmt(cy0))
            cam.set("coord3DX", _fmt(cx))
            cam.set("coord3DY", _fmt(cy - 250))
            cam.set("coord3DZ", "320")
            cam.set("pitchAngle", _fmt(math.radians(55), 6))
            cam.set("yawAngle", _fmt(math.radians(90), 6))
            if zoom:
                cam.set("zoom2D", _fmt(zoom, 6))
        gp = nel.find("gParSet")
        if gp is None:
            continue
        for el in gp:
            t = el.tag
            if t in hide:
                el.set("objectVisibility", "false")
            elif t == "baseGPars":
                el.set("backgroundColor", LAND)
                # georeferenced (north-up) networks show the live background map; rotated ones cannot. With the
                # true-scale satellite image (map_background.py) the Mercator map is off: it drifts from the links
                el.set("showMap", "true" if (getattr(b, "georeferenced", False)
                                             and not getattr(b, "satellite_background", False)) else "false")
                el.set("showSimTmLabel", "true")
                el.set("simTmLabelColor", "ff2b2f36")
                el.set("simTmLabelFontSize", "12")
                el.set("simTmLabelPos", "TOPLEFT")
            elif t == "linkGPars":
                el.set("drawingMode", "DISPLAYTYPE")
                el.set("borderLineStyle", "NOLINE")
                el.set("connectorBorderLineStyle", "NOLINE")
                el.set("connectorFillColor", JUNCTION)
                el.set("fillColor", ASPHALT)
                el.set("laneMarkingColor", "ffededea")
                el.set("laneMarkingWidth", "0.15")
                el.set("labelVisibility", "true")
                el.set("labelAttribute", "NAME")
                el.set("labelColor", "ff1d2025")
                el.set("labelBackgrColor", "d9f7f5ef")
                el.set("labelFontSize", "2")
            elif t == "pavementMarkingGPars":
                el.set("lineColor", "fff2f2ee")
            elif t == "gPars3D":
                el.set("showMap", "false")
                el.set("landColor", "ffc9cdb8")
                el.set("skyColor", "ffa9cfe8")
                el.set("buildingColor", "ffe6e3db")
    # open on the Network Editor tab instead of the Start Page
    for pane in root.iter("dockableChildPane"):
        key = pane.get("keyText", "")
        if key.startswith("Start page"):
            pane.set("isSelectedTab", "false")
        elif key.startswith("Network Editor"):
            pane.set("isSelectedTab", "true")
    ET.indent(tree, space="\t")
    path = os.path.join(out_dir, f"{model_name}.layx")
    tree.write(path, encoding="UTF-8", xml_declaration=True)
    return path
