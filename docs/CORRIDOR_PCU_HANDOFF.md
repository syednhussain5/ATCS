# Corridor PCU — handover for a new Claude session

**Task for you:** design (and, if agreed, implement and validate) the method that computes the **PCU of a corridor** in
the Nagpur ATCS simulation project, given that the input team gives **no turning / direction information**, only
counts per approach (stage) and vehicle class at each junction.

This file is the context dump. Read it fully before touching code. Everything below was verified against the code and
real Nagpur data on 24 Nov 2026 unless marked otherwise. Where something is uncertain it says so.

---

## 0. TL;DR

* 5 signalised junctions in Nagpur (India), 3 corridors. ATCS (the client's traffic control system) sends 5-minute
  traffic data, 2-hour-ahead forecasts and "what-if" scenarios over RabbitMQ. Our Python **worker**
  (`vissim_queue_worker.py`) builds a **PTV Vissim** model, runs it, parses the results
  (`vissim_results_parser.py`) and sends KPIs back (junction + corridor performance, forecasts, scenarios).
* **PCU** = passenger car units. Factors used (Indo-HCM 2017 dynamic PCU, urban signalised): two-wheeler **0.4**,
  auto **0.5**, car **1.0**, bus **1.6**, truck **1.6** (`vissim_config.json` → `pcu_factors`).
* **Current corridor PCU** (`corridor_pcu`, `corridor_pcu_h`, `corridor_flow_veh_h`): for each corridor direction,
  the demand of the approach by which the direction **enters each junction after the first** (i.e. the downstream
  approach of every road of the corridor), **averaged over the roads**; both directions **added**. Capacity is the
  same approaches' signal capacity; `road_vc_ratio` = corridor PCU / that capacity.
  **Nuance:** that "demand" is the **simulated** arrival at the approach (for approaches fed by an upstream
  junction), not the raw recorded count. The raw recorded count per approach is also available
  (`recorded_veh_h` in junction-performance; per-vehicle records in the input payloads).
* The input has **no turning movements**. Turning shares at each junction are **fitted** inside the model so that
  what leaves junction A towards B matches what is recorded arriving at B (`demand.fit_internal_flows: true`), within
  per-movement bounds; boundary approaches use defaults (left 18 %, through 65 %, right 17 %).
* Recommended baseline (to evaluate, not yet adopted as "the" method): **corridor PCU of a direction = PCU recorded on
  the downstream approach of each road (detector counts × PCU factors), length-weighted average over the roads;
  corridor (both directions) = sum of the two directions.** No turning ratios needed. Details, alternatives and
  pitfalls in §9.

---

## 1. The network

### 1.1 Junctions (`junction_info.json`; enriched with OSM in `junction_info_enriched.json`)

Stage = approach. `S1..S4` numbering is **per junction** and comes from the ATCS stage cards; the same number means
different roads at different junctions. `approach_direction` = side of the junction the traffic comes **from**.

| Junction (code) | Stage | Approach from | Road | Width kerb-kerb / stop-line flare (m) | Lanes | Median | Free left |
|---|---|---|---|---|---|---|---|
| **Raja Rani Square (J1)** | S1 | East | Temple Road (East) | 13.8 / 14.5 | 2 | yes | slip → S4 |
| | S2 | North | East High Court Road (to GPO) | 14.2 / 15.0 | 2 | yes | slip → S1 |
| | S3 | West | Temple Road (to Ahinsa) | 11.5 / 12.5 | 2 | no | slip → S2 |
| | S4 | South | East High Court Road (South) | 12.5 / 13.5 | 2 | no | slip → S3 |
| **Mohd Rafi Square (J2)** | S1 | South | West High Court Road (to Ladies) | 16.8 / 18.0 | 2 | yes | no |
| | S2 | East | Sadar Bazar Link | 11.0 / 12.0 | 2 | no | no |
| | S3 | North | WHC Road North Extension | 16.5 / 17.5 | 2 | yes | no |
| | S4 | West | Seminary Hills Road | 10.5 / 11.5 | 2 | no | no |
| **Ladies Club Square (J3)** | S1 | West | Law College Link | 12.0 / 13.0 | 2 | no | no |
| | S2 | South | West High Court Road (to Ahinsa) | 16.8 / 18.0 | 2 | yes | channelised slip → S1 |
| | S3 | East | Palm Road (to GPO) | 15.0 / 16.0 | 2 | yes | left free on red → S2 |
| | S4 | North | West High Court Road (to Mohd Rafi) | 17.2 / 18.5 | 2 | yes | channelised slip → S3 |
| **Ahinsa Chowk (J4)** | S1 | South | West High Court Road (South) | 16.0 / 17.0 | 2 | yes | free on red → S4 |
| | S2 | East | Temple Road (to Raja Rani) | 11.5 / 12.5 | 2 | no | free on red → S1 |
| | S3 | North | West High Court Road (to Ladies) | 16.5 / 17.5 | 2 | yes | free on red → S2 |
| | S4 | West | North Bazar Road | 9.8 / 10.5 | **1** | no | free on red → S3 |
| **GPO Square (J5)** | S1 | East | Palm Road (East) | 16.0 / 17.0 | 2 | yes | channelised slip → S4 |
| | S2 | North | GPO North Road | 14.0 / 15.0 | 2 | yes | free on red → S1 |
| | S3 | West | Palm Road (to Ladies) | 15.2 / 16.5 | 2 | yes | free on red → S2 |
| | S4 | South | East High Court Road (to Raja Rani) | 14.5 / 15.5 | 2 | yes | no |

"Free left": left-turners do not wait for their stage's green (slip lane, or left-turn arrow green while the stage is
red). They are **excluded from the signalised v/c** (`free_left_share_*`).

