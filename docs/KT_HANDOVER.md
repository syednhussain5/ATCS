# Nagpur ATCS – PTV Vissim Simulation: Knowledge-Transfer Handover

Prepared 25 Nov 2026 for the new owner of the project. Project folder: `ATCS_SIMULATION - VISSIM`. Git repository:
`https://github.com/syednhussain5/ATCS.git` (branch `main`).

**How to read the source tags.** Every statement carries one tag:

* **[V] VERIFIED**: checked in the files or by running a command while writing this document (25 Nov 2026).
* **[H] FROM HISTORY**: from earlier working sessions or from output pasted from the Nagpur PC; not re-checked now.
* **[U] UNSURE**: believed but not confirmed. Section 18 lists every one of these and the questions to settle.

No passwords, tokens or keys appear in this document. Where a secret is needed, its name and storage place are given.

---

## 1. Project in one page

**What it is.** Nagpur's Adaptive Traffic Control System (ATCS) runs the signals at five junctions in central Nagpur and
records every vehicle that its cameras see. This project takes that recorded data and replays it in **PTV Vissim**, a
traffic simulation program that moves every vehicle individually. From the simulation it calculates what the cameras
cannot measure directly: delay per vehicle, queue lengths, stops, capacity and v/c (how full each road is), Level of
Service grades, corridor travel times, green-wave quality, fuel use and emissions. [V]

**Who uses the results.** The ATCS team (backend and dashboard developers, a separate team) stores our result messages
and shows them on the ATCS web dashboard (`atcs.itms.katomaran.co.in`): Monitoring, Analytics → Performance, Reports,
and the Simulation pages (what-if scenarios and Live Prediction). [V] (pages checked 24–25 Nov)

**What problem it solves.** The ATCS knows counts and signal times but not the consequences. The simulation turns them
into performance measures every 5 minutes, predicts the next 2 hours from the ATCS traffic forecasts, and lets
engineers test other signal plans ("scenarios") on recorded traffic before using them on the street. [V]

