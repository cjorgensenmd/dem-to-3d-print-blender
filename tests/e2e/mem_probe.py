import os, sys, runpy, resource
os.environ.setdefault("SUBDIV","8")
runpy.run_path("/home/claude/work/tests/e2e/run_batch.py")
import bpy
ms = list(bpy.data.meshes)
print("MESHES", len(ms), "zero-user", sum(1 for m in ms if m.users==0),
      "verts total", sum(len(m.vertices) for m in ms),
      "verts orphan", sum(len(m.vertices) for m in ms if m.users==0))
print("IMAGES", len(bpy.data.images), "MATS", len(bpy.data.materials), "OBJS", len(bpy.data.objects))
print("MAXRSS MB", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024)
def rss():
    for l in open('/proc/self/status'):
        if l.startswith('VmRSS'): return l.split()[1]
print("RSS now kB", rss())
bpy.data.orphans_purge(do_recursive=True)
print("after purge meshes", len(bpy.data.meshes), "RSS kB", rss())
