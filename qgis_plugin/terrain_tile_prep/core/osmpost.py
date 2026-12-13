"""Clean-up of the OpenStreetMap shapefiles for the Blender add-on.

Water: repair geometry, work out the water type where the tags leave it
open, merge overlapping polygons of the same type, and add a `level` field
(median DEM height inside each lake). Optionally burn those levels into the
master DEM so lakes are flat in surface models such as Copernicus.

Buildings: numeric `height` (metres) and `levels`, duplicates removed, and
footprints too narrow to print left out.

Per tile: copies of each layer holding only the features that touch that
tile, so the add-on doesn't import the whole grid's layers for every tile.
"""

import math
import os
import re
import shutil

import numpy as np
from osgeo import gdal, ogr, osr

from . import gdalutil as gu

# Same set the add-on uses to decide "follows the terrain" over "level".
FLOWING = {"river", "stream", "canal", "ditch", "drain", "riverbank", "rapids",
           "tidal_channel", "brook", "wadi", "fish_pass", "oxbow"}


# ---------------------------------------------------------------- helpers

def _read(shp):
    ds = ogr.Open(shp)
    lyr = ds.GetLayer(0)
    defn = lyr.GetLayerDefn()
    names = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
    feats = []
    for f in lyr:
        g = f.GetGeometryRef()
        if g is None or g.IsEmpty():
            continue
        feats.append({"attrs": {n: f.GetField(n) for n in names}, "geom": g.Clone()})
    return feats


def _write(shp, epsg, feats, fields, gtype):
    drv = ogr.GetDriverByName("ESRI Shapefile")
    if os.path.exists(shp):
        drv.DeleteDataSource(shp)
    ds = drv.CreateDataSource(shp)
    lyr = ds.CreateLayer(os.path.splitext(os.path.basename(shp))[0], gu.srs_epsg(epsg), gtype,
                         options=["ENCODING=UTF-8"])
    for name, typ, width, prec in fields:
        fd = ogr.FieldDefn(name, typ)
        if width:
            fd.SetWidth(width)
        if prec:
            fd.SetPrecision(prec)
        lyr.CreateField(fd)
    defn = lyr.GetLayerDefn()
    for item in feats:
        f = ogr.Feature(defn)
        for name, _t, _w, _p in fields:
            v = item["attrs"].get(name)
            if v is not None and v != "":
                f.SetField(name, v)
        f.SetGeometry(item["geom"])
        lyr.CreateFeature(f)
    ds = None


def _polygons(g):
    """Valid single polygons from any geometry."""
    if g is None or g.IsEmpty():
        return []
    if not g.IsValid():
        g = g.MakeValid() if hasattr(g, "MakeValid") else g.Buffer(0)
        if g is None:
            return []
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbPolygon:
        return [g.Clone()] if g.GetArea() > 0 else []
    out = []
    if t in (ogr.wkbMultiPolygon, ogr.wkbGeometryCollection):
        for i in range(g.GetGeometryCount()):
            out += _polygons(g.GetGeometryRef(i))
    return out


def _compactness(g):
    """4*pi*area/perimeter^2: 1 for a circle, near 0 for a long thin strip."""
    a = g.GetArea()
    p = g.Boundary().Length() if g.Boundary() is not None else 0
    return 4 * math.pi * a / (p * p) if p > 0 else 1.0


def _mask_window(ds, geom):
    """(xoff, yoff, mask) of the DEM pixels whose centres fall inside geom."""
    gt = ds.GetGeoTransform()
    xmin, xmax, ymin, ymax = geom.GetEnvelope()
    x0 = max(0, int(math.floor((xmin - gt[0]) / gt[1])))
    x1 = min(ds.RasterXSize, int(math.ceil((xmax - gt[0]) / gt[1])))
    y0 = max(0, int(math.floor((ymax - gt[3]) / gt[5])))
    y1 = min(ds.RasterYSize, int(math.ceil((ymin - gt[3]) / gt[5])))
    if x1 <= x0 or y1 <= y0:
        return None
    mem = gdal.GetDriverByName("MEM").Create("", x1 - x0, y1 - y0, 1, gdal.GDT_Byte)
    mem.SetGeoTransform((gt[0] + x0 * gt[1], gt[1], 0, gt[3] + y0 * gt[5], 0, gt[5]))
    mem.SetProjection(ds.GetProjection())
    vds = ogr.GetDriverByName("Memory").CreateDataSource("") if ogr.GetDriverByName("Memory") \
        else ogr.GetDriverByName("MEM").CreateDataSource("")
    srs = osr.SpatialReference(wkt=ds.GetProjection())
    lyr = vds.CreateLayer("m", srs, ogr.wkbPolygon)
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(geom)
    lyr.CreateFeature(f)
    gdal.RasterizeLayer(mem, [1], lyr, burn_values=[1])
    mask = mem.GetRasterBand(1).ReadAsArray().astype(bool)
    if not mask.any():                       # smaller than a pixel: use its centre pixel
        c = geom.Centroid()
        px = int((c.GetX() - gt[0]) / gt[1]) - x0
        py = int((c.GetY() - gt[3]) / gt[5]) - y0
        if 0 <= px < mask.shape[1] and 0 <= py < mask.shape[0]:
            mask[py, px] = True
    return x0, y0, mask


