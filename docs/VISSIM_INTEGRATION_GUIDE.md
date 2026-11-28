# PTV Vissim Integration Guide – Nagpur ATCS

This integration simulates your ATCS data (junction geometry, stage timings, vehicle
arrivals) and "what-if" scenarios in **PTV Vissim**. It also turns the Vissim results back
into ATCS metrics. In operation it runs as a background worker that takes every ATCS input from
RabbitMQ (5-minute data, scenarios, forecasts) and answers with the Vissim results (section 8).

It is **file based**, so it works with **PTV Vissim 2026 Student** (no COM interface needed).
The old formula-based workers, the GIS dashboard and their Docker setup are in `_archive/`.

---

## 0. Ahinsa Chowk → Mohd Rafi Square corridor (exact replay)

```powershell
python vissim_scenario_runner.py all --corridor ahinsa_mohd_rafi --gui
```

* **Only the corridor junctions** are modelled: Ahinsa Chowk, Ladies Club Square and Mohd Rafi Square.
  All other roads become outer approaches. Other presets are listed under `corridors` in `vissim_config.json`,
  or pass `--corridor "A,B,C"`.
* **Exact replay** (`--demand-mode exact`, the default for replays): every vehicle in the input files is injected
  individually with its own class. It is timed to reach the ATCS detection zone (60 m before the stop line) at its
  recorded `zone_entry_time`.
  * The report's *Vehicle match* table checks input against Vissim for every approach and class. On the current
    data, 986 of 988 vehicles match, with a median timing offset of 1.5 s. The 2 missing vehicles were still queued
    on the oversaturated Mohd Rafi S2 approach when the run ended.
  * On the roads between junctions, vehicles leaving one junction exit the model 45 m downstream, and the next
    junction's recorded vehicles enter at that point. The ATCS data does not track vehicles between junctions, so
    this is the only way every approach can carry exactly the recorded vehicles.
    Use `--demand-mode flow` for continuous platoons driving through the whole corridor instead (flows are then
    rates, not the exact vehicles).
  * Each junction's 5-minute capture window starts at the same simulation second. The signals replay every
    recorded stage start and end. After the window, the signals keep cycling until queued vehicles have passed.
    KPIs only cover the recorded window.
* **Road design**:
  * dark asphalt with dashed lane lines, and landscaped medians on divided roads (or a centre line)
  * footpaths, stop lines, zebra crossings on both sides, and turn arrows
  * 3D signal masts whose heads show each stage's signal group
  * 3D information signs: junction and controller, and for each approach the stage, road, lanes, width, median,
    speed and the input vehicle counts
  * camera positions for 3D views
  * a styled layout (`.layx`) that opens on the Network Editor, fitted to the corridor, with road-name labels and
    the simulation clock; detectors, inputs, routes and measurement markers are hidden
  * Press **Continuous (F5)** to run. The **3D** button and camera positions give the 3D views.

### Map view

* **Real road alignment** (`osm_geometry.py`, `network.use_osm_geometry`). Every road follows its
  OpenStreetMap centreline instead of a straight line:
  * Divided roads use the middle between their two carriageways.
  * Junction centres sit in the middle of the road crossings.
  * The first 30 m at each junction stay straight, for the connectors and stop lines.
  * Traced lengths agree with the surveyed `distance_m` within about 1%.
  * OSM roads are cached in `osm_cache/network_roads.json`.
  * A road whose route disagrees with the survey falls back to a straight line, and the run notes say so.
* **Vissim background map** (default). When the network fits the Student 1 km box north-up (the corridor
  does), it is georeferenced (`refPointMap`/`refPointNet`, PTV spherical Mercator) and Vissim shows its own
  map under the roads.
  * That map is Mercator. Per the Vissim manual it drifts from the metric network with distance from the
    reference point: about 7% at Nagpur's latitude, or up to about 30 m at the ends of a corridor.
  * Rotated networks (all 5 junctions) cannot show it.
* **Optional true-scale satellite image** (`map_background.py`, off by default). Set
  `network.satellite_background: true` to load an Esri World Imagery picture, resampled into the network's
  own coordinates, as a Vissim background image. It has no drift and also works for rotated networks.
  Vissim's map is then switched off.
* **3D viewer.** Every run writes `results/network_editor.html`: a self-contained page that replays the Vissim
  run on the real Nagpur map with every result list and the report inside (it is also sent over RabbitMQ).
* **Pedestrians** are switched off (`pedestrians.enabled=false`): the ATCS feed has no pedestrian counts.
  The pedestrian study scenarios are in `_archive/pedestrian_scenarios/`.

## 1. How it works

```
junction_info.json  +  rafi/lcs/rajrani/gpo/ahinsa.json (simulation-data)  +  scenario JSON
                                   |
                     vissim_model_builder.py
       links/connectors (left-hand traffic), Indian vehicle mix (2W, auto, car, bus, truck),
       demand calibrated to observed stage counts, one signal controller per junction,
       detectors + travel-time sections + evaluation outputs
                                   |
                     vissim_models/<run>/nagpur_atcs.inpx  (+ model_manifest.json)
                                   |
             Vissim260.exe -s nagpur_atcs.inpx    (batch run, no interaction)
                                   |
                  .lsa  signal changes   .mer detector passages
                  .rsr  travel times     .fzp vehicle record (queued vehicles, standstill)
                  <model>.results/<run>.db  queue counters, delay measurements, network performance
                                   |
                     vissim_results_parser.py
       KPIs per junction/stage/corridor, observed-vs-Vissim comparison
                                   |
     results/simulation_results.json, vissim_kpis.json, report.html, network_editor.html
```

| File | Purpose |
| :--- | :--- |
| `vissim_queue_worker.py` | The pipeline: ATCS feeds from RabbitMQ -> Vissim -> results (section 8) |
| `vissim_scenario_runner.py` | CLI: `build`, `run`, `open`, `parse`, `all` (manual runs) |
| `vissim_model_builder.py` | Generates the `.inpx` network from ATCS data |
| `vissim_results_parser.py` | Converts Vissim outputs into ATCS KPIs and payloads |
| `vissim_config.json` | Vissim path, licence limits, calibration, turning ratios |
| `vissim_scenarios/*.json` | Example scenarios |
| `tools/` | `vissim_request_publisher.py` (test sender), `vissim_result_receiver.py` (viewing machine) |

---

## 2. Quick start

```powershell
pip install -r requirements.txt

# Your inputs: junction info + traffic data (simulation-data JSON) [+ --stage-timing CSV report]
python vissim_scenario_runner.py all --junction-info junction_info.json `
    --traffic rafi.json lcs.json rajrani.json gpo.json ahinsa.json

# Same, using the defaults (junction_info.json + the 5 local junction files)
python vissim_scenario_runner.py all

# Run a scenario
python vissim_scenario_runner.py all --scenario vissim_scenarios\green_wave_120s.json

# Watch any generated model in the Vissim GUI (press Continuous / F5)
python vissim_scenario_runner.py open vissim_models\<run folder>

