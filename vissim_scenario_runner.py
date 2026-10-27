"""
vissim_scenario_runner.py
=============================================================================
One-stop CLI to simulate Nagpur ATCS data and scenarios in PTV Vissim.

  python vissim_scenario_runner.py all                      # replay today's 5 junction files
  python vissim_scenario_runner.py all  --scenario vissim_scenarios/green_wave_120s.json
  python vissim_scenario_runner.py build --scenario ...     # only generate the .inpx
  python vissim_scenario_runner.py run   <model_dir>        # batch simulate (no GUI interaction)
  python vissim_scenario_runner.py open  <model_dir>        # open in Vissim GUI to watch it (press F5 / Play)
  python vissim_scenario_runner.py parse <model_dir>

Pipeline (works with Vissim Student - no COM needed):
  ATCS payloads/scenario -> vissim_model_builder -> <model>.inpx
  -> Vissim260.exe -s <model>.inpx (batch) -> .lsa/.mer/.rsr/.fzp
  -> vissim_results_parser -> KPIs + rebuilt ATCS simulation-data payloads

Scenario JSON (all keys optional):
{
  "scenario_id": "...", "scenario_name": "...",
  "junctions": [ {"junction": "GPO Square", "payload_path": "gpo.json"} | {"junction": ..., "payload_url": "http..."}
                 | {full simulation-data payload} ],        # default: local rafi/lcs/rajrani/gpo/ahinsa.json
  "demand": {"global_scale": 1.2, "junction_scale": {"GPO Square": 1.1},
             "stage_scale": {"GPO Square": {"S1": 1.3}},
             "turning_ratios": {"GPO Square": {"S1": {"S2": 0.2, "S3": 0.6, "S4": 0.2}}}},
  "signal_plan": {"mode": "replay" | "plan",
                  "common_cycle_time_s": 120, "cycle_time_s": {"GPO Square": 100},
                  "green_splits": "observed" | "webster",
                  "green_splits_s": {"GPO Square": {"S1": 30, "S2": 25, "S3": 20, "S4": 35}},
                  "stage_order": {"GPO Square": ["S1", "S2", "S3", "S4"]},
                  "offsets_s": {"Ladies Club Square": 0, "GPO Square": 30},
                  "coordination": {"route": ["Mohd Rafi Square", "Ladies Club Square", "Ahinsa Chowk"],
                                   "directions": "both" | "forward"}},     # both: two-way offsets (default)
  "simulation": {"warmup_s": 60, "duration_s": 480, "random_seed": 42}
}
RabbitMQ 'simulation_scenario' requests are accepted too: 'common_cycle_time_s' and
'junction_strategies[].offset_s' switch the scenario to plan mode automatically.
=============================================================================
"""

import os
import sys
import json
import time
import glob
import shutil
import argparse
import hashlib
import subprocess
import urllib.request
from datetime import datetime

if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import vissim_model_builder as vmb
import vissim_results_parser as vrp

BASE_DIR = vmb.BASE_DIR


def load_scenario(path):
    if not path:
        return {"scenario_name": "ATCS replay of latest junction data", "signal_plan": {"mode": "replay"}}
    with open(path, "r", encoding="utf-8") as f:
        sc = json.load(f)
    plan = sc.setdefault("signal_plan", {})
    if "common_cycle_time_s" in sc and "common_cycle_time_s" not in plan:
        plan["common_cycle_time_s"] = sc["common_cycle_time_s"]
    strategies = sc.get("junction_strategies") or []
    if strategies:
        offs = plan.setdefault("offsets_s", {})
        for st in strategies:
            n = st.get("name") or st.get("junction")
            if n and "offset_s" in st:
                offs.setdefault(n, st["offset_s"])
    if "mode" not in plan:
        plan["mode"] = "plan" if (plan.get("common_cycle_time_s") or plan.get("offsets_s") or plan.get("green_splits_s")) else "replay"
    if isinstance(sc.get("corridor"), dict) and not sc.get("junctions"):
        sc["junctions"] = sc["corridor"].get("junctions", [])
    return sc


