"""
capacity_standards.py
=============================================================================
Width-based saturation flow of a signalised approach (Indian standards).

Indo-HCM 2017 (Indian Highway Capacity Manual, CSIR-CRRI), urban signalised
intersections:
    S = w x USF0(w) x f_bb x f_br x f_is          [PCU/h of green]
    USF0 = 630              PCU/h/m   for w < 7.0 m
         = 1140 - 60 w      PCU/h/m   for 7.0 <= w <= 10.5 m
         = 500              PCU/h/m   for w > 10.5 m
    w     = usable width of the approach at the stop line
    f_bb  = bus blockage (bus stop within 75 m), f_br = blockage by standing
            right-turners, f_is = initial surge - 1.0 unless observed

Cross-check: IRC:SP:41-1994, S = 525 w PCU/h for 5.5 <= w <= 18 m (table
below 5.5 m).

PCU (Indo-HCM 2017 dynamic PCU, urban signalised intersections):
    two-wheeler 0.4, auto-rickshaw 0.5, car 1.0, LCV 1.1, bus 1.6, HCV 1.6
=============================================================================
"""

IRC_SP41_TABLE = [(3.0, 1850.0), (3.5, 1890.0), (4.0, 1950.0), (4.5, 2250.0), (5.0, 2550.0), (5.5, 2900.0)]


def approach_width_m(stage, cap_cfg=None):
    """Usable approach width at the stop line from junction_info.json: half of the stop-line (flared) road width
    minus the median (divided road) or centre line (undivided road)."""
    cap_cfg = cap_cfg or {}
    total = float(stage.get("stopline_flare_width_m") or stage.get("curb_to_curb_width_m") or 12.0)
    sep = float(cap_cfg.get("median_width_m", 1.0)) if stage.get("has_median") else float(cap_cfg.get("centre_line_width_m", 0.3))
    return max(2.5, (total - sep) / 2.0)


def usf0(w):
    """Indo-HCM 2017 unit base saturation flow (PCU/h per metre of approach width)."""
    if w < 7.0:
        return 630.0
    if w <= 10.5:
        return 1140.0 - 60.0 * w
    return 500.0


def saturation_flow(w, cap_cfg=None):
    """Indo-HCM 2017 saturation flow (PCU/h of green) of an approach of usable width w (m)."""
    cap_cfg = cap_cfg or {}
    f = (float(cap_cfg.get("bus_blockage_factor", 1.0)) * float(cap_cfg.get("right_turn_blockage_factor", 1.0))
         * float(cap_cfg.get("initial_surge_factor", 1.0)))
    return w * usf0(w) * f


def irc_sp41_saturation_flow(w):
    """IRC:SP:41-1994 cross-check: 525 w PCU/h (5.5-18 m), interpolated table below 5.5 m."""
    if w >= 5.5:
        return 525.0 * w
    pts = IRC_SP41_TABLE
    if w <= pts[0][0]:
        return pts[0][1]
    for (w0, s0), (w1, s1) in zip(pts, pts[1:]):
        if w0 <= w <= w1:
            return s0 + (s1 - s0) * (w - w0) / (w1 - w0)
    return pts[-1][1]
