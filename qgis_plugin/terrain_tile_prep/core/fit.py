"""Fit the tile grid to a DEM you already have.

A DEM that was reprojected, clipped or merged usually has no-data margins or
a tilted footprint, so its rectangular extent is bigger than its data. This
finds the largest axis-aligned rectangle (in the output CRS) that is fully
covered by data, then picks a whole number of tiles that fills it.
"""

import math

import numpy as np
from osgeo import gdal

from . import crs as crsmod
from . import gdalutil as gu


def _largest_rectangle(mask):
    """(r0, c0, r1, c1) inclusive of the largest all-True rectangle, or None."""
    h, w = mask.shape
    heights = np.zeros(w, dtype=np.int64)
    best = (0, None)
    for r in range(h):
        heights = np.where(mask[r], heights + 1, 0)
        stack = []                       # (start column, height)
        row = heights.tolist() + [0]
        for c, hh in enumerate(row):
            start = c
            while stack and stack[-1][1] > hh:
                s0, sh = stack.pop()
                area = sh * (c - s0)
                if area > best[0]:
                    best = (area, (r - sh + 1, s0, r, c - 1))
                start = s0
            if not stack or stack[-1][1] < hh:
                stack.append((start, hh))
    return best[1]


def _outside(empty):
    """Cells of `empty` connected to the border (4-neighbour flood fill)."""
    from collections import deque
    h, w = empty.shape
    out = np.zeros_like(empty)
    q = deque()
    for r in range(h):
        for c in (0, w - 1):
            if empty[r, c] and not out[r, c]:
                out[r, c] = True
                q.append((r, c))
    for c in range(w):
        for r in (0, h - 1):
            if empty[r, c] and not out[r, c]:
                out[r, c] = True
                q.append((r, c))
    while q:
        r, c = q.popleft()
        for rr, cc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
            if 0 <= rr < h and 0 <= cc < w and empty[rr, cc] and not out[rr, cc]:
                out[rr, cc] = True
                q.append((rr, cc))
    return out


def data_rectangle(path, epsg, max_cells=1000):
    """Largest rectangle fully covered by data, as (xmin, ymin, xmax, ymax)
    in EPSG:epsg, plus the raster's whole extent in that CRS."""
    with gu.gdal_exceptions():
        ds = gdal.Open(path)
        gt = ds.GetGeoTransform()
        srs = ds.GetSpatialRef()
        if srs is None:
            raise RuntimeError("The DEM has no coordinate system.")
        b = (gt[0], gt[3] + gt[5] * ds.RasterYSize, gt[0] + gt[1] * ds.RasterXSize, gt[3])
        full = crsmod.transform_bounds(b, crsmod.srs_from_wkt(srs.ExportToWkt()), epsg)
        cell = max(full[2] - full[0], full[3] - full[1]) / max_cells
        native = gu.native_pixel_size_m(path) or cell
        unit_m = crsmod.meters_per_unit(crsmod.srs_from_epsg(epsg)) or 1.0
        cell = max(cell, native / unit_m)
        mem = gdal.Warp("", ds, format="MEM", dstSRS=f"EPSG:{epsg}",
                        outputBounds=full, xRes=cell, yRes=cell,
                        resampleAlg="near", dstAlpha=True, multithread=True)
        alpha = mem.GetRasterBand(mem.RasterCount).ReadAsArray()
        vals = mem.GetRasterBand(1).ReadAsArray()
        mgt = mem.GetGeoTransform()
        mem = None
    mask = (alpha > 0) & np.isfinite(vals)
    if not mask.any():
        raise RuntimeError("The DEM has no valid data.")
    # Holes inside the data (lakes, small gaps) get filled later; only the
    # no-data that reaches the outside edge counts as "outside".
    mask = ~_outside(~mask)
    # Shrink by one cell so the rectangle stays clear of the ragged edge.
    m = mask.copy()
    m[1:, :] &= mask[:-1, :]
    m[:-1, :] &= mask[1:, :]
    m[:, 1:] &= mask[:, :-1]
    m[:, :-1] &= mask[:, 1:]
    rect = _largest_rectangle(m if m.any() else mask)
    r0, c0, r1, c1 = rect
    x0 = mgt[0] + c0 * mgt[1]
    x1 = mgt[0] + (c1 + 1) * mgt[1]
    y1 = mgt[3] + r0 * mgt[5]
    y0 = mgt[3] + (r1 + 1) * mgt[5]
    return (x0, y0, x1, y1), full, float(mask.mean())


def fit_tiles(rect, tile_w_m, tile_h_m, square, px_m, unit_m=1.0):
    """A whole number of tiles close to the requested size that fits inside rect.

    Width: the tile width is adjusted so a whole number of columns spans the
    rectangle. Height: square tiles take as many whole rows as fit (the
    leftover strip is split evenly above and below); non-square tiles get a
    height that fills the rectangle exactly. Sizes are whole DEM pixels.
    Returns (tile_w_m, tile_h_m, cols, rows).
    """
    W = (rect[2] - rect[0]) * unit_m
    H = (rect[3] - rect[1]) * unit_m
    cols = max(1, int(round(W / tile_w_m)))
    tw = math.floor(W / cols / px_m + 1e-9) * px_m
    if square:
        rows = int(math.floor(H / tw + 1e-9))
        if rows < 1:
            tw = math.floor(H / px_m + 1e-9) * px_m
            cols = max(1, int(math.floor(W / tw + 1e-9)))
            rows = 1
        th = tw
    else:
        rows = max(1, int(round(H / tile_h_m)))
        th = math.floor(H / rows / px_m + 1e-9) * px_m
    return tw, th, cols, rows
