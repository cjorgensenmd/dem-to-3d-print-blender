"""Step 2: cut the master DEM into tiles and write the tile grid shapefile."""

import os

import numpy as np
from osgeo import gdal, ogr

from . import gdalutil as gu


def cut_tiles(s, grid, paths, log, progress, is_canceled):
    master = paths["master"]
    if not os.path.exists(master):
        raise RuntimeError("There is no master DEM yet. Run the Elevation step first.")
    ds = gdal.Open(master)
    gt = ds.GetGeoTransform()
    gx0, gy0, gx1, gy1 = grid["bounds"]
    W, H = ds.RasterXSize, ds.RasterYSize
    if (abs(gt[0] - gx0) > grid["px"] * 0.01 or abs(gt[3] - gy1) > grid["px"] * 0.01
            or abs(gt[1] - grid["px"]) > grid["px"] * 1e-6
            or W != grid["width_px"] or H != grid["height_px"]):
        raise RuntimeError("The master DEM was made for a different grid or pixel size. "
                           "Run the Elevation step again.")
    band = ds.GetRasterBand(1)
    nd = band.GetNoDataValue()

    out_dir = paths["dem_tiles"]
    os.makedirs(out_dir, exist_ok=True)
    gu.clear_rasters(out_dir, log)

    skip_empty = s.get("skip_empty_tiles", True)
    flat_tol = float(s.get("flat_tolerance", 0.0))
    records = []
    n = len(grid["tiles"])
    written = 0
    for i, t in enumerate(grid["tiles"]):
        if is_canceled():
            raise gu.Cancelled()
        xoff, yoff, xs, ys = t["px_window"]
        a = band.ReadAsArray(xoff, yoff, xs, ys)
        valid = a != nd if nd is not None else np.ones(a.shape, bool)
        nvalid = int(np.count_nonzero(valid))
        zmin = float(a[valid].min()) if nvalid else None
        zmax = float(a[valid].max()) if nvalid else None
        empty = nvalid == 0
        flat = (not empty) and flat_tol > 0 and (zmax - zmin) <= flat_tol
        rec = dict(t)
        rec.update({"zmin": zmin, "zmax": zmax, "empty": empty, "flat": flat, "file": None})
        if (empty or flat) and skip_empty:
            log(f"  {t['name']}: skipped ({'no data' if empty else 'flat'})")
        else:
            path = os.path.join(out_dir, t["name"] + ".tif")
            gdal.Translate(path, ds, format="GTiff", srcWin=[xoff, yoff, xs, ys],
                           creationOptions=gu.GTIFF_PLAIN)
            if nd is not None and nvalid == xs * ys:
                d = gdal.Open(path, gdal.GA_Update)
                d.GetRasterBand(1).DeleteNoDataValue()
                d = None
            rec["file"] = path
            written += 1
        records.append(rec)
        progress((i + 1) / n)
    ds = None
    log(f"  Wrote {written} DEM tile(s) of {grid['tile_px_w']} x {grid['tile_px_h']} px to {out_dir}")
    write_grid_shp(paths["grid_shp"], s["epsg"], records)
    return records


def write_grid_shp(path, epsg, records):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    feats = []
    for r in records:
        feats.append(({
            "name": r["name"], "row": r["row"], "col": r["col"],
            "zmin": r.get("zmin"), "zmax": r.get("zmax"),
            "printed": 0 if r.get("file") is None and "file" in r else 1,
        }, r["bounds"]))
    gu.write_polygons_shp(path, epsg, feats, [
        ("name", ogr.OFTString, 24), ("row", ogr.OFTInteger, 0), ("col", ogr.OFTInteger, 0),
        ("zmin", ogr.OFTReal, 0), ("zmax", ogr.OFTReal, 0), ("printed", ogr.OFTInteger, 0)])
