"""Runs the whole job: elevation -> tiles -> imagery -> OpenStreetMap,
then writes project.json and a README listing what to enter in Blender."""

import datetime
import json
import os

from osgeo import ogr

from . import crs as crsmod
from . import dem as demmod
from . import gdalutil as gu
from . import grid as gridmod
from . import imagery as imgmod
from . import osm as osmmod
from . import tiling

VERSION = "1.3.1"


def project_paths(s):
    prefix = gridmod.safe_prefix(s["project_name"])
    root = os.path.join(s["out_dir"], prefix)
    return {
        "prefix": prefix,
        "root": root,
        "cache": os.path.join(root, "source"),
        "master": os.path.join(root, "dem", f"{prefix}_master_dem.tif"),
        "dem_tiles": os.path.join(root, "dem_tiles"),
        "imagery": os.path.join(root, "imagery"),
        "imagery_vrt": os.path.join(root, "dem", f"{prefix}_imagery_preview.vrt"),
        "osm": os.path.join(root, "osm"),
        "grid_shp": os.path.join(root, "grid", "tile_grid.shp"),
        "aoi_shp": os.path.join(root, "grid", "area_of_interest.shp"),
        "boundary_shp": os.path.join(root, "grid", "boundary.shp"),
        "manifest": os.path.join(root, "project.json"),
        "readme": os.path.join(root, "README_BLENDER.txt"),
    }


def grid_for(s):
    srs = crsmod.srs_from_epsg(s["epsg"])
    unit_m = crsmod.meters_per_unit(srs)
    if unit_m is None:
        raise ValueError("The target CRS must be projected (UTM or State Plane), not lat/lon.")
    return gridmod.compute_grid(
        tuple(s["aoi"]), float(s["tile_w_m"]), float(s["tile_h_m"]), float(s["px_m"]),
        unit_m=unit_m, align=s.get("align", gridmod.ALIGN_CENTER),
        edge=s.get("edge", gridmod.EDGE_EXTEND), prefix=gridmod.safe_prefix(s["project_name"]),
        counts=(int(s["cols"]), int(s["rows"])) if s.get("tile_mode") == "count" else None,
        square=bool(s.get("square", True)))


def run(s, log, set_progress, is_canceled, feedback=None, on_output=None):
    """set_progress takes 0..100. on_output(kind, path, label) is called as
    each output file is finished, so the GUI can add it to the map."""
    with gu.gdal_exceptions():
        return _run(s, log, set_progress, is_canceled, feedback, on_output)