# Re-parse the outputs of a run
python vissim_scenario_runner.py parse vissim_models\<run folder>
```

Inputs:

| Input | Flag | Notes |
| :--- | :--- | :--- |
| Junction info | `--junction-info` | Same format as `junction_info.json` / `junction_info_queue`. It is automatically cross-checked and enriched with OpenStreetMap (see §2a). |
| Traffic data | `--traffic` | `simulation-data` payloads (files, folders, or `"Junction=file.json"`). They provide the arrivals per stage, vehicle class and entry time. |
| Stage timing | `--stage-timing` | ATCS `stage_timing_report_*.csv`. This overrides the payload `stage_timing`. If the report comes from another day, its latest cycles are shifted onto the traffic window with one common shift, so the real offsets between junctions are kept. |

Every run writes **`results/report.html`**. It shows the inputs used, the OSM checks, the
results for each stage, a north-up LOS map, and the oversaturation warnings.

### 2a. OpenStreetMap enrichment (`osm_junction_enrichment.py`)

Runs automatically. Data is cached in `osm_cache/` and the output is
`junction_info_enriched.json`. `--refresh` re-downloads and `--no-osm` on the runner disables it.

* **Real arm directions.** These lay out the approaches in Vissim. For example, Raja Rani's
  East High Court Road arm (S2) runs north to GPO, and its Temple Road (East) arm (S1) runs
  south-east.
* **Free-left slip lanes.** These are short one-way `*_link` roads that turn left and bypass
  the junction. Raja Rani has 4, Ladies Club Square 2 (S2, S4), GPO Square 1 (S1). The ATCS map
  also shows a free left (left arrow green while the stage is red) without a slip lane at Ladies
  Club S3, GPO S2 and S3 and all four Ahinsa Chowk stages: 14 free lefts in all, none at Mohd
  Rafi Square. In Vissim each becomes a connector that
  follows the real slip road around the corner, outside the junction: `free_left_path` in
  `junction_info.json` ([lat, lon] points: the OSM way for Raja Rani, traced from the satellite
  image for Ladies Club Square), its ends joined to the kerb lanes. It is not signal-controlled,
  gives way to the traffic on the exit road where it joins it, and has its own discharge
  detector; routing decisions and entry counters of the next junction sit after that join.
  A slip without `free_left_path` turns on a smooth curve from 25 m before the stop line
  (`free_left_setback_m`) to 15 m into the exit road (`free_left_join_m`).
* **Road class and speed.** These set desired speeds when the connection has no speed limit.
* **Data checks.** It flags direction labels that disagree with the map, dual carriageways
  marked `has_median: false`, lane counts that disagree with OSM tags, and curved
  connections (road length much greater than the straight line).
* OSM has no width tags for these roads, so the surveyed widths and lanes in
  `junction_info.json` stay authoritative.

**PCU values** follow **Indo-HCM 2017** (CSIR-CRRI) for urban signalised intersections: 2W 0.4,
car 1.0, auto-rickshaw 0.5, bus/truck 1.6 (valid while heavy vehicles are at most 15% of the flow), the
same basis as the saturation flow. They can be changed in `vissim_config.json` → `pcu_factors`.

**"Vehicle input could not be finished completely"** means observed demand is higher than
the approach can discharge in its green time, so vehicles queue beyond the modelled road.
To reduce this, outer approaches are made as long as the 1 km box allows, with the busiest
approaches first. The network rotation is also chosen to maximise that storage. What
remains is reported per approach as latent vehicles and an estimated queue beyond the model.

A Vissim window opens briefly during `run`/`all`. That is the batch simulation, and it closes
by itself (a 600 s simulation takes about 45 s).

---

## 3. Signal modes

| Mode | Controller | What it does |
| :--- | :--- | :--- |
| `replay` (default) | Vissig fixed time | Reproduces the **observed** start/end of every stage in every cycle. All 5 junctions share one real clock, so the actual offsets between them are kept. Before and after the observed window, the typical cycle is repeated. |
| `plan` | Fixed time (simple) | Scenario plan: common/per-junction cycle, green splits (`observed` averages, `webster` from observed PCU flows with IRC saturation 525·W, or manual seconds), stage order, offsets, and automatic **green-wave** offsets along a route. |

Each ATCS stage is one signal group that serves one approach (split phasing). The signal
controller number is the junction code (J1 → SC 1).

Stage ids in `junction_info.json` are the ATCS ids, placed on the approach where the ATCS map
shows each stage's signal card; `approach_direction` is the side the stage's traffic comes from:

| Junction | S1 | S2 | S3 | S4 |
| :--- | :--- | :--- | :--- | :--- |
| Ladies Club Square | West (Law College Link) | South (WHC Road South) | East (Palm Road) | North (WHC Road North) |
| Mohd Rafi Square | South (WHC Road South) | East (Sadar Bazar Link) | North (WHC Road North Ext.) | West (Seminary Hills Road) |
| Ahinsa Chowk | South (WHC Road South) | East (Temple Road) | North (WHC Road North) | West (North Bazar Road) |
| GPO Square | East (Palm Road East) | North (GPO North Road) | West (Palm Road) | South (East High Court Road) |
| Raja Rani Square | East (Temple Road East) | North (East High Court Road) | West (Temple Road) | South (EHC Road South) |

Corridor through traffic therefore runs on: Ladies → GPO S1 → S3, GPO → Ladies S1 → S3;
Mohd Rafi → Ahinsa S3 → S4 → S3, Ahinsa → Mohd Rafi S1 → S2 → S1; GPO → Raja Rani S2 → S2,
Raja Rani → GPO S4 → S4.

---

## 4. Scenario file

```json
{
  "scenario_id": "green_wave_120s",
  "scenario_name": "Coordinated 120 s plan",
  "junctions": [{"junction": "GPO Square", "payload_path": "gpo.json"},
                {"junction": "Ahinsa Chowk", "payload_url": "http://.../ahinsa.json"}],
  "demand": {"global_scale": 1.2, "junction_scale": {"GPO Square": 1.1},
             "stage_scale": {"GPO Square": {"S1": 1.3}},
             "turning_ratios": {"GPO Square": {"S1": {"S2": 0.2, "S3": 0.6, "S4": 0.2}}}},
  "signal_plan": {"mode": "plan", "common_cycle_time_s": 120, "green_splits": "webster",
                  "green_splits_s": {"GPO Square": {"S1": 30, "S2": 25, "S3": 20, "S4": 35}},
                  "offsets_s": {"GPO Square": 30},
                  "coordination": {"route": ["Mohd Rafi Square", "Ladies Club Square", "Ahinsa Chowk"]}},
  "simulation": {"warmup_s": 120, "duration_s": 480, "random_seed": 42}
}
```

`coordination.directions`: `"both"` (default) searches the offsets for the most green-band arrivals in both
directions together, then the more even split between them. `"forward"` sets each green start to the platoon from
the previous junction along `route`, so the reverse direction gets whatever is left.

Requests in the RabbitMQ `simulation_scenario` format also work
(see `vissim_scenarios/rabbitmq_style_request.json`). `common_cycle_time_s` and
`junction_strategies[].offset_s` switch them to plan mode; their `junctions[]` entries may also carry `offset_s`,
`cycle_time_s` and `target_speed_kmh` of each junction.

**Free-flow speed** (`target_speed_kmh`, km/h): for the whole scenario, or per junction for the approaches of that
junction. It is the desired speed of every vehicle class in the run, in place of `vissim_config.json` `vehicle_types`
and the road speeds of `junction_info.json` (the defaults, 40 km/h). Green-wave offsets use it too. A speed without a
Vissim speed distribution (35 km/h, say) gets one, from the speed to 12.5 % above, the shape of Vissim's 40 km/h one.
Travel times, free-flow travel times, delays, speeds, LOS and emissions of the results follow from it.

Junctions with no payload fall back to the local files (`rafi.json`, `lcs.json`, …).

---

## 5. Outputs (`vissim_models/<run>/results/`)

* `vissim_kpis.json`: for each stage, arrivals and discharges (veh/h and by class),
  control delay and HCM LOS, average and maximum queue (m), stops per vehicle, and actual
  stage durations. Also junction totals, corridor link travel time, delay and space-mean
  speed, and network delay. All values are measured on the simulated vehicles:
  * **Queues** come from Vissim queue counters (every time step), restricted to the evaluation window.
  * **Stops per vehicle and standstill time** are counted on each vehicle's record (one record per second) for the
    same vehicles and section as the control delay: standstill = speed 0, as Vissim defines it; a stop is counted
    when a vehicle comes to a standstill, and again only after it has driven faster than 10 km/h, so creeping forward
    in a queue is not a new stop (Vissim's own count adds one for every creep). Waiting to enter the model at an
    outer approach counts as standing in the queue.
  * **Control delay** covers vehicles that entered during the window, followed until they
    leave the junction. On roads between junctions, the measurement section starts 60 m after
    the upstream junction (`movement_tt_internal_start_m`), so long queues are included.
  * **Saturation flow and start-up lost time** use the HCM field method: queued vehicles at
    green start, 4th to last vehicle per lane. Approaches with too few standing queues use
    the network value (`saturation_flow_source`).
  * **Capacity** is the discharge in cycles where the queue never cleared, when there are at
    least 2 such cycles. Otherwise it is saturation flow × effective green / cycle, with the
    HCM 2 s extension into amber. The two methods agree within ±5% on this network.
  * **v/c** is the input demand (PCU/h) over that capacity. The junction's critical v/c is
    Σ(v/s) × C / Σ effective green.
  * **Green utilised and wasted** are l1 + PCU discharged / saturation flow, against the
    displayed green.
  * **Cycle failures** are greens that end with a vehicle still waiting that was queued when
    the green started.
  * **Arrivals on green, platoon ratio and HCM arrival type** use each vehicle's unimpeded
    arrival time at the stop line, from its Vissim ideal travel time.
  * **Cycle length min / avg / max** is start-to-start of each stage.
  * **Corridors** add the travel time index, HCM urban-street LOS (speed as % of free-flow),
    95th-percentile travel time and buffer index, stops per trip, arrivals on green at the
    downstream junction, queue storage ratio, actual offset and offset error, and green-wave
    bandwidth.
  * **Network totals** come from Vissim vehicle network performance.

  When a value cannot be measured reliably it is left empty and the stage's `notes` say why.
  Examples: the queue runs past the measurement section or the model edge, or fewer than
  20 vehicles were measured.
* `comparison.csv`: observed ATCS vs Vissim for each stage (volumes, stage lengths, v/c,
  delay, LOS, queues, plus the measured Vissim v/c, capacity, saturation flow, green
  efficiency, cycle failures and arrivals on green). The `atcs_*` columns come from the ATCS
  metric engine (`compute_junction_stage_saturation`) run on both sides.
* `atcs_payloads/*.json`: standard `simulation-data` payloads rebuilt from Vissim, which the
  corridor worker and GIS dashboard can consume unchanged.
* `junction_performance_from_vissim.json`: the ATCS engine's report on the Vissim run.

---

## 6. Student licence constraints (handled automatically)

| Limit | How it is handled |
| :--- | :--- |
| No COM interface | Everything goes through files plus `Vissim260.exe -s` batch mode |
| Network ≤ 1 km × 1 km | The 5 junctions span 553 × 984 m. The model is **rotated about 44°** and outer approach roads are 90 m long, so it fits (987 × 987 m). |
| 1440 m Mohd Rafi → Raja Rani (Sadar) link | Excluded. Both ends become outer approaches whose traffic enters/exits at the model edge (`excluded_connections` in the config). |
| Simulation ≤ 600 s | Warm-up + evaluation are capped at 600 s. Longer scenarios (1 h) run as a representative 600 s sample; all volumes are hourly rates. |
| ≤ 10 signal controllers | 5 used |

With a full licence, set `"license": {"type": "full"}` in `vissim_config.json` (or pass
`--license full`). The model then stays north-up with longer approaches and includes the Sadar link.

---

## 7. Calibration notes

* **Demand.** Outer approaches get the observed per-minute arrival profile. Turning ratios
  start from 18/65/17 % (left/through/right) and are fitted so the flows between junctions
  match observed stage counts. Any shortfall is added as a mid-block input.
* **Saturation.** Observed ATCS discharge rates are very high (mostly two-wheelers). Tune
  `driving_behavior` in `vissim_config.json` (Wiedemann 74 `w74ax/w74bxAdd/w74bxMult`,
  lateral gaps) until `arrival_match_pct` in the results is close to 100 % on unsaturated
  approaches.
* The Vissim `.err` file lists "vehicle input could not be finished" where observed demand
  exceeds capacity (e.g. Mohd Rafi S2 about 2,700 veh/h). That is a real oversaturation
  signal, not a model error.
* **Outer-arm directions.** They come from `approach_direction`. Where that clashes with the
  real geometry (Raja Rani S2 actually points north towards GPO), the outer arm is
  moved into a free direction. This is listed in the run notes.

---

## 8. RabbitMQ pipeline: every ATCS input simulated in Vissim

```
ATCS --simulation_data (5-min, per junction)---+
ATCS --simulation_scenario (scenario)----------+   vissim_queue_worker.py  (Windows PC with PTV Vissim, background)
ATCS --simulation-forecast (per junction)------+-> build model > Vissim batch run > results, one run at a time
ATCS --vissim_simulation_request (direct)------+
backend --forecast-request (one corridor)------+
     <-- junction_performance_queue   5-minute runs: one junction-performance message per junction (9-11 KB)
     <-- corridor_performance_queue   5-minute runs: one corridor-performance message per corridor (8-11 KB)
     <-- simulation_scenario_response scenarios: one scenario-simulation message per scenario
     <-- forecast-response            forecasts: one forecast-simulation message per corridor of each forecast slot;
                                      forecast-requests: one forecast-response message each (or to its reply_queue)
     <-- vissim_simulation_viewer     the 3D replay page (HTML) of every run (~1.3 MB), deleted by RabbitMQ after 24 h
     <-- vissim_simulation_response   direct requests (tests)
tools/vissim_result_receiver.py (Linux or any OS, or its Docker container) saves the results and pages and serves
them to any browser
```

| Feed (`mode`) | Input | What the worker does | Demand in Vissim |
| :--- | :--- | :--- | :--- |
| `periodic` | `simulation_data`: one junction's `simulation-data` (5-minute window) per message | Groups the windows by their 5-minute period (`window_end` rounded to `period_s`, else the time the message arrived); runs the network when every junction has sent its window of that period, when data of the next period arrives, or `collect_wait_s.periodic` (300 s) after the first message. Missing junctions are named in `warnings`; a junction whose data cannot be read is simulated without, with a failed `junction-performance` message. When several batches wait for Vissim (a run takes longer than 5 minutes, or a backlog after the worker was stopped), only the newest is simulated; each older one gets a failed `junction-performance` message per junction with `error.stage` `skipped` (`queue_worker.periodic_latest_only`, default true). A `simulation-scenario` message on this queue is run as a scenario. | recorded vehicles (`continuous`) |
| `scenario` | `simulation_scenario`: `scenario_id` (+ `run_id`), `corridor_id`, `junctions` (payload / `payload_url`; each may carry `offset_s`, `cycle_time_s`, `target_speed_kmh`), `common_cycle_time_s`, `junction_strategies` (offsets), `target_speed_kmh`, `from_time` / `to_time` | One run of the junctions the scenario sends (a corridor whose other junctions it leaves out is simulated without them, with a warning) with the scenario's signal plan and free-flow speed | recorded vehicles (`continuous`) |
| `forecast` | `simulation-forecast` per junction: `forecast.slots[]`, the coming 5-minute slots (24 = 2 h ahead), each with `slot_id`, `slot_start` / `slot_end` (epoch ms), `available` and `vehicle_count` per stage and class; `stage.stage_timing`, the junction's latest signal timing | Simulates one slot: number `queue_worker.forecast_slot` in time order, counted from the end when negative (-1, the default, is the last, the farthest ahead: 21:25–21:30 for a message starting 19:30, its result a few minutes after 19:30; 0 is the first, the 5 minutes right after the signal timing sent). The signal timing simulated is the one recorded at the slot's time of day on an earlier day (`queue_worker.forecast_signal_timing`: the latest earlier day of the same kind, weekday or weekend, at most 8 days back; kept from every 5-minute payload in `vissim_models/_queue/_signal_timing`), because the controllers change plan at fixed times of day and `stage.stage_timing` is the timing recorded ~2 h before the slot; until one is kept, the message's own `stage.stage_timing`, with a warning. The input's `forecast.signal_timing_from_slot` and `forecast.signal_timing` say which timing was simulated. Collects the junctions of that `slot_id` (wait `collect_wait_s.forecast`, 120 s); the slot's counts are scaled to the timing window (same hourly volume). `forecast.vehicle_count` beside the list is the total of all slots and is not used. A message without `slots` is one slot: `forecast.vehicle_count` over `forecast.slot_start` / `slot_end`, else `window_start` / `window_end`, else `horizon_sec`. The result gives the slot's `slot_id` and `slot` start / end, its junctions the slot's `simulation_id` | Vissim-generated arrivals from the forecast volumes (`flow`) |
| `request` | `vissim_simulation_request` (format below) | One run as requested | per request (`continuous` default) |

* Feeds on/off, demand mode per feed, the network to collect (`collect_network`) and the waits: `vissim_config.json`
  -> `queue_worker`. Queue names: `rabbitmq_config.json` -> `queues`, or the environment / `.env` (`.env.example`).
* 5-minute and forecast messages are acknowledged as soon as they are stored on disk (`vissim_models/_queue/_collect`);
  closed batches wait in `_queue/_pending` and results in `_queue/_outbox` until the broker accepts them, so a
  restart or a broker outage loses nothing. One full 5-junction run takes about 1 minute. A message that cannot be used
  (e.g. a forecast without vehicle counts) is kept with the reason in `_queue/_skipped/<feed>` (the last 100).
* Scenario and direct requests are acknowledged after their result is published (redelivered after a lost connection
  and answered from the stored response).
* Run folders and request folders older than `queue_worker.keep_runs_days` (3 days) are deleted: a 5-minute
  network run leaves ~37 MB (~11 GB a day). The replay pages on the Vissim PC go after `viewer.keep_hours` (24 h).
  `worker.log` is rolled over at `log_max_mb` (20 MB).

```bat
:: Windows PC with Vissim (a logged-in session: Vissim opens its window for each batch run); deployment: README.md
setup_windows.bat                              & rem once: .venv + pika, .env (broker login, VISSIM_LICENSE), check
python vissim_queue_worker.py --check          & rem this PC (Vissim, licence, login, disk), the connection, all feed queues
start_worker_background.bat                    & rem minimized, restarts on exit, log: vissim_models\_queue\worker.log
install_autostart.bat                          & rem start it at every logon (install_autostart.bat --remove)
run_vissim_queue_worker.bat                    & rem or run it in a visible window

:: without RabbitMQ (tests): one message file per junction, or a whole request
python vissim_queue_worker.py --feed periodic gpo.json lcs.json rafi.json rajrani.json ahinsa.json
python vissim_queue_worker.py --feed forecast forecast_lcs.json forecast_gpo.json
python vissim_queue_worker.py --feed scenario --request vissim_scenarios\rabbitmq_style_request.json
```
```bash
# viewing machine (Linux or any Docker host): the result receiver in Docker; copy the tools/ folder there
cd tools
cp .env.example .env              # set RABBITMQ_PASS; choose the queues to read
docker compose up -d --build      # starts again after a reboot; results kept in the volume vissim_results
docker compose logs -f            # stop: docker compose down
# -> http://<host>:8780/  list of results;  /latest  newest visualization;  /api/results  as JSON;  /health

# or without Docker: Python 3 + pika, copy tools/vissim_result_receiver.py only
pip install pika
RABBITMQ_HOST=10.11.50.111 RABBITMQ_USER=atcs RABBITMQ_PASS=... python3 vissim_result_receiver.py --serve 8780
```

* Only the receiver runs in Docker: PTV Vissim needs Windows with a logged-in desktop and its licence, so the worker
  stays on the Vissim PC.
* `tools/.env`: the broker login; `RABBITMQ_VISSIM_VIEWER_QUEUE` (replay pages, default `vissim_simulation_viewer`,
  empty = none) and `RABBITMQ_RESULT_QUEUES` (comma-separated, default `vissim_simulation_response`: direct test
  requests); `RECEIVER_PORT` (8780); `VISSIM_RECEIVER_PUBLIC_URL` (the page address written in the log);
  `VISSIM_RESULTS_KEEP_DAYS` (30: result folders that received nothing for that long are deleted).
* RabbitMQ gives every message of a queue to one reader: add a result queue to `RABBITMQ_RESULT_QUEUES` only if the
  ATCS application does not read it, and empty `RABBITMQ_VISSIM_VIEWER_QUEUE` if the ATCS application takes the
  replay pages itself.
* The container runs as a non-root user on a read-only file system; `/health` answers 200 while the broker connection
  is up (503 otherwise), so `docker ps` shows it as healthy or unhealthy. `docker compose down` stops it cleanly: a
  message being saved goes back to its queue.

### Request (one message per simulation)

```json
{
  "type": "vissim-simulation-request",
  "request_id": "REQ-0001",
  "network": "ladies_gpo",
  "junctions": [ { "type": "simulation-data", "junction": "Ladies Club Square", "junction_id": "fc687dac-…",
                   "window_start": 1789628779000, "window_end": 1789629101000,
                   "stage_timing": { "1": { "S1": { "start_time": …, "end_time": … }, … }, … },
                   "vehicle_count": { "S1": { "15": { "zone_entry_time": …, "class": "car" }, … }, … } },
                 { "junction": "GPO Square", "payload_url": "http://atcs/…/gpo.json" } ],
  "junction_info": { "junctions": { … } },
  "options": { "demand_mode": "continuous" }
}
```

* `junctions` (required): the ATCS `simulation-data` payload of **every** junction of the network, embedded or by
  `payload_url`. A `payload_path` (a file on the ATCS server) is downloaded through `queue_worker.payload_path_urls`
  (path prefix -> URL prefix, e.g. `/data/simulation/` -> the ATCS file store). Junctions are matched by name, else by
  ATCS junction / controller id (`atcs_junction_ids`).
  The worker never falls back to old local files: a missing junction fails the request.
* `network` (optional): a corridor (`ahinsa_mohd_rafi`, `ladies_gpo`, `raja_rani_gpo`), `all`, an **ATCS corridor
  id** (`atcs_corridor_ids` in `vissim_config.json`) or a list of junction names. Default: the junctions sent.
* `junction_info` (optional): geometry in `junction_info.json` format; default: the worker's `junction_info.json`.
* `options.demand_mode` (optional): `continuous` (default) or `exact`; `scenario` (optional): a section 4 scenario
  (`signal_plan`, `demand`, `simulation`).
* `request_id`: else `correlation_id` / `message_id` of the message. Set `reply_to` to get the answer on your own queue.

### ATCS message formats (since 24 Nov 2026) — only these keys

`junction-performance`, `corridor-performance`, `scenario-simulation` and `forecast-simulation` /
`forecast-response` are sent **exactly** in the ATCS formats (`docs/samples/atcs_formats/`:
`junction_performance.json`, `corridor_performance.json`, `scenario_response.json`, `forecasted_data.json`): the
same keys, no others. The longer blocks described further below are kept only for direct requests
(`vissim-simulation-result`). One rule for the values in every format:

| Key | Value |
| :--- | :--- |
| `vehicles` (corridor, direction) | Vehicles that drove the **whole corridor** in that direction (both directions: the two added); `vehicle_mix` splits the same vehicles by class |
| `total_vehicles` (corridor-performance), `total_flow_volume` (forecast) | **All vehicles on the corridor road** in the window = `flow` × window / 3600 (the traffic arriving at the downstream approach of each road, averaged over the roads; both directions added) |
| `flow` (forecast) | All vehicles on the corridor road, **veh/h**; junctions: arrivals at all approaches, veh/h |
| `pcu`, `pcu_demand`, `corridor_pcu` | **PCU on the corridor road in the window** (factors two-wheeler 0.4, auto 0.5, car 1.0, bus/truck 1.6); junction `pcu`: PCU arriving at all its approaches in the window. Per hour: × 3600 / window seconds |
| `capacity_pcu`, `combined_capacity_pcu` | PCU the road's downstream approach(es) can take in the window: saturation flow × green / cycle, plus the free-left turners that do not need the green; `both_directions`: the two directions added (`combined_capacity_pcu` = `capacity_pcu` there). `corridor_pcu` = `pcu_demand` (both names are sent; the Monitoring page reads `corridor_pcu` and `combined_capacity_pcu` / `capacity_pcu`) |
| `queued_vehicles` (corridor, direction) | Vehicles queued (average) at the downstream approach of each road of the direction, added; `both_directions`: the directions added |
| `total_queue_length_meters`, `avg_queue_length_meters`, `queue_analytics` | From the direction's `roads[]`: total and average of their average queues (m); `queue_analytics`: `source` "roads", the same two, `max_queue_meters` (longest queue of its roads), `queue_storage_m` (corridor-performance: road length available for queuing), `total_queued_vehicles` (= `queued_vehicles`) |
| `roads[].avg_queue_length_m` = `queue_length_meters` = `queue_length_m`, `max_queue_length_m` | Queue at the road's downstream approach (m, average / longest); `roads[].emissions`: all traffic on that road (8 keys) |
| `vc_ratio`, `saturation` (corridor, direction) | `pcu` / `capacity_pcu` of the same block — **LOS is F whenever it is above 1**, otherwise from the speed |
| `pcu`, `capacity_pcu`, `vehicle_mix` (junction, since 25 Nov 2026) | In the window: PCU arriving at all its approaches (= the PCU of `vehicle_mix`, the vehicles counted on its approaches by class = the stages' `vehicle_mix` added); `capacity_pcu`: what all its approaches can take (saturation flow × green / cycle, plus the free-left turners); `overall_junction_performance.capacity_pcu` is the same value |
| `overall_junction_performance.demand_pcu_h` | The same demand **per hour** (`pcu` × 3600 / window seconds): use it for hourly flow rates and their averages ("Avg Junction Flow Rate") |
| `vc_ratio`, `saturation_pct`, `overall_degree_of_saturation_vc` (junction) | `pcu` / `capacity_pcu` (`saturation_pct` = × 100): the volume-weighted v/c of its stages, so the UI's PCU, capacity and v/c agree. Junction LOS is from the control delay only (HCM signalised intersection), so it can be E or F below v/c 1 |
| `vc_ratio` (stage) | Its PCU / its capacity, free-left turners counted on both sides; stage LOS from its delay, F when the v/c is above 1 |
| `cycle_s`, `latitude`, `longitude` (junction); stage `approach` = `arrives_from`, `lane_width_m`, `saturation_flow_pcu_per_hr`, `free_left_flow_veh_per_hr`, `turn_split_pct`, `free_left` (since 25 Nov 2026) | Average cycle measured in the run (s); position from `junction_info.json`; the side the approach's traffic comes from (lower case); lane width = (kerb-to-kerb − median or centre line) / 2 / lanes, kept within 3.0–4.5 m; Indo-HCM saturation flow of the approach (PCU/h of green); free-left turners per hour (null: no free left); the run's **fitted** turning shares in % (left incl. free left / straight / right; estimated, the ATCS sends no turning counts); `free_left`: `to_stage_id`, `has_raised_island` (from the survey), null when the approach has no free left |
| corridor `roads[]`: `from_junction_id`, `to_junction_id`, `free_flow_travel_time_s`, `travel_time_index`, `speed_pct_of_free_flow`, `arrivals_on_green_pct`, `green_band_s` | Per road: ids of its junctions, free-flow travel time (s), travel time ÷ free-flow, speed as % of free-flow, % of vehicles arriving on green, green band (s) |
| `average_control_delay_sec_veh` (junction), `avg_delay_s` (stage) | Control delay per vehicle (s): stage = its vehicles' average; junction = the average over all vehicles of all approaches (not the plain mean of the stages) |
| `travel_time_s` / `travel_time_sec`, `avg_delay_s` / `signal_delay`, `avg_speed_kmh` / `speed_kmh`, `stops_per_vehicle`, `los` | The corridor vehicles **after the first signal** (its stop line to the end; `length_m` / `travel_time_s` = speed); LOS = HCM urban street from speed % of free flow, F when `vc_ratio` > 1 |
| `green_wave_efficiency_pct` / `green_wave` | Corridor vehicles that drove from the first junction to the end without stopping, % |
| `progression_efficiency_pct` | From the signal timing alone: green band / green of the upstream stage, % (100 = the offsets let a platoon through) |
| `queue_length` (forecast) | Vehicles queued (average) on the approaches a direction passes; corridor: the directions added |
| `*_h` keys | Per hour; every other count / PCU: in the message window (`window`, `period_summary.duration_minutes`) |
| `period_summary.cycles_aggregated` | Signal cycles in the window |
| `confidence_low`, `confidence_high` | `null` (no confidence band computed) |

`junction-performance`: one message per junction (`junctions` holds that one junction). A partly simulated scenario
(Student licence): `window` / `period_summary` are the **requested** period and its counts are scaled to it; the
`warnings` say which part was simulated.

### Response messages: one queue per kind

| Queue | Message `type` | When | One message per | Size |
| :--- | :--- | :--- | :--- | :--- |
| `junction_performance_queue` | `junction-performance` | every 5-minute run | junction | 9–11 KB |
| `corridor_performance_queue` | `corridor-performance` | every 5-minute run | corridor | 8–11 KB |
| `simulation_scenario_response` | `scenario-simulation` | every scenario | scenario | ~25 KB (2 junctions) |
| `forecast-response` | `forecast-simulation` | every forecast slot | corridor (3 per slot) | ~20–30 KB (2–3 junctions) |
| `vissim_simulation_viewer` | `vissim-simulation-viewer` | every run above | run (the 3D replay HTML) | 0.5–1.3 MB, kept 24 h |
| `vissim_simulation_response` | `vissim-simulation-result` | direct request (tests) | request | ~70 KB (5 junctions) |

Each message has `status: "completed"`, or `"failed"` with `"error": {"stage": "input" | "network" | "simulation" |
"worker", "message": "…"}` instead of the values (a failed 5-minute run sends one failed junction-performance message
per junction of the batch). No "executing" message is sent (`queue_worker.send_ack: true` adds one).

When a scenario run starts, one acknowledgement per junction goes to the scenario result queue
(`simulation_scenario_response`) before the result (`queue_worker.scenario_ack`, default true):

```json
{"type": "simulation-ack", "scenario_id": "8f3a2c1e-1111-2222-3333-444455556666", "status": "started",
 "junction_controller_id": "0346232c-576f-4b25-9a6d-849e79184c4e", "message": "simulation started"}
```

Every result message carries **every metric the run calculates** for what it describes, including its fuel use and
exhaust emissions (`emissions`), in the same blocks with the same keys everywhere. Real messages of each queue: [samples/](samples/).

```text
junction-performance                           corridor-performance
  type, status, junction_id, simulation_id,      type, status, corridor_id, corridor,
  junction, request_id, window, timestamp        request_id, window, timestamp
  <junction metrics>, emissions                  junctions[]           junction_id, junction
  stages[]        <stage metrics>, emissions     both_directions       <corridor metrics>, emissions
    vehicle_mix   vehicles per class             directions[]          <direction metrics>, emissions
    free_left     <free-left metrics> | null       junctions_passed[]  junction_id, junction, stage, vc_ratio, avg_delay_s, los
  network         <network metrics>, emissions     roads[]             <road metrics>, emissions
  warnings[]                                         progression       <green wave detail> | null
                                                 network               <network metrics>, emissions
                                                 warnings[]

scenario-simulation                            forecast-simulation (one per corridor of the slot)
  type, status, scenario_id, corridor_id,        type, status, slot_id, slot {start, end},
  window, timestamp                              request_id, timestamp, corridor_id, corridor
  network         <network metrics>              junctions[]      the corridor's junctions, as in
  junctions[]     junction_id, simulation_id,                     scenario-simulation (with stages[])
                  junction, <junction metrics>,  both_directions  as in corridor-performance
                  stages[]                       directions[]     as in corridor-performance
                                                 network          <network metrics>
                                                 warnings[]
  corridors[]     corridor_id, corridor, junctions[],
                  both_directions, directions[]
  warnings[]
```

* `junction_id` / `simulation_id`: copied from the ATCS message of that junction, and `junction_controller_id` when
  it has one (ATCS scenarios: their `junction_id` is the junction's, while the 5-minute data's `junction_id` is the
  controller's); `corridor_id`: the ATCS corridor id (`atcs_corridor_ids` in `vissim_config.json`). `request_id`
  (scenario: `scenario_id`) also names the run's replay.
* `window`: the recorded data simulated; forecast results give the forecast `slot` instead. Data without a window of
  its own (an ATCS scenario sends only stage timings and vehicles) gets the part that was simulated. The Student
  licence allows 600 s per run, warm-up included, so a 1-hour scenario is simulated as its first 7 to 9 minutes; a
  warning then names the part and the results are rates per hour of it.
* `scenario-simulation` also echoes the scenario message's `run_id` and `target_speed_kmh` when it has them.
* Units are in the key: `_s` seconds, `_m` metres, `_kmh` km/h, `_pct` percent (0–100), `_veh_h` vehicles per hour,
  `_pcu` **PCU in the block's own window, not per hour** (`pcu_window_s` seconds: a 5-minute run's window, a
  forecast's 5-minute slot, a series' minute; 15 cars in 5 minutes = 15 PCU, not 180), `_pcu_h` **PCU per hour**: every
  `*_pcu` of a junction, stage and corridor has a `*_pcu_h` twin (`demand_pcu_h`, `capacity_pcu_h`, `throughput_pcu_h`,
  `corridor_pcu_h`, `combined_pcu_demand_h`, `combined_capacity_pcu_h`; short forecast format: `pcu_h`) - **average
  the `_pcu_h` values for a flow rate over a period**, never the `_pcu` ones (`_pcu_h` = `_pcu` x 3600 / `pcu_window_s`;
  a scaled scenario keeps them per hour); saturation flow `saturation_flow_pcu_h` per hour of green, `_veh_hours` vehicle-hours, `_veh_km` vehicle-km, `_l_h` / `_kg_h` / `_g_h` litres / kilograms /
  grams per hour; keys without a unit are counts or ratios.
* `null`: not measurable in that window (too few vehicles, the queue fills the road, no free-left slip, …); the
  `notes` of the stage, direction or road say why. `*_is_lower_bound: true`: the true value is at least this high.
* `network` is the same in every message of a run: the whole simulated network.
* `warnings`: data problems of the junction / corridor (e.g. a junction message with fewer vehicle records than it
  announces; a scenario whose junction has exactly the same number of vehicles on every approach, i.e. placeholder
  demand instead of recorded traffic, such as a historic replay of a date without data), and PTV Vissim errors of the run.

**Junction metrics** (top level of `junction-performance`; each `junctions[]` entry of the other results)

| Key | Meaning |
| :--- | :--- |
| `pcu_window_s` | Seconds the junction's `*_pcu` values are for (its evaluated window; a scaled scenario: the requested period) |
| `demand_veh_h`, `demand_pcu` | Traffic arriving at the junction, all approaches (veh/h; PCU in the window) |
| `demand_series` | The junction's demand over time, all approaches together, counted like `demand_veh_h`: one element per minute of the simulated window, the last one shorter when the window is not whole minutes: `from`, `to` (IST), `duration_s`, `vehicles` (count in that minute), `vehicles_per_hour`, `pcu` (PCU in that minute), `vehicle_mix` (`two_wheeler`, `car`, `auto`, `bus`, `truck`, adding up to `vehicles`). For charts of flow, vehicle mix and demand over the window |
| `throughput_veh_h`, `throughput_pcu` | Traffic that crossed the stop lines (veh/h; PCU in the window) |
| `avg_delay_s` | Average control delay per vehicle (vehicle-weighted over the approaches) |
| `los` | Level of service from `avg_delay_s` (HCM): A ≤10, B ≤20, C ≤35, D ≤55, E ≤80, F >80 s |
| `stopped_delay_s` | Time standing still per vehicle (vehicle-weighted over the approaches) |
| `stops_per_vehicle` | Stops per vehicle (vehicle-weighted over the approaches) |
| `vc_ratio` | Critical v/c of the junction = `flow_ratio_sum` × cycle / total effective green; above 1: the signal cannot serve the demand |
| `flow_ratio_sum` | Sum over the stages of signalised demand / saturation flow |
| `avg_queue_length`, `avg_queue_length_m` | Average queue length: the mean of the approaches' average queues (both keys, the names of the ATCS junction-performance format) |
| `max_queue_length_m` | Longest queue of any approach |
| `cycle_s`, `cycle_min_s`, `cycle_max_s`, `cycles` | Signal cycle length (average, shortest, longest) and the cycles evaluated |
| `cycle_failures` | Cycles in which a queue did not clear, all approaches together |
| `vehicles_unable_to_enter` | Vehicles that could not enter the model (queue past the modelled road) |
| `free_left_veh_h` | Vehicles per hour that used the free-left slips (`null`: none at this junction) |
| `emissions` | Fuel and exhaust emissions of all its approaches (Emissions, below) |
| `stages[]` | One entry per stage (approach), below |

**Stage metrics** (`stages[]`)

| Key | Meaning |
| :--- | :--- |
| `stage`, `approach`, `road`, `lanes`, `approach_width_m` | The approach: stage id, direction it comes from, road, lanes, width |
| `demand_veh_h`, `demand_pcu` | Traffic that arrived at the stop line in the simulation (veh/h; PCU in the junction's window) |
| `recorded_veh_h` | Arrivals recorded by ATCS |
| `arrival_match_pct` | `demand_veh_h` / `recorded_veh_h` × 100 (100 = the simulation reproduced the recorded volume) |
| `arrivals_veh_h`, `vehicles_arrived` | Vehicles that entered the approach in the window (rate, count) |
| `throughput_veh_h`, `throughput_pcu`, `vehicles_discharged` | Vehicles that crossed the stop line (veh/h, PCU in the window, count) |
| `vehicle_mix` | Vehicles per class: `two_wheeler`, `car`, `auto`, `bus`, `truck` |
| `green_s`, `effective_green_s`, `amber_s` | Average green per cycle; effective green (green + the 2 s of amber still used − 2 s start-up lost time); amber |
| `cycle_s`, `green_ratio` | Cycle length; green / cycle |
| `avg_stage_duration_s`, `recorded_stage_duration_s`, `stage_count` | Stage length in the simulation and in the ATCS data; times the stage ran |
| `saturation_flow_pcu_h` | Saturation flow from the approach width (Indo-HCM 2017) |
| `simulated_saturation_flow_pcu_h` | Queue discharge rate measured in Vissim (`null`: no standing queue to measure) |
| `capacity_pcu` | PCU the approach can serve in the window: `saturation_flow_pcu_h` × effective green / cycle × window |
| `vc_ratio` | Signalised demand (free-left excluded) / capacity; above 1: more traffic than the green can serve |
| `green_utilization_pct` | Share of the green's capacity that traffic used (at most 100) |
| `green_capacity_used_pct` | The same without the 100 cap (above 100: Vissim discharged faster than the width-based rate) |
| `avg_delay_s`, `los` | Average control delay per vehicle and its level of service (F also when `vc_ratio` > 1) |
| `stopped_delay_s`, `stops_per_vehicle`, `delay_vehicles_measured` | Time standing still and stops per vehicle, for the vehicles of the delay; vehicles the delay is measured on. A stop is counted on each vehicle's record when it comes to a standstill, and again only after it has driven faster than 10 km/h (creeping forward in a queue is not a new stop) |
| `avg_queue_length`, `avg_queue_length_m`, `max_queue_length_m`, `avg_queued_vehicles` | Queue length (average, the same value under both names; longest) and vehicles queued on average |
| `queued_beyond_model_edge_max`, `queued_beyond_model_edge_avg` | Vehicles waiting outside the modelled road (longest, average) |
| `saturation`, `avg_flow_rate`, `avg_stopped_delay` | The same values under the key names of the ATCS junction-performance format: `saturation` = `vc_ratio` (degree of saturation), `avg_flow_rate` = `arrivals_veh_h` (vehicles per hour arriving at the stop line), `avg_stopped_delay` = `stopped_delay_s` (seconds) |
| `cycles`, `cycle_failures`, `cycle_failure_pct` | Cycles evaluated; cycles in which a vehicle queued at the start of green still waited at the next red |
| `vehicles_unable_to_enter` | Vehicles of this approach that could not enter the model |
| `arrivals_on_green_pct` | Vehicles reaching the stop line on green, % |
| `platoon_ratio` | `arrivals_on_green_pct` / 100 / `green_ratio`: above 1 = traffic arrives in platoons on green |
| `arrival_type` | HCM arrival type 1–6 from the platoon ratio (≤0.50: 1, ≤0.85: 2, ≤1.15: 3, ≤1.50: 4, ≤2.00: 5, else 6) |
| `free_left` | The free-left slip of this approach (`null`: none): `to_stage`, `to_road`, `type`, `vehicles`, `flow_veh_h`, `share_of_approach_pct` (vehicles), `share_of_approach_pcu_pct` (PCU, left out of `vc_ratio`), `turning_share_used_pct` (left-turn share given to Vissim), `avg_travel_time_s`, `avg_delay_s` and `trips_measured` over the slip |
| `delay_is_lower_bound`, `stops_is_lower_bound`, `cycle_failures_is_lower_bound` | The value is a minimum (vehicles still waiting at the end, or beyond the model edge) |
| `queue_includes_beyond_edge` | `max_queue_length_m` / `avg_queue_length_m` include the vehicles waiting beyond the model edge |
| `emissions` | Fuel and exhaust emissions of the traffic of this approach: on its road, through the junction and on the junction's exits to the model edge (Emissions, below) |
| `notes` | Why a value is `null` or a lower bound |

**Corridor metrics**: `both_directions` = the two directions together, vehicle-weighted. Every travel, delay, stop,
arrival-on-green and green wave value of a corridor (its directions, `junctions_passed[]` and `roads[]` too) is for the
**corridor's own vehicles**: those that drove the whole corridor in that direction, followed through each junction on
their own Vissim records. Vehicles that turned in or out on the way are left out (the `approach_*` keys of
`junctions_passed[]` give the approach with all its traffic). Queues and emissions are of all traffic on the roads.

| Key | Meaning |
| :--- | :--- |
| `vehicles` | Vehicles that drove the whole corridor (end to end) in the window: a count, so it grows with the length of the simulated window |
| `vehicle_mix` | The same vehicles by class (`two_wheeler`, `car`, `auto`, `bus`, `truck`), adding up to `vehicles`; `both_directions`: the two directions added. Use this for a direction's vehicle composition, not the junctions' `stages[].vehicle_mix` (all traffic of every approach, all directions) |
| `vehicles_per_hour` | `vehicles` per hour of the simulated window (`both_directions`: the two directions added). Compare runs (scenario vs baseline) by this, not by `vehicles`: two runs can simulate windows of different length |
| `corridor_flow_veh_h`, `corridor_pcu` | Traffic **on the corridor road**, not only the end-to-end vehicles: veh/h, and PCU in the corridor's window (`both_directions.pcu_window_s`; a forecast: the 5-minute slot), arriving at each junction from the previous one of the corridor (the demand of that approach, so also vehicles that joined or will leave the corridor; the junctions' side streets are left out), averaged over the roads of the direction; `both_directions`: the two directions added. This is `flow` and `pcu` of the short forecast format (`forecast[]` and its `direction[]`). `combined_pcu_demand` is all approaches of all junctions instead |
| `capacity_pcu` (directions), `combined_capacity_pcu` (`both_directions`) | Capacity of the corridor road in PCU for the window: of the same approaches as `corridor_pcu` (saturation flow × effective green / cycle × window, averaged over the roads); `both_directions`: the two directions added. `corridor_pcu` / capacity is the road's v/c, given as `vc_ratio`. The junctions' side streets are not in it (unlike `combined_pcu_demand`) |
| `flow_series` | `corridor_flow_veh_h` over time (directions; `both_directions`: the two added, which gives the direction split per minute): one element per minute of the simulated window, the last one shorter when the window is not whole minutes: `from`, `to` (IST), `duration_s`, `vehicles` (count in that minute), `vehicles_per_hour`, `pcu` (PCU in that minute), `vehicle_mix` (`two_wheeler`, `car`, `auto`, `bus`, `truck`, adding up to `vehicles`). A corridor of three junctions averages its two roads, so counts can have one decimal |
| `vc_ratio`, `saturation` (directions and `both_directions`) | **The v/c of the LOS rule** (= `signal_vc_ratio`): the highest approach v/c of the junctions after the first (`junctions_passed[1:].vc_ratio`, signalised traffic, free-left turners left out); `both_directions`: the higher direction. So in every direction **`los` is F whenever `vc_ratio` > 1** (and otherwise from the speed). A direction without a junction after the first: `road_vc_ratio` |
| `road_vc_ratio` | v/c of the corridor road: `corridor_pcu` / `capacity_pcu` (`both_directions`: / `combined_capacity_pcu`): all traffic on the road, free-left turners included, over the signal capacity, so it can be above `vc_ratio` (and above 1 without LOS F). Each junction's own v/c is in its junction-performance message |
| `travel_time_s`, `travel_time_index` | Average travel time **after the first signal** (its stop line to the end of the corridor: the same stretch as `avg_speed_kmh`, `avg_delay_s`, `stops_per_vehicle`, `los` and the green wave, so `length_m` / `travel_time_s` = `avg_speed_kmh`); travel time / free-flow travel time (1 = no delay) |
| `end_to_end_travel_time_s`, `end_to_end_travel_time_index` | The same over the whole trip, the wait at the first signal included (what `travel_time_s` was before) |
| `avg_speed_kmh` | Space-mean speed **after the first signal**: total distance / total time from crossing the first junction's stop line to the end of the corridor (the wait at the first signal is left out, as for the green wave) |
| `end_to_end_speed_kmh` | `end_to_end_length_m` / `end_to_end_travel_time_s`: the speed over the whole trip, the wait at the first signal included |
| `avg_delay_s` | Signal delay per vehicle after the first signal (its stop line to the end of the corridor, over the free-flow time): the same vehicles and stretch as `green_wave_efficiency_pct` and `avg_speed_kmh`, so it falls when the green wave improves |
| `entry_signal_delay_s` | Wait at the first signal (random arrivals: offsets cannot remove it, only its green split / cycle) |
| `end_to_end_delay_s` | Delay per vehicle over the whole trip (≈ `entry_signal_delay_s` + `avg_delay_s`) |
| `stopped_delay_s`, `stops_per_vehicle` | Per vehicle **after the first signal** (the vehicles and stretch of the green wave: `stops_per_vehicle` is 0 when `green_wave_efficiency_pct` is 100) |
| `end_to_end_stopped_delay_s`, `end_to_end_stops_per_vehicle` | Per vehicle over the whole trip, the stop at the first signal included (what `stops_per_vehicle` was before) |
| `total_delay_veh_hours` | `end_to_end_delay_s` × `vehicles` / 3600 |
| `los` | Both directions together: urban street LOS from `speed_pct_of_free_flow` = free-flow time / actual time after the first signal, vehicle-weighted over both directions (the same basis as `avg_speed_kmh`, `avg_delay_s` and `green_wave_efficiency_pct`); F when a junction after the first has v/c > 1 |
| `worst_direction_los` | The worse of the two directions' `los` |
| `oversaturated` | `true` when either direction is over capacity at a junction after its first (its `signal_vc_ratio` > 1): why `los` is F |
| `signal_vc_ratio` | The higher of the two directions' `signal_vc_ratio` |
| `end_to_end_los` | The worse direction's LOS over the whole trip, the wait at the first signal included (the earlier `los`) |
| `arrivals_on_green_pct` | Corridor vehicles reaching the junctions after the first one on green (at their unimpeded arrival time), % |
| `green_wave_efficiency_pct` | Corridor vehicles that drove from the first junction to the end of the corridor **without stopping**, %: 100 = all of them stopped at most at the first junction (the wait there, on arrival, is not part of the green wave) |
| `green_band_s` | Signal timing alone: seconds per cycle in which a platoon leaving a junction on green, at the progression speed, also meets green at the next one |
| `signal_band_efficiency_pct` | Signal timing alone: `green_band_s` / green of the upstream stage feeding the road × 100 (100 = the offsets would let a platoon through on an empty road; it does not count vehicles) |
| `emissions` | Fuel and exhaust emissions of all traffic on the corridor's roads (Emissions, below) |

**Scenarios longer than one run (`extrapolation`)**: the Student licence simulates 600 s per run, so a 1 h or 3 h
scenario (or direct request) is simulated as its first ~440 s (`window`, and a `warnings` line). With
`queue_worker.extrapolate_counts` (default true) its **counts and totals are scaled to the whole requested period**:
each approach by its recorded vehicles in the requested period / in the simulated part (a peak outside the simulated
part is counted; an approach with fewer than 5 recorded vehicles in the part uses the time ratio). Scaled: `vehicles`,
`vehicle_mix`, `vehicles_per_hour` (scaled vehicles / requested hours) and `total_delay_veh_hours` of the directions
and `both_directions`, `junctions_passed[].corridor_vehicles`, `roads[].vehicles`; the stages' `vehicles_arrived`,
`vehicles_discharged`, `vehicle_mix`, `free_left.vehicles`, `cycles`, `cycle_failures`, `demand_pcu`, `throughput_pcu`; the junctions' `cycles`,
`cycle_failures`, `vehicles_unable_to_enter`, `demand_pcu`, `throughput_pcu`; the corridors' `corridor_pcu`,
`combined_pcu_demand`; capacity in PCU (`capacity_pcu`, `combined_capacity_pcu`) by requested / simulated duration, and
`pcu_window_s` becomes the requested duration; the network's `vehicles_completed`, `total_*` and stops. **Not scaled**
(the simulated part): averages, percentages, LOS, green wave, per-hour rates (`*_veh_h`, emissions), queue lengths.
The message then has

| Key | Meaning |
| :--- | :--- |
| `extrapolation.requested_window`, `simulated_window` | `start`, `end`, `duration_s` of the period asked for and of the part simulated |
| `extrapolation.network_factor`, `time_ratio` | Network scale factor (recorded vehicles), and requested / simulated duration |
| `extrapolation.factors` | `{junction: {junction: factor, stages: {stage: factor}}}`; a corridor direction uses the factor of its entry stage |
| `directions[].simulated_vehicles`, `both_directions.simulated_vehicles` | `vehicles` before scaling (the simulated part) |

These are estimates: they assume the simulated part's turning shares and completion rates hold for the whole period. `demand_series` and `flow_series` are never scaled: they cover the simulated window only (their `from` / `to` say which minutes).
A full PTV Vissim licence (`VISSIM_LICENSE=full`) simulates the whole period instead and sends no `extrapolation`.

**Direction metrics** (`directions[]`): the corridor metrics for one direction, plus

| Key | Meaning |
| :--- | :--- |
| `direction`, `from_junction_id`, `from_junction`, `to_junction_id`, `to_junction` | Direction and its end junctions |
| `entry_stage`, `exit_stage` | Approach where the trip enters the first junction; exit at the last one |
| `length_m` | Length after the first signal (its stop line to the end of the corridor), the distance of `travel_time_s` |
| `end_to_end_length_m` | Whole trip length (entry approach of the first junction to the exit of the last) |
| `free_flow_travel_time_s` | Travel time without other traffic and signals, after the first signal |
| `travel_time_p95_s` | 95th percentile travel time of the whole trip (20 vehicles or more) |
| `buffer_index` | (`travel_time_p95_s` − `end_to_end_travel_time_s`) / `end_to_end_travel_time_s`: extra time to plan for reliability (whole trip) |
| `planning_time_index` | `travel_time_p95_s` / whole-trip free-flow travel time |
| `speed_pct_of_free_flow` | Free-flow time / actual time from the first signal's stop line to the end × 100 (the basis of `los`) |
| `los` | Urban street facility level of service (HCM 6: segment running time plus the control delay at each segment's downstream junction, so the wait at the first junction is outside the corridor) from `speed_pct_of_free_flow` = free-flow time / actual time from the first signal's stop line to the end: A >80, B >67, C >50, D >40, E >30, else F; F also when a junction after the first has v/c > 1 |
| `end_to_end_los` | The same scale over the whole trip, the wait at the first signal included (the earlier `los`) |
| `oversaturated` | `true` when a junction after the first is over capacity (`signal_vc_ratio` > 1), which makes `los` F whatever the speed |
| `signal_vc_ratio` | The v/c the LOS rule uses (the same as `vc_ratio`): the highest approach v/c (`junctions_passed[1:].vc_ratio`) of the junctions after the first, signalised traffic only (free-left turners left out) |
| `junctions_passed[]` | Each junction on the way: the `stage` used, its `vc_ratio`, and for the corridor vehicles `corridor_vehicles`, `avg_delay_s` (their delay at this junction; the junctions add up to the direction's `end_to_end_delay_s`, those after the first to its `avg_delay_s`), `los`, `stopped_delay_s`, `stops_per_vehicle`, `passed_without_stop_pct`, `arrivals_on_green_pct`; `approach_avg_delay_s`, `approach_los`: the approach with all its traffic |
| `roads[]` | Each road between two junctions, below |
| `emissions` | Fuel and exhaust emissions of all traffic on the roads of this direction |
| `notes` | Why a value is `null` |

**Road metrics** (`roads[]`: the corridor vehicles from one junction to the next): `from_junction_id`, `from_junction`,
`to_junction_id`, `to_junction`, `length_m` (road length), `vehicles`, the travel keys of a direction (`travel_time_s`
… `stops_per_vehicle`, `notes`) and `los` (F also when the approach at `to_junction` has v/c > 1), plus

| Key | Meaning |
| :--- | :--- |
| `road`, `from_stage`, `to_stage` | Road name; stage at `from_junction` that feeds the road; approach at `to_junction` |
| `arrivals_on_green_pct`, `platoon_ratio`, `arrival_type` | Arrival quality of the corridor vehicles at `to_junction`, as for a stage |
| `green_wave_efficiency_pct` | Corridor vehicles that drove from `from_junction` through `to_junction` without stopping, % |
| `green_band_s`, `signal_band_efficiency_pct` | Signal timing of this road alone (definitions above) |
| `progression` | Signal coordination of the two junctions (`null`: not measurable): `progression_speed_kmh` (free speed of the road), `progression_time_s` (stop line to stop line at that speed), `ideal_offset_s` (offset that gives the best green wave), `actual_offset_s` (offset of the greens in the run), `offset_error_s`, `green_band_pct_of_cycle`, `cycles` |
| `queue_storage_m` | Road length available to a queue at `to_junction` |
| `avg_queue_length_m`, `max_queue_length_m`, `max_queue_to_storage_ratio`, `avg_queue_to_storage_ratio` | Queue at `to_junction` (average, longest) and its share of the storage (1 = the queue reaches `from_junction`: spillback) |
| `time_queue_over_80pct_storage_pct` | Share of the time the queue filled more than 80 % of the road |
| `emissions` | Fuel and exhaust emissions of all traffic on this road |

**Network metrics** (`network`)

| Key | Meaning |
| :--- | :--- |
| `vehicles_completed`, `vehicles_in_network_at_end` | Vehicles that finished their trip; vehicles still driving when the run ended |
| `vehicles_unable_to_enter` | Vehicles that could not enter the model, all approaches |
| `avg_delay_s`, `stopped_delay_s`, `stops_per_vehicle`, `avg_speed_kmh` | Per vehicle over its whole trip through the network (PTV Vissim network performance; stops counted on the vehicle records as for the approaches) |
| `total_travel_time_veh_hours`, `total_delay_veh_hours`, `total_stopped_delay_veh_hours` | Totals of all vehicles |
| `total_stops`, `total_distance_veh_km` | All stops; distance driven by all vehicles |
| `unable_to_enter_delay_veh_hours` | Waiting time of the vehicles that could not enter |
| `junction_avg_delay_s`, `junction_los`, `junction_delay_vehicles_measured` | Control delay at the junctions, vehicle-weighted over every approach, its level of service, and the vehicles measured |
| `bottleneck_approach` | Approach with the highest v/c: `junction_id`, `junction`, `stage`, `vc_ratio` |
| `bottleneck_junction` | Junction with the highest delay: `junction_id`, `junction`, `avg_delay_s`, `los` |
| `data_quality` | How closely the simulation reproduced the ATCS data: `boundary_recorded_vehicles`, `boundary_simulated_vehicles`, `boundary_matched_by_class`, `boundary_match_pct`, `boundary_median_time_offset_s` (vehicles entering at the network edge: recorded vs simulated, and the median gap between their recorded and simulated times); `internal_recorded_vehicles`, `internal_simulated_vehicles`, `internal_match_pct` (approaches fed by an upstream junction: their recorded rate over the simulated window against the vehicles Vissim delivered there); `vehicles_removed_lane_change` (removed by Vissim after waiting too long for a lane change); `approaches_with_standing_queues`, `discharge_to_saturation_flow_ratio` (Vissim's queue discharge / the width-based saturation flow, ≈1 = consistent) |
| `emissions` | Fuel and exhaust emissions of every vehicle in the model (Emissions, below) |

**Emissions** (`emissions` of every stage, junction, road, direction, `both_directions` and the network): fuel burned
and exhaust emitted by the traffic there, as rates per hour over the evaluated window.

| Key | Meaning |
| :--- | :--- |
| `fuel_l_h` | Petrol and diesel burned, litres per hour |
| `cng_kg_h` | CNG burned, kg per hour |
| `co2_kg_h` | Carbon dioxide, kg per hour |
| `co_g_h`, `hc_g_h`, `nox_g_h`, `pm_g_h` | Carbon monoxide, hydrocarbons, nitrogen oxides, particulate matter, grams per hour |
| `vehicle_km_h` | Distance driven by all vehicles there, vehicle-km per hour |
| `co2_g_per_veh_km` | CO2 per vehicle-km: lower = smoother traffic (`null` below 0.05 vehicle-km) |
| `idling_co2_pct` | Share of that CO2 emitted while vehicles stood still (waiting at red, queues) |

How it is calculated (`vehicle_emissions.py`; settings and sources in `vissim_config.json` → `emissions`):
1. Every vehicle, every simulated second (Vissim vehicle record): its speed and acceleration give its tractive power,
   and a power-based instantaneous fuel model (Akçelik / ARRB, the model of SIDRA INTERSECTION) gives the fuel, with
   idling fuel measured in Indian cities (two-wheeler 0.14, auto 0.24, car 0.6, bus 0.9, truck 0.69 l/h).
2. The engine efficiency of each class and fuel is calibrated so that the vehicle emits its Indian real-world CO2 per
   km on a standard drive cycle (India GHG Program 2015; buses: ARAI + 10 %), limited to what an engine can reach
   (petrol and CNG 0.34, as the SIDRA passenger car; diesel 0.40). Each run reports it in `vissim_kpis.json` →
   `emission_model`.
3. CO2 from the fuel: petrol 2.27193 kg/l, diesel 2.6444 kg/l, CNG 2.692 kg/kg (India GHG Program).
4. CO, HC, NOx, PM: the ARAI emission factors of the vehicle type (ARAI for CPCB / MoEF, 2008) per kg of CO2, so they
   grow with the fuel burned while idling and accelerating.
5. A simulated vehicle is the average vehicle of its class. The fuel mix is an **assumption** to replace with Nagpur's
   VAHAN registrations (`emissions.classes.<class>.fleet`): two-wheelers 97 % petrol, 3 % electric; autos 50 % CNG,
   30 % petrol, 20 % diesel; cars 62 % petrol, 30 % diesel, 5 % CNG, 3 % electric; buses 70 % diesel, 15 % CNG,
   15 % electric; trucks diesel. Electric vehicles count in the distance, with no fuel or exhaust.

These are estimates: fuel and CO2 within roughly ±20 %; CO, HC, NOx and PM rest on ARAI tests of vehicles up to BS-III
technology, so they overstate today's BS-IV / BS-VI fleet. They are best for comparing signal plans and scenarios,
which share the same assumptions.

`junction-performance` (5-minute data, Raja Rani Square), abbreviated: three of the four stages, the `network` block and
the `free_left` object of S1 left out (full message: [samples/junction_performance_queue.json](samples/junction_performance_queue.json)):

```text
{
  "type": "junction-performance", "status": "completed", "junction_id": "a68d9958-dc6e-43dd-9a27-c2d98bc27f3b",
  "simulation_id": "3e317a27-ef49-446b-a14a-8faf9f785cba", "junction": "Raja Rani Square",
  "request_id": "periodic_file_20261002_183813",
  "window": {"start": "2026-09-17T12:37:00+05:30", "end": "2026-09-17T12:42:24+05:30"},
  "timestamp": "2026-10-02T18:40:43+05:30", "pcu_window_s": 324.0,
  "demand_veh_h": 6170.5, "demand_pcu": 367.5, "throughput_veh_h": 5603.3, "throughput_pcu": 341.6,
  "avg_delay_s": 67.9, "los": "E", "stopped_delay_s": 55.6, "stops_per_vehicle": 1.25, "vc_ratio": 0.96,
  "flow_ratio_sum": 0.808, "avg_queue_length": 58.1, "avg_queue_length_m": 58.1, "max_queue_length_m": 160.6,
  "cycle_s": 100.0, "cycle_min_s": 99.0, "cycle_max_s": 101.0, "cycles": 3, "cycle_failures": 6,
  "vehicles_unable_to_enter": 0, "free_left_veh_h": 1000.7,
  "emissions": {"fuel_l_h": 139.02, "cng_kg_h": 4.42, "co2_kg_h": 343.8, "co_g_h": 3047.7, "hc_g_h": 904.7, "nox_g_h": 1526.5, "pm_g_h": 96.04, "vehicle_km_h": 2408.7, "co2_g_per_veh_km": 142.7, "idling_co2_pct": 19.6},
  "stages": [
    {"stage": "S1", "approach": "West", "road": "Temple Road", "lanes": 2, "approach_width_m": 6.1,
     "demand_veh_h": 1856.7, "demand_pcu": 104.7, "recorded_veh_h": 2012.1, "arrival_match_pct": 92.3,
     "arrivals_veh_h": 1645.5, "vehicles_arrived": 148, "throughput_veh_h": 1389.7, "throughput_pcu": 78.8,
     "vehicles_discharged": 125, "vehicle_mix": {"two_wheeler": 110, "car": 51, "auto": 0, "bus": 1, "truck": 5},
     "green_s": 17.7, "effective_green_s": 17.7, "amber_s": 3.0, "cycle_s": 100.0, "green_ratio": 0.177,
     "avg_stage_duration_s": 21.7, "recorded_stage_duration_s": 22.0, "stage_count": 3, "saturation_flow_pcu_h": 3843,
     "simulated_saturation_flow_pcu_h": 4364.0, "capacity_pcu": 61.1, "vc_ratio": 1.44,
     "green_utilization_pct": 100.0, "green_capacity_used_pct": 116.3, "avg_delay_s": 103.7, "los": "F",
     "stopped_delay_s": 87.8, "stops_per_vehicle": 1.82, "delay_vehicles_measured": 136, "avg_queue_length": 96.8,
     "avg_queue_length_m": 96.8, "max_queue_length_m": 160.6, "avg_queued_vehicles": 37.3,
     "queued_beyond_model_edge_max": 0, "queued_beyond_model_edge_avg": 0.0, "cycles": 3, "cycle_failures": 3,
     "cycle_failure_pct": 100.0, "vehicles_unable_to_enter": 0, "arrivals_on_green_pct": 15.8, "platoon_ratio": 0.9,
     "arrival_type": 3, "delay_is_lower_bound": false, "stops_is_lower_bound": false,
     "cycle_failures_is_lower_bound": false, "queue_includes_beyond_edge": false,
     "emissions": {"fuel_l_h": 51.57, "cng_kg_h": 1.81, "co2_kg_h": 129.1, "co_g_h": 1357.4, "hc_g_h": 403.5, "nox_g_h": 772.7, "pm_g_h": 52.95, "vehicle_km_h": 1086.6, "co2_g_per_veh_km": 118.8, "idling_co2_pct": 20.0},
     "free_left": {"to_stage": "S3", "to_road": "East High Court Road", "flow_veh_h": 233.5, "avg_delay_s": 83.9, "…": "…"}, "notes": []},
    "… S2, S3, S4"
  ],
  "network": {"vehicles_completed": 1331, "avg_delay_s": 89.1, "junction_avg_delay_s": 79.6, "junction_los": "E", "\u2026": "\u2026"},
  "warnings": []
}
```

One road of a `corridor-performance` message (Mohd Rafi Square → Ladies Club Square, southbound; full message:
[samples/corridor_performance_queue.json](samples/corridor_performance_queue.json)):

```json
{"from_junction_id": "204d02f4-64da-4602-9846-3d5709852aa5", "from_junction": "Mohd Rafi Square",
 "to_junction_id": "fc687dac-0063-44eb-8c64-075f5fb6407c", "to_junction": "Ladies Club Square",
 "road": "West High Court Road (North)", "length_m": 498.0, "from_stage": "S1", "to_stage": "S2", "vehicles": 46,
 "travel_time_s": 69.9, "free_flow_travel_time_s": 44.1, "travel_time_p95_s": 123.1, "travel_time_index": 1.58,
 "buffer_index": 0.76, "planning_time_index": 2.79, "speed_pct_of_free_flow": 63.1, "avg_speed_kmh": 26.0,
 "avg_delay_s": 25.8, "stopped_delay_s": 18.5, "stops_per_vehicle": 0.57, "los": "C",
 "arrivals_on_green_pct": 61.9, "platoon_ratio": 2.4, "arrival_type": 6, "green_band_s": 20.0,
 "signal_band_efficiency_pct": 95.2, "queue_storage_m": 475.4, "avg_queue_length_m": 26.2,
 "max_queue_length_m": 103.6, "max_queue_to_storage_ratio": 0.22, "avg_queue_to_storage_ratio": 0.06,
 "time_queue_over_80pct_storage_pct": 0.0,
 "progression": {"progression_speed_kmh": 41.3, "progression_time_s": 44.1, "ideal_offset_s": 44.1, "actual_offset_s": 43.7, "offset_error_s": 1.0, "green_band_pct_of_cycle": 21.7, "cycles": 3},
 "emissions": {"fuel_l_h": 44.01, "cng_kg_h": 1.66, "co2_kg_h": 112.9, "co_g_h": 707.8, "hc_g_h": 163.9, "nox_g_h": 558.6, "pm_g_h": 58.15, "vehicle_km_h": 729.8, "co2_g_per_veh_km": 154.8, "idling_co2_pct": 5.5},
 "notes": []}
```

`scenario-simulation` carries the same `network` and junction blocks for the run, and its `corridors[]` in a short
format with only these keys ([samples/simulation_scenario_response.json](samples/simulation_scenario_response.json)):

| Block | Keys |
| :--- | :--- |
| `both_directions` | `los`, `vehicles`, `travel_time_s`, `avg_delay_s`, `avg_speed_kmh`, `stops_per_vehicle`, `green_band_s`, `green_wave_efficiency_pct`, `vehicle_mix`, `emissions`, `corridor_pcu`, `capacity_pcu` (the corridor road's capacity, `combined_capacity_pcu` elsewhere), `corridor_pcu_h`, `capacity_pcu_h` (the same per hour), `vc_ratio` (v/c of the LOS rule), `road_vc_ratio` (`corridor_pcu` / `capacity_pcu`) |
| `directions[]` | `direction` and the same keys, plus `roads[]` |
| `emissions` | `co_g_h`, `nox_g_h`, `pm_g_h`, `co2_kg_h`, `fuel_l_h`, `idling_co2_pct` |
| `roads[]` | `road`, `from_junction`, `to_junction`, `from_stage`, `to_stage`, `length_m`, `los`, `avg_delay_s`, `avg_speed_kmh`, `avg_queue_length_m`, `max_queue_length_m`, `progression` (`ideal_offset_s`, `actual_offset_s`, `offset_error_s`) |

The meaning of each key is as in the corridor tables above; a scaled scenario's values are already scaled. The full
corridor block (`flow_series`, `simulated_vehicles`, travel time percentiles, ...) stays in `corridor-performance` and
direct requests.

`forecast-simulation`: one message per corridor of `vissim_config.json` for every forecast slot (3 per slot), with
the corridor's ATCS `corridor_id`, its corridor blocks (`both_directions`, `directions[]`) and, in `junctions[]`, the
full forecast of each of its junctions (a junction of two corridors is in both messages). A corridor whose junctions
did not all send the slot gets `status: "failed"`, an `error` naming the junctions missing and the forecast of the
junctions that did send it ([samples/forecast-response.json](samples/forecast-response.json)).

`forecast-response`: the answer to a backend `forecast-request` on the `forecast-request` queue
(`RABBITMQ_FORECAST_REQUEST_QUEUE`):

```json
{"type": "forecast-request", "forecast_id": "...", "request_id": "...", "corridor_id": "<ATCS corridor id>",
 "corridor": "...", "horizon": "30m", "interval": "5", "timestamp": "2026-10-12T16:30:00.000+05:30",
 "reply_queue": "forecast-response"}
```

The worker keeps the latest `simulation-forecast` message of every junction (`vissim_models/_queue/_forecast`).
For each junction of the corridor, it simulates the slot that holds `timestamp + horizon` (16:30 + 30m gives the
17:00-17:05 slot). `horizon` can be given as `30m` or `2h`, or as a bare number of minutes. The answer is one message
with the same fields as a `forecast-simulation` corridor message, except that `type` is `"forecast-response"`.
It also echoes `forecast_id`, `request_id`, `corridor_id` and `corridor`. It is published to `reply_queue` when the
request gives one, else to `forecast-response`.

The result of every forecast run is kept per corridor and slot (`vissim_models/_queue/_forecast_results`). This
covers the feed's run every 5 minutes and each forecast-request's own run. A request for a slot that is already
kept is answered at once from that result, in well under a second. That reply has the extra field `simulated_at`,
which says when the slot was simulated. Kept results are deleted 1 hour after their slot ends
(`queue_worker.forecast_results_keep_h`). A request for a slot that has not been simulated yet starts a Vissim run,
which takes about a minute. The response is `status: "failed"` with an `error` when:
* the corridor is unknown;
* a junction has sent no forecast yet;
* the latest forecast does not reach the requested time.

### The 3D replay (`vissim_simulation_viewer`, kept 24 hours)

The replay page is not in the results: every completed run (5-minute, scenario, forecast) publishes it once to
`vissim_simulation_viewer`, before its results, and RabbitMQ deletes it if nobody has taken it within
`queue_worker.viewer.keep_hours` (24 h). `request_id` is the one of the run's results (a scenario: its `scenario_id`).
`corridors` lists every corridor in the replay with its ATCS id; `corridor_id` is the corridor the run is for: a
scenario's `corridor_id` (as in its `scenario-simulation` response), else the run's only corridor, `null` when the
replay covers several corridors (a 5-minute run of the whole network) or none. `scenario_id` is a scenario's `scenario_id`, the same as in its `scenario-simulation`
response (`null` for other runs). `run_id` is the ATCS `run_id` of the
request, the same as in the run's results (a request without one: the run folder); `vissim_run` is the run folder on the
Vissim PC. `simulation_id` is the request's `simulation_id` (else the one all its junctions share, else `null`: an
ATCS scenario sends none); `simulation_ids` maps each junction to the `simulation_id` of its input data (5-minute and
forecast runs):

```json
{
  "type": "vissim-simulation-viewer",
  "mode": "scenario",
  "request_id": "SCN-2026-0930-01",
  "scenario_id": "SCN-2026-0930-01",
  "run_id": "fa183223-c74c-41ea-8a03-523759531873",
  "vissim_run": "scenario_ladies_gpo_20260930_183128",
  "simulation_id": null,
  "simulation_ids": {},
  "corridor_id": "e2239407-5868-4973-9427-a00019902875",
  "corridors": [{"corridor_id": "e2239407-5868-4973-9427-a00019902875", "corridor": "Palm Road: Ladies Club Square - GPO Square"}],
  "created_at": "2026-09-30T18:32:15+05:30",
  "expires_at": "2026-09-30T20:32:15+05:30",
  "files": [
    {"name": "network_editor.html", "role": "visualization", "content_type": "text/html; charset=utf-8", "encoding": "gzip+base64", "size_bytes": 1712765, "sha256": "b03d6dd3…", "data": "H4sI…"}
  ]
}
```

The run report is not sent (`queue_worker.send_report_html: false`, it stays on the Vissim PC in the run's
`results/report.html`); with `true` a second file `{"name": "report.html", "role": "report", ...}` is added and the
page embeds the report too.

A file is `base64`-decoded, then `gunzip`ped; `sha256` checks it (Python: `gzip.decompress(base64.b64decode(data))`,
Node: `zlib.gunzipSync(Buffer.from(data, "base64"))`). Delete the saved page at `expires_at`.
`viewer.delivery: "none"` sends no page.

### Showing the visualization in the ATCS UI

`network_editor.html` is **self-contained**: the Vissim replay (vehicles, signals, free-left slips), every result list,
the report and the JSON are inside, and the buttons that need Vissim are removed. No Vissim is needed to view it.
* Serve the saved file and embed it: `<iframe src="http://<receiver-host>:8780/REQ-0001/network_editor.html">`, or
* from the HTML string: `iframe.src = URL.createObjectURL(new Blob([html], {type: "text/html"}))`
  (`<iframe srcdoc>` works too: the page re-opens itself from a Blob URL).
* The viewing browser needs internet access for the map library and tiles (unpkg.com, tiles.openfreemap.org,
  basemaps.cartocdn.com). Without it the page shows all result lists and says the map could not be loaded.

Delivery is at-least-once: if the connection drops during a run, the request is redelivered and answered from its
stored response (`vissim_models/_queue/<request_id>/`), without a second Vissim run. Vissim runs one model at a
time; run folders are `5min_...`, `scenario_...`, `forecast_...` and `rmq_...` in `vissim_models/`. A junction that
sent no data for a 5-minute batch is named in `warnings`. Each consumer of a queue gets different messages: give
every system that needs all results its own queue (or `reply_to`).
