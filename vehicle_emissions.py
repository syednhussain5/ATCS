"""
vehicle_emissions.py
=============================================================================
Fuel consumption and exhaust emissions of every simulated vehicle, second by second, from the PTV Vissim vehicle
record (class and speed of each vehicle every simulation second). Settings and sources: vissim_config.json
'emissions'; method: docs/VISSIM_INTEGRATION_GUIDE.md section 8.

Fuel: power-based instantaneous model (Akcelik, ARRB; the model of SIDRA INTERSECTION / SIDRA TRIP), level road:
    P_T = b1 v + b2 v^3 + M a v / 1000                     tractive power (kW)
    fuel energy rate = P_idle + (P_T + k a P_I) / eff      when P_T > 0 (P_I = M a v / 1000, inertia, a > 0)
                     = P_idle                              otherwise
  Per vehicle class (two-wheeler, car, auto, bus, truck): mass M, rolling b1 and air b2 resistance, idle fuel rate
  measured in Indian cities, and per fuel an efficiency 'eff' calibrated so that the class emits its Indian
  real-world CO2 per km on a standard drive cycle (ECE-15 urban cycle; cars: ECE-15 x 4 + EUDC up to 90 km/h,
  as the MIDC). k = beta2 / beta1 of the SIDRA passenger car (0.03 / 0.09).
CO2: fuel x India GHG Program factor per fuel.
CO, HC, NOx, PM: ARAI emission factors of the vehicle type (g/km, CPCB 2008) per kg of CO2 of the same test,
  applied to the CO2 emitted: they rise with the fuel burned while idling and accelerating.
A simulated vehicle stands for the average vehicle of its class: the class fleet mix splits its fuel into petrol,
diesel and CNG; electric vehicles emit nothing at the tailpipe.
=============================================================================
"""

from collections import defaultdict

# ECE-15 urban cycle (UN R83): (duration s, speed at its end km/h), linear in between; 195 s, 1.01 km
ECE15 = [(11, 0), (4, 15), (8, 15), (5, 0), (21, 0), (5, 15), (2, 15), (5, 32), (24, 32), (11, 0), (21, 0),
         (5, 15), (2, 15), (9, 35), (2, 35), (8, 50), (12, 50), (8, 35), (13, 35), (2, 35), (10, 0), (7, 0)]
# extra-urban cycle (EUDC) with the 90 km/h top speed of the Indian MIDC; 400 s
EUDC90 = [(20, 0), (5, 15), (2, 15), (9, 35), (2, 35), (8, 50), (2, 50), (13, 70), (50, 70), (8, 50), (69, 50),
          (13, 70), (50, 70), (35, 90), (60, 90), (16, 80), (8, 50), (10, 0), (20, 0)]
CYCLES = {"urban": ECE15, "midc": ECE15 * 4 + EUDC90}
OUT = ("petrol_l", "diesel_l", "cng_kg", "co2_kg", "co_g", "hc_g", "nox_g", "pm_g")
POLLUTANTS = ("co", "hc", "nox", "pm")
ACCEL_K = 0.03 / 0.09          # beta2 / beta1 of the SIDRA passenger car (s^2/m)
NON_MOTORISED = {610, 620, 630, 640}   # Vissim bicycles and pedelecs


def cycle_speeds(segments):
    """Speed (km/h) at every second of a drive cycle."""
    v, out = 0.0, [0.0]
    for dur, end in segments:
        for i in range(1, dur + 1):
            out.append(v + (end - v) * i / dur)
        v = float(end)
    return out


