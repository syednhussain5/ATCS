# PTV Vissim results for the ATCS developers

Status on 2 October 2026: running. The Vissim worker on the Windows PC **10.11.50.115** reads the ATCS inputs from
RabbitMQ, simulates every 5-minute period in PTV Vissim and publishes the results. The result receiver on the Linux PC
**10.11.50.113** serves the 3D replay of every run.

## Broker

RabbitMQ `10.11.50.111:5672`, virtual host `/`, user `atcs` (the password comes from the broker admin; it is not in
this document). Messages use the default exchange: routing key = queue name.

## Inputs: ATCS -> Vissim worker

The Vissim worker must be the only reader of these four queues (RabbitMQ gives each message to one reader).

| Queue | Message | What the worker needs |
| :--- | :--- | :--- |
| `simulation_data` | `simulation-data`, one per junction and 5-minute window | `window_start` / `window_end` and the data embedded, or a `payload_url` the Vissim PC can download. A `payload_path` is downloaded from the file store as `http://10.11.50.111:9000/atcs-simulation/<path after /data/simulation/>` |
| `simulation_scenario` | `simulation-scenario` | `scenario_id`, `run_id`, `corridor_id`, `common_cycle_time_s`, `target_speed_kmh`, and per junction in `junctions[]`: the data (embedded or `payload_url`), `offset_s`, `cycle_time_s`, `target_speed_kmh` |
| `simulation-forecast` | `simulation-forecast`, one per junction, listing the coming slots | `forecast.slots[]`: per slot `slot_id`, `slot_start` / `slot_end` (epoch ms), `available: true` and `vehicle_count` per stage and vehicle class; `stage.stage_timing`, the latest signal timing. The worker simulates the last slot, the farthest ahead (21:25–21:30 for a message starting 19:30; `queue_worker.forecast_slot`), with the latest signal timing, and groups the junctions by its `slot_id`; `forecast.vehicle_count` beside the list (the total of all slots) is not used |
| `vissim_simulation_request` | `vissim-simulation-request` | direct test requests |

## Outputs: Vissim worker -> ATCS

| Queue | Message `type` | When | One message per | Sample |
| :--- | :--- | :--- | :--- | :--- |
| `junction_performance_queue` | `junction-performance` | every 5-minute period, about 1.5 min after it ends | junction | `samples/junction_performance_queue.json` |
| `corridor_performance_queue` | `corridor-performance` | every 5-minute period | corridor | `samples/corridor_performance_queue.json` |
| `simulation_scenario_response` | `scenario-simulation` | every scenario | scenario | `samples/simulation_scenario_response.json` |
| `forecast-response` | `forecast-simulation` | every forecast slot | corridor (3 per slot; `failed` for a corridor whose junctions did not all send the slot) | `samples/forecast-response.json` |
| `vissim_simulation_response` | `vissim-simulation-result` | every direct request | request | same blocks as a scenario |
| `vissim_simulation_viewer` | `vissim-simulation-viewer` | every run | run: 3D replay HTML (gzip + base64) with `request_id`, `corridor_id` and `corridors`, deleted after 24 h | `samples/vissim_simulation_viewer.json` |

`vissim_simulation_viewer` and `vissim_simulation_response` are read by the result receiver on 10.11.50.113. Do not
read them from the ATCS application as well: use the receiver's web pages (below) instead.

Corridor ids in `corridor_id`: `e2239407-5868-4973-9427-a00019902875` Palm Road (Ladies Club Square - GPO Square),
`4e2b50ab-51f5-4a5c-be35-b32816d52cf1` East High Court Road (Raja Rani Square - GPO Square),
`847e19e5-9202-4786-b599-535e634c47e7` West High Court Road (Ahinsa Chowk - Ladies Club Square - Mohd Rafi Square).

## Scenario speed

`target_speed_kmh` of a scenario is the free-flow (desired) speed of every vehicle in the run: the scenario value for
the whole network, a junction's value for the approaches of that junction. Without it the defaults apply (40 km/h).
Travel times, delays, speeds, LOS and emissions of the results follow from it. The `scenario-simulation` response
echoes `run_id` and `target_speed_kmh`. A scenario that names a corridor but sends only some of its junctions is
simulated with the junctions sent (a warning names the others; corridor results need every junction of the corridor).

Scenario length: the Vissim Student licence allows 600 s per run, warm-up included, so a 1-hour scenario (17:00–18:00)
is simulated as its first 7 to 9 minutes. The response's `window` gives the part simulated (e.g. 17:00:00–17:07:20), a
warning says so, and all values are rates per hour of that part. Each junction carries the scenario's `junction_id` and
its `junction_controller_id`.

