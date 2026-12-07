import sys, os, importlib.util, time
import bpy
sys.path.insert(0, "/home/claude")
import addon_utils
# Register BlenderGIS as a package
addon_utils.enable("BlenderGIS", default_set=True, persistent=True)
spec2 = importlib.util.spec_from_file_location("dem_to_3d_print", os.environ.get("ADDON","/home/claude/work/dem_to_3d_print.py"))
dem = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(dem); dem.register()
print("importgis:", hasattr(bpy.ops.importgis, "georaster"))
p = bpy.context.scene.dem_print_props
p.output_path = "/home/claude/e2e/out/"
p.batch_folder = "/home/claude/e2e/dems/"
p.subdivision_levels = int(os.environ.get("SUBDIV","9"))
p.output_width = 200.0
p.raster_crs = "EPSG:3857"
p.auto_cut_elevation = True
p.base_below_lowest = 3.0
p.batch_shared_cut = True
p.batch_scan_levels = 8
p.add_mounting_holes = True
p.use_trunk_base = True
p.trunk_hollow = 'AUTO'
p.label_mode = 'SIDE'
p.add_north_arrow = False
if os.environ.get('ROADS'):
    p.add_roads = True
    p.road_shapefile = '/home/claude/e2e/shp/roads.shp'
if os.environ.get('IMAGERY'):
    p.imagery_enabled = True
    p.imagery_folder = '/home/claude/e2e/imagery/'
    p.imagery_resolution = int(os.environ.get('TEXRES','2048'))
    p.imagery_format = os.environ.get('TEXFMT','OBJ')
t=time.time()
p.dem_file = "/home/claude/e2e/dems/LD32251345.tif"
r = bpy.ops.demprint.process()
print("RESULT", r, f"{time.time()-t:.0f}s")
