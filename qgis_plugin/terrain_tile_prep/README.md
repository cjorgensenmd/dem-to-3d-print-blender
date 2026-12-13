# Terrain Tile Prep (QGIS plugin)

The QGIS half of the DEM-to-3D-print workflow. Pick an area anywhere on Earth,
choose a tile size, press Run. It produces everything the **DEM to 3D Print STL**
Blender add-on reads:

| Output | Folder | Blender field |
|---|---|---|
| DEM tiles, Float32 GeoTIFF, `<project>_RRCC.tif` | `dem_tiles/` | Batch Input Folder |
| One RGB image per tile (8 px overlap) | `imagery/` | Imagery Folder |
| Roads, trails, runways, taxiways, water, buildings | `osm/*.shp` | the matching Shapefile fields |
| Boundary polygon (optional, from any layer) | `grid/boundary.shp` | Boundary / Fence |
| Tile grid, area of interest | `grid/` | for planning |
| Master DEM, imagery preview | `dem/` | for checking in QGIS |

`README_BLENDER.txt` in the project folder lists the exact paths and settings.

## Install

QGIS: *Plugins > Manage and Install Plugins > Install from ZIP*, choose
`terrain_tile_prep.zip`, then click the toolbar icon (or *Raster > Terrain Tile Prep*).
Works in QGIS 3.34+ and QGIS 4.x. No extra Python packages are needed.

## Using your own DEM

Load it in QGIS, pick it in **Area > Layer** and press **Fit tiles to DEM**. The
area becomes the largest rectangle completely covered by the DEM's data and the
pixel size becomes the DEM's own; the DEM is ticked on the Elevation tab.

* **Columns × rows** (e.g. 3 × 8): you get exactly that grid, with the tiles as
  large as will fit (square, or filling both ways if Square is off).
* **Tile size**: the size is nudged so a whole number of tiles fills the rectangle.

**Imagery size** is suggested from the printer: about four pixels per line width
(0.4 mm nozzle -> 0.1 mm per pixel -> 2048 px for a 200 mm tile), but never more
than the imagery source actually resolves there.

While a run is going, the master DEM, the tile grid, each tile's imagery and the
OpenStreetMap layers are added to the map as soon as each one is written.

## How it lines up with the add-on

* **CRS.** Every output is in one projected CRS, by default the WGS 84 UTM zone
  of the area (EPSG:326xx north, 327xx south). The add-on does its own projection
  math for UTM, Web Mercator, lat/lon and Colorado State Plane only, so the panel
  warns if you pick anything else.
* **Units.** Elevations are converted so Z uses the same unit as X/Y (meters in
  UTM). A US-survey-foot LiDAR DEM reprojected to UTM gets its heights converted
  too; otherwise relief would be exaggerated 3.28 times.
* **Tile edges.** Tile size is rounded to whole DEM pixels and every tile is cut
  from one master DEM on pixel boundaries, so neighbours share edges exactly.
* **Labels.** Tile names end in RRCC (row from the north, column from the west).
  The add-on prints the longest run of digits in the file name, so digits are
  removed from the project name.
* **Imagery.** The add-on loads each overlapping image whole, so imagery is one
  file per tile instead of one large mosaic.

## OpenStreetMap clean-up for the add-on

* **Water:** geometry repaired; overlapping polygons merged (lakes with lakes,
  rivers with rivers); the type filled in where the tags leave it open
  (`landuse=reservoir` -> reservoir, `waterway=riverbank` -> river, a long thin
  `natural=water` with a river centreline along it -> river); a `level` field
  (median DEM height inside each lake, full resolution). With **Flatten lakes**
  (automatic for Copernicus) each lake is burned into the DEM at that level
  before the tiles are cut.
* **Roads, trails, streams:** tunnels and culverts left out; `bridge` kept;
  `highway` class kept.
* **Buildings:** `height` in metres and `levels` as numbers (feet, feet-inches
  and "3;4" converted), `building:part` outlines and duplicate outlines removed,
  footprints narrower than the set size on the print left out (0.5 mm default).
* **Per tile:** `osm/<tile>/<layer>.shp` with only the features touching that tile.

Steps run in this order: elevation, OpenStreetMap (+ flatten lakes), tiles,
imagery.

## Data sources

Elevation: Copernicus GLO-30 / GLO-90 (worldwide, streamed from AWS Open Data;
missing tiles are open sea), USGS 3DEP (US, best available down to 1 m), or your own
rasters / project layers (mixed CRSs are fine).

Imagery: Esri World Imagery, USGS NAIP (US), USGS Imagery Only (US), any XYZ URL,
or a raster/XYZ layer already in the project. Map tiles that are missing, or that
show a "no imagery" placeholder, are filled from the next coarser zoom level.

OpenStreetMap: one download for the whole grid (the master DEM's extent); the
add-on clips to each tile. By default Overpass is tried first; if its public
servers are busy, the smallest Geofabrik regional extract containing the area
(a US state, say) is downloaded once into a shared folder and reused by every
project there. Overpass answers are kept 7 days, extracts 30 days. If both fail,
the rest of the run still finishes.
Sidewalks and crossings are left out of trails.

Imagery map tiles are cached in `source/`, so a second run over the same area
reuses them. Elevation and OpenStreetMap data are fetched again whenever those
steps run; untick a step on the Run tab to keep its earlier output. Changing the
tile size or pixel size needs the Elevation step again.