### 1.2 Roads between junctions (`junction_info.json` → `connections`)

`from_stage` = the approach of the **from** junction that faces the other junction (i.e. traffic coming *from* the
other junction arrives there); `to_stage` = the approach of the **to** junction where traffic driving from→to
**arrives**. So **traffic on road A→B is counted on B's `to_stage`**.

| From → To | from_stage | to_stage (count here) | Length | Width | Free-flow |
|---|---|---|---|---|---|
| Ahinsa → Raja Rani (Temple Rd) | S2 | **Raja Rani S3** | 525 m | 11.5 | 47.3 s |
| Raja Rani → Ahinsa | S3 | **Ahinsa S2** | 525 m | 11.5 | 47.3 s |
| Ahinsa → Ladies (WHC Rd South) | S3 | **Ladies S2** | 419 m | 16.8 | 37.7 s |
| Ladies → Ahinsa | S2 | **Ahinsa S3** | 419 m | 16.8 | 37.7 s |
| Ladies → Mohd Rafi (WHC Rd North) | S4 | **Mohd Rafi S1** | 498 m | 17.2 | 44.8 s |
| Mohd Rafi → Ladies | S1 | **Ladies S4** | 498 m | 17.2 | 44.8 s |
| Ladies → GPO (Palm Rd) | S3 | **GPO S3** | 444 m | 15.0 | 40.0 s |
| GPO → Ladies | S3 | **Ladies S3** | 444 m | 15.0 | 40.0 s |
| Raja Rani → GPO (East High Court Rd) | S2 | **GPO S4** | 460 m | 14.2 | 41.4 s |
| GPO → Raja Rani | S4 | **Raja Rani S2** | 460 m | 14.2 | 41.4 s |
| Mohd Rafi → Raja Rani (Sadar link) | S2 | Raja Rani S4 | 1440 m | 13.0 | 129.6 s |

The 1440 m Sadar link is **excluded** from the Vissim network (Student licence 1 km × 1 km limit; both ends are model
edges) — `vissim_config.json` → `network.excluded_connections`.

### 1.3 Corridors (`vissim_config.json` → `corridors`; ATCS ids in `atcs_corridor_ids`)

| Config id | ATCS corridor id | Name (ATCS UI name) | Junctions | Directions |
|---|---|---|---|---|
| `ahinsa_mohd_rafi` | `847e19e5-9202-4786-b599-535e634c47e7` | West High Court Road (Mohd Rafi to Ahinsa) | Ahinsa – Ladies – Mohd Rafi (3 junctions, 2 roads per direction) | northbound / southbound |
| `ladies_gpo` | `e2239407-5868-4973-9427-a00019902875` | Palm Road (Ladies to GPO) | Ladies – GPO | eastbound / westbound |
| `raja_rani_gpo` | `4e2b50ab-51f5-4a5c-be35-b32816d52cf1` | East High Court Road (GPO to Rajarani) | Raja Rani – GPO | northbound / southbound |

Downstream counting approaches per direction (from §1.2):

| Corridor / direction | Roads | Downstream approach(es) |
|---|---|---|
| Raja Rani–GPO northbound (RR → GPO) | 1 | GPO S4 |
| Raja Rani–GPO southbound (GPO → RR) | 1 | Raja Rani S2 |
| Ladies–GPO eastbound (Ladies → GPO) | 1 | GPO S3 |
| Ladies–GPO westbound (GPO → Ladies) | 1 | Ladies S3 |
| Ahinsa–Mohd Rafi northbound (Ahinsa → Ladies → Mohd Rafi) | 2 | Ladies S2, Mohd Rafi S1 |
| Ahinsa–Mohd Rafi southbound (Mohd Rafi → Ladies → Ahinsa) | 2 | Ladies S4, Ahinsa S3 |

Direction names (northbound, …) are compass labels computed by the model builder; `entry_stage` in the messages is
the approach at the **first** junction by which the end-to-end corridor traffic enters (e.g. Raja Rani→GPO
northbound enters at Raja Rani **S4** and arrives at GPO S4 — checked in a 19 Nov scenario response). Older model
manifests (Oct) used different entry-stage semantics; don't rely on old manifests for this.

---

## 2. Architecture and data flow

