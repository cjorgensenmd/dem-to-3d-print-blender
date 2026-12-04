# Tests

Headless checks that run with Blender's Python module (`pip install bpy==5.1.2`), no Blender UI.

- `trunk_base_synthetic.py`: builds a synthetic 200 mm tile (hills, a valley into one edge, a trench along another, a road crossing an edge), runs holes and the trunk base, and exports STLs. `BASE_MM=3` gives a shallow tile, `BASE_MM=30` a tall one.
- `analyze_overhangs.py <stl>`: overhang-angle histogram and where the steep faces are.
- `plot_sections.py <tag>`: cross-sections of `tile_terrain_<tag>.stl` as a PNG.
- `e2e/`: full pipeline through the real operators with BlenderGIS:
  `make_dems.py` writes three adjacent tiles, `run_batch.py` runs the batch
  (shared cut, trunk, cells, labels), `check.py` confirms the tiles share a bed height and that their edges line up.
  BlenderGIS must be installed as an add-on in the bpy user scripts folder. Without GDAL, BlenderGIS writes a `_bgis.tif` copy with PIL that lacks the SamplesPerPixel tag; for testing, patch `core/georaster/georaster.py` to default `nbBands` to 1 when the tag is missing.