def _median_in(ds, geom):
    w = _mask_window(ds, geom)
    if w is None:
        return None
    x0, y0, mask = w
    band = ds.GetRasterBand(1)
    a = band.ReadAsArray(x0, y0, mask.shape[1], mask.shape[0])
    nd = band.GetNoDataValue()
    ok = mask & np.isfinite(a)
    if nd is not None:
        ok &= a != nd
    return float(np.median(a[ok])) if ok.any() else None


def _is_flowing(attrs):
    return any(str(v).lower() in FLOWING for v in attrs.values() if v)


def master_matches(master, grid):
    if not os.path.exists(master):
        return False
    ds = gdal.Open(master)
    ok = ds.RasterXSize == grid["width_px"] and ds.RasterYSize == grid["height_px"]
    ds = None
    return ok


# ------------------------------------------------------------------ water

def _stream_lines(source, epsg, clip, osmconf):
    """River/stream/canal centrelines from the OSM source, in the target CRS."""
    tmp = f"/vsimem/ttp_streams_{os.getpid()}_{abs(hash(source))}.gpkg"
    sql = ("SELECT \"waterway\" FROM lines WHERE \"waterway\" IN ('river', 'stream', 'canal')")
    try:
        with gu.config(OSM_CONFIG_FILE=osmconf):
            if source.lower().endswith((".osm", ".pbf")):
                src = gdal.OpenEx(source, gdal.OF_VECTOR, allowed_drivers=["OSM"])
            else:
                src = gdal.OpenEx(source, gdal.OF_VECTOR)
            gdal.VectorTranslate(tmp, src, format="GPKG", SQLStatement=sql, SQLDialect="OGRSQL",
                                 dstSRS=f"EPSG:{epsg}", reproject=True, clipDst=list(clip),
                                 layerName="streams", skipFailures=True)
        ds = ogr.Open(tmp)
        out = [f.GetGeometryRef().Clone() for f in ds.GetLayer(0) if f.GetGeometryRef() is not None]
        ds = None
        return out
    except Exception:
        return []
    finally:
        try:
            gdal.Unlink(tmp)
        except Exception:
            pass


