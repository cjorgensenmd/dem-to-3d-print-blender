"""Step 4: OpenStreetMap features as shapefiles for the Blender add-on.

Each enabled layer is fetched from the Overpass API for the grid's area,
assembled into lines/polygons by GDAL's OSM driver, reprojected to the
target CRS, clipped to the grid and written as a shapefile with a .prj.
The add-on's road labels read the 'name' field, which every layer keeps.
"""

import hashlib
import os
import re
import time

from osgeo import gdal, ogr

from . import crs as crsmod
from . import gdalutil as gu
from . import net

HERE = os.path.dirname(os.path.abspath(__file__))
OSMCONF = os.path.join(HERE, "osmconf.ini")

SERVERS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",      # formerly overpass.kumi.systems
]
SOURCES = {
    "auto": "Overpass, or a Geofabrik extract if Overpass is busy",
    "overpass": "Overpass only (fast when the servers aren't busy)",
    "geofabrik": "Geofabrik extract only (one larger download per region, reused)",
}

DEFAULT_ROAD_CLASSES = ("motorway,trunk,primary,secondary,tertiary,unclassified,residential,"
                        "living_street,motorway_link,trunk_link,primary_link,secondary_link,tertiary_link")
DEFAULT_TRAIL_CLASSES = "path,footway,track,bridleway,cycleway,steps"

ATTRIBUTION = "Map data (c) OpenStreetMap contributors, ODbL (openstreetmap.org/copyright)"

# key -> (label, Blender add-on field it feeds)
LAYERS = {
    "roads": ("Roads", "Road Shapefile"),
    "trails": ("Trails and paths", "Trail Shapefile"),
    "runways": ("Runways (centerlines)", "Runway Shapefile"),
    "taxiways": ("Taxiways (centerlines)", "Taxiway Shapefile"),
    "water": ("Water bodies (lakes, reservoirs, wide rivers)", "Water Shapefile"),
    "buildings": ("Building footprints", "Building Shapefile"),
    "streams": ("Streams and rivers (centerlines)", "Stream Shapefile"),
}


def _classes(text):
    vals = [v.strip() for v in re.split(r"[,\s]+", text or "") if v.strip()]
    return [v for v in vals if re.fullmatch(r"[A-Za-z0-9_:\-]+", v)]


def _regex(vals):
    return "^(" + "|".join(re.escape(v) for v in vals) + ")$"


def _sql_in(vals):
    return ", ".join("'" + v.replace("'", "''") + "'" for v in vals)


# Tunnels and culverts are underground: nothing to print.
NOT_TUNNEL = "(\"tunnel\" IS NULL OR \"tunnel\" NOT IN ('yes', 'culvert', 'flooded'))"
STREAM_LINES = 'way["waterway"~"^(river|stream|canal)$"];'


def layer_spec(key, s):
    """Overpass statements, OSM driver layer, SQL and geometry type for a layer."""
    if key == "roads":
        vals = _classes(s.get("osm_road_classes", DEFAULT_ROAD_CLASSES))
        return ([f'way["highway"~"{_regex(vals)}"];'], "lines",
                f'SELECT "name", "ref", "highway", "bridge", "surface", "layer" FROM lines '
                f'WHERE "highway" IN ({_sql_in(vals)}) AND {NOT_TUNNEL}', "LINESTRING")
    if key == "trails":
        vals = _classes(s.get("osm_trail_classes", DEFAULT_TRAIL_CLASSES))
        return ([f'way["highway"~"{_regex(vals)}"]["footway"!~"^(sidewalk|crossing|access_aisle)$"];'],
                "lines",
                f'SELECT "name", "highway", "bridge", "surface", "tracktype" FROM lines '
                f'WHERE "highway" IN ({_sql_in(vals)}) AND {NOT_TUNNEL} AND ("footway" IS NULL OR '
                f"\"footway\" NOT IN ('sidewalk', 'crossing', 'access_aisle'))", "LINESTRING")
    if key == "runways":
        return (['way["aeroway"="runway"];'], "lines",
                'SELECT "name", "ref", "aeroway", "surface", "width" FROM lines '
                "WHERE \"aeroway\" = 'runway'", "LINESTRING")
    if key == "taxiways":
        return (['way["aeroway"="taxiway"];'], "lines",
                'SELECT "name", "ref", "aeroway", "surface", "width" FROM lines '
                "WHERE \"aeroway\" = 'taxiway'", "LINESTRING")
    if key == "water":
        return (['way["natural"="water"];', 'relation["natural"="water"];',
                 'way["landuse"~"^(reservoir|basin)$"];', 'relation["landuse"~"^(reservoir|basin)$"];',
                 'way["waterway"="riverbank"];', 'relation["waterway"="riverbank"];'],
                "multipolygons",
                'SELECT "name", "natural", "water", "landuse", "waterway" FROM multipolygons '
                "WHERE \"natural\" = 'water' OR \"landuse\" IN ('reservoir', 'basin') "
                "OR \"waterway\" = 'riverbank'", "POLYGON")
    if key == "buildings":
        return (['way["building"];', 'relation["building"]["type"="multipolygon"];'],
                "multipolygons",
                'SELECT "name", "building", "height", "building_levels" AS "levels" '
                "FROM multipolygons WHERE \"building\" IS NOT NULL AND \"building\" <> 'no' "
                "AND \"building_part\" IS NULL",
                "POLYGON")
    if key == "streams":
        return ([STREAM_LINES], "lines",
                'SELECT "name", "waterway" FROM lines '
                f"WHERE \"waterway\" IN ('river', 'stream', 'canal') AND {NOT_TUNNEL}", "LINESTRING")
    raise KeyError(key)


