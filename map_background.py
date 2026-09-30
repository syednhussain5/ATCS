"""
map_background.py
=============================================================================
True-scale satellite background image for a Vissim network.

Vissim's own background map is Mercator: the manual notes that it drifts away
from the (metric) network the further you are from the reference point - about
7 % of the distance at Nagpur's latitude, i.e. 30 m at the ends of a corridor -
and it cannot be shown at all when the network is rotated.

This module resamples Esri World Imagery tiles pixel by pixel into the network's
own metric frame (including the rotation), so the image lies exactly under the
links everywhere. Tiles are cached in osm_cache/tiles/.
Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User Community.
=============================================================================
"""

import os
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TILE_DIR = os.path.join(BASE_DIR, "osm_cache", "tiles")
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
ATTRIBUTION = "Imagery: Esri, Maxar, Earthstar Geographics, GIS User Community"
R_EARTH = 6371000.0


def _tile(z, x, y):
    fn = os.path.join(TILE_DIR, str(z), str(x), f"{y}.jpg")
    if not os.path.exists(fn):
        os.makedirs(os.path.dirname(fn), exist_ok=True)
        req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": "Nagpur-ATCS-Vissim/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        with open(fn, "wb") as f:
            f.write(data)
    return fn


def build(out_path, bbox, lat0, lon0, rotation_deg=0.0, m_per_px=0.5, zoom=18):
    """bbox = (xmin, ymin, xmax, ymax) in network metres. Network point (x, y) = local east/north metres around
    (lat0, lon0) rotated by rotation_deg (as in vissim_model_builder). Returns the image path."""
    import numpy as np
    from PIL import Image

    x0, y0, x1, y1 = bbox
    W, H = int(math.ceil((x1 - x0) / m_per_px)), int(math.ceil((y1 - y0) / m_per_px))
    X, Y = np.meshgrid(x0 + (np.arange(W) + 0.5) * m_per_px, y1 - (np.arange(H) + 0.5) * m_per_px)
    th = math.radians(-rotation_deg)                       # network -> north-up local metres
    lx, ly = X * math.cos(th) - Y * math.sin(th), X * math.sin(th) + Y * math.cos(th)
    lon = lon0 + lx / (math.radians(1.0) * R_EARTH * math.cos(math.radians(lat0)))
    lat = lat0 + ly / (math.radians(1.0) * R_EARTH)
    n = 2 ** zoom
    px = (lon + 180.0) / 360.0 * n * 256.0
    latr = np.radians(lat)
    py = (1.0 - np.log(np.tan(latr) + 1.0 / np.cos(latr)) / math.pi) / 2.0 * n * 256.0

    tx0, tx1 = int(px.min() // 256), int(px.max() // 256)
    ty0, ty1 = int(py.min() // 256), int(py.max() // 256)
    jobs = [(zoom, tx, ty) for tx in range(tx0, tx1 + 1) for ty in range(ty0, ty1 + 1)]
    with ThreadPoolExecutor(max_workers=8) as ex:
        files = list(ex.map(lambda j: _tile(*j), jobs))
    mosaic = np.zeros(((ty1 - ty0 + 1) * 256, (tx1 - tx0 + 1) * 256, 3), dtype=np.float32)
    for (z, tx, ty), fn in zip(jobs, files):
        img = Image.open(fn).convert("RGB")
        mosaic[(ty - ty0) * 256:(ty - ty0 + 1) * 256, (tx - tx0) * 256:(tx - tx0 + 1) * 256] = np.asarray(img, dtype=np.float32)

    # bilinear resampling into the network frame
    u, v = px - tx0 * 256 - 0.5, py - ty0 * 256 - 0.5
    u = np.clip(u, 0, mosaic.shape[1] - 1.001)
    v = np.clip(v, 0, mosaic.shape[0] - 1.001)
    iu, iv = u.astype(np.int64), v.astype(np.int64)
    fu, fv = (u - iu)[..., None], (v - iv)[..., None]
    out = (mosaic[iv, iu] * (1 - fu) * (1 - fv) + mosaic[iv, iu + 1] * fu * (1 - fv)
           + mosaic[iv + 1, iu] * (1 - fu) * fv + mosaic[iv + 1, iu + 1] * fu * fv)
    Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).save(out_path, quality=88)
    return out_path
