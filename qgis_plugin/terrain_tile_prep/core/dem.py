"""Step 1: build the master DEM.

One Float32 GeoTIFF covering the whole tile grid exactly, in the target CRS,
at the chosen pixel size, with elevations in the target CRS's linear unit
(meters for UTM). The Blender add-on assumes Z is in the same unit as X/Y,
so a feet-based source reprojected to UTM has its elevations converted too.
"""

import math
import os

import numpy as np
from osgeo import gdal, osr

from . import crs as crsmod
from . import gdalutil as gu
from . import net

NODATA = -9999.0

SOURCES = {
    "cop30": {
        "label": "Copernicus GLO-30 (global, 30 m, no account needed)",
        "native_m": 30.0,
        "attribution": "Copernicus DEM GLO-30, (c) DLR e.V. 2010-2014 and (c) Airbus Defence "
                       "and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA",
    },
    "cop90": {
        "label": "Copernicus GLO-90 (global, 90 m, no account needed)",
        "native_m": 90.0,
        "attribution": "Copernicus DEM GLO-90, (c) DLR e.V. and Airbus Defence and Space GmbH, "
                       "provided under COPERNICUS by the European Union and ESA",
    },
    "3dep": {
        "label": "USGS 3DEP (United States, best available, down to 1 m)",
        "native_m": 1.0,
        "attribution": "USGS 3D Elevation Program (public domain)",
    },
    "local": {
        "label": "Raster layers / files I already have",
        "native_m": None,
        "attribution": "",
    },
}

THREEDEP_URL = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage"
COP_URL = {
    "cop30": ("https://copernicus-dem-30m.s3.amazonaws.com", "10"),
    "cop90": ("https://copernicus-dem-90m.s3.amazonaws.com", "30"),
}

VERT_UNITS_M = {"m": 1.0, "ftus": crsmod.FTUS, "ft": 0.3048}


_UNIT_WORDS = {
    "m": 1.0, "metre": 1.0, "meter": 1.0, "metres": 1.0, "meters": 1.0,
    "ft": 0.3048, "foot": 0.3048, "feet": 0.3048, "international foot": 0.3048,
    "us survey foot": crsmod.FTUS, "us-ft": crsmod.FTUS, "ftus": crsmod.FTUS,
    "us_survey_foot": crsmod.FTUS, "survey foot": crsmod.FTUS,
}


def vertical_unit_m(path):
    """Meters per elevation unit of a DEM, and how that was decided.

    In order: the band's unit tag, the vertical part of a compound CRS, then
    (common for US LiDAR) the same unit as the horizontal coordinates.
    """
    ds = gdal.Open(path)
    ut = (ds.GetRasterBand(1).GetUnitType() or "").strip().lower()
    if ut in _UNIT_WORDS:
        return _UNIT_WORDS[ut], f"from the file's unit tag '{ut}'"
    srs = ds.GetSpatialRef()
    if srs is not None and srs.IsCompound():
        try:
            v = srs.GetTargetLinearUnits("VERT_CS")
            if v:
                return float(v), "from the file's vertical datum"
        except Exception:
            pass
    h = gu.raster_linear_unit_m(path)
    return h, "assumed the same as the horizontal units"


def _cop_tile_names(wgs_bounds, res_code):
    """Copernicus 1x1 degree tile names covering a lon/lat box (named by SW corner)."""
    w, s, e, n = wgs_bounds
    names = []
    for lat in range(int(math.floor(s)), int(math.ceil(n))):
        for lon in range(int(math.floor(w)), int(math.ceil(e))):
            ns = f"N{lat:02d}" if lat >= 0 else f"S{-lat:02d}"
            ew = f"E{lon:03d}" if lon >= 0 else f"W{-lon:03d}"
            names.append(f"Copernicus_DSM_COG_{res_code}_{ns}_00_{ew}_00_DEM")
    return names