class EmissionModel:
    def __init__(self, cfg):
        self.cfg = cfg or {}
        self.fuels = self.cfg.get("fuels") or {}
        self.standstill = float(self.cfg.get("standstill_kmh", 1.0)) / 3.6
        self.classes, self.calibration = {}, {}
        for cls, c in (self.cfg.get("classes") or {}).items():
            idle_fuel = self.fuels[c["idle_fuel"]]
            idle_kw = float(c["idle_l_h"]) * idle_fuel["energy_mj"] * 1000.0 / 3600.0
            cyc = cycle_speeds(CYCLES[c.get("cycle", "urban")])
            tr = sum(self.tractive_kj(c, a, b) for a, b in zip(cyc, cyc[1:]))
            dist_km = sum((a + b) / 2 / 3.6 for a, b in zip(cyc, cyc[1:])) / 1000.0
            dur = len(cyc) - 1
            share = {f: float(s) for f, s in (c.get("fleet") or {}).items() if float(s) > 0}
            idle_v, run_v = [0.0] * len(OUT), [0.0] * len(OUT)       # per kJ of idle / tractive energy
            cal = {}
            for fuel, t in (c.get("types") or {}).items():
                f = self.fuels[fuel]
                units = float(t["co2_kg_km"]) * dist_km / f["co2_kg"]          # fuel on the cycle
                net = units * f["energy_mj"] * 1000.0 - idle_kw * dur          # kJ for driving
                lo, hi = float(self.cfg.get("min_efficiency", 0.12)), float(f.get("max_efficiency", 0.40))
                eff = min(hi, max(lo, tr / net)) if net > 0 else hi            # an engine cannot beat its maximum
                cyc_co2 = (idle_kw * dur + tr / eff) / (f["energy_mj"] * 1000.0) * f["co2_kg"] / dist_km
                cal[fuel] = {"cycle": c.get("cycle", "urban"), "target_co2_kg_km": t["co2_kg_km"],
                             "efficiency": round(eff, 3), "cycle_co2_kg_km": round(cyc_co2, 4),
                             "fleet_share": share.get(fuel, 0.0)}
                s = share.get(fuel, 0.0)
                if not s:
                    continue
                per_unit = 1.0 / (f["energy_mj"] * 1000.0)                     # fuel units per kJ
                w = [0.0] * len(OUT)
                w[OUT.index({"petrol": "petrol_l", "diesel": "diesel_l", "cng": "cng_kg"}[fuel])] = 1.0
                w[OUT.index("co2_kg")] = f["co2_kg"]
                ef = t["arai_g_km"]
                for p in POLLUTANTS:                                           # g per kg CO2 of the ARAI test
                    w[OUT.index(f"{p}_g")] = f["co2_kg"] * ef[p] / (ef["co2"] / 1000.0)
                for k in range(len(OUT)):
                    idle_v[k] += s * per_unit * w[k]
                    run_v[k] += s * per_unit / eff * w[k]
            self.classes[cls] = {"c": c, "idle_kw": idle_kw, "idle_v": idle_v, "run_v": run_v}
            self.calibration[cls] = {"cycle_km": round(dist_km, 3), "fuels": cal,
                                     "electric_share": share.get("electric", 0.0)}

    @staticmethod
    def tractive_kj(c, v0_kmh, v1_kmh, dt=1.0):
        """Tractive energy (kJ) of one time step from v0 to v1, including the extra fuel of accelerating."""
        v, a = (v0_kmh + v1_kmh) / 2 / 3.6, (v1_kmh - v0_kmh) / 3.6 / dt
        m = float(c["mass_kg"])
        pt = float(c["rolling_kn"]) * v + float(c["air_kn_per_ms2"]) * v ** 3 + m * a * v / 1000.0
        if pt <= 0:
            return 0.0
        pi = m * a * v / 1000.0 if a > 0 else 0.0
        return (pt + ACCEL_K * a * pi) * dt

    def step(self, cls, v0_kmh, v1_kmh, dt):
        """Fuel and emissions (vector in OUT order) and distance (m) of one vehicle over one time step."""
        k = self.classes.get(cls)
        if k is None or dt <= 0:
            return None, 0.0
        idle = k["idle_kw"] * dt
        run = self.tractive_kj(k["c"], v0_kmh, v1_kmh, dt)
        return [idle * a + run * b for a, b in zip(k["idle_v"], k["run_v"])], (v0_kmh + v1_kmh) / 2 / 3.6 * dt