def process_water(shp, source, epsg, clip, master, log, osmconf):
    """Repair, type, merge and level the water polygons in place."""
    feats = _read(shp)
    n_in = len(feats)
    lines = _stream_lines(source, epsg, clip, osmconf) if source else []

    # 1. repair: one valid polygon per item, attributes kept
    items = []
    for f in feats:
        for p in _polygons(f["geom"]):
            items.append({"attrs": dict(f["attrs"]), "geom": p})

    # 2. type: from the tags, else from a river centreline running along it
    derived = 0
    for it in items:
        a = it["attrs"]
        t = (a.get("water") or "").strip().lower()
        if not t:
            lu = (a.get("landuse") or "").lower()
            ww = (a.get("waterway") or "").lower()
            if lu in ("reservoir", "basin"):
                t = lu
            elif ww == "riverbank":
                t = "river"
            elif lines and _compactness(it["geom"]) < 0.15:
                g = it["geom"]
                inside = 0.0
                for ln in lines:
                    if ln.Intersects(g):
                        x = ln.Intersection(g)
                        if x is not None:
                            inside += x.Length()
                if inside >= 1.5 * math.sqrt(g.GetArea()):
                    t = "river"
            if t:
                derived += 1
        a["water"] = t or None

    # 3. merge overlapping/touching polygons of the same kind (level or flowing)
    groups = {}
    for it in items:
        groups.setdefault(_is_flowing(it["attrs"]), []).append(it)
    merged = []
    for t, members in groups.items():
        mp = ogr.Geometry(ogr.wkbMultiPolygon)
        for it in members:
            mp.AddGeometry(it["geom"])
        try:
            u = mp.UnionCascaded()
        except Exception:
            u = None
        parts = _polygons(u) if u is not None else [it["geom"] for it in members]
        for p in parts:
            best, best_a = None, -1.0
            for it in members:
                if not it["geom"].Intersects(p):
                    continue
                inter = it["geom"].Intersection(p)
                a = inter.GetArea() if inter is not None else 0.0
                if a > best_a:
                    best, best_a = it, a
            attrs = dict(best["attrs"]) if best else {"water": "river" if t else None}
            if not attrs.get("water"):      # keep a type from any merged part
                for it in members:
                    if it["attrs"].get("water") and it["geom"].Intersects(p):
                        attrs["water"] = it["attrs"]["water"]
                        break
            merged.append({"attrs": attrs, "geom": p})

    # 4. level of each lake from the full-resolution master DEM
    n_level = 0
    ds = gdal.Open(master) if master and os.path.exists(master) else None
    for it in merged:
        it["attrs"]["level"] = None
        if ds is not None and not _is_flowing(it["attrs"]):
            lv = _median_in(ds, it["geom"])
            if lv is not None:
                it["attrs"]["level"] = round(lv, 3)
                n_level += 1
    ds = None

    fields = [("name", ogr.OFTString, 80, 0), ("water", ogr.OFTString, 24, 0),
              ("natural", ogr.OFTString, 16, 0), ("landuse", ogr.OFTString, 16, 0),
              ("waterway", ogr.OFTString, 16, 0), ("level", ogr.OFTReal, 12, 3)]
    _write(shp, epsg, merged, fields, ogr.wkbPolygon)
    flowing = sum(1 for it in merged if _is_flowing(it["attrs"]))
    log(f"    Water: {n_in} polygon(s) in, {len(merged)} after repair and merging; "
        f"{len(merged) - flowing} level, {flowing} flowing; type worked out for {derived}; "
        f"lake level from the DEM for {n_level}")
    untyped = sum(1 for it in merged if not it["attrs"].get("water"))
    if untyped:
        log(f"    {untyped} water polygon(s) are tagged only natural=water (the add-on treats "
            "them as level)")
    return len(merged)


def flatten_lakes(master, water_shp, log):
    """Burn one level into the DEM inside every lake (not flowing water)."""
    feats = _read(water_shp)
    ds = gdal.Open(master, gdal.GA_Update)
    band = ds.GetRasterBand(1)
    n = 0
    for f in feats:
        if _is_flowing(f["attrs"]):
            continue
        lv = _median_in(ds, f["geom"])
        w = _mask_window(ds, f["geom"])
        if lv is None or w is None:
            continue
        x0, y0, mask = w
        a = band.ReadAsArray(x0, y0, mask.shape[1], mask.shape[0])
        a[mask] = lv
        band.WriteArray(a, x0, y0)
        n += 1
    band.FlushCache()
    band.ComputeStatistics(False)
    ds = None
    log(f"  Flattened {n} lake(s) in the master DEM to one level each")
    return n


# -------------------------------------------------------------- buildings

_NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


def parse_height_m(v):
    """'12', '12.5 m', '40 ft', "40'", "12'6\\"", '3;4' -> metres (first value)."""
    if v is None:
        return None
    s = str(v).strip().lower().split(";")[0].strip()
    if not s:
        return None
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?)\s*'\s*(?:(\d+(?:[.,]\d+)?)\s*(?:\"|''|in)?)?\s*$", s)
    if m:                                     # feet and inches
        ft = float(m.group(1).replace(",", "."))
        inch = float(m.group(2).replace(",", ".")) if m.group(2) else 0.0
        return round((ft * 12 + inch) * 0.0254, 2)
    m = _NUM.search(s)
    if not m:
        return None
    x = float(m.group(0).replace(",", "."))
    if re.search(r"(ft|feet|foot)\b", s):
        x *= 0.3048
    elif re.search(r"\bcm\b", s):
        x /= 100.0
    return round(x, 2) if x > 0 else None


def parse_levels(v):
    if v is None:
        return None
    m = _NUM.search(str(v).split(";")[0])
    if not m:
        return None
    x = float(m.group(0).replace(",", "."))
    return x if x > 0 else None


