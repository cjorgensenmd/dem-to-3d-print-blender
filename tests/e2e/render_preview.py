import bpy, sys
from mathutils import Vector
blend, name = sys.argv[-2], sys.argv[-1]
bpy.ops.wm.open_mainfile(filepath=blend); sc=bpy.context.scene
objs=[o for o in sc.objects if o.type=='MESH']
import numpy as np
bb=np.array([o.matrix_world @ Vector(c) for o in objs for c in o.bound_box])
lo,hi=bb.min(0),bb.max(0); ctr=Vector(((lo+hi)/2).tolist())
cam_data=bpy.data.cameras.new("c"); cam=bpy.data.objects.new("c",cam_data); sc.collection.objects.link(cam); sc.camera=cam
sc.render.engine='BLENDER_WORKBENCH'; sc.display.shading.light='STUDIO'; sc.display.shading.color_type='TEXTURE'; sc.display.shading.show_cavity=True
sc.render.resolution_x=1200; sc.render.resolution_y=900
loc=ctr+Vector((-260,-520,420)); cam.location=loc; cam.rotation_euler=(ctr-loc).to_track_quat('-Z','Y').to_euler()
sc.render.filepath=f"/home/claude/e2e/{name}.png"; bpy.ops.render.render(write_still=True)
