# Nagpur ATCS → PTV Vissim worker: project history recovered from past Claude Code sessions

Source: the 29 past sessions in INDEX.txt (30 Sep – 25 Nov 2026), via the per-turn digests, the compaction summaries and a few targeted look-ups in the raw transcripts for exact wording.
Each tag reads (8-char session id, date). Dates are IST (INDEX times are UTC + 5 h 30 min). "Unclear" means the sessions do not settle the point.
No passwords, tokens or credentialed URLs are reproduced. Wherever a password appeared in chat, the text says so.

Off-topic sessions in the same project folder: these are not about the ATCS worker.
- bc781e32 (13 Oct): GD Naidu flyover camera-CSV dashboard, a separate project. (bc781e32, 2026-10-13)
- 4ea9a97b / 0001f58a / 68920afd (22 Oct – 10 Nov): the user's internship final report and review deck. The ATCS chapter keeps only simple formulas. (68920afd, 2026-11-02)
- 488632fa (3 Nov): RustFS bucket lifecycle rules work only in whole days, never hours. (488632fa, 2026-11-03)
- 9b393685 (18–19 Nov): Iteris ClearGuide/ClearAsset sales videos, turned into a feature explainer page. (9b393685, 2026-11-18)
- 5b9cf8d7 / 92ab181d / 8874e5ec (18 Nov): mock EVP cycle-timing CSVs (details in section 11). (8874e5ec, 2026-11-18)
- aa80c403 / a92f06ab / b4c573ad (19 Nov): RFP checklist review and the Swarco MyCity comparison. (b4c573ad, 2026-11-19)

---------------------------------------------------------------------------------------------------

## 1. TIMELINE (30 Sep → 25 Nov 2026)

### 30 Sep – 2 Oct: first deployment
- 30 Sep: assessed deployability. The project is a Windows background worker that drives the Vissim desktop program. It needs a logged-in Windows user and has no web server. An old Docker setup sits in `_archive/` (earlier "formula-based" workers). (dce2b0ea, 2026-09-30)
- 30 Sep: hardened the worker for Windows deployment: (dce2b0ea, 2026-09-30)
  - disk retention: `keep_runs_days` 3, pruned hourly, warning below 10 GB free; (dce2b0ea, 2026-09-30)
  - `defaults.inpx` auto-found from the same Vissim install, with a full version preferred over Student; (dce2b0ea, 2026-09-30)
  - single-instance lock, with the second copy exiting with code 3; (dce2b0ea, 2026-09-30)
  - `worker.log` rotation at 20 MB, 5 files; (dce2b0ea, 2026-09-30)
  - password moved out of `rabbitmq_config.json` / `.env.example` into `.env` only, and per-PC settings (`VISSIM_LICENSE`, `VISSIM_EXE`, `VISSIM_DEFAULTS_INPX`) moved into `.env`; (dce2b0ea, 2026-09-30)
  - new scripts `make_deploy_package.bat` and `setup_windows.bat`, and a `--check` preflight. (dce2b0ea, 2026-09-30)
- 30 Sep: first git commit `6dcbce3` "Add Nagpur ATCS PTV Vissim worker, ready for Windows deployment" on `main` (269 files). `.env`, `_archive/`, `vissim_models/` and `__pycache__` are ignored. No remote at that time. (dce2b0ea, 2026-09-30)
- 30 Sep: responses cut from 1.33 MB to a few KB, and the HTML replay split out to its own queue with a 2-hour TTL. The 4 result queues were defined: (dce2b0ea, 2026-09-30)
  - `junction_performance_queue` (dce2b0ea, 2026-09-30)
  - `corridor_performance_queue` (dce2b0ea, 2026-09-30)
  - `simulation_scenario_response` (dce2b0ea, 2026-09-30)
  - `forecast-response` (dce2b0ea, 2026-09-30)
  - plus `vissim_simulation_viewer` (HTML) and `vissim_simulation_response` (direct requests). (dce2b0ea, 2026-09-30)