```
ATCS (client)  --RabbitMQ-->  vissim_queue_worker.py  --> vissim_scenario_runner.py
                                   |                         |-> vissim_model_builder.py  (network, demand, signals -> .inpx)
                                   |                         |-> PTV Vissim 2026 Student (batch run, Vissim260.exe -s)
                                   |                         '-> vissim_results_parser.py (raw Vissim outputs -> vissim_kpis.json,
                                   |                                                       simulation_results.json)
                                   '-- Metrics (in the worker): kpis -> ATCS message blocks --> RabbitMQ --> ATCS backend --> UI
```

Feeds (`vissim_config.json` → `queue_worker`):

| Feed | Input message | Demand mode | Output |
|---|---|---|---|
| `periodic` (5-minute data) | `simulation-data`, one per junction per 5 min | `continuous` (recorded vehicles at recorded times) | `junction-performance` per junction + `corridor-performance` per corridor |
| `forecast` | `simulation-forecast`, one per junction | `flow` (random arrivals at the forecast hourly volumes) | `forecast-simulation` per corridor (short client format) |
| `forecast_request` | backend `forecast-request` | `flow` | `forecast-response` |
| `scenario` | `simulation-scenario` | `continuous` | `scenario-simulation` (short scenario format for corridors) |
| `request` | direct request | per request | full result |

Batching: per-junction messages are grouped (5-minute period / forecast slot) and simulated when all 5 junctions
arrived (`collect_network: "all"`), a later period arrives, or after `collect_wait_s` (300 s periodic, 120 s
forecast).

**Vissim Student licence:** 600 s simulated per run, ~160 s of it warm-up → a 5-minute window fits; a 1–3 h scenario
is simulated as its **first ~440 s** only. The worker then **scales counts/totals** to the requested period
(`extrapolation` block; `queue_worker.extrapolate_counts`). Averages, ratios, LOS, per-hour rates stay those of the
simulated part.

---

## 3. Input data (what the input team sends)

### 3.1 `simulation-data` (5-minute, per junction)

```json
{
  "type": "simulation-data", "junction": "GPO Square", "junction_id": "0346232c-...",
  "simulation_id": "...", "simulation_no": 168, "slot_id": "2026-11-24 13:55:00",
  "window_start": 1795508721214, "window_end": 1795509026133, "window_sec": 304.9,   // epoch ms, IST wall clock
  "cycles": 4, "vehicles": 263,
  "stage_timing": { "38": { "S1": {"start_time": ms, "end_time": ms}, "S3": {...}, ... }, "39": {...} },
  "vehicle_count": { "S1": { "11592": {"zone_entry_time": ms, "class": "car", "speed_kmh": 40.0}, ... }, "S2": {...} }
}
```

* `stage_timing`: cycle number → stage → start/end (ms). Stage time **includes its amber** (3 s) — don't add amber
  on top. Order of stages is the real order run (GPO runs S1→S3→S2→S4).
* `vehicle_count`: per approach, per vehicle: time it entered the ATCS **detection zone**, class
  (`two_wheeler`, `car`, `auto`, `bus`, `truck`), speed. **One record = one vehicle on that approach.** No exit /
  movement information.
* **On the Nagpur deployment the batch file often holds only a link** to the data:
  `url` (MinIO `http://10.11.50.111:9000/atcs-simulation/<junction>/<date>/sim_0168_135500.json`),
  `local_path` (`/data/simulation/...`), `object_key` — the worker downloads it into
  `vissim_models/_queue/<batch>/traffic_<junction>.json`. If you work from saved batches, `request.json` may have
  **no vehicle records**; use `traffic_*.json` or the results' `recorded_veh_h`.
* A data check warns when ≥ 95 % of an approach's vehicles enter the zone while their own stage is green
  (`green_only_share`): that means the detector logs vehicles as they **discharge**, not when they arrive — counts
  are still fine, arrival times are not.

### 3.2 `simulation-forecast` (per junction)

Counts only, per approach and class, for 5-minute slots ~2 h ahead, plus the **latest recorded signal timing**:

```json
{ "type": "simulation-forecast", "junction": "GPO Square", "ts": 1795502400000,
  "forecast": { "slots": [ { "slot_id": "2026-11-24 14:10:00", "slot_start": ms, "slot_end": ms,
      "vehicle_count": { "S1": {"motorcycle": 96, "car": 43, "truck": 2, "bus": 1, "emergency_vehicle": 0, "total": 142}, ... } } ] },
  "stage": { "slot_id": "2026-11-24 12:05:00", "window_start": ms, "window_end": ms, "stage_timing": {...} } }
```

Class mapping (`FORECAST_CLASS` in the worker): motorcycle/scooter → two_wheeler; car/emergency_vehicle/ambulance →
car; auto/three_wheeler → auto; bus → bus; truck/lcv/hcv → truck. `total` is ignored.
The worker simulates slot `forecast_slot: -1` (the farthest, 2 h ahead). Counts are fitted to the timing window
length (same hourly rate).

### 3.3 `simulation-scenario`

Corridor, time range, a strategy (common cycle, offsets, stage durations) and **one `simulation-data`-like payload per
junction**. Fields seen: `scenario_id`, `run_id`, `corridor_id`, `from_time`, `to_time`, `demand_source`,
`common_cycle_time_s`, `target_speed_kmh`, `junctions[]` (with `offset_s`, `cycle_time_s`).

