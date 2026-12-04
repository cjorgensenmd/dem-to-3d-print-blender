import sys, os, types, math, time, importlib.util
import bpy, bmesh, numpy as np
from mathutils import Vector

spec = importlib.util.spec_from_file_location("dem", __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "dem_to_3d_print.py"))
dem = importlib.util.module_from_spec(spec); spec.loader.exec_module(dem)
dem.register()

# clean scene
bpy.ops.wm.read_factory_settings(use_empty=True)
dem.register() if not hasattr(bpy.types.Scene, "dem_print_props") else None
scene = bpy.context.scene
props = scene.dem_print_props
props.output_width = 200.0
props.mounting_hole_inset = 10.0
props.mounting_hole_diameter = 3.0
props.mounting_hole_depth = 10.0
props.trunk_hollow = "AUTO"
props.label_mode = "SIDE"
BASE_MM = float(os.environ.get("BASE_MM","3"))
props.use_trunk_base = True
props.trunk_edge_wall = 2.5
props.trunk_overhang_angle = 45.0
props.trunk_hole_margin = 4.0

# --- synthetic terrain in "feet": 2500 ft tile, relief ~400 ft ---------
import os
W = 2500.0; N = int(os.environ.get("NGRID","400"))
def zfun(x, y):
    z = 6200 + 120*math.sin(x/400) + 90*math.cos(y/300) + 0.05*x
    # steep valley running into the west edge (perpendicular) and one running
    # parallel just inside the south edge (tests the skin limit)
    z -= 150*math.exp(-((y-1500)/60)**2) * max(0, 1 - x/900)
    z -= 120*math.exp(-((y-40)/25)**2)
    return z
bm = bmesh.new()
vs = [[bm.verts.new((i*W/N, j*W/N, zfun(i*W/N, j*W/N))) for i in range(N+1)] for j in range(N+1)]
for j in range(N):
    for i in range(N):
        bm.faces.new((vs[j][i], vs[j][i+1], vs[j+1][i+1], vs[j+1][i]))
me = bpy.data.meshes.new("DEM"); bm.to_mesh(me); bm.free()
obj = bpy.data.objects.new("DEM", me); scene.collection.objects.link(obj)
bpy.context.view_layer.objects.active = obj

S = types.SimpleNamespace(_unit_label="ft", _unit_scale=3.28)
OP = dem.DEMPRINT_OT_Process
for name in ("extrude_base","cut_flat_bottom","add_mounting_holes","shape_trunk_base","_dips_below_envelope","_boolean_apply","_make_inlay_label","calculate_cut_elevation"):
    setattr(S, name, types.MethodType(getattr(OP, name), S))

S.extrude_base(obj, 7000)
zmin = min(v.co.z for v in obj.data.vertices[: (N+1)**2])
# constant manual cut ~ 8 mm (at print scale) below lowest point: 8mm * 12.5 ft/mm
k = W/200.0
props.base_below_lowest = BASE_MM
cut = S.calculate_cut_elevation(obj, props) if False else zmin - BASE_MM*k
print("cut", cut)
t_c=time.time(); S.cut_flat_bottom(obj, cut); print(f"flat cut {time.time()-t_c:.1f}s")
print("after cut verts", len(obj.data.vertices), "dims", tuple(round(d,1) for d in obj.dimensions))

# road overlay: a ribbon crossing the east edge, 20 ft below to 3 ft above terrain
rb = bmesh.new()
pts = []
for t in np.linspace(1800, 2500, 60):
    pts.append((t, 1200.0))
top=[];bot=[]
for (x,y) in pts:
    for dy in (-15, 15):
        z = zfun(x, y+dy)
        top.append(rb.verts.new((x, y+dy, z+3)))
        bot.append(rb.verts.new((x, y+dy, z-250)))   # deep skirt to force a clip
n=len(pts)
for a in range(n-1):
    i0,i1 = 2*a, 2*(a+1)
    rb.faces.new((top[i0],top[i0+1],top[i1+1],top[i1]))
    rb.faces.new((bot[i0],bot[i1],bot[i1+1],bot[i0+1]))
    rb.faces.new((top[i0],top[i1],bot[i1],bot[i0]))
    rb.faces.new((top[i0+1],bot[i0+1],bot[i1+1],top[i1+1]))
rb.faces.new((top[0],bot[0],bot[1],top[1]))
rb.faces.new((top[-2],top[-1],bot[-1],bot[-2]))
bmesh.ops.recalc_face_normals(rb, faces=rb.faces[:])
rme = bpy.data.meshes.new("Roads"); rb.to_mesh(rme); rb.free()
road = bpy.data.objects.new("Roads", rme); scene.collection.objects.link(road)

S.add_mounting_holes(bpy.context, obj, props)
t0=time.time()
t1=time.time(); ok, label = S.shape_trunk_base(bpy.context, obj, [road, None], props, label_text="32251344")
print("trunk ok", ok, f"{time.time()-t0:.1f}s")

# scale to mm like the addon
s = 200.0 / obj.dimensions.x
objs=[obj, road] + ([label] if label else [])
for o in objs:
    o.scale = (s,s,s)
    bpy.context.view_layer.objects.active = o
    bpy.ops.object.select_all(action='DESELECT'); o.select_set(True)
    bpy.ops.object.transform_apply(scale=True)
    o.location = (0,0,0)
print("final dims mm", tuple(round(d,2) for d in obj.dimensions))

def nonmanifold(o):
    b = bmesh.new(); b.from_mesh(o.data)
    n = sum(1 for e in b.edges if not e.is_manifold); b.free(); return n
print("terrain non-manifold edges:", nonmanifold(obj))
print("road verts:", len(road.data.vertices), "non-manifold:", nonmanifold(road))

bpy.ops.object.select_all(action='DESELECT'); obj.select_set(True)
bpy.ops.wm.stl_export(filepath="tile_terrain.stl", export_selected_objects=True)
bpy.ops.object.select_all(action='DESELECT'); road.select_set(True)
bpy.ops.wm.stl_export(filepath="tile_roads.stl", export_selected_objects=True)
if label:
    print("label verts", len(label.data.vertices), "non-manifold:", nonmanifold(label), "dims", tuple(round(d,2) for d in label.dimensions))
    bpy.ops.object.select_all(action='DESELECT'); label.select_set(True)
    bpy.ops.wm.stl_export(filepath="tile_label.stl", export_selected_objects=True)
