"""GDAL odds and ends shared by the pipeline steps."""

import contextlib
import hashlib
import json
import math
import os

from osgeo import gdal, ogr, osr

from . import net

GTIFF_MASTER = ["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=3", "BIGTIFF=IF_SAFER"]
# Tiles and imagery are read by Blender, not GDAL: keep them plain.
GTIFF_PLAIN = []
GTIFF_RGB = ["COMPRESS=LZW", "PHOTOMETRIC=RGB"]


@contextlib.contextmanager
def gdal_exceptions():
    """Turn on GDAL/OGR/OSR exceptions for a block without leaving them on."""
    if hasattr(gdal, "ExceptionMgr"):
        with gdal.ExceptionMgr(useExceptions=True), ogr.ExceptionMgr(useExceptions=True), \
                osr.ExceptionMgr(useExceptions=True):
            yield
    else:  # GDAL < 3.7
        prev = (gdal.GetUseExceptions(), ogr.GetUseExceptions(), osr.GetUseExceptions())
        gdal.UseExceptions(); ogr.UseExceptions(); osr.UseExceptions()
        try:
            yield
        finally:
            if not prev[0]:
                gdal.DontUseExceptions()
            if not prev[1]:
                ogr.DontUseExceptions()
            if not prev[2]:
                osr.DontUseExceptions()


@contextlib.contextmanager
def config(**opts):
    """Thread-local GDAL config options for a block."""
    old = {k: gdal.GetThreadLocalConfigOption(k, None) for k in opts}
    for k, v in opts.items():
        gdal.SetThreadLocalConfigOption(k, None if v is None else str(v))
    try:
        yield
    finally:
        for k, v in old.items():
            gdal.SetThreadLocalConfigOption(k, v)


class Cancelled(Exception):
    pass


def callback(progress=None, is_canceled=None):
    """GDAL progress callback that reports 0..1 and aborts on cancel."""
    def cb(pct, _msg, _data):
        if is_canceled is not None and is_canceled():
            return 0
        if progress is not None:
            progress(max(0.0, min(1.0, pct)))
        return 1
    return cb


def clear_rasters(folder, log=None):
    """Remove GeoTIFFs and their side-car files from a folder this plugin owns,
    so a batch never picks up tiles from an earlier grid."""
    if not os.path.isdir(folder):
        return 0
    n = 0
    for name in os.listdir(folder):
        low = name.lower()
        if low.endswith((".tif", ".tiff", ".tfw", ".wld", ".aux.xml", ".ovr", ".png", ".obj", ".mtl")):
            try:
                os.remove(os.path.join(folder, name))
                n += 1
            except OSError:
                pass
    if n and log:
        log(f"  Removed {n} old file(s) from {folder}")
    return n


def native_pixel_size_m(path):
    """Approximate pixel size of a raster in meters (None if unknown)."""
    with gdal_exceptions():
        ds = gdal.Open(path)
        gt = ds.GetGeoTransform()
        wkt = ds.GetProjection()
        if not wkt:
            return None
        srs = osr.SpatialReference(wkt=wkt)
        px = (abs(gt[1]) + abs(gt[5])) / 2.0
        if srs.IsGeographic():
            lat = gt[3] + gt[5] * ds.RasterYSize / 2.0
            return px * 111320.0 * math.cos(math.radians(lat)) ** 0.5
        return px * srs.GetLinearUnits()


def raster_linear_unit_m(path):
    """Meters per horizontal unit of a raster's CRS (1.0 if geographic/unknown)."""
    with gdal_exceptions():
        ds = gdal.Open(path)
        wkt = ds.GetProjection()
    if not wkt:
        return 1.0
    srs = osr.SpatialReference(wkt=wkt)
    if srs.IsGeographic():
        return 1.0
    return float(srs.GetLinearUnits())


def assign_georef(path_in, path_out, bounds, epsg, creation=None):
    """Copy a raster, stamping it with bounds (xmin, ymin, xmax, ymax) and EPSG."""
    xmin, ymin, xmax, ymax = bounds
    gdal.Translate(path_out, path_in, format="GTiff",
                   outputBounds=[xmin, ymax, xmax, ymin],
                   outputSRS=f"EPSG:{epsg}",
                   creationOptions=creation or ["TILED=YES", "COMPRESS=DEFLATE"])