---

## 4. How the model uses the data (relevant for PCU)

* **Demand per approach** (`vissim_model_builder.py` `_build_demand`): recorded vehicles per approach and class →
  inputs at the **external** (model-edge) approaches. Internal approaches (fed by another junction) get their traffic
  from upstream.
* **Turning ratios** (no input data): per junction and approach, start from defaults (left 0.18, through 0.65,
  right 0.17), split equally among movements of the same type, clamp to `turning_ratio_bounds_by_turn` (left
  0.05–0.40, through 0.30–0.85, right 0.05–0.40), then **fit**
  (`fit_internal_flows: true`) so the flow sent from A towards B matches B's recorded count on the connecting
  approach. Data quality of that fit is reported as `data_quality.internal_match_pct` (e.g. 112 % in a 19 Nov run —
  simulated internal arrivals 291 vs recorded 259).
* **Demand modes:** `continuous` (default for 5-minute and scenarios: each recorded vehicle enters at its recorded
  time), `exact` (every approach, internal ones too, gets exactly its recorded vehicles; roads split at a hand-over
  point — gives no end-to-end trips), `flow` (forecasts: random arrivals from hourly volumes; small samples → ±20 % per
  approach in a 5-minute run).
* **Signals:** `replay` (recorded stage timing copied onto one long program; Vissim "cycle time" shows 600 = program
  length, not the real cycle) or `plan` (fixed-time, common cycle, offsets) for scenario strategies.
  Red/amber 1 s, amber 3 s.
* Random seed 42 → the same inputs + same code + same Vissim give the same results.

---

## 5. Metric definitions in the code today

### 5.1 PCU and capacity (per approach)
* `demand_pcu_h` (stage) = Σ vehicles × PCU factor, per hour of the junction's window (`_stage_kpis`).
* **Saturation flow** (Indo-HCM 2017, `capacity_standards.py`): `S = w × USF0(w) × f_bb × f_br × f_is` PCU/h of
  green, `USF0 = 630` (w < 7 m), `1140 − 60 w` (7–10.5 m), `500` (w > 10.5 m), `w = (stopline_flare_width_m −
  median 1.0 m or centre line 0.3 m) / 2`. All factors 1.0 by default. Cross-check IRC:SP:41-1994 `S = 525 w`.
* **Capacity** `capacity_pcu_h = S × effective green / cycle` (green and cycle measured from the Vissim signal output).
* **Stage v/c** `vc_ratio` = signalised demand (free-left PCU removed) / capacity.
* **Junction critical v/c** = Σ_stages (demand_pcu × (1 − free-left share) / S) × cycle / Σ effective green.

### 5.2 Corridor (per direction, then both)
Code: parser `_corridor_kpis` (`flow_series = series_mean(demand_events(...) for the roads)`) and worker
`Metrics.direction_road` / `Metrics.corridor`.

* **Roads of a direction** = junctions passed after the first (`junctions_passed[1:]`), each with the approach the
  direction uses there (= downstream approach of each road). One-junction corridor: its entry approach.
* `demand_events(junction, stage)`: recorded vehicles at their recorded arrival time **only in `exact` mode**;
  otherwise, for an approach fed by an upstream junction, the **simulated vehicles entering that approach**, timed at
  their unimpeded stop-line arrival; for an edge approach, vehicles at the ATCS detection zone. ⇒ in `continuous`
  and `flow` modes **corridor PCU is the simulation's arrivals**, which follow the recorded counts only as well as the
  turning-ratio fit does.
* Per-minute bins (60 s) → `flow_series` (vehicles, PCU, per-hour rates, vehicle mix), **averaged over the roads**
  of the direction (simple mean, not length-weighted).
* `corridor_flow_veh_h` = vehicles/h of that series; `corridor_pcu` = PCU **in the window** (`pcu_window_s`, ≈ 290–330
  s for a 5-minute run, 300 s for a forecast slot); `corridor_pcu_h` = per hour (added 24 Nov, not yet on Nagpur).
* `capacity_pcu` / `capacity_pcu_h` = mean of the same approaches' `capacity_pcu_h`.
* `road_vc_ratio` = `corridor_pcu / capacity_pcu` (all traffic on the road, free-left included, over signal capacity).
* `vc_ratio` / `saturation` of a corridor direction = **`signal_vc_ratio`**: highest approach v/c (free-left
  excluded) at the junctions after the first = the v/c of the LOS rule (changed 24 Nov; before, it was the road v/c).
* **both_directions**: flows / PCU / capacity **added**; per-vehicle metrics vehicle-weighted; `vc_ratio` = higher
  direction; `combined_pcu_demand` = all approaches of all corridor junctions (not the corridor road).