def overpass_query(statements, wgs, timeout=120):
    w, s_, e, n = wgs
    body = "\n  ".join(statements)
    # Modest timeout and memory requests get a slot sooner on a busy server.
    return (f"[out:xml][timeout:{timeout}][maxsize:268435456][bbox:{s_:.6f},{w:.6f},{n:.6f},{e:.6f}];\n"
            f"(\n  {body}\n);\n(._;>;);\nout body;\n")


def _wait(seconds, is_canceled):
    end = time.time() + seconds
    while time.time() < end:
        if is_canceled():
            raise gu.Cancelled()
        time.sleep(0.5)


def _short(data):
    """A readable one-liner from an HTML/XML error page."""
    txt = data[:8000].decode("utf-8", "replace")
    m = re.search(r"<strong[^>]*>\s*Error\s*</strong>\s*:?(.*?)</p>", txt, re.S | re.I) or \
        re.search(r"<title>(.*?)</title>", txt, re.S | re.I)
    s = m.group(1) if m else re.sub(r"<[^>]+>", " ", txt)
    s = s.replace("open64: 0 Success", "").replace("open64: 0 No error: 0", "")
    return re.sub(r"\s+", " ", s).strip()[:160]


def _fetch(query, servers, feedback, log, is_canceled, rounds=3):
    """Ask each server in turn; go round the list a few times with growing
    pauses, since public Overpass servers are often busy for a minute or two."""
    last = None
    waits = [0, 30, 90]
    for rnd in range(rounds):
        if rnd:
            log(f"    All servers busy; waiting {waits[rnd]} s before trying again "
                f"(round {rnd + 1} of {rounds})")
            _wait(waits[rnd], is_canceled)
        for url in servers:
            if is_canceled():
                raise gu.Cancelled()
            host = url.split("/")[2]
            try:
                data = net.request(url, data={"data": query}, feedback=feedback)
            except net.HttpError as e:
                last = f"{host}: {_short(e.body) if e.body else e}"
                log(f"    {last}")
                continue
            head = data[:4000].decode("utf-8", "replace")
            if "<osm" not in head:
                last = f"{host}: unexpected answer ({_short(data)})"
                log(f"    {last}")
                continue
            m = re.search(r"<remark>\s*(runtime (?:error|remark)[^<]*)</remark>",
                          data[-4000:].decode("utf-8", "replace"))
            if m and "error" in m.group(1):
                last = f"{host}: {m.group(1).strip()[:150]}"
                log(f"    {last}")
                continue
            log(f"    {host}: {len(data) / 1e6:.1f} MB")
            return data
    raise RuntimeError(f"No Overpass server answered ({last}). They are often overloaded; "
                       "run only the OpenStreetMap step again in a few minutes.")


def convert(osm_file, key, s, epsg, clip_bounds, out_path, log):
    """OSM XML -> clipped, reprojected shapefile. Returns the feature count."""
    _stmts, _lyr, sql, gtype = layer_spec(key, s)
    drv = ogr.GetDriverByName("ESRI Shapefile")
    if os.path.exists(out_path):
        drv.DeleteDataSource(out_path)
    with gu.config(OSM_CONFIG_FILE=OSMCONF, OGR_INTERLEAVED_READING="NO",
                   OSM_MAX_TMPFILE_SIZE="1024"):
        if osm_file.lower().endswith((".osm", ".pbf")):
            src = gdal.OpenEx(osm_file, gdal.OF_VECTOR, allowed_drivers=["OSM"])
        else:
            src = gdal.OpenEx(osm_file, gdal.OF_VECTOR)
        kw = dict(format="ESRI Shapefile", SQLStatement=sql, SQLDialect="OGRSQL",
                  dstSRS=f"EPSG:{epsg}", reproject=True,
                  clipDst=list(clip_bounds), explodeCollections=True,
                  geometryType=gtype, skipFailures=True,
                  layerName=os.path.splitext(os.path.basename(out_path))[0],
                  layerCreationOptions=["ENCODING=UTF-8"])
        try:
            ds = gdal.VectorTranslate(out_path, src, makeValid=True, **kw)
        except TypeError:          # GDAL without makeValid
            ds = gdal.VectorTranslate(out_path, src, **kw)
        n = ds.GetLayer(0).GetFeatureCount() if ds is not None else 0
        ds = None
        src = None
    if n == 0 and os.path.exists(out_path):
        drv.DeleteDataSource(out_path)
    return n