def arcgis_export(url, bounds, width, height, epsg, params, out_path, cache_dir,
                  feedback=None, log=None, max_px=4000, progress=None, is_canceled=None,
                  creation=None, expect_bands=None):
    """Download an area from an ArcGIS ImageServer/MapServer 'export' endpoint.

    The request is split into chunks of at most max_px pixels a side; chunks
    are cached in cache_dir (keyed by the request) and mosaicked into
    out_path, a GeoTIFF in EPSG:epsg with exactly the given bounds and size.
    """
    os.makedirs(cache_dir, exist_ok=True)
    xmin, ymin, xmax, ymax = bounds
    sx = (xmax - xmin) / width
    sy = (ymax - ymin) / height
    nx = max(1, int(math.ceil(width / max_px)))
    ny = max(1, int(math.ceil(height / max_px)))
    chunks = []
    total = nx * ny
    done = 0
    for j in range(ny):
        r0 = j * height // ny
        r1 = (j + 1) * height // ny
        for i in range(nx):
            if is_canceled is not None and is_canceled():
                raise Cancelled()
            c0 = i * width // nx
            c1 = (i + 1) * width // nx
            cb = (xmin + c0 * sx, ymax - r1 * sy, xmin + c1 * sx, ymax - r0 * sy)
            w, h = c1 - c0, r1 - r0
            q = dict(params)
            q.update({
                "bbox": ",".join(f"{v:.4f}" for v in cb),
                "bboxSR": epsg, "imageSR": epsg,
                "size": f"{w},{h}",
                "format": "tiff", "f": "image",
                "adjustAspectRatio": "false",
            })
            key = hashlib.sha1((url + json.dumps(q, sort_keys=True)).encode()).hexdigest()[:20]
            raw = os.path.join(cache_dir, f"{key}_raw.tif")
            geo = os.path.join(cache_dir, f"{key}.tif")
            if not os.path.exists(geo):
                body = net.request_retry(url, q, feedback=feedback, log=log)
                if not net.looks_like_tiff(body):
                    msg = body[:300].decode("utf-8", "replace")
                    raise RuntimeError(f"The server did not return an image: {msg}")
                with open(raw, "wb") as f:
                    f.write(body)
                # Re-stamp georeferencing: the server's own tags vary by version.
                assign_georef(raw, geo, cb, epsg)
                os.remove(raw)
            chunks.append(geo)
            done += 1
            if progress:
                progress(done / total)

    vrt = out_path + ".vrt"
    gdal.BuildVRT(vrt, chunks, bandList=expect_bands)
    gdal.Translate(out_path, vrt, format="GTiff", width=width, height=height,
                   outputBounds=[xmin, ymax, xmax, ymin],
                   creationOptions=creation or ["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER"])
    try:
        os.remove(vrt)
    except OSError:
        pass
    return out_path


def write_polygons_shp(path, epsg, features, fields):
    """Write a polygon shapefile. features: [(dict_of_attrs, (xmin,ymin,xmax,ymax) or ogr.Geometry)].
    fields: [(name, ogr type, width)]."""
    drv = ogr.GetDriverByName("ESRI Shapefile")
    if os.path.exists(path):
        drv.DeleteDataSource(path)
    ds = drv.CreateDataSource(path)
    lyr = ds.CreateLayer(os.path.splitext(os.path.basename(path))[0], srs_epsg(epsg),
                         ogr.wkbPolygon, options=["ENCODING=UTF-8"])
    for name, typ, width in fields:
        fd = ogr.FieldDefn(name, typ)
        if width:
            fd.SetWidth(width)
        lyr.CreateField(fd)
    defn = lyr.GetLayerDefn()
    for attrs, g in features:
        f = ogr.Feature(defn)
        for k, v in attrs.items():
            if v is not None:
                f.SetField(k, v)
        if not isinstance(g, ogr.Geometry):
            g = rect_geom(g)
        f.SetGeometry(g)
        lyr.CreateFeature(f)
        f = None
    ds = None


def srs_epsg(epsg):
    s = osr.SpatialReference()
    s.ImportFromEPSG(int(epsg))
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def rect_geom(b):
    xmin, ymin, xmax, ymax = b
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((xmin, ymin), (xmin, ymax), (xmax, ymax), (xmax, ymin), (xmin, ymin)):
        ring.AddPoint_2D(x, y)
    poly = ogr.Geometry(ogr.wkbPolygon)
    poly.AddGeometry(ring)
    return poly
