"""OpenStreetMap from a Geofabrik regional extract (no Overpass needed).

The smallest Geofabrik region that contains the grid (a US state, a country
or a sub-region) is downloaded once as .osm.pbf and kept in a shared folder,
so every project in that region reuses it. The grid's area is then cut out
into a small GeoPackage in one pass, and the layers are made from that.
"""

import hashlib
import json
import os
import time

from osgeo import gdal, ogr

from . import gdalutil as gu
from . import net

INDEX_URL = "https://download.geofabrik.de/index-v1.json"
INDEX_MAX_AGE = 30 * 86400


def _load_index(cache_dir, feedback, log):
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, "geofabrik-index-v1.json")
    if not (os.path.exists(path) and time.time() - os.path.getmtime(path) < INDEX_MAX_AGE):
        log("    Downloading the Geofabrik region index...")
        net.download_file(INDEX_URL, path, feedback)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def pick_region(wgs, cache_dir, feedback, log):
    """(id, name, pbf_url) of the smallest region containing the lon/lat box."""
    index = _load_index(cache_dir, feedback, log)
    w, s, e, n = wgs
    box = ogr.CreateGeometryFromWkt(f"POLYGON(({w} {s},{e} {s},{e} {n},{w} {n},{w} {s}))")
    best = None
    for feat in index.get("features", []):
        props = feat.get("properties", {})
        url = (props.get("urls") or {}).get("pbf")
        geom = feat.get("geometry")
        if not url or not geom:
            continue
        g = ogr.CreateGeometryFromJson(json.dumps(geom))
        if g is None or not g.Contains(box):
            continue
        area = g.GetArea()
        if best is None or area < best[0]:
            best = (area, props.get("id"), props.get("name"), url)
    if best is None:
        raise RuntimeError("No Geofabrik extract contains this whole area (it may straddle a border).")
    return best[1], best[2], best[3]


def extract_area(s, wgs, paths, log, progress, is_canceled, feedback=None, osmconf=None):
    """Path of a GeoPackage with the 'lines' and 'multipolygons' layers of the
    area, cut from the region's .osm.pbf."""
    extract_dir = s.get("osm_extract_dir") or os.path.join(paths["cache"], "osm_extracts")
    os.makedirs(extract_dir, exist_ok=True)
    rid, name, url = pick_region(wgs, extract_dir, feedback, log)
    pbf = os.path.join(extract_dir, url.rsplit("/", 1)[-1])
    max_age = float(s.get("osm_extract_days", 30)) * 86400
    if os.path.exists(pbf) and time.time() - os.path.getmtime(pbf) < max_age:
        log(f"    Using the {name} extract downloaded {time.ctime(os.path.getmtime(pbf))}")
    else:
        log(f"    Downloading the {name} extract (once; kept in {extract_dir})...")
        last = [0.0]

        def prog(done, total):
            if total > 1e6:
                frac = done / total
                progress(0.6 * frac)
                if frac - last[0] >= 0.1:
                    last[0] = frac
                    log(f"      {done / 1e6:,.0f} of {total / 1e6:,.0f} MB")

        net.download_file(url, pbf, feedback, is_canceled, prog)
        log(f"    Saved {pbf} ({os.path.getsize(pbf) / 1e6:,.0f} MB)")
    if is_canceled():
        raise gu.Cancelled()

    # The cut-out depends on the field list in osmconf.ini too: a plugin update
    # that adds a field must not reuse a cut-out made without it.
    conf = b""
    if osmconf and os.path.exists(osmconf):
        with open(osmconf, "rb") as f:
            conf = f.read()
    key = hashlib.sha1(f"{pbf}|{os.path.getmtime(pbf)}|{wgs}|".encode() + conf).hexdigest()[:16]
    gpkg = os.path.join(paths["cache"], "osm", f"extract_{key}.gpkg")
    if os.path.exists(gpkg):
        return gpkg
    os.makedirs(os.path.dirname(gpkg), exist_ok=True)
    log("    Cutting this area out of the extract (reads the whole file once; "
        "a few minutes for a large state)...")
    tmp = gpkg + ".tmp.gpkg"
    if os.path.exists(tmp):
        os.remove(tmp)
    with gu.config(OSM_CONFIG_FILE=osmconf, OSM_MAX_TMPFILE_SIZE="1024",
                   OGR_INTERLEAVED_READING=None):
        gdal.VectorTranslate(tmp, pbf, format="GPKG", layers=["lines", "multipolygons"],
                             spatFilter=list(wgs),
                             callback=gu.callback(lambda f: progress(0.6 + 0.4 * f), is_canceled))
    os.replace(tmp, gpkg)
    return gpkg