def _copernicus_sources(key, wgs_bounds, cache_dir, feedback, log, is_canceled):
    """Paths GDAL can open for every Copernicus tile over the area.

    Tiles are streamed with /vsicurl/ (only the needed blocks are read). If
    GDAL's own HTTP access fails (proxy, certificates), whole tiles are
    downloaded through QGIS instead. Tiles that don't exist are open ocean.
    """
    base, code = COP_URL[key]
    os.makedirs(cache_dir, exist_ok=True)
    names = _cop_tile_names(wgs_bounds, code)
    log(f"  Copernicus tiles needed: {len(names)}")
    found = []
    stream_ok = True
    for name in names:
        if is_canceled():
            raise gu.Cancelled()
        url = f"{base}/{name}/{name}.tif"
        local = os.path.join(cache_dir, name + ".tif")
        if os.path.exists(local):
            found.append(local)
            continue
        # Existence is checked through QGIS's own networking, so a GDAL
        # connection problem is never mistaken for open sea.
        if not net.exists(url, feedback):
            log(f"    {name}: none (open sea)")
            continue
        if stream_ok:
            try:
                with gu.config(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                               CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
                               GDAL_HTTP_MAX_RETRY="3", GDAL_HTTP_RETRY_DELAY="2"):
                    ds = gdal.Open("/vsicurl/" + url)
                    ds.GetRasterBand(1).ReadRaster(0, 0, 16, 16)   # prove data can be read
                found.append("/vsicurl/" + url)
                log(f"    {name}: streaming")
                continue
            except Exception as e:
                log(f"    GDAL could not stream it ({str(e)[:120]}); downloading whole tiles instead")
                stream_ok = False
        body = net.request_retry(url, feedback=feedback, log=log)
        with open(local + ".part", "wb") as f:
            f.write(body)
        os.replace(local + ".part", local)
        found.append(local)
        log(f"    {name}: downloaded ({len(body) / 1e6:.1f} MB)")
    return found