def _run(s, log, set_progress, is_canceled, feedback, on_output):
    def emit(kind, path, label):
        if on_output is not None:
            try:
                on_output(kind, path, label)
            except Exception:
                pass

    started = datetime.datetime.now()
    paths = project_paths(s)
    for k in ("cache", "dem_tiles", "imagery", "osm"):
        os.makedirs(paths[k], exist_ok=True)
    os.makedirs(os.path.dirname(paths["master"]), exist_ok=True)
    os.makedirs(os.path.dirname(paths["grid_shp"]), exist_ok=True)

    grid = grid_for(s)
    info = gridmod.describe(grid, float(s.get("print_width_mm", 200)))
    epsg = s["epsg"]
    log(f"Project folder: {paths['root']}")
    log(f"Target CRS: EPSG:{epsg} ({crsmod.addon_crs_kind(epsg) or 'NOT known to the Blender add-on'})")
    log(f"Grid: {info['cols']} x {info['rows']} = {info['tiles']} tiles of "
        f"{info['tile_w_m']:.1f} x {info['tile_h_m']:.1f} m, {grid['tile_px_w']} x {grid['tile_px_h']} px each")
    if info["scale"]:
        log(f"Print scale 1:{info['scale']:,.0f}; mosaic {info['mosaic_mm'][0]:.0f} x "
            f"{info['mosaic_mm'][1]:.0f} mm")

    gu.write_polygons_shp(paths["aoi_shp"], epsg, [({"name": "aoi"}, tuple(s["aoi"]))],
                          [("name", ogr.OFTString, 16)])

    steps = s.get("steps", {})
    plan = [k for k in ("dem", "osm", "tiles", "imagery") if steps.get(k)]
    if not s.get("img_enabled"):
        plan = [k for k in plan if k != "imagery"]
    if not s.get("osm_enabled"):
        plan = [k for k in plan if k != "osm"]
    weights = {"dem": 35, "tiles": 10, "imagery": 35, "osm": 20}
    total = sum(weights[k] for k in plan) or 1
    base = [0.0]

    def stepper(key):
        w = weights[key] * 100.0 / total
        b = base[0]

        def p(frac):
            set_progress(b + w * max(0.0, min(1.0, frac)))
        return p, w

    out = {"paths": paths, "grid": grid, "info": info, "attribution": [], "errors": []}

    if "dem" in plan:
        log("\n== Elevation ==")
        p, w = stepper("dem")
        out["dem_stats"] = demmod.build_master(s, grid, paths, log, p, is_canceled, feedback)
        emit("dem", paths["master"], "Master DEM")
        att = demmod.SOURCES[s["dem_source"]]["attribution"]
        if att:
            out["attribution"].append(att)
        base[0] += w

    if "osm" in plan:
        log("\n== OpenStreetMap ==")
        p, w = stepper("osm")
        try:
            out["osm"] = osmmod.make_osm(s, grid, paths, log, p, is_canceled, feedback, on_output=emit)
        except gu.Cancelled:
            raise
        except osmmod.PartialFailure as e:
            out["osm"] = e.results
            out["errors"].append(f"OpenStreetMap layer(s) failed: {e}")
        except Exception as e:
            if is_canceled():
                raise gu.Cancelled()
            out["osm"] = {}
            out["errors"].append(f"OpenStreetMap: {e}")
            log(f"  OpenStreetMap failed: {e}")
            log("  Everything else is saved. Tick only the OpenStreetMap step and run again later.")
        if out["osm"] or _existing_osm(paths):
            out["attribution"].append(osmmod.ATTRIBUTION)
        base[0] += w

    flat = s.get("dem_flatten_lakes", "auto")
    if flat == "auto":
        flat = "always" if s.get("dem_source") in ("cop30", "cop90") else "never"
    water_shp = os.path.join(paths["osm"], "water.shp")
    if flat == "always" and ("dem" in plan or "osm" in plan) and os.path.exists(water_shp):
        from . import osmpost
        if osmpost.master_matches(paths["master"], grid):
            log("\n== Flatten lakes ==")
            osmpost.flatten_lakes(paths["master"], water_shp, log)
            if "tiles" not in plan:
                log("  Run the 'Cut DEM tiles' step so the tiles get the flat lakes.")
            emit("dem", paths["master"], "Master DEM")

    records = None
    if "tiles" in plan:
        log("\n== DEM tiles ==")
        p, w = stepper("tiles")
        records = tiling.cut_tiles(s, grid, paths, log, p, is_canceled)
        base[0] += w
    else:
        tiling.write_grid_shp(paths["grid_shp"], epsg, grid["tiles"])
    emit("grid", paths["grid_shp"], "Tile grid")
    if records is None:
        records = []
        for t in grid["tiles"]:
            r = dict(t)
            f = os.path.join(paths["dem_tiles"], t["name"] + ".tif")
            r["file"] = f if os.path.exists(f) else (None if os.listdir(paths["dem_tiles"]) else True)
            records.append(r)
    out["tiles"] = records

    if "imagery" in plan:
        log("\n== Imagery ==")
        p, w = stepper("imagery")
        img = imgmod.make_imagery(s, grid, records, paths, log, p, is_canceled, feedback,
                                  on_output=emit)
        out["imagery"] = img
        if img.get("attribution"):
            out["attribution"].append(img["attribution"])
        base[0] += w

    set_progress(100)
    write_manifest(s, out, started)
    write_readme(s, out)
    mins = (datetime.datetime.now() - started).total_seconds() / 60
    if out["errors"]:
        log(f"\nFinished in {mins:.1f} min with problems:")
        for e in out["errors"]:
            log(f"  - {e}")
    else:
        log(f"\nDone in {mins:.1f} min.")
    log(f"Blender settings: {paths['readme']}")
    return out


def _existing_osm(paths):
    found = {}
    for key in osmmod.LAYERS:
        p = os.path.join(paths["osm"], f"{key}.shp")
        if os.path.exists(p):
            found[key] = p
    return found


def _rel(path, root):
    """Path relative to the project folder, with forward slashes."""
    return os.path.relpath(path, root).replace(os.sep, "/")


def _tile_entry(t, paths):
    root = paths["root"]
    f = t["file"] if isinstance(t.get("file"), str) else None
    img = os.path.join(paths["imagery"], t["name"] + ".tif")
    osm_dir = os.path.join(paths["osm"], t["name"])
    osm = {}
    if os.path.isdir(osm_dir):
        for n in sorted(os.listdir(osm_dir)):
            if n.lower().endswith(".shp"):
                osm[n[:-4]] = _rel(os.path.join(osm_dir, n), root)
    return {"name": t["name"], "row": t["row"], "col": t["col"], "bounds": t["bounds"],
            "zmin": t.get("zmin"), "zmax": t.get("zmax"),
            "file": f, "file_rel": _rel(f, root) if f else None,
            "imagery": img if os.path.exists(img) else None,
            "imagery_rel": _rel(img, root) if os.path.exists(img) else None,
            "osm_rel": osm}


