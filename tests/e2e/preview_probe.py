import os, runpy, resource, numpy as np
os.environ.setdefault("SUBDIV","9")
g = runpy.run_path("/home/claude/work/tests/e2e/run_batch.py") if not os.environ.get("NORUN") else None
import bpy
def rss():
    for l in open('/proc/self/status'):
        if l.startswith('VmRSS'): return int(l.split()[1])//1024
ms=list(bpy.data.meshes)
print("ORPHANS", sum(1 for m in ms if m.users==0), "of", len(ms), "meshes; images", [i.name for i in bpy.data.images])
root=bpy.data.collections.get("DEM Batch Result")
print("COLL", root and [c.name for c in root.children])
for c in (root.children if root else []):
    for o in c.objects:
        bb=np.array([o.matrix_world @ __import__('mathutils').Vector(b) for b in o.bound_box])
        print(f"  {o.name:28s} tris={len(o.data.polygons):8d} x[{bb[:,0].min():7.1f},{bb[:,0].max():7.1f}] y[{bb[:,1].min():7.1f},{bb[:,1].max():7.1f}] z[{bb[:,2].min():6.1f},{bb[:,2].max():6.1f}] mat={[m.name for m in o.data.materials]} uv={[u.name for u in o.data.uv_layers]}")
print("RSS MB", rss(), "MAXRSS MB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1024)
bpy.ops.wm.save_as_mainfile(filepath="/tmp/preview.blend")
