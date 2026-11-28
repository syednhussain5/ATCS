# Nagpur ATCS – Eclipse SUMO simulation

A second simulation engine next to the PTV Vissim pipeline: the same ATCS inputs are simulated in
[Eclipse SUMO](https://eclipse.dev/sumo/) (open source, no licence, no network-size or duration limits). The results
come out in the same key names as the Vissim messages, and each run gets its own map-based replay page. The Vissim
code is not changed. The package reads `junction_info.json`, `osm_cache/`, `osm_geometry.py`,
`capacity_standards.py`, `vehicle_emissions.py`, and the `corridors` / `emissions` / `capacity` / `queue_worker`
sections of `vissim_config.json`. To read ATCS scenario, forecast and request messages it calls the Vissim worker's
own input functions (`vissim_queue_worker.py`, read-only), so both engines accept exactly the same input. That needs
only the Python files, not Vissim itself.

## Install

```bat
sumo_sim\setup_sumo.bat
```

This runs `pip install -r sumo_sim/requirements.txt`, which installs the official `eclipse-sumo` 1.24 wheel (sumo,
sumo-gui, netconvert) and TraCI. If SUMO is installed some other way, `SUMO_HOME` is used instead.

## Run

Each ATCS feed of the Vissim worker is supported and answered with the same messages:

| Feed (`--feed`) | Input | Response messages (`responses/<queue>/`) | Demand |
| :--- | :--- | :--- | :--- |
| `periodic` (default) | one `simulation-data` file per junction | `junction-performance` per junction, `corridor-performance` per corridor | recorded vehicles (`continuous`) |
| `scenario` | `simulation_scenario` message (`--request`) | `simulation-ack` per junction + `scenario-simulation` | recorded vehicles (`continuous`), scenario signal plan / scaling |
| `forecast` | one `simulation-forecast` file per junction | `forecast-simulation` per corridor (failed when a junction's forecast is missing) | random arrivals at the forecast volumes (`flow`) |
| `forecast_request` | backend `forecast-request` (`--request`) + the latest forecast of each junction (`--forecasts`) | `forecast-response` | `flow` |
| `request` | `vissim-simulation-request` (`--request`) | `vissim-simulation-result` | per request |

```bat
python -m sumo_sim.run rafi.json lcs.json rajrani.json gpo.json ahinsa.json --open
python -m sumo_sim.run --mode exact gpo.json rajrani.json      & rem only these two junctions
python -m sumo_sim.run --gui rafi.json                          & rem also watch it in sumo-gui
python -m sumo_sim.run --feed scenario --request vissim_scenariosabbitmq_style_request.json
python -m sumo_sim.run --feed scenario --request sumo_sim\samples\inputs\scenario_green_wave.json
python -m sumo_sim.run --feed forecast sumo_sim\samples\inputsorecast_gpo.json sumo_sim\samples\inputsorecast_lcs.json
python -m sumo_sim.run --feed forecast_request --request sumo_sim\samples\inputsorecast_request.json --forecasts sumo_sim\samples\inputsorecast_gpo.json sumo_sim\samples\inputsorecast_lcs.json
```

**Scenarios** (as the Vissim worker; section 4 of the integration guide):
* `common_cycle_time_s`, `junction_strategies[].offset_s` or `junctions[].offset_s` / `cycle_time_s` switch to a
  fixed-time plan. `signal_plan` sets `green_splits` (`observed` recorded averages, `webster` from the recorded PCU
  flows and the Indo-HCM saturation flow, or `green_splits_s` in seconds), `stage_order`, `offsets_s` and
  `coordination.route`. The route gets green-wave offsets: one-way, or by default a 1 s search for the widest band
  in both directions.
* `demand` sets `global_scale`, `junction_scale`, `stage_scale` and `turning_ratios` (fixed shares that are not
  fitted).
* `target_speed_kmh` (and per junction in `junctions[]`) sets the free-flow speed on the approaches.
* `simulation.random_seed` and `warmup_s` are applied too.
* The scenario's `corridor_id` decides the network; junctions it sends outside that network are left out, with a
  warning. SUMO has no Student-licence limit, so a 1-hour scenario is simulated in full.

**Forecasts**: the slot simulated, its scaling to the signal-timing window, and the missing-data rules all come from
the Vissim worker: `queue_worker.forecast_slot`, and the farthest slot that every junction has counts for. Vehicles
arrive at random at each approach's forecast hourly volume and class mix.

| Input | Used for |
| :--- | :--- |
| `junction_info.json` (+ `_enriched`) | junction centres, one arm per stage: lanes, width, median, free-left, the roads between junctions |
| `osm_cache/network_roads.json` | real road alignment (the roads follow OpenStreetMap, so they sit on the satellite image) |
| ATCS `simulation-data` per junction | `stage_timing` → signal program stage by stage as recorded; `vehicle_count` → one SUMO vehicle per recorded vehicle (class, zone entry time) |

Run folder `sumo_sim/runs/<run_id>/`:

| File | What |
| :--- | :--- |
| `viewer.html` | self-contained replay page (map, vehicles, signals, queues, KPIs). Embed it with an `<iframe>` or send it like the Vissim viewer page |
| `responses/<queue>/*.json` | every message the run answers with, one file each, in the folder of its result queue (`junction_performance_queue`, `corridor_performance_queue`, `simulation_scenario_response`, `forecast-response`, `vissim_simulation_response`), exactly as the Vissim worker publishes them; failed ones start with `failed_` |
| `results.json` | the direct-request result (`vissim-simulation-result`): network, every junction and corridor in one message |
| `net.net.xml`, `routes.rou.xml`, `tls.add.xml` | the SUMO model: `sumo-gui -n net.net.xml -r routes.rou.xml -a tls.add.xml` |
| `network.json`, `demand.json` | arms, movements, signal plans (scenario: cycle, offsets, stage windows), fitted turning shares, time alignment, scenario notes |

A run of the 5 sample junctions takes about 1 minute.

## How it works

1. **Network** (`network.py`): each junction becomes one signalised node. Each stage becomes an arm, using the OSM
   road for 250 m, or the OSM road to the neighbouring junction, split at its middle by a hand-over node. Traffic is
   left-hand. Lefts go from the kerb lane, rights from the median lane and through from all lanes. A free-left is a
   permanently green, yielding movement. Built with `netconvert`.
2. **Signals and demand** (`demand.py`): junction windows recorded minutes apart are shifted by whole cycles so they
   overlap. Each junction runs its recorded stages (green, 3 s amber, 1 s all-red), with its average cycle before
   and after the window. Each recorded vehicle passes the ATCS zone (60 m before the stop line) at its recorded time.
   The warm-up replays the end of the window, so queues already exist when measuring starts.
   * `continuous` (default): vehicles enter at the boundary approaches and drive from junction to junction. Turning
     shares are fitted within realistic bounds so each downstream approach gets its recorded count. Any shortfall
     enters mid-block, and any surplus turns off mid-block.
   * `exact`: every approach gets exactly its recorded vehicles, and vehicles leave at the mid-block hand-over point.
3. **Simulation** (`simulate.py`, TraCI, 0.5 s steps): uses SUMO's sub-lane model, so two-wheelers filter between
   cars. Every step records each vehicle's position, heading and speed. It also measures delay, stops and stopped
   time per approach, the back of queue every second, and fuel/CO₂/CO/HC/NOx/PM with the Indian emission model.
4. **KPIs and messages** (`kpis.py`): the result messages have **exactly the format of the Vissim worker**. Every
   key, its order and nesting follow `vissim_queue_worker.Metrics`, and the definitions follow
   `docs/VISSIM_INTEGRATION_GUIDE.md` section 8. The values are measured the same way as `vissim_results_parser.py`
   does, on the SUMO vehicle records:
   * control delay, stops (re-armed above 10 km/h) and standstill, measured from the vehicle's release at the network
     boundary
   * arrivals on green from the unimpeded stop-line arrival time, platoon ratio and HCM arrival type
   * cycle failures, green utilisation, the measured saturated discharge, and Indo-HCM capacity and v/c
   * queues, including the vehicles waiting beyond the model edge
   * the free-left slip block
   * corridors: the corridor's own vehicles junction by junction, after the first signal and end to end, p95 /
     buffer / planning time, green wave, and per-road progression (offsets and green band) and queue storage
   * data quality (boundary / internal match) and the same data warnings
   The only differences are in values that describe the engine. `simulated_saturation_flow_pcu_h` is SUMO's discharge
   rate, and `vehicles_removed_lane_change` counts SUMO teleports. The `type` of `results.json` stays
   `vissim-simulation-result`, so consumers need no change.

**Calibration** (`sumo_config.json` → `vehicle_types`): short headways and gaps for Indian mixed traffic, and the
amber is used as green. On the sample data, 87 % (`exact`) / 83 % (`continuous`) of the recorded vehicles reach their
ATCS zone inside the window. The remaining misses are approaches where the recorded flow is above what the road
width can discharge (Raja Rani S1/S2, Mohd Rafi S2).

## The replay page

* Basemaps: **Google Maps** (satellite, satellite + labels, clean road map, dark) when a Google Maps JavaScript API key
  is set in `sumo_config.json` → `viewer.google_maps_api_key` or in the `GOOGLE_MAPS_API_KEY` environment variable.
  Without a key (or if Google rejects it), the page uses Esri World Imagery satellite and Carto light / street / dark
  maps.
* The road model is drawn on the map (asphalt, lane lines, centre line, stop lines, zebras). Vehicles are drawn to
  scale by class (cars, two-wheelers with riders, autos, buses, trucks) with brake lights. Each stop line has a signal
  head and an Indian-style countdown. Queues show as red strips with "m · veh" badges.
* Panel: network KPIs, junction cards (LOS, delay, v/c, queue), a stage table with live signal state and back-of-queue
  charts, and corridors. The player has 0.5×–16× speed, and the signal timeline of the selected junction doubles as
  the scrubber (Space = play / pause, ← → = ±10 s).
* Click a vehicle for its class, origin and speed, and to follow it. Click a junction label to zoom in.

Example responses of every feed are in `samples/`, and example inputs in `samples/inputs/`. The forecast inputs are
built in the ATCS `simulation-forecast` format from the stored GPO forecast slot and the recorded Ladies Club counts.

## Not covered yet

* **RabbitMQ worker**: the RabbitMQ worker still runs Vissim. `sumo_sim.run.run_feed(feed, raw=..., files=...)` takes
  the same messages and returns the response messages and the replay page, so a SUMO worker only has to connect
  that to the queues. That also covers the forecast cache behind forecast-requests (the latest forecast of each
  junction) and its instant replies from kept results.
* **Pedestrians**: not simulated (also switched off in the Vissim settings).
