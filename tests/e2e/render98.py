import bpy, sys
from mathutils import Vector
tile, mode = sys.argv[-2], sys.argv[-1]
bpy.ops.wm.read_factory_settings(use_empty=True); sc=bpy.context.scene
bpy.ops.wm.obj_import(filepath=f"/home/claude/e2e/out/{tile}/{tile}_terrain.obj", forward_axis='Y', up_axis='Z'); t=bpy.context.selected_objects[0]
bpy.ops.wm.stl_import(filepath=f"/home/claude/e2e/out/{tile}/{tile}_label.stl"); l=bpy.context.selected_objects[0]
m=bpy.data.materials.new("w"); m.diffuse_color=(1,1,1,1); l.data.materials.clear(); l.data.materials.append(m)
for mm in t.data.materials: mm.diffuse_color=(0.35,0.3,0.25,1)
zs=[v.co.z for v in t.data.vertices]; zb=min(zs)
xs=[v.co.x for v in t.data.vertices]; ys=[v.co.y for v in t.data.vertices]; cx=(min(xs)+max(xs))/2; cy=(min(ys)+max(ys))/2
cam_data=bpy.data.cameras.new("c"); cam=bpy.data.objects.new("c",cam_data); sc.collection.objects.link(cam); sc.camera=cam
sc.render.engine='BLENDER_WORKBENCH'; sc.display.shading.light='STUDIO'; sc.display.shading.color_type='MATERIAL'; sc.display.shading.show_cavity=True
sc.render.resolution_x=1100; sc.render.resolution_y=800
def shot(tg,loc,name):
    cam.location=loc; cam.rotation_euler=(tg-loc).to_track_quat('-Z','Y').to_euler()
    sc.render.filepath=f"/home/claude/e2e/{name}.png"; bpy.ops.render.render(write_still=True)
tg=Vector((cx,cy,zb+8))
if mode=="below": shot(tg, tg+Vector((0,-60,-260)), f"{tile}_below")
else:
    shot(tg, tg+Vector((-120,-200,-60)), f"{tile}_sw")
    shot(tg, tg+Vector((140,180,-60)), f"{tile}_ne")