def write_manifest(s, out, started):
    paths = out["paths"]
    old = {}
    if os.path.exists(paths["manifest"]):
        try:
            with open(paths["manifest"], encoding="utf-8") as f:
                old = json.load(f)
        except Exception:
            old = {}
    g = out["grid"]
    data = {
        "plugin": "Terrain Tile Prep",
        "version": VERSION,
        "updated": started.isoformat(timespec="seconds"),
        "settings": s,
        "crs": f"EPSG:{s['epsg']}",
        "grid": {k: g[k] for k in ("bounds", "cols", "rows", "tile_w_m", "tile_h_m",
                                   "tile_px_w", "tile_px_h", "px_m")},
        "print": out["info"],
        "output_dir": "print",          # where the add-on should write the prints
        "folders": {"dem_tiles": "dem_tiles", "imagery": "imagery", "osm": "osm",
                    "grid": "grid", "master_dem": _rel(paths["master"], paths["root"])},
        "tiles": [_tile_entry(t, paths) for t in out["tiles"]],
        "dem_stats": out.get("dem_stats", old.get("dem_stats")),
        "osm_layers": _existing_osm(paths),
        "osm_layers_rel": {k: _rel(v, paths["root"]) for k, v in _existing_osm(paths).items()},
        "attribution": sorted(set(out["attribution"] + old.get("attribution", []))),
    }
    with open(paths["manifest"], "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def write_readme(s, out):
    paths = out["paths"]
    info = out["info"]
    osm = _existing_osm(paths)
    has_img = any(n.lower().endswith(".tif") for n in os.listdir(paths["imagery"])) \
        if os.path.isdir(paths["imagery"]) else False
    L = []

    def row(label, value):
        L.append(f"{(label + ' ').ljust(27, '.')} {value}")

    L.append(f"Terrain Tile Prep: {s['project_name']}")
    L.append("=" * 60)
    L.append("")
    L.append("What to enter in Blender (DEM to 3D Print STL add-on)")
    L.append("-" * 60)
    L.append("Easiest: click 'Load QGIS Tile Prep Project...' in the add-on and pick")
    L.append(f"{paths['manifest']}")
    L.append("It fills in everything below and sends the prints to the project's print/ folder.")
    L.append("")
    row("Batch Input Folder", paths["dem_tiles"])
    row("Include Subfolders", "off")
    row("Raster CRS", f"EPSG:{s['epsg']}  (auto-detect also works)")
    row("Output Width (mm)", f"{float(s.get('print_width_mm', 200)):g}")
    if has_img:
        row("Imagery Folder", paths["imagery"])
        row("Imagery CRS", "leave blank (stored in each image)")
        row("Texture Size (px)", int(s.get("img_px", 4096)))
    for key, p in osm.items():
        field = osmmod.LAYERS[key][1]
        if field:
            row(field, p)
    if os.path.exists(paths["boundary_shp"]):
        row("Boundary / Fence Shapefile", paths["boundary_shp"])
    L.append("")
    L.append("Turn on 'Auto Calculate Cut' and 'Shared Batch Cut' so every tile's base is")
    L.append("cut at the same elevation and the tops line up across the mosaic.")
    if has_img:
        L.append("Set the add-on's Texture Size to the same number of pixels as above.")
        L.append("Per-tile image names match the DEM tiles, so the add-on reads each tile's own")
        L.append("image first. Textured Format 'OBJ, Colors in File' (the default) can't hold more")
        L.append("colour detail than the terrain mesh has vertices; 'OBJ + Texture' or 'GLB' keep")
        L.append("the full image resolution if your slicer reads them.")
    if any(os.path.isdir(os.path.join(paths["osm"], n)) for n in os.listdir(paths["osm"])) \
            if os.path.isdir(paths["osm"]) else False:
        L.append("osm/<tile>/ holds each tile's own copy of the OpenStreetMap layers (only the")
        L.append("features touching that tile), for faster imports.")
    L.append("")
    L.append("Grid")
    L.append("-" * 60)
    L.append(f"{info['cols']} columns x {info['rows']} rows = {info['tiles']} tiles")
    L.append(f"Each tile: {info['tile_w_m']:.1f} x {info['tile_h_m']:.1f} m on the ground, "
             f"{info['print_tile_mm'][0]:.0f} x {info['print_tile_mm'][1]:.0f} mm printed")
    if info["scale"]:
        L.append(f"Scale 1:{info['scale']:,.0f}; whole mosaic {info['mosaic_mm'][0]:.0f} x "
                 f"{info['mosaic_mm'][1]:.0f} mm")
    L.append("Tile names are <project>_RRCC: row RR counted from the north, column CC from")
    L.append("the west. The add-on prints the RRCC digits on each tile's south face.")
    st = out.get("dem_stats")
    if st:
        L.append(f"Elevation {st['min']:.1f} to {st['max']:.1f} (relief {st['max'] - st['min']:.1f})")
    L.append("")
    L.append("Folders")
    L.append("-" * 60)
    L.append("dem_tiles/  DEM tiles for the batch (nothing else should go in here)")
    L.append("imagery/    one RGB GeoTIFF per tile, slightly larger than the tile")
    L.append("osm/        OpenStreetMap shapefiles for the whole grid; osm/<tile>/ per tile")
    L.append("print/      where the add-on writes the STL/3MF files (made by the loader)")
    L.append("grid/       tile grid, area of interest and boundary shapefiles")
    L.append("dem/        master DEM for the whole grid and an imagery preview mosaic")
    L.append("source/     downloads and caches (safe to delete)")
    if out["attribution"]:
        L.append("")
        L.append("Credits (include these when you publish the model)")
        L.append("-" * 60)
        for a in sorted(set(out["attribution"])):
            L.append(a)
    with open(paths["readme"], "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
