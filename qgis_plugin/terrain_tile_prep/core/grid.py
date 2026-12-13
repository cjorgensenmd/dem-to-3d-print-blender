"""Tile grid: how the area of interest is divided into printable tiles.

Every length the user types is in meters. The grid itself is stored in the
target CRS's own units, and every tile edge falls exactly on a DEM pixel
edge, so neighbouring tiles share an edge with no gap and no overlap.
Rows are numbered from the north, columns from the west, both from 1.
"""

import math


ALIGN_CENTER = "center"     # grid centred on the area
ALIGN_SW = "sw"             # grid starts at the area's south-west corner
ALIGN_SNAP = "snap"         # grid lines on round multiples of the tile size

EDGE_EXTEND = "extend"      # partial tiles at the edge become whole tiles (area fully covered)
EDGE_INSIDE = "inside"      # only tiles that fit completely inside the area


def tile_name(prefix, row, col, rows, cols):
    """<prefix>_RRCC. The Blender add-on labels each tile with the longest run
    of digits in its file name, so RRCC (row then column) is what gets
    printed on the tile's south face."""
    w = 3 if max(rows, cols) > 99 else 2
    return f"{prefix}_{row:0{w}d}{col:0{w}d}"


def safe_prefix(name):
    """File-system-safe prefix with no digits, so the tile's RRCC stays the
    longest digit run (the add-on's label)."""
    out = []
    for ch in name.strip():
        if ch.isalpha():
            out.append(ch)
        elif ch in " -_" and out and out[-1] != "_":
            out.append("_")
    s = "".join(out).strip("_")
    return s or "Terrain"


def counts_tile_size(aoi, cols, rows, px_m, unit_m=1.0, square=True):
    """Tile size (meters, whole DEM pixels) so cols x rows tiles fit inside the area."""
    w_m = (aoi[2] - aoi[0]) * unit_m
    h_m = (aoi[3] - aoi[1]) * unit_m
    tw = w_m / max(1, int(cols))
    th = h_m / max(1, int(rows))
    if square:
        tw = th = min(tw, th)
    tw = max(1, math.floor(tw / px_m + 1e-9)) * px_m
    th = max(1, math.floor(th / px_m + 1e-9)) * px_m
    return tw, th