def _footprint_width(g, area):
    """Short side of the rectangle with the same area and perimeter."""
    per = g.Boundary().Length()
    half = per / 2.0
    disc = half * half - 4.0 * area
    if per <= 0:
        return 0.0
    if disc <= 0:
        return math.sqrt(area)
    return (half - math.sqrt(disc)) / 2.0


def process_buildings(shp, epsg, scale, min_width_mm, log):
    feats = _read(shp)
    n_in = len(feats)
    items = []
    for f in feats:
        a = f["attrs"]
        for p in _polygons(f["geom"]):
            items.append({"attrs": {"name": a.get("name"), "building": a.get("building"),
                                    "height": parse_height_m(a.get("height")),
                                    "levels": parse_levels(a.get("levels"))},
                          "geom": p, "area": p.GetArea()})

    # Duplicates: outlines that are (almost) the same as one already kept.
    cell = 50.0
    buckets = {}
    kept = []
    dup = 0
    items.sort(key=lambda it: (it["attrs"]["height"] is None, it["attrs"]["levels"] is None, -it["area"]))
    for it in items:
        xmin, xmax, ymin, ymax = it["geom"].GetEnvelope()
        keys = [(i, j) for i in range(int(xmin // cell), int(xmax // cell) + 1)
                for j in range(int(ymin // cell), int(ymax // cell) + 1)]
        is_dup = False
        seen = set()
        for k in keys:
            for other in buckets.get(k, ()):
                if id(other) in seen:
                    continue
                seen.add(id(other))
                if not other["geom"].Intersects(it["geom"]):
                    continue
                inter = other["geom"].Intersection(it["geom"])
                ia = inter.GetArea() if inter is not None else 0.0
                if ia >= 0.9 * min(other["area"], it["area"]):
                    is_dup = True
                    break
            if is_dup:
                break
        if is_dup:
            dup += 1
            for fld in ("height", "levels", "name"):     # keep what the duplicate knew
                if other["attrs"].get(fld) is None and it["attrs"].get(fld) is not None:
                    other["attrs"][fld] = it["attrs"][fld]
            continue
        kept.append(it)
        for k in keys:
            buckets.setdefault(k, []).append(it)

    small = 0
    out = kept
    if min_width_mm and scale:
        min_m = min_width_mm * scale / 1000.0
        out = []
        for it in kept:
            width = _footprint_width(it["geom"], it["area"])
            if width < min_m:
                small += 1
            else:
                out.append(it)
        log(f"    Buildings narrower than {min_width_mm:g} mm on the print "
            f"({min_m:.1f} m here) left out: {small}")

    fields = [("name", ogr.OFTString, 80, 0), ("building", ogr.OFTString, 24, 0),
              ("height", ogr.OFTReal, 8, 2), ("levels", ogr.OFTReal, 6, 1)]
    _write(shp, epsg, out, fields, ogr.wkbPolygon)
    nh = sum(1 for it in out if it["attrs"]["height"] is not None)
    nl = sum(1 for it in out if it["attrs"]["levels"] is not None)
    log(f"    Buildings: {n_in} in, {dup} duplicate outline(s) removed, {len(out)} written "
        f"({nh} with height in metres, {nl} with levels)")
    return len(out)


# --------------------------------------------------------------- per tile

def split_per_tile(layers, tiles, osm_dir, log, is_canceled):
    """osm/<tile>/<layer>.shp with only the features that touch each tile."""
    for name in os.listdir(osm_dir):
        p = os.path.join(osm_dir, name)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    written = 0
    for t in tiles:
        if is_canceled():
            raise gu.Cancelled()
        if t.get("file", True) is None:
            continue
        x0, y0, x1, y1 = t["bounds"]
        m = 0.01 * max(x1 - x0, y1 - y0)
        box = [x0 - m, y0 - m, x1 + m, y1 + m]
        folder = os.path.join(osm_dir, t["name"])
        for key, shp in layers.items():
            out = os.path.join(folder, f"{key}.shp")
            os.makedirs(folder, exist_ok=True)
            ds = gdal.VectorTranslate(out, shp, format="ESRI Shapefile", spatFilter=box,
                                      layerCreationOptions=["ENCODING=UTF-8"])
            n = ds.GetLayer(0).GetFeatureCount() if ds is not None else 0
            ds = None
            if n == 0:
                ogr.GetDriverByName("ESRI Shapefile").DeleteDataSource(out)
            else:
                written += 1
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
    log(f"  Per-tile copies: {written} file(s) in {os.path.join(osm_dir, '<tile>')}")
    return written
