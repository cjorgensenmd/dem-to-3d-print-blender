"""Synthetic water and stream shapefiles (EPSG:3857) over the make_dems.py
tiles, reproducing the quirks of real OSM water exported by QGIS:
  - a long, winding river polygon crossing two tiles (the shape that the old
    subdivide-and-shrinkwrap code fanned out over the land),
  - an island in the river (a hole ring),
  - a second outer ring in the same record wound the "wrong" way (QGIS
    clipping writes these),
  - a separate pond, and stream lines (one of them multi-part)."""
import numpy as np, shapefile, os, shutil
os.makedirs("shp", exist_ok=True)
x0, y0 = -11660000.0, 4705000.0
def ring_cw(pts):            # shapefile outer rings are clockwise
    a = 0.5 * sum(x1*y2 - x2*y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))
    return pts[::-1] if a > 0 else pts
def close(p): return p + [p[0]]
# River: centreline sweeps west->east across the two southern tiles
xs = np.linspace(x0 - 60, x0 + 1580, 400)
yc = y0 + 380 + 210 * np.sin((xs - x0) / 260)
dy = np.gradient(yc, xs); n = np.column_stack([-dy, np.ones_like(dy)]); n /= np.linalg.norm(n, axis=1)[:, None]
half = 14 + 4 * np.sin(xs / 37)
left = np.column_stack([xs, yc]) + n * half[:, None]
right = np.column_stack([xs, yc]) - n * half[:, None]
river = [tuple(p) for p in left] + [tuple(p) for p in right[::-1]]
river = ring_cw(river)
# island: small ellipse in the river (hole: counter-clockwise)
cx = x0 + 300; cy = float(np.interp(cx, xs, yc))
t = np.linspace(0, 2*np.pi, 24, endpoint=False)
island = [(cx + 30*np.cos(a), cy + 6*np.sin(a)) for a in t]
island = ring_cw(island)[::-1]
# second outer ring in the same record, wound counter-clockwise: a lake in the NW tile
lake = [(x0 + 200 + 70*np.cos(a), y0 + 1100 + 45*np.sin(a)) for a in t]
lake = ring_cw(lake)[::-1]
w = shapefile.Writer("shp/water", shapeType=shapefile.POLYGON)
w.field("name", "C"); w.field("natural", "C"); w.field("water", "C")
# second river piece in the same record, wound the other way (as QGIS writes them)
piece = [(x0 + 1300 + 40*np.cos(a), y0 + 380 + 210*np.sin((1300)/260) + 10*np.sin(a)) for a in t]
piece = ring_cw(piece)[::-1]
w.poly([close(river), close(island), close(piece)]); w.record("Test River", "water", "river")
w.poly([close(ring_cw(lake))]); w.record("Test Lake", "water", "lake")
pond = ring_cw([(x0 + 560 + 25*np.cos(a), y0 + 1400 + 18*np.sin(a)) for a in t])
w.poly([close(pond)]); w.record("", "water", "")
w.close()
s = shapefile.Writer("shp/streams", shapeType=shapefile.POLYLINE)
s.field("name", "C"); s.field("waterway", "C")
a = np.linspace(0, 1, 60)
s.line([[(x0 + 600 + 120*np.sin(4*u), y0 + 1500 - 1100*u) for u in a]]); s.record("Creek", "stream")
s.line([[(x0 + 900 + 300*u, y0 + 700 - 300*u + 40*np.sin(9*u)) for u in a],
        [(x0 + 100 + 200*u, y0 + 1300 + 100*u) for u in a]]); s.record("Branch", "stream")
s.close()
for n_ in ("water", "streams"):
    shutil.copy("shp/roads.prj", f"shp/{n_}.prj")
print("water + streams written")

# Buildings: height field, levels only, neither; an L shape, a courtyard, one across a tile edge
b = shapefile.Writer("shp/buildings", shapeType=shapefile.POLYGON)
b.field("name", "C"); b.field("height", "C"); b.field("levels", "C")
def rect(cx, cy, w_, h_):
    return ring_cw([(cx - w_/2, cy - h_/2), (cx + w_/2, cy - h_/2), (cx + w_/2, cy + h_/2), (cx - w_/2, cy + h_/2)])
b.poly([close(rect(x0 + 120, y0 + 150, 30, 20))]); b.record("tall", "40", "")
b.poly([close(rect(x0 + 200, y0 + 150, 30, 20))]); b.record("five floors", "", "5")
b.poly([close(rect(x0 + 280, y0 + 150, 30, 20))]); b.record("unknown", "", "")
L_ = ring_cw([(x0+400, y0+120), (x0+460, y0+120), (x0+460, y0+140), (x0+420, y0+140), (x0+420, y0+190), (x0+400, y0+190)])
b.poly([close(L_)]); b.record("L shape", "15 m", "")
outer = rect(x0 + 560, y0 + 160, 60, 60); court = rect(x0 + 560, y0 + 160, 30, 30)[::-1]
b.poly([close(outer), close(court)]); b.record("courtyard", "", "3")
b.poly([close(rect(x0 + 760, y0 + 250, 40, 24))]); b.record("across the edge", "20", "")
b.close()
shutil.copy("shp/roads.prj", "shp/buildings.prj")
print("buildings written")