class EmissionLedger:
    """Per vehicle record: fuel and emissions booked to the road link it is on, to the junction approach (stage) it
    belongs to, and to the network, per simulation second, so that any window can be summed."""

    N = len(OUT) + 2               # + vehicle metres + CO2 while standing

    def __init__(self, model):
        self.model = model
        self.by_link = defaultdict(lambda: defaultdict(lambda: [0.0] * self.N))
        self.by_arm = defaultdict(lambda: defaultdict(lambda: [0.0] * self.N))
        self.total = defaultdict(lambda: [0.0] * self.N)

    def add(self, t, link, arm, vec, dist, standing):
        sec = int(round(t))
        row = list(vec) + [dist, vec[OUT.index("co2_kg")] if standing else 0.0]
        for target in (self.by_link[link][sec], self.total[sec]) + ((self.by_arm[arm][sec],) if arm else ()):
            for i, x in enumerate(row):
                target[i] += x

    @staticmethod
    def _sum(series_list, a, b):
        s = [0.0] * EmissionLedger.N
        for series in series_list:
            for sec, row in series.items():
                if a <= sec <= b:
                    for i, x in enumerate(row):
                        s[i] += x
        return s

    def links(self, links, a, b):
        return self.block(self._sum([self.by_link[l] for l in links if l in self.by_link], a, b), a, b)

    def arms(self, arms, a, b):
        return self.block(self._sum([self.by_arm[x] for x in arms if x in self.by_arm], a, b), a, b)

    def network(self, a, b):
        return self.block(self._sum([self.total], a, b), a, b)

    @staticmethod
    def block(s, a, b):
        """Hourly rates of a window, CO2 per vehicle-km and the share of CO2 emitted standing still."""
        h = 3600.0 / max(1.0, b - a)
        v = dict(zip(OUT, s))
        km, co2 = s[len(OUT)] / 1000.0, v["co2_kg"]
        return {"fuel_l_h": round((v["petrol_l"] + v["diesel_l"]) * h, 2), "cng_kg_h": round(v["cng_kg"] * h, 2),
                "co2_kg_h": round(co2 * h, 1), "co_g_h": round(v["co_g"] * h, 1), "hc_g_h": round(v["hc_g"] * h, 1),
                "nox_g_h": round(v["nox_g"] * h, 1), "pm_g_h": round(v["pm_g"] * h, 2),
                "vehicle_km_h": round(km * h, 1),
                "co2_g_per_veh_km": round(co2 * 1000.0 / km, 1) if km >= 0.05 else None,
                "idling_co2_pct": round(100.0 * s[len(OUT) + 1] / co2, 1) if co2 > 0 else None}


def build_ledger(model, records, link_arm, connector_arm, exit_junction):
    """records: (t, vehicle no, vehicle type, link, speed km/h) of the vehicle record in time order.
    link_arm: approach link -> 'junction|stage'; connector_arm: junction connector -> its approach;
    exit_junction: exit link to the model edge -> its junction (booked to the approach the vehicle came from)."""
    from_arm = {}
    last = {}
    ledger = EmissionLedger(model)
    for t, veh, cls, link, spd in records:
        arm = link_arm.get(link) or connector_arm.get(link)
        if arm:
            from_arm[veh] = arm
        elif link in exit_junction:
            prev = from_arm.get(veh)
            arm = prev if prev and prev.split("|")[0] == exit_junction[link] else None
        p = last.get(veh)
        last[veh] = (t, spd)
        if p is None or t - p[0] > 2.5:          # first record, or the vehicle left and came back
            continue
        vec, dist = model.step(cls, p[1], spd, t - p[0])
        if vec is None:
            continue
        ledger.add(t, link, arm, vec, dist, (p[1] + spd) / 2 / 3.6 < model.standstill)
    return ledger
