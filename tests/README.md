# Tests

Headless checks that run with Blender's Python module (`pip install bpy==5.1.2`), no Blender UI.

- `trunk_base_synthetic.py`: builds a synthetic 200 mm tile (hills, a valley into one edge, a trench along another, a road crossing an edge), runs holes and the trunk base, and exports STLs. `BASE_MM=3` gives a shallow tile, `BASE_MM=30` a tall one.
- `analyze_overhangs.py <stl>`: overhang-angle histogram and where the steep faces are.
- `plot_sections.py <tag>`: cross-sections of `tile_terrain_<tag>.stl` as a PNG.
- `e2e/`: full pipeline through the real operators with BlenderGIS:
  `make_dems.py` writes three adjacent tiles, `run_batch.py` runs the batch
  (shared cut, trunk, cells, labels), `check.py` confirms the tiles share a bed height and that their edges line up.
  BlenderGIS must be installed as an add-on in the bpy user scripts folder. Without GDAL, BlenderGIS writes a `_bgis.tif` copy with PIL that lacks the SamplesPerPixel tag; for testing, patch `core/georaster/georaster.py` to default `nbBands` to 1 when the tag is missing.

Satellite texture (v9.4):
- `e2e/make_imagery.py` writes two overlapping GeoTIFFs in UTM 13N whose colors encode their own coordinates (red = easting mod 100 m, green = northing mod 100 m).
- `IMAGERY=1 TEXFMT=BOTH python3 e2e/run_batch.py` runs the batch with the texture on.
- `e2e/check_tex.py` decodes the baked PNGs back to coordinates (a median error of about 0.2 m is the 8-bit color step) and confirms each OBJ has exactly the STL's coordinates.
- The built-in projections were checked against pyproj for UTM, Colorado State Plane (m and ftUS) and Web Mercator: under 1 mm, except NAD83(HARN) UTM at about 1.2 m, because no datum shift is applied.

Built-in 3MF bundling (v9.5):
- `ROADS=1 python3 e2e/run_batch.py` adds a road shapefile (`shp/roads.shp`, EPSG:3857) so each tile gets several parts.
- `e2e/check_3mf.py out` parses every 3MF and compares each object's triangle count and bounding box with its STL.
- An 8.4M-triangle terrain STL bundled in about 34 s with a peak of 3 GB of memory.

Water, streams, buildings and bridges (v9.11 to v9.15):
- `e2e/make_water.py` writes test water (a river, an island, a reversed ring, a lake, a pond), streams and buildings; `WATER=1 BUILDINGS=1 python3 e2e/run_batch.py` builds them.
- `OSM13=1 python3 e2e/run_batch.py` runs against layers in the Terrain Tile Prep v1.3 layout (`highway`, `bridge`, `waterway`, `level` fields and per-tile folders); point the paths in `run_batch.py` at your copy.
- `e2e/check_edge_contact.py` and `e2e/plot_edge_section.py` check that neighbouring tiles meet at the seams.
- `e2e/check_3mf_v914.py` checks the one-assembly 3MF: parts, colour groups and the build-plate transform.
