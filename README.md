# DEM to 3D Print: terrain tiles from QGIS and Blender

Turn real terrain into a set of 3D-printable tiles that fit together on a board. You get roads, trails, water, buildings and labels as separate parts for multi-colour printing, and the satellite image can be printed onto the terrain in full colour.

The work is split between two free programs:

1. **Terrain Tile Prep**, a QGIS plugin in [`qgis_plugin/`](qgis_plugin/). You pick an area and a tile layout. It downloads elevation, imagery and OpenStreetMap features, and writes everything Blender needs into one project folder.
2. **DEM to 3D Print**, a Blender add-on in [`dem_to_3d_print.py`](dem_to_3d_print.py). It reads that folder and builds each tile: terrain, base, mounting holes, overlays and labels. Each tile is exported as STL parts plus one 3MF ready for the slicer.

![Blender](https://img.shields.io/badge/Blender-4.5%2B-orange) ![QGIS](https://img.shields.io/badge/QGIS-3.34%2B%20%7C%204.x-green) ![License](https://img.shields.io/github/license/cjorgensenmd/dem-to-3d-print-blender)

<img width="1748" height="961" alt="Batch of terrain tiles in Blender" src="https://github.com/user-attachments/assets/f8ac7c7b-b55f-4e7c-a9ec-101f921b827f" />

## Contents

- [The whole process at a glance](#the-whole-process-at-a-glance)
- [1. Install](#1-install)
- [2. Prepare the tiles in QGIS](#2-prepare-the-tiles-in-qgis)
- [3. Load the project in Blender](#3-load-the-project-in-blender)
- [4. Check the print settings](#4-check-the-print-settings)
- [5. Run the batch](#5-run-the-batch)
- [6. Slice and print](#6-slice-and-print)
- [7. Mount the tiles](#7-mount-the-tiles)
- [Using your own data without the plugin](#using-your-own-data-without-the-plugin)
- [How the two halves fit together](#how-the-two-halves-fit-together)
- [Add-on features](#add-on-features)
- [Settings reference](#settings-reference)
- [Troubleshooting and limitations](#troubleshooting-and-limitations)
- [Repository layout](#repository-layout)

## The whole process at a glance

| Step | Where | What you do | What you get |
|---|---|---|---|
| 1 | QGIS, Blender | Install the plugin, BlenderGIS and the add-on (once) | |
| 2 | QGIS | Pick an area, a tile grid and the data sources, then press **Run** | A project folder with DEM tiles, imagery, OSM shapefiles, `project.json` |
| 3 | Blender | **Load QGIS Tile Prep Project...** and pick `project.json` | Folders, print size, imagery and layers filled in |
| 4 | Blender | Check the base, holes, labels and overlay sizes | |
| 5 | Blender | **Process All** | One folder per tile in `print/` with STLs and a 3MF |
| 6 | Slicer | Open each tile's 3MF, assign filaments, print | Printed tiles |
| 7 | Workbench | Screw the tiles to a backing board | The finished map |

## 1. Install

### QGIS plugin

You need QGIS 3.34 or newer (QGIS 4 works too). The plugin needs no extra Python packages.

1. Download [`qgis_plugin/terrain_tile_prep.zip`](qgis_plugin/terrain_tile_prep.zip). (After changing the source in `qgis_plugin/terrain_tile_prep/`, zip that folder yourself so the zip holds `terrain_tile_prep/` at its top.)
2. In QGIS, open **Plugins > Manage and Install Plugins > Install from ZIP**, pick the zip and click **Install Plugin**.
3. Open the plugin from its toolbar icon or **Raster > Terrain Tile Prep**. It opens as a dock panel.

### Blender add-on

You need Blender 4.5 or newer. It is developed and tested on Blender 5.1.

1. Install and enable [BlenderGIS](https://github.com/domlysz/BlenderGIS). The add-on uses it to import DEM rasters and shapefiles.
2. Download [`dem_to_3d_print.py`](dem_to_3d_print.py).
3. In Blender, open **Edit > Preferences > Add-ons**, choose **Install from Disk** (or **Install...** in older versions) and pick the file.
4. Enable **DEM to 3D Print STL (High-RAM)**.
5. In the 3D Viewport, press `N` and open the **DEM Print** tab.

The add-on uses only Blender's bundled Python and NumPy. If `pyproj` is installed it is used for imagery reprojection; otherwise the built-in projections are used.

**Memory.** 32 GB of RAM is comfortable for 200 mm tiles at the default detail (Subdivision Levels 11). Each level above that roughly quadruples the triangle count. The add-on frees each tile's data before starting the next, so a long batch does not keep growing.

## 2. Prepare the tiles in QGIS

Open the **Terrain Tile Prep** panel. At the top, set a **Project name** and an **Output folder**. The project folder is created inside the output folder. Then work through the tabs from left to right.

### Area tab

Choose the area to print:

- **Use its extent** for a layer (a county outline, a DEM, a park boundary).
- **Use map view** for what is on screen.
- **Draw on map** to drag a rectangle.

Then define the tiles:

- **Define tiles by: Tile size.** Give a real-world tile size. **Grid position** and **Edges** decide how the grid sits on the area.
- **Define tiles by: Columns × rows.** You get exactly that many tiles, as large as will fit. Untick **Square** to let the tiles fill the area in both directions.
- **Printed tile width** is the size of one tile on the printer (200 mm by default). It is passed to Blender as Output Width.

**Using your own DEM.** Load the DEM in QGIS, pick it in the Area **Layer** box and press **Fit tiles to DEM**. The area becomes the largest rectangle fully covered by the DEM's data. The pixel size becomes the DEM's own, and the DEM is selected as the elevation source.

Tick **Show grid on map** to see the tiles before running.

### Elevation tab

- **Source**:
  - Copernicus GLO-30 or GLO-90 (worldwide);
  - USGS 3DEP (United States, down to 1 m);
  - your own rasters or layers (mixed coordinate systems are fine).
- **Elevation units**: leave on automatic unless your DEM is mislabelled. Heights are converted to the same unit as the map coordinates (metres in UTM). This matters for US-survey-foot LiDAR, which would otherwise print 3.28 times too tall.
- **Pixel size**: **Same as source** keeps full resolution.
- **Fill holes in the data**, and **Flatten lakes**. Flatten lakes is automatic for Copernicus, which is a surface model where lakes are not flat.

### Imagery tab (optional)

Tick **Download imagery for each tile** for a full-colour print.

- **Source**: Esri World Imagery, USGS NAIP, USGS Imagery Only, any XYZ tile URL, or a layer in the project.
- **Pixels per tile**: with **Suggested** ticked, it is worked out from the **Nozzle width**. That is about four pixels per line width: 2048 px for a 200 mm tile with a 0.4 mm nozzle. It never asks for more detail than the imagery source has.

Each tile gets its own image with a small overlap, named like the DEM tile.

### Features tab (optional)

Tick **Download OSM features** for roads, trails, streams, water, buildings, runways and taxiways from OpenStreetMap.

- **Road types** and **Path types** choose which roads and paths are kept. Sidewalks and crossings are always left out.
- **Leave out buildings narrower than** drops footprints too small to print (0.5 mm on the print by default).
- **Also write each tile's own copy (osm/&lt;tile&gt;/)** makes the Blender import much faster. Leave it on.
- **Download from** sets the OpenStreetMap source:
  - **Automatic** tries the Overpass servers first.
  - If those are busy, it downloads the smallest Geofabrik regional extract that covers the area (a US state, for example).
  - The extract is kept in the **Extract folder** and reused for 30 days.
- **Polygon layer** (optional): a boundary such as a base perimeter. It is written to `grid/boundary.shp` for the add-on's Boundary Clip.

The plugin cleans the data for the add-on:

- **Water:** polygons are repaired, merged by type and labelled lake or river. Each lake gets a `level` field (its median height).
- **Roads, trails and streams:** tunnels and culverts are removed. The road class (`highway`), `bridge` and stream type (`waterway`) are kept.
- **Buildings:** heights are converted to metres, and duplicate outlines are removed.

### Run tab

Leave all **Steps to run** ticked the first time and press **Run**. The steps run in this order:

1. Elevation
2. OpenStreetMap
3. Tiles
4. Imagery

Layers appear on the map as each file is written. A failed OpenStreetMap download does not stop the rest of the run.

To redo just one part later, untick the other steps. For example, to fetch better imagery, keep only Imagery ticked. Changing the tile size or pixel size needs the Elevation step again. **Load settings from a project...** reloads an earlier project's settings.

### What the project folder holds

```
<project>/
  dem_tiles/           <project>_RRCC.tif, one Float32 GeoTIFF per tile (RR = row from north, CC = column from west)
  imagery/             one RGB GeoTIFF per tile, same names as the DEM tiles
  osm/                 roads, trails, streams, water, buildings, runways, taxiways (.shp)
  osm/<tile>/          each tile's own copy of the layers, for faster imports
  grid/                tile grid, area, boundary.shp
  dem/                 master DEM and previews, for checking in QGIS
  source/              download cache
  project.json         everything the Blender add-on reads
  README_BLENDER.txt   the same settings, written out for entering by hand
  print/               created by the add-on for its outputs
```

## 3. Load the project in Blender

At the top of the **DEM Print** panel, click **Load QGIS Tile Prep Project...** and pick the project's `project.json` (or `README_BLENDER.txt`). It fills in:

| Setting | Value |
|---|---|
| DEM Folder (Batch Processing) | `dem_tiles/` |
| Output Folder | `print/` in the project folder |
| Output Width | the plugin's Printed tile width |
| Auto Calculate Cut, Shared Batch Cut | on, so all tiles share one flat bottom |
| Satellite Texture, Imagery Folder, Texture Size | on, `imagery/` and the plugin's Pixels per tile, when imagery was downloaded |
| Roads, Trails, Streams, Water, Buildings, Runways, Taxiways | turned on with the matching shapefile, for each layer that has features; road labels on when there are roads |
| Boundary shapefile | `grid/boundary.shp`, when present (clipping itself stays off until you turn it on) |

Paths are taken relative to the project folder, so a project that was moved or copied to another drive still loads.

## 4. Check the print settings

The defaults are tuned for 200 mm tiles printed with a 0.4 mm nozzle. Before a large batch, look at these:

- **Base.** With **Auto Calculate Cut**, the flat bottom sits **Base Below Lowest Point** (12 mm) under the lowest terrain in the whole batch. Raise it if the lowest tile is too thin for its mounting holes. Lower it to save filament.
- **Tapered Trunk Base.** Each tile keeps a short straight wall at its edge (**Edge Wall**, 2.5 mm). The wall then steps in at 45° and the trunk tapers 10° inward down to the mounting holes. This keeps walls from bowing and tiles from pressing on each other. On tall tiles the taper turns vertical **Trunk Edge Gap** (3 mm) short of the edge, so the 45° step always fits. **Trunk Fill: Hollow Where It Fits** splits tall trunks into open-bottom cells that print without supports.
- **Mounting holes.** Off by default: tick **Add Mounting Holes**. The defaults are 3 mm diameter and 10 mm deep, inset 10% from the corners. Holes are made shallower where the terrain above is too thin.
- **Labels.** **Label: Inlay on Side** sets the tile number (the digits in the file name, such as 0203) into the south face as a separate part, and **Compass Letters on Walls** adds N/S/E/W. Both export as `_label.stl` for a second colour.
- **Overlay sizes.** Every overlay width and height has a unit menu: m, ft, or mm on the print. Switching the unit converts the number. With **Widths by Road Class** on:
  - major roads are drawn 1.5× wider and minor roads 0.75×;
  - tracks are drawn 1.25× wider than paths;
  - rivers and canals are drawn 2× wider than creeks.
- **Bridges.** **Level Bridge Decks** makes bridges run straight from one end to the other instead of dipping into the valley below.
- **Water.** **Water Surface: Auto** keeps lakes and ponds level, at the plugin's `level` or their own median height. Rivers follow the terrain downhill.
- **Buildings.** **Heights From Shapefile** reads `height`, then `levels` × **Height per Level** (3 m), then falls back to **Building Height**. **Height Scale** exaggerates them all.
- **Satellite Texture.** **Textured Format: OBJ, Colors in File** writes one OBJ with the colours stored on its vertices. Many slicers read this where they ignore separate texture files. The 3MF carries the same colours.
- **Close Seams Between Tiles.** BlenderGIS imports a DEM one pixel short of its true size. This setting stretches the terrain back to the tile's exact edges, so neighbouring tiles meet without a gap.

To try settings quickly, process one tile with **Process DEM** before running the whole batch. Pick that tile in **DEM** under Input.

## 5. Run the batch

Under **Batch Processing**:

1. Check that **DEM Folder** points at `dem_tiles/`, and that **Use Per-Tile Layer Files** is on.
2. Choose **Show Batch When Done**:
   - **Preview** is simplified and light on memory.
   - **Full Detail** loads every tile at print resolution.
   - **Don't Show** leaves the scene empty.
3. Click **Process All (N)**.

The add-on first scans every tile for the shared cut height, then builds the tiles one at a time. Progress is printed to the system console (**Window > Toggle System Console** on Windows). When it finishes, all tiles are shown side by side in a **DEM Batch Result** collection, tops and bottoms included.

Each tile gets its own folder in `print/`:

| File | Contents |
|---|---|
| `<tile>.3mf` | One assembly with every part below, centred on the build plate; the terrain carries the satellite colours when the texture is on |
| `<tile>_terrain.stl` or `<tile>_terrain.obj` | The terrain and base (OBJ when textured) |
| `<tile>_roads.stl`, `_trails`, `_streams`, `_water`, `_buildings`, `_runways`, `_taxiways`, `_fence` | One part per overlay |
| `<tile>_road_labels.stl` | Raised road names |
| `<tile>_label.stl` | Inlaid tile number and compass letters |

Running the batch again replaces each tile's previous outputs. **Show Output Folder** loads finished tiles without rebuilding them. **Re-bundle Output Folder** remakes the 3MF files after you edit the parts by hand.

## 6. Slice and print

Open `<tile>.3mf` in your slicer. It loads as one object made of parts that are already lined up, so you only assign a filament to each part:

- **Terrain:** the base colour. With the satellite texture, the triangles carry colours (3MF colour groups). Slicers that read colour groups, or a colour-mixing tool, can use them. Otherwise use the vertex-colour OBJ.
- **Roads, trails, buildings, labels:** contrasting colours.
- **Water and streams:** blue.

Overlays stand a little above the terrain (Road Height and similar settings) and reach into it (the Depth settings), so they print as separate colours and bond with the terrain. The trunk base and hollow cells are built to print without supports on a printer that handles 45° overhangs. Sparse infill, such as lightning infill, is enough for the terrain body.

## 7. Mount the tiles

With mounting holes on, every tile has four holes at the same positions relative to its edges. Lay out the tiles on a flat backing board (MDF works well), mark the hole positions, drill through the board, and screw up through it into the tiles. The shared batch cut puts every tile's bottom at the same elevation, so the terrain lines up across the seams. The tapered trunk keeps a small gap between neighbouring walls below the top edge, so the tops meet cleanly.

## Using your own data without the plugin

The add-on works without QGIS. Give it:

- **DEM tiles**: GeoTIFF, ASC, HGT, IMG or USGS DEM.
  - Every tile in a batch must use the same projected coordinate system, with heights in the same unit as X and Y.
  - The built-in projections cover UTM (NAD83 or WGS 84), Web Mercator, latitude/longitude and Colorado State Plane.
  - Neighbouring tiles should be cut on shared pixel boundaries, without overlap.
  - The tile label is the longest run of digits in each file name.
- **Imagery**: a folder of GeoTIFFs covering the tiles, in any of the supported projections. Name each file like its DEM tile and that image is tried first.
- **Shapefiles**: with `.shx`, `.dbf` and `.prj`. The fields below are optional; without them, one width or height is used for all features.

| Layer | Fields the add-on reads |
|---|---|
| Roads | `name` and `ref` for labels; `highway` for widths; `bridge` or `layer` > 0 for level bridge decks |
| Trails | `highway` (`track` is wider); `bridge`, `layer` |
| Streams | `waterway` (`river`, `canal` are wider) |
| Water | `water`, `natural`, `landuse`, `waterway` (flowing or level); `level` for a lake's surface height |
| Buildings | `height` (m), `levels`, or alike (`building_h`, `floors`, `stories`) |

Buildings can also come from **CityJSON** (LoD2 roofs), for example the open data from German state surveying offices.

For per-tile layers, put copies at `<layer folder>/<tile name>/<layer>.shp` and turn on **Use Per-Tile Layer Files**.

## How the two halves fit together

- **One coordinate system.** The plugin writes every output in one projected CRS, by default the WGS 84 UTM zone of the area. It warns when you pick a CRS the add-on cannot project.
- **Same units for height.** Elevations are converted so Z uses the same unit as X and Y.
- **Exact tile edges.** Tiles are cut from one master DEM on pixel boundaries, so neighbours share edges exactly. The add-on then closes BlenderGIS's one-pixel gap.
- **Names.** Tiles are named `<project>_RRCC`. Digits are removed from the project name, because the add-on labels each tile with the longest digit run in its name.
- **One image per tile.** The add-on loads overlapping images whole, so small per-tile images are much faster than one large mosaic.
- **Settings.** `project.json` and `README_BLENDER.txt` carry the folders, print width, texture size and layer paths that the Blender loader reads.

## Add-on features

- **DEM to STL**: watertight, printable tiles at a set print width, with smoothing, no-data filling and adjustable detail.
- **Shared batch cut**: every tile is scanned first and cut at one elevation, so the tops line up on a flat board.
- **Tapered trunk base**: a straight edge wall, a 45° step, then a 10° taper to a rounded trunk around the mounting holes. Tall trunks get adaptive hollow cells; shallow ones stay solid.
- **Mounting holes**: four holes inset from the corners, made shallower where the terrain is thin.
- **Labels**: the tile number and N/S/E/W inlaid in the walls as a second-colour part. When the N doesn't fit, a north arrow goes on the bottom.
- **Satellite colour**: imagery baked onto the terrain as a vertex-colour OBJ, a textured OBJ or GLB, and colours in the 3MF.
- **Overlays**:
  - roads, with widths by class, level bridge decks and raised name labels;
  - trails and streams, with widths by type;
  - water bodies: level lakes, rivers that follow the terrain, islands kept as holes;
  - buildings, with heights from the shapefile;
  - runways, taxiways, and a boundary fence or clip.
- **Units**: every real-world size can be entered in metres, feet or millimetres on the print.
- **Batch**: one folder per tile; re-runs replace old outputs; BlenderGIS temporary files cleaned up; per-tile layer files; memory freed between tiles; the whole batch shown side by side when done.
- **3MF**: one assembly per tile, centred on the build plate, with the coloured terrain.
- **QGIS loader**: fills in the settings from a Terrain Tile Prep project.

## Settings reference

The main settings and their defaults. Hover over any setting in Blender for its full description.

| Setting | Default | What it does |
|---|---|---|
| Output Width | 200 mm | Printed width of each tile |
| Subdivision Levels | 11 | Terrain detail; each level above roughly quadruples memory |
| Close Seams Between Tiles | On | Stretches the terrain to the tile's true edges |
| Auto Calculate Cut / Shared Batch Cut | On / On | One flat bottom for the whole batch |
| Base Below Lowest Point | 12 mm | Height of the base under the lowest terrain |
| Tapered Trunk Base | On | Trunk base instead of a full-width block |
| Edge Wall | 2.5 mm | Straight wall at the tile edge |
| Overhang Angle | 45° | Step from the edge wall to the trunk |
| Trunk Taper | 10° | Inward lean of the trunk |
| Trunk Edge Gap | 3 mm | Where the taper turns vertical on tall tiles |
| Trunk Fill | Hollow Where It Fits | Open-bottom cells on tall tiles |
| Add Mounting Holes | Off | 3 mm × 10 mm, 10% from the corners |
| Label | Inlay on Side | Tile number in the south face, 6 mm tall |
| Compass Letters on Walls | On | N/S/E/W on the trunk faces |
| Satellite Texture | Off | Bake imagery onto the terrain |
| Texture Size | 4096 px | Image size per tile (the loader uses the plugin's value) |
| Textured Format | OBJ, Colors in File | Vertex-colour OBJ |
| Road / Trail / Stream Width | 1.2 / 0.8 / 0.6 mm print | Overlay widths |
| Widths by Road Class | On | Major 1.5×, minor 0.75×, tracks 1.25×, rivers 2× |
| Level Bridge Decks | On | Bridges run straight between their ends |
| Water Surface | Auto | Lakes level, rivers follow the terrain |
| Heights From Shapefile | On | `height`, then `levels` × 3 m, then Building Height (12 m) |
| Use Per-Tile Layer Files | On | Read `osm/<tile>/` copies when present |
| Show Batch When Done | Preview | 200,000 triangles per tile |

## Troubleshooting and limitations

- **Nothing imports / BlenderGIS errors.** Make sure BlenderGIS is installed and enabled. The add-on uses it for every DEM and shapefile import.
- **Tiles are 3× too tall.** The DEM's heights are in feet while X and Y are in metres. Let the plugin convert them, or set Elevation units yourself.
- **Overlays are missing on some tiles.** With per-tile layers, a tile folder with no file for a layer means that layer has no features on that tile.
- **Gaps between tile tops.** Keep **Close Seams Between Tiles** on, and keep the DEM tiles cut on shared pixel boundaries without overlap.
- **Mounting holes are shallow.** The terrain above them is thin. Raise **Base Below Lowest Point**.
- **Booleans** occasionally fail on very complex meshes. The add-on tries the Manifold, Exact and Fast solvers in turn and reports when one does nothing.
- **Projections.** The built-in projections cover UTM, Web Mercator, latitude/longitude and Colorado State Plane. NAD83(HARN) is treated without a datum shift (about 1 m).
- **Bowtie alignment cutouts** are skipped when the trunk base is on.
- **CityJSON** buildings must be in the same CRS as the DEM.
- **Very high detail** (Subdivision Levels 13 or more) can need 128 GB of RAM or more.

## Repository layout

| Path | Contents |
|---|---|
| `dem_to_3d_print.py` | The Blender add-on (single file) |
| `qgis_plugin/terrain_tile_prep/` | The QGIS plugin source (v1.3.1) |
| `qgis_plugin/terrain_tile_prep.zip` | The same plugin, ready for QGIS's Install from ZIP |
| `tests/` | Headless checks run with Blender's Python module; see [tests/README.md](tests/README.md) |
| `20mm bowtie.STEP` | Bowtie connector for the optional alignment cutouts |

## License

MIT License. See [LICENSE](LICENSE).

## Acknowledgments

- [BlenderGIS](https://github.com/domlysz/BlenderGIS) by domlysz, for DEM and shapefile import.
- Elevation from Copernicus DEM (ESA, distributed on AWS Open Data) and USGS 3DEP; imagery from Esri World Imagery and USGS NAIP; map data © OpenStreetMap contributors, available under the ODbL.
- German state surveying offices, for open CityJSON building data.