### 5.3 Vehicles vs flow — do not mix these up
| Key | Meaning |
|---|---|
| `directions[].vehicles`, `vehicle_mix` | Vehicles that drove the **whole corridor** in that direction (end-to-end Vissim travel-time records), a count in the window |
| `vehicles_per_hour` | the same per hour (**not** road flow) |
| `corridor_flow_veh_h` | **All** vehicles on the corridor road in that direction (downstream approach demand), veh/h |
| `junctions[].stages[].vehicle_mix` | All traffic of one approach |

Example (24 Nov 14:10, Ladies–GPO, both directions): `vehicles` 20, `vehicles_per_hour` 250.5,
`corridor_flow_veh_h` **1240.1**, `corridor_pcu` 63.1 in 287 s.

### 5.4 Units (important — caused real bugs)
* `*_veh_h`, `*_pcu_h`: per hour. `*_pcu` (no `_h`): **PCU in the message's window** (`pcu_window_s` seconds).
  `_pcu_h = _pcu × 3600 / pcu_window_s`.
* Reports that averaged `*_pcu` and labelled it PCU/hr were ~8× too low (bug sheet T6-02, T3-07):
  207.2 × 3600 / 453 ≈ 1645 PCU/h (GPO, 20 Nov).
* Older messages (Sep/Oct) had `demand_pcu_h` per hour and no `corridor_pcu`; the Nagpur worker (24 Nov) sends
  `corridor_pcu` + `pcu_window_s` but not yet `*_pcu_h`. Handle all versions when reading saved files.

### 5.5 LOS
* Junction / approach: HCM delay bands (A ≤ 10, B ≤ 20, C ≤ 35, D ≤ 55, E ≤ 80 s, F above); F also when v/c > 1.
* Corridor: HCM urban-street LOS from speed as % of free-flow speed after the first signal (A > 80, B > 67, C > 50,
  D > 40, E > 30 %, else F), forced **F when `vc_ratio` (signal v/c) > 1**.

---

## 6. Output messages (what the backend reads)

* `junction-performance`: junction block + `stages[]` (per approach: `recorded_veh_h` (**from the recorded data**),
  `arrivals_veh_h` / `demand_veh_h` (simulated), `demand_pcu`, `capacity_pcu`, `vc_ratio`, `vehicle_mix`, green, cycle,
  delay, LOS, queue, free-left block …).
* `corridor-performance` (full format): `both_directions` + `directions[]` (with `junctions_passed[]`, `roads[]`,
  `flow_series`, emissions).
* `forecast-simulation` (short client format, strings): `forecast[0]` with `flow` (= `corridor_flow_veh_h`), `pcu`
  (= `corridor_pcu` per 5-minute slot), `saturation`, `travel_time_sec`, `signal_delay`, `speed_kmh`, `green_wave`,
  `queue_length` (vehicles), `total_flow_volume` (= end-to-end vehicles), `overall_los`, `direction[]` (NB/SB/EB/WB),
  `junctions[]` (`flow`, `pcu`, `delay`, `saturation`, `los`).
* `scenario-simulation`: corridors in a short scenario format (`scenario_corridor()` in the worker).

Full key list: `docs/VISSIM_INTEGRATION_GUIDE.md` section 8. Samples: `docs/samples/`.

---

## 7. What we found (state as of 24 Nov 2026)

### 7.1 Forecast vs actual (Nagpur, 24 Nov 13:40–14:45, `tools/forecast_vs_actual.py`)
* **Forecast counts from ATCS are 1.3–2× the recorded counts**: GPO ×1.79, Raja Rani ×1.56, Mohd Rafi ×1.56
  (S4 ×5: 636 vs 128), Ahinsa ×1.35, Ladies ×1.29. Predicted results are higher by the same factor (input ×1.51,
  results ×1.47) → our calculation scales consistently; the input is the main cause.
* **Ahinsa Chowk S2/S3 swapped** between forecast (traffic on S2, S3 = 0) and detector data (on S3, S2 = 0) in every
  slot. **Approach numbering can differ between data sources — always sanity-check per approach.**
* **Signal timing:** forecasts were simulated with the timing recorded 2 h earlier (~87 s cycle) while the
  controllers ran ~110 s. The new worker uses the timing recorded at the same time of day on an earlier day
  (`forecast_signal_timing: same_time_earlier_day`) — not yet deployed on Nagpur.
* **Backend bug:** the Live Prediction "actual" flow line reads `vehicles_per_hour` (end-to-end vehicles, 250.5) while
  "predicted" reads `corridor_flow_veh_h` (2126.5) → a fake ~8× gap. Correct: `corridor_flow_veh_h` on both.

### 7.2 Other data issues
* Historic-replay scenarios sometimes carry **placeholder demand** (exactly 480 or 320 vehicles on every approach, same
  mix everywhere). The worker now warns. Don't use such runs for PCU validation.
* Recorded counts continue while the failure log says cameras were offline (bug T3-01) — counts or the log is wrong.
* "Corridor counts use 2 of 4 approaches" (T3-02): the backend's corridor report counts only the corridor-road
  approaches (e.g. GPO S2+S4) — consistent with our definition, but must be labelled.
* Junction names in some ATCS messages are misspelt ("Raja Rani Sqaure", "Ladies Club Sqaure"); the worker matches by
  junction / controller id (`atcs_junction_ids` in config).