def compute_grid(aoi, tile_w_m, tile_h_m, px_m, unit_m=1.0, align=ALIGN_CENTER,
                 edge=EDGE_EXTEND, prefix="Terrain", counts=None, square=True):
    """Lay out the tile grid.

    aoi        (xmin, ymin, xmax, ymax) in the target CRS
    tile_w_m   tile width on the ground, meters
    tile_h_m   tile height on the ground, meters
    px_m       DEM pixel size, meters
    unit_m     meters per CRS unit (1.0 for UTM, 0.3048006 for US-foot CRSs)
    counts     (cols, rows): exactly that many tiles, sized to fit inside the
               area and centred in it (tile_w_m/tile_h_m, align and edge are
               ignored)
    """
    xmin, ymin, xmax, ymax = aoi
    if xmax <= xmin or ymax <= ymin:
        raise ValueError("The area of interest is empty.")
    if px_m <= 0 or tile_w_m <= 0 or tile_h_m <= 0:
        raise ValueError("Tile size and pixel size must be positive.")

    if counts:
        tile_w_m, tile_h_m = counts_tile_size(aoi, counts[0], counts[1], px_m, unit_m, square)
    px = px_m / unit_m
    tpw = max(1, int(round(tile_w_m / px_m)))     # pixels per tile, across
    tph = max(1, int(round(tile_h_m / px_m)))
    tw = tpw * px                                  # exact tile size, CRS units
    th = tph * px
    aw, ah = xmax - xmin, ymax - ymin

    def count(length, size):
        n = length / size
        if edge == EDGE_INSIDE:
            return max(1, int(math.floor(n + 1e-9)))
        return max(1, int(math.ceil(n - 1e-9)))

    if counts:
        cols, rows = max(1, int(counts[0])), max(1, int(counts[1]))
        # Centre, then round the origin up to a pixel edge so the grid stays inside.
        gx0 = math.ceil(((xmin + xmax) / 2.0 - cols * tw / 2.0) / px - 1e-9) * px
        gy0 = math.ceil(((ymin + ymax) / 2.0 - rows * th / 2.0) / px - 1e-9) * px
        if gx0 + cols * tw > xmax + 1e-6:
            gx0 -= px
        if gy0 + rows * th > ymax + 1e-6:
            gy0 -= px
    elif align == ALIGN_SNAP:
        gx0 = math.floor(xmin / tw + 1e-9) * tw if edge == EDGE_EXTEND else math.ceil(xmin / tw - 1e-9) * tw
        gy0 = math.floor(ymin / th + 1e-9) * th if edge == EDGE_EXTEND else math.ceil(ymin / th - 1e-9) * th
        cols = count(xmax - gx0, tw) if edge == EDGE_EXTEND else max(1, int(math.floor((xmax - gx0) / tw + 1e-9)))
        rows = count(ymax - gy0, th) if edge == EDGE_EXTEND else max(1, int(math.floor((ymax - gy0) / th + 1e-9)))
    else:
        cols = count(aw, tw)
        rows = count(ah, th)
        if align == ALIGN_SW:
            gx0 = xmin
            gy0 = ymin
        else:
            gx0 = (xmin + xmax) / 2.0 - cols * tw / 2.0
            gy0 = (ymin + ymax) / 2.0 - rows * th / 2.0
        # Grid lines on whole multiples of the pixel size: tidy numbers and
        # the same pixel lattice if the job is re-run with another tile size.
        gx0 = round(gx0 / px) * px
        gy0 = round(gy0 / px) * px

    gx1 = gx0 + cols * tw
    gy1 = gy0 + rows * th

    tiles = []
    for r in range(rows):
        for c in range(cols):
            tx0 = gx0 + c * tw
            ty1 = gy1 - r * th
            tiles.append({
                "name": tile_name(prefix, r + 1, c + 1, rows, cols),
                "row": r + 1,
                "col": c + 1,
                "bounds": (tx0, ty1 - th, tx0 + tw, ty1),
                "px_window": (c * tpw, r * tph, tpw, tph),   # xoff, yoff, xsize, ysize in the master DEM
            })

    return {
        "bounds": (gx0, gy0, gx1, gy1),
        "cols": cols,
        "rows": rows,
        "tile_w": tw,
        "tile_h": th,
        "tile_w_m": tw * unit_m,
        "tile_h_m": th * unit_m,
        "tile_px_w": tpw,
        "tile_px_h": tph,
        "px": px,
        "px_m": px_m,
        "unit_m": unit_m,
        "width_px": cols * tpw,
        "height_px": rows * tph,
        "tiles": tiles,
    }


def describe(grid, print_width_mm):
    """Numbers worth showing the user about a grid."""
    scale = grid["tile_w_m"] * 1000.0 / print_width_mm if print_width_mm else 0
    print_h = print_width_mm * grid["tile_h_m"] / grid["tile_w_m"] if grid["tile_w_m"] else 0
    return {
        "tiles": grid["cols"] * grid["rows"],
        "cols": grid["cols"],
        "rows": grid["rows"],
        "tile_w_m": grid["tile_w_m"],
        "tile_h_m": grid["tile_h_m"],
        "tile_px": (grid["tile_px_w"], grid["tile_px_h"]),
        "mm_per_px": print_width_mm / grid["tile_px_w"] if grid["tile_px_w"] else 0,
        "scale": scale,
        "print_tile_mm": (print_width_mm, print_h),
        "mosaic_mm": (print_width_mm * grid["cols"], print_h * grid["rows"]),
        "area_km2": grid["tile_w_m"] * grid["tile_h_m"] * grid["cols"] * grid["rows"] / 1e6,
        "master_px": (grid["width_px"], grid["height_px"]),
    }
