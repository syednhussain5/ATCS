# Nagpur ATCS – PTV Vissim simulation

Every ATCS simulation input arrives over RabbitMQ and is simulated in PTV Vissim by one background worker.
The results go back over RabbitMQ: a JSON of the metrics, a self-contained 3D visualization page and a report.

| Feed | ATCS input queue | Response queue |
| :--- | :--- | :--- |
| 5-minute data (per junction, collected into one network run) | `simulation_data` | `vissim_simulation_response` |
| Scenario | `simulation_scenario` | `simulation_scenario_response` |
| Forecast (per junction, collected per forecast slot) | `simulation-forecast` | `forecast-response` |
| Direct Vissim request | `vissim_simulation_request` | `vissim_simulation_response` |

## Deploy on a Windows PC

**The Vissim PC needs**: Windows 10/11; PTV Vissim installed and licensed, and opened once by the Windows user that runs
the worker (activation and first-start dialogs would otherwise block the batch runs); Python 3.10+ from python.org
("Add python.exe to PATH"); access to the RabbitMQ broker (port 5672); a local disk, not OneDrive, with ~40 GB free.

1. On the development PC, make the package (code and data, ~4 MB; no `_archive`, runs, logs or `.env`):
   ```bat
   make_deploy_package.bat C:\ATCS_Vissim
   ```
2. Copy the folder to a local disk of the Vissim PC and run there:
   ```bat
   setup_windows.bat            & rem .venv + pika; creates .env (set RABBITMQ_PASS); checks Vissim, licence, broker, disk
   start_worker_background.bat  & rem minimized, restarts on exit; log: vissim_models\_queue\worker.log
   install_autostart.bat        & rem start it at every logon (install_autostart.bat --remove)
   ```
   `run_vissim_queue_worker.bat` runs the check and then the worker in a visible window instead (troubleshooting).
3. Keep the PC able to run it unattended: Vissim opens a window for every run, so the worker needs a logged-in desktop
   session (a locked screen is fine; logging off stops it).
   * no sleep: `powercfg /change standby-timeout-ac 0` and `powercfg /change hibernate-timeout-ac 0`
   * automatic logon after a restart (Windows auto-logon, e.g. Sysinternals Autologon), so the autostart runs
   * Windows Update restarts outside the ATCS peak hours (Settings → Windows Update → Active hours)
   * over Remote Desktop: after disconnecting, check in `worker.log` that runs still complete
4. Updating: close the minimized "ATCS Vissim worker" window, run `make_deploy_package.bat` into the same folder (it
   only adds and overwrites files: that PC's `.env`, `.venv` and runs stay), start the worker again.

| Setting | Where |
| :--- | :--- |
| Broker host and login | `.env` of the Vissim PC: `RABBITMQ_HOST`, `RABBITMQ_USER`, `RABBITMQ_PASS` (the password is kept nowhere else) |
| This PC's Vissim | `.env`: `VISSIM_LICENSE=full` on a full licence; `VISSIM_EXE` / `VISSIM_DEFAULTS_INPX` only if Vissim is not found under `C:\Program Files\PTV Vision` |
| Disk | `vissim_config.json` → `queue_worker.keep_runs_days` (3): older runs are deleted hourly. A 5-minute network run leaves ~37 MB, ~11 GB a day |
| Log | `queue_worker.log_max_mb` / `log_files_kept`: `worker.log` rolled over at 20 MB, 5 old files kept |

**Licence**: the default settings are for the PTV Vissim Student licence (network ≤ 990 m, ≤ 600 s, ≤ 10 signal
controllers). Student licences are meant for study, so check the licence terms with PTV and use a full licence
(`VISSIM_LICENSE=full`) for the production worker.

## Layout

| Path | What |
| :--- | :--- |
| `vissim_queue_worker.py` | **The pipeline**: consumes the feeds, collects per-junction messages, runs Vissim, publishes the results |
| `vissim_scenario_runner.py` | Manual CLI: `all`, `build`, `run`, `open`, `parse`, `list` |
| `vissim_model_builder.py`, `vissim_visuals.py`, `osm_geometry.py`, `osm_junction_enrichment.py`, `map_background.py` | Build the Vissim network (`.inpx`) from the junction info + ATCS data |
| `vissim_results_parser.py`, `capacity_standards.py` | Vissim outputs → junction / stage / corridor metrics (capacity from road width, Indo-HCM 2017; everything else measured) |
| `vissim_report.py`, `vissim_network_editor.py`, `sim_ui/` | `report.html` and the 3D viewer page |
| `vissim_config.json` | Vissim path, licence limits, calibration, corridors, `queue_worker` settings (feeds, demand mode, waits, runs kept, log size) |
| `rabbitmq_config.json` | Broker address and queue names (no password) |
| `.env` (template `.env.example`) | This PC: broker login, Vissim licence / path. Not in git, not in the deploy package |
| `setup_windows.bat`, `make_deploy_package.bat` | Set up the Vissim PC; copy a clean package for it |
| `start_worker_background.bat`, `install_autostart.bat`, `run_vissim_queue_worker.bat` | Run the worker: minimized with restarts, at every logon, or in a window |
| `junction_info.json` (+ `_enriched`), `osm_cache/` | Junction geometry, free-left slips, OSM data |
| `rafi.json`, `lcs.json`, `rajrani.json`, `gpo.json`, `ahinsa.json` | Sample ATCS 5-minute data (tests, manual runs) |
| `vissim_scenarios/` | Example scenarios |
| `tools/` | `vissim_request_publisher.py` (test sender), `vissim_result_receiver.py` (viewing machine, Linux or any OS) |
| `vissim_models/` | Run folders (`5min_…`, `scenario_…`, `forecast_…`, `rmq_…`, deleted after `keep_runs_days`) and `_queue/` (worker state, `worker.log`) |
| `docs/` | Integration guide (message formats: section 8), metrics notes |
| `_archive/` | Removed: old formula-based workers, GIS dashboard, local web UI, Docker setup, one-off scripts, old runs |
