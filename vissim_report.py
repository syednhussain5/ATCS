"""
vissim_report.py
=============================================================================
Self-contained HTML report (results/report.html) for one Vissim run:

  1. run summary
  2. input files (junction info, ATCS traffic + stage files, settings) and how
     the simulation uses them
  3. output files
  4. method and parameters (capacity from road width, PCU, LOS, free left,
     time base, demand, driving behaviour) with sources
  5. junction inputs (geometry, free left, recorded data)
  6. junction results (overall + every stage)
  7. corridor results (cumulative, per direction, legs)
  8. free-left turns (pedestrians only if they were simulated)
  9. validation (Vissim discharge vs width-based saturation flow, vehicle match,
     recorded vs simulated demand, oversaturation)
 10. network map, model notes and data checks, references
=============================================================================
"""

import os
import html
import math
import json
from datetime import datetime, timezone, timedelta

LOS_COLOR = {"A": "#1a9850", "B": "#66bd63", "C": "#c9d84a", "D": "#fdb94e", "E": "#f46d43", "F": "#d73027", None: "#9aa0a6"}
CLASSES = ["two_wheeler", "car", "auto", "bus", "truck"]
CLASS_LABEL = {"two_wheeler": "2W", "car": "Car", "auto": "Auto", "bus": "Bus", "truck": "Truck"}
IST = timezone(timedelta(hours=5, minutes=30))

OUTPUT_FILES = [
    ("results/simulation_results.json", "Clean results: junctions (overall metrics + each stage) and corridors (cumulative, per direction, legs)"),
    ("results/report.html", "This report"),
    ("results/network_editor.html", "Vissim-style 3D replay of the run on the Nagpur map, free-left vehicles highlighted (open in a browser)"),
    ("results/vissim_kpis.json", "Full metric set incl. diagnostics and notes per value"),
    ("results/comparison.csv", "Recorded ATCS data vs Vissim per stage (spreadsheet)"),
    ("results/atcs_payloads/*.json", "ATCS 'simulation-data' payloads rebuilt from the simulated vehicles and signals"),
    ("results/viewer_data.json", "Data of the 3D viewer"),
    ("nagpur_atcs.inpx", "PTV Vissim network generated from the inputs (open it in Vissim)"),
    ("nagpur_atcs.layx", "Vissim layout (3D view, camera positions, styling)"),
    ("sc*_*.sig", "Signal programs (Vissig) replaying the recorded ATCS stage timings"),
    ("model_manifest.json", "Everything the builder generated: links, detectors, signals, demand, time base, inputs"),
    ("input_*.json", "Copies of the ATCS traffic files that were simulated"),
    ("nagpur_atcs_*.lsa", "Vissim output: signal changes"),
    ("nagpur_atcs_*.mer", "Vissim output: data collection points (entries, ATCS zone, stop line)"),
    ("nagpur_atcs_*.rsr", "Vissim output: travel times (movements, free-left slips, corridor legs, corridor routes)"),
    ("nagpur_atcs_*.fzp", "Vissim output: vehicle record (every vehicle, every second, position and heading)"),
    ("nagpur_atcs.results/*.db", "Vissim output: results database (queue counters, delay measurements, network performance)"),
    ("nagpur_atcs_*.err", "Vissim messages (e.g. vehicles that could not enter: demand above capacity)"),
]

REFERENCES = [
    ("Indo-HCM 2017", "Indian Highway Capacity Manual, CSIR-Central Road Research Institute, New Delhi - urban signalised "
                      "intersections: width-based saturation flow and dynamic PCU", "https://crridom.gov.in/"),
    ("IRC:SP:41-1994", "Guidelines for the Design of At-Grade Intersections in Rural and Urban Areas (S = 525 w cross-check)", None),
    ("IRC:103-2012", "Guidelines for Pedestrian Facilities - design crossing speed 0.95 m/s (15th percentile), zebra width 2-4 m",
     "https://law.resource.org/pub/in/bis/irc/irc.gov.in.103.2012.pdf"),
    ("HCM 6th ed.", "Highway Capacity Manual, TRB - signalised intersection LOS (control delay), urban street LOS, "
                    "arrival type, effective green (start-up lost time 2 s, extension 2 s)", None),
    ("OpenStreetMap", "Junction positions, road centrelines, slip roads (ODbL, via Overpass API)", "https://www.openstreetmap.org/"),
    ("Esri World Imagery", "Zebra crossings and channelised free-left slip lanes (visual check, zoom 19)",
     "https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9"),
    ("PTV Vissim 2026", "Microscopic traffic simulation (Wiedemann 74, lateral behaviour for mixed traffic)", "https://www.ptvgroup.com/"),
]


def e(v):
    return html.escape("" if v is None else str(v))


def num(v, nd=0, dash="–"):
    if v is None or v == "":
        return dash
    try:
        return f"{float(v):,.{nd}f}"
    except (TypeError, ValueError):
        return e(v)


def los_badge(los):
    if not los:
        return "–"
    fg = "#111" if los in ("C", "D") else "#fff"
    return f'<span class="los" style="background:{LOS_COLOR.get(los)};color:{fg}">{e(los)}</span>'


def rotate(p, deg):
    r = math.radians(deg)
    return (p[0] * math.cos(r) - p[1] * math.sin(r), p[0] * math.sin(r) + p[1] * math.cos(r))


def ist(epoch_ms, fmt="%d %b %Y %H:%M:%S"):
    return datetime.fromtimestamp(epoch_ms / 1000.0, tz=IST).strftime(fmt) if epoch_ms else "–"


def fsize(n):
    if n is None:
        return "–"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024.0