def build_master(s, grid, paths, log, progress, is_canceled, feedback=None):
    """Create paths['master'] for the grid. Returns stats dict."""
    epsg = s["epsg"]
    dst_srs = crsmod.srs_from_epsg(epsg)
    unit_m = crsmod.meters_per_unit(dst_srs) or 1.0
    gx0, gy0, gx1, gy1 = grid["bounds"]
    px = grid["px"]
    W, H = grid["width_px"], grid["height_px"]
    src_key = s["dem_source"]
    cache = paths["cache"]
    os.makedirs(cache, exist_ok=True)
    master = paths["master"]
    tmp = master.replace(".tif", "_raw.tif")
    resample = s.get("dem_resample", "bilinear")

    # Pad the request a little so resampling at the edges has real neighbours.
    pad = 4 * px
    req_bounds = (gx0 - pad, gy0 - pad, gx1 + pad, gy1 + pad)
    wgs = crsmod.transform_bounds(req_bounds, dst_srs, 4326)
    log(f"  Area (lon/lat): {wgs[0]:.5f}, {wgs[1]:.5f} to {wgs[2]:.5f}, {wgs[3]:.5f}")

    z_scale = 1.0 / unit_m          # source meters -> target units
    init_zero = False

    if src_key in ("cop30", "cop90"):
        sources = _copernicus_sources(src_key, wgs, os.path.join(cache, src_key), feedback, log, is_canceled)
        init_zero = True             # missing tiles and gaps are sea level
        if not sources:
            log("  No Copernicus tiles here: the whole area is open sea (elevation 0).")
        progress(0.25)
    elif src_key == "3dep":
        log(f"  Requesting USGS 3DEP at {grid['px_m']:.3g} m in EPSG:{epsg} ({W} x {H} px)...")
        dl = os.path.join(cache, "3dep_area.tif")
        gu.arcgis_export(THREEDEP_URL, (gx0, gy0, gx1, gy1), W, H, epsg,
                         {"pixelType": "F32", "noData": str(NODATA),
                          "noDataInterpretation": "esriNoDataMatchAny",
                          "interpolation": "RSP_BilinearInterpolation"},
                         dl, os.path.join(cache, "3dep"), feedback=feedback, log=log,
                         progress=lambda f: progress(0.6 * f), is_canceled=is_canceled)
        ds = gdal.Open(dl, gdal.GA_Update)
        ds.GetRasterBand(1).SetNoDataValue(NODATA)
        ds = None
        sources = [dl]
    else:
        sources = list(s.get("dem_files") or [])
        if not sources:
            raise RuntimeError("No elevation rasters were chosen.")
        finest = None
        for path in sources:
            d = gdal.Open(path)
            pm = gu.native_pixel_size_m(path)
            finest = pm if finest is None else min(finest, pm or finest)
            srs = d.GetSpatialRef()
            code = srs.GetAuthorityCode(None) if srs is not None else None
            log(f"  Source: {path}")
            log(f"    {d.RasterXSize:,} x {d.RasterYSize:,} px, {pm:.3g} m pixels, "
                f"{'EPSG:' + code if code else 'CRS without EPSG code'}")
            d = None
        if finest and grid["px_m"] > finest * 1.5:
            log(f"  NOTE: output pixels are {grid['px_m']:g} m but the source has {finest:.3g} m. "
                f"Detail is averaged away; set Pixel size to {finest:.3g} m (Elevation tab) to keep it.")
        vu = s.get("dem_vert_units", "auto")
        if vu == "auto":
            vu_m, why = vertical_unit_m(sources[0])
            name = "meters" if abs(vu_m - 1) < 1e-9 else (
                "US survey feet" if abs(vu_m - crsmod.FTUS) < 1e-9 else
                "feet" if abs(vu_m - 0.3048) < 1e-9 else f"{vu_m:g} m units")
            log(f"  Elevation units: {name} ({why}). If that's wrong, set Elevation units "
                f"on the Elevation tab.")
        else:
            vu_m = VERT_UNITS_M[vu]
        z_scale = vu_m / unit_m

    if is_canceled():
        raise gu.Cancelled()

    log(f"  Warping to EPSG:{epsg}, {grid['px_m']:.3g} m pixels, {W} x {H} px "
        f"({W * H * 4 / 1e6:.0f} MB)...")
    wopts = dict(
        format="GTiff",
        outputBounds=(gx0, gy0, gx1, gy1),
        width=W, height=H,
        dstSRS=f"EPSG:{epsg}",
        resampleAlg=resample,
        outputType=gdal.GDT_Float32,
        creationOptions=gu.GTIFF_MASTER,
        multithread=True,
        warpMemoryLimit=512 * 1024 * 1024,
        callback=gu.callback(lambda f: progress(0.6 + 0.25 * f) if src_key == "3dep"
                             else progress(0.25 + 0.6 * f), is_canceled),
    )
    if init_zero:
        wopts["warpOptions"] = ["INIT_DEST=0"]
        wopts["dstNodata"] = None
    else:
        wopts["dstNodata"] = NODATA
        wopts["warpOptions"] = ["INIT_DEST=NO_DATA"]

    src_list = sources
    if src_key == "local" and len(sources) > 1:
        wkts = set()
        for p in sources:
            d = gdal.Open(p)
            wkts.add(d.GetProjection())
            d = None
        if len(wkts) == 1:
            vrt = os.path.join(cache, "local_sources.vrt")
            gdal.BuildVRT(vrt, sources)
            src_list = [vrt]

    if src_list:
        with gu.config(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                       CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif"):
            ds = gdal.Warp(tmp, src_list, **wopts)
        if ds is None:
            raise RuntimeError("GDAL could not build the master DEM.")
        ds = None
    else:
        drv = gdal.GetDriverByName("GTiff")
        ds = drv.Create(tmp, W, H, 1, gdal.GDT_Float32, gu.GTIFF_MASTER)
        ds.SetGeoTransform((gx0, px, 0, gy1, 0, -px))
        ds.SetProjection(dst_srs.ExportToWkt())
        ds.GetRasterBand(1).Fill(0)
        ds = None

    if is_canceled():
        raise gu.Cancelled()

    stats = _finish(tmp, master, z_scale, s, log, progress, is_canceled)
    if stats["max"] * unit_m > 8900:
        log("  WARNING: elevations above 8,900 m are higher than Everest. The source is probably "
            "in feet: set Elevation units on the Elevation tab and run step 1 again.")
    try:
        os.remove(tmp)
    except OSError:
        pass
    progress(1.0)
    return stats


def _finish(tmp, master, z_scale, s, log, progress, is_canceled):
    """Scale Z, fill voids and write the final master GeoTIFF."""
    ds = gdal.Open(tmp, gdal.GA_Update)
    band = ds.GetRasterBand(1)
    nd = band.GetNoDataValue()
    W, H = ds.RasterXSize, ds.RasterYSize
    step = max(1, 4 * 1024 * 1024 // max(1, W))     # ~16 MB of rows at a time

    if abs(z_scale - 1.0) > 1e-12:
        log(f"  Scaling elevations by {z_scale:.6f} to match the horizontal units")
        for r0 in range(0, H, step):
            n = min(step, H - r0)
            a = band.ReadAsArray(0, r0, W, n)
            ok = a != nd if nd is not None else np.ones(a.shape, bool)
            a[ok] *= z_scale
            band.WriteArray(a, 0, r0)
        band.FlushCache()

    def count_voids():
        if nd is None:
            return 0
        c = 0
        for r0 in range(0, H, step):
            n = min(step, H - r0)
            c += int(np.count_nonzero(band.ReadAsArray(0, r0, W, n) == nd))
        return c

    voids = count_voids()
    if voids:
        pct = 100.0 * voids / (W * H)
        log(f"  Pixels with no data: {voids:,} ({pct:.2f}%)")
        if s.get("dem_fill_voids", True):
            dist = int(s.get("dem_fill_distance", 100))
            log(f"  Filling voids by interpolation (up to {dist} px)...")
            gdal.FillNodata(targetBand=band, maskBand=None, maxSearchDist=dist,
                            smoothingIterations=0,
                            callback=gu.callback(lambda f: progress(0.88 + 0.08 * f), is_canceled))
            band.FlushCache()
            left = count_voids()
            if left:
                # Large holes (outside the data's coverage): set them to the
                # lowest real elevation so the tile stays printable and flat there.
                lo = None
                for r0 in range(0, H, step):
                    a = band.ReadAsArray(0, r0, W, min(step, H - r0))
                    v = a[a != nd]
                    if v.size:
                        m = float(v.min())
                        lo = m if lo is None else min(lo, m)
                if lo is None:
                    lo = 0.0
                for r0 in range(0, H, step):
                    n = min(step, H - r0)
                    a = band.ReadAsArray(0, r0, W, n)
                    a[a == nd] = lo
                    band.WriteArray(a, 0, r0)
                log(f"  {left:,} pixels too far from data were set to the lowest elevation ({lo:.1f})")
            band.DeleteNoDataValue()
    elif nd is not None:
        band.DeleteNoDataValue()

    band.FlushCache()
    ds = None

    gdal.Translate(master, tmp, format="GTiff", creationOptions=gu.GTIFF_MASTER)
    md = gdal.Open(master)
    b = md.GetRasterBand(1)
    mn, mx, mean, _ = b.ComputeStatistics(False)
    has_nd = b.GetNoDataValue() is not None
    md = None
    log(f"  Elevation range: {mn:.1f} to {mx:.1f} (relief {mx - mn:.1f})")
    return {"min": mn, "max": mx, "mean": mean, "voids_left": has_nd}