---

## 8. Data you can use

| What | Where (this PC) | Notes |
|---|---|---|
| One full Nagpur day (24 Nov, 00:00–14:45): 178 five-minute batches + 40 forecast batches, `request.json` + `response.json` | `C:\Users\Syed Noorul Hussain\OneDrive\Documents\data\queue_24nov.zip` (unzip it; folders `forecast_*`, `periodic_*`) | 5-minute `request.json` there holds **links**, not vehicles; recorded per approach = `junction-performance` → `stages[].recorded_veh_h`; vehicle mix = `stages[].vehicle_mix` (simulated discharges). |
| Forecast-vs-actual output for that day | `OneDrive\Documents\data\forecast_vs_actual_24nov.csv` / `.txt` | 1 239 rows: input per approach, timing, results |
| Forecast batch for slot 14:10 (5 junctions, converted payloads) + its response | `OneDrive\Documents\data\request.json`, `response.json` | |
| Older local runs with full vehicle records | `vissim_models/_queue/periodic_file_*`, `vissim_models/5min_*` (Sep/Oct, 5 junctions) | `traffic_*.json` and run folders `input_*.json` have per-vehicle records → recorded counts per approach and class are exact |
| Raw sample payloads | `ahinsa.json`, `gpo.json`, `lcs.json`, `rafi.json`, `rajrani.json` (repo root) | one 5-minute `simulation-data` per junction |

Nagpur PC keeps batches for 3 days (`keep_runs_days`); ask the user for more days via the same zip procedure
(PowerShell copy of `request.json`/`response.json` per batch folder) — and ask them to include
`traffic_*.json` if you need per-vehicle records.

### Snippet: recorded corridor PCU straight from payloads (model-free baseline)

```python
PCU = {"two_wheeler": 0.4, "car": 1.0, "auto": 0.5, "bus": 1.6, "truck": 1.6}
# downstream approach of each road, per corridor direction (section 1.3)
ROADS = {
    ("raja_rani_gpo", "northbound"): [("GPO Square", "S4", 460)],
    ("raja_rani_gpo", "southbound"): [("Raja Rani Square", "S2", 460)],
    ("ladies_gpo", "eastbound"):     [("GPO Square", "S3", 444)],
    ("ladies_gpo", "westbound"):     [("Ladies Club Square", "S3", 444)],
    ("ahinsa_mohd_rafi", "northbound"): [("Ladies Club Square", "S2", 419), ("Mohd Rafi Square", "S1", 498)],
    ("ahinsa_mohd_rafi", "southbound"): [("Ladies Club Square", "S4", 498), ("Ahinsa Chowk", "S3", 419)],
}

def approach_pcu_h(payload, stage, t0_ms, t1_ms):
    """Recorded PCU/h of one approach in [t0, t1) from a simulation-data payload (vehicle_count records)."""
    vs = (payload.get("vehicle_count") or {}).get(stage) or {}
    pcu = sum(PCU.get(v.get("class"), 1.0) for v in vs.values() if t0_ms <= v["zone_entry_time"] < t1_ms)
    return pcu * 3600_000.0 / (t1_ms - t0_ms)

def corridor_pcu_h(payloads, corridor, direction, t0_ms, t1_ms):
    """Length-weighted mean over the roads of a direction (payloads: {junction: payload})."""
    roads = ROADS[(corridor, direction)]
    num = sum(approach_pcu_h(payloads[j], s, t0_ms, t1_ms) * L for j, s, L in roads)
    return num / sum(L for _, _, L in roads)
# both directions of a corridor: add the two directions
```

---

## 9. The corridor-PCU problem — what to decide

### 9.1 Constraint
No turning movements and no vehicle re-identification between junctions. We only know, per junction, per approach,
per class, how many vehicles entered the detection zone (and when, for 5-minute data; only totals for forecasts).

### 9.2 Key physical fact
Every vehicle driving on road A→B in that direction reaches **B's approach facing A** and is counted there (whether
it came straight from A, turned in at A, or joined mid-block). So **the downstream approach count is a direct
measurement of the traffic on that road in that direction** — no turning shares needed.

### 9.3 Candidate methods

