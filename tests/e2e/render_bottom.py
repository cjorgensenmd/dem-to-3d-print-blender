# usage: python3 render_bottom.py <blend|-> <name>   ('-' = import full textured OBJs from e2e/out)
import bpy, sys, glob, numpy as np
from mathutils import Vector
src, name = sys.argv[-2], sys.argv[-1]
if src == '-':
    bpy.ops.wm.read_factory_settings(use_empty=True)
    for f in sorted(glob.glob('/home/claude/e2e/out/*/*_terrain.obj')):
        bpy.ops.wm.obj_import(filepath=f, forward_axis='Y', up_axis='Z')
else:
    bpy.ops.wm.open_mainfile(filepath=src)
sc=bpy.context.scene
objs=[o for o in sc.objects if o.type=='MESH' and ('terrain' in o.name or src=='-')]
for o in [o for o in sc.objects if o.type=='MESH' and o not in objs]: o.hide_render=True
bb=np.array([o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]); lo,hi=bb.min(0),bb.max(0)
ctr=Vector(((lo+hi)/2).tolist())
cam=bpy.data.objects.new("c",bpy.data.cameras.new("c")); sc.collection.objects.link(cam); sc.camera=cam
sc.render.engine='BLENDER_WORKBENCH'; sc.display.shading.light='STUDIO'; sc.display.shading.color_type='TEXTURE'
sc.render.resolution_x=1200; sc.render.resolution_y=900
loc=ctr+Vector((-150,-350,-700)); cam.location=loc; cam.rotation_euler=(ctr-loc).to_track_quat('-Z','Y').to_euler()
sc.render.filepath=f"/home/claude/e2e/{name}.png"; bpy.ops.render.render(write_still=True)