def fetch_url(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Nagpur-ATCS-Vissim/1.0"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"  [WARN] could not fetch {url}: {e}")
        return None


def load_traffic_files(paths):
    """Traffic data files -> {junction: simulation-data payload}. A file may hold one payload, a list of
    payloads, or {"junctions": [...]}. Directories are scanned for *.json."""
    files = []
    for p in paths or []:
        if os.path.isdir(p):
            files.extend(sorted(glob.glob(os.path.join(p, "*.json"))))
        else:
            files.append(p)
    out = {}
    for f in files:
        name_hint = None
        if "=" in f and not os.path.exists(f):
            name_hint, f = f.split("=", 1)
        with open(f, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        items = data if isinstance(data, list) else data.get("junctions", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and ("stage_timing" in it or "vehicle_count" in it or "vehicle_info" in it):
                j = name_hint or it.get("junction")
                if j:
                    it.setdefault("junction", j)
                    it.setdefault("_source_file", os.path.abspath(f))
                    out[j] = it
                    print(f"  [OK] traffic data {j:20s} <- {f}")
    return out


def resolve_payloads(scenario, junction_names, traffic=None):
    """-> ({junction: payload}, {junction: source description (file path / URL / embedded)})"""
    specs = {}
    for js in scenario.get("junctions") or []:
        if isinstance(js, dict) and (js.get("junction") or js.get("name")):
            specs[js.get("junction") or js.get("name")] = js
    for j, p in (traffic or {}).items():
        specs[j] = p
    payloads, sources = {}, {}
    for name in junction_names:
        spec = dict(specs.get(name, {"junction": name}))
        spec.setdefault("junction", name)
        url = spec.get("payload_url") or spec.get("url")
        p = None
        if url and str(url).startswith("http"):
            p = fetch_url(url)
        if p is None:
            p = vmb.resolve_junction_payload(spec)
        payloads[name] = p
        src = (spec.get("_source_file") or spec.get("payload_path") or url
               or ("embedded" if "stage_timing" in spec else vmb.JUNCTION_FILE_MAP.get(name, "none")))
        if src and src not in ("embedded", "none") and not str(src).startswith("http") and not os.path.isabs(str(src)):
            src = os.path.join(BASE_DIR, src)
        sources[name] = src
        print(f"  {'[OK] ' if p else '[--] '}{name:20s} <- {src}")
    return payloads, sources


def corridor_presets(cfg):
    """{corridor_id: {"name": ..., "junctions": [...]}} from vissim_config.json (lists are accepted too)."""
    out = {}
    for cid, spec in (cfg.get("corridors") or {}).items():
        if isinstance(spec, dict):
            out[cid] = {"name": spec.get("name") or cid, "junctions": list(spec.get("junctions") or [])}
        else:
            out[cid] = {"name": cid, "junctions": list(spec)}
    return out


def resolve_corridor(spec, cfg, jinfo):
    """'ahinsa_mohd_rafi' (preset in vissim_config.json), 'all', or 'Ahinsa Chowk,Ladies Club Square,Mohd Rafi Square'."""
    presets = corridor_presets(cfg)
    known = jinfo.get("junctions", {})
    if spec == "all":
        return list(known)
    names = presets[spec]["junctions"] if spec in presets else [n.strip() for n in spec.split(",") if n.strip()]
    bad = [n for n in names if n not in known]
    if bad:
        raise SystemExit(f"[ERROR] Unknown junction(s) in corridor: {bad}. Known: {list(known)}; presets: {list(presets)}")
    return names


def file_info(path, **extra):
    info = {"path": os.path.abspath(path) if path and os.path.exists(str(path)) else path}
    if path and os.path.exists(str(path)):
        st = os.stat(path)
        with open(path, "rb") as f:
            info["sha256"] = hashlib.sha256(f.read()).hexdigest()[:16]
        info["size_bytes"] = st.st_size
        info["modified"] = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
    info.update(extra)
    return info


def cmd_build(args, cfg):
    scenario = load_scenario(args.scenario)
    jinfo, jpath = vmb.load_junction_info(args.junction_info, cfg, use_osm=not args.no_osm)
    print(f"[BUILD] Junction info: {jpath}")
    presets = corridor_presets(cfg)
    if args.corridor:
        names = resolve_corridor(args.corridor, cfg, jinfo)
        jinfo = dict(jinfo)
        jinfo["junctions"] = {n: jinfo["junctions"][n] for n in names}
        jinfo["connections"] = [c for c in jinfo.get("connections", []) if c.get("from") in names and c.get("to") in names]
        print(f"[BUILD] Network: {' -> '.join(names)}")
        scenario.setdefault("corridor_junctions", names)
        if args.corridor in presets:
            scenario.setdefault("corridor_id", args.corridor)
        if not args.scenario:
            label = (presets[args.corridor]["name"] if args.corridor in presets
                     else "All junctions" if args.corridor == "all" else f"{names[0]} - {names[-1]}")
            scenario["scenario_name"] = f"{label} · replay of ATCS data"
    if args.demand_mode:
        scenario.setdefault("demand", {})["mode"] = args.demand_mode
    builder = vmb.VissimModelBuilder(cfg, jinfo=jinfo, license_type=args.license)
    print(f"[BUILD] Scenario: {scenario.get('scenario_name')}  (signal mode: {scenario['signal_plan']['mode']})")
    traffic = load_traffic_files(args.traffic)
    payloads, sources = resolve_payloads(scenario, list(builder.junctions.keys()), traffic)
    if args.stage_timing:
        csv_data = vmb.load_stage_timing_csv(args.stage_timing)
        for n in vmb.apply_stage_timing(payloads, csv_data):
            print(f"  [STAGE TIMING] {n}")
            builder.manifest["notes"].append(n)
        unknown = [j for j in csv_data if j not in builder.junctions]
        if unknown:
            print(f"  [WARN] stage-timing report has unknown junctions: {unknown}")
    name = args.name or scenario.get("scenario_id") or (
        args.corridor if args.corridor and (args.corridor in presets or args.corridor == "all")
        else scenario.get("scenario_name") or "replay")
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(name))[:60]
    out = args.out or os.path.join(BASE_DIR, cfg["output_root"], f"{name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    inpx = builder.build(payloads, scenario, out)
    builder.write_sig_files(out)
    for j, p in payloads.items():
        if p:
            with open(os.path.join(out, f"input_{j.replace(' ', '_').lower()}.json"), "w", encoding="utf-8") as f:
                json.dump(p, f)
    if args.scenario:
        shutil.copy(args.scenario, os.path.join(out, "scenario.json"))
    # record exactly which input files were simulated (the report and the results JSON list them)
    ji_path = args.junction_info or os.path.join(BASE_DIR, cfg.get("junction_info", "junction_info.json"))
    inputs = {"junction_info": file_info(ji_path, role="junction geometry: coordinates, stages/approaches, widths, lanes, "
                                                       "medians, free-left slip lanes, roads between junctions"),
              "junction_info_osm_enriched": file_info(jpath, role="junction_info + OpenStreetMap checks (arm bearings, "
                                                                  "road class, speeds)"),
              "traffic_files": {},
              "scenario": file_info(args.scenario, role="scenario") if args.scenario else None,
              "stage_timing_reports": [file_info(p, role="stage timing report") for p in (args.stage_timing or [])],
              "config": file_info(vmb.CONFIG_PATH, role="simulation settings, PCU, capacity method, corridors")}
    for j, p in payloads.items():
        if not p:
            continue
        summ = (builder.manifest.get("observed") or {}).get(j) or {}
        src = sources.get(j)
        inputs["traffic_files"][j] = file_info(
            src if src and os.path.exists(str(src)) else None, source=src,
            role="ATCS simulation-data: stage start/end per cycle + vehicles per stage (zone entry time, class)",
            window_start_ms=p.get("window_start"), window_end_ms=p.get("window_end"), window_s=p.get("window_sec"),
            cycles=len(p.get("stage_timing") or {}),
            vehicles=sum(st.get("count", 0) for st in (summ.get("stages") or {}).values()),
            copy=f"input_{j.replace(' ', '_').lower()}.json")
    mpath = os.path.join(out, "model_manifest.json")
    with open(mpath, "r", encoding="utf-8") as f:
        man = json.load(f)
    man["inputs"] = inputs
    man["run"] = {"network": args.corridor or "all", "corridor_id": scenario.get("corridor_id"),
                  "command": " ".join(sys.argv), "built_at": datetime.now().isoformat(timespec="seconds")}
    with open(mpath, "w", encoding="utf-8") as f:
        json.dump(man, f, indent=2)
    print(f"[BUILD] Network: {inpx}")
    tb = builder.time_base
    print(f"        sim period {tb['sim_period_s']} s (warm-up {tb['warmup_s']:.0f} s + evaluation {tb['eval_s']:.0f} s)")
    for n in builder.manifest["notes"]:
        print(f"        - {n}")
    return out


def vissim_exe(cfg):
    exe = vmb.vissim_paths(cfg)[0]
    if not os.path.exists(exe):
        raise SystemExit(f"[ERROR] Vissim executable not found: {exe} (set vissim_exe in vissim_config.json)")
    return exe


def find_inpx(model_dir):
    files = [f for f in glob.glob(os.path.join(model_dir, "*.inpx"))]
    if not files:
        raise SystemExit(f"[ERROR] No .inpx in {model_dir}")
    return os.path.abspath(files[0])


def _dialog_text(pid):
    """Reads the text of any dialog shown by the Vissim process (Windows UI Automation, read-only)."""
    ps = (
        "Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes;"
        "$A=[System.Windows.Automation.AutomationElement];"
        f"$c=New-Object System.Windows.Automation.PropertyCondition($A::ProcessIdProperty,{pid});"
        "foreach($w in $A::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children,$c)){"
        "foreach($e in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)){"
        "if($e.Current.ControlType.ProgrammaticName -eq 'ControlType.Text' -and $e.Current.Name.Length -gt 12){$e.Current.Name}}}")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        return [l.strip() for l in out.stdout.splitlines() if l.strip()][:8] or ["(no dialog text found)"]
    except Exception as e:
        return [f"(could not read dialog: {e})"]


def cmd_run(model_dir, cfg, timeout_s=300):
    inpx = find_inpx(model_dir)
    for ext in ("lsa", "mer", "rsr", "fzp", "err"):
        for f in glob.glob(os.path.join(model_dir, f"*.{ext}")):
            os.remove(f)
    exe = vissim_exe(cfg)
    print(f"[RUN] Vissim batch simulation (window opens and closes automatically)...\n      {exe} -s {inpx}")
    t0 = time.time()
    proc = subprocess.Popen([exe, "-s", inpx])
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        print(f"[RUN] Vissim still running after {timeout_s}s - a dialog is probably waiting on screen:")
        for line in _dialog_text(proc.pid):
            print(f"      > {line}")
        print("      Terminating the batch run.")
        proc.kill()
    dt = time.time() - t0
    outs = {ext: glob.glob(os.path.join(model_dir, f"*.{ext}")) for ext in ("lsa", "mer", "rsr", "fzp")}
    if not all(outs.values()):
        print(f"[RUN] Vissim finished in {dt:.0f}s but produced no results.")
        for ef in glob.glob(os.path.join(model_dir, "*.err")):
            with open(ef, "r", encoding="utf-8-sig", errors="replace") as f:
                for l in f:
                    if "Error" in l:
                        print(f"      VISSIM ERROR: {l.strip().split(chr(9))[1] if chr(9) in l.strip() else l.strip()}")
        print(f"      Open it in the GUI to see the Messages window:  python vissim_scenario_runner.py open \"{model_dir}\"")
        return False
    print(f"[RUN] Simulation finished in {dt:.0f}s")
    errs = glob.glob(os.path.join(model_dir, "*.err"))
    if errs:
        with open(errs[0], "r", encoding="utf-8-sig", errors="replace") as f:
            lines = [l.strip() for l in f if l.strip()]
        removed = sum(1 for l in lines if "was removed" in l)
        unfinished = [l for l in lines if "could not be finished" in l]
        if removed:
            print(f"      note: {removed} vehicles removed after waiting 60 s for a lane change")
        for l in unfinished:
            print(f"      note: {l.split('Warning', 1)[-1].strip().split(chr(9))[0]}  (demand > capacity: latent queue)")
    return True


def cmd_open(model_dir, cfg):
    inpx = find_inpx(model_dir)
    exe = vissim_exe(cfg)
    subprocess.Popen([exe, inpx])
    print(f"[OPEN] Vissim opened with {inpx}\n       Press 'Continuous' (F5) to watch the simulation; Ctrl+Q toggles Quick Mode.\n"
          f"       Signal groups = ATCS stages (SC no. = junction code J1..J5).")


def cmd_parse(model_dir):
    r = vrp.VissimResults(model_dir)
    missing = r.check()
    if missing:
        print(f"[PARSE] Missing Vissim output files: {missing}")
    kpis, payloads = r.compute()
    out = vrp.write_outputs(model_dir, kpis, payloads)
    vrp.print_summary(kpis)
    print(f"\n[PARSE] Results folder : {out}")
    for key, label in (("results_json", "Results JSON  "), ("report_html", "Report        "),
                       ("network_editor_html", "Network editor")):
        if kpis.get(key):
            print(f"[PARSE] {label}: {kpis[key]}")
    return kpis


def main():
    ap = argparse.ArgumentParser(description="Simulate Nagpur ATCS data / scenarios in PTV Vissim")
    ap.add_argument("command", choices=["build", "run", "open", "parse", "all", "list"])
    ap.add_argument("model_dir", nargs="?", help="Model folder (for run/open/parse)")
    ap.add_argument("--scenario", help="Scenario JSON file")
    ap.add_argument("--name", help="Model folder name prefix")
    ap.add_argument("--out", help="Explicit output folder")
    ap.add_argument("--license", choices=["student", "full"], default=None)
    ap.add_argument("--junction-info", help="Junction info JSON (default: junction_info.json, OSM-enriched)")
    ap.add_argument("--traffic", nargs="+", help="Traffic data: simulation-data JSON files, folders, or 'Junction Name=file.json'")
    ap.add_argument("--stage-timing", nargs="+", help="Stage timing report CSV(s) (overrides payload stage_timing)")
    ap.add_argument("--no-osm", action="store_true", help="Do not use OpenStreetMap enrichment")
    ap.add_argument("--corridor", help="Network to simulate: corridor preset (ahinsa_mohd_rafi, ladies_gpo, raja_rani_gpo), "
                                           "'all' (every junction) or a comma separated junction list")
    ap.add_argument("--demand-mode", choices=["continuous", "exact", "flow"],
                    help="continuous (default for replay) = recorded vehicles enter at the external approaches and drive "
                         "through the network; exact = every approach gets exactly its recorded vehicles (roads split); "
                         "flow = hourly flows")
    ap.add_argument("--gui", action="store_true", help="With 'all': also open the model in the Vissim GUI afterwards")
    args = ap.parse_args()
    cfg = vmb.load_config()

    if args.command == "list":
        jinfo, _ = vmb.load_junction_info(args.junction_info, cfg, use_osm=False)
        print("Corridors (--corridor <id>):")
        for cid, c in corridor_presets(cfg).items():
            print(f"  {cid:18s} {c['name']}  [{' -> '.join(c['junctions'])}]")
        print(f"  {'all':18s} every junction in {os.path.basename(cfg.get('junction_info', 'junction_info.json'))}")
        print("Junctions:")
        for n, j in jinfo.get("junctions", {}).items():
            print(f"  {j.get('junction_code', ''):4s} {n:20s} traffic file: {vmb.JUNCTION_FILE_MAP.get(n, '-')}")
        return
    if args.command == "build":
        cmd_build(args, cfg)
    elif args.command in ("run", "open", "parse"):
        if not args.model_dir:
            raise SystemExit("model_dir is required")
        if args.command == "run":
            cmd_run(args.model_dir, cfg)
        elif args.command == "open":
            cmd_open(args.model_dir, cfg)
        else:
            cmd_parse(args.model_dir)
    else:
        out = cmd_build(args, cfg)
        if cmd_run(out, cfg):
            cmd_parse(out)
        if args.gui:
            cmd_open(out, cfg)


if __name__ == "__main__":
    main()
