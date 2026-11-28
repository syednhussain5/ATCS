"""
sumo_sim.common - paths, settings, SUMO binaries and the local metric frame shared by the SUMO pipeline.

The SUMO network is built in a local equirectangular frame around the junction centroid (true metres, x east,
y north), the same frame as osm_geometry.OsmRoads, so OSM road shapes can be used directly and the viewer can turn
every simulated position back into latitude / longitude without any projection library.
"""

import os
import json
import math
import shutil

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(PKG_DIR)
R_EARTH = 6371000.0


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj, indent=1):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=indent, ensure_ascii=False)


def base_path(p):
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(BASE_DIR, p))


def load_config(path=None):
    cfg = load_json(path or os.path.join(PKG_DIR, "sumo_config.json"))
    # corridors, ATCS junction ids and emission factors are shared with the Vissim settings (read only)
    vcfg_path = os.path.join(BASE_DIR, "vissim_config.json")
    vcfg = load_json(vcfg_path) if os.path.exists(vcfg_path) else {}
    if cfg.get("corridors") == "from vissim_config.json":
        cfg["corridors"] = vcfg.get("corridors", {})
    cfg.setdefault("atcs_junction_ids", vcfg.get("atcs_junction_ids", {}))
    cfg.setdefault("emissions", vcfg.get("emissions", {}))
    cfg.setdefault("capacity", vcfg.get("capacity", {}))
    cfg["vehicle_types"] = {k: v for k, v in cfg.get("vehicle_types", {}).items() if not k.startswith("_")}
    return cfg


def load_junction_info(cfg):
    enriched = base_path(cfg.get("junction_info_enriched", ""))
    plain = base_path(cfg.get("junction_info", "junction_info.json"))
    return load_json(enriched if cfg.get("junction_info_enriched") and os.path.exists(enriched) else plain)


def sumo_home():
    env = os.environ.get("SUMO_HOME")
    if env and os.path.isdir(os.path.join(env, "bin")):
        return env
    try:
        import sumo  # the eclipse-sumo wheel
        return sumo.SUMO_HOME
    except ImportError:
        pass
    for p in (r"C:\Program Files (x86)\Eclipse\Sumo", r"C:\Program Files\Eclipse\Sumo", "/usr/share/sumo"):
        if os.path.isdir(os.path.join(p, "bin")):
            return p
    raise RuntimeError("SUMO not found: pip install eclipse-sumo, or set SUMO_HOME")


def sumo_binary(name):
    home = sumo_home()
    exe = os.path.join(home, "bin", name + (".exe" if os.name == "nt" else ""))
    if os.path.exists(exe):
        return exe
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"SUMO tool {name} not found under {home}")


class Frame:
    """Local metric frame (equirectangular around lat0 / lon0)."""

    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = lat0, lon0
        self.kx = math.radians(1.0) * R_EARTH * math.cos(math.radians(lat0))
        self.ky = math.radians(1.0) * R_EARTH

    def xy(self, lat, lon):
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def latlon(self, x, y):
        return (self.lat0 + y / self.ky, self.lon0 + x / self.kx)

    def to_dict(self):
        return {"lat0": self.lat0, "lon0": self.lon0, "kx": self.kx, "ky": self.ky}


def slug(s):
    return "".join(c if c.isalnum() else "_" for c in s).strip("_").lower()


COMPASS_DEG = {"east": 0.0, "north": 90.0, "west": 180.0, "south": 270.0,
               "north-east": 45.0, "northeast": 45.0, "north-west": 135.0, "northwest": 135.0,
               "south-west": 225.0, "southwest": 225.0, "south-east": 315.0, "southeast": 315.0}


def angdiff(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def signed_turn(heading_in, heading_out):
    """Turn angle in degrees, positive = to the left (counter-clockwise), in (-180, 180]."""
    d = (heading_out - heading_in) % 360.0
    return d - 360.0 if d > 180.0 else d