def make_osm(s, grid, paths, log, progress, is_canceled, feedback=None, on_output=None):
    """One Overpass request for the whole grid (the master DEM's extent),
    then one shapefile per layer. The Blender add-on clips to each tile."""
    epsg = s["epsg"]
    keys = [k for k in LAYERS if s.get("osm_layers", {}).get(k)]
    if not keys:
        log("  No OpenStreetMap layers selected.")
        return {}
    gx0, gy0, gx1, gy1 = grid["bounds"]
    m = 0.02 * max(gx1 - gx0, gy1 - gy0)
    clip = (gx0 - m, gy0 - m, gx1 + m, gy1 + m)
    wgs = crsmod.transform_bounds(clip, epsg, 4326)
    first = s.get("osm_server") or SERVERS[0]
    servers = [first] + [u for u in SERVERS if u != first]
    out_dir = paths["osm"]
    os.makedirs(out_dir, exist_ok=True)
    src_dir = os.path.join(paths["cache"], "osm")
    os.makedirs(src_dir, exist_ok=True)

    stmts = []
    for k in keys:
        for st in layer_spec(k, s)[0]:
            if st not in stmts:
                stmts.append(st)
    if "water" in keys and STREAM_LINES not in stmts:
        stmts.append(STREAM_LINES)        # centrelines help tell rivers from lakes
    query = overpass_query(stmts, wgs)
    key = hashlib.sha1(query.encode()).hexdigest()[:16]
    raw = os.path.join(src_dir, f"overpass_{key}.osm")
    max_age = float(s.get("osm_cache_days", 7)) * 86400
    mode = s.get("osm_source", "auto")
    log(f"  One download for the whole grid ({wgs[0]:.4f}, {wgs[1]:.4f} to {wgs[2]:.4f}, {wgs[3]:.4f}): "
        f"{', '.join(LAYERS[k][0].split(' (')[0].lower() for k in keys)}")
    source = None
    if mode != "geofabrik":
        if os.path.exists(raw) and time.time() - os.path.getmtime(raw) < max_age:
            log(f"  Using the Overpass copy downloaded {time.ctime(os.path.getmtime(raw))}")
            source = raw
        else:
            log("  Asking Overpass...")
            try:
                data = _fetch(query, servers, feedback, log, is_canceled,
                              rounds=1 if mode == "auto" else 3)
                with open(raw + ".part", "wb") as f:
                    f.write(data)
                os.replace(raw + ".part", raw)
                source = raw
            except gu.Cancelled:
                raise
            except Exception as e:
                if mode == "overpass":
                    raise
                log(f"  Overpass didn't answer ({str(e)[:120]}).")
    if source is None:
        log("  Using a Geofabrik regional extract instead.")
        from . import geofabrik
        source = geofabrik.extract_area(s, wgs, paths, log, lambda f: progress(0.6 * f),
                                        is_canceled, feedback, osmconf=OSMCONF)
    progress(0.6)

    results = {}
    failed = []
    for i, k in enumerate(keys):
        if is_canceled():
            raise gu.Cancelled()
        label = LAYERS[k][0]
        out = os.path.join(out_dir, f"{k}.shp")
        try:
            n = convert(source, k, s, epsg, clip, out, log)
        except gu.Cancelled:
            raise
        except Exception as e:
            if is_canceled():
                raise gu.Cancelled()
            log(f"  {label}: FAILED ({e}); the other layers carry on")
            failed.append(f"{label.split(' (')[0]}: {e}")
            continue
        if n:
            log(f"  {label}: {n:,} feature(s) -> {out}")
            results[k] = out
        else:
            log(f"  {label}: none in this area")
        progress(0.6 + 0.25 * (i + 1) / len(keys))

    from . import osmpost
    if "water" in results:
        master = paths["master"] if osmpost.master_matches(paths["master"], grid) else None
        if master is None:
            log("    (No master DEM for this grid yet, so lakes get no level field.)")
        osmpost.process_water(results["water"], source, epsg, clip, master, log, OSMCONF)
    if "buildings" in results:
        scale = grid["tile_w_m"] * 1000.0 / float(s.get("print_width_mm", 200))
        mw = float(s.get("osm_min_building_mm", 0.5)) if s.get("osm_drop_small_buildings", True) else 0
        if osmpost.process_buildings(results["buildings"], epsg, scale, mw, log) == 0:
            ogr.GetDriverByName("ESRI Shapefile").DeleteDataSource(results.pop("buildings"))
    progress(0.9)
    if on_output:
        for k, out in results.items():
            on_output("osm", out, LAYERS[k][0].split(" (")[0])
    if s.get("osm_per_tile", True) and results:
        osmpost.split_per_tile(results, s.get("_tile_records") or grid["tiles"], out_dir, log,
                               is_canceled)
    progress(1.0)
    if failed:
        raise PartialFailure(results, failed)
    return results


class PartialFailure(Exception):
    """Some OSM layers failed; `results` holds the ones that were written."""

    def __init__(self, results, failed):
        super().__init__("; ".join(failed))
        self.results = results