## Message format

* JSON (UTF-8), persistent, `content_type: application/json`, `correlation_id` = the request id (5-minute runs: the
  batch id such as `periodic_20261002_152954_829acf`; scenarios: the `scenario_id`).
* `status` is `completed` with every metric of the junction / corridor / run, or `failed` with an `error`:

```json
{"type": "junction-performance", "status": "failed", "junction_id": "...", "simulation_id": "...",
 "junction": "Ahinsa Chowk", "request_id": "periodic_20261002_152954_829acf", "timestamp": "2026-10-02T15:31:17+05:30",
 "error": {"stage": "input", "message": "Ahinsa Chowk: could not fetch the traffic data from http://10.11.50.111:9000/atcs-simulation/ahinsa_chowk/2026-10-02/sim_0175_143000.json: HTTP Error 404: Not Found"},
 "warnings": []}
```

* Units are in the key names: `_s` seconds, `_m` metres, `_kmh` km/h, `_pct` percent, `_veh_h` / `_pcu_h` per hour,
  `_veh_hours` vehicle-hours, `_veh_km` vehicle-km, `_l_h` / `_kg_h` / `_g_h` litres / kg / grams per hour.
* `null` = not measurable in that window; the `notes` say why.
* Queue length uses the names of the earlier ATCS junction-performance format: `avg_queue_length` and
  `avg_queue_length_m` (the same average, metres), `max_queue_length_m`; at the junction level the average is the
  mean of its approaches' average queues.
* `stops_per_vehicle`: a stop is counted when a vehicle comes to a standstill, and again only after it has driven
  faster than 10 km/h (creeping forward in a queue is not a new stop); `stopped_delay_s` is measured on the same
  vehicles as `avg_delay_s`.
* A warning names a junction whose detector logs vehicles only while their stage is green (as they discharge, not
  when they arrive): its simulated delays and queues come out too low.
* Every key is explained in `VISSIM_INTEGRATION_GUIDE.md`, section 8.
* The samples are real messages of each queue, from a test run on recorded ATCS data of 17 September 2026. Production
  messages have the same format with today's values.

## 3D replay in the ATCS UI

Result receiver: `http://10.11.50.113:8780`

| Address | What |
| :--- | :--- |
| `/` | list of the runs |
| `/latest` | newest 3D replay |
| `/<request_id>/network_editor.html` | the replay of one run: embed it in an `<iframe>`; `request_id` is in every junction / corridor message |
| `/api/results` | the list as JSON: per run its `request_id`, `corridor_id` and `corridors` (ATCS ids), `replay_until` and the page addresses (`urls`) |
| `/health` | `{"status": "ok"}` while the receiver is connected to RabbitMQ |

Pages are kept for 24 hours. The viewing browser needs internet access for the map tiles.

## Open points on the ATCS side

1. **Ahinsa Chowk**: its 5-minute messages give only a `payload_path` on the ATCS server, and the file is not in the
   file store (404 Not Found). Upload its files to the `atcs-simulation` store like the other junctions, or send a
   `payload_url`. Until then Ahinsa Chowk gets a failed message every period and the West High Court Road corridor is
   not evaluated.
2. **Forecasts**: every `simulation-forecast` message has `forecast.available: false`, so nothing is simulated. Send
   available forecasts with `vehicle_count` per stage and class (motorcycle / two_wheeler, car, auto, bus, truck).
3. **Junction name**: scenarios name Ladies Club Square "Ladies Club Sqaure". It is matched by its id, with a warning in
   every response; correct the name.
4. **Two ids per junction**: in scenarios `junction_id` is the junction's id and `junction_controller_id` the
   controller's (Ladies Club Square `50a24db2…` / `fc687dac…`, GPO Square `4067624e…` / `0346232c…`), but the 5-minute
   data sends the controller's id as `junction_id`. The results repeat the ids of their input, so a junction appears
   with both. Match 5-minute results to scenario results on `junction_controller_id`, or send the same `junction_id` in
   both feeds.
5. **Size of the scenario record**: the `scenario-simulation` response is about 23 KB (2 junctions, 1 corridor). The
   1.2 MB of a stored scenario (3.8 MB formatted) is the scenario's own traffic data, kept four times:
   `simulation_json.payloads`, `simulation_payloads`, `metadata.simulation_json.payloads`, `metadata.simulation_payloads`
   (288 KB each). Keep it once, or only the `payload_url`s. The scenario message can also leave out `payloads`: the
   Vissim PC downloads every junction's data from its `payload_url` and does not read the embedded copy.