| # | Method | Needs turning shares | Pros | Cons |
|---|---|---|---|---|
| A | **Recorded downstream-approach counts × PCU factors** (model-free) | no | measured; simple; works for 5-minute data and forecasts alike; explainable to the client | counts the zone entries (if the detector logs discharge, timing within the window shifts, counts don't); includes vehicles that turn away at B (correct for "road" flow); boundary approaches have no upstream road |
| B | Simulated arrivals at the downstream approach (**current code**) | fitted | consistent with the simulated delay/queues; available per minute | depends on the turning-ratio fit; in `flow` mode random; internal match was 112 % in one run |
| C | Upstream counts × assumed left/through/right shares | assumed | works where the downstream count is missing | default shares are guesses; error compounds along 3 junctions; not better than A when B's count exists |
| D | End-to-end corridor vehicles (Vissim travel-time records) | fitted | the "through" traffic of the corridor | not the road load; small numbers (10–60 per 5 min); depends on the fit |
| E | Movement counts from the cameras (zone-to-zone) | measured | best for through-share and for B/D | the input team doesn't send them today — worth asking |

### 9.4 Aggregation decisions (state them explicitly in whatever you build)
1. **Over the roads of a direction** (only the 3-junction corridor has 2 roads): simple mean (current),
   **length-weighted mean** (= average PCU per km of corridor), or the **critical (max)** road. Never sum the roads
   (double counts through traffic).
2. **Both directions:** sum (current). Different vehicles → summing is right.
3. **Free-left traffic:** included in road PCU (they are on the road); excluded from the **signalised** v/c.
   Keep that distinction (`road_vc_ratio` vs `vc_ratio`).
4. **Time window:** state per window (`*_pcu`, with `pcu_window_s`) **and** per hour (`*_pcu_h`). Reports must
   average the per-hour values.
5. **Capacity denominator** for a corridor v/c: downstream approach capacity (S × g/C) averaged like the PCU — or the
   critical approach. Be consistent with step 1.

### 9.5 Pitfalls we have actually hit
* Approach numbering mismatches between sources (Ahinsa S2/S3). Validate each approach's count against
  `recorded_veh_h` of the 5-minute results before trusting a mapping.
* Mixing "vehicles through the corridor" with "flow on the road" (§5.3).
* Mixing per-window PCU and per-hour PCU (§5.4).
* Different window lengths per junction (~300–330 s, recordings a few seconds apart) — normalise to per hour or to a
  common slot.
* Forecast counts are per 300 s slot but are fitted to the timing window (e.g. 297 s): totals change by ±1.
* Placeholder historic data (480/320 per approach) and camera outages (counts during outages).
* `flow` mode (forecasts) randomness: a single 5-minute simulated slot deviates ±20 % per approach from the forecast
  counts; aggregate or compare to the input counts directly.
* Student licence: scenarios longer than ~440 s are simulated in part and scaled (`extrapolation`).
* Old saved messages lack newer keys — read defensively.

### 9.6 Suggested validation
1. Using `queue_24nov.zip`: for each 5-minute slot, compute method A (from `recorded_veh_h` and class mix, or from
   `traffic_*.json` if you get them) and compare with the worker's `corridor_pcu` (method B) — quantify the gap per
   direction; large gaps point at the turning-ratio fit.
2. Check conservation where possible: the traffic recorded arriving at B from A should be ≤ what A discharged
   towards B (A's other approaches' discharges); big violations → mapping or detector problems.
3. Present results per hour, per direction, both directions, with the exact formula and the approaches used.

---

## 10. Running things (Windows)

* This PC: Windows 11, project at `C:\Users\Syed Noorul Hussain\OneDrive\Desktop\ATCS_SIMULATION - VISSIM`
  (OneDrive, **spaces in the path — always quote**). Python 3.10. PTV Vissim **2026 Student**
  (`C:\Program Files\PTV Vision\PTV Vissim 2026 (Student)\Exe\Vissim260.exe`). Shells: Git Bash and PowerShell 5.1.
* Console encoding: set `PYTHONIOENCODING=utf-8`. With `python -I` (isolated) that variable is ignored — use
  `sys.stdout.reconfigure(encoding="utf-8")` instead.
* Run a forecast from files (needs Vissim, ~2 min):
  `python vissim_queue_worker.py --feed forecast lcs.json gpo.json` (files = `simulation-forecast` messages).
* Re-run a saved batch request: `python vissim_queue_worker.py --feed forecast --request <request.json> --response out.json`
  (also `--feed scenario`). Messages and logs go to `vissim_models/_queue/<request id>/`, the model to
  `vissim_models/<run id>/`.
* Recompute KPIs of an existing run **without Vissim** (in memory, nothing overwritten):
  ```python
  import vissim_results_parser as P, vissim_queue_worker as W
  r = P.VissimResults(run_dir); k, _ = r.compute(); c = P.build_clean_results(k, r.m, run_dir)
  M = W.Metrics(k, c, [], 300)          # 300 = forecast slot; None for 5-minute runs
  M.corridors(); M.junctions()
  ```
  `python vissim_results_parser.py <run_dir>` does the same but **writes** results into the run folder.
* Forecast vs actual: `python tools/forecast_vs_actual.py --queue <_queue folder> --date 2026-11-24 --csv out.csv`.
* Second engine: `sumo_sim/` (Eclipse SUMO, no duration limit, same message keys) — not connected to RabbitMQ.

---

## 11. Deployment / repo state (be careful)

* Production worker runs on the **Nagpur PC** (`C:\Users\Pc\Desktop\ATCS_SIMULATION - VISSIM`, reached by the user via
  RustDesk; you cannot log in yourself). Its Windows time zone is set to Pacific — file times look 13.5 h off; the
  worker itself uses IST.
* File hashes on 24 Nov (first 12 hex of SHA-256): parser `46c3ade21421`, model builder `602029186a25`, runner,
  osm_cache, capacity/emission modules — **identical** on both PCs. **Worker differs** (Nagpur `b3606c5416c8`; this PC
  `cc708367354c`: keeps the 5-minute signal timing after the payload is downloaded, and sends junction-performance,
  corridor-performance, scenario-simulation and forecast-simulation **only with the keys of the ATCS formats**
  (`docs/samples/atcs_formats/`, guide section 8 "ATCS message formats"). In those formats the corridor
  `vc_ratio` = `corridor_pcu` / `capacity_pcu` with the capacity including free-left turners, and LOS F ⇔ v/c > 1).
  **Update 25 Nov 12:34 IST:** worker `bcf8a24c24a1` deployed on the Nagpur PC (same file on both PCs now; rollback
  there: `vissim_queue_worker_backup_before_junction_format.py` = `cc708367354c`). It sends junction-performance in the
  format of 25 Nov: junction `pcu`, `capacity_pcu`, `vehicle_mix`, `vc_ratio` = `pcu` / `capacity_pcu` (was the
  critical v/c), `overall_junction_performance.demand_pcu_h` per hour. **`vissim_config.json` differs** (Nagpur `c0a8e2d92274`, this PC
  `86afd1946fd4`; not yet compared — likely explains 1–3 % result differences between the PCs).
* **Nothing from 19–24 Nov is committed to git.** Several files were also modified outside these sessions
  (`vissim_model_builder.py`, `sim_ui/network_editor.html`, docs/samples …). Don't commit, revert or reformat files you
  didn't change; don't overwrite the Nagpur config without a diff.
* Changes made in the 19–24 Nov sessions (this PC): per-direction `vehicle_mix` / `vehicles_per_hour`; scaling of
  partial scenarios (`extrapolation`, `simulated_vehicles`); corridor `vc_ratio` = LOS-rule v/c + `road_vc_ratio`;
  `*_pcu_h` twins of every `*_pcu`; placeholder-demand warning; `tools/forecast_vs_actual.py`; guide updates.

---

## 12. File map

| File | Role |
|---|---|
| `vissim_queue_worker.py` | RabbitMQ worker: input normalisation, batching, forecasts → payloads, `Metrics` (message blocks, corridor PCU/flow/v/c), short formats, extrapolation |
| `vissim_results_parser.py` | Vissim outputs → KPIs: stages, junctions, corridors (`_corridor_kpis`, `demand_events`, `series_mean`), LOS rules, travel times, green wave |
| `vissim_model_builder.py` | Builds the `.inpx`: geometry (OSM), demand, turning-ratio fit, signals (replay / plan), evaluation setup |
| `vissim_scenario_runner.py` | Orchestrates build → Vissim → parse for one run |
| `capacity_standards.py` | Indo-HCM saturation flow, width, IRC cross-check |
| `vehicle_emissions.py` | Fuel / emissions per vehicle |
| `vissim_config.json` | All settings: licence, network, demand, pcu_factors, capacity, signals, corridors, queue_worker |
| `junction_info.json` (+ `_enriched`) | Junction geometry, stages, connections (authoritative widths/lanes) |
| `osm_cache/` | Cached OSM geometry used by the builder |
| `docs/VISSIM_INTEGRATION_GUIDE.md` | Message formats and every key (section 8) |
| `docs/samples/` | Example messages |
| `tools/forecast_vs_actual.py` | Forecast vs recorded counts, timing and results per slot |
| `sumo_sim/` | Alternative SUMO engine with the same outputs |

---

## 13. Glossary

* **Stage / approach**: one arm of a junction (S1–S4); in ATCS each stage serves one approach.
* **Cycle**: one full sequence of stages; **offset**: time shift of a junction's cycle against its neighbour.
* **PCU**: passenger car unit; vehicle count weighted by class factor.
* **Saturation flow (S)**: max discharge in PCU/h of green; **capacity** = S × g / C.
* **v/c (degree of saturation)**: demand / capacity; > 1 → queue grows.
* **Free left**: left turn not controlled by the signal (slip lane or free-on-red).
* **Green wave efficiency**: share of corridor vehicles that drove from the first junction to the end without stopping.
* **Window**: the recorded / simulated time span of a message (~5 min); **slot**: a forecast's 5-minute period.
* **IST**: India Standard Time (UTC+05:30); all ATCS times are epoch ms of IST wall-clock moments.

---

## 14. How to work with the user

* The user (simulation side) validates inputs from the input team and sends responses to the backend team; they want
  clear point-wise conclusions, evidence (numbers, files), and to know which team must act (input team / backend /
  us).
* Verify against real data before claiming a cause (the "flow" bug looked like a unit issue until the actual Nagpur
  message was checked).
* Don't type passwords or log in to RustDesk / ATCS yourself; the user signs in. The ATCS web app
  (`atcs.itms.katomaran.co.in`) can be inspected read-only in the browser pane once they are signed in; its API host
  is `atcs-api.itms.katomaran.co.in` (e.g. `/v1/users/corridor_forecast/<corridor_id>/details?horizon=2hr`).
