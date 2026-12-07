import bpy, bmesh, glob
for f in sorted(glob.glob("/home/claude/e2e/out/*/*.stl")):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.stl_import(filepath=f); o=bpy.context.selected_objects[0]
    b=bmesh.new(); b.from_mesh(o.data); bmesh.ops.remove_doubles(b, verts=b.verts[:], dist=1e-5)
    nm=sum(1 for e in b.edges if not e.is_manifold); print(f.split('/')[-1], "faces", len(b.faces), "non-manifold edges", nm); b.free()