**How it runs.** One Python program, `vissim_queue_worker.py`, runs non-stop on a Windows PC with Vissim (the "Nagpur
PC"). It reads input messages from a RabbitMQ message broker, runs Vissim, and publishes the results back to RabbitMQ.
[V]

**Current status (25 Nov 2026): working.**
* The 5-minute feed, forecasts and scenarios are processed in production. The newest worker version (fingerprint
  `bcf8a24c24a1`) was deployed on 25 Nov at 12:34 IST. [H]
* **Last real run checked:** batch `periodic_20261125_123510_ad7990` (data 12:30–12:35 IST, 25 Nov 2026). Its results
  were seen stored in the ATCS backend through the dashboard's API. [V] (checked via the API on 25 Nov) [H] (worker output)
* **Partly working:**
  - Some periods arrive with fewer than five junctions (input side).
  - Forecast counts from the ATCS are 1.3–2× the recorded counts.
  - The dashboard shows some of our values with wrong units or periods (a frontend issue; section 13). [H]
* **Licence:** it runs on the free PTV Vissim **Student** licence, which limits each run to 600 s and a 1 km network.
  A full licence is advisable for production (section 12). [V]
* **Code state:** almost all work since 27 Oct 2026 is **not committed to git** (section 13). [V]

---

## 2. The big picture

![End-to-end data flow](kt_assets/kt_pipeline.png)

In words:

1. **Junctions:** the controllers and cameras at five junctions record signal timing and every vehicle (class and time
   it entered the camera zone). [V]
2. **ATCS backend:** every 5 minutes, for each junction, it publishes a `simulation-data` message on RabbitMQ.
   - Often the message holds only a link; the data file itself is on the ATCS file store (MinIO, `10.11.50.111:9000`).
   - It also publishes traffic forecasts, scenario requests and forecast requests. [V]
3. **RabbitMQ broker** (`10.11.50.111:5672`): carries all messages, both ways. [V]
4. **Vissim worker** (Windows PC):
   - collects the five junctions of each period and downloads their data;
   - builds a Vissim model, runs Vissim, calculates the measures;
   - publishes one result per junction and one per corridor, plus a 3D replay page of the run. [V]
5. **ATCS backend and dashboard:** read the result queues, store the results and show them. [V]
6. **Result receiver** (Docker on the Linux host `10.11.50.113`, port 8780): stores the 3D replay pages for 24 hours,
   for embedding in the dashboard. [V] (docs) [U] (still running)

### 2.1 The five junctions

| Code | Junction | Approaches (stage → side traffic comes from, road) | Notes |
|---|---|---|---|
| J1 | Raja Rani Square | S1 East (Temple Road East), S2 North (East High Court Road, from GPO), S3 West (Temple Road, from Ahinsa), S4 South (EHC Road South) | 4 free-left slips; ids `a68d9958…` [V] |
| J2 | Mohd Rafi Square | S1 South (West High Court Road, from Ladies), S2 East (Sadar Bazar Link), S3 North (WHC Road North Ext.), S4 West (Seminary Hills Road) | no free lefts; the Sadar link to Raja Rani (1440 m) is outside the model; id `204d02f4…` [V] |
| J3 | Ladies Club Square | S1 West (Law College Link), S2 South (WHC Road, from Ahinsa), S3 East (Palm Road, from GPO), S4 North (WHC Road, from Mohd Rafi) | ids `fc687dac…` (controller) / `50a24db2…` (junction) [V] |
| J4 | Ahinsa Chowk | S1 South (WHC Road South), S2 East (Temple Road, from Raja Rani), S3 North (WHC Road, from Ladies), S4 West (North Bazar Road, 1 lane) | free left on all four stages; id `226b07b1…` [V] |
| J5 | GPO Square | S1 East (Palm Road East), S2 North (GPO North Road), S3 West (Palm Road, from Ladies), S4 South (East High Court Road, from Raja Rani) | ids `0346232c…` / `4067624e…` [V] |

Stage numbers are per junction: "S2" is a different road at each junction. [V]

### 2.2 The three corridors

| Config id | ATCS corridor id | Name | Junctions | Directions |
|---|---|---|---|---|
| `ladies_gpo` | `e2239407-5868-4973-9427-a00019902875` | Palm Road (Ladies to GPO) | Ladies Club – GPO (444 m) | eastbound / westbound |
| `raja_rani_gpo` | `4e2b50ab-51f5-4a5c-be35-b32816d52cf1` | East High Court Road (GPO to Rajarani) | Raja Rani – GPO (460 m) | northbound / southbound |
| `ahinsa_mohd_rafi` | `847e19e5-9202-4786-b599-535e634c47e7` | West High Court Road (Mohd Rafi to Ahinsa) | Ahinsa – Ladies Club – Mohd Rafi (419 m + 498 m) | northbound / southbound |

[V] (`vissim_config.json`, `junction_info.json`, `docs/CORRIDOR_PCU_HANDOFF.md`)

---

## 3. All machines and services

| Machine / service | Address | What runs there | How to reach it | Where its files are | Must stay running | Owner |
|---|---|---|---|---|---|---|
| **Vissim Windows PC** ("Nagpur PC") | `10.11.50.115` [V] (docs/ATCS_HANDOVER.md) [U] (that the RustDesk PC is this IP) | the worker, PTV Vissim 2026 Student, Python 3 | RustDesk remote desktop (credentials held by the leaving owner / IT; not written here) [H] | `C:\Users\Pc\Desktop\ATCS_SIMULATION - VISSIM` (log in `vissim_models\_queue\worker.log`) [H] | the worker's minimized window, a logged-in Windows session, Vissim licence | this project [U] (formal owner of the hardware) |
| **RabbitMQ broker** | `10.11.50.111:5672`, vhost `/`, user `atcs` | message broker for all inputs and results | AMQP; password in `.env` (`RABBITMQ_PASS`), from the broker administrator | on the server (not in this project) | yes, always | ATCS / server team [U] |
| **File store (MinIO)** | `http://10.11.50.111:9000`, bucket `atcs-simulation` | the ATCS traffic data files the worker downloads | HTTP (no login used by the worker) [V] | on the server | yes | ATCS team [U] |
| **Result receiver** (Linux, Docker) | `10.11.50.113:8780` | `tools/vissim_result_receiver.py` in Docker: stores and serves the 3D replay pages | browser / SSH [U] | Docker volume `vissim_results`; `tools/.env` on that host | for the replay pages only | this project [H] [U] (still running) |
| **ATCS dashboard + API** | `https://atcs.itms.katomaran.co.in`, API `https://atcs-api.itms.katomaran.co.in` | the users' web application | browser with an ATCS account | ATCS servers | (not ours) | ATCS team [V] (used 24–25 Nov) |
| **Development laptop** | — | a full copy of the project, PTV Vissim Student, Python 3.10, SUMO, Docker Desktop | local | `C:\Users\Syed Noorul Hussain\OneDrive\Desktop\ATCS_SIMULATION - VISSIM` (in OneDrive) | no | leaving owner's laptop: **copy what you need before it is returned** [V] |
| **GitHub** | `github.com/syednhussain5/ATCS` | source code (last commit 27 Oct 2026) | GitHub account of the leaving owner | — | — | **personal account: transfer it** [V] (remote URL) [U] (visibility, access list) |

The laptop cannot reach `10.11.50.x` from outside the office network (tested 25 Nov: broker, file store and receiver
timed out). [V] The Nagpur PC's Windows clock is set to a Pacific time zone; the worker itself uses IST. [H]


## 4. The inputs

Everything the worker simulates arrives as a JSON message on a RabbitMQ queue. RabbitMQ is a message broker: one
program puts a message on a named queue, another takes it off. Each message is taken by exactly one reader, so the
Vissim worker must be the only program reading its input queues. [V] (`rabbitmq_config.json`, `docs/ATCS_HANDOVER.md`)

### 4.1 The five input feeds at a glance

| Feed (name in the code) | Input queue | Message `type` | Who sends it | How often | What the worker does |
|---|---|---|---|---|---|
| `periodic` (5-minute data) | `simulation_data` | `simulation-data` | ATCS backend (the "input team") | one message per junction every 5 minutes, i.e. 5 messages per period | Collects the 5 junctions of the same 5-minute period, simulates them together, sends one result per junction and one per corridor [V] |
| `scenario` | `simulation_scenario` | `simulation-scenario` | ATCS backend, when a user runs a "what-if" on the Simulation page | on demand | Simulates the junctions of one corridor with the scenario's signal plan, sends one result [V] |
| `forecast` | `simulation-forecast` | `simulation-forecast` | ATCS forecasting service | per junction; on 24 Nov there were 40 forecast batches between 00:00 and 14:45 (roughly one every 20 minutes) [H] | Collects the junctions of the same forecast slot, simulates the slot about 2 hours ahead, sends one result per corridor [V] |
| `forecast_request` | `forecast-request` | `forecast-request` | ATCS backend | on demand | Answers "what will corridor X look like at time T" from the latest forecast kept for each junction [V] |
| `request` (direct) | `vissim_simulation_request` | `vissim-simulation-request` | test tools only (`tools/vissim_request_publisher.py`) | on demand | One run exactly as requested, full result format [V] |

Which feeds are switched on, and which demand mode each uses, is set in `vissim_config.json` → `queue_worker.feeds`
and `demand_mode_by_feed` (all five are on). [V]

### 4.2 `simulation-data` (5-minute data), field by field

This is the main feed. Example: `gpo.json` in the project root is one real message (GPO Square, 17 Sep 2026). [V]

| Field | Example | Meaning | What the worker does with it |
|---|---|---|---|
| `type` | `"simulation-data"` | message kind | used to recognise the format [V] |
| `simulation_id`, `simulation_no` | uuid, `1` | ATCS ids of this data window | echoed back in results (`simulation_id`) [V] |
| `junction`, `junction_id` | `"GPO Square"`, `"0346232c-…"` | junction name and ATCS id (in this feed the id is the **controller** id) | matched to `junction_info.json` by name; if the name is unknown or misspelt, by the first 8 characters of the id (`atcs_junction_ids` in `vissim_config.json`) [V] |
| `slot_id` | `"2026-11-24 13:55:00"` | the 5-minute period label | not required; the period is computed from `window_end` [H] |
| `window_start`, `window_end` | epoch milliseconds | start and end of the recorded window (about 300–330 s) | sets the simulated time window; batches are grouped by `window_end` rounded to 300 s [V] |
| `window_sec`, `cycles`, `vehicles` | `318.6`, `4`, `492` | length, number of signal cycles, number of vehicles | `vehicles` is cross-checked against the records; a mismatch gives a warning [V] |
| `stage_timing` | `{"1": {"S3": {"start_time": ms, "end_time": ms}, …}, …}` | for each signal cycle, for each stage, when it started and ended. A stage's time **includes its 3 s amber** | replayed exactly in Vissim (section 5.4) [V] |
| `vehicle_count` | `{"S1": {"15": {"zone_entry_time": ms, "class": "car"}, …}, …}` | one record per vehicle per approach: the time it entered the camera's detection zone (about 60 m before the stop line) and its class | each vehicle is injected into Vissim so that it reaches the detection zone at its recorded time (section 5.5) [V] |

Vehicle classes used: `two_wheeler`, `car`, `auto` (auto-rickshaw), `bus`, `truck`. [V] (`pcu_factors` in
`vissim_config.json`)

**On the Nagpur deployment, the message often holds only a link to the data**, not the data itself: `url` or
`payload_url` (a MinIO file-store address such as
`http://10.11.50.111:9000/atcs-simulation/<junction>/<date>/sim_0168_135500.json`), or `payload_path` /
`local_path` (`/data/simulation/...`, a path on the ATCS server). The worker downloads the file. A `payload_path`
is turned into a download address with `queue_worker.payload_path_urls`
(`/data/simulation/` → `http://10.11.50.111:9000/atcs-simulation/`). [V] (`load_payload`, `payload_path_url` in
`vissim_queue_worker.py`; config) The downloaded data is saved as
`vissim_models/_queue/<batch>/traffic_<junction>.json`. [H]

Checks the worker runs on every 5-minute payload (each gives a warning in the result, not a failure) [V]:
* **Detector logs on discharge:** if ≥ 95 % of an approach's vehicles enter the zone while their own stage is green,
  the camera is logging vehicles as they leave, not as they arrive. Counts are still right; simulated delays and
  queues come out too low.
* **Placeholder data:** every approach has exactly the same non-zero count (seen in historic-replay scenarios).
* **Count mismatch:** `vehicles` differs from the number of vehicle records.
* **Recordings far apart:** the junctions' windows start minutes apart.

### 4.3 `simulation-scenario`, field by field

A scenario is a "what-if": the recorded traffic of a past period, replayed with a different signal plan or speed.
Example: `vissim_scenarios/rabbitmq_style_request.json`. [V]

| Field | Meaning | Use |
|---|---|---|
| `scenario_id`, `run_id` | ATCS ids of the scenario and of this run | echoed back; `scenario_id` is the request id [V] |
| `scenario_name` | label | not used in the calculation [V] |
| `corridor_id` | ATCS corridor id | chooses the junctions (via `atcs_corridor_ids` in `vissim_config.json`) [V] |
| `from_time`, `to_time` | period asked for (e.g. 17:00–18:00) | the Student licence simulates only the first ~440 s of it; counts are then scaled up to the whole period (section 5.10) [V] |
| `demand_source` | e.g. `"historical"` | informational [U] |
| `common_cycle_time_s` | one cycle length for every junction | switches the signals to "plan" mode (fixed-time) [V] |
| `junction_strategies[]` | per junction: `offset_s` (and stage durations) | offsets of the plan [V] |
| `target_speed_kmh` | free-flow speed for the whole run (default 40 km/h) | the desired speed of every vehicle [V] |
| `junctions[]` | per junction: the 5-minute-style payload (embedded or `payload_url`), and optionally `offset_s`, `cycle_time_s`, `target_speed_kmh` | the traffic and per-junction settings [V] |

A scenario that names a corridor but sends only some of its junctions is simulated with what was sent, with a
warning. [V]

### 4.4 `simulation-forecast`, field by field

Counts only (no individual vehicles), per approach and class, for the coming 5-minute "slots" about 2 hours ahead,
plus the junction's latest recorded signal timing. [V] (worker code, `docs/CORRIDOR_PCU_HANDOFF.md` §3.2)

| Field | Meaning | Use |
|---|---|---|
| `junction`, `junction_id` | junction | matched as in 4.2 [V] |
| `forecast.slots[]` | the coming 5-minute slots (24 slots = 2 h) | the worker simulates **one** slot: `queue_worker.forecast_slot` = `-1`, the last (farthest ahead) [V] |
| `slots[].slot_id`, `slot_start`, `slot_end` | slot label and times (epoch ms) | groups the junctions of the same slot into one run [V] |
| `slots[].available` | whether the slot has counts | slots without counts are skipped with a warning [V] |
| `slots[].vehicle_count` | per approach: `{"motorcycle": 96, "car": 43, "truck": 2, "bus": 1, "emergency_vehicle": 0, "total": 142}` | converted to hourly flows. Class mapping: motorcycle/scooter → two_wheeler; car, emergency_vehicle, ambulance → car; auto/three_wheeler → auto; truck/lcv/hcv → truck. `total` is ignored [V] |
| `stage.stage_timing` | the signal timing recorded when the message was sent | only a fallback: the worker uses the timing recorded at the slot's time of day on an earlier day (section 5.4) [V] |
| `forecast.vehicle_count` (beside the list) | total over all slots | **not used** [V] |

### 4.5 `forecast-request`

`{"corridor_id": "<ATCS corridor id>", "timestamp": "<ISO time>", "horizon": "30m" | "2h" | minutes,
"interval": 5}` → the worker takes, for each junction of that corridor, the slot of the latest kept forecast that
contains timestamp + horizon, simulates it and answers on `forecast-response` (or the message's `reply_queue`). If a
junction has never sent a forecast, the request fails with "no simulation-forecast received yet from …". [V]
(`forecast_request_target`, `forecast_request_inputs`)

### 4.6 Direct request (`vissim-simulation-request`, tests only)

```json
{"type": "vissim-simulation-request", "request_id": "REQ-0001",
 "network": "ladies_gpo" | "all" | "<ATCS corridor id>" | ["Ladies Club Square", "GPO Square"],
 "junctions": [ <simulation-data payload> | {"junction": "GPO Square", "payload_url": "http://..."} ],
 "junction_info": { ... optional ... }, "options": {"demand_mode": "continuous" | "exact"},
 "scenario": { ... optional, same as a scenario file ... }}
```
Answered with the full (long) result format on `vissim_simulation_response`. [V] (worker docstring)

### 4.7 The junction survey file `junction_info.json`

The fixed description of the five junctions, written by the project from a site survey and the ATCS map. It is the
geometry source of truth: OpenStreetMap does not have lane widths for these roads. [V] (file, guide §2a)

* `junctions.<name>`: `junction_name`, `junction_code` (J1–J5), `latitude`, `longitude`, and `stages.S1..S4`. Each
  stage is one approach: `stage_name`, `approach_direction` (the side traffic comes **from**), `road_name`,
  `destination_junction`, `curb_to_curb_width_m`, `inbound_lanes`, `stopline_flare_width_m`, `has_median`,
  `free_left` (+ `free_left_to_stage`, `free_left_type`, `free_left_path` = the real slip-road shape as
  [lat, lon] points), `pedestrian_crossing`. [V]
* `connections[]` (11 entries): the roads between junctions: `from`, `to`, `from_stage`, `to_stage` (the approach of
  the downstream junction where traffic on that road is counted), `road_name`, `distance_m`, `width_m`,
  `speed_limit_kmh`, `free_flow_sec`. [V]
* `junction_info_enriched.json` is the same file after automatic OpenStreetMap checks (real arm directions, slip lanes,
  road class) by `osm_junction_enrichment.py`; it is regenerated, do not hand-edit it. [V] (guide §2a)

Junction codes: Raja Rani Square J1, Mohd Rafi Square J2, Ladies Club Square J3, Ahinsa Chowk J4, GPO Square J5. [V]

### 4.8 OpenStreetMap data (`osm_cache/`)

Road centrelines, junction surroundings and map tiles downloaded once from OpenStreetMap and cached:
`network_roads.json` (road shapes used to draw curved roads), one file per junction, `pedestrian_features.json`, and
`tiles/` (map images for the 3D viewer). The worker does **not** need internet access in normal operation; the cache
is enough. `--refresh` on the scenario runner re-downloads. [V] (folder listing, guide §2a) [U] whether every map tile
the viewer needs is cached; the guide says the viewing browser needs internet access for map tiles.

### 4.9 Sample input files in the project root

| File | Junction | What |
|---|---|---|
| `rafi.json` | Mohd Rafi Square | one real 5-minute `simulation-data` message (17 Sep 2026) [V for format; date H] |
| `lcs.json` | Ladies Club Square | same [V] |
| `rajrani.json` | Raja Rani Square | same [V] |
| `gpo.json` | GPO Square | same (window 17 Sep 2026, 492 vehicles, 4 cycles) [V] |
| `ahinsa.json` | Ahinsa Chowk | same [V] |

They are used for tests and manual runs (`vissim_scenario_runner.py all` uses them by default; `vissim_queue_worker.py
--feed periodic gpo.json lcs.json rafi.json rajrani.json ahinsa.json` simulates them as one 5-minute batch without
RabbitMQ). The production worker never falls back to them: a missing junction is left out with a warning. [V]


## 5. How the pipeline works, step by step

Short version: **message arrives → wait for all junctions of the same period → download each junction's data → build
a Vissim road model → run Vissim for 600 s → read Vissim's output files → calculate the traffic measures → publish
one result message per junction and per corridor, plus the 3D replay page.** One run at a time; a 5-junction run
takes about 1–2 minutes. [V] (code) [H] (timing)

### 5.1 Message collection and batching

* The 5-minute data arrives **one junction at a time**. The worker groups messages by their 5-minute period
  (`window_end` rounded to 300 s; if missing, the arrival time). [V] (`Collector`, `data_period` in
  `vissim_queue_worker.py`; `queue_worker.period_s`)
* A batch is closed and simulated when (a) every junction of `collect_network` ("all" = the five junctions) has sent
  its data, or (b) data of a later period arrives, or (c) `collect_wait_s` has passed since its first message
  (300 s for 5-minute data, 120 s for forecasts). Junctions that did not arrive are named in the result's
  `warnings`. [V] (config `_collect_comment`)
* **Nothing is lost on a restart or a broker outage.** 5-minute and forecast messages are acknowledged to RabbitMQ
  as soon as they are written to disk in `vissim_models/_queue/_collect`; closed batches wait in `_queue/_pending`;
  results wait in `_queue/_outbox` until the broker accepts them. Scenarios and direct requests are acknowledged
  only after their result is published; if the connection drops mid-run they are redelivered and answered from the
  stored response. [V] (guide §8, `Worker.flush_outbox`, `Job.stored_response`)
* **Only the newest 5-minute batch is simulated** when several are waiting (a run took longer than 5 minutes, or a
  backlog after downtime). Each older batch gets one `failed` junction-performance message per junction with
  `error.stage = "skipped"`. Set `queue_worker.periodic_latest_only: false` to simulate every batch in order. [V]
* Data of a period that has already been simulated is logged as "arrived after its period had been simulated - left
  out". [V] (log text in code)
* Messages that cannot be used are kept (last 100 per feed) in `_queue/_skipped/<feed>` with the reason. [V]

Work folders under `vissim_models/_queue/` [V] (folder listing + code):

| Folder | Holds |
|---|---|
| `_collect/` | messages received, waiting for the rest of their batch |
| `_pending/` | closed batches waiting for Vissim (`_pending/bad` = unreadable ones) |
| `_outbox/` | results the broker has not accepted yet |
| `_skipped/<feed>/` | unusable messages with the reason |
| `_signal_timing/` | the signal timing of every 5-minute payload, per junction and time of day (used by forecasts, kept 8 days) |
| `_forecast/` | the latest `simulation-forecast` of each junction (used by `forecast-request`) |
| `_forecast_results/` | completed forecast results per corridor and slot |
| `<request id>/` | one folder per batch/request: `request.json`, downloaded `traffic_<junction>.json`, `runner.log`, `response.json` |
| `worker.log` (+ `.1`…`.5`) | the worker's log, rolled over at 20 MB |

### 5.2 Matching junctions and corridors (ids and names)

* A junction is matched to `junction_info.json` **by name** (case and spaces ignored). If the name does not match (the
  ATCS sometimes sends "Ladies Club Sqaure", "Raja Rani Sqaure"), it is matched **by the first 8 characters of its
  ATCS id**, using `atcs_junction_ids` in `vissim_config.json`. The result then carries the warning "junction 'X' taken
  as Y (by its ATCS junction id)". [V] (`canonical_junction`)
* Each junction has **two ATCS ids**: the junction id and the signal controller id (for example Ladies Club Square
  `50a24db2…` / `fc687dac…`, GPO Square `4067624e…` / `0346232c…`). The 5-minute data sends the controller id as
  `junction_id`; scenarios send both. Both prefixes are in the map. Results repeat the ids of their input. [V] (config,
  `docs/ATCS_HANDOVER.md`)
* A corridor is named by the config id (`ladies_gpo`, `raja_rani_gpo`, `ahinsa_mohd_rafi`), by its ATCS corridor id
  (`atcs_corridor_ids`), by `all`, or by a list of junction names. [V] (`resolve_network`)

### 5.3 Downloading the traffic data

If a message carries a link instead of the data (section 4.2), the worker downloads it over HTTP with a 30 s timeout.
A failure is reported as `<junction>: could not fetch the traffic data from <url>: <reason>` (for example "HTTP
Error 404: Not Found"). In a 5-minute batch that junction is left out of the run and gets a `failed`
junction-performance message; the other junctions are still simulated. [V] (`fetch_payload`, `load_payload`)

### 5.4 Building the road model (`vissim_model_builder.py`)

The builder writes a Vissim network file (`nagpur_atcs.inpx`, plain XML) from scratch for every run, plus
`model_manifest.json` (everything it decided, for the parser) and one signal file per junction (`sc1_…sig` …
`sc5_…sig`). [V] (run folder listing)

* **Layout** (`NetworkLayout`): junction positions from latitude/longitude; arm directions from OpenStreetMap; roads
  follow the OSM centrelines (`osm_geometry.py`), with the first 30 m at each junction kept straight. [V] (guide)
* **Student licence box**: the five junctions span 553 × 984 m; the model is **rotated about 44°** so it fits the
  licence's 1 km × 1 km limit (990 m in the config). Outer approach roads are grown from 40 m up to 300 m, the busiest
  first, as long as the box allows (longer roads hold longer queues). The 1440 m Mohd Rafi ↔ Raja Rani (Sadar) link
  cannot fit and is left out: both ends become model edges. [V] (config `excluded_connections`, guide §6)
* **Lanes and widths** from `junction_info.json` (lane width kept between 3.0 and 4.5 m), left-hand traffic, stop
  lines 7 m back from the junction. [V] (config `network`)
* **Turn lane discipline** on: left turns only from the left lane, right turns only from the right lane. This removed
  most vehicles crossing through each other in the 3D replay but costs some capacity on these 2-lane approaches. [V]
  (config comment, with the measured effect)
* **Free-left slip roads** (14 free lefts in the network, none at Mohd Rafi): each becomes a separate connector that
  follows the real slip road, is not signal-controlled, and gives way where it joins the exit road. [V] (guide §2a)
* **Measurement points**: a detector 60 m before each stop line (where the ATCS camera zone is), travel-time sections
  per movement and per corridor, queue counters, delay measurements, corridor routes. [V] (config, `_build_measurements`)
* **Vehicles**: five classes (2-wheeler, auto, car, bus, truck) with a desired speed of 40 km/h (or the scenario's
  `target_speed_kmh`); car-following model Wiedemann 74 with calibrated values (section 7). [V]
* **Visual dressing** for the 3D replay (medians, footpaths, zebra crossings, signal masts, labels). [V]

### 5.5 Replaying the signals

* One Vissim signal controller per junction (controller number = junction code: J1 → SC 1). Each ATCS stage is one
  signal group serving one approach (split phasing). [V] (guide §3)
* **Replay mode** (5-minute data and forecasts): every recorded stage start and end is copied into one long
  fixed-time program, with amber 3 s and red-amber 1 s. Before and after the recorded window the typical cycle repeats.
  In Vissim this program shows a "cycle time" of 600 s; that is the program length, not the real cycle. [V] (config
  `signals`) [H] (600 s remark)
* **Keeping real offsets:** the five junctions record their windows a few seconds to minutes apart. The windows are
  aligned by shifting whole signal cycles, so the real time offsets between neighbouring signals are kept
  (`align_junction_windows`, `phase_preserving_alignment`). [V] (config)
* **Plan mode** (scenarios with a strategy): fixed-time plan with a common or per-junction cycle, green splits
  (observed averages, Webster from observed flows, or given seconds), offsets, and an automatic green-wave offset search
  along a route. [V] (guide §3–4)
* **Forecasts** use the timing recorded **at the same time of day on an earlier day of the same kind** (weekday or
  weekend), at most 8 days old (`queue_worker.forecast_signal_timing`). Reason: the controllers switch plans at fixed
  times of day, and the timing inside the forecast message is ~2 hours older than the slot. Until such a timing is kept,
  the message's own timing is used, with a warning. [V] (config comment) This was deployed on 24 Nov 19:49 IST. [H]

### 5.6 Feeding the vehicles in (demand modes)

| Mode | Used for | How vehicles enter |
|---|---|---|
| `continuous` (default) | 5-minute data, scenarios | Every recorded vehicle enters at its **model-edge** approach at its recorded time, timed so it reaches the detection zone when the camera saw it. Approaches **inside** the network (fed by a neighbouring junction) get their traffic from that junction through turning shares (5.7). Earlier cycles are repeated during the warm-up so the roads are filled. [V] |
| `exact` | optional (`options.demand_mode`) | Every approach, including inside ones, gets exactly its recorded vehicles; roads between junctions are split 45 m after the upstream junction (`handover_after_junction_m`). Accurate per approach, but no vehicle drives the whole corridor, so corridor travel times are not available. [V] |
| `flow` | forecasts (counts only) | Vissim generates random arrivals at the forecast hourly volume, in 60 s steps. A single 5-minute slot varies by about ±20 % per approach from the forecast counts because of this randomness. [V] (config) [H] (±20 %) |

Warm-up (simulated time before measuring starts): at most 160 s in `continuous` mode; in `flow` mode about 177–220 s
(drive-in time + one cycle + drive between junctions + 10 s). So a 600 s Student run measures about 380–440 s.
[V] (config `demand`) [H] (440 s)

### 5.7 Estimating turning shares

The ATCS data says how many vehicles arrived on each approach, but not where they went (left, straight, right).
Vissim needs a direction for every vehicle, so the builder estimates the split. [V] (`_build_demand`)

1. Every approach starts at 18 % left, 65 % straight, 17 % right (`default_turning_ratios`).
2. For every road between two junctions A → B, the count recorded on B's approach facing A is a target: that many
   vehicles must leave A towards B. The shares at A towards that road are raised or lowered (multiplied by
   √(target / supply), limited to ×0.5–×2) and the others rescaled so each approach adds up to 100 %. This is repeated
   40 times for all roads together.
3. Shares are kept within realistic limits: left 5–40 %, straight 30–85 %, right 5–40 %
   (`turning_ratio_bounds_by_turn`).
4. If A cannot send enough even at the limits, the missing vehicles enter at the start of the road ("mid-block": side
   streets, parking). If it sends too many, the extra vehicles cannot be removed and that approach ends up a little
   high.
5. What A can pass on is capped by A's own capacity, so an overloaded junction does not deliver its whole demand.

Each run saves its fitted shares in `vissim_models/<run>/model_manifest.json` → `demand.turning_ratios`, and the
results report the fit quality as `data_quality.internal_match_pct`. [V] Consequence: counts and vehicle mix on
approaches inside the network are built from upstream traffic, not copied from their own camera. On 24 Nov Raja Rani
S3 (fed from Ahinsa) came out about 30 % under its camera count over 2 hours. [H]

### 5.8 Running Vissim

* The worker starts `vissim_scenario_runner.py all` as a separate process (build → run → parse) and kills it if the
  whole run takes more than `run_timeout_s` (1200 s). [V] (`Job.simulate`)
* The runner starts `Vissim260.exe -s nagpur_atcs.inpx` (batch mode: a Vissim window opens, runs and closes by
  itself; no COM interface, which the Student licence does not have). [V] (`cmd_run`)
* If Vissim is still running after the runner's own limit, a dialog is probably waiting on screen; the runner reads
  the dialog's text with Windows UI Automation, prints it, and kills Vissim. [V]
* Random seed 42: the same input, code and Vissim version give the same result. [V] (config `simulation.random_seed`)
* Because Vissim opens a window, the worker needs a **logged-in Windows desktop session** (a locked screen is fine;
  logging off stops it). [V] (README)

### 5.9 What Vissim writes (run folder `vissim_models/<run>/`)

| File | What it holds | Used for |
|---|---|---|
| `*.lsa` | every signal change (signal group, time, new state) | measured green, amber, cycle lengths [V] |
| `*.mer` | raw data-collection records: each vehicle passing each detector (model entry, ATCS zone, stop-line discharge per lane), with class | arrivals, discharges, demand per approach, saturation flow check [V] |
| `*.rsr` | raw travel-time records: each vehicle through each travel-time section | control delay, corridor travel times, arrivals on green [V] |
| `*.fzp` | vehicle record: every vehicle every simulated second (position, speed, lane, in-queue flag, coordinates) — 16 MB per run | stops, standstill time, emissions, the 3D replay [V] |
| `<model>.results/<n>.db` | Vissim's results database (SQLite): queue counters every 10 s, delay measurements, network performance | queues, delays, network totals [V] |
| `*.err` | Vissim's own messages: errors and warnings, e.g. "Vehicle input … could not be finished completely" or a vehicle "was removed" | warnings in the result; real errors fail the run [V] |
| `results/vissim_kpis.json` | every calculated measure (parser output) | the worker's messages [V] |
| `results/simulation_results.json` | the same measures, cleaned and with ATCS ids | the worker's messages [V] |
| `results/report.html` | human-readable report (inputs, checks, per-stage results, LOS map) | sent with the 3D replay [V] |
| `results/network_editor.html` (+ `viewer_data.json`) | the self-contained 3D replay page | sent on `vissim_simulation_viewer` [V] |
| `results/comparison.csv`, `results/atcs_payloads/` | recorded vs simulated per stage; ATCS-format payloads rebuilt from Vissim | checks [V] |

A 5-minute network run leaves about 37 MB; runs older than 3 days are deleted automatically. [V] (config)

### 5.10 How the traffic measures are calculated (`vissim_results_parser.py`, `vissim_queue_worker.py` `Metrics`)

All values are measured on the simulated vehicles inside the evaluation window, except capacity, which comes from
the road width. [V]

| Measure | How | Notes |
|---|---|---|
| **Control delay** (s/veh) | per vehicle: time to pass the approach and signal minus the time on a free road; model-edge approaches count from the moment the vehicle was released at the edge (so waiting outside the model counts) | stage = average of its vehicles; **junction = average over all vehicles of all approaches** (not the plain mean of the 4 stages) [V] |
| **Junction LOS** | HCM signalised intersection, from delay only: A ≤ 10, B ≤ 20, C ≤ 35, D ≤ 55, E ≤ 80, F > 80 s | a junction can be E or F with v/c below 1 [V] (`hcm_los`) |
| **Stage LOS** | the same scale; F when the stage's v/c > 1 | [V] |
| **Queue** (m, vehicles) | Vissim queue counters every 10 s; average and maximum; average queued vehicles | flagged when the queue reaches past the model edge [V] |
| **Stops per vehicle** | from the vehicle record: a stop = coming to a standstill; counted again only after driving faster than 10 km/h (creeping in a queue is not a new stop) | [V] |
| **Saturation flow / capacity** | Indo-HCM 2017: S = w × USF0(w), USF0 = 630 PCU/h/m (w < 7 m), 1140 − 60w (7–10.5 m), 500 (w > 10.5 m); w = usable stop-line width per direction; capacity = S × green / cycle, with green and cycle measured from the Vissim signals | Section 5 of the integration guide still describes an older discharge-based capacity method; the code uses the width method [V] |
| **PCU** | vehicles × factor: 2-wheeler 0.4, auto 0.5, car 1.0, bus 1.6, truck 1.6 | messages give PCU **in the message window** (e.g. 5 minutes), and separate `*_h` / `demand_pcu_h` keys **per hour** [V] |
| **v/c (stage)** | signalised demand (free-left turners excluded) ÷ capacity | [V] |
| **v/c (junction)** | junction `pcu` ÷ junction `capacity_pcu` (capacity includes free-left turners) — since 25 Nov 2026; before that the HCM critical v/c | [V] (code) [H] (date) |
| **v/c (corridor)** | `corridor_pcu` ÷ `capacity_pcu` (capacity includes free-left turners), the same value in every place it appears | [V] |
| **Corridor PCU** | for each direction: the simulated arrivals at the **downstream approach of each road** of that direction, averaged over its roads; both directions added | uses simulated arrivals, so it depends on the turning-share fit [V] |
| **Corridor travel time, speed, delay** | measured on vehicles that drove the corridor, **after the first signal** (from its stop line to the end) | [V] |
| **Corridor LOS** | HCM urban street: F when v/c > 1, else from speed as % of free-flow speed: A > 80, B > 67, C > 50, D > 40, E > 30, F ≤ 30 | [V] (`street_los`, `urban_street_los`) |
| **Green wave efficiency** | % of the corridor's vehicles that drove from the first junction to the end without stopping | also: arrivals on green, green band (s), signal band efficiency = band ÷ green of the upstream stage [V] |
| **Emissions** | `vehicle_emissions.py`: per vehicle per second, power-based fuel model (Akcelik/ARRB, the SIDRA model); CO₂ from fuel (India GHG Program); CO, HC, NOx, PM from ARAI factors per kg CO₂; idling fuel per class | the fleet fuel mix is an **assumption** (comment says: replace with VAHAN registration data) [V] |
| **Data quality** | `boundary_match_pct`: simulated vs recorded vehicles at model edges; `internal_match_pct`: the same on inside approaches | [V] |

**Long scenarios on the Student licence (extrapolation):** a 1–3 hour scenario is simulated as its first ~440 s. With
`queue_worker.extrapolate_counts: true` the counts and totals (vehicles, vehicle mix, total hours, stops, distance,
cycles) are scaled to the whole requested period, each approach by its recorded vehicles in the whole period ÷ in the
simulated part. Averages, percentages, LOS, per-hour rates and queues stay those of the simulated part. The message
gets an `extrapolation` block and a warning. [V] (config comment)

### 5.11 Publishing the results and the 3D replay

* The `Metrics` class turns the parser's results into message blocks; the format builders
  (`junction_performance_message`, `corridor_performance_message`, `scenario_message`, `simple_forecast_slot`) keep
  only the keys of the ATCS formats (section 6). [V]
* Messages are JSON (UTF-8), persistent, `correlation_id` = the request id. [V] (`docs/ATCS_HANDOVER.md`)
* The 3D replay (`network_editor.html`, plus `report.html`) is gzip-compressed, base64-encoded and sent as its own
  message on `vissim_simulation_viewer`, with `expires_at` 24 h later; RabbitMQ deletes it after that if nobody took
  it. A message larger than `max_message_mb` (15 MB) drops its largest file, with a warning. [V] (`Job.response`)
* Old run folders are removed hourly after `keep_runs_days` (3); the worker warns when less than 10 GB is free. [V]

### 5.12 The Python files and how they connect

| File | Purpose | Main functions / classes | Calls / called by |
|---|---|---|---|
| `vissim_queue_worker.py` (3400 lines) | The production worker: RabbitMQ in/out, batching, input checks, forecasts, metric blocks, message formats, extrapolation, logging, `--check` | `Worker` (`serve`, `handle`, `collect`, `run_pending`, `send`, `flush_outbox`), `Collector`, `Job` (`prepare`, `simulate`, `outputs`, `extrapolate`), `Metrics`, `junction_performance_message`, `corridor_performance_message`, `scenario_message`, `simple_forecast_slot`, `forecast_to_payload`, `keep_signal_timing`, `prune_old_runs`, `check` | imports the builder, runner, network editor; runs the runner as a subprocess [V] |
| `vissim_scenario_runner.py` | Command line for one run: `build`, `run`, `open`, `parse`, `all`, `list` | `cmd_build`, `cmd_run`, `cmd_open`, `cmd_parse`, `resolve_payloads`, `resolve_corridor` | uses builder and parser [V] |
| `vissim_model_builder.py` (2850 lines) | Writes the `.inpx` network, signals, demand, measurements | `VissimModelBuilder.build`, `_build_links`, `_build_demand`, `_build_signals`, `_green_wave_offsets`, `_build_measurements`, `_setup_evaluation`, `NetworkLayout`, `load_config` | uses `osm_geometry`, `osm_junction_enrichment`, `vissim_visuals`, `map_background`, `capacity_standards` [V for main calls; see section 8 for the side modules] |
| `vissim_results_parser.py` (2230 lines) | Reads Vissim's files and calculates every measure | `VissimResults` (`compute`, `_stage_kpis`, `_junction_kpis`, `_corridor_kpis`, `queues`, `travel_times`), `build_clean_results`, `write_outputs`, `hcm_los`, `urban_street_los` | imports `capacity_standards`, `vehicle_emissions`, `vissim_report`, `vissim_network_editor`; called by the runner [V] |
| `capacity_standards.py` | Indo-HCM saturation flow from road width; IRC cross-check | | imported by builder and parser [V] |
| `vehicle_emissions.py` | Fuel and emissions per vehicle per second | | imported by parser [V] |
| `vissim_report.py` | writes `report.html` | | imported by parser [V] |
| `vissim_network_editor.py` | writes the 3D replay page `network_editor.html` | imports `osm_geometry` | imported by parser and worker [V] |
| `vissim_visuals.py` | 3D road dressing (medians, footpaths, signals, labels) | imports `osm_geometry`, builder | imported by builder [V] |
| `osm_geometry.py`, `osm_junction_enrichment.py`, `map_background.py` | road shapes from OSM; OSM checks of the survey; optional satellite background | | imported by builder (and `osm_geometry` by the viewer) [V] |

Import chain [V]: worker → runner → builder (→ capacity_standards, map_background, osm_geometry,
osm_junction_enrichment, vissim_visuals) and parser (→ capacity_standards, vehicle_emissions, vissim_report,
vissim_network_editor). The worker also imports the builder (for the config) and the network editor (to package the
replay page).


## 6. The outputs

### 6.1 Output queues and message types

| Queue | Message `type` | When | One message per | Read by |
|---|---|---|---|---|
| `junction_performance_queue` | `junction-performance` | every 5-minute batch, ~1.5 min after the period | junction | ATCS backend [V] |
| `corridor_performance_queue` | `corridor-performance` | every 5-minute batch | corridor (3) | ATCS backend [V] |
| `simulation_scenario_response` | `scenario-simulation` (+ `simulation-ack` per junction when the run starts) | every scenario | scenario | ATCS backend [V] |
| `forecast-response` | `forecast-simulation` | every forecast slot, and every `forecast-request` (unless it names its own `reply_queue`) | corridor of the slot (3; `failed` for a corridor whose junctions did not all send the slot) | ATCS backend [V] |
| `vissim_simulation_viewer` | `vissim-simulation-viewer` | every run | run (the 3D replay page, gzip + base64), expires after 24 h | the result receiver on 10.11.50.113 [V] (docs) [U] (whether it still runs) |
| `vissim_simulation_response` | `vissim-simulation-result` | every direct request | request | the result receiver / test tools [V] |

Common rules [V] (`docs/ATCS_HANDOVER.md`, guide §8):
* `status` is `completed` with the values, or `failed` with `"error": {"stage": "input" | "network" | "simulation" |
  "worker" | "skipped", "message": "…"}`.
* Units are in the key names: `_s` seconds, `_m` metres, `_kmh` km/h, `_pct` percent, `_veh_h` / `_pcu_h` per hour,
  `_kg_h` / `_g_h` / `_l_h` per hour. Keys without `_h` that count PCU or vehicles are **for the message window**
  (usually 5 minutes).
* `null` means "not measurable in this window".
* `warnings` lists anything the user of the result should know (missing junctions, detector problems, placeholder
  data, extrapolation, Vissim errors).
* Since 24 Nov 2026 the four ATCS messages contain **only the keys of the ATCS-agreed formats**, no others. The format
  files are `docs/samples/atcs_formats/` (and were supplied by the user in `Downloads`). The junction format changed
  again on 25 Nov 2026. [V] (code, samples) [H] (dates)

### 6.2 `junction-performance` (format of 25 Nov 2026)

Sample: `docs/samples/atcs_formats/junction_performance.json`. [V]

| Key | Meaning (unit) |
|---|---|
| `type`, `status`, `request_id` (= batch id, e.g. `periodic_20261125_123510_ad7990`), `timestamp` (IST) | header |
| `report_title` | "Junction Performance Feed" |
| `window.start` / `end`, `period_summary` (`time_range`, `duration_minutes`, `cycles_aggregated`) | the recorded window simulated |
| `junctions[]` | **one** junction per message: |
| `junction_id`, `junction_controller_id`, `junction_name`, `junction`, `cycle_id` | ids (as received) and name |
| `pcu` | PCU arriving at all its approaches **in the window** (= PCU of `vehicle_mix`) |
| `capacity_pcu` | PCU all its approaches can take in the window (signal capacity + free-left turners) |
| `vc_ratio`, `saturation_pct` | `pcu` ÷ `capacity_pcu` (× 100) |
| `los`, `level_of_service` | junction LOS from control delay (HCM) |
| `avg_queue_length_m`, `max_queue_length_m` | mean of the approaches' average queues; longest queue (m) |
| `vehicle_mix` | vehicles in the window by class (`car`, `two_wheeler`, `auto`, `bus`, `truck`) |
| `overall_junction_performance` | `overall_degree_of_saturation_vc` (= `vc_ratio`), `level_of_service_los`, `average_control_delay_sec_veh` (s/veh), `capacity_pcu`, `demand_pcu_h` (**per hour**) |
| `stages[]` (one per approach) | `stage`, `road`, `approach`, `lanes`, `green_s`, `amber_s`, `vc_ratio`, `los`, `avg_delay_s`, `avg_queue_length_m`, `max_queue_length_m`, `avg_queued_vehicles`, `demand_veh_h`, `throughput_veh_h`, `vehicle_mix` |
| `network.data_quality` | `boundary_match_pct`, `internal_match_pct` |
| `warnings` | |

A junction whose data could not be read gets `status: "failed"`, its ids in `junctions[]` and an `error`. [V]

Keys removed on 25 Nov 2026 (the backend no longer receives them): junction `green_s`; `average_stops_per_vehicle`,
`throughput_pcu_h`, `throughput_veh_h`, `demand_veh_h` in `overall_junction_performance`; stage `cycle_s`, `cycles`,
`demand_pcu_h`, `capacity_pcu_h`, `throughput_pcu_h`. The Junction report's "Average Stops Per Vehicle" row has no data
for records after 25 Nov 12:34 IST. [V] (diff of `JP_STAGE`, check of the stored record via the ATCS API on 25 Nov)

### 6.3 `corridor-performance`

Sample: `docs/samples/atcs_formats/corridor_performance.json`. [V]

| Key | Meaning (unit) |
|---|---|
| header | `type`, `status`, `request_id`, `timestamp`, `corridor_id` (ATCS id), `corridor_name`, `total_corridor_length_m`, `window`, `period_summary` |
| `both_directions` | the two directions together: `los`, `vehicles` (vehicles that drove the **whole** corridor, both directions added), `total_vehicles` (all vehicles on the corridor roads in the window), `travel_time_s`, `avg_delay_s`, `avg_speed_kmh`, `green_wave_efficiency_pct`, `corridor_pcu` = `pcu_demand` (PCU on the corridor roads in the window), `combined_capacity_pcu` = `capacity_pcu`, `vc_ratio`, `queued_vehicles`, `stopped_delay_s`, `stops_per_vehicle`, `green_band_s`, `flow_status` (from the LOS: A free, B–C stable, D heavy, E–F congested), `emissions` (8 keys: `co2_kg_h`, `fuel_l_h`, `nox_g_h`, `co_g_h`, `pm_g_h`, `hc_g_h`, `idling_co2_pct`, `vehicle_km_h`) |
| `directions[]` | each direction (`eastbound` …, `dir_code` EB/WB/NB/SB): from/to junction and ids, `entry_stage`, `exit_stage`, `length_m`, `vehicles`, `total_vehicles`, travel time / delay / speed (after the first signal), `green_wave_efficiency_pct`, `corridor_pcu`, `capacity_pcu`, `pcu_demand`, `vc_ratio`, `los`, `queued_vehicles`, `total_queue_length_meters`, `avg_queue_length_meters`, `queue_analytics` (incl. `queue_storage_m`), `progression_efficiency_pct`, `green_band_s`, `stopped_delay_s`, `stops_per_vehicle`, `free_flow_travel_time_s`, `speed_pct_of_free_flow`, `travel_time_index`, `arrivals_on_green_pct`, `notes`, `roads[]` (per road: delays, speed, queue, `queue_storage_m`, green wave, `emissions`, `progression`: ideal/actual offset, offset error, progression speed, green band % of cycle), `junctions_passed[]` (stage, LOS, v/c, delay at each junction) |
| `junctions[]` | the corridor's junctions (name and id) |

Rules: `vc_ratio` = `corridor_pcu` ÷ `capacity_pcu` everywhere; LOS is F exactly when that v/c > 1, otherwise from
speed as % of free-flow (HCM urban street). [V] Do not confuse `vehicles` (end-to-end trips, small numbers) with
`total_vehicles` / `corridor_pcu` (all traffic on the roads). [V]

### 6.4 `scenario-simulation`

Sample: `docs/samples/atcs_formats/scenario_response.json`. [V] Header: `type`, `status`, `request_id`, `run_id`,
`scenario_id`, `simulation_scenario_id`, `timestamp`, `corridor_id`, `corridor`, `window` (the **requested** period
when counts were extrapolated), `period_summary`. Then `network` (whole-network speed, delay, travel time, stops,
junction LOS and delay, vehicles completed / unable to enter / in network at end, total delay / distance / travel time
in vehicle-hours and vehicle-km, `flow_status`, emissions), `both_directions` and `directions[]` (as in the corridor
message, plus `vehicle_mix`), `corridors[]` (the same corridor block again), `junctions[]` (ids, `pcu`, `vc_ratio`,
`los`, `avg_delay_s`, `throughput_veh_h`, `demand_veh_h`, and per stage `los`, `vc_ratio`, `green_s`, `avg_delay_s`,
`avg_queued_vehicles`), `warnings`. [V]

### 6.5 `forecast-simulation`

Sample: `docs/samples/atcs_formats/forecasted_data.json`. Values are **strings**, as in the ATCS format. [V]

| Key | Meaning |
|---|---|
| `type`, `status`, `slot_id`, `interval` ("5mins"), `slot.start` / `end`, `request_id`, `timestamp`, `corridor_id`, `corridor` | header |
| `forecast[]` (one entry) | `from`, `to`, `interval`, `travel_time_sec`, `signal_delay`, `speed_kmh`, `green_wave` (%), `queue_length` (vehicles queued on the approaches passed, directions added), `total_flow_volume` (vehicles on the corridor roads in the slot), `overall_los`, `pcu`, `saturation` (v/c), `flow` (veh/h), `avarage_delay` (spelt this way in the ATCS format), `confidence_low` / `confidence_high` (always `null`: no confidence band is calculated) |
| `forecast[].direction[]` | per direction code (`EB`, `WB`, `NB`, `SB`): the same keys |
| `forecast[].junctions[]` | `junction_name`, `flow` (veh/h), `pcu`, `delay`, `saturation`, `los`, and `stages`: a list of one object keyed `s1`, `s2`, ... with each stage's `pcu` (PCU in the slot), `flow` (veh/h) and `saturation` (v/c); the stages' `pcu` and `flow` add up to the junction's |
| `warnings` | |

### 6.6 `vissim-simulation-viewer` (3D replay)

`{"type", "mode", "request_id", "scenario_id", "run_id", "vissim_run", "simulation_id", "simulation_ids",
"corridor_id", "corridors", "created_at", "expires_at", "files": [{"name": "network_editor.html", "encoding":
"gzip+base64", "size_bytes", "sha256", "data"}, {"name": "report.html", …}]}` — about 1.3 MB per message. Sample:
`docs/samples/vissim_simulation_viewer.json` (without the data). [V]

### 6.7 Which results the ATCS application actually shows

Checked in the ATCS web application (`https://atcs.itms.katomaran.co.in`) on 24–25 Nov 2026 [V]:

| Page | Uses |
|---|---|
| Monitoring → Live Status | `corridor-performance` per direction: travel time, delay, speed, green wave, corridor flow (`corridor_pcu`), capacity, V/C, LOS; junction v/c |
| Analytics → Performance (junction) | `junction-performance`: v/c, queue, control delay, traffic volume (`pcu`), green allocation (the backend computes it from the stages), LOS, vehicle composition, stage cards (green, amber, v/c, delay, LOS) |
| Analytics → Performance (corridor) | `corridor-performance`: speed, signal delay, travel time, green wave, LOS, corridor flow, capacity, V/C, emissions |
| Reports → Junction / Corridor Performance Report | averages of our 5-minute values (delay, v/c, LOS, "Avg Junction/Corridor Flow Rate"); traffic totals in the reports come from the ATCS camera counts, not from us |
| Simulation → Live Prediction | `forecast-simulation` |
| Simulation → Scenarios / Run Simulation / Comparison | `scenario-simulation` |

The backend stores our messages in its own database and renames some keys (for example `demand_pcu_h` is stored as
`demand_pcu`; it adds `saturation`, `avg_flow_rate`, `green_s`). [V] (API responses on 25 Nov)

### 6.8 Sample message files

| File | What |
|---|---|
| `docs/samples/atcs_formats/junction_performance.json` | current junction format (25 Nov) |
| `docs/samples/atcs_formats/corridor_performance.json` | current corridor format |
| `docs/samples/atcs_formats/scenario_response.json` | current scenario format |
| `docs/samples/atcs_formats/forecasted_data.json` | current forecast format |
| `docs/samples/junction_performance_queue.json`, `corridor_performance_queue.json`, `simulation_scenario_response.json`, `simulation_scenario_response-1.json`, `forecast-response.json` | the older, longer formats (before 24 Nov); still the format of direct requests |
| `docs/samples/vissim_simulation_viewer.json` | replay message without its data |


## 7. Configuration

Three files hold all settings. Priority for broker settings: environment variable > `.env` > `rabbitmq_config.json`.
[V] (worker docstring) Every setting in `vissim_config.json` that needs explaining has a `_…comment` key next to it;
read those first. [V]

> **The Nagpur PC's `vissim_config.json` is not identical to the one in this folder.** On 24 Nov 2026 its fingerprint
> was `c0a8e2d92274`, this laptop's `86afd1946fd4`; the difference was never compared. Do not copy this laptop's
> config over the Nagpur one without comparing them line by line first. [H] (fingerprints taken 24 Nov) [V] (local
> fingerprint today)

### 7.1 `vissim_config.json` — the settings that matter

| Setting | Current value | What it does / why | If you change it |
|---|---|---|---|
| `vissim_exe`, `vissim_defaults_inpx` | `C:/Program Files/PTV Vision/PTV Vissim 2026 (Student)/Exe/…` | where Vissim is | must match the PC; `.env` `VISSIM_EXE` overrides it [V] |
| `license.type` | `student` (990 m box, 600 s, 10 controllers) | the model is shaped to fit the Student limits | `full` (or `.env` `VISSIM_LICENSE=full`) gives a north-up model with longer approaches and the Sadar link; **untested on a full licence** [V] (config, guide §6) [U] (never run on a full licence) |
| `network.external_arm_length_m` / `min` / `max` | 100 / 40 / 300 m | length of the model-edge roads (longer = more queue storage) | limited by the 990 m box [V] |
| `network.excluded_connections` | Mohd Rafi → Raja Rani | the 1440 m Sadar link cannot fit | remove only with a full licence [V] |
| `network.turn_lane_discipline` | `true` | turning vehicles keep to their lane (fewer crossings in the 3D replay); measured cost on one run: discharge 0.93 → 0.88, network delay 61 → 68 s, Raja Rani LOS D → E | `false` = more capacity, messier replay [V] |
| `network.model_free_left`, `free_left_setback_m`, `free_left_join_m` | `true`, 25, 15 m | free-left slips modelled as separate roads | [V] |
| `demand.default_turning_ratios` | left 0.18, through 0.65, right 0.17 | start of the turning-share fit (5.7) | changes every approach inside the network [V] |
| `demand.turning_ratio_bounds_by_turn` | left 0.05–0.40, through 0.30–0.85, right 0.05–0.40 | keeps the fit realistic | wider = better count match, less realistic shares [V] |
| `demand.fit_internal_flows` | `true` | fit shares so inside approaches get their recorded count | `false` = defaults only [V] |
| `demand.continuous_max_warmup_s`, `flow_max_warmup_s` | 160, 220 s | warm-up before measuring (Student 600 s total) | longer warm-up = shorter measured part [V] |
| `signals.amber_s`, `red_amber_s` | 3, 1 s | as on the Nagpur controllers | [V] [H] (that the field values are 3/1) |
| `simulation.random_seed` | 42 | reproducible results | another value gives slightly different results [V] |
| `simulation.align_junction_windows`, `phase_preserving_alignment` | `true`, `true` | keep the real offsets between junction recordings | [V] |
| `driving_behavior` | Wiedemann 74, `w74ax` 1.0, `w74bxAdd` 0.1, `w74bxMult` 0.4, `obsrvAdjLn` true, lateral gaps 0.1/0.3 m | calibrated so Vissim discharges as fast as the recorded Indian mixed traffic (mostly 2-wheelers, very short gaps). Changed after 27 Oct from bxAdd 1.0 / bxMult 1.5 / lateral 0.2/0.4 to stop vehicles overlapping in the replay while keeping capacity (checked on run `5min_all_20261002_215055`: delay 89.1 s, 92.3 % vehicle match, overlaps −86 %) | strongly changes delays, queues and LOS — recalibrate and re-check before production [V] (config comments, git diff) |
| `pcu_factors` | 2-wheeler 0.4, car 1.0, auto 0.5, bus 1.6, truck 1.6 | Indo-HCM 2017 urban signalised intersections; valid while heavy vehicles ≤ 15 % | every PCU, v/c and capacity value moves [V] |
| `vehicle_types.*.des_speed_kmh` | 40 for every class | free-flow speed; scenario `target_speed_kmh` overrides | travel times, LOS, emissions [V] |
| `arrival_detector_distance_m` | 60 m | where the ATCS camera zone is | [V] |
| `corridors` | `ahinsa_mohd_rafi`, `ladies_gpo`, `raja_rani_gpo` with their ATCS corridor ids | which junctions form each corridor | a new ATCS corridor needs a new entry [V] |
| `atcs_junction_ids` | 7 id prefixes → junction names | match junctions by id when names are wrong | a new junction or controller needs an entry [V] |
| `capacity.method` | `indo_hcm_2017` (width-based saturation flow) | see 5.10; all adjustment factors 1.0 | [V] |
| `pedestrians.enabled` | `false` | switched off on 29 Sep 2026: the ATCS feed has no pedestrian counts | `true` simulates 100 pedestrians/h per crossing (an assumption) [V] |
| `emissions` | fuel and emission factors per class and fuel; **fleet fuel mix is an assumption** | see 5.10 | replace the fleet mix with VAHAN registration data when available [V] |

`queue_worker` block (the production worker):

| Setting | Current value | What it does |
|---|---|---|
| `feeds` | all five on | switch a feed off without touching the code [V] |
| `demand_mode_by_feed` | periodic/scenario/request `continuous`, forecast `flow` | 5.6 [V] |
| `collect_network` | `all` | a batch is complete when all 5 junctions arrived [V] |
| `collect_wait_s` | periodic 300, forecast 120 s | how long to wait for missing junctions [V] |
| `period_s` | 300 | 5-minute periods [V] |
| `forecast_slot` | -1 | simulate the last slot (2 h ahead) [V] |
| `forecast_signal_timing` | `same_time_earlier_day`, `same_day_type`, max 8 days, keep 8 days | 5.5; `source: latest` = the old behaviour [V] |
| `payload_path_urls` | `/data/simulation/` → `http://10.11.50.111:9000/atcs-simulation/` | turns ATCS server paths into file-store downloads [V] |
| `run_timeout_s` | 1200 | kill a run after 20 minutes [V] |
| `max_message_mb` | 15 | biggest message sent [V] |
| `periodic_latest_only` | `true` | skip older waiting 5-minute batches [V] |
| `extrapolate_counts` | `true` | scale partly simulated scenarios to the whole period [V] |
| `scenario_ack`, `send_ack` | `true`, `false` | "started" message per junction for scenarios; no "executing" messages [V] |
| `viewer` | `delivery: queue`, `keep_hours: 24` (was 2 until Nov) | 3D replay messages and their expiry [V] |
| `keep_runs_days` | 3 | ~37 MB per 5-minute run, ~11 GB/day [V] |
| `log_max_mb`, `log_files_kept` | 20, 5 | worker.log rotation [V] |

### 7.2 `rabbitmq_config.json`

Broker address `10.11.50.111:5672`, virtual host `/`, user `atcs`, heartbeat 60 s, and the queue names (list in the
appendix). **No password is stored in this file.** [V]

### 7.3 `.env` (one per machine, never in git or in the deploy package)

Created by `setup_windows.bat` from `.env.example`. Names only [V]:

| Variable | Purpose |
|---|---|
| `RABBITMQ_HOST`, `RABBITMQ_PORT`, `RABBITMQ_USER`, `RABBITMQ_VHOST` | broker address and user |
| `RABBITMQ_PASS` | **secret**: the broker password. Stored only in `.env` on the Vissim PC (and in `tools/.env` on the receiver host). Ask the broker administrator (see section 14) |
| `VISSIM_LICENSE` | `student` (default) or `full` |
| `VISSIM_EXE`, `VISSIM_DEFAULTS_INPX` | only if Vissim is not in the default folder |
| `RABBITMQ_*_QUEUE` | override a queue name (defaults in `rabbitmq_config.json`) |

`tools/.env` (Docker receiver) adds `RABBITMQ_VISSIM_VIEWER_QUEUE`, `RABBITMQ_RESULT_QUEUES`, `RECEIVER_PORT` (8780),
`VISSIM_RECEIVER_PUBLIC_URL`, `VISSIM_RESULTS_KEEP_DAYS` (30). [V]

### 7.4 Calibration choices and why

* **Driving behaviour (Wiedemann 74, short headways):** Nagpur traffic is mostly two-wheelers that discharge much
  faster than Vissim's European defaults. The values were tuned until Vissim's discharge and the recorded-vehicle match
  were close to the recordings, then tuned again to stop overlapping vehicles in the 3D replay. [V] (config comments)
* **PCU factors:** Indo-HCM 2017, the same basis as the capacity formula, so PCU and capacity are consistent. [V]
* **Capacity from width only (Indo-HCM 2017):** the ATCS has no measured saturation flows; the width method is the
  Indian standard and is cross-checked against IRC:SP:41 (525 × width). [V]
* **Turning shares 18/65/17 with fitting:** no turning counts exist; see 5.7. [V]
* **Pedestrians off:** no pedestrian counts in the feed; simulating an assumed volume would bias delays. [V] (config)
* **Desired speed 40 km/h:** urban default; scenarios can override. [V]


## 8. The other components

None of these is needed for the production worker. [V] (none is imported by the worker, runner, builder or parser:
checked import lists, section 5.12)

### 8.1 SUMO engine (`sumo_sim/`) — experimental, not connected to RabbitMQ

A second simulation engine using Eclipse SUMO (free, open source, no network-size or duration limit). It reads the
same inputs (it calls the Vissim worker's own input functions) and writes results with the same key names, each run
with its own replay page. It is not connected to the broker; responses are written to files (`responses/<queue>/`).
[V] (`sumo_sim/README.md`)

* Why it exists: the Vissim Student licence limits runs to 600 s and 1 km. SUMO can simulate whole hours and the full
  network, including the Sadar link, without a licence. [V] (README) [H] (motivation)
* Install: `sumo_sim\setup_sumo.bat` (pip installs `eclipse-sumo` 1.24 and TraCI). Run: `python -m sumo_sim.run --feed
  …`, see the README's "Run" table for each feed. [V] (README) [U] (exact command line not re-run)
* State: experimental, not in git, 23 MB of runs. It writes the older long message format, not the ATCS short formats of 24–25 Nov. On the laptop it runs SUMO 1.27.1 via `SUMO_HOME`, although the requirements pin 1.24. Two command paths in its README are corrupted (lost `
`/`` characters). Its results have not been validated against Vissim or the field. [V] (component survey) [U] (validation)

### 8.2 Priority demo (`priority_demo/`) — demo only

`priority_demo.html` is a queue model that runs in the browser, not Vissim; `vissim_demo/run_demo.py` makes the real Vissim runs with and without priority. Together they demonstrate ambulance and bus
priority at the junctions in Vissim, built around 22 Oct 2026. `runs/` and `vissim_demo/output/` are generated and
excluded from git. The folder is 103 MB including its own `.venv`. [V] (listing, `.gitignore`, component survey) [U] (how it was presented; run `python priority_demo\vissim_demo\run_demo.py`
and read its header before relying on it)

### 8.3 EVP mock data (`evp_mock_data/`, `evp_mock_data_atcs_only/`) — mock data

CSV files per junction for 27 Oct – 17 Nov 2026. `_atcs_only` holds cycle records in the ATCS report format ("Junction,
Cycle No., Cycle Start, Cycle End, Cycle Duration (s), Stage Sequence") with emergency-vehicle-priority cycles and the
cycles before them; `evp_mock_data/` is the larger set (11 MB). Made as test data for an EVP feature of the ATCS
dashboard. [V] (headers) [U] (who asked for it; the generating script was not found)

### 8.4 Frontend handoff (`frontend_handoff/`) — reference for the ATCS frontend

`junction_info.json` with map geometry (`center`, `area_polygon`, stages, lanes, in [lat, lon]),
`road_network.geojson`, `preview.html` and a README for drawing the five junctions on a map. Given to the frontend
team. [V] (README)

### 8.5 Report and viewer pages

`report.html` in the root is **not** ours: it is an unrelated ANPR camera dashboard (GD Naidu flyover) and can be deleted. Each run's own `results/report.html`, `sim_ui/network_editor.html` (template of the 3D replay
page), written by `vissim_report.py` and `vissim_network_editor.py`. Live: part of every run. [V]

### 8.6 `tools/`

| File | Purpose | State |
|---|---|---|
| `vissim_result_receiver.py`, `Dockerfile`, `compose.yaml`, `.env.example` | the result receiver (section 9.7) | live on 10.11.50.113 [U] |
| `vissim_request_publisher.py` | sends a test request to the broker | test tool [V] |
| `forecast_vs_actual.py` | compares forecast batches with 5-minute batches (inputs, timing, results): `python tools/forecast_vs_actual.py --queue <_queue folder> --date 2026-11-24 --csv out.csv` | analysis tool, new 24 Nov, not in git [V] |

### 8.7 `_archive/` — can be ignored

839 MB, excluded from git and from the deploy package: the old formula-based workers (`old_formula_engine`), a GIS
dashboard and local web UI (`gis_dashboard_and_ui`), their Docker setup, one-off scripts, old runs, and the pedestrian
study scenarios (`pedestrian_scenarios`). Nothing live imports it. [V] (listing, `.gitignore`, README)

> **Security:** the live RabbitMQ password is hard-coded in 8 files under `_archive/` (`docker/docker-compose.yml`, `docker/Dockerfile`, `docker/DOCKER_GUIDE.md` and 5 `old_formula_engine` scripts). The folder is not in git, but any copy of it carries the password. Remove the password from these files (or delete `_archive/`) before handing the folder over, and change the broker password. [V] (component survey; value not reproduced)

### 8.8 Other folders

`vissim_scenarios/` example scenarios [V]; `vissim_results/samples` results saved by a local receiver [V];
`osm_cache/` used by the builder (live) [V]; `docs/swarco_comparison/` and `docs/signal_analytics_features.html`
analysis pages made in Nov 2026 [V] (dates) [U] (purpose); `Claude outputs/` working backups and deploy packages from
19–24 Nov (safe to delete after reading) [V]; `docs/*.pdf` earlier summaries (KPI formula sheet, metric notes, Nagpur
PC commands) [V].


## 9. How to set up, run, update and stop everything

Commands below are for **PowerShell** unless marked otherwise. Paths with spaces must be quoted. [V] (from the .bat
files and README; the steps marked "used on 25 Nov" were run on the Nagpur PC during the last deployment)

### 9.1 Setting up a new Vissim PC

**Requirements** [V] (README, `setup_windows.bat`, `--check`):
* Windows 10/11, a Windows user that stays logged in (Vissim opens a window for every run).
* PTV Vissim installed and licensed, and **opened once by that Windows user** (activation and first-start dialogs
  would otherwise block the batch runs).
* Python 3.10+ from python.org with "Add python.exe to PATH" (tested with 3.10).
* Network access to the broker `10.11.50.111:5672` and the file store `10.11.50.111:9000`.
* A **local** disk folder with a **short path** (e.g. `C:\ATCS_Vissim`), **not OneDrive**: Vissim cannot write its
  results database past the Windows 260-character path limit, and OneDrive syncing locks files and uploads ~11 GB a
  day. ~40 GB free.

**Steps:**
1. On a PC with the project: `make_deploy_package.bat C:\ATCS_Vissim` (copies code, config, junction data, OSM cache,
   docs; not `_archive`, runs, logs, `.venv`, `.git` or `.env`).
2. Copy that folder to the Vissim PC's local disk.
3. On the Vissim PC, in that folder: `setup_windows.bat` — creates `.venv`, installs `pika`, creates `.env` from
   `.env.example` and opens it in Notepad: set `RABBITMQ_PASS` (and `VISSIM_LICENSE=full` on a full licence), save,
   close. It then runs the check.
4. Check: `.venv\Scripts\python.exe vissim_queue_worker.py --check` — every line `[OK]`, then each queue with its
   waiting messages and consumers, then `RabbitMQ OK`.
5. Start: `start_worker_background.bat`. Autostart at logon: `install_autostart.bat`.

**Windows settings for unattended running** [V] (README):
* No sleep: `powercfg /change standby-timeout-ac 0` and `powercfg /change hibernate-timeout-ac 0`.
* Automatic logon after a restart (e.g. Sysinternals Autologon), so the autostart shortcut runs.
* Windows Update active hours set to cover the ATCS peak hours, so restarts happen outside them.
* Over Remote Desktop: after disconnecting, check `worker.log` that runs still complete.

[U] Which of these settings are actually applied on the Nagpur PC was not checked in this handover (see section 18).

### 9.2 Starting, stopping, restarting the worker

| Task | How |
|---|---|
| Start in the background | `start_worker_background.bat` — opens a minimized window "ATCS Vissim worker" that runs the worker and restarts it 30 s after any exit. Starting it twice does nothing (exit code 3 = already running). Log: `vissim_models\_queue\worker.log` [V] |
| Start visibly (troubleshooting) | `run_vissim_queue_worker.bat` — runs `--check`, then the worker in a visible window [V] |
| Start by hand | `.venv\Scripts\python.exe vissim_queue_worker.py` (Ctrl+C to stop) [V] |
| **Stop** | close the minimized "ATCS Vissim worker" window (this ends the restart loop), or end its `python.exe` and then the window [V] |
| **Restart** (load new code) — used on 25 Nov | end the worker's Python processes; the restart loop starts it again after 30 s: |

```powershell
Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object { $_.CommandLine -like '*vissim_queue_worker*' } | ForEach-Object { "stopping PID $($_.ProcessId)"; Stop-Process -Id $_.ProcessId -Force }
```

Wait one full minute, then confirm it is back:

```powershell
Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object { $_.CommandLine -like '*vissim_queue_worker*' } | Select-Object ProcessId, CreationDate
Get-Content vissim_models\_queue\worker.log -Tail 8
```

The log should end with `READY - waiting on 'vissim_simulation_request', 'simulation_data', 'simulation_scenario',
'simulation-forecast', 'forecast-request'`. [V] (output pasted from the Nagpur PC, 24 and 25 Nov)

Autostart: `install_autostart.bat` creates `ATCS Vissim worker.lnk` in the user's Startup folder;
`install_autostart.bat --remove` deletes it. [V]

### 9.3 Updating the code

**The documented way** [V] (README): stop the worker; on the development PC run `make_deploy_package.bat <the
Vissim PC's folder>` (it only adds and overwrites; that PC's `.env`, `.venv` and runs stay); start the worker again.

**The way it was actually done on the Nagpur PC (Nov 2026)** — copying single files over RustDesk [H] (25 Nov):
1. **Back up first**, on the Nagpur PC in the project folder:
   ```powershell
   cd "C:\Users\Pc\Desktop\ATCS_SIMULATION - VISSIM"
   Copy-Item vissim_queue_worker.py "vissim_queue_worker_backup_before_<change>.py"
   (Get-FileHash "vissim_queue_worker_backup_before_<change>.py" -Algorithm SHA256).Hash.Substring(0,12).ToLower()
   ```
   The printed fingerprint must be the version currently running.
2. Copy the new file with RustDesk → File Transfer, straight into the project folder (overwrite).
3. Check the new fingerprint (first 12 characters of SHA-256) matches the one from the development PC:
   ```powershell
   Get-ChildItem vissim_queue_worker*.py | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.Substring(0,12).ToLower(), $_.Name }
   ```
4. Restart (9.2) and check the first result (section 10.1).

Lesson learned on 24–25 Nov: **run the backup before copying**. Twice the backup command was run after RustDesk had
already overwritten the file, so the "backup" held the new code; the old version had to be recovered from an earlier
backup. [H]

Rollback: copy the backup over `vissim_queue_worker.py` and restart. Backups on the Nagpur PC as of 25 Nov 2026 [H]
(fingerprints pasted from the Nagpur PC on 25 Nov):

| File | Fingerprint | What |
|---|---|---|
| `vissim_queue_worker.py` | `bcf8a24c24a1` | running since 25 Nov 12:34 IST (junction format of 25 Nov) |
| `vissim_queue_worker_backup_before_junction_format.py` | `cc708367354c` | 24 Nov 19:49 – 25 Nov 12:34 version (the rollback) |
| `vissim_queue_worker_backup_before_queue_keys.py` | `cc708367354c` | same file |
| `vissim_queue_worker_backup_before_formats.py` | `85be1e342898` | version of 24 Nov ~18:56–19:49 |

### 9.4 Running a manual simulation (no RabbitMQ)

```powershell
# the 5 sample junctions as one 5-minute batch, exactly as the worker would
python vissim_queue_worker.py --feed periodic gpo.json lcs.json rafi.json rajrani.json ahinsa.json
# a scenario message from a file, result written to a file
python vissim_queue_worker.py --feed scenario --request vissim_scenarios\rabbitmq_style_request.json --response out.json
# forecast messages from files (one file per junction message)
python vissim_queue_worker.py --feed forecast <forecast_junction1.json> <forecast_junction2.json>
# a direct request
python vissim_queue_worker.py --request <request.json> --response <response.json>
# the scenario runner: build + run + parse in one go, results in vissim_models\<run>\results\
python vissim_scenario_runner.py all
python vissim_scenario_runner.py all --corridor ladies_gpo --scenario vissim_scenarios\green_wave_120s.json
python vissim_scenario_runner.py open vissim_models\<run folder>      # watch it in the Vissim GUI (F5)
python vissim_scenario_runner.py parse vissim_models\<run folder>     # re-read the outputs of a run
```
[V] (worker `--help` text, guide §2, §8) Each run needs Vissim and takes 1–2 minutes. Manual run folders are **not**
deleted automatically.

### 9.5 Running the SUMO engine

See section 8.1.

### 9.6 Running the priority demo

See section 8.2.

### 9.7 The Docker result receiver (Linux host 10.11.50.113 or any Docker host)

```bash
cd tools
cp .env.example .env          # set RABBITMQ_PASS; choose the queues to read
docker compose up -d --build  # restarts after a reboot; results kept in the volume vissim_results
docker compose logs -f
docker compose down           # stop
```
Then `http://<host>:8780/` lists the results, `/latest` shows the newest replay, `/api/results` gives the list as
JSON, `/<request_id>/network_editor.html` one replay, `/health` the broker connection state. Without Docker:
`pip install pika` and `python3 vissim_result_receiver.py --serve 8780` with the `RABBITMQ_*` variables set. [V]
(README, guide §8) [U] Whether the receiver is still running on 10.11.50.113: it was not reachable from the laptop
used for this handover (not on that network).

### 9.8 Licence

* The project runs on **PTV Vissim 2026 Student** (`C:\Program Files\PTV Vision\PTV Vissim 2026 (Student)`). Limits:
  network ≤ 990 m across, simulation ≤ 600 s, ≤ 10 signal controllers, no COM interface. Everything is designed
  around these limits (file-based, rotated model, Sadar link left out, 600 s runs, extrapolation). [V]
* The README and the `--check` warning say a production deployment normally needs a **full** licence and that
  Student licences are meant for study: **check the licence terms with PTV**. With a full licence set
  `VISSIM_LICENSE=full` in `.env` (or `license.type` in the config). [V] [U] who holds the Student licence and whether a
  full licence has been requested (section 14).

### 9.9 Disk clean-up

* Automatic, hourly: run and request folders older than `keep_runs_days` (3) are deleted; replay pages after 24 h;
  the log rolls over at 20 MB, 5 old files kept. A 5-minute network run leaves ~37 MB (~11 GB a day). [V]
* The worker logs `[WARN] only N GB free…` below 10 GB free. Vissim runs fail on a full disk. [V]
* Not cleaned automatically: manual runs (`vissim_models\<name>` made by the runner), the `_collect`, `_pending`,
  `_outbox` work files, `_archive`. Delete old manual runs by hand when needed. [V]


## 10. Monitoring and troubleshooting

### 10.1 How to tell the system is healthy

1. **The worker is running** (on the Vissim PC):
   `Get-CimInstance Win32_Process -Filter "name='python.exe'" | Where-Object { $_.CommandLine -like '*vissim_queue_worker*' }`
   shows two processes (the launcher and the worker). [H] (two PIDs seen on 24 and 25 Nov)
2. **The log shows a result every 5 minutes.** `Get-Content vissim_models\_queue\worker.log -Tail 40` shows, for each
   batch, lines like `RESULT junction-performance … COMPLETED -> 'junction_performance_queue'` and
   `RESULT corridor-performance … COMPLETED`, and for forecasts
   `RESULT forecast-simulation 2026-11-25 14:30:00 corridor <id> COMPLETED -> 'forecast-response' (1.8 KB)`. [V] (log
   lines pasted from the Nagpur PC on 25 Nov)
3. **The newest finished batch has five junctions:**
   ```powershell
   $d = Get-ChildItem vissim_models\_queue -Directory -Filter "periodic_*" | Where-Object { Test-Path "$($_.FullName)\response.json" } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
   $d.Name
   ```
   then read `$d\response.json` (the command used on 25 Nov prints one line per junction with pcu, capacity, v/c and
   LOS; see appendix A.3). Fewer than 5 junctions usually means the ATCS did not send some junctions' data. [V]
4. **The ATCS app updates**: Monitoring → Live Status shows the latest 5-minute window; Analytics → Performance shows
   new records. [V] (checked 24–25 Nov)
5. **Data quality** in the junction messages: `boundary_match_pct` close to 100 (simulated vs recorded vehicles at
   model edges). [V]
6. **Disk**: `--check` prints free space; the log warns below 10 GB. [V]
7. **Broker**: `python vissim_queue_worker.py --check` lists each queue with waiting messages and consumers. A growing
   number of waiting messages on an input queue means the worker is not reading it. [V]

### 10.2 Where the logs are

| Log | Where | What |
|---|---|---|
| `worker.log` (+ `.1`…`.5`) | `vissim_models\_queue\` on the Vissim PC | everything the worker does: messages in, batches, warnings, results out, restarts [V] |
| `runner.log` | `vissim_models\_queue\<request id>\` | the full output of one build → Vissim → parse run [V] |
| `request.json`, `response.json` | same folder | what came in and what went out [V] |
| `*.err` | `vissim_models\<run>\` | Vissim's own errors and warnings for that run [V] |
| `results\report.html` | `vissim_models\<run>\results\` | per-stage results, input checks, notes on unreliable values [V] |
| `docker compose logs` | receiver host | the result receiver [V] |

The Nagpur PC's Windows clock is set to a **Pacific time zone**, so file times and the restart-loop lines in
`worker.log` (e.g. `[Tue 11/24/2026 23:04:12.45] worker stopped - exit code -1 - restarting in 30 s`) are 13.5 hours
behind IST, while the worker's own lines are in IST. [H] (seen 24–25 Nov)

### 10.3 Known problems: symptom, cause, fix

| Symptom (log / result text) | Cause | Fix |
|---|---|---|
| `<junction>: could not fetch the traffic data from http://10.11.50.111:9000/atcs-simulation/…: HTTP Error 404: Not Found`; failed junction-performance for that junction | the ATCS did not upload that junction's file to the file store (Ahinsa Chowk, Oct 2026) | ATCS side: upload the file or send a `payload_url`. Nothing to fix in the worker [V] (text) [H] (Ahinsa case) |
| `payload_path '…' is not a file in the simulation folder (give a payload_url, or map its folder in … payload_path_urls)` | a `payload_path` outside the known prefix | add the prefix to `queue_worker.payload_path_urls` or ask ATCS for a `payload_url` [V] |
| `no traffic data (embed its simulation-data payload, or give payload_url)`, `'stage_timing' is missing or empty`, `no vehicles ('vehicle_count' / 'vehicle_info' is empty)` | incomplete message from ATCS | ATCS side [V] |
| `no <mode> data from <junctions> (…): simulated without …` | some junctions did not send data for that period within `collect_wait_s` | normal when the ATCS misses a junction; persistent gaps → ask ATCS (e.g. Raja Rani and Ladies Club missing 18:35–19:05 on 24 Nov while in ATCS mode) [V] (text) [H] (case) |
| `arrived after its period had been simulated - left out` | a junction's data came in after the batch closed | normal occasionally; frequent → ATCS sends late [V] |
| failed junction-performance with `error.stage: "skipped"` | a backlog: only the newest waiting batch is simulated (`periodic_latest_only`) | normal after downtime; frequent → runs take longer than 5 minutes [V] |
| `junction 'X' taken as Y (by its ATCS junction id)` | misspelt junction name in the message ("…Sqaure") | harmless; ATCS should correct the name [V] |
| `<junction>: N % of the recorded vehicles enter the detection zone while their stage is green…` | the camera logs vehicles when they leave, not when they arrive | counts are fine; simulated delays and queues of that junction are too low. ATCS/detector side [V] |
| `<junction>: every approach has exactly N vehicles…` | placeholder data in historic-replay scenarios (e.g. 480 or 320 per approach) | do not trust that run; ATCS must send recorded counts [V] (text) [H] (480/320) |
| `Vehicle input … could not be finished completely` (in `.err`; runner prints "demand > capacity: latent queue") | more vehicles arrive than the approach can discharge, so they queue beyond the modelled road | a real oversaturation signal, not a model error; reported as `vehicles_unable_to_enter` / latent vehicles [V] |
| `N vehicles removed after waiting 60 s for a lane change` (runner) | Vissim removes vehicles stuck waiting to change lanes | a few are normal in dense traffic; many → check lane setup / turn lane discipline [V] (text) |
| `PTV Vissim error: …` in warnings | an `Error` line in the `.err` file of a run that still produced results | read the run's `.err` and `runner.log` [V] |
| `PTV Vissim produced no results (see log_tail)` | Vissim did not run (licence, dialog, path) | `vissim_scenario_runner.py open <run>` shows the Vissim message window; check the licence; check the path is short and local [V] |
| `the simulation did not finish within 1200 s` / runner "a dialog is probably waiting on screen" | a modal Vissim dialog (licence, first start, an evaluation not allowed by the Student licence) | the runner prints the dialog text; open Vissim once by hand as the worker's Windows user and clear the dialog [V] |
| `forecast.slots[i] (…) has no counts (not available)`; earlier: every forecast `available: false` | the ATCS forecast service sent slots without counts | ATCS side; no forecast result for that slot [V] (text) [H] (Oct 2026: all unavailable) |
| `no simulation-forecast received yet from …` | a forecast-request for a corridor whose junction never sent a forecast (e.g. GPO) | ATCS side [V] |
| `no signal timing recorded at <time> …` (forecast warning) | no 5-minute timing kept yet for that time of day (new PC, or first day after deployment) | resolves itself after one day of 5-minute data [V] |
| `[WARN] queue 'forecast-request' exists with other settings (… 'x-queue-type' … 'quorum' …); using it as it is` | the queue was created on the broker as a quorum queue | harmless [V] (text) [H] (seen at every start since Nov) |
| `[ERROR] RabbitMQ not reachable` / `reconnecting in N s` | broker down, network, or wrong password | the worker keeps retrying; results wait in `_outbox`; check `.env` and the network [V] |
| `[WARN] only N GB free on the disk…` | disk filling up | lower `keep_runs_days` or free space [V] |
| `--check` warns about OneDrive or a path over 150 characters | wrong install location | move to a short local folder (`make_deploy_package.bat C:\ATCS_Vissim`) [V] |
| Results arrive but ATCS pages show zeros | the backend reads a key the message no longer has (happened on 24 Nov when the first strict formats dropped keys the app used) | compare the message with `docs/samples/atcs_formats/`; agree key changes with the backend first [H] |
| ATCS pages show PCU 12× too low labelled "PCU/hr" | the page or report averages per-window PCU and labels it per hour | backend/frontend: use `demand_pcu_h` or × 3600 ÷ window [H] (bug T3-07, T6-02) |


## 11. What was done, and why (history and decisions)

### 11.1 Timeline

| Date (2026) | Work | Source |
|---|---|---|
| 29–30 Sep | Pedestrians switched off. First commit: the worker for Windows deployment. | [V] (config comment, git log) |
| 2 Oct | Running in Nagpur: worker on 10.11.50.115, receiver on 10.11.50.113. Open points sent to ATCS (Ahinsa 404, forecasts unavailable, name spelling, two ids, record size). | [V] (`docs/ATCS_HANDOVER.md`) |
| 7 Oct | **Stage-numbering bug fixed**: until then every ATCS stage sat on the wrong arm, so results from before 7 Oct are unreliable. | [H] |
| early Oct | OSM geometry, free-left slips, 3D replay, report, emissions model. | [V] (file dates) [H] |
| 22 Oct | Priority (ambulance/bus) demo. | [V] (folder date) |
| 27 Oct | Second commit: corridor measures after the first signal, HCM urban-street LOS, two-way green wave. Last commit so far. | [V] (git log) |
| Oct–Nov | Driving behaviour recalibrated (no overlapping vehicles), turn lane discipline, flow-mode warm-up. | [V] (git diff of config) |
| 8 Oct – 16 Nov | Corridor measures narrowed step by step: only vehicles that drive the whole corridor; measured after the first signal. | [H] |
| 17 Nov | SUMO engine requested (free, no 600 s / 1 km limits, own map viewer); same message format, no queue worker. | [H] |
| mid Nov | SUMO engine, frontend handoff, EVP mock data. | [V] (folder dates) |
| 19–20 Nov | Bug-sheet fixes; warm-up fix deployed on the Nagpur PC. | [V] (`Claude outputs/` names) [H] |
| 24 Nov | Per-direction vehicle mix; scaling of partly simulated scenarios; forecast signal timing from an earlier day; placeholder-data warning; corridor v/c = PCU ÷ capacity with LOS F only above 1 (bug T6-08); messages cut to the ATCS formats; forecast-vs-actual study. Deployed 18:56 and 19:49 IST. | [H] |
| 25 Nov | New junction-performance format (capacity, vehicle mix, v/c = pcu ÷ capacity). Deployed 12:34 IST. | [V] (code) [H] (deployment) |

### 11.2 Main design decisions

| Decision | Why | Rejected alternative |
|---|---|---|
| File-based Vissim batch runs | the Student licence has no COM interface | COM automation (needs a full licence) [V] |
| Replay recorded vehicles (`continuous`) | the most faithful reproduction of the 5 minutes | random flows (used only for forecasts, which have counts only) [V] |
| Fit turning shares to the next junction's counts | no turning counts exist | fixed 18/65/17 shares (gave wrong counts inside the network) [V] |
| `exact` mode kept optional | exact per-approach counts but no end-to-end corridor trips | as default [V] |
| Capacity from width (Indo-HCM 2017) | the Indian standard; no field saturation flows | discharge measured in Vissim (older method, still described in the guide) [V] |
| PCU in the message window plus separate per-hour keys | the ATCS formats and screens use the window; reports need hourly | per hour only (caused confusion earlier) [H] |
| One v/c everywhere = PCU ÷ capacity (incl. free-left), LOS F only above 1 | the dashboard showed LOS and v/c that contradicted each other | signal v/c excluding free-left in some places [H] |
| Corridor LOS from HCM urban street (speed % of free flow) | a corridor's quality is about travel speed | junction delay LOS [V] |
| Forecast signal timing from the same time on an earlier day | plans change at fixed times; the message's timing is 2 h old | the message's own timing [V] |
| Only the newest waiting 5-minute batch | results must stay current | process a backlog in order [V] |
| Extrapolate long scenarios | Student licence: 600 s per run | report only the simulated 7 minutes [V] |
| Messages restricted to the ATCS format keys (24–25 Nov) | requested by the backend team | the long formats (still used for direct requests) [H] |
| Pedestrians off | no pedestrian counts in the data | an assumed 100 pedestrians/h [V] |
| A second engine, SUMO | no licence limits | — (kept experimental) [V] |

### 11.3 Bugs found and fixed (selection)

* Monitoring page showed zeros after the first strict formats dropped keys the app read → keys restored in the agreed
  formats (24 Nov). [H]
* Corridor LOS used v/c > 1 in one direction but not the other (T6-08) → one v/c rule (24 Nov). [H]
* Forecasts simulated with 2-hour-old signal timing → earlier-day timing (24 Nov). [H]
* Signal timing of 5-minute payloads that arrive as links was not kept for forecasts → kept after download (24 Nov). [H]
* Overlapping vehicles in the 3D replay → lateral behaviour and lane discipline (Oct–Nov). [V]
* Warm-up too short for flow mode → computed warm-up (20 Nov). [V] (config, backup folder name)

* The two-junction batches on 24 Nov came from junctions in ATCS mode sending no data (input side). [H]
* Junction messages were delivered about 10 times each because two consumers sat on each result queue (backend side). [H]

### 11.4 Tried and not kept

* Pedestrian scenarios (archived). [V]
* Satellite background image (`network.satellite_background`, off by default). [V]
* The formula-based workers and GIS dashboard (archived). [V]
* Showing Vissim's own Mercator map for the rotated 5-junction network (impossible; it drifts). [V] (guide)

## 12. Known limitations and risks

* **Student licence:** 600 s runs (≈ 440 s measured), 1 km network, intended for study use. Long scenarios are scaled,
  not simulated in full. Production use should be cleared with PTV. [V]
* **Turning shares are estimated**, so inside approaches (e.g. Raja Rani S2/S3) can differ from their cameras:
  - Raja Rani S3 was 30 % under its camera over 2 h on 24 Nov.
  - Its truck share was about 5× too high. [H]
* **Detectors that log on discharge** make delays and queues too low for that junction (a warning names it). [V]
* **Mohd Rafi ↔ Raja Rani (Sadar) link is not modelled**; both ends are model edges. [V]
* **Forecasts:**
  - Assumes the signal timing of the same time on an earlier day.
  - Emergency vehicles are counted as cars.
  - Random arrivals give about ±20 % per approach per slot.
  - No confidence band is calculated.
  - The forecast counts themselves were 1.3–2× the recorded counts on 24 Nov. [V] (mapping, config) [H] (numbers)
* **Validation done:**
  - Recorded vehicles reproduced at about 100 % at the model edges.
  - On 24 Nov, simulated forecast delay median 4.0 s vs 4.4 s actual over 23 slots.
  - Raja Rani 2-hour totals within 5–7 % of the camera counts. [H]
  - No field measurement of delay, queues or travel times has been made, so treat absolute delays as model estimates.
* **Emissions** use an assumed fleet fuel mix. [V]
* **Do not trust results** when:
  - a warning reports placeholder data, discharge-only detectors, or missing junctions;
  - a junction or corridor was not fully simulated;
  - for anything beyond the five junctions. [V]

## 13. Open issues and unfinished work

**Waiting on the ATCS / backend team:**

| Issue | Source |
|---|---|
| Ahinsa Chowk files missing from the file store (Oct) — current state unknown | [V] (handover doc) [U] (now) |
| Forecasts: missing slots, no GPO forecasts at times, counts 1.3–2× recorded, Ahinsa S2/S3 swapped | [H] |
| Junction names misspelt "Sqaure" | [V] (seen in data 17 Nov) |
| Two ids per junction between feeds | [V] |
| Scenario records stored with the traffic data four times (1.2 MB) | [V] (handover doc) [U] (now) |
| Some 5-minute periods arrive with only some junctions | [H] |
| Two consumers on each result queue (junction messages received ~10 times); Live Prediction flow line reads a different key than predicted; cycle length shown ~20 s too long; Simulation Studio rows with direction "UNKNOWN" | [H] |
| Dashboard/report issues: oldest record shown as "latest"; per-window PCU labelled "PCU/hr" (T3-07, T6-02); only 50 records loaded for 24 h; LOS card from a different period than v/c (T6-05); "Average Stops Per Vehicle" now empty | [H] |
| Historic replay sends placeholder demand (T8-02, in progress) | [H] |

**Ours, in priority order:**
1. **Commit and push** all work since 27 Oct (≈ 1 hour; review the diff first). Pushing to GitHub failed earlier with HTTP 403 (no write access), so get access first. [V] (uncommitted) [H] (403)
2. **Compare the Nagpur `vissim_config.json`** with the repository copy and settle one version (≈ 2 hours). [H]
3. Decide the licence: full PTV licence or written OK for Student use (owner's decision). [V]
4. Improve inside-approach counts (e.g. Raja Rani S3) — use measured downstream counts for corridor PCU, or turning
   counts if the ATCS can provide them (≈ 3–5 days; see `docs/CORRIDOR_PCU_HANDOFF.md`). [H]
5. Update the stale docs (≈ 2 hours) [V]:
   - section 5 of the integration guide still describes the old capacity method;
   - the README and `tools/.env.example` still say replays are kept 2 h (the config now says 24 h);
   - `make_deploy_package.bat` now also copies `priority_demo` (with its `.venv`), `sumo_sim/runs`, the EVP data, `Claude outputs` and the stray `report.html`, so the package is far larger than the "~4 MB" the README states. Add exclusions.
5a. Remove the broker password from `_archive/` and rotate it (≈ 1 hour). [V]
6. Validate the SUMO engine or archive it (≈ 1 week). [U]

TODO / FIXME comments in the four core Python files: none (searched 25 Nov). [V]

## 14. Access, accounts and contacts

| Need | Where / who (names only, no secrets) |
|---|---|
| Broker password (`RABBITMQ_PASS`) | `.env` on the Vissim PC and `tools/.env` on the receiver host; from the broker administrator (ATCS server team) [V] |
| RustDesk access to the Nagpur PC | held by the leaving owner; **the password was shared in a chat in Nov 2026 and must be changed** [H] |
| Windows login of the Nagpur PC (user `Pc`) | IT / leaving owner [U] |
| PTV Vissim licence | Student licence installed on the Nagpur PC and the laptop; licence holder: ask the leaving owner; PTV for a full licence [U] |
| GitHub `syednhussain5/ATCS` | personal account of the leaving owner: transfer to a company account [V] |
| ATCS dashboard account | ATCS team [U] |
| Bug sheet | Google Sheet "ATCS Bug sheet" (owner: ATCS QA) [H] |
| Contacts | ATCS backend / frontend developers and testers (Kousallya, Rakesh, Sathish named as assignees in the bug sheet) [H]; broker and file store: ATCS server admin [U]; PTV: licence sales/support [U] |

**Transfer before leaving:** GitHub ownership; RustDesk access (with a new password); the Nagpur PC Windows login;
broker password handover; the uncommitted code (commit it); the laptop's `OneDrive\Documents\data` analysis files if
needed; the licence details.

## 15. A "first week" plan for the new owner

**Read, in order:** this document → `README.md` → `docs/VISSIM_INTEGRATION_GUIDE.md` §8 → `docs/CORRIDOR_PCU_HANDOFF.md`
→ `vissim_config.json` (read the comments).

**See it working:** on the Vissim PC run `vissim_queue_worker.py --check`, tail `worker.log`, run the check in A.3, open
the Monitoring page.

**Five small, safe tasks:**
1. Run `python vissim_scenario_runner.py all` on a PC with Vissim and open `results/report.html`.
2. Run `--feed periodic` with the five sample files and compare the output with `docs/samples/atcs_formats/`.
3. Open a run in the Vissim GUI (`vissim_scenario_runner.py open …`) and watch the replay.
4. Recompute a run's measures without Vissim (`python vissim_results_parser.py <run>` on a copy).
5. Commit the current code to a branch and push it.

**Do not touch without care:**
- the running worker and its config on the Nagpur PC;
- message keys (the backend depends on them);
- `driving_behavior` and `pcu_factors`;
- `junction_info.json` geometry;
- the backups on the Nagpur PC.


## 16. Glossary and file map

### 16.1 Glossary

| Term | Meaning |
|---|---|
| ATCS | Adaptive Traffic Control System: Nagpur's city system that runs the traffic signals, counts vehicles with cameras and shows the dashboard; built and run by another team. |
| Junction | A road intersection with traffic signals. This project covers five (section 2). |
| Approach | One road arm leading into a junction; traffic on it waits at one stop line. |
| Stage | In this ATCS, one green period serving one approach (S1–S4 per junction). Stage numbers are per junction, so S2 means a different road at each junction. |
| Signal group | Vissim's name for a set of signal heads that show the same colour; here one per stage. |
| Cycle | One full round of all stages of a junction (about 90–110 s in Nagpur). |
| Green / amber / red-amber | Green time of a stage; amber (yellow) 3 s; red-amber 1 s. In the ATCS data a stage's time includes its amber. |
| Offset | The time shift between the start of the cycle at one junction and at the next; it decides whether a platoon arrives on green. |
| Corridor | A chain of junctions along one main road, evaluated as a whole in both directions. |
| Direction | One way along a corridor (eastbound, westbound, northbound, southbound; codes EB, WB, NB, SB). |
| Free left | A left turn that does not wait for the signal (a slip road, or a left arrow that is green while the stage is red). India drives on the left, so left turns are the easy ones. |
| Detection zone | The area about 60 m before the stop line where the ATCS camera records each vehicle's entry time and class. |
| Window | The time span covered by one message or run (usually about 5 minutes). |
| Slot | A 5-minute period in a forecast. |
| PCU | Passenger Car Unit: a vehicle count weighted by size (car 1, two-wheeler 0.4, auto 0.5, bus/truck 1.6) so different vehicle mixes can be compared. |
| Flow | Vehicles (or PCU) per hour. |
| Saturation flow | The most vehicles (PCU) per hour of green that can cross a stop line; here from the approach width (Indo-HCM 2017). |
| Capacity | How much an approach can pass: saturation flow × green ÷ cycle. |
| v/c (degree of saturation) | Demand divided by capacity. Above 1 means more traffic arrives than can pass, so the queue grows. |
| Control delay | Extra time a vehicle loses because of the signal (slowing, waiting, speeding up), compared with a free road; seconds per vehicle. |
| Stopped delay | The part of the delay spent standing still. |
| Queue | Vehicles waiting at an approach, in metres or vehicles. |
| Stops per vehicle | How often a vehicle comes to a standstill; creeping forward in a queue is not counted again. |
| LOS | Level of Service, a grade A (best) to F (worst). For junctions it comes from the control delay (HCM signalised intersection); for corridors from the speed as a share of free-flow speed (HCM urban street), and F whenever v/c > 1. |
| HCM | Highway Capacity Manual (USA), the standard source of the LOS scales. |
| Indo-HCM 2017 | The Indian Highway Capacity Manual (CSIR-CRRI); source of the PCU factors and saturation flows. |
| IRC | Indian Roads Congress; IRC:SP:41 is used as a cross-check of saturation flow; IRC:103 for pedestrian speeds. |
| Free-flow speed | The speed drivers choose on an empty road (40 km/h default here). |
| Travel time index | Travel time ÷ free-flow travel time (1.0 = no delay). |
| Green wave | Signals timed so that a group of vehicles meets green lights one after another. **Green wave efficiency** here = % of corridor vehicles that drove from the first junction to the end without stopping. |
| Green band / bandwidth | The length of the window (seconds) in which a vehicle can drive through consecutive greens. |
| Arrivals on green | % of vehicles reaching the stop line while their signal is green. |
| Turning share / turning ratio | The share of an approach's vehicles turning left, going straight or turning right. |
| Demand mode | How vehicles are fed into Vissim: `continuous` (recorded vehicles), `exact` (recorded vehicles on every approach), `flow` (random arrivals at a volume). |
| Warm-up | Simulated time at the start of a run that is not measured, so the roads fill up first. |
| Replay mode / plan mode | Signals copied from the recording vs. a fixed-time plan defined by a scenario. |
| Scenario | A "what-if" run: recorded traffic with a different signal plan or speed. |
| Forecast | Predicted traffic counts for coming slots, sent by the ATCS forecasting service; we simulate them. |
| EVP | Emergency Vehicle Priority: giving green to ambulances and similar vehicles. |
| PTV Vissim | The commercial traffic micro-simulation software used here (each vehicle is simulated individually). |
| Wiedemann 74 | Vissim's car-following model for urban traffic; its parameters set how close vehicles follow each other. |
| Student licence | The free PTV Vissim licence for study, limited to a 1 km network, 600 s runs and 10 signal controllers. |
| `.inpx` | Vissim's network file (XML). |
| SUMO | Eclipse SUMO, a free open-source traffic simulator; the project's second engine. |
| RabbitMQ | The message broker that carries all inputs and outputs between the ATCS and the worker. |
| Queue (RabbitMQ) | A named mailbox on the broker. Not to be confused with a traffic queue. |
| MinIO / file store | The file server on 10.11.50.111:9000 where the ATCS puts its traffic data files. |
| OSM | OpenStreetMap, the free world map used for road shapes. |
| IST | India Standard Time (UTC+05:30). All ATCS times are IST. |
| Fingerprint | Here: the first 12 characters of a file's SHA-256 hash, used to check that two copies of a file are identical. |
| RustDesk | The remote-desktop tool used to reach the Nagpur Vissim PC. |


### 16.2 File map

| Path | Purpose |
|---|---|
| `vissim_queue_worker.py` | the production worker |
| `vissim_scenario_runner.py` | command line: build, run, open, parse, all, list |
| `vissim_model_builder.py` | builds the Vissim model |
| `vissim_results_parser.py` | calculates the measures from Vissim's outputs |
| `capacity_standards.py`, `vehicle_emissions.py` | capacity formula; fuel and emissions |
| `vissim_report.py`, `vissim_network_editor.py`, `vissim_visuals.py` | report, 3D replay page, 3D dressing |
| `osm_geometry.py`, `osm_junction_enrichment.py`, `map_background.py` | OpenStreetMap road shapes and checks; satellite image |
| `vissim_config.json`, `rabbitmq_config.json`, `.env.example` | settings |
| `junction_info.json`, `junction_info_enriched.json` | junction survey (source of truth) and its OSM-checked copy |
| `gpo.json`, `lcs.json`, `rafi.json`, `rajrani.json`, `ahinsa.json` | sample 5-minute inputs |
| `*.bat` | setup, start, autostart, deploy package |
| `requirements.txt` | Python package list (`pika`) |
| `docs/` | guides, samples, this document |
| `osm_cache/` | cached OSM data |
| `vissim_models/` | run folders and `_queue/` work files (not in git) |
| `vissim_scenarios/` | example scenarios |
| `tools/` | result receiver (Docker), test publisher, forecast-vs-actual |
| `sumo_sim/` | SUMO engine (experimental) |
| `priority_demo/` | ambulance/bus priority demo |
| `evp_mock_data*/` | EVP mock CSVs |
| `frontend_handoff/` | map data for the frontend team |
| `sim_ui/` | replay page template |
| `vissim_results/` | locally received results (not in git) |
| `_archive/` | old code and runs (ignore) |
| `Claude outputs/` | working backups from Nov (can be deleted) |


## 17. Appendix

### A.1 `python vissim_queue_worker.py --check` (run on 25 Nov 2026 on the development laptop) [V]

```text
checking SNH: C:\Users\Syed Noorul Hussain\OneDrive\Desktop\ATCS_SIMULATION - VISSIM
  [OK] Python 3.10.11 (…\Python310\python.exe)
  [OK] PTV Vissim C:/Program Files/PTV Vision/PTV Vissim 2026 (Student)/Exe/Vissim260.exe
  [WARN] Student licence limits (network <= 990 m, simulation <= 600 s, <= 10 signal controllers); a production deployment normally needs a full PTV Vissim licence
  [OK] results to 'vissim_simulation_response', 'junction_performance_queue', 'corridor_performance_queue', 'simulation_scenario_response', 'forecast-response'; 3D replay to 'vissim_simulation_viewer', deleted after 24 h
  [OK] junction_info.json: 5 junction(s)
  [OK] broker login 'atcs' for 10.11.50.111:5672
  [WARN] the runs are written into OneDrive (…): syncing locks the Vissim files and uploads ~11 GB a day; copy the project to a local folder (make_deploy_package.bat)
  [OK] 216 GB free; the runs of the last 3 day(s) take about 33 GB (queue_worker.keep_runs_days)
connecting to 10.11.50.111:5672 vhost '/' as 'atcs' ...
[ERROR] RabbitMQ not reachable: AMQPConnectionError: (… TCP connection attempt timed out: '10.11.50.111' …)
```
The laptop is not on the Nagpur network, hence the last line. On the Vissim PC the check continues with one line per
queue (`queue '<name>': N message(s) waiting, M consumer(s)`) and ends with `RabbitMQ OK`; exit code 0 means ready.

### A.2 `python vissim_scenario_runner.py list` (25 Nov 2026) [V]

```text
Corridors (--corridor <id>):
  ahinsa_mohd_rafi   West High Court Road: Ahinsa Chowk - Ladies Club Square - Mohd Rafi Square  [Ahinsa Chowk -> Ladies Club Square -> Mohd Rafi Square]
  ladies_gpo         Palm Road: Ladies Club Square - GPO Square  [Ladies Club Square -> GPO Square]
  raja_rani_gpo      East High Court Road: Raja Rani Square - GPO Square  [Raja Rani Square -> GPO Square]
  all                every junction in junction_info.json
Junctions:
  J1   Raja Rani Square     traffic file: rajrani.json
  J3   Ladies Club Square   traffic file: lcs.json
  J2   Mohd Rafi Square     traffic file: rafi.json
  J5   GPO Square           traffic file: gpo.json
  J4   Ahinsa Chowk         traffic file: ahinsa.json
```

### A.3 Checking the newest 5-minute result on the Vissim PC (used on 25 Nov 2026)

```powershell
$d = Get-ChildItem vissim_models\_queue -Directory -Filter "periodic_*" | Where-Object { Test-Path "$($_.FullName)\response.json" } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$d.Name
python -c "import json,sys;o=json.load(open(sys.argv[1],encoding='utf-8'));js=[m[1] for m in o if m[1]['type']=='junction-performance'];[print(m['status'],j['junction'],'| pcu',j.get('pcu'),'cap',j.get('capacity_pcu'),'vc',j.get('vc_ratio'),'los',j.get('los'),'| veh',sum((j.get('vehicle_mix') or {}).values()),'pcu_h',(j.get('overall_junction_performance') or {}).get('demand_pcu_h'),'| keys',len(j),len((j.get('stages') or [{}])[0])) for m in js for j in m.get('junctions',[])];print(len(o)-len(js),'other messages')" "$($d.FullName)\response.json"
```
Output on 25 Nov 2026 (batch of 12:35, only two junctions had sent data) [H] (pasted from the Nagpur PC):
```text
periodic_20261125_123510_ad7990
completed Raja Rani Square | pcu 314.7 cap 386.3 vc 0.81 los F | veh 495 pcu_h 3744.0 | keys 16 15
completed GPO Square | pcu 357.5 cap 430.3 vc 0.83 los E | veh 558 pcu_h 4220.0 | keys 16 15
1 other messages
```

### A.4 File fingerprints (first 12 characters of SHA-256)

```powershell
Get-ChildItem vissim_*.py, vissim_config.json | ForEach-Object { "{0}  {1}" -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.Substring(0,12).ToLower(), $_.Name }
```
On this laptop, 25 Nov 2026 [V]: `vissim_queue_worker.py` bcf8a24c24a1, `vissim_model_builder.py` 602029186a25,
`vissim_results_parser.py` 46c3ade21421, `vissim_scenario_runner.py` a43accea2ca1, `vissim_config.json` 86afd1946fd4,
`rabbitmq_config.json` bb71c72d223c, `junction_info.json` c3722391ebdf. On the Nagpur PC on 24 Nov the parser and builder
had the same fingerprints; the worker has matched since 25 Nov 12:34; `vissim_config.json` differed (`c0a8e2d92274`). [H]

### A.5 Queue names

| Direction | Queue | Config key (`rabbitmq_config.json`) | `.env` override |
|---|---|---|---|
| in | `simulation_data` | `simulation_data_input` | `RABBITMQ_SIMULATION_DATA_QUEUE` |
| in | `simulation_scenario` | `simulation_scenario_input` | `RABBITMQ_SIMULATION_SCENARIO_QUEUE` |
| in | `simulation-forecast` | `simulation_forecast_input` | `RABBITMQ_SIMULATION_FORECAST_QUEUE` |
| in | `forecast-request` | `forecast_request_input` | `RABBITMQ_FORECAST_REQUEST_QUEUE` |
| in | `vissim_simulation_request` | `vissim_request_input` | `RABBITMQ_VISSIM_REQUEST_QUEUE` |
| out | `junction_performance_queue` | `junction_performance_output` | `RABBITMQ_JUNCTION_PERFORMANCE_QUEUE` |
| out | `corridor_performance_queue` | `corridor_performance_output` | `RABBITMQ_CORRIDOR_PERFORMANCE_QUEUE` |
| out | `simulation_scenario_response` | `simulation_scenario_response` | `RABBITMQ_SIMULATION_SCENARIO_RESPONSE_QUEUE` |
| out | `forecast-response` | `simulation_forecast_output` | `RABBITMQ_SIMULATION_FORECAST_RESPONSE_QUEUE` |
| out | `vissim_simulation_response` | `vissim_response_output` | `RABBITMQ_VISSIM_RESPONSE_QUEUE` |
| out | `vissim_simulation_viewer` | `vissim_viewer_output` | `RABBITMQ_VISSIM_VIEWER_QUEUE` |

All on broker `10.11.50.111:5672`, virtual host `/`, default exchange (routing key = queue name). [V]

### A.6 Index of sample message files

| File | Kind |
|---|---|
| `gpo.json`, `lcs.json`, `rafi.json`, `rajrani.json`, `ahinsa.json` (root) | input: `simulation-data`, one per junction (17 Sep 2026) |
| `vissim_scenarios/rabbitmq_style_request.json` | input: a `simulation-scenario` in the ATCS format |
| `vissim_scenarios/green_wave_120s.json`, `peak_demand_plus20.json` | input: scenario files for the scenario runner (plan mode, +20 % demand) |
| `docs/samples/atcs_formats/*.json` | output: the four current ATCS formats |
| `docs/samples/*_queue.json`, `simulation_scenario_response*.json`, `forecast-response.json` | output: older long formats |
| `docs/samples/vissim_simulation_viewer.json` | output: replay message (no data) |
| `vissim_results/samples/` | results saved by the receiver (see section 8) |


## 18. Confidence and gaps

**Could not check while writing (25 Nov 2026):**
* The Nagpur PC itself: its `worker.log`, Windows settings (sleep, auto-logon, active hours), autostart shortcut,
  disk space, and its `vissim_config.json` (not reachable from the laptop). [U]
* The broker, file store and result receiver (`10.11.50.x` not reachable from the laptop). [U]
* Whether GitHub has anything beyond the two local commits (no upstream tracking configured). [U]
* Both background research passes finished and are folded in. The full dated history (743 lines, each item with its session and date) is in `docs/kt_assets/history_findings.md`.

* Still unclear from history: the reason for the warm-up length; whether auto-logon and the time-zone change were ever applied; whether the receiver was rebuilt after 2 Oct.

**Everything marked [U]** in sections 3, 8, 12, 13 and 14 — chiefly ownership, access and the receiver's state.

**Questions the leaving owner must answer in person:**
1. Is the RustDesk PC the same machine as `10.11.50.115`? Who owns it, and what is its Windows login?
2. Who is the broker / file-store administrator, and who holds the `atcs` password?
3. Is the result receiver on `10.11.50.113` still running, and who has SSH/Docker access?
4. Whose name is the Vissim Student licence in? Has a full licence been discussed with PTV or the client?
5. What differs in the Nagpur `vissim_config.json`, and which version is correct?
6. Which uncommitted changes should be committed? Is the GitHub repository private, and who will own it?
7. Who is the contact in the ATCS team for message-format changes, and for the forecast service?
8. Status of Ahinsa Chowk data and of the open dashboard bugs (T3-07, T6-02, T6-05, T8-02, T8-07)?
9. Is the SUMO engine meant to continue, and was the priority/EVP work delivered to anyone?
10. Which Windows settings were applied on the Nagpur PC (no sleep, auto-logon, update hours)?


