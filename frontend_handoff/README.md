# junction_info.json: front-end guide

**One file has everything needed to draw the 5 junctions and the roads between them.**

- All coordinates are **[latitude, longitude]** (WGS84), so they can go straight into Leaflet or Google Maps (`{lat, lng}`).
- Traffic is **left-hand**: lane index 0 is the kerb-side lane.
- `bbox`: the area to fit the map to.

## Structure

```
junctions.<name>
  center              [lat, lon]  label / marker position
  area_polygon        [[lat, lon], ...]  paved junction box (fill dark grey)
  stages.S1..S4       one per arm (ATCS stage = approach)
    road_name, approach_direction, inbound_lanes, curb_to_curb_width_m, has_median, free_left, ...  (survey data)
    approach.lanes[]  {index, width_m, path}  lanes driving INTO the junction; path ends at the stop line
    approach.centreline  centre of the inbound carriageway
    exit.lanes[], exit.centreline   lanes LEAVING the junction on this arm
    stop_line         [[lat, lon], [lat, lon]]  draw red/green with the signal state
    signal_head       [lat, lon]  where to draw the signal of this stage
    turns[]           {to_stage, turn (left/through/right), free_left, from_lane, width_m, path}  paths through the box
    free_left_path    slip road of the free left (if any)
roads[]               road centre lines: kind "link" joins junction_a/stage_a to junction_b/stage_b, "external" = outer arm (250 m)
connections[]         junction-to-junction roads: distance_m, width_m, speed_limit_kmh, free_flow_sec
```

## Drawing order

1. `roads[].centreline`: dashed yellow median line.
2. `approach.lanes` + `exit.lanes`: dark asphalt strokes `width_m` metres wide, with white lane-edge lines.
3. `area_polygon`
4. `free_left_path`
5. `turns`
6. `stop_line` + `signal_head`
7. `center` label

To size a stroke in metres at a zoom level: pixels = `width_m / (156543.03 * cos(lat) / 2^zoom)`.

## Linking to the simulation results

Results name junctions exactly as the keys of `junctions`, and stages as `S1..S4`. To colour an approach by queue, LOS or delay, use `junctions[junction].stages[stage].approach.lanes` and its `stop_line`.

## Note

The Sadar / Residency Link (Mohd Rafi S2 ↔ Raja Rani S4, 1440 m) is drawn as two outer arms. Its route on the map could not be traced, so the file doesn't include it (see `_route_not_drawn`).