- 30 Sep: free-left turns now run on the real slip roads: Raja Rani's 4 slips from OpenStreetMap, Ladies Club's 2 traced from satellite imagery. The 3D replay draws vehicle models with three.js on MapLibre. (dce2b0ea, 2026-09-30)
- 1 Oct: every calculated metric added to all 4 responses (`class Metrics`, with a `network` block in every message). Sizes: junction 8–10 KB, corridor 6–9 KB, scenario/forecast about 20 KB. (dce2b0ea, 2026-10-01)
- 1 Oct: the result receiver was dockerized (`tools/Dockerfile`, `compose.yaml`, `.env.example`, port 8780, `/health`). The worker itself can't run in Docker. (dce2b0ea, 2026-10-01)
- 1 Oct: added our own fuel and emissions model, `vehicle_emissions.py`, with an `emissions` block at every level. (dce2b0ea, 2026-10-01)
- 1 Oct: published a project explainer artifact (claude.ai/artifact/4vkmz35w3REzsXbohMRF4a). (dce2b0ea, 2026-10-01)
- 2 Oct: the Nagpur PC first had the Vissim **demo**, which writes no results, so a licence was needed. The package was copied over by RustDesk into `C:\Users\Pc\Desktop\ATCS_SIMULATION - VISSIM`. (dce2b0ea, 2026-10-02)
- 2 Oct: default free-flow speed set to 40 km/h everywhere (vehicle classes and road links). (dce2b0ea, 2026-10-02)
- 2 Oct, about 13:24 IST: the worker started on the Nagpur Windows PC (10.11.50.115) against broker 10.11.50.111:5672. (dce2b0ea, 2026-10-02)
- 2 Oct, about 13:41 IST: the receiver container was built and running on the Linux PC 10.11.50.113 (`~/vissim_receiver`, http://10.11.50.113:8780). (dce2b0ea, 2026-10-02)
- 2 Oct: worker fixes deployed through `ATCS_Vissim_update.zip`: (dce2b0ea, 2026-10-02)
  - batches grouped by 5-minute period instead of arrival order; (dce2b0ea, 2026-10-02)
  - a `payload_path` → MinIO URL mapping; (dce2b0ea, 2026-10-02)
  - tolerant batches: an unreadable junction is skipped instead of failing the whole run; (dce2b0ea, 2026-10-02)
  - forecast skip diagnostics. (dce2b0ea, 2026-10-02)
- 2 Oct: scenario `target_speed_kmh`, both overall and per junction. Per-junction `offset_s` / `cycle_time_s` are now honoured (they had been ignored). (dce2b0ea, 2026-10-02)
- 2 Oct: queue-length keys renamed to the old ATCS names: `avg_queue_length`, `avg_queue_length_m`, `max_queue_length_m`. (dce2b0ea, 2026-10-02)
- 2 Oct: stops are now counted from each vehicle's 1-second record, re-armed above 10 km/h. A consistency checker passed 1,785/1,785. (dce2b0ea, 2026-10-02)
- 2 Oct, evening: deployed `ATCS_Vissim_update_scenario.zip`: (dce2b0ea, 2026-10-02)
  - the scenario window now comes from the stage timings, because ATCS sends none; (dce2b0ea, 2026-10-02)
  - a warning when the Student licence cuts a run short; (dce2b0ea, 2026-10-02)
  - `junction_controller_id` in messages; (dce2b0ea, 2026-10-02)
  - `corridor_id` / `corridors` in the viewer message. (dce2b0ea, 2026-10-02)
  It was running by 23:03 IST, and the receiver tar was updated on Linux. (dce2b0ea, 2026-10-02)
- 2 Oct: handover bundle `Vissim_results_for_ATCS.zip` made for the ATCS developers (`docs/ATCS_HANDOVER.md`, guide, samples). Whether it was sent: unclear. (dce2b0ea, 2026-10-02)

### 3 – 9 Oct: ids, outages, stage numbering, forecasts
- 3 Oct: "no response for any service". The broker showed 0 consumers on every input queue, so the worker was not connected. `simulation_data` and `simulation-forecast` were stuck at exactly 100 waiting. (1c4ec827, 2026-10-03)
- 3–5 Oct: added `simulation_id`, `simulation_ids`, the ATCS `run_id`, `vissim_run` and `scenario_id` to the HTML page and the viewer envelope. (1c4ec827, 2026-10-05)
- 4 Oct: `--check` on the Nagpur PC passed (DESKTOP-4B9AIRI, Python 3.14.7, Vissim 2026 Student). The worker was connected again and the 100-message backlog cleared. (1c4ec827, 2026-10-04)
- 5 Oct: added the `periodic_latest_only` option. When several 5-minute batches wait, only the newest is simulated; the older ones get "skipped" failed messages. (1c4ec827, 2026-10-05)
- 5 Oct: `report.html` no longer sent in the viewer message (`send_report_html: false`). (1c4ec827, 2026-10-05)
- 5 Oct: free lefts reviewed against the user's junction screenshots, satellite imagery and OSM. GPO Square got a new SE slip (S3→S2). Road names corrected from Google Maps, for example "Palm Road" and "East High Court Road". (26c3148c, 2026-10-05)
- 5 Oct: added a local `viewer_message.json` copy per request folder. (26c3148c, 2026-10-05)
- 6 Oct: added `simulation-ack` in the user's format: one per junction, on `simulation_scenario_response`, sent just before Vissim starts. (26c3148c, 2026-10-06)
- 6 Oct: wrote the Nagpur PC command sheet `docs/Nagpur_PC_Worker_Commands.pdf` (stop/restart loop, power settings). (26c3148c, 2026-10-06)
- 7 Oct: **stage-numbering fix**. Every ATCS stage had been attached to the wrong arm. `junction_info.json` was renumbered to match the ATCS signal cards, and 7 missing free lefts were added (14 in total). (381794a3, 2026-10-07)
- 7 Oct: forecast reading fixed. The worker now reads `forecast.slots[]`, so the slot id and times come back and demand is no longer the 2-hour total. It then switched to simulating the **last** slot (2 h ahead). Deployed by the user the same evening. (3b4b4c7e, 2026-10-07)
- 8 Oct: forecasts now send 3 `forecast-simulation` messages per slot, one per corridor. (fdaac9ab, 2026-10-08)
- 8 Oct: corridor metrics now count only vehicles that drive the whole corridor. Green wave became "% of those vehicles not stopping after the first junction". Speed is measured from the first stop line, with `end_to_end_speed_kmh` added. (fdaac9ab, 2026-10-08)

### 13 – 22 Oct: forecast requests on the portal, priority demo
- 13 Oct: added the `forecast-request` queue, answered from the latest stored `simulation-forecast` per junction. If the configured slot is empty, the worker falls back to the farthest slot that has counts. (6ac00ca0, 2026-10-13)
- 13 Oct: a `forecast-ack` is sent at once, because the portal waited for it. Replies are instant when a stored result exists (`_queue/_forecast_results/`). Queue fields were added (`queued_vehicles`, `combined_pcu_demand`, `saturation`…). After this the portal showed forecasts. (6ac00ca0, 2026-10-13)
- 21 Oct: forecast batching fixed. Junctions were being split across batches because the "farthest slot with counts" varied from message to message. (6ac00ca0, 2026-10-21)
- 22 Oct: built a separate priority (EVP/TSP) demo, which doesn't touch the worker: (6ac00ca0, 2026-10-22)
  - `priority_demo/priority_demo.html`, also published as an artifact (claude.ai/artifact/6hjH5NFSgFsyPRaSxzmU2H); (6ac00ca0, 2026-10-22)
  - a real-Vissim version, `priority_demo/vissim_demo/run_demo.py`. (6ac00ca0, 2026-10-22)

### 26 Oct – 29 Oct: corridor KPI consistency
- 26 Oct: Avg Signal Delay is now measured after the first signal, the same stretch as the green wave. Added `entry_signal_delay_s` and `end_to_end_delay_s`. Green-wave offsets are now optimised in **both** directions. (ca0ace4b, 2026-10-26)
- 27 Oct: corridor LOS changed to the HCM 6 urban-street method (speed % of free flow after the first signal). The Nagpur PC confirmed LOS A on 5 runs (old method: C). (ca0ace4b, 2026-10-27)
- 27 Oct: commit `8bcad51` "Corridor KPIs: delay after first signal, HCM urban-street LOS, two-way green wave". The push to github.com/syednhussain5/ATCS failed with 403, because this PC is signed in as another GitHub account with no write access. (ca0ace4b, 2026-10-27)
- 27 Oct: wrote the KPI formula sheet (artifact claude.ai/artifact/Mbx7c8VShn1BHR46vhTq4v) and `docs/ATCS_KPI_Formula_Sheet.pdf` (8 pages). (ca0ace4b, 2026-10-27)
- 29 Oct: integration guide corrected: PCU factors are Indo-HCM 2017, not the 0.5/3.0 it said. (ca0ace4b, 2026-10-29)

### 14 – 19 Nov: overlaps, SUMO, Swarco comparison, forecast format
- 14 Nov: added ATCS-named stage keys (`saturation`, `avg_flow_rate`, `avg_stopped_delay`). Driving behaviour recalibrated, cutting overlaps by 90%. Added `turn_lane_discipline` and turned it on. (e390faca, 2026-11-14)
- 16 Nov: the 3D viewer now pushes overlapping vehicles apart (viewer only). Corridor travel time, travel-time index, length and stops were moved to the after-first-signal stretch, with `end_to_end_*` keeping the old values. (b3ac66ab, 2026-11-16)
- 17 Nov: **second engine** `sumo_sim/` built (SUMO 1.24/1.27) with its own Leaflet/Google-Maps viewer. Its responses match the Vissim format key by key. Scenarios and forecasts were added the same day. `frontend_handoff/` (junction_info + road_network.geojson) made for the front-end developer. (49523fb9, 2026-11-17)
- 19 Nov: Swarco comparison artifact (claude.ai/artifact/61i1qFvrdDU3EQNgG2UdBD, files in `docs/swarco_comparison/`). (b4c573ad, 2026-11-19)
- 19 Nov: junction `capacity_pcu_h`, corridor `combined_capacity_pcu` and `"interval": "5mins"` added to forecasts. Forecasts were cut to the user's short format (`forecast: [...]` with NB/SB, no stages). Live on Nagpur the same evening. (b4c573ad, 2026-11-19)
- 19 Nov: `vehicle_mix` and `vehicles_per_hour` added per corridor direction; the user deployed them. **Extrapolation** of long scenarios to the requested period added (`extrapolate_counts`). (99eec2fd, 2026-11-19)

### 24 – 25 Nov: bug sheet, exact ATCS formats, four deployments
- 24 Nov: worked through the ATCS bug sheet (T6-08, PCU per hour twins, placeholder-data warning). Built `tools/forecast_vs_actual.py`. Forecasts now use the signal timing recorded at the same time on an earlier day. Wrote `docs/CORRIDOR_PCU_HANDOFF.md`. (99eec2fd, 2026-11-24)
- 24 Nov, about 18:25 IST: worker `596af0c69c40` (signal-timing fix and the earlier fixes) was handed over for deployment. The user said "I'll deploy it", and a worker file dated 18:45 IST on the Nagpur PC suggests it was installed. The sessions never confirm its fingerprint there. (99eec2fd, 2026-11-24)
- 24 Nov, 18:56 IST: deployed worker `85be1e342898`, whose messages carry exactly the keys in the user's 4 format files. The ATCS Monitoring cards then showed 0. (99eec2fd, 2026-11-24)
- 24 Nov, 19:49 IST: deployed worker `cc708367354c`, using the user's updated corridor and scenario formats: (d586eefb, 2026-11-24)
  - `corridor_pcu` / `capacity_pcu` / `queued_vehicles` restored; (d586eefb, 2026-11-24)
  - v/c = corridor_pcu ÷ capacity_pcu. (d586eefb, 2026-11-24)
  Monitoring was verified at 19:45–19:50. (d586eefb, 2026-11-24)
- 24 Nov: Google bug sheet updated: T6-08 Fixed; T8-02 and T8-07 In progress. (d586eefb, 2026-11-24)
- 25 Nov, 12:34 IST: deployed worker `bcf8a24c24a1`, the new junction-performance format: junction v/c = pcu ÷ capacity_pcu, keys trimmed. The backend was storing it correctly. This is the latest deployed version. Rollback file: `vissim_queue_worker_backup_before_junction_format.py` (`cc708367354c`). (d586eefb, 2026-11-25)
- 25 Nov: the user is leaving and asked for a full KT handover (this digest feeds it). (d586eefb, 2026-11-25)

---------------------------------------------------------------------------------------------------

## 2. DESIGN DECISIONS (decision, reason, alternatives)

### How traffic gets into the model
- **Exact replay of the 5-minute data.** (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - Each recorded vehicle enters at its recorded time with its class. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - Signals replay the recorded `stage_timing` as one long, variable-cycle program ("ATCS replay", cycle field = the whole run length, offset 0). (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - Reason: reproduce the real ATCS window. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
- **Flow mode for forecasts.** Log line: `signals: replay | demand: flow`. A forecast's counts per stage and class are spread over the junction's signal timing, and Vissim generates arrivals from the hourly volumes. Forecast messages carry counts, not individual vehicles. (6ac00ca0, 2026-10-13) (6ac00ca0, 2026-10-21)
- **Roads between junctions are fed by the upstream junction**, not by their own recorded counts. Reason: platoons, queues and the green wave are then real. (26c3148c, 2026-10-06)
- **Turning-share fitting**, because ATCS sends no turning counts: (d586eefb, 2026-11-24)
  - every approach starts at 18% left / 65% straight / 17% right (`default_turning_ratios`); (d586eefb, 2026-11-24)
  - the shares are adjusted each run so the upstream junction delivers the count recorded at the downstream camera; (d586eefb, 2026-11-24)
  - supply into a road is capped at the upstream approach's capacity; (d586eefb, 2026-11-24)
  - the middle junction of a 3-junction corridor is fitted toward both neighbours. (d586eefb, 2026-11-24)
  (26c3148c, 2026-10-06) (d586eefb, 2026-11-25)
  - Known weakness: Raja Rani S3, which is fed from Ahinsa, came out 30% under its camera. (d586eefb, 2026-11-24)
- **Tolerant batching** (2 Oct): (dce2b0ea, 2026-10-02)
  - a 5-minute batch closes when all 5 junctions are in, when the next period's data arrives, or after `collect_wait_s` = 300 s; (dce2b0ea, 2026-10-02)
  - an unreadable or empty junction is dropped and gets a failed junction-performance message; (dce2b0ea, 2026-10-02)
  - data arriving for a closed period is dropped (`closed_upto`). (dce2b0ea, 2026-10-02)
  - Rejected alternative: grouping by arrival order, which mixed two periods. (dce2b0ea, 2026-10-02)
- **Newest batch only** (`periodic_latest_only: true`). Reason: on 5 Oct the worker finished a run every ~12 min while a new batch arrived every 5 min, so it could never catch up. Alternative: simulate every batch oldest first (kept as `false`). (1c4ec827, 2026-10-05)

### Run length and the Student licence
- **Warm-up length:** (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (99eec2fd, 2026-11-19)
  - 2 Oct explanations mention a 60 s warm-up, and a build log shows "600 s (warm-up 140 s + evaluation 316 s)"; (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (99eec2fd, 2026-11-19)
  - from 5 Oct runs use up to 160 s of warm-up, leaving about 440 s measured; (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (99eec2fd, 2026-11-19)
  - warm-up traffic repeats the recorded arrivals of the first part. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (99eec2fd, 2026-11-19)
  - The sessions give no further reason beyond fitting the Student 600 s cap: unclear. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (99eec2fd, 2026-11-19)
- **Extrapolating long scenarios on the Student licence** (19 Nov): (99eec2fd, 2026-11-19)
  - only the first ~440 s of a 1–3 h scenario can be simulated; (99eec2fd, 2026-11-19)
  - counts and totals are scaled per approach by recorded vehicles in the full window ÷ vehicles in the simulated part; (99eec2fd, 2026-11-19)
  - rates and averages (TT, delay, LOS, v/c, PCU/h, queues, emissions, green wave) stay those of the simulated part; (99eec2fd, 2026-11-19)
  - an `extrapolation` block and a warning are added, switched by `extrapolate_counts`. (99eec2fd, 2026-11-19)
  - Alternatives offered and rejected by the user: a full Vissim licence (`VISSIM_LICENSE=full`; the code already handles long windows) and sending long scenarios to SUMO. The user said: keep everything in Vissim. (99eec2fd, 2026-11-19)
- **The scenario window is the simulated part**, with a warning: "only HH:MM:SS-HH:MM:SS of the … data was simulated (X of Y s; PTV Vissim Student licence: 600 s per run): the results are rates per hour of that part". (dce2b0ea, 2026-10-02)
- **Network fitted into the Student 1 km box.** (dce2b0ea, 2026-10-02)
  - The network is rotated (for example 36°, 988×988 m), so the Vissim background map can't be shown. (dce2b0ea, 2026-10-02)
  - The 1,440 m Sadar link Mohd Rafi → Raja Rani is excluded; both ends become external. (dce2b0ea, 2026-10-02)

### Corridor metrics
- **Only vehicles that drive the whole corridor count.** Reason: the user wanted corridor metrics for through vehicles only. (fdaac9ab, 2026-10-08)
- **Measure after the first signal.** (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (b3ac66ab, 2026-11-16)
  - Green wave (8 Oct), speed (8 Oct), signal delay (26 Oct), and TT / TTI / length / stops (16 Nov) all start at the first junction's stop line. (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (b3ac66ab, 2026-11-16)
  - Reason: the wait at the first (entry) signal comes from random arrival and no green wave can reduce it. Mixing the two stretches gave contradictory cards. (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (b3ac66ab, 2026-11-16)
  - The whole-trip values are kept as `end_to_end_*` and `entry_signal_delay_s`. (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (b3ac66ab, 2026-11-16)
- **Green wave efficiency = % of corridor vehicles with no stop after the first junction.** A stop is a standstill, re-armed above 10 km/h. (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (d586eefb, 2026-11-24)
  - The old signal-timing meaning (band ÷ upstream green) lives on as `signal_band_efficiency_pct` / `green_band_s` (later shown as `progression_efficiency_pct`). (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (d586eefb, 2026-11-24)
  - Consistency check: delay ÷ (1 − GW) ≈ 21–22 s per stopped vehicle. (fdaac9ab, 2026-10-08) (ca0ace4b, 2026-10-26) (d586eefb, 2026-11-24)
- **HCM 6 urban-street LOS for corridors.** (ca0ace4b, 2026-10-27)
  - Speed % of free flow after the first signal: A > 80, B > 67, C > 50, D > 40, E > 30, else F. (ca0ace4b, 2026-10-27)
  - Rejected: the whole-trip LOS. It included the entry wait, so every corridor sat at 50–60% of free flow and showed LOS C whatever happened. Also rejected: "both directions = worse direction" (kept as `worst_direction_los`). (ca0ace4b, 2026-10-27)
- **v/c rule for corridors** (changed several times): (d586eefb, 2026-11-24)
  1. 27 Oct: F if any junction *inside* the corridor (`path[1:]`) has v/c > 1. The first junction is excluded because it stayed F from oversaturation at the entry. (ca0ace4b, 2026-10-27)
  2. 24 Nov, T6-08: `vc_ratio` / `saturation` were made to equal the v/c the LOS rule used, which was signal v/c at the downstream junctions. (99eec2fd, 2026-11-24)
  3. Same day, in `cc708367354c`: replaced by road v/c = `corridor_pcu ÷ capacity_pcu`, where capacity includes free-left turners (cap_h ÷ (1 − free_left_share)). LOS is F exactly when that v/c > 1, otherwise from speed. Reason: the user's sample format defines v/c as PCU ÷ capacity. (d586eefb, 2026-11-24)
- **Junction v/c** (25 Nov): `vc_ratio` = `pcu ÷ capacity_pcu`, replacing the HCM critical v/c. Junction LOS is still from control delay (HCM: A ≤ 10, B ≤ 20, C ≤ 35, D ≤ 55, E ≤ 80 s). So v/c 0.88 can sit with LOS E. (d586eefb, 2026-11-25) (dce2b0ea, 2026-10-01)
- **Stage capacity and v/c follow Indo-HCM 2017.** (dce2b0ea, 2026-10-02) (b4c573ad, 2026-11-19)
  - Saturation flow S = w × USF0(w), with USF0 = 630 (w < 7 m), 1140 − 60w (7–10.5 m), else 500. (dce2b0ea, 2026-10-02) (b4c573ad, 2026-11-19)
  - Capacity = S × g_eff ÷ C. (dce2b0ea, 2026-10-02) (b4c573ad, 2026-11-19)
  - v/c = demand_pcu_h × (1 − free-left share) ÷ capacity. (dce2b0ea, 2026-10-02) (b4c573ad, 2026-11-19)
- **Two-way green-wave offsets.** A coordinate search over 1 s offsets maximises the sum of per-road bands, with a balance tie-break. It falls back to one-way (with a warning) when cycle lengths differ. (ca0ace4b, 2026-10-26)
  - Rejected: the whole-corridor through band. It was impossible in both directions and gave a lopsided 0 s / 26 s. (ca0ace4b, 2026-10-26)
  - Test with a 120 s cycle: forward-only gave 93.3% / 38.1%; both directions gave 72.7% / 54.5%. (ca0ace4b, 2026-10-26)
  - A common cycle was recommended, since live cycles drift between 95 and 105 s. (ca0ace4b, 2026-10-26)
- **`both_directions` aggregation**: (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - totals are added (vehicles, mix, flows, PCU, capacity, delay hours, emissions, queued vehicles); (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - per-vehicle values are vehicle-weighted averages; (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - speed % and LOS come from sums; (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - v/c comes from the summed PCU and capacity. (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - ATCS was told to use `both_directions` as published, not to average NB and SB itself. (ca0ace4b, 2026-10-27) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)

### PCU
- **Indo-HCM 2017 factors**: two-wheeler 0.4, car 1.0, auto 0.5, bus and truck 1.6 (`vissim_config.json` `pcu_factors`). The ATCS Traffic Flow API used IRC:SP:41 values (motorcycle 0.5, truck and bus 3.0) on 29 Oct, and the team was asked to align. By 19 Nov the Traffic Flow page's API showed 0.4 / 1.0 / 0.5 / 1.6 / 1.6. (ca0ace4b, 2026-10-29) (b4c573ad, 2026-11-19)
- **PCU per window vs per hour.** (99eec2fd, 2026-11-19) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
  - All `*_h` keys are hourly rates: count × 3600 ÷ window seconds, ×12 for 300 s. (99eec2fd, 2026-11-19) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
  - The ATCS formats' `pcu` / `pcu_demand` / `corridor_pcu` are PCU **in the window**. (99eec2fd, 2026-11-19) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
  - Every PCU field got an hourly twin (`demand_pcu_h`, `capacity_pcu_h`, `corridor_pcu_h`, `combined_capacity_pcu_h`…). Reason: the backend averaged per-window values and labelled them PCU/hr (T3-07 / T6-02, about 8× too low). (99eec2fd, 2026-11-19) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
  - On 25 Nov `overall_junction_performance.demand_pcu_h` was deliberately made hourly, unlike the user's sample, because the name ends in `_h` and the backend needs it for T3-07. (99eec2fd, 2026-11-19) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
- **Corridor PCU method**: (99eec2fd, 2026-11-24)
  - PCU of road A → B = vehicles counted at B's approach facing A × PCU factors (the downstream-approach inflow); (99eec2fd, 2026-11-24)
  - no turning shares are needed for corridor PCU, flow or v/c; (99eec2fd, 2026-11-24)
  - turning shares matter only for "vehicles through the whole corridor". (99eec2fd, 2026-11-24)
  - Rejected: upstream counts × assumed left/straight/right shares, whose errors add up over 5 junctions. Handed to a colleague in `docs/CORRIDOR_PCU_HANDOFF.md`. (99eec2fd, 2026-11-24)

### Message formats
- **Restricted to the ATCS keys** (24–25 Nov). The user supplied 4 format files (forecasted_data, scenario_response, corridor_performance, junction_performance). The worker now emits exactly those keys, with defined meanings: (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - `vehicles` / `vehicle_mix`: end-to-end corridor vehicles; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - `total_vehicles` / `total_flow_volume`: all vehicles on the corridor road in the window; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - `flow`: veh/h of all vehicles on the road; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - `capacity_pcu`: capacity of the downstream approach in the window, including free-left; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - `queued_vehicles`: average queue at the downstream approaches. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - The first strict version left out keys the Monitoring page reads, so the cards showed 0; the user then supplied updated formats. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- **Earlier format choices:** (dce2b0ea, 2026-10-01) (fdaac9ab, 2026-10-08) (b4c573ad, 2026-11-19)
  - 30 Sep: 4 clean result queues plus a viewer queue, replacing a single response queue; (dce2b0ea, 2026-10-01) (fdaac9ab, 2026-10-08) (b4c573ad, 2026-11-19)
  - 1 Oct: every metric, one flat object per entity, unit suffixes `_s` / `_m` / `_veh_h` / `_pcu_h` / `_pct` / `_kmh`; (dce2b0ea, 2026-10-01) (fdaac9ab, 2026-10-08) (b4c573ad, 2026-11-19)
  - 8 Oct: one forecast message per corridor; (dce2b0ea, 2026-10-01) (fdaac9ab, 2026-10-08) (b4c573ad, 2026-11-19)
  - 19 Nov: a short forecast format, keeping the user's spelling `avarage_delay`. (dce2b0ea, 2026-10-01) (fdaac9ab, 2026-10-08) (b4c573ad, 2026-11-19)
- **Acks**: (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-13)
  - the worker's own `vissim-simulation-ack` stays off (`send_ack: false`) until ATCS confirms it; (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-13)
  - 6 Oct: `simulation-ack` added in the user's format, one per junction; (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-13)
  - 13 Oct: `forecast-ack` added, because the portal waits for it before leaving "queued". (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-13)
- **HTML replay** is sent on `vissim_simulation_viewer` as gzip + base64 + sha256, with a 2-hour TTL (`viewer.keep_hours`). It carries `request_id`, `scenario_id`, `run_id`, `vissim_run`, `simulation_id(s)`, `corridor_id` and `corridors`. The report HTML was dropped on 5 Oct, at the user's request. Reason for the split: the user wanted only the needed values in small JSON responses, and the replay kept for just 2 hours. The 1.33 MB combined message became a few KB of JSON plus a separate HTML message. (dce2b0ea, 2026-09-30) (1c4ec827, 2026-10-05)
- **ATCS ids are passed through, never invented.** `junction_id`, `junction_controller_id`, `simulation_id`, `corridor_id`, `scenario_id`, `run_id` and `slot_id` come from the input. Corridor ids come from `vissim_config.json` `atcs_corridor_ids`. Junctions are matched by name plus the controller/junction id prefixes in config. (fdaac9ab, 2026-10-08) (dce2b0ea, 2026-10-02)

### Time handling, forecasts, speeds, emissions
- **IST time handling.** (dce2b0ea, 2026-10-01) (99eec2fd, 2026-11-24)
  - The worker always uses IST: run and folder names, log lines, message timestamps (`+05:30`). (dce2b0ea, 2026-10-01) (99eec2fd, 2026-11-24)
  - The Docker receiver uses `TZ=IST-5:30`, a POSIX zone that needs no tz database. (dce2b0ea, 2026-10-01) (99eec2fd, 2026-11-24)
  - Epoch milliseconds in ATCS messages are converted to IST. (dce2b0ea, 2026-10-01) (99eec2fd, 2026-11-24)
  - The Nagpur PC's Windows clock is not on IST; see section 8. (dce2b0ea, 2026-10-01) (99eec2fd, 2026-11-24)
- **Which forecast slot is simulated.** (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
  - `forecast_slot: -1`, the last slot, about 2 h ahead. Reason: the first slot ended before its result arrived (the user wanted 21:30 predicted at 19:30). (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
  - Each slot is simulated once, about 2 h before it. (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
  - Simulating all 24 slots every 5 min is impossible on the Student licence. (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
  - 13 Oct: if that slot has no counts, the farthest slot with counts is used instead. (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
  - By 24 Nov ATCS was sending single-slot forecasts (`slots_total: 1`, `window_start` / `window_end`). (3b4b4c7e, 2026-10-07) (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)
- **Signal timing for forecasts.** (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - At first a forecast used the stage timing carried in the message, i.e. the latest recorded timing, about 2 h old. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - 24 Nov, T8-07: forecasts now use the timing recorded at the **same time of day on an earlier day**. The worker stores each 5-minute timing in `_queue/_signal_timing` (`forecast_signal_timing` "same_time_earlier_day"), so scheduled VA or plan changes are anticipated. It needs one stored day, so it took effect from 25 Nov. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
  - Test: the 14:10 delay went from 13.6 s to 3.3 s (actual 2.8 s). (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- **Forecast requests are answered from stored results** when the slot was already simulated. Reason: the portal expected an answer within seconds, and a Vissim run takes 1–2 min. (6ac00ca0, 2026-10-13)
- **Default free-flow speed 40 km/h.** This was the user's requirement; it had been 50 km/h for cars and two-wheelers. Scenarios can override it with `target_speed_kmh`. Odd speeds get their own Vissim speed distribution, numbered `2000 + round(kmh×10)`. (dce2b0ea, 2026-10-02)
- **Own fuel and emissions model.** (dce2b0ea, 2026-10-01)
  - Method: Akçelik/ARRB power model calibrated to Indian CO2/km, ARAI 2008 pollutant factors, India GHG Program CO2 factors. (dce2b0ea, 2026-10-01)
  - Rejected: (dce2b0ea, 2026-10-01)
    - Vissim node evaluation: it needs a node graph that is only built in the Vissim GUI, a batch run with it stopped without simulating, and it uses a US fleet; (dce2b0ea, 2026-10-01)
    - aixzellent-EMaaS: a paid add-on that needs internet; (dce2b0ea, 2026-10-01)
    - EnViVer: a separate paid product. (dce2b0ea, 2026-10-01)

### Free lefts and vehicle behaviour
- **Free lefts follow the real geometry where it exists.** OSM slip roads at Raja Rani; Ladies Club's two slips traced from imagery; GPO's SE slip traced. The 7 slips added on 7 Oct have no physical lane: vehicles leave the kerb lane 25 m before the stop line and give way where they join. `free_left_join_m` = 15. (dce2b0ea, 2026-09-30) (381794a3, 2026-10-07)
- **Vehicle overlaps.** Calibration first: (e390faca, 2026-11-14) (e390faca, 2026-11-16)
  - `obsrvAdjLn` on; (e390faca, 2026-11-14) (e390faca, 2026-11-16)
  - `w74bxAdd` 1.0 → 0.1 and `w74bxMult` 1.5 → 0.4; (e390faca, 2026-11-14) (e390faca, 2026-11-16)
  - lateral gaps 0.2 / 0.4 → 0.1 / 0.3; (e390faca, 2026-11-14) (e390faca, 2026-11-16)
  - `w74ax` kept at 1.0. (e390faca, 2026-11-14) (e390faca, 2026-11-16)
  Then `turn_lane_discipline`: left turns only from the left lane, right turns only from the right. That costs capacity (network delay 61 → 68 s; Raja Rani D → E). Finally viewer-only de-overlap (push apart by ≤ 1.5 m). Alternative not done: conflict areas between turning connectors. (e390faca, 2026-11-14) (e390faca, 2026-11-16)

### Platform and deployment
- **Worker on Windows, receiver on Linux.** Vissim is a Windows desktop program that needs a logged-in session and its licence, so no Docker. The receiver is plain Python + pika, dockerized on the Linux PC. Alternatives for Linux: PTV Vissim Kernel (separate paid licence per instance, fewer outputs) or a Windows VM. (dce2b0ea, 2026-10-01)
- **Deploy by copying files.** Make the change on the dev laptop and test it locally; copy files by RustDesk, stop the loop and the worker, replace, restart. Never edit on the Nagpur PC. Since 24 Nov: back up the worker and check SHA-256 fingerprints (first 12 hex characters) before and after. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)

---------------------------------------------------------------------------------------------------

## 3. BUGS FOUND AND FIXES (symptom → cause → fix)

### 30 Sep – 2 Oct
- Disk would fill (about 37 MB per run, about 11 GB a day) → nothing deleted old runs → `keep_runs_days` 3 with hourly pruning and a low-disk warning. (dce2b0ea, 2026-09-30)
- Builds failed on another Vissim edition → `defaults.inpx` wasn't auto-found → it is now taken from the same install. (dce2b0ea, 2026-09-30)
- A second background start retried forever, silently → no single-instance handling, and cmd `>>` can't share the open log → lock file, exit code 3 stops the loop, a per-start stderr temp file. (dce2b0ea, 2026-09-30)
- Stops and delay-measurement metrics came back null; Vissim said "Failed to create the evaluation directory" → the Windows path was too long (MAX_PATH) when running from a deep scratch folder → run from a short path; Vissim `.err` errors are now surfaced as warnings "PTV Vissim error: …"; preflight warns about paths over 150 characters. (dce2b0ea, 2026-09-30)
- Vissim "Static Vehicle Route … is not complete" after the slip-road change → route destination on an internal link before the slip join → decisions, destinations, detectors and travel-time start moved past `slip_join_m`. (dce2b0ea, 2026-09-30)
- OneDrive check false positive → substring match → path-segment regex. (dce2b0ea, 2026-09-30)
- Free-left drawn "randomly" → slips were made-up curves along the main approach → real slip-road geometry. (dce2b0ea, 2026-09-30)
- Ahinsa Chowk made the whole run fail (2 Oct, from 13:35) → it sent only `payload_path` `/data/simulation/...`, unreadable from Windows, and one bad junction failed the batch → `payload_path` mapped to `http://10.11.50.111:9000/atcs-simulation/`, and batches are tolerant. (dce2b0ea, 2026-10-02)
- Each run mixed two 5-minute periods → messages were grouped by arrival order → grouping by period key `round(window_end/300)`. (dce2b0ea, 2026-10-02)
- Restart loops spammed pika errors after the folder was deleted and re-pasted → `.venv` and `.env` were gone, and two loops ran → `setup_windows.bat`, and the loop re-checks `.venv` before each restart. (dce2b0ea, 2026-10-02)
- Scenario `window` was null → ATCS scenario payloads have no `window_start` / `window_end` → window taken from the stage-timing span (`data_span`). (dce2b0ea, 2026-10-02)
- Scenario offsets and cycle times were ignored → the per-junction keys weren't mapped → mapped to `junction_strategies` / `signal_plan.cycle_time_s`. (dce2b0ea, 2026-10-02)
- Wrong queue-length key names → renamed to the old ATCS names. (dce2b0ea, 2026-10-02)
- Internal match used the full window's recorded count → now uses the vehicles recorded in the evaluated part. (dce2b0ea, 2026-10-02)

### 5 – 21 Oct
- Results fell further and further behind after a backlog (5 Oct) → a run took about 12 min while batches arrived every 5 min → `periodic_latest_only`. (1c4ec827, 2026-10-05)
- **All stage ids on the wrong arm** (7 Oct): four junctions had the opposite arm, Raja Rani was rotated. Every run until then put ATCS stage green and counts on the wrong approach → `junction_info.json` renumbered from the ATCS signal cards. (381794a3, 2026-10-07)
- Both-directions speed and TTI were averaged wrongly → now total distance ÷ total time, and total TT ÷ total free-flow time. (381794a3, 2026-10-07)
- Forecast results had `slot_id` null, about 30,000 vehicles unable to enter and 3.4 km/h (7 Oct) → slot fields live inside `forecast.slots[]`, and the top-level count was the 2-hour total read as one 5-minute slot → read the slot list. GPO sample demand went from 30,921 to 1,734 veh/h. (3b4b4c7e, 2026-10-07)
- Green wave 98% next to a 48 s delay (8 Oct) → different definitions and different vehicles → corridor-only vehicles, with the new green-wave definition. (fdaac9ab, 2026-10-08)
- No forecast ever simulated (13 Oct) → the configured last slot (`slots[23]`) is always `available: false` → fall back to the farthest available slot. (6ac00ca0, 2026-10-13)
- Portal forecast stuck at "queued (waiting for ack)" (13 Oct) → the backend needs an ack → `forecast-ack`. (6ac00ca0, 2026-10-13)
- Portal Queue Length card showed "—" → fields missing → `queued_vehicles` etc. added. Results stored before the update still lacked them → delete `_queue\_forecast_results`. (6ac00ca0, 2026-10-13)
- Forecast run with only one junction, every corridor failed (21 Oct) → batches were keyed by the "farthest slot with counts", which varied per message, and Mohd Rafi re-sent 5 times in 2 minutes → batching fixed. (6ac00ca0, 2026-10-21)

### 26 Oct – 16 Nov
- Avg signal delay looked too high for the green wave (26 Oct) → the delay included the entry wait → measured after the first signal. (ca0ace4b, 2026-10-26)
- Every corridor showed LOS C (27 Oct) → whole-trip LOS, and both directions took the worse one → HCM urban-street LOS. A follow-on bug (LOS stuck at F from the first junction's oversaturation) was fixed with `path[1:]`. (ca0ace4b, 2026-10-27)
- Guide listed the wrong PCU factors (0.5 / 3.0) → corrected to Indo-HCM. (ca0ace4b, 2026-10-29)
- Vehicles overlapping in the 3D replay (14 Nov) → `obsrvAdjLn` was off, and turning vehicles from 2 all-movement lanes crossed in the box → calibration plus `turn_lane_discipline`; overlap-seconds 14,254 → 1,418. (e390faca, 2026-11-14)
- Corridor cards mixed definitions (16 Nov): speed / delay / GW / LOS after the first signal, TT / stops / length whole trip → all moved to after the first signal. (b3ac66ab, 2026-11-16)

### 19 – 25 Nov
- 3-hour scenario reported 7-minute counts (19 Nov) → Student cap → extrapolation. (99eec2fd, 2026-11-19)
- Scenario dashboard had no per-direction vehicle mix → `vehicle_mix` / `vehicles_per_hour` added per direction. (99eec2fd, 2026-11-19)
- **T6-08**, LOS F shown at a v/c below 1 (24 Nov) → the LOS used signal v/c while the message showed road v/c → one v/c everywhere (`corridor_pcu ÷ capacity_pcu`, free-left-adjusted), F ⇔ v/c > 1. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- Historic scenarios ran on placeholder traffic (T8-02): exactly 480 vehicles on every approach, identical at both junctions → ATCS-side, but the worker now warns "every approach has exactly N vehicles … placeholder demand, not recorded traffic". (99eec2fd, 2026-11-24)
- Forecasts on stale signal timing (T8-07) → timing about 2 h old (~87 s cycle vs ~110 s actual), and the 5-minute timing was never stored on Nagpur (link-only messages) → the `_signal_timing` store with same-time-earlier-day timing. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- Monitoring PCU / Capacity / V/C cards showed 0.0 (24 Nov) → the strict new format dropped `corridor_pcu` / `combined_capacity_pcu` / `capacity_pcu`, and the backend keeps only its old schema → keys restored (`cc708367354c`). (d586eefb, 2026-11-24)
- Corridor queue summed every approach → `direction_queue` now sums `avg_queued_vehicles` over the downstream approaches only (`passed[1:]`). (d586eefb, 2026-11-24)
- Junction v/c didn't match the app's PCU ÷ capacity (25 Nov) → changed to `pcu ÷ capacity_pcu` (`bcf8a24c24a1`). (d586eefb, 2026-11-25)

### SUMO engine bugs (17 Nov)
- Low recorded-vehicle match (72%) → vehicle types calibrated, warm-up 150 s, mid-block side-road exits added. (49523fb9, 2026-11-17)
- Thousands of collisions reported → `--collision.mingap-factor 0`. (49523fb9, 2026-11-17)
- A `_calibration_comment` key broke the vehicle types → keys starting with `_` are filtered out. (49523fb9, 2026-11-17)

---------------------------------------------------------------------------------------------------

## 4. TRIED AND ABANDONED

### Platform and tools
- **Running the worker in Docker.** Abandoned: Vissim needs a Windows desktop session and its licence. Only the receiver is dockerized. (dce2b0ea, 2026-10-01)
- **Building the receiver image on the dev laptop.** Docker Desktop was broken: stale AF_UNIX socket files (WinError 1920) and a hung engine VM. The first build happened on the Linux PC instead. (dce2b0ea, 2026-10-01)
- **Vissim demo version.** It writes no evaluation output: no save, ≤ 1,800 s, no COM. A licence was needed; Student is used. (dce2b0ea, 2026-10-02)
- **Vissim's own emission options** (node evaluation, EMaaS, EnViVer). Replaced by our own model, for the reasons in section 2. (dce2b0ea, 2026-10-01)
- **Live signal priority via Vissim COM.** The Student licence blocks the automation interface: Vissim exits when started for it. The priority demo instead plans the stage timing from GPS first, then simulates it ("approach A"). (6ac00ca0, 2026-10-22)
- **GitHub push.** It failed with 403; the account signed in on this PC has no write access to syednhussain5/ATCS. Nothing has been pushed. (ca0ace4b, 2026-10-27)

### Considered, not done
- **Moving the worker to an office PC.** Considered on 5 Oct; the PC would need to reach 10.11.50.111:5672. The worker stayed on the Nagpur PC. (1c4ec827, 2026-10-05)
- **Separate input queues for Vissim** (`simulation_data_vissim` …), to avoid sharing with other readers. Proposed on 2 Oct; not needed once the competing readers were gone. (dce2b0ea, 2026-10-02)
- **Uploading responses to MinIO.** Offered; not done. The worker only *reads* MinIO. (1c4ec827, 2026-10-02)
- **Publishing failed forecast messages for skipped slots.** Offered on 9 Oct; outcome unclear. Per-corridor messages with `status: failed` for missing junctions do exist since 8 Oct. (db0d1f3e, 2026-10-09) (fdaac9ab, 2026-10-08)
- **Conflict areas for in-box turning overlaps.** Offered, not done; `turn_lane_discipline` chosen instead. (e390faca, 2026-11-14)
- **A SUMO RabbitMQ worker.** Offered twice, not taken up, so live traffic stays on Vissim. **SUMO for long scenarios** was recommended on 19 Nov; the user chose extrapolation in Vissim. (49523fb9, 2026-11-17) (99eec2fd, 2026-11-19)
- **Writing dev tickets** from the Swarco comparison: the user said "Not now". (b4c573ad, 2026-11-19)

### Superseded designs
- **The original green-wave metric** (signal band only). Kept under other names; replaced by the vehicle-based measure. (fdaac9ab, 2026-10-08)
- **The first two-way green-wave objective** (whole-corridor through band). Impossible in both directions; replaced by per-road bands. (ca0ace4b, 2026-10-26)
- **Corridor v/c = signal v/c (first T6-08 fix).** Replaced the same day by road PCU ÷ capacity. (d586eefb, 2026-11-24)
- **The first strict 4-format version** (`85be1e342898`). Monitoring showed zeros; replaced within an hour by `cc708367354c`. (d586eefb, 2026-11-24)
- **The forecast "first slot".** Its result arrived after the slot ended; replaced by the last slot. (3b4b4c7e, 2026-10-07)

---------------------------------------------------------------------------------------------------

## 5. WHY A SECOND ENGINE (SUMO) EXISTS, AND WHY PEDESTRIANS ARE OFF

### SUMO
- **Origin.** On 17 Nov the user asked: "we are making a major change in our system, don't change the existing code, instead of using vissim software install sumo software … and instead of sending the visualization of vissim's i want our own visualization more realistic with gmap integration … clean and clear". It was built as a separate `sumo_sim/` package. (49523fb9, 2026-11-17)
- **The case for SUMO, as the session put it.** It is the better fit for the always-on pipeline, mainly because of licensing and running conditions: it is free and open source, and has no time or network-size limit. That compares with Vissim Student's 600 s per run and 1 km box, which forced the 440-s cap and the extrapolation. (49523fb9, 2026-11-17) (99eec2fd, 2026-11-19)
- **The case for keeping Vissim.** (49523fb9, 2026-11-17)
  - The pipeline is complete there: scenarios, forecasts and the RabbitMQ worker. (49523fb9, 2026-11-17)
  - Lateral driving behaviour for mixed traffic is more mature, and already calibrated. (49523fb9, 2026-11-17)
  - It fed the roads between junctions better: 104% of recorded vehicles vs 77% in SUMO. (49523fb9, 2026-11-17)
  - It has real free-left slips; SUMO queues free-left traffic with the rest, so Raja Rani S1's free-left travel time came out at 187 s. (49523fb9, 2026-11-17)
  - Consultants, PWD/NHAI and academic reviewers accept Vissim results without question. (49523fb9, 2026-11-17)
  - It has the 3D view. (49523fb9, 2026-11-17)
- **What SUMO does.** It reads the same inputs (junction_info, stage timing, vehicle records) and reuses the worker's helpers read-only. It produces the same message format key by key, for periodic, scenario (with acks), forecast and forecast-request. It has demand modes exact / continuous / flow, and its own Leaflet viewer that switches to Google Maps when `GOOGLE_MAPS_API_KEY` is set. (49523fb9, 2026-11-17)
- **Status as last known.** (49523fb9, 2026-11-17)
  - No SUMO queue worker exists, so live traffic still goes to Vissim. (49523fb9, 2026-11-17)
  - The Nagpur install steps were given (`sumo_sim\setup_sumo.bat` into `.venv`, offline wheels possible), but whether they were ever run there is unclear. (49523fb9, 2026-11-17)
  - Forecasts were tested only on synthetic inputs. (49523fb9, 2026-11-17)
  - No automatic run cleanup (about 5 MB per run). (49523fb9, 2026-11-17)
  - `sumo_sim\runs` must be deleted before `make_deploy_package.bat`, which doesn't exclude it. (49523fb9, 2026-11-17)

### Pedestrians
- **Off by default in the Vissim model.** The pedestrian code only adds conflicts where crossing lines actually cross. (dce2b0ea, 2026-09-30)
- **Reason given:** "pedestrians are switched off, because the ATCS feed has no pedestrian counts". Pedestrian metrics would appear on their own if pedestrians were switched back on. (dce2b0ea, 2026-10-01)
- On 17 Nov they were still "switched off in your setup today, but you could turn them on" (Viswalk). SUMO models no pedestrians at all. (49523fb9, 2026-11-17)

---------------------------------------------------------------------------------------------------

## 6. ITEMS WAITING ON THE ATCS / BACKEND / INPUT TEAMS (status as last known)

### Input data (the team sending 5-minute data, forecasts, scenarios)
- **Forecast availability.** (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  - 2–9 Oct: every `simulation-forecast` arrived `available: false`, all 24 slots with empty counts, so there were no forecast results. (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  - 13 Oct: only the last slot was empty (worked around). (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  - 13 Oct 16:50 IST: GPO Square's forecasts stopped; GPO and Raja Rani stopped entirely from 15 Oct; Ahinsa's forecast stopped 21 Oct 12:40. (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  - 18 Nov: the RFP checklist notes the platform's forecast "always returns 'Forecast unavailable'". (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  - 24 Nov: T8-07 "missing forecast slots / no GPO forecasts" still owed by ATCS (In progress). (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
  (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09) (6ac00ca0, 2026-10-21) (aa80c403, 2026-11-19) (d586eefb, 2026-11-24)
- **Forecast counts too high.** On 24 Nov, 13:40–14:45, forecast ÷ recorded was: (99eec2fd, 2026-11-24)
  - GPO ×1.79 (S1 ×2.0, S2 ×1.9); (99eec2fd, 2026-11-24)
  - Raja Rani ×1.56; (99eec2fd, 2026-11-24)
  - Mohd Rafi ×1.56 (S4 ×5.0: 636 forecast vs 128 recorded); (99eec2fd, 2026-11-24)
  - Ahinsa ×1.35; (99eec2fd, 2026-11-24)
  - Ladies Club ×1.29. (99eec2fd, 2026-11-24)
  Ahinsa's S2 and S3 are swapped in the forecast relative to the detector data. Evidence: `forecast_vs_actual_24nov.csv`. Open. (99eec2fd, 2026-11-24)
- **5-minute data gaps by junction:** (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  - Ladies Club offline on 2 Oct (user-confirmed); (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  - GPO stopped after the 7 Oct 18:15 period; (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  - GPO and Raja Rani silent from 15 Oct (18:35 / 18:25); (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  - 14 Nov: Ladies Club and GPO sent `vehicles: 0` with empty `vehicle_count` (signals running), then nothing from about 11:30; Mohd Rafi only 1–11 vehicles per 5 min; (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  - 24 Nov: Raja Rani and Ladies Club missing while their controllers were in **ATCS mode** (the VA-mode junctions kept sending). (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
  These are recurring; each was reported as input-side. (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08) (6ac00ca0, 2026-10-21) (e390faca, 2026-11-14) (99eec2fd, 2026-11-24)
- **Ahinsa Chowk data.** (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06)
  - 2 Oct: MinIO 404 for its files, fixed on the ATCS side by 23:03 that day. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06)
  - 2 Oct: detector warning, 100% of recorded vehicles inside their own green, suggesting discharge-only detection. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06)
  - 6 Oct: S3 (West High Court Road South) sent no vehicles, so northbound Ahinsa → Mohd Rafi had no corridor travel time. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06)
  Current status of the detection issues: unclear. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-06)
- **Mohd Rafi signal timing.** On 21 Oct it contained only stage S2. Vissim reported "Signal group 1/3/4 has no switching command", so those approaches stayed red all run. Status: unclear. (6ac00ca0, 2026-10-21)
- **Junction names misspelt "Sqaure"** (Mohd Rafi Sqaure, Ladies Club Sqaure, Raja Rani Sqaure) in ATCS records. The worker matches by controller id, so this is not blocking. It was still present on 19 Nov; open point 3 in `docs/ATCS_HANDOVER.md`. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-19)
- **Two ids per junction** (`junction_id` vs `junction_controller_id`). In the 5-minute data `junction_id` is the controller id. The worker matches by name plus the config prefixes; the scenario junction ids 3cc5cba9 and f1985d44 are not in config. Open point 4. (dce2b0ea, 2026-10-02)
- **Historic replay on placeholder demand** (T8-02): ATCS must send the counts recorded on the selected date and refuse dates without data. In progress. (d586eefb, 2026-11-24)

### ATCS backend / API
- **Oversized scenario records.** ATCS stores the scenario's own input payloads 4 times (288–484 KB each, records up to 5.8 MB); our response is 22–37 KB. They should drop the embedded `payloads`, since `payload_url` is used. Open point 5; status unclear. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-02)
- **Two ATCS backend consumers on every result queue** (172.20.0.1, two connections; 5 Oct). RabbitMQ splits messages between them, so about half can be lost. On 14 Nov there were still 2 consumers, and junction messages were delivered about 10 times each (14,756 deliveries for 1,381 published), probably nack/requeue. Not acted on; status unclear. (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
- **PCU/hr labelling:** (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
  - T3-07 (Blocked): "Avg Junction Flow Rate" 8–12× too low; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
  - T6-02: "Avg Corridor Flow Rate"; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
  - Performance page "109 PCU/hr", which is one window; (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
  - Junction Performance Report "169,198 PCU/hr", a period total. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
  The backend averages per-window PCU; it should use `demand_pcu_h`, or `corridor_pcu × 3600 ÷ window`. Open. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25) (b4c573ad, 2026-11-19)
- **Backend schema.** It stores corridor-performance in its old schema and drops unknown keys, which caused the 24 Nov zeros. Resolved by matching the formats. Since 25 Nov the "Average Stops Per Vehicle" row in the Junction report will be empty: either the backend removes the row or a stops key comes back. (d586eefb, 2026-11-24) (d586eefb, 2026-11-25)
- **Live Prediction flow mapping.** Predicted "flow" = `corridor_flow_veh_h` (all road vehicles, 2,126.5) is compared with actual "flow" = `vehicles_per_hour` (end-to-end vehicles only, 250.5), an apparent 8.5× gap. The backend should use the same key for both. Open. (99eec2fd, 2026-11-24)
- **Forecast chart line missing.** `chart_data` had one isolated forecast point; set `forecast` / `conf_low` / `conf_high` on the last point that has a `today` value (`GET /v1/users/corridor_forecast/{id}`). Status unclear (19 Nov: 13 chart points, working). (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
- **Simulation Studio rows** written into `corridor_performance` have `direction: "UNKNOWN"`, empty legs, roads and classes. Seen 19 Nov; status unclear. A scenario (`e03f0043…`) was missing from the output entirely; it was never checked on the deployed worker. (b4c573ad, 2026-11-19)
- **Performance panel PCU.** `total_vehicles == pcu_traffic_demand` in every row, with `classes` null, so the PCU conversion isn't running there. Seen 19 Nov. (b4c573ad, 2026-11-19)
- **Other backend items from the bug sheet:** T6-09 (24-hour view slow, whole messages sent) and T8-08 (internal IPs in API responses). (d586eefb, 2026-11-25)

### ATCS frontend / dashboard
- Scenario results page: (99eec2fd, 2026-11-24)
  - the composition card sums `junctions[].stages[].vehicle_mix`, giving 1,044 instead of the 30 northbound vehicles; (99eec2fd, 2026-11-24)
  - "vs Base" reads the wrong field (GPO S4 `vehicles_arrived`) and should compare `vehicles_per_hour` from the same corridor and window; (99eec2fd, 2026-11-24)
  - the green-wave header doesn't follow the direction tab; (99eec2fd, 2026-11-24)
  - `warnings` are not shown. (99eec2fd, 2026-11-24)
  Open as of 24 Nov. (99eec2fd, 2026-11-24)
- T6-05: the LOS card is for the latest 5 min while the other cards are range averages. Example: v/c 0.77 with LOS F, where the latest window really was v/c 1.09. Open. (d586eefb, 2026-11-25)
- Performance page: (d586eefb, 2026-11-24)
  - its "latest" values are the oldest record (the API sends newest first); (d586eefb, 2026-11-24)
  - "24 Hours" covers only about 4 h (50 of 265 records); (d586eefb, 2026-11-24)
  - corridor view V/C 0.32 where it should be 0.22; (d586eefb, 2026-11-24)
  - Reports "Avg Junction Flow Rate". (d586eefb, 2026-11-24)
  Open. (d586eefb, 2026-11-24)
- Earlier dashboard problems (outcome unclear): (381794a3, 2026-10-07) (fdaac9ab, 2026-10-08)
  - 7 Oct: Mohd Rafi → Ahinsa travel time, speed and delay halved by an empty record in the average; (381794a3, 2026-10-07) (fdaac9ab, 2026-10-08)
  - 7–8 Oct: time-space diagram delay calculation problems. (381794a3, 2026-10-07) (fdaac9ab, 2026-10-08)
- ATCS app bugs found on 19 Nov: (b4c573ad, 2026-11-19)
  - `cycle_length_s` inflated by about 20 s (amber added twice: 148 s shown vs 106 s real); (b4c573ad, 2026-11-19)
  - Signal Control G/Y/R panel shows "—", and V/C is a constant 1.20/1.20/1.20/0.80; (b4c573ad, 2026-11-19)
  - cycle numbering differs between screens; (b4c573ad, 2026-11-19)
  - Stage Split gaps; (b4c573ad, 2026-11-19)
  - `/traffic` and `/alerts` sign the user out; (b4c573ad, 2026-11-19)
  - Live Wall cameras stuck on "Connecting…"; (b4c573ad, 2026-11-19)
  - a 20-min forecast gap; (b4c573ad, 2026-11-19)
  - "Fixed Plan" tagged VA; (b4c573ad, 2026-11-19)
  - a Schedules gap 06:50–07:00; (b4c573ad, 2026-11-19)
  - `is_master` (Ladies Club is master) returned but not shown. (b4c573ad, 2026-11-19)
  Status unclear. (b4c573ad, 2026-11-19)
- Other bug-sheet rows owned by frontend/backend: T8-01, T8-03, T8-04 (comparison page uses `end_to_end_*` and picks a "best run" for identical runs), T8-05 and T8-06. (d586eefb, 2026-11-25)
- Swarco gaps (product backlog, not bugs): planned vs actual per cycle, predicted cycle (imFlow), per-lane X tooltip, master/slave corridor, detector status board, force detectors, Man Shift / Reset Det Faults and similar commands. RFP checklist: 70 of 109 rows implemented (64.2%). (b4c573ad, 2026-11-19) (aa80c403, 2026-11-19)

### Unanswered questions to the ATCS team
- Was 10.11.50.111 or RabbitMQ down on 5 Oct, 15:38–18:10 IST? The answer is not recorded. (26c3148c, 2026-10-05)
- Can they handle the worker's own `vissim-simulation-ack`? Never confirmed; `send_ack` stays false. (dce2b0ea, 2026-10-02)
- The broker password should be changed, since it was shared in chat several times (not reproduced). (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13)

---------------------------------------------------------------------------------------------------

## 7. ERROR / WARNING PATTERNS SEEN (wording → cause → action)

### Connection and queues
- `[ERROR] the 'pika' package is needed: pip install pika`, later reworded `[ERROR] the 'pika' package is missing: run setup_windows.bat (it installs it into .venv)`, each followed by `worker stopped - exit code 1 - restarting in 30 s`. (dce2b0ea, 2026-10-02)
  - Cause: `.venv` missing, for example after the folder was deleted and re-pasted. (dce2b0ea, 2026-10-02)
  - Fix: run `setup_windows.bat`; the loop picks it up. (dce2b0ea, 2026-10-02)
- "another vissim_queue_worker.py is already running" (exit code 3). (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-07)
  - Cause: a second start; the lock file is `vissim_models\_queue\worker.lock`. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-07)
  - Harmless. Two `python.exe` per worker is normal (the `.venv` launcher plus the child). (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-07)
- `[CONN] RabbitMQ not reachable / connection lost: … 10054 'An existing connection was forcibly closed by the remote host'`, then `OSError(10065, ...)` (host unreachable). (26c3148c, 2026-10-05)
  - 5 Oct, 15:38–18:10 IST. No Windows events on the PC, so the server or network side. (26c3148c, 2026-10-05)
  - The worker retries and reconnected by itself. (26c3148c, 2026-10-05)
- `[ERROR] RabbitMQ not reachable: TCP connection attempt timed out: '10.11.50.111':5672`. (db0d1f3e, 2026-10-09)
  - Seen on the dev laptop, which has no route to the ATCS network. Expected. (db0d1f3e, 2026-10-09)
- `[WARN] queue 'forecast-request' exists with other settings ((406, "PRECONDITION_FAILED - inequivalent arg 'x-queue-type' for queue 'forecast-request' in vhost '/': received none but current is the value 'quorum' of type 'longstr'")); using it as it is`. (6ac00ca0, 2026-10-13) (d586eefb, 2026-11-24)
  - Cause: the backend created the queue as a quorum queue. (6ac00ca0, 2026-10-13) (d586eefb, 2026-11-24)
  - Harmless. (6ac00ca0, 2026-10-13) (d586eefb, 2026-11-24)
- `[ERROR] … did not accept` / `outbox not sent yet`: processed but not delivered. Messages stay in the outbox and are retried. By contrast, `RESULT … COMPLETED -> '<queue>'` means the broker accepted the message. (6ac00ca0, 2026-10-21)

### Input data
- `RESULT junction-performance Ahinsa Chowk FAILED -> 'junction_performance_queue' (0.5 KB): Ahinsa Chowk: could not fetch the traffic data from http://10.11.50.111:9000/atcs-simulation/ahinsa_chowk/2026-10-02/sim_0229_190000.json: HTTP Error 404: Not Found`. (dce2b0ea, 2026-10-02)
  - Cause: the file was missing in MinIO (ATCS side). Resolved the same day. (dce2b0ea, 2026-10-02)
- `[WARN] forecast: junction data skipped - <junction>: the forecast has no vehicles - the forecast is marked not available ('available': false)`. (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09)
  - Later form: `… forecast slot 2026-10-09 12:05:00 has no vehicles - it is marked not available ('forecast.slots[23].available': false)`. (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09)
  - Cause: the ATCS forecast had no data. Skipped messages are saved in `vissim_models\_queue\_skipped\forecast\`. (dce2b0ea, 2026-10-02) (db0d1f3e, 2026-10-09)
- `RESULT forecast-simulation <slot> corridor <id> FAILED -> 'forecast-response' …: Palm Road: Ladies Club Square - GPO Square: no forecast data from Ladies Club Square; corridor not evaluated`. (6ac00ca0, 2026-10-13)
  - Cause: a junction's forecast was missing for that slot. (6ac00ca0, 2026-10-13)
- Forecast-request error: `GPO Square: the latest forecast received covers 2026-10-13 16:50 - 2026-10-13 18:50, not 2026-10-13 19:20 (request timestamp + horizon)`. (6ac00ca0, 2026-10-14)
  - Cause: GPO's forecasts had stopped. (6ac00ca0, 2026-10-14)
- `Ladies Club Square -> Ladies Club Square: no vehicles ('vehicle_count' / 'vehicle_info' is empty)`. (e390faca, 2026-11-14)
  - Cause: ATCS sent zero vehicles. The junction is dropped and gets a failed message; no corridor is produced. (e390faca, 2026-11-14)
- Batch log lines: (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - `periodic: <junction> received (period ending HH:MM) - n/5 junctions of the batch`; (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - `batch … closed (every junction sent its data)`, `… (data of the next period arrived)`, or "waited 300 s for the other junctions"; (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - a late arrival is logged as "arrived after its period had been simulated". (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
  - Batch `request.json` has `collected.missing` and `closed_because`. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24)
- Detector warning: ≥ 95% of a junction's recorded vehicles fall inside their own stage's green (Ahinsa 100%), i.e. discharge-only detection. (dce2b0ea, 2026-10-02)
- Placeholder warning: "every approach has exactly N vehicles … placeholder demand, not recorded traffic". (99eec2fd, 2026-11-24)

### Vissim
- `.err` "vehicle input could not be finished", e.g. `Vehicle input 1: Mohd Rafi Square S2 car (exact replay) could not be finished completely (remain: 19 vehicles). (demand > capacity: latent queue)`. (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-22) (dce2b0ea, 2026-10-02)
  - Cause: real oversaturation, where demand exceeds capacity (Mohd Rafi S2 about 2,700 veh/h, 2.8× capacity). Not a model error. (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-22) (dce2b0ea, 2026-10-02)
  - Reported as `vehicles_unable_to_enter` / latent demand. (26c3148c, 2026-10-06) (6ac00ca0, 2026-10-22) (dce2b0ea, 2026-10-02)
- `note: N vehicles removed after waiting 60 s for a lane change` (lines containing "was removed" in Vissim's `.err`). (6ac00ca0, 2026-10-22) (3b4b4c7e, 2026-10-07)
  - Counted in `data_quality.vehicles_removed_lane_change`: 0–4 in normal runs, 15 in the broken forecast of 7 Oct. (6ac00ca0, 2026-10-22) (3b4b4c7e, 2026-10-07)
- `Signal group 1 has no switching command …` (groups 1, 3, 4 at Mohd Rafi). (6ac00ca0, 2026-10-21)
  - Cause: the recorded stage timing contained only S2, so those approaches stayed red. (6ac00ca0, 2026-10-21)
- "Failed to create the evaluation directory" → path too long, MAX_PATH. "Static Vehicle Route … is not complete" → route destination placed before the slip join. Both fixed. (dce2b0ea, 2026-09-30)
- Vissim sometimes crashes at exit (AccessViolation in Utilities.dll, telemetry thread) **after** writing its outputs. Results are fine. (dce2b0ea, 2026-10-01)
- Build notes in `runner.log`: (dce2b0ea, 2026-10-02)
  - `Excluded road Mohd Rafi Square -> Raja Rani Square: 1440 m Sadar link cannot fit inside the Student 1 km x 1 km limit`; (dce2b0ea, 2026-10-02)
  - `Network rotated 36 deg to fit the Student 1 km x 1 km box (988 x 988 m)`; (dce2b0ea, 2026-10-02)
  - `Warm-up: 106 vehicles repeat the recorded arrivals …`. (dce2b0ea, 2026-10-02)
- Message note "fewer than 20 vehicles". Example: VIP Road westbound LOS E resting on 1 vehicle. Treat such values as unreliable. (dce2b0ea, 2026-10-02)

---------------------------------------------------------------------------------------------------

## 8. INFRASTRUCTURE FACTS

### Machines
- **10.11.50.111, the ATCS server.** (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
  - RabbitMQ broker on 5672 (vhost `/`, user `atcs`; the password is in `.env` only). (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
  - Management UI and API on 15672 (`/api/queues/%2F`, `/api/consumers`). (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
  - MinIO file store on 9000, bucket `atcs-simulation`; `/data/simulation/...` maps to `http://10.11.50.111:9000/atcs-simulation/...`. The MinIO console is "usually :9001" (unverified). (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
  - RabbitMQ runs in Docker there (172.20.0.2); ATCS backend consumers connect from the Docker gateway 172.20.0.1. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
  - Broker detail: `simulation_data` and `simulation-forecast` stopped at exactly 100 messages, suggesting a 100-message queue limit, so older data is dropped when no worker reads. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-03) (1c4ec827, 2026-10-05)
- **10.11.50.113, the Linux PC "backup-device"** (user `deco`). (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
  - Docker containers: (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
    - `vissim-result-receiver` (`~/vissim_receiver`, port 8780, pages `/`, `/latest`, `/api/results`, `/<request_id>/network_editor.html`, `/health`); (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
    - `atcs-coordinator`; (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
    - `minio-minio-1`; (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
    - `nagpur-rabbitmq`, a separate local broker the worker does **not** use (only `corridor_output_queue`, `junction_info_queue`). (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
  - Also addresses 100.75.130.247 and Docker bridges 172.17–21.0.1. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
  - The receiver reads `vissim_simulation_response` and `vissim_simulation_viewer`. Each queue gives a message to one reader, so on 5 Oct it was taking about a third of the viewer pages from ATCS. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
  - There is also a folder `~/ATCS_SIMULATION - VISSIM`. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05) (e390faca, 2026-11-14)
- **10.11.50.115, the Windows Vissim PC "DESKTOP-4B9AIRI"** (Windows user `Pc`). It runs the worker. (1c4ec827, 2026-10-04) (99eec2fd, 2026-11-24)
  - Folder `C:\Users\Pc\Desktop\ATCS_SIMULATION - VISSIM`. (1c4ec827, 2026-10-04) (99eec2fd, 2026-11-24)
  - Python 3.14.7 in `.venv`. (1c4ec827, 2026-10-04) (99eec2fd, 2026-11-24)
  - PTV Vissim 2026 (Student), `C:/Program Files/PTV Vision/PTV Vissim 2026 (Student)/Exe/Vissim260.exe`. A "PTV Vissim 2027 Training" install also exists, unused. (1c4ec827, 2026-10-04) (99eec2fd, 2026-11-24)
- **Dev laptop** (the user's). Project at `C:\Users\Syed Noorul Hussain\OneDrive\Desktop\ATCS_SIMULATION - VISSIM`, on Wi-Fi 192.168.1.213. It can't reach 10.11.50.x (no VPN), so all live checks happen on the Nagpur or Linux PC. Run folders on the laptop are old tests, e.g. `5min_all_20261002_215055` exists only here. (db0d1f3e, 2026-10-09) (e390faca, 2026-11-14)
- **ATCS portal** (built by another team): https://atcs.itms.katomaran.co.in (Next.js), API https://atcs-api.itms.katomaran.co.in. (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - Pages used: `/graphs`, `/monitoring`, `/simulation/forecast`, `/simulation/live-prediction`, `/analytics/performance`. (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - Logins are done by the user; a portal login was shared in chat once (not reproduced). (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)

### Remote access
- **RustDesk** (remote desktop plus File Transfer) is used to reach both PCs. Tabs seen: "198366684@backup-device" (Linux) and "197646068@desktop-4b9airi" (Windows Vissim PC). (e390faca, 2026-11-14) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- A RustDesk password was shared in chat (not reproduced). The assistant refused to use it and advised changing it. (e390faca, 2026-11-14) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)
- RustDesk File Transfer once dropped the file straight into the worker folder instead of the Desktop. (e390faca, 2026-11-14) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-24)

### Time zone quirk on the Nagpur PC
- Its Windows clock is on a US time zone: UTC−7 on 2 Oct (12.5 h behind IST), Pacific UTC−8 on 24 Nov (13.5 h behind). (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
- File "Date modified", process CreationDate and cmd `%date% %time%` lines show that zone. Folder names and worker log lines are IST. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
- Advised: set "(UTC+05:30) Chennai, Kolkata, Mumbai, New Delhi" with automatic time. Whether it was done: not done as of 24–25 Nov (process times still Pacific). (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)

### Folders on the Nagpur PC
- `vissim_models\_queue\worker.log` (rotated `worker.log.1` …) and `worker.lock`. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-24)
- Request folders `vissim_models\_queue\<request_id>\`: `request.json`, `traffic_*.json`, `scenario.json`, `runner.log`, `response.json` (a `[[kind, msg]]` list; only the message is published), `message_N_*.json`, `viewer.json` / `viewer_message.json`. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-24)
- `_pending`, `_skipped\<mode>`, `_forecast` (latest forecast per junction), `_forecast_results`, `_signal_timing`. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-24)
- Run folders `vissim_models\5min_*`, `forecast_all_*`, `forecast_custom_*`, `scenario_*`, each holding `nagpur_atcs.inpx`, `model_manifest.json`, `input_*.json`, `results\report.html`, `results\vissim_kpis.json` and `simulation_results.json`. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-24)
- Forecast batch id `forecast_YYYYMMDD_HHMMSS_xxxxxx` ≠ run id `forecast_all_YYYYMMDD_HHMMSS`; the batch's `runner.log` names its run. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-24)

### Windows settings for unattended running (advised; the user ran them themselves)
- `powercfg` standby, hibernate and disk timeouts set to 0, `/hibernate off`, USB selective suspend off, lid "Do nothing", network adapter power saving off. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06) (26c3148c, 2026-10-07)
- Windows Update: manual active hours (18 h), "Get me up to date" off. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06) (26c3148c, 2026-10-07)
- Sysinternals **Autologon** for the worker's user: Vissim needs a signed-in session, so a service won't do. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06) (26c3148c, 2026-10-07)
- BIOS "Restore on AC power loss → Power On"; wired network. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06) (26c3148c, 2026-10-07)
- In PDF form: `docs/Nagpur_PC_Worker_Commands.pdf`. The user ran "all these" on 7 Oct; whether Autologon and the BIOS setting were applied is unclear. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06) (26c3148c, 2026-10-07)

### Autostart and processes
- `start_worker_background.bat` runs a restart loop (30 s) in a minimized window "ATCS Vissim worker". Closing that window stops the worker. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06)
- `install_autostart.bat` starts it at user **logon** (`--remove` to undo). A reboot leaves the PC at the login screen unless Autologon is set. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06)
- To stop: kill both the `cmd.exe` loop (`*start_worker_background.bat*--loop*`) and `python.exe` (`*vissim_queue_worker.py*`). Stopping only python makes the loop restart it with the new file. (1c4ec827, 2026-10-04) (26c3148c, 2026-10-06)

### Licence and disk
- **Licence:** Vissim 2026 **Student**: 600 s per run, a 990 m / 1 km network box, 10 signal controllers, no COM. Full licence recommended for production (`VISSIM_LICENSE=full` in `.env`); Student terms are for study. (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01)
- **Disk:** (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01) (49523fb9, 2026-11-17)
  - Vissim runs are about 37 MB each, kept 3 days, pruned hourly; warning under 10 GB free; manual runs and unprocessed work are never deleted. (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01) (49523fb9, 2026-11-17)
  - Viewer pages are kept 2 h on the worker (`viewer.keep_hours`). (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01) (49523fb9, 2026-11-17)
  - The receiver keeps pages until `expires_at`; results `VISSIM_RESULTS_KEEP_DAYS` (30 in the example). (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01) (49523fb9, 2026-11-17)
  - SUMO runs about 5 MB each, no cleanup. (dce2b0ea, 2026-09-30) (dce2b0ea, 2026-10-01) (49523fb9, 2026-11-17)

### Queues
- Inputs: (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `simulation_data` (type `simulation-data`, 5-minute); (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `simulation_scenario`; (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `simulation-forecast`; (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `forecast-request` (quorum; added 13 Oct); (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `vissim_simulation_request`. (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
- Outputs: (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `junction_performance_queue`; (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `corridor_performance_queue`; (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `simulation_scenario_response` (scenario results plus `simulation-ack`); (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `forecast-response` (`forecast-simulation`, `forecast-response`, `forecast-ack`); (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `vissim_simulation_viewer`; (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
  - `vissim_simulation_response`. (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)
- Hyphens vs underscores matter: `simulation-forecast` and `forecast-response` use hyphens. (dce2b0ea, 2026-10-02) (6ac00ca0, 2026-10-13) (b4c573ad, 2026-11-19)

### Corridors and junctions
- Corridors (config key → ATCS id → our name / ATCS name): (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08)
  - `ahinsa_mohd_rafi` → 847e19e5-9202-4786-b599-535e634c47e7 → West High Court Road / "Mohd Rafi to Ahinsa"; (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08)
  - `ladies_gpo` → e2239407-5868-4973-9427-a00019902875 → VIP Road, renamed Palm Road on 5 Oct / "Ladies to GPO"; (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08)
  - `raja_rani_gpo` → 4e2b50ab-51f5-4a5c-be35-b32816d52cf1 → Residency Road, renamed East High Court Road / "GPO to Rajarani". (dce2b0ea, 2026-10-02) (fdaac9ab, 2026-10-08)
- Junction controller/id prefixes in config: Ladies Club fc687dac / 50a24db2; GPO 0346232c / 4067624e; Raja Rani a68d9958; Mohd Rafi 204d02f4; Ahinsa 226b07b1. (dce2b0ea, 2026-10-02)
- ATCS messages carry a per-junction `device_id` such as b8:27:eb:… (for example b8:27:eb:94:19:a5 for Ladies Club). (26c3148c, 2026-10-06) (99eec2fd, 2026-11-24)
- Distances: (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  - Ahinsa–Ladies Club 419 m; (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  - Ladies Club–Mohd Rafi 498 m; (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  - Palm Road (Ladies Club–GPO) 444 m stop line to stop line, trip about 547 m; (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  - Raja Rani–GPO about 460 m; (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  - Mohd Rafi–Ahinsa trip about 990 m. (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
  The ATCS time-space diagram shows 442 / 458 / 919 m. (ca0ace4b, 2026-10-26) (aa80c403, 2026-11-19)
- Controller modes (from ATCS mode-change reports): ATCS, VA, flash, all-red. ATCS periods about 10:00–18:00 and 21:00–22:30, with a scheduled VA change around 18:05 (T8-07). (8874e5ec, 2026-11-18) (99eec2fd, 2026-11-24)

---------------------------------------------------------------------------------------------------

## 9. PEOPLE / TEAMS / CONTACTS (names and roles only)

- **The project owner and departing developer:** an intern on the simulation side, at Katomaran Technologies. He receives inputs from the ATCS "input team", validates and simulates them, and sends responses to the "backend team". T6-08 on the bug sheet was assigned to him as "Syed". He started on ATCS around 20 Aug 2026. (d586eefb, 2026-11-24) (4ea9a97b, 2026-10-22)
- **ATCS input team:** sends the 5-minute data, forecasts and scenarios over RabbitMQ and MinIO. They are the ones to ask about missing junctions, zero counts and forecast quality. (99eec2fd, 2026-11-24)
- **ATCS backend team:** consumes the result queues, stores results, serves the portal API. It runs two consumers per result queue. Bugs T3-07, T6-02, T6-09 and T8-08 are theirs. (99eec2fd, 2026-11-24) (d586eefb, 2026-11-25)
- **ATCS frontend / dashboard team:** the portal pages (Monitoring, Live Prediction, Analytics, Simulation Studio). Bugs T6-05, T8-01/03/04/05/06 are theirs. (d586eefb, 2026-11-25)
- **Front-end developer:** given `frontend_handoff/junction_info.json` to draw the road UI. Name not given. (49523fb9, 2026-11-17)
- **ATCS forecast team / forecast service:** produces `simulation-forecast`. (99eec2fd, 2026-11-24)
- **Tester(s):** own the bug sheet's Re-test column (empty as of 25 Nov; "Fixed" there means deployed, not verified). (d586eefb, 2026-11-25)
- **"Saran":** did the review behind the 18 Nov "ATCS Nagpur — RFP Compliance Checklist vs. Live Platform". (aa80c403, 2026-11-19)
- **A friend/colleague of the owner:** will work on a corridor-PCU method; `docs/CORRIDOR_PCU_HANDOFF.md` was written for them. Name not given. (99eec2fd, 2026-11-24)
- **Whoever runs the ATCS server, RabbitMQ and MinIO:** asked to change the broker password, explain the 5 Oct outage and give out MinIO credentials. Not named. (dce2b0ea, 2026-10-02) (26c3148c, 2026-10-05)
- **Third parties seen in recordings:** (b4c573ad, 2026-11-19) (9b393685, 2026-11-18)
  - Swarco (MyCity / imFlow / TC-PC), the incumbent system in the Nagpur IITMS pilot reviews of 17–18 Nov; (b4c573ad, 2026-11-19) (9b393685, 2026-11-18)
  - Iteris presenters "Scott" (ClearGuide) and "Kyle" (ClearAsset), from a sales call. (b4c573ad, 2026-11-19) (9b393685, 2026-11-18)
- "Mr. Lokesh V" is thanked in the owner's internship review deck; his role is not stated. (68920afd, 2026-11-10)

---------------------------------------------------------------------------------------------------

## 10. VALIDATION / ACCURACY RESULTS

### Internal checks
- `verify_metrics.py`: 1,785 of 1,785 formula and consistency checks passed. Worked examples matched the parser 19/19. (dce2b0ea, 2026-10-02)
- Slip-road change: network delay 80.0 s vs 80.4 s before. A build with and without the deploy-hardening changes was byte-identical. (dce2b0ea, 2026-09-30)
- Stops: ours 1.73 per vehicle vs Vissim's own count 2.57 (different stop definition). (dce2b0ea, 2026-10-02)
- Emissions: the junction sum is within 10% of the network total; network about 1,461 kg CO2/h on a 5-minute run. Raja Rani example: 154 l/h fuel plus 4.9 kg/h CNG, 379 kg CO2/h, 155 g/veh-km, 19% emitted while idling. (dce2b0ea, 2026-10-01)

### Simulated vs recorded vehicles (data_quality)
- 2 Oct: 325 of 325 recorded vehicles arrived. (dce2b0ea, 2026-10-02)
- Scenario test2 (2 Oct): boundary 89.7%, internal 89.7%. (1c4ec827, 2026-10-02)
- Raja Rani–GPO scenario (3 Oct): 95.6% / 100%. (1c4ec827, 2026-10-03)
- 5 Oct scenario: internal 85.6%. (26c3148c, 2026-10-05)
- 19 Nov scenarios: 95.9% / 96.5% and 97.4% / 112.4%. (99eec2fd, 2026-11-19)
- Discharge ÷ saturation flow: 0.69–0.95. (1c4ec827, 2026-10-02) (99eec2fd, 2026-11-19)
- After the 14 Nov calibration: match 88.5% → 91.4%, discharge 0.93 unchanged, network delay 60.8 → 61.1 s, overlap-seconds −90%. (e390faca, 2026-11-14)
- Vissim vs SUMO on the 5 sample junctions: (49523fb9, 2026-11-17)
  - Vissim internal roads 104% (boundary 92.8%, internal 103.8%, discharge 0.95); (49523fb9, 2026-11-17)
  - SUMO boundary 94%, internal 76.6%; (49523fb9, 2026-11-17)
  - SUMO exact mode 87% matched, continuous mode 83%. (49523fb9, 2026-11-17)

### Against the ATCS dashboard and diagrams
- 7 Oct, Ladies → GPO on Monitoring: 122.2 s / 75.3 s / 16.1 km/h, matching a local run (121.8 / 75.5 / 16.2). This was before the stage-numbering fix. (381794a3, 2026-10-07)
- 26 Oct: green wave both directions exactly 71% vs the time-space diagram. Delay ÷ (1 − GW) ≈ 21–22 s per stopped vehicle across all screenshots (5.4 s / 75%, 9.3 s / 56%, 12.6 s / 43%). (ca0ace4b, 2026-10-26)
- 27 Oct, new LOS on Nagpur: Mohd Rafi–Ahinsa 5 runs, LOS A at 87–92% of free-flow speed (old method: C). (ca0ace4b, 2026-10-27)
- 16 Nov: the ATCS Analytics and corridor dashboards' arithmetic matches the raw API. The issues were labelling and definitions. (b3ac66ab, 2026-11-16)
- 19 Nov: (99eec2fd, 2026-11-19) (b4c573ad, 2026-11-19)
  - scenario dashboard NB green wave 60.0%, TT 85.1, delay 41.8, speed 20.7, stops 0.5 and band 10.8 s all matched `response.json`; (99eec2fd, 2026-11-19) (b4c573ad, 2026-11-19)
  - the composition card did not match (1,044 vs 30); (99eec2fd, 2026-11-19) (b4c573ad, 2026-11-19)
  - forecast junction `capacity_pcu_h` sums verified on the deployed worker (Raja Rani 3,612, GPO 4,291, combined 7,903). (99eec2fd, 2026-11-19) (b4c573ad, 2026-11-19)
- 24 Nov, Monitoring after `cc708367354c`: Mohd Rafi–Ahinsa 110.9 PCU / 202.0 capacity / V/C 0.55; Ladies–GPO 82.3 / 217.3 / 0.38. (d586eefb, 2026-11-24)
- 25 Nov, junction format on Nagpur: Raja Rani pcu 314.7 / capacity 386.3 / v/c 0.81 / LOS F; GPO 357.5 / 430.3 / 0.83 / E. Backend storage confirmed. (d586eefb, 2026-11-25)

### Against cameras, recorded traffic and the Nagpur PC
- 24 Nov, Raja Rani over 2 hours (21:40–23:40), ours vs the camera report: (d586eefb, 2026-11-24)

  | Approach | Ours vs camera |
  |---|---|
  | S1 (model edge) | −7% |
  | S4 (model edge) | −7% |
  | S2 (fed from GPO) | +4% |
  | S3 (fed from Ahinsa) | **−30%** |
  | Total (vehicles / PCU) | −7% / −5% |

  Inside the model we reproduce our own input at 102%. S2 and S3 carry about 5× the trucks seen by the cameras (55 vs 11). (d586eefb, 2026-11-24)
- 24 Nov, forecast vs actual: input ratios as in section 6; our results scale with the input (input ×1.51, results ×1.47). 23 slots for Palm Road: (99eec2fd, 2026-11-24)

  | Median | Our rerun | Nagpur prediction | Actual |
  |---|---|---|---|
  | Delay | 4.0 s | 6.0 s | 4.4 s |
  | Speed | ~38 km/h | ~36 km/h | ~38 km/h |
  | PCU vs actual | ×1.46 | ×1.67 | 1.00 |

  (99eec2fd, 2026-11-24)
- 24 Nov, Nagpur batch rerun locally (seed 42): 42 of 125 values identical, the rest mostly within a few %, junction values within about 2%. Differences came from the worker version and `vissim_config.json`. (99eec2fd, 2026-11-24)

### Platform audits
- RFP compliance checklist (18 Nov): 70 implemented (64.2%), 16 partial, 1 not implemented, 9 N/A, 13 not verifiable via UI. (aa80c403, 2026-11-19)
- Swarco comparison, point 1 (cycle and stage history): 3 of 11 features we have, 3 partial, 5 missing (simplified later to 3 match / 7 missing). (b4c573ad, 2026-11-19)

---------------------------------------------------------------------------------------------------

## 11. ANYTHING ELSE A NEW OWNER MUST KNOW

### Deployment state
- **Latest worker on Nagpur:** `vissim_queue_worker.py` fingerprint `bcf8a24c24a1`, running since 25 Nov 12:34 IST. (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
- **Rollbacks on the Nagpur PC:** (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
  - `vissim_queue_worker_backup_before_junction_format.py` = `cc708367354c`; (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
  - `vissim_queue_worker_backup_before_queue_keys.py` = `cc708367354c` (despite its name); (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
  - `vissim_queue_worker_backup_before_formats.py` = `85be1e342898`; (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
  - `vissim_queue_worker_backup_24nov.py`. (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
- Parser `46c3ade21421`, builder `602029186a25` and runner `a43accea2ca1` were identical on both PCs on 24 Nov. (d586eefb, 2026-11-25) (99eec2fd, 2026-11-24)
- **Back up before copying.** Two backups were accidentally overwritten because the backup ran after RustDesk had already placed the new file. Verify with `(Get-FileHash <file> -Algorithm SHA256).Hash.Substring(0,12).ToLower()`. (d586eefb, 2026-11-25)
- **Worker vs parser changes.** A running worker keeps its old code in memory, so worker changes need a restart. The runner and parser run as a fresh subprocess every run, so their changes apply from the next run. (ca0ace4b, 2026-10-27)
- **Never copy between PCs:** `vissim_config.json`, `.env` and `.venv` are per PC. (99eec2fd, 2026-11-24) (3b4b4c7e, 2026-10-07)
  - Nagpur's `vissim_config.json` differed on 24 Nov (`c0a8e2d92274` vs dev `86afd1946fd4`). A merge was proposed but the Nagpur copy was never provided. (99eec2fd, 2026-11-24) (3b4b4c7e, 2026-10-07)
  - The worker reads new settings with defaults, so 24–25 Nov deployments copied only `vissim_queue_worker.py`. (99eec2fd, 2026-11-24) (3b4b4c7e, 2026-10-07)
  - So whether Nagpur's config has the 14 Nov `driving_behavior` calibration, `turn_lane_discipline: true`, `extrapolate_counts` and `forecast_signal_timing` set explicitly is unclear. Check it. (99eec2fd, 2026-11-24) (3b4b4c7e, 2026-10-07)
- **Git.** (ca0ace4b, 2026-10-27) (dce2b0ea, 2026-10-02)
  - Only two commits: `6dcbce3` (30 Sep) and `8bcad51` (27 Oct). Everything since 27 Oct is uncommitted, including SUMO, the format changes, docs and tools. (ca0ace4b, 2026-10-27) (dce2b0ea, 2026-10-02)
  - The push to GitHub is blocked: the PC's GitHub login has no write access to syednhussain5/ATCS. (ca0ace4b, 2026-10-27) (dce2b0ea, 2026-10-02)
  - One early summary called the branch `develop`; all later ones and the current repo say `main`. (ca0ace4b, 2026-10-27) (dce2b0ea, 2026-10-02)
- **Receiver updates.** `tools/vissim_result_receiver.py` was changed on 13 Oct (forecast message types) and 19 Nov. Whether the Linux container was rebuilt after 2 Oct is unclear. (6ac00ca0, 2026-10-13) (99eec2fd, 2026-11-24)

### How the pipeline behaves
- **One reader per queue.** RabbitMQ gives each message to only one consumer. Never point the receiver, or any test tool, at the ATCS result queues. Use `GET /api/consumers` on 15672 from the Linux PC to see who reads what. (dce2b0ea, 2026-10-02) (1c4ec827, 2026-10-05)
- **Corridors need every one of their junctions in the batch** (Ahinsa + Ladies Club + Mohd Rafi; Ladies Club + GPO; Raja Rani + GPO). One missing junction removes that corridor's message. This is the most common reason "corridor performance isn't coming". (fdaac9ab, 2026-10-08) (e390faca, 2026-11-14)
- **Student-licence semantics.** 5-minute runs and forecasts fit in one run. Scenarios longer than about 7 min are partly simulated: counts are extrapolated, rates are from the first ~440 s. A full licence removes this. (99eec2fd, 2026-11-19)
- **Two kinds of "flow" in messages.** `corridor_flow_veh_h` is all vehicles on the road; `vehicles_per_hour` is end-to-end corridor vehicles. Confusing them caused the 8.5× Live Prediction gap. (99eec2fd, 2026-11-24)
- **Junction vs corridor LOS.** Junction LOS comes from control delay; corridor LOS from speed (F if v/c > 1). A high v/c next to a good LOS is not a bug. (d586eefb, 2026-11-25)
- **Known weak spot on our side:** Raja Rani S3, about 30% under the camera with too many trucks, because of the fitted turning shares from Ahinsa. It is not logged in the bug sheet. (d586eefb, 2026-11-25)
- **Bug-sheet state** (Google Sheet "ATCS Bug sheet", tabs T3 PCU / T6 Corridor / T8 Simulation): T6-08 Fixed; T8-02 and T8-07 In progress, each with a Dev comment; T8-02 sits in a hidden row 3. No re-tests yet. (d586eefb, 2026-11-25)
- **Forecast signal timing** depends on one day of stored 5-minute timing in `_queue\_signal_timing`. Clearing that folder loses it. (d586eefb, 2026-11-24)
- **When portal forecasts look wrong after a code change,** delete the stored results in `vissim_models\_queue\_forecast_results`, so old results without the new fields aren't served. (6ac00ca0, 2026-10-13)

### Working practices
- **Live checks happen on the Nagpur or Linux PC, never the laptop.** PowerShell `python -c` one-liners with `\"` quoting break; write a small script file instead (as with `check_counts.py`). Linux has no `Get-Content`, and the laptop has no Docker. (e390faca, 2026-11-14)
- **Secrets.** The broker password, a RustDesk password and a portal login were pasted into chats several times; all should be rotated. Never paste `.env` into chat; replace the password with `***`. `camera.txt` from the flyover project contains camera admin passwords inside RTSP links. (dce2b0ea, 2026-10-02) (99eec2fd, 2026-11-24) (bc781e32, 2026-10-13)

### Docs and side material
- **Docs that already exist:** (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/ATCS_HANDOVER.md` (queues, ids, open points 1–5); (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/VISSIM_INTEGRATION_GUIDE.md` (section 8 formats, plus the section "ATCS message formats (since 24 Nov 2026) — only these keys"); (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/samples/atcs_formats/*.json`; (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/CORRIDOR_PCU_HANDOFF.md`; (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/ATCS_KPI_Formula_Sheet.pdf`; (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/Nagpur_PC_Worker_Commands.pdf`; (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/swarco_comparison/`; (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  - `docs/signal_analytics_features.html`. (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
  (d586eefb, 2026-11-24) (ca0ace4b, 2026-10-27)
- **Side datasets are NOT field data:** (5b9cf8d7, 2026-11-18) (8874e5ec, 2026-11-18)
  - `evp_mock_data/` first held 9 days (29 Oct – 6 Nov) **copied** from real same-weekday days with shuffled seconds; it was later rebuilt from real 27 Oct – 17 Nov exports only. (5b9cf8d7, 2026-11-18) (8874e5ec, 2026-11-18)
  - `evp_mock_data_atcs_only/` has synthetic EVP events inserted only while every corridor junction was in ATCS mode, repaid over the next 3–4 cycles, with no stage under 15 s. (5b9cf8d7, 2026-11-18) (8874e5ec, 2026-11-18)
  - The original exports have 1–2 s rounding quirks. (5b9cf8d7, 2026-11-18) (8874e5ec, 2026-11-18)
- **`priority_demo/`** is a stand-alone demo. Ambulances and buses are generated; there is no real GPS feed. Ambulances are counted as cars in the real worker. (6ac00ca0, 2026-10-22) (5839bcaa, 2026-10-14)
- **`_archive/old_formula_engine/`** holds the old formula workers, with keys like `total_pcu` / `pcu_demand`. They are not live. The old archived Dockerfile had the broker password as a default, so remove it before any reuse. (b4c573ad, 2026-11-19) (dce2b0ea, 2026-10-01)
