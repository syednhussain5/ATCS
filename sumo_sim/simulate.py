"""
sumo_sim.simulate - runs SUMO through TraCI and measures, step by step:

  * every vehicle's position, heading and speed (the replay in the viewer)
  * per junction approach (stage): when each vehicle entered the approach road, passed the ATCS zone, crossed the
    stop line and left the junction, its delay (SUMO time loss against free speed), stopped time and stops
  * per approach every second: back of queue (m, from the stop line) and queued vehicles
  * fuel and exhaust emissions per vehicle-second with the Indian-calibrated model of vehicle_emissions.py
  * network totals: travel time, delay, distance, stops, vehicles waiting to enter, teleports
"""

import os
import sys
import math
import base64
import array

from .common import sumo_binary, sumo_home


def _traci():
    tools = os.path.join(sumo_home(), "tools")
    if tools not in sys.path:
        sys.path.append(tools)
    import traci
    import traci.constants as tc
    return traci, tc


class Recorder:
    def __init__(self, cfg, net, demand):
        self.cfg, self.net, self.dem = cfg, net, demand
        sim = cfg.get("simulation", {})
        self.step = float(sim.get("step_length_s", 0.5))
        self.q_speed = float(sim.get("queue_speed_mps", 1.4))
        self.q_gap = float(sim.get("queue_gap_m", 20.0))
        self.stop_speed = float(sim.get("stopped_speed_mps", 1.0))
        self.vlen = {k: float(v.get("length", 4.5)) for k, v in cfg.get("vehicle_types", {}).items()}
        self.vtype = {v["id"]: v["type"] for v in demand.vehicles}
        self.planned = {v["id"]: v for v in demand.vehicles}
        # approach edges -> arm and distance from the edge end to the stop line
        self.edge_arm, self.after = {}, {}
        for (n, s), a in net.arms.items():
            ins = a["in_edges"]
            for i, e in enumerate(ins):
                self.edge_arm[e] = (n, s)
                self.after[e] = sum(net.edge_length.get(x, 0.0) for x in ins[i + 1:])
        self.last_in = {a["in_edges"][-1]: k for k, a in net.arms.items()}
        self.node_junction = {j["node"]: n for n, j in net.junctions.items()}
        self.out_junction = {}
        for (n, s), a in net.arms.items():
            self.out_junction[a["out_edges"][0]] = (n, s)
        self.zone = float(cfg.get("demand", {}).get("arrival_detector_distance_m", 60.0))
        # results
        self.traj = {}          # vid -> [first step, [x dm], [y dm], [angle], [speed]]
        self.state = {}         # vid -> current approach record
        self.records = []       # finished approach passages
        self.queue = {f"{n}|{s}": [] for (n, s) in net.arms}      # per second: (t, back of queue m, queued veh)
        self.trips = {}         # vid -> network totals
        self.pending = []       # (t, vehicles waiting to enter)
        self.pending_arm = {f"{n}|{s}": [] for (n, s) in net.arms}   # per second: (t, waiting to enter at this approach)
        self.last_arm = {}
        self.exit_edges = {a["out_edges"][0]: n for (n, s), a in net.arms.items() if a["kind"] == "external"}
        self.vmax = {k: float(v.get("maxSpeed", 16.7)) for k, v in cfg.get("vehicle_types", {}).items()}
        self.teleports = 0
        self.collisions = 0
        try:
            import vehicle_emissions as VE
            self.em_model = VE.EmissionModel(cfg.get("emissions", {})) if cfg.get("emissions", {}).get("enabled", True) else None
            self.ledger = VE.EmissionLedger(self.em_model) if self.em_model else None
        except Exception:                 # emissions are optional
            self.em_model = self.ledger = None
        self.prev_speed = {}

    # ------------------------------------------------------------------
    def run(self, folder, net_file, routes, tls, gui=False):
        traci, tc = _traci()
        sim = self.cfg.get("simulation", {})
        cmd = [sumo_binary("sumo-gui" if gui else "sumo"), "-n", net_file, "-r", routes, "-a", tls,
               "--step-length", str(self.step), "--begin", "0", "--end", str(self.dem.end),
               "--seed", str(sim.get("seed", 42)), "--no-step-log", "true", "--no-warnings", "true",
               "--time-to-teleport", str(sim.get("time_to_teleport_s", 300)),
               "--ignore-junction-blocker", "20", "--collision.action", "warn",
               "--collision.check-junctions", "false", "--collision.mingap-factor", "0",
               "--max-depart-delay", "900", "--log", os.path.join(folder, "sumo.log")]
        if self.cfg.get("network", {}).get("left_hand_traffic", True):
            pass                           # the net itself is left-hand
        if float(sim.get("sublane_resolution_m", 0)) > 0:
            cmd += ["--lateral-resolution", str(sim["sublane_resolution_m"])]
        traci.start(cmd)
        try:
            for tl in self.net.tl_links:
                if traci.trafficlight.getProgram(tl) != "atcs":
                    traci.trafficlight.setProgram(tl, "atcs")
            VARS = [tc.VAR_POSITION, tc.VAR_ANGLE, tc.VAR_SPEED, tc.VAR_ROAD_ID, tc.VAR_LANEPOSITION,
                    tc.VAR_TIMELOSS, tc.VAR_DISTANCE]
            k = 0
            while True:
                traci.simulationStep()
                k += 1
                t = traci.simulation.getTime()
                for vid in traci.simulation.getDepartedIDList():
                    traci.vehicle.subscribe(vid, VARS)
                    self.trips[vid] = {"depart": t, "planned": self.planned.get(vid, {}).get("depart", t),
                                       "stops": 0, "stopped": False, "stopped_t": 0.0}
                for vid in traci.simulation.getArrivedIDList():
                    tr = self.trips.get(vid)
                    if tr:
                        tr["arrival"] = t
                    self.state.pop(vid, None)
                self.teleports += traci.simulation.getStartingTeleportNumber()
                self.collisions += traci.simulation.getCollidingVehiclesNumber()
                res = traci.vehicle.getAllSubscriptionResults()
                self._step(t, k, res, tc)
                if k % int(round(1.0 / self.step)) == 0:
                    self._queues(t, res, tc)
                    pend = traci.simulation.getPendingVehicles()
                    self.pending.append((t, len(pend)))
                    per = {}
                    for vid in pend:
                        o = self.planned.get(vid, {}).get("origin")
                        if o:
                            per[f"{o[0]}|{o[1]}"] = per.get(f"{o[0]}|{o[1]}", 0) + 1
                    for key, series in self.pending_arm.items():
                        series.append((t, per.get(key, 0)))
                if t >= self.dem.end or (t > self.dem.measure[1] and traci.simulation.getMinExpectedNumber() == 0):
                    break
            self.end_t = t
            self.in_network_at_end = len(traci.vehicle.getIDList())
        finally:
            traci.close()

    # ------------------------------------------------------------------
    def _step(self, t, k, res, tc):
        dt = self.step
        for vid, r in res.items():
            x, y = r[tc.VAR_POSITION]
            ang, spd, road = r[tc.VAR_ANGLE], r[tc.VAR_SPEED], r[tc.VAR_ROAD_ID]
            tr = self.traj.get(vid)
            if tr is None:
                tr = self.traj[vid] = [k, array.array("h"), array.array("h"), array.array("B"), array.array("B")]
            tr[1].append(max(-32767, min(32767, int(round(x * 10)))))
            tr[2].append(max(-32767, min(32767, int(round(y * 10)))))
            tr[3].append(int(round((ang % 360.0) / 360.0 * 256)) % 256)
            tr[4].append(min(255, int(round(spd * 10))))
            trip = self.trips.get(vid)
            if trip is not None:
                trip["tl"], trip["dist"] = r[tc.VAR_TIMELOSS], r[tc.VAR_DISTANCE]
                if spd < self.stop_speed:
                    trip["stopped_t"] += dt
                    if not trip["stopped"]:
                        trip["stops"] += 1
                trip["stopped"] = spd < self.stop_speed
            # approach passages
            st = self.state.get(vid)
            ex = self.out_junction.get(road)
            if st is not None and ex is not None and ex[0] == st["arm"][0]:
                st["exit"] = ex[1]
                self._close(vid, st, t, r, tc, left=True)
                del self.state[vid]
                st = None
            arm = self.edge_arm.get(road)
            if arm is not None and (st is None or st["arm"] != arm):
                if st is not None:
                    self._close(vid, st, t, r, tc, left=False)
                d_stop = self.net.edge_length.get(road, 0.0) - r[tc.VAR_LANEPOSITION] + self.after.get(road, 0.0)
                v_free = min(self.net.edges[road]["speed"], self.vmax.get(self.vtype.get(vid), 16.7))
                st = self.state[vid] = {"arm": arm, "t_in": t, "tl_in": r[tc.VAR_TIMELOSS], "stops": 0,
                                        "stopped": False, "stopped_t": 0.0, "zone_t": None, "stop_t": None,
                                        "dist_in": r[tc.VAR_DISTANCE], "d_stop_in": d_stop, "v_free": v_free,
                                        "tl_zone": None, "dist_zone": None, "tl_stop": None, "dist_stop": None}
            if st is not None:
                if spd < self.stop_speed:
                    st["stopped_t"] += dt
                    if not st["stopped"]:
                        st["stops"] += 1
                st["stopped"] = spd < self.stop_speed
                if road in self.last_in and st["zone_t"] is None:
                    if self.net.edge_length.get(road, 0) - r[tc.VAR_LANEPOSITION] <= self.zone:
                        st["zone_t"], st["tl_zone"], st["dist_zone"] = t, r[tc.VAR_TIMELOSS], r[tc.VAR_DISTANCE]
                if road.startswith(":") and st["stop_t"] is None:
                    node = road[1:].rsplit("_", 1)[0]
                    if node == self.net.junctions[st["arm"][0]]["node"]:
                        st["stop_t"], st["tl_stop"], st["dist_stop"] = t, r[tc.VAR_TIMELOSS], r[tc.VAR_DISTANCE]
            # emissions: approach, junction and its exit road to the model edge are booked to the approach
            if self.ledger is not None:
                v0 = self.prev_speed.get(vid)
                self.prev_speed[vid] = spd
                if v0 is not None:
                    vec, dist = self.em_model.step(self.vtype.get(vid, "car"), v0 * 3.6, spd * 3.6, dt)
                    if vec is not None:
                        a = st["arm"] if st is not None else None
                        key = f"{a[0]}|{a[1]}" if a else None
                        if key is None and road in self.exit_edges:
                            key = self.last_arm.get(vid) if (self.last_arm.get(vid) or "").split("|")[0] == self.exit_edges[road] else None
                        self.ledger.add(t, road, key, vec, dist, (v0 + spd) / 2 < self.em_model.standstill)

    def _close(self, vid, st, t, r, tc, left):
        rec = {"vid": vid, "cls": self.vtype.get(vid, "car"), "arm": f"{st['arm'][0]}|{st['arm'][1]}",
               "t_in": st["t_in"], "zone_t": st["zone_t"], "stop_t": st["stop_t"], "t_out": t if left else None,
               "exit": st.get("exit"), "delay": r[tc.VAR_TIMELOSS] - st["tl_in"], "stopped_t": st["stopped_t"],
               "stops": st["stops"], "dist": r[tc.VAR_DISTANCE] - st["dist_in"], "complete": left,
               "tl_in": st["tl_in"], "dist_in": st["dist_in"], "tl_zone": st["tl_zone"], "dist_zone": st["dist_zone"],
               "tl_stop": st["tl_stop"], "dist_stop": st["dist_stop"],
               "tl_out": r[tc.VAR_TIMELOSS], "dist_out": r[tc.VAR_DISTANCE],
               "d_stop_in": st["d_stop_in"], "v_free": st["v_free"]}
        self.records.append(rec)
        self.last_arm[vid] = rec["arm"]

    def _queues(self, t, res, tc):
        per = {}
        for vid, r in res.items():
            road = r[tc.VAR_ROAD_ID]
            arm = self.edge_arm.get(road)
            if arm is None:
                continue
            d = self.net.edge_length.get(road, 0.0) - r[tc.VAR_LANEPOSITION] + self.after[road]
            per.setdefault(arm, []).append((d, r[tc.VAR_SPEED], self.vlen.get(self.vtype.get(vid), 4.5)))
        for (n, s) in self.net.arms:
            vs = sorted(per.get((n, s), []))
            back, cnt, last = 0.0, 0, 0.0
            for d, spd, L in vs:
                if d - last > self.q_gap:
                    break
                last = d + L
                if spd < self.q_speed:
                    back, cnt = d + L, cnt + 1
            self.queue[f"{n}|{s}"].append((t, round(back, 1), cnt))

    # ------------------------------------------------------------------
    def stop_profile(self, vid, t0, t1, armed=True, rearm_kmh=10.0):
        """(stops, standstill s) of one vehicle between t0 and t1 from its speed every step, as the Vissim parser:
        standstill = speed 0, a stop when it comes to a standstill, and again only after it drove faster than
        rearm_kmh (creeping forward in a queue is not a new stop). None without its record."""
        tr = self.traj.get(vid)
        if tr is None or t1 is None:
            return None
        k0, spd = tr[0], tr[4]
        i0 = max(0, int(math.ceil(t0 / self.step - 1e-6)) - k0)
        i1 = min(len(spd) - 1, int(math.floor(t1 / self.step + 1e-6)) - k0)
        if i1 < i0:
            return None
        stops, still, rearm = 0, 0.0, rearm_kmh / 3.6 * 10.0
        for i in range(i0, i1 + 1):
            v = spd[i]
            if v <= 0:
                still += self.step
                if armed:
                    stops += 1
                    armed = False
            elif v > rearm:
                armed = True
        return stops, still

    def trajectories(self, every=1):
        """Packed replay: per vehicle [id, type, first step, sample count, offset] + base64 int16 x/y (dm) and
        uint8 heading / speed arrays (one sample per `every` steps)."""
        meta, xs, ys, angs, spds = [], array.array("h"), array.array("h"), array.array("B"), array.array("B")
        for vid, (k0, x, y, a, s) in self.traj.items():
            sl = slice(None, None, every)
            x, y, a, s = x[sl], y[sl], a[sl], s[sl]
            meta.append([vid, self.vtype.get(vid, "car"), round(k0 * self.step, 2), len(x), len(xs)])
            xs.extend(x)
            ys.extend(y)
            angs.extend(a)
            spds.extend(s)
        if sys.byteorder != "little":
            xs.byteswap()
            ys.byteswap()
        b64 = lambda arr: base64.b64encode(arr.tobytes()).decode("ascii")
        return {"step_s": self.step * every, "vehicles": meta, "x": b64(xs), "y": b64(ys), "a": b64(angs), "v": b64(spds)}
