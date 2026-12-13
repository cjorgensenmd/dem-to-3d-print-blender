"""Write three adjacent synthetic DEM tiles (EPSG:3857, 1 m pixels) that
BlenderGIS can read without GDAL: tifffile for the raster (it writes the
SamplesPerPixel tag that BlenderGIS's TIFF reader requires) plus a .tfw world
file for the georeferencing."""
import numpy as np, tifffile, os
os.makedirs("dems", exist_ok=True)
W = 760; res = 1.0
x0, y0 = -11660000.0, 4705000.0
# (centre x, centre y, semi-axis x, semi-axis y) of the lake and pond in make_water.py
LAKES = [(x0 + 200, y0 + 1100, 70, 45), (x0 + 560, y0 + 1400, 25, 18)]
def _z(X, Y):
    return 1900 + 40 * np.sin((X - x0) / 120) + 30 * np.cos((Y - y0) / 90) + 0.08 * (X - x0) + 0.05 * (Y - y0)
LAKE_Z = {(lx, ly): float(_z(np.linspace(lx - ax, lx + ax, 50)[:, None], np.linspace(ly - ay, ly + ay, 50)[None, :]).min())
          for lx, ly, ax, ay in LAKES}
for nm, (ox, oy) in zip(["LD32251344", "LD32251345", "LD32261344"], [(0, 0), (0, 1), (1, 0)]):
    left = x0 + ox * W * res; top = y0 + (oy + 1) * W * res
    X, Y = np.meshgrid(left + np.arange(W) * res, top - np.arange(W) * res)
    z = (1900 + 40 * np.sin((X - x0) / 120) + 30 * np.cos((Y - y0) / 90)
         + 0.08 * (X - x0) + 0.05 * (Y - y0)).astype("float32")
    # LiDAR DEMs are hydro-flattened: lakes are flat (see make_water.py LAKES)
    for (lx, ly, ax, ay) in LAKES:
        m = ((X - lx) / (ax + 6)) ** 2 + ((Y - ly) / (ay + 6)) ** 2 <= 1
        if m.any():
            z[m] = LAKE_Z[(lx, ly)]
    tifffile.imwrite(f"dems/{nm}.tif", z, photometric="minisblack")
    with open(f"dems/{nm}.tfw", "w") as w:
        w.write(f"{res}\n0\n0\n{-res}\n{left + res/2}\n{top - res/2}\n")
    print(nm, z.min(), z.max())
