# DEM to 3D Print STL — Blender Addon

A Blender addon that converts Digital Elevation Model (DEM) files into 3D-printable STL terrain tiles, with optional overlay support for buildings, roads, trails, and street labels. Designed for high-RAM systems (64GB+) to handle high-resolution terrain meshes.

![Blender](https://img.shields.io/badge/Blender-3.0%2B-orange) ![License](https://img.shields.io/github/license/cjorgensenmd/dem-to-3d-print-blender) ![GitHub release](https://img.shields.io/github/v/release/cjorgensenmd/dem-to-3d-print-blender) ![GitHub stars](https://img.shields.io/github/stars/cjorgensenmd/dem-to-3d-print-blender)

## Features

- **DEM to STL conversion**: import GeoTIFF, ASC, HGT, IMG and other DEM formats and produce watertight, 3D-printable terrain tiles
- **Tapered trunk base**: the tile keeps a short straight wall at its edge (2.5 mm by default), then slopes inward to a rounded trunk that encloses the mounting holes. This stops tile walls bowing and keeps tiles from touching on the board
- **Hollow or solid base, chosen per tile**: tall tiles get adaptive hollow cells (large where they fit, small where they don't) that print without supports; shallow tiles stay solid
- **Shared auto cut for batches**: every tile in a batch is scanned first and cut at one elevation, so tile tops line up on a flat board
- **Mounting holes**: four holes inset from the corners (10% by default), 10 mm deep unless that would break into the terrain
- **Labels as a separate part**: the numeric part of the filename and N/S/E/W letters are inlaid in the trunk walls where there's room, as a separate STL for a second colour. If the N doesn't fit on the north wall, a north arrow goes on the bottom
- **Satellite imagery texture**: drape your own GeoTIFF imagery over the terrain and export a textured OBJ (and/or GLB) for full-colour printing. Projections are handled without GDAL (UTM, Colorado State Plane, Web Mercator)
- **Road, trail, building, water, runway and fence overlays**: from shapefiles (or CityJSON for buildings), each exported as its own STL for multi-colour printing
- **Real-world or print units**: widths and heights can be entered in meters, feet or millimetres; the number converts when you switch units
- **3MF bundles**: each tile's parts are packed into one 3MF with separate objects, ready for a multi-colour slicer
- **Batch processing**: a whole folder of DEM tiles in one run, each tile in its own output folder. Re-running replaces the previous outputs, and BlenderGIS's temporary `_bgis` files are cleaned up so they aren't processed as tiles
- **Batch preview**: when a batch finishes, all tiles load side by side in Blender (simplified for speed, or at full detail)

## Screenshots

<img width="191" height="715" alt="image" src="https://github.com/user-attachments/assets/bd6d944b-1591-4618-8856-6ba5f8131307" />
<img width="185" height="869" alt="image" src="https://github.com/user-attachments/assets/aef1f47c-5522-46e8-a12e-46b68b34eb80" />
<img width="1748" height="961" alt="image" src="https://github.com/user-attachments/assets/f8ac7c7b-b55f-4e7c-a9ec-101f921b827f" />



## Prerequisites

### Software

| Requirement | Version | Notes |
|---|---|---|
| **Blender** | 4.5+ | Developed and tested against Blender 5.1 |
| **BlenderGIS addon** | Latest | Required for DEM import. Install from [domlysz/BlenderGIS](https://github.com/domlysz/BlenderGIS) |

### Hardware

- **RAM**: 32GB or more is comfortable for 200 mm tiles at the default detail. Higher subdivision levels (12+) need much more
- **Storage**: Adequate free disk space for large STL files (high-detail tiles can be hundreds of MB each)

### Python Dependencies (bundled with Blender)

The addon uses Blender's bundled Python (including NumPy). No extra pip packages are needed. If `pyproj` happens to be installed it is used for reprojecting imagery; otherwise the built-in projections are used.

### Optional Data Sources

- **DEM files** — GeoTIFF (`.tif`/`.tiff`), Arc ASCII Grid (`.asc`), SRTM (`.hgt`), ERDAS IMG (`.img`), or USGS DEM (`.dem`)
- **Shapefiles** (`.shp`) — For buildings, roads, and trails. Requires accompanying `.shx`, `.dbf`, and `.prj` files.
- **CityJSON** (`.json`/`.city.json`) — For 3D LoD2 building models (e.g., German state surveying office open data)
- **Satellite imagery** — A folder of GeoTIFFs (any of the supported projections) covering your tiles, for the textured terrain

## Installation

1. Download `dem_to_3d_print.py`
2. In Blender, go to **Edit → Preferences → Add-ons → Install...**
3. Select the downloaded `.py` file and click **Install Add-on**
4. Enable the addon by checking the box next to **"DEM to 3D Print STL (High-RAM)"**
5. The panel appears in the 3D Viewport sidebar under the **DEM Print** tab (press `N` to open the sidebar)

> **Important:** You must also have the [BlenderGIS](https://github.com/domlysz/BlenderGIS) addon installed and enabled, as it handles the initial DEM raster import.

## Usage

1. Open the **DEM Print** tab in the 3D Viewport sidebar
2. Select your DEM file and output folder
3. Set the print size, detail level and base options (trunk base, mounting holes, labels)
4. Optionally add overlays (roads, trails, buildings, water) and a satellite imagery folder
5. Click **Process DEM**. The tile's files are written to a folder named after the DEM inside your output folder

### Batch Processing

1. Put all DEM tiles in one folder and set it as **DEM Folder** at the bottom of the panel
2. Choose what to show when the batch finishes: **Preview** (simplified, light on memory), **Full Detail**, or **Don't Show**
3. Click **Process All**. With Auto Calculate Cut and Shared Batch Cut on, the tiles are scanned first so they all share one bottom elevation
4. **Show Output Folder** loads an existing output folder side by side without re-running; **Re-bundle Output Folder** rebuilds the 3MF files after you change parts by hand

Each tile's folder holds:
- `<tile>_terrain.stl` (or `<tile>_terrain.obj` + `.mtl` + `.png` when the imagery texture is on)
- one STL per overlay (`_roads`, `_trails`, `_buildings`, ...) and `_label.stl` for the inlaid text
- `<tile>.3mf` with all parts as separate objects (`<tile>_parts.3mf` without the terrain when the terrain is textured)

### Multi-Material Printing

All parts of a tile share one coordinate frame, so they line up when imported together. The 3MF keeps them as separate objects so each can get its own filament. For full-colour terrain, open the textured OBJ in a slicer or tool that reads OBJ textures.

## Processing Pipeline

1. **Import**: DEM loaded via BlenderGIS georaster importer, then subdivided and baked to a mesh
2. **Extrude and cut**: solid base extruded, then cut flat (shared elevation in a batch)
3. **Overlays**: buildings, roads, trails, runways, water, fence, road labels (optional)
4. **Mounting holes**: drilled to 10 mm or less, keeping 2 mm of cover under the terrain
5. **Trunk base**: edge wall, taper, rounded trunk, hollow cells where the tile is tall enough, inlaid filename and compass letters
6. **Imagery**: satellite texture baked for the tile (optional)
7. **Scale and export**: scaled to the target width; STLs, textured OBJ/GLB and the 3MF bundle written to the tile's folder

## Configuration Reference

| Parameter | Default | Description |
|---|---|---|
| Output Width | 200 mm | Target width of the printed tile |
| Subdivision Levels | 11 | Mesh detail (higher = more RAM) |
| Trunk Base | On | Tapered trunk instead of a full-width box |
| Edge Wall | 2.5 mm | Straight wall at the tile edge before the taper |
| Trunk Taper | 10° | How much the trunk leans inward going up |
| Hollow Base | Auto | Hollow cells on tall tiles, solid on shallow ones |
| Mounting Hole Diameter | 3 mm | Hole diameter |
| Mounting Hole Depth | 10 mm | Reduced automatically if it would break into the terrain |
| Base Below Lowest Point | 3 mm | Distance from the lowest terrain point to the flat bottom |
| Label Height | 6 mm | Digit height for the inlaid filename; shrinks to fit the wall |
| Road / Trail Width | 1.2 / 0.8 mm | Overlay widths at print size (meters or feet also accepted) |
| Building Height | 12 m | Extrusion height for shapefile buildings |
| Texture Size | 4096 px | Satellite texture width per tile |
| Preview Triangles per Tile | 200,000 | Terrain detail in the batch preview |

## Known Limitations

- Requires BlenderGIS for DEM import — the addon does not include its own raster reader
- Boolean operations can occasionally fail on very complex meshes; the addon tries the Manifold, Exact and Fast solvers in turn and reports when one does nothing
- The built-in projections cover UTM, Colorado State Plane and Web Mercator; NAD83(HARN) is treated without a datum shift (about 1 m)
- Bowtie alignment cutouts are skipped when the trunk base is on
- Very high subdivision levels (13+) may require 128GB+ RAM and take significant processing time
- CityJSON import expects coordinates in the same CRS as the DEM

## Tests

Headless checks run with Blender's Python module (`pip install bpy`). See [tests/README.md](tests/README.md).

## License

MIT License — see [LICENSE](LICENSE) for details.

## Acknowledgments

- [BlenderGIS](https://github.com/domlysz/BlenderGIS) by domlysz — DEM import functionality
- German state surveying offices for open CityJSON/CityGML building data