def network_svg(manifest, kpis):
    links = manifest.get("links", {})
    rot = -float(manifest.get("rotation_deg", 0.0))  # back to north-up
    arm_in = {v: k for k, v in (manifest.get("arm_in") or {}).items()}
    los_of = {f"{j}|{s}": sd.get("los") for j, jd in kpis["junctions"].items() for s, sd in jd["stages"].items()}
    segs, pts = [], []
    for no, lk in links.items():
        if "start" not in lk or "end" not in lk or lk.get("kind") in ("visual", "crosswalk"):
            continue
        poly = [rotate(q, rot) for q in (lk.get("pts") or [lk["start"], lk["end"]])]
        pts += poly
        segs.append((int(no), lk, poly))
    if not pts:
        return ""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    W = 760
    scale = (W - 60) / max(maxx - minx, maxy - miny, 1)
    H = int((maxy - miny) * scale + 60)
    tx = lambda p: (30 + (p[0] - minx) * scale, H - 30 - (p[1] - miny) * scale)  # noqa: E731
    out = [f'<svg viewBox="0 0 {W} {H}" class="map" role="img" aria-label="Network map, north up">']
    for no, lk, poly in sorted(segs, key=lambda s: s[1].get("kind") != "connector"):
        d = " ".join(f"{x:.1f},{y:.1f}" for x, y in (tx(q) for q in poly))
        if lk.get("kind") == "connector":
            fl = "FREE LEFT" in (lk.get("name") or "")
            out.append(f'<polyline points="{d}" fill="none" stroke="{"#7b61ff" if fl else "var(--line-soft)"}" '
                       f'stroke-width="{2.2 if fl else 0.8}"><title>{e(lk.get("name"))}</title></polyline>')
            continue
        arm = arm_in.get(no)
        los = los_of.get(arm) if arm else None
        col = LOS_COLOR.get(los) if arm else "var(--line)"
        out.append(f'<polyline points="{d}" fill="none" stroke="{col}" stroke-width="{6 if arm else 3}" stroke-linecap="round" '
                   f'stroke-linejoin="round"><title>{e(lk.get("name"))}{" - LOS " + los if los else ""}</title></polyline>')
    ends = {}
    for arm, no in (manifest.get("arm_in") or {}).items():
        lk = links.get(str(no))
        if lk and "end" in lk:
            ends.setdefault(arm.split("|")[0], []).append(tx(rotate(lk["end"], rot)))
    for j, ps in ends.items():
        cx, cy = sum(p[0] for p in ps) / len(ps), sum(p[1] for p in ps) / len(ps)
        jl = kpis["junctions"].get(j, {}).get("los")
        out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="11" fill="{LOS_COLOR.get(jl)}" stroke="var(--card)" stroke-width="2"/>')
        out.append(f'<text x="{cx + 13:.1f}" y="{cy - 10:.1f}" class="lbl">{e(j)}</text>')
    out.append(f'<text x="{W - 40}" y="28" class="lbl">N ↑</text></svg>')
    return "".join(out)


CSS = """
:root{--bg:#f6f6f4;--card:#fff;--text:#1d1d1f;--muted:#66666c;--line:#8a8f98;--line-soft:#c9ccd1;--border:#e2e2df;
--warn-bg:#fff4e5;--warn:#a85400;--accent:#1f5fbf;--hd:#eef1f6}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#16171a;--card:#1f2024;--text:#ececef;--muted:#a0a3aa;
--line-soft:#4a4d55;--border:#2e3036;--warn-bg:#3a2a14;--warn:#ffb866;--accent:#8fb0ff;--hd:#262a31}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif}
main{max-width:1240px;margin:0 auto;padding:24px 16px 64px}h1{font-size:23px;margin:0 0 4px}
h2{font-size:18px;margin:34px 0 10px;padding-bottom:4px;border-bottom:2px solid var(--border)}h3{font-size:15px;margin:18px 0 6px}
.sub{color:var(--muted)}.card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:14px 16px;margin:10px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}.kpi .v{font-size:22px;font-weight:650}
.kpi .l{color:var(--muted);font-size:12px}
table{border-collapse:collapse;width:100%;font-size:12.5px;font-variant-numeric:tabular-nums}
th,td{padding:5px 7px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap;vertical-align:top}
th{color:var(--muted);font-weight:600;background:var(--hd)}td.l,th.l{text-align:left}td.w{white-space:normal;min-width:220px}
tr.grp td{background:var(--hd);font-weight:600}.scroll{overflow-x:auto}
.los{display:inline-block;min-width:22px;text-align:center;border-radius:4px;font-weight:700;padding:0 4px}
.warn{background:var(--warn-bg);border-color:var(--warn)}.warn b{color:var(--warn)}
.tag{display:inline-block;padding:0 6px;border-radius:4px;font-size:11px;border:1px solid var(--border);color:var(--muted)}
.fl{color:#7b61ff;font-weight:600}.map{width:100%;height:auto;max-height:660px}
.lbl{font-size:16px;fill:var(--text);font-weight:600;paint-order:stroke;stroke:var(--card);stroke-width:4px}
ul{margin:6px 0;padding-left:20px}li{margin:3px 0}small,.small{color:var(--muted);font-size:12px}
code{font-family:Consolas,monospace;font-size:12px;background:var(--hd);padding:1px 4px;border-radius:3px}
.flow{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}.flow .card{margin:0}
.flow b{display:block;margin-bottom:4px}nav a{color:var(--accent);margin-right:12px;text-decoration:none}
@media print{body{background:#fff}.card{break-inside:avoid}nav{display:none}}
"""


def free_left_summary(m):
    """Which junctions of the run have free-left slips (junction_info.json free_left, via the manifest) and which do not."""
    slips, none = [], []
    for name, jd in (m.get("junction_details") or {}).items():
        fl = [f"{s}→{st.get('free_left_to_stage')}" for s, st in (jd.get("stages") or {}).items() if st.get("free_left")]
        if fl:
            slips.append(f"{e(name)}: {', '.join(fl)}")
        else:
            none.append(e(name))
    return ((("Free-left slips: " + "; ".join(slips) + ". ") if slips else "No junction of this run has a free-left slip. ")
            + (f"Junctions without a slip lane ({', '.join(none)}) turn left with their stage's green." if none else ""))


