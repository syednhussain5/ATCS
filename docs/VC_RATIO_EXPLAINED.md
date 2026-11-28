# How the v/c ratio is calculated (simple version)

## 1. The idea

**v/c = how much traffic arrives ÷ how much traffic the road can let through.**

| v/c | Meaning |
|---|---|
| 0.5 | the road is half used; traffic passes easily |
| 0.85–1.0 | nearly full; queues form during red and only just clear |
| above 1 | more arrives than can pass; the queue keeps growing (LOS F) |

Both numbers are in **PCU** (passenger car units), so different vehicle types can be added up:
two-wheeler 0.4, auto 0.5, car 1.0, bus 1.6, truck 1.6. Example: 10 cars + 20 two-wheelers = 10 + 8 = 18 PCU.

## 2. Step 1 — Traffic arriving ("v")

Every vehicle the simulation sees arriving at an approach in the 5-minute window is counted by type and turned into
PCU. Example (Raja Rani, one window): 181 cars + 299 two-wheelers + 9 autos + 6 trucks
= 181 + 119.6 + 4.5 + 9.6 = **314.7 PCU**.

## 3. Step 2 — What the road can pass ("c", capacity)

**a. Saturation flow** — how many PCU per hour could cross the stop line if the light were green all the time. It
depends only on the usable road width (Indian Highway Capacity Manual, Indo-HCM 2017):

| Usable width per direction (w) | Saturation flow |
|---|---|
| under 7 m | 630 × w PCU/h |
| 7 – 10.5 m | (1140 − 60 × w) × w PCU/h |
| over 10.5 m | 500 × w PCU/h |

w = (kerb-to-kerb width − median) ÷ 2. Example: 13.8 m road with a 1 m median → w = 6.4 m → 630 × 6.4 ≈ **4,030 PCU/h of green**.

**b. Share of time that is green** — measured in the simulation for that window. Example: 20 s green in a 100 s cycle
= 0.20.

**c. Capacity = saturation flow × green ÷ cycle.** Example: 4,030 × 0.20 ≈ **806 PCU/h**, which for a 5-minute
window is 806 × 300 ÷ 3600 ≈ 67 PCU.

**d. Free-left turners.** Left-turners on a free-left slip don't need the green. Because they are counted in "v",
their share is added to the capacity too: capacity ÷ (1 − free-left share). If 25 % of an approach turns free-left:
806 ÷ 0.75 ≈ 1,075 PCU/h.

## 4. Step 3 — Divide

| Level | v | c | Where you see it |
|---|---|---|---|
| **Stage (approach)** | PCU arriving on that approach | its capacity (incl. free-left) | stage cards ("v/c Saturation") |
| **Junction** | PCU on all 4 approaches (`pcu`) | sum of the 4 capacities (`capacity_pcu`) | junction-performance, Analytics → Performance |
| **Corridor direction** | PCU arriving at the downstream approach of each road of that direction (`corridor_pcu`) | capacity of those approaches (`capacity_pcu`) | Monitoring, corridor cards |
| **Corridor, both directions** | both directions added | both capacities added | "Corridor Flow", "Capacity", "V/C" |

Real examples from Nagpur:
* Raja Rani junction (25 Nov): 367.2 PCU ÷ 415.0 PCU = **0.88**
* GPO → Raja Rani southbound (25 Nov 11:20): 104.2 PCU ÷ 121.8 PCU = **0.86**
* Ladies → GPO both directions (24 Nov 23:40): 16.4 PCU ÷ 185.6 PCU = **0.09**

The value shown on screen is always exactly PCU ÷ capacity of the same block, so you can check it yourself.

## 5. How v/c and LOS relate

* **Approach and corridor:** LOS is **F whenever v/c > 1**. Below 1, a corridor's LOS comes from its speed (HCM urban
  street: A > 80 % of free-flow speed, B > 67 %, C > 50 %, D > 40 %, E > 30 %, F ≤ 30 %); an approach's from its delay.
* **Junction:** LOS comes from the average delay only (A ≤ 10 s, B ≤ 20, C ≤ 35, D ≤ 55, E ≤ 80, F > 80 s). So a
  junction can be **v/c 0.8 and LOS E** — the junction as a whole is not full, but drivers still wait a long time,
  usually because one approach is overloaded (e.g. Raja Rani S1 at v/c 1.44 while the junction is 0.88).

## 6. Things to keep in mind

* **Per window vs per hour:** `pcu` and `capacity_pcu` are for the 5-minute window; the ratio is the same either way
  (both scale by 12). Per-hour PCU is in `demand_pcu_h`.
* **Averages over time:** averaging v/c over an hour is not the same as average PCU ÷ average capacity (small
  differences, e.g. 0.76 vs 0.75).
* **Inside the network** (approaches fed by a neighbouring junction) the arriving PCU depends on estimated turning
  shares, because the ATCS sends no turning counts.
* **Before 25 Nov 2026** the junction v/c was the HCM "critical v/c" (only the busiest share of each stage), which is
  lower; records before that date are not directly comparable.