def build_report(model_dir, kpis, manifest, clean=None):
    m = manifest
    sc = m.get("scenario") or {}
    tb = m.get("time_base") or {}
    jdet = m.get("junction_details") or {}
    observed = m.get("observed") or {}
    demand = m.get("demand") or {}
    pcu = m.get("pcu_factors") or {}
    cap = m.get("capacity") or {}
    inputs = m.get("inputs") or {}
    net = kpis.get("network") or {}
    clean = clean or {}
    cj = {j["junction_name"]: j for j in clean.get("junctions", [])}
    run_id = os.path.basename(os.path.abspath(model_dir))
    h = []
    h.append(f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>Vissim Run Report</title><style>{CSS}</style></head><body><main>")
    h.append(f"<h1>{e(sc.get('scenario_name') or 'Vissim simulation')}</h1>")
    rec_day = ist(tb.get("t0_epoch_ms"), "%d %b %Y") if tb.get("t0_epoch_ms") else "–"
    h.append(f"<div class='sub'>Run <b>{e(run_id)}</b> · network <b>{e((m.get('run') or {}).get('network') or sc.get('corridor_id') or 'all')}</b> · "
             f"ATCS data of {rec_day} · PTV Vissim 2026 {'(Student)' if m.get('license_type') == 'student' else ''} · "
             f"generated {datetime.now(tz=IST).strftime('%d %b %Y %H:%M')} IST</div>")
    peds_on = bool(m.get("pedestrians"))
    h.append("<nav style='margin:10px 0'><a href='#inputs'>Inputs</a><a href='#outputs'>Outputs</a><a href='#method'>Method</a>"
             "<a href='#jin'>Junction inputs</a><a href='#jres'>Junction results</a><a href='#cres'>Corridors</a>"
             "<a href='#freeleft'>Free left</a>" + ("<a href='#peds'>Pedestrians</a>" if peds_on else "") +
             "<a href='#valid'>Validation</a><a href='#notes'>Notes</a></nav>")

    # ---------------- 1. summary
    npf = net.get("vissim_network_performance") or {}
    thr = sum(jd.get("throughput_vph") or 0 for jd in kpis["junctions"].values())
    h.append("<div class='kpis'>")
    tiles = [(f"{num(net.get('avg_control_delay_s'), 1)} s", "Average control delay (all approaches)"),
             (los_badge(net.get("los")), "Network LOS (HCM, control delay)"),
             (num(thr), f"Throughput veh/h ({len(kpis['junctions'])} junctions)"),
             (num(npf.get("avg_speed_kmh"), 1) + " km/h", "Average speed in the network"),
             (num(net.get("latent_vehicles_total")), "Vehicles unable to enter (demand > capacity)")]
    for cid, c in (kpis.get("corridors") or {}).items():
        cu = c.get("cumulative") or {}
        tiles.append((f"{num(cu.get('avg_travel_time_s'), 0)} s {los_badge(cu.get('los'))}", f"Corridor {cid}: travel time (both directions)"))
    for v, l in tiles:
        h.append(f"<div class='card kpi'><div class='v'>{v}</div><div class='l'>{e(l)}</div></div>")
    h.append("</div>")
    bott = (net.get("bottleneck") or {}).get("highest_vc_approach")
    if bott:
        h.append(f"<div class='card'>Critical approach: <b>{e(bott['junction'])} {e(bott['stage'])}</b> with v/c "
                 f"<b>{num(bott['vc_ratio'], 2)}</b>. Highest junction delay: "
                 f"<b>{e(((net.get('bottleneck') or {}).get('highest_delay_junction') or {}).get('junction'))}</b>.</div>")

    # ---------------- 2. inputs
    h.append("<h2 id='inputs'>1 · Input files and how the simulation uses them</h2>")
    h.append("<div class='flow'>"
             "<div class='card'><b>① Junction info file</b><small>junction_info.json – one entry per junction: position, "
             "stages (one stage = one approach), approach direction, road name, lanes, kerb-to-kerb and stop-line widths, "
             "median, free-left slip lane; plus the roads between junctions (length, width, speed limit).</small></div>"
             "<div class='card'><b>② Traffic + stage file per junction</b><small>ATCS 'simulation-data' JSON (e.g. gpo.json): "
             "stage start/end times of every cycle and every vehicle detected on each approach with its zone entry time and "
             "class (2W, car, auto, bus, truck).</small></div>"
             "<div class='card'><b>③ Model build</b><small>Links and lanes from the widths on the real OpenStreetMap road "
             "alignment; signal programs replay the recorded stage timings; every recorded vehicle enters at its recorded "
             "time; free-left slip lanes bypass the signal.</small></div>"
             "<div class='card'><b>④ Vissim run → results</b><small>Vissim simulates every vehicle; the parser measures demand, "
             "queues, delays, stops, green use and corridor trips on the simulated vehicles. Capacity = width-based "
             "saturation flow × measured green / cycle.</small></div></div>")
    rows = []
    ji = inputs.get("junction_info") or {}
    if ji:
        rows.append(("Junction info", ji))
    if inputs.get("junction_info_osm_enriched"):
        rows.append(("Junction info + OSM checks", inputs["junction_info_osm_enriched"]))
    for j, tf in (inputs.get("traffic_files") or {}).items():
        rows.append((f"Traffic + stage file · {j}", tf))
    for tf in inputs.get("stage_timing_reports") or []:
        rows.append(("Stage timing report", tf))
    if inputs.get("scenario"):
        rows.append(("Scenario", inputs["scenario"]))
    if inputs.get("config"):
        rows.append(("Settings", inputs["config"]))
    h.append("<div class='card scroll'><table><tr><th class='l'>Input</th><th class='l'>File</th><th class='l'>Content</th>"
             "<th class='l'>Recorded window (IST)</th><th>Cycles</th><th>Vehicles</th><th>Size</th><th class='l'>SHA-256</th></tr>")
    for label, f in rows:
        win = (f"{ist(f.get('window_start_ms'), '%H:%M:%S')} – {ist(f.get('window_end_ms'), '%H:%M:%S')} ({num(f.get('window_s'), 0)} s)"
               if f.get("window_start_ms") else "")
        h.append(f"<tr><td class='l'><b>{e(label)}</b></td><td class='l w'><code>{e(f.get('path') or f.get('source'))}</code></td>"
                 f"<td class='l w'>{e(f.get('role'))}</td><td class='l'>{win}</td><td>{num(f.get('cycles')) if f.get('cycles') else ''}</td>"
                 f"<td>{num(f.get('vehicles')) if f.get('vehicles') else ''}</td><td>{fsize(f.get('size_bytes'))}</td>"
                 f"<td class='l'><code>{e(f.get('sha256') or '')}</code></td></tr>")
    h.append("</table><small>The traffic files are also copied into the run folder (<code>input_*.json</code>) so the run can be "
             "reproduced exactly.</small></div>")

    # ---------------- 3. outputs
    h.append("<h2 id='outputs'>2 · Output files</h2><div class='card scroll'><table><tr><th class='l'>File</th><th class='l'>Content</th><th>Size</th></tr>")
    import glob as _g
    for pat, desc in OUTPUT_FILES:
        files = sorted(_g.glob(os.path.join(model_dir, pat)))
        size = sum(os.path.getsize(f) for f in files) if files else None
        shown = pat if len(files) != 1 else os.path.relpath(files[0], model_dir).replace("\\", "/")
        if pat == "results/report.html":
            size = None
        h.append(f"<tr><td class='l'><code>{e(shown)}</code>{f' <small>({len(files)} files)</small>' if len(files) > 1 else ''}</td>"
                 f"<td class='l w'>{e(desc)}</td><td>{fsize(size) if size else ('–' if not files and pat != 'results/report.html' else '')}</td></tr>")
    h.append("</table></div>")

    # ---------------- 4. method & parameters
    h.append("<h2 id='method'>3 · Method and parameters</h2>")
    wins = tb.get("junction_eval_windows_s") or {}
    h.append("<div class='card'><h3>Time base</h3><ul>"
             f"<li>Simulated period <b>{num(tb.get('sim_period_s'))} s</b> (Student licence limit 600 s): warm-up <b>{num(tb.get('warmup_s'))} s</b>, "
             f"recorded window, then the signals keep cycling until queued vehicles have left.</li>"
             f"<li>Demand mode <b>{e(tb.get('demand_mode'))}</b>: " + e({
                 "continuous": "every recorded vehicle enters at the network boundary at its recorded time (class and time from the "
                               "traffic file) and drives through the network; approaches between junctions are fed by the upstream "
                               "junction, any recorded vehicles the upstream junction cannot deliver enter at the start of the road",
                 "exact": "every approach receives exactly its recorded vehicles; the roads between junctions are split",
                 "flow": "hourly flows"}.get(tb.get("demand_mode"), "")) + "</li>"
             "<li>Each junction is evaluated over <b>its own recorded window</b>:<ul>" +
             "".join(f"<li>{e(j)}: simulation {num(w[0], 0)}–{num(w[1], 0)} s = "
                     f"{ist((tb.get('per_junction_t0_ms') or {}).get(j, tb.get('t0_epoch_ms')) + (w[0] - tb.get('warmup_s', 0)) * 1000, '%H:%M:%S')}–"
                     f"{ist((tb.get('per_junction_t0_ms') or {}).get(j, tb.get('t0_epoch_ms')) + (w[1] - tb.get('warmup_s', 0)) * 1000, '%H:%M:%S')} IST</li>"
                     for j, w in wins.items()) + "</ul></li></ul></div>")
    h.append("<div class='card'><h3>Capacity – from road width only (Indo-HCM 2017)</h3>"
             "<p>Saturation flow <code>S = w × USF₀(w) × f_bb × f_br × f_is</code> PCU/h of green, with "
             "<code>USF₀ = 630</code> (w &lt; 7 m), <code>1140 − 60·w</code> (7–10.5 m), <code>500</code> (w &gt; 10.5 m) PCU/h per metre. "
             f"<code>w</code> = usable approach width at the stop line = (stop-line road width − {num(cap.get('median_width_m'), 1)} m median, "
             f"or {num(cap.get('centre_line_width_m'), 1)} m centre line) / 2. Factors: bus blockage {num(cap.get('bus_blockage_factor'), 2)}, "
             f"right-turn blockage {num(cap.get('right_turn_blockage_factor'), 2)} (split phasing: right turns are unopposed), "
             f"initial surge {num(cap.get('initial_surge_factor'), 2)}.</p>"
             "<p>Capacity <code>c = S × g / C</code>: the green <code>g</code> and cycle <code>C</code> of every stage are measured from "
             f"Vissim's signal output; effective green = displayed green + {num(cap.get('green_extension_s'), 0)} s extension − "
             f"{num(cap.get('startup_lost_time_s'), 0)} s start-up lost time (HCM defaults). v/c = Vissim demand (PCU/h, "
             "free-left traffic excluded) / c. The IRC:SP:41 value 525·w is listed as a cross-check.</p></div>")
    h.append("<div class='card'><h3>Passenger car units (Indo-HCM 2017 dynamic PCU, urban signalised intersections)</h3><table style='width:auto'><tr>" +
             "".join(f"<th>{CLASS_LABEL.get(c, c)}</th>" for c in CLASSES) + "</tr><tr>" +
             "".join(f"<td>{num(pcu.get(c), 1)}</td>" for c in CLASSES) + "</tr></table></div>")
    h.append("<div class='card'><h3>Metric definitions (all measured on the simulated vehicles)</h3><table>"
             "<tr><th class='l'>Metric</th><th class='l'>Definition</th></tr>" + "".join(
                 f"<tr><td class='l'><b>{a}</b></td><td class='l w'>{b}</td></tr>" for a, b in [
                     ("Demand", "vehicles entering the approach, counted at their unimpeded arrival time at the stop line, plus vehicles "
                                "that could not enter the model (Vissim 'input could not be finished')"),
                     ("Throughput", "vehicles crossing the stop line (and the free-left slip) during the window"),
                     ("Control delay", "Vissim travel time delay from 80 m upstream of the stop line (60 m from the start of a road "
                                       "between junctions) to the exit of the junction, per vehicle; lower bound if the queue is longer"),
                     ("LOS", "HCM 6: control delay A ≤10, B ≤20, C ≤35, D ≤55, E ≤80 s, F above; a stage with v/c &gt; 1 is F"),
                     ("Queue", "Vissim queue counter at the stop line (every time step): time-average and maximum back of queue"),
                     ("Stops, standstill", "Vissim delay measurement: stops per vehicle and standstill time per vehicle"),
                     ("Green utilisation", "PCU discharged during green / (saturation flow × green), capped at 100%"),
                     ("Cycle failure", "a cycle in which a vehicle that was queued at the start of green is still waiting at red"),
                     ("Arrivals on green", "share of vehicles whose unimpeded arrival at the stop line falls in the green"),
                     ("Critical v/c", "Σ(v/S) × C / Σ(effective green) over the stages of the junction"),
                     ("Corridor trip", "Vissim travel time from 80 m before the first junction to the exit of the last junction, "
                                       "through movements; legs = road after junction k to the exit of junction k+1"),
                     ("Corridor LOS", "HCM urban street: travel speed as % of free-flow speed (A &gt;80, B &gt;67, C &gt;50, D &gt;40, E &gt;30), "
                                      "F if an approach on the route has v/c &gt; 1"),
                     ("TTI / buffer index", "average travel time / free-flow travel time; (95th percentile − average) / average"),
                 ] + ([("Pedestrian wait", "Vissim travel time delay of each pedestrian on the crossing (waiting for WALK and for vehicles)")]
                      if peds_on else [])) + "</table></div>")
    pc = (m.get("pedestrians") or {}).get("config") or {}
    bounds = (demand.get("turning_ratio_bounds_by_turn") or (m.get("demand_config") or {}).get("turning_ratio_bounds_by_turn")
              or {"left": [0.05, 0.40], "through": [0.30, 0.85], "right": [0.05, 0.40]})
    h.append("<div class='card'><h3>Free-left turns</h3><ul>"
             "<li>Free-left slip lanes bypass the signal: every left-turning vehicle of such an approach leaves the kerb lane before the "
             "stop line and turns on the slip without waiting for green; where the slip joins the exit road it gives way to the traffic the "
             "signal releases onto the same lane (Vissim conflict areas). " + free_left_summary(m) + "</li>"
             "<li>How many vehicles turn left is not in the ATCS feed. The left-turn share starts at the default and is fitted so the next "
             "junction receives its recorded count, kept within realistic limits per movement: " +
             ", ".join(f"{e(t)} {v[0] * 100:.0f}–{v[1] * 100:.0f} %" for t, v in bounds.items()) +
             ". Anything the fit cannot deliver enters the next road mid-block.</li>"
             "<li>The vehicles on each slip, their share of the approach, travel time and delay are measured in Vissim (section "
             "<a href='#freeleft'>Free-left turns</a>).</li></ul></div>")
    if peds_on:
        h.append("<div class='card'><h3>Pedestrians</h3><ul>"
                 f"<li>Every arm has a zebra crossing walked in both directions ({num(pc.get('zebra_width_m'), 1)} m wide); pedestrians get "
                 f"WALK while their arm's approach is red, clearing at {num(pc.get('design_crossing_speed_mps'), 2)} m/s (IRC:103-2012).</li>"
                 f"<li>Pedestrian volume: {e(pc.get('volume_note') or '')}</li></ul></div>")
    trs = demand.get("turning_ratios") or {}
    h.append("<div class='card'><h3>Turning movements</h3><p class='small'>The ATCS feed counts vehicles per approach but not their "
             "turning movement. Turning shares start from the defaults left / through / right = "
             f"{e(json.dumps((m.get('scenario') or {}).get('demand', {}).get('turning_ratios') or 'config defaults 18 / 65 / 17 %'))} and are "
             "fitted so that the traffic sent to the next junction matches that junction's recorded count. A turning count survey "
             "would replace these assumptions (demand.turning_ratios in a scenario file).</p><div class='scroll'><table>"
             "<tr><th class='l'>Approach</th><th class='l'>Shares used (to stage)</th></tr>" +
             "".join(f"<tr><td class='l'>{e(k.replace('|', ' · '))}</td><td class='l'>{' · '.join(f'{e(s)} {v * 100:.0f}%' for s, v in sorted(t.items()))}</td></tr>"
                     for k, t in trs.items()) + "</table></div></div>")

    # ---------------- 5. junction inputs
    h.append("<h2 id='jin'>4 · Junction inputs</h2>")
    for j, jd in jdet.items():
        obs = observed.get(j) or {}
        h.append(f"<div class='card'><h3>{e(j)} <span class='tag'>{e(jd.get('junction_code'))}</span> "
                 f"<small>{num(jd.get('latitude'), 6)}, {num(jd.get('longitude'), 6)} · stage order {e(' → '.join(obs.get('stage_order', [])))} · "
                 f"stage timing: {e((m.get('stage_timing_sources') or {}).get(j, 'traffic file'))}</small></h3><div class='scroll'><table>"
                 "<tr><th class='l'>Stage</th><th class='l'>Road</th><th class='l'>Approach (label / OSM)</th><th>Lanes</th><th>Road width m</th>"
                 "<th>Stop-line width m</th><th class='l'>Median</th><th>Approach w m</th><th>S Indo-HCM PCU/h</th><th>S IRC:SP:41</th>"
                 "<th class='l'>Free left</th>" + ("<th class='l'>Zebra</th>" if peds_on else "") +
                 "<th>Recorded veh/h</th><th>Recorded PCU/h</th><th>Mean stage s</th>"
                 "<th class='l'>Mix 2W/Car/Auto/Bus/Truck %</th><th>Model lane w m</th><th>Approach modelled m</th></tr>")
        for s, sd in jd["stages"].items():
            ost = (obs.get("stages") or {}).get(s, {})
            cls = ost.get("classes") or {}
            wsec = obs.get("window_sec") or 0
            tot = sum(cls.values()) or 0
            pcu_h = sum(cls.get(c, 0) * pcu.get(c, 1.0) for c in CLASSES) / wsec * 3600 if wsec else None
            mix = "/".join(f"{100 * cls.get(c, 0) / tot:.0f}" for c in CLASSES) if tot else "–"
            dir_ = e(sd.get("approach_direction"))
            if sd.get("osm_direction") and sd.get("osm_direction") != sd.get("approach_direction"):
                dir_ += f" / <b>{e(sd.get('osm_direction'))}</b>"
            fl = (f"<span class='fl'>→ {e(sd.get('free_left_to_stage'))}</span><br><small>{e(sd.get('free_left_source'))}</small>"
                  if sd.get("free_left") else "–")
            pz = sd.get("pedestrian_crossing") or {}
            z = pz.get("marked_zebra")
            zebra = ("<td class='l'>" + ("marked" if z is True else "none" if z is False else "not visible") + "</td>") if peds_on else ""
            h.append(f"<tr><td class='l'><b>{e(s)}</b></td><td class='l'>{e(sd.get('road_name'))}</td><td class='l'>{dir_}</td>"
                     f"<td>{e(sd.get('inbound_lanes'))}</td><td>{num(sd.get('curb_to_curb_width_m'), 1)}</td><td>{num(sd.get('stopline_flare_width_m'), 1)}</td>"
                     f"<td class='l'>{'yes' if sd.get('has_median') else 'no'}</td><td>{num(sd.get('approach_width_m'), 2)}</td>"
                     f"<td><b>{num(sd.get('saturation_flow_pcu_h'))}</b></td><td>{num(sd.get('saturation_flow_irc_sp41_pcu_h'))}</td>"
                     f"<td class='l'>{fl}</td>{zebra}<td>{num(ost.get('count', 0) / wsec * 3600 if wsec else None)}</td>"
                     f"<td>{num(pcu_h)}</td><td>{num((obs.get('mean_stage_duration_s') or {}).get(s), 1)}</td><td class='l'>{mix}</td>"
                     f"<td>{num(sd.get('model_lane_width_m'), 2)}</td><td>{num(sd.get('model_approach_length_m'))}</td></tr>")
        h.append("</table></div>")
        dq = (m.get("data_quality") or {}).get(j) or []
        if dq:
            h.append("<small><b>Data checks against OpenStreetMap:</b></small><ul>" + "".join(f"<li><small>{e(x)}</small></li>" for x in dq) + "</ul>")
        h.append("</div>")

    # ---------------- 6. junction results
    h.append("<h2 id='jres'>5 · Junction results</h2>")
    h.append("<div class='card scroll'><table><tr><th class='l'>ID</th><th class='l'>Junction</th><th class='l'>Window (IST)</th><th>Demand veh/h</th>"
             "<th>Demand PCU/h</th><th>Throughput veh/h</th><th>Delay s/veh</th><th class='l'>LOS</th><th>Critical v/c</th><th>Cycle s (min–max)</th>"
             "<th>Max queue m</th><th>Stops/veh</th><th>Standstill s/veh</th><th>Cycle failures</th><th>Unable to enter</th></tr>")
    for j, jd in kpis["junctions"].items():
        c = cj.get(j, {})
        w = c.get("evaluation_window") or {}
        cl = jd.get("cycle_length_s") or {}
        h.append(f"<tr><td class='l'>{e(c.get('junction_id'))}</td><td class='l'><b>{e(j)}</b></td>"
                 f"<td class='l'>{e((w.get('start') or '')[11:19])}–{e((w.get('end') or '')[11:19])}</td><td>{num(jd.get('demand_vph'))}</td>"
                 f"<td>{num(jd.get('demand_pcu_h'))}</td><td>{num(jd.get('throughput_vph'))}</td><td>{num(jd.get('avg_control_delay_s'), 1)}</td>"
                 f"<td class='l'>{los_badge(jd.get('los'))}</td><td>{num(jd.get('critical_vc_ratio'), 2)}</td>"
                 f"<td>{num(cl.get('avg'), 1)} ({num(cl.get('min'))}–{num(cl.get('max'))})</td><td>{num(jd.get('max_queue_m'))}</td>"
                 f"<td>{num(jd.get('stops_per_vehicle'), 2)}</td><td>{num(jd.get('stopped_delay_s'), 1)}</td><td>{num(jd.get('cycle_failures'))}</td>"
                 f"<td>{num(jd.get('latent_vehicles'))}</td></tr>")
    h.append("</table></div>")
    h.append("<div class='card scroll'><table><tr><th class='l'>Junction</th><th class='l'>Stage</th><th>Recorded veh/h</th><th>Demand veh/h</th>"
             "<th>Demand PCU/h</th><th>Throughput veh/h</th><th>Green s</th><th>Amber s</th><th>Cycle s</th><th>g/C</th><th>w m</th>"
             "<th>S PCU/h</th><th>Capacity PCU/h</th><th>v/c</th><th>Delay s</th><th class='l'>LOS</th><th>Queue avg m</th><th>Queue max m</th>"
             "<th>Stops/veh</th><th>Standstill s</th><th>Green use %</th><th>Failures</th><th>AOG %</th><th>Free-left %</th><th class='l'>Notes</th></tr>")
    for j, jd in kpis["junctions"].items():
        h.append(f"<tr class='grp'><td class='l' colspan='25'>{e(j)}</td></tr>")
        for s, sd in jd["stages"].items():
            fl = " <span class='fl'>FL</span>" if sd.get("free_left") else ""
            h.append(f"<tr><td class='l'>{e(j)}</td><td class='l'><b>{e(s)}</b>{fl}</td><td>{num(sd.get('observed_arrivals_vph'))}</td>"
                     f"<td>{num(sd.get('demand_vph'))}</td><td>{num(sd.get('demand_pcu_h'))}</td><td>{num(sd.get('discharged_vph'))}</td>"
                     f"<td>{num(sd.get('green_s'), 1)}</td><td>{num(sd.get('amber_s'), 1)}</td><td>{num(sd.get('cycle_s'), 1)}</td>"
                     f"<td>{num(sd.get('green_to_cycle_ratio'), 3)}</td><td>{num(sd.get('approach_width_m'), 2)}</td>"
                     f"<td>{num(sd.get('saturation_flow_pcu_h'))}</td><td>{num(sd.get('capacity_pcu_h'))}</td><td><b>{num(sd.get('vc_ratio'), 2)}</b></td>"
                     f"<td>{num(sd.get('avg_control_delay_s'), 1)}</td><td class='l'>{los_badge(sd.get('los'))}</td>"
                     f"<td>{num(sd.get('avg_queue_m'))}</td><td>{num(sd.get('max_queue_m'))}</td><td>{num(sd.get('stops_per_vehicle'), 2)}</td>"
                     f"<td>{num(sd.get('stopped_delay_s'), 1)}</td><td>{num(sd.get('green_utilization_pct'))}</td>"
                     f"<td>{sd.get('cycle_failures', '–')}/{sd.get('cycles_evaluated', '–')}</td><td>{num(sd.get('arrivals_on_green_pct'))}</td>"
                     f"<td>{num(sd.get('free_left_share_pct'))}</td><td class='l w'><small>{e('; '.join(sd.get('notes') or []))}</small></td></tr>")
    h.append("</table><small>Recorded = ATCS traffic file. Demand, throughput, signal times, queues, delays, stops are measured in Vissim; "
             "S from the approach width (Indo-HCM 2017); capacity = S × measured effective green / measured cycle.</small></div>")

    # ---------------- 7. corridors
    h.append("<h2 id='cres'>6 · Corridor results</h2>")
    cors = kpis.get("corridors") or {}
    if not cors:
        h.append("<div class='card'>This network contains no complete corridor from vissim_config.json.</div>")
    for cid, c in cors.items():
        cu = c.get("cumulative") or {}
        h.append(f"<div class='card'><h3>{e(c.get('name'))} <span class='tag'>{e(cid)}</span></h3>"
                 f"<small>Junctions: {e(' → '.join(c.get('junctions', [])))} · window {num((c.get('window_s') or [0, 0])[0], 0)}–"
                 f"{num((c.get('window_s') or [0, 0])[1], 0)} s (common part of the junction windows)</small><div class='scroll'><table>"
                 "<tr><th class='l'>Level</th><th class='l'>From → to</th><th>Trips</th><th>Length m</th><th>Travel time s</th><th>Free-flow s</th>"
                 "<th>Delay s</th><th>Speed km/h</th><th>TTI</th><th>p95 s</th><th>Buffer idx</th><th>Stops/veh</th><th>Standstill s</th>"
                 "<th class='l'>LOS</th><th>AOG %</th><th>Green band s</th><th>Offset error s</th><th>Max queue/road</th></tr>")
        h.append(f"<tr class='grp'><td class='l'>Cumulative (both directions)</td><td class='l'></td><td>{num(cu.get('vehicles'))}</td><td></td>"
                 f"<td>{num(cu.get('avg_travel_time_s'), 1)}</td><td></td><td>{num(cu.get('avg_delay_s'), 1)}</td><td>{num(cu.get('avg_speed_kmh'), 1)}</td>"
                 f"<td>{num(cu.get('travel_time_index'), 2)}</td><td></td><td></td><td>{num(cu.get('stops_per_vehicle'), 2)}</td>"
                 f"<td>{num(cu.get('stopped_delay_s'), 1)}</td><td class='l'>{los_badge(cu.get('los'))}</td><td>{num(cu.get('arrivals_on_green_pct'))}</td>"
                 f"<td></td><td></td><td></td></tr>")
        for d in c.get("directions", []):
            t = d.get("trip") or {}
            h.append(f"<tr><td class='l'><b>{e(d['direction'])}</b></td><td class='l'>{e(d['from_junction'])} → {e(d['to_junction'])}</td>"
                     f"<td>{num(t.get('vehicles'))}</td><td>{num(t.get('distance_m'))}</td><td>{num(t.get('avg_travel_time_s'), 1)}</td>"
                     f"<td>{num(t.get('free_flow_travel_time_s'), 1)}</td><td>{num(t.get('avg_delay_s'), 1)}</td><td>{num(t.get('avg_speed_kmh'), 1)}</td>"
                     f"<td>{num(t.get('travel_time_index'), 2)}</td><td>{num(t.get('travel_time_p95_s'), 1)}</td><td>{num(t.get('buffer_index'), 2)}</td>"
                     f"<td>{num(t.get('stops_per_vehicle'), 2)}</td><td>{num(t.get('stopped_delay_s'), 1)}</td><td class='l'>{los_badge(t.get('los'))}</td>"
                     f"<td></td><td></td><td></td><td></td></tr>")
            for lg in d.get("legs", []):
                pr = lg.get("progression") or {}
                h.append(f"<tr><td class='l'>&nbsp;&nbsp;{e(lg['leg_id'])}</td><td class='l'>{e(lg['from_junction'])} → {e(lg['to_junction'])}"
                         f" <small>({e(lg.get('road_name'))})</small></td><td>{num(lg.get('vehicles'))}</td><td>{num(lg.get('road_distance_m'))}</td>"
                         f"<td>{num(lg.get('avg_travel_time_s'), 1)}</td><td>{num(lg.get('free_flow_travel_time_s'), 1)}</td><td>{num(lg.get('avg_delay_s'), 1)}</td>"
                         f"<td>{num(lg.get('avg_speed_kmh'), 1)}</td><td>{num(lg.get('travel_time_index'), 2)}</td><td>{num(lg.get('travel_time_p95_s'), 1)}</td>"
                         f"<td>{num(lg.get('buffer_index'), 2)}</td><td>{num(lg.get('stops_per_vehicle'), 2)}</td><td>{num(lg.get('stopped_delay_s'), 1)}</td>"
                         f"<td class='l'>{los_badge(lg.get('los'))}</td><td>{num(lg.get('arrivals_on_green_pct'))}</td><td>{num(pr.get('avg_bandwidth_s'), 1)}</td>"
                         f"<td>{num(pr.get('avg_offset_error_s'), 1)}</td><td>{num(lg.get('max_queue_storage_ratio'), 2)}</td></tr>")
            path = " · ".join(f"{p['junction']} {p['stage'] or ''} {num(p.get('avg_control_delay_s'), 0)} s" for p in d.get("junctions_passed", []))
            notes = "; ".join(d.get("notes") or [])
            h.append(f"<tr><td class='l' colspan='18'><small>Delay at the junctions passed: {e(path)}{' · ' + e(notes) if notes else ''}</small></td></tr>")
        h.append("</table></div></div>")

    # ---------------- 8. free-left turns (and pedestrians, only when they were simulated)
    h.append("<h2 id='freeleft'>7 · Free-left turns</h2><div class='card scroll'><table><tr><th class='l'>Junction</th>"
             "<th class='l'>Free left</th><th class='l'>From (approach)</th><th class='l'>To (exit)</th><th class='l'>Type · source</th>"
             "<th>Vehicles</th><th>veh/h</th><th>Share of approach %</th><th>Left-turn share used %</th><th>Travel time s</th>"
             "<th>Delay s</th></tr>")
    any_fl = False
    for j, jd in kpis["junctions"].items():
        det = (jdet.get(j) or {}).get("stages") or {}
        for s, sd in jd["stages"].items():
            fd = sd.get("free_left_detail")
            if not fd:
                continue
            any_fl = True
            src = det.get(s) or {}
            h.append(f"<tr><td class='l'><b>{e(j)}</b></td><td class='l'><span class='fl'>{e(s)} → {e(fd['to_stage'])}</span></td>"
                     f"<td class='l'>{e(src.get('road_name'))}</td><td class='l'>{e((det.get(fd['to_stage']) or {}).get('road_name'))}</td>"
                     f"<td class='l w'><small>{e(src.get('free_left_type'))} · {e(src.get('free_left_source'))}</small></td>"
                     f"<td>{num(fd.get('vehicles'))}</td><td>{num(fd.get('veh_h'))}</td><td>{num(fd.get('share_pct'), 1)}</td>"
                     f"<td>{num(fd.get('turning_share_used_pct'), 1)}</td><td>{num(fd.get('avg_travel_time_s'), 1)}</td>"
                     f"<td>{num(fd.get('avg_delay_s'), 1)}</td></tr>")
    if not any_fl:
        h.append("<tr><td class='l' colspan='11'>No free-left slip lane in this network.</td></tr>")
    h.append("</table><small>Every left-turning vehicle of these approaches uses the slip and does not wait for green. Vehicles, share, "
             "travel time (from 80 m before the stop line to the exit) and delay are measured in Vissim; the left-turn share itself is "
             "fitted (the ATCS feed has no turning counts).</small></div>")
    if peds_on:
        h.append("<h2 id='peds'>Pedestrians</h2><div class='card scroll'><table><tr><th class='l'>Junction</th><th class='l'>Arm</th>"
                 "<th>Crossing m</th><th class='l'>Marked zebra</th><th>Clearance s</th><th>Walk time s/h</th><th>Input ped/h</th>"
                 "<th class='l'>Volume</th><th>Crossed</th><th>Ped/h</th><th>Wait avg s</th><th>Wait max s</th></tr>")
        for j, pk in (kpis.get("pedestrians") or {}).items():
            for s, p in (pk.get("crossings") or {}).items():
                z = p.get("marked_zebra")
                h.append(f"<tr><td class='l'>{e(j)}</td><td class='l'>{e(s)}</td><td>{num(p.get('crossing_length_m'), 1)}</td>"
                         f"<td class='l'>{'yes' if z is True else 'no' if z is False else 'not visible'}</td><td>{num(p.get('clearance_s'), 1)}</td>"
                         f"<td>{num(p.get('walk_time_per_hour_s'))}</td><td>{num(p.get('volume_input_pph'))}</td><td class='l'>{e(p.get('volume_source'))}</td>"
                         f"<td>{num(p.get('pedestrians_crossed'))}</td><td>{num(p.get('pedestrians_per_hour'))}</td><td>{num(p.get('avg_wait_s'), 1)}</td>"
                         f"<td>{num(p.get('max_wait_s'), 1)}</td></tr>")
        h.append("</table></div>")

    # ---------------- 9. validation
    h.append("<h2 id='valid'>8 · Validation</h2>")
    dv = net.get("discharge_validation") or {}
    rows = [(j, s, sd) for j, jd in kpis["junctions"].items() for s, sd in jd["stages"].items() if sd.get("vissim_discharge_pcu_h")]
    h.append("<div class='card'><h3>Vissim queue discharge vs width-based saturation flow</h3>"
             f"<p>On approaches with standing queues Vissim discharged at <b>{num(dv.get('vissim_discharge_to_width_saturation_ratio'), 2)} ×</b> "
             f"the Indo-HCM width-based saturation flow ({dv.get('approaches_with_standing_queues', 0)} approaches, HCM field method: "
             "headways from the 4th queued vehicle). Values near 1 mean the simulated vehicles use the road width the way the Indian manual "
             "expects.</p><div class='scroll'><table><tr><th class='l'>Approach</th><th>Width m</th><th>S Indo-HCM</th><th>Vissim discharge</th><th>Ratio</th></tr>" +
             "".join(f"<tr><td class='l'>{e(j)} {e(s)}</td><td>{num(sd.get('approach_width_m'), 2)}</td><td>{num(sd.get('saturation_flow_pcu_h'))}</td>"
                     f"<td>{num(sd.get('vissim_discharge_pcu_h'))}</td><td>{num(sd['vissim_discharge_pcu_h'] / sd['saturation_flow_pcu_h'], 2) if sd.get('saturation_flow_pcu_h') else '–'}</td></tr>"
                     for j, s, sd in rows) + "</table></div></div>")
    vm = kpis.get("vehicle_match")
    if vm:
        t = vm["totals"]
        h.append("<div class='card'><h3>Recorded vehicles vs vehicles in Vissim</h3>"
                 f"<p>Recorded vehicles entering at the network boundary: <b>{num(t['input_vehicles'])}</b>; seen by Vissim at the ATCS detection "
                 f"zones (60 m before the stop line): <b>{num(t['vissim_vehicles'])}</b> ({num(t['match_pct'], 1)}% matched by approach and class, "
                 f"median timing offset {num(t['median_time_offset_s'], 1)} s – larger offsets mean queues upstream of the zone)."
                 + (f" Approaches between junctions: recorded <b>{num(t.get('internal_recorded_vehicles'))}</b>, Vissim "
                    f"<b>{num(t.get('internal_vissim_vehicles'))}</b>." if t.get("internal_recorded_vehicles") else "") +
                 "</p><div class='scroll'><table><tr><th class='l'>Approach</th><th class='l'>Source</th><th>Recorded</th><th>Vissim</th>" +
                 "".join(f"<th>{CLASS_LABEL[c]} rec / sim</th>" for c in CLASSES) + "<th>Mid-block veh/h</th></tr>")
        for r in vm["rows"]:
            cells = "".join(f"<td>{r['classes'].get(c, {}).get('input', '') } / {r['classes'].get(c, {}).get('vissim', '')}</td>"
                            if r["classes"] else "<td></td>" for c in CLASSES)
            h.append(f"<tr><td class='l'>{e(r['approach'].replace('|', ' · '))}</td><td class='l'><small>{e(r.get('kind'))}</small></td>"
                     f"<td>{num(r['input_total'])}</td><td>{num(r['vissim_total'])}</td>{cells}<td>{num(r.get('midblock_input_vph'))}</td></tr>")
        h.append("</table></div></div>")
    latent = kpis.get("latent_demand") or {}
    if latent:
        h.append("<div class='card warn'><b>Oversaturation</b><ul>" + "".join(
            f"<li><b>{e(arm.replace('|', ' '))}</b>: {n} recorded vehicles could not enter the model before the end of the run – the "
            f"approach's capacity is below the recorded demand. They are counted in the demand (v/c).</li>"
            for arm, n in sorted(latent.items(), key=lambda kv: -kv[1])) + "</ul></div>")

    # ---------------- 10. map, notes, references
    h.append("<h2 id='notes'>9 · Network, model notes and sources</h2><div class='card'>")
    h.append(network_svg(m, kpis))
    h.append("<small>North up. Approach colour = LOS; purple = free-left slip lanes.</small></div>")
    h.append("<div class='card'><h3>Model notes</h3><ul>" + "".join(f"<li><small>{e(n)}</small></li>" for n in m.get("notes") or []) + "</ul>")
    for g in m.get("data_quality_global") or []:
        h.append(f"<p><small>{e(g)}</small></p>")
    refs = [r for r in REFERENCES if peds_on or not r[0].startswith("IRC:103")]
    h.append("</div><div class='card'><h3>References</h3><ul>" + "".join(
        f"<li><b>{e(a)}</b> – {e(b)}{f' – <a href={chr(34)}{e(u)}{chr(34)}>{e(u)}</a>' if u else ''}</li>" for a, b, u in refs) +
        "</ul></div></main></body></html>")
    path = os.path.join(model_dir, "results", "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(h))
    return path
