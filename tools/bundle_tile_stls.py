"""Bundle per-tile STL files into single 3MF files for easy slicer import.

What this solves
----------------
After running the DEM-to-3D-print addon in batch, you end up with several STL
files per tile, for example:

    dem_LD32251344_terrain.stl
    dem_LD32251344_buildings.stl
    dem_LD32251344_roads.stl
    dem_LD32251344_trails.stl
    dem_LD32251344_water.stl
    ...

This script groups all STLs for each tile by their common prefix (everything
before the last underscore-suffix like "_terrain", "_roads") and packs them
into one .3mf file per tile. The 3MF format preserves each STL as a separate
"object" inside the file, so when you import the 3MF into Bambu Studio,
OrcaSlicer, PrusaSlicer, or Cura, each part shows up independently and you
can assign different filaments/colors to each one.

Usage
-----
    # Default: look in current directory, write 3MFs into ./bundled/
    python bundle_tile_stls.py

    # Custom input and output folders
    python bundle_tile_stls.py --input "B:/Terrain/Peterson/STL" --output "B:/Terrain/Peterson/3MF"

    # Dry run: show what would be created without writing anything
    python bundle_tile_stls.py --dry-run

Requirements
------------
Python 3.7+ standard library only. No pip installs, no external dependencies.

How it identifies tiles
-----------------------
The script looks for files matching <prefix>_<part>.stl where <part> is one
of: terrain, buildings, roads, trails, runways, taxiways, fence, water,
road_labels, label. Everything before that final _<part> suffix is treated as the
tile ID. So "dem_LD32251344_roads.stl" -> tile "dem_LD32251344", part "roads".
Any STL files that don't match this pattern are skipped with a warning.
"""

from __future__ import annotations

import argparse
import os
import re
import struct
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Iterable


# The recognized part suffixes. If you add more export categories to the addon,
# list them here so the grouping logic knows to split them off the tile name.
PART_SUFFIXES = (
    "terrain",
    "buildings",
    "roads",
    "trails",
    "runways",
    "taxiways",
    "fence",
    "water",
    "road_labels",
    "label",        # filename label inlay (add-on v9.3+)
)

# Compile once. Captures (tile_id, part_name).
_SUFFIX_ALTERNATION = "|".join(re.escape(p) for p in PART_SUFFIXES)
_FILENAME_PATTERN = re.compile(
    rf"^(?P<tile>.+)_(?P<part>{_SUFFIX_ALTERNATION})\.stl$",
    re.IGNORECASE,
)


# --- STL reading -----------------------------------------------------------

def _read_stl(path: Path) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Parse an STL file into (vertices, triangles).

    Supports both binary and ASCII STL. Triangles are de-duplicated against
    vertex indices so the 3MF output isn't bloated -- STLs store each triangle
    with its 3 vertices inline (no sharing), which is ~3x more data than needed.

    Returns
    -------
    vertices : list of (x, y, z) tuples
    triangles : list of (i1, i2, i3) vertex-index tuples
    """
    with open(path, "rb") as f:
        head = f.read(5)
    if head.lower() == b"solid":
        # Might be ASCII, but some binary STLs also start with "solid" in their
        # 80-byte header. Do a safer test by checking if the file is big enough
        # to be the binary layout (80 + 4 + N*50 bytes for N triangles).
        try:
            return _read_ascii_stl(path)
        except ValueError:
            return _read_binary_stl(path)
    return _read_binary_stl(path)


def _read_binary_stl(path: Path):
    """Binary STL: 80-byte header, uint32 triangle count, then 50 bytes per tri."""
    with open(path, "rb") as f:
        f.read(80)  # skip header
        (n_tris,) = struct.unpack("<I", f.read(4))
        # Read all triangles at once -- 50 bytes each:
        #   3 floats normal (12) + 3*3 floats verts (36) + uint16 attr (2)
        raw = f.read(50 * n_tris)
    if len(raw) < 50 * n_tris:
        raise ValueError(f"Binary STL truncated: {path}")

    vertex_map: dict[tuple[float, float, float], int] = {}
    vertices: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []

    for i in range(n_tris):
        base = i * 50
        # 12 bytes normal (skipped), then 36 bytes of 3 vertices, then 2 bytes attr
        v_bytes = raw[base + 12 : base + 48]
        coords = struct.unpack("<9f", v_bytes)
        idxs = []
        for j in range(3):
            key = (coords[j * 3], coords[j * 3 + 1], coords[j * 3 + 2])
            idx = vertex_map.get(key)
            if idx is None:
                idx = len(vertices)
                vertex_map[key] = idx
                vertices.append(key)
            idxs.append(idx)
        triangles.append((idxs[0], idxs[1], idxs[2]))

    return vertices, triangles


def _read_ascii_stl(path: Path):
    """ASCII STL: text with 'vertex x y z' lines, 3 per 'facet' block."""
    vertex_map: dict[tuple[float, float, float], int] = {}
    vertices: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []

    current: list[int] = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line.startswith("vertex"):
                parts = line.split()
                if len(parts) < 4:
                    raise ValueError(f"Bad vertex line in {path}: {line!r}")
                key = (float(parts[1]), float(parts[2]), float(parts[3]))
                idx = vertex_map.get(key)
                if idx is None:
                    idx = len(vertices)
                    vertex_map[key] = idx
                    vertices.append(key)
                current.append(idx)
                if len(current) == 3:
                    triangles.append((current[0], current[1], current[2]))
                    current = []
    if not triangles:
        raise ValueError(f"No triangles found in ASCII STL: {path}")
    return vertices, triangles


# --- 3MF writing -----------------------------------------------------------

# These three XML files are always identical for a simple 3MF, so they're
# stored as module-level constants rather than built each time.
_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>
"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""


def _xml_escape(s: str) -> str:
    """Escape special characters for safe XML attribute/text embedding."""
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _format_float(v: float) -> str:
    """Format a float with enough precision but no trailing zeros of noise."""
    # 7 significant digits is plenty for 3D print scales and keeps file size down.
    # Python's 'g' format strips trailing zeros: 1.23000 -> 1.23
    return format(v, ".7g")


def _build_3mf_model_xml(parts: list[tuple[str, list, list]]) -> str:
    """Build the 3D/3dmodel.model XML content.

    parts is a list of (name, vertices, triangles) tuples. Each becomes a
    separate <object> with its own <mesh>, which is what makes slicers treat
    them as independent parts.
    """
    out: list[str] = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>')
    out.append(
        '<model unit="millimeter" '
        'xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
    )
    out.append("  <resources>")

    # Assign sequential object IDs starting at 1. IDs must be unique positive
    # integers within the package.
    for obj_id, (name, verts, tris) in enumerate(parts, start=1):
        out.append(f'    <object id="{obj_id}" type="model" name="{_xml_escape(name)}">')
        out.append("      <mesh>")
        out.append("        <vertices>")
        for x, y, z in verts:
            out.append(
                f'          <vertex x="{_format_float(x)}" '
                f'y="{_format_float(y)}" z="{_format_float(z)}"/>'
            )
        out.append("        </vertices>")
        out.append("        <triangles>")
        for v1, v2, v3 in tris:
            out.append(f'          <triangle v1="{v1}" v2="{v2}" v3="{v3}"/>')
        out.append("        </triangles>")
        out.append("      </mesh>")
        out.append("    </object>")

    out.append("  </resources>")

    # The <build> section tells slicers which objects to actually place on the
    # print bed. We reference every object with the identity transform so they
    # appear where their STL coordinates say they should (same positions as if
    # you'd imported each STL individually, preserving alignment).
    out.append("  <build>")
    for obj_id in range(1, len(parts) + 1):
        out.append(f'    <item objectid="{obj_id}"/>')
    out.append("  </build>")
    out.append("</model>")
    return "\n".join(out)


def _write_3mf(output_path: Path, parts: list[tuple[str, list, list]]) -> None:
    """Write a 3MF (zip) file containing all the parts as separate objects."""
    model_xml = _build_3mf_model_xml(parts)
    # ZIP_DEFLATED compresses the XML significantly (the model file is usually
    # 80-95% compressible since it's repetitive XML with lots of floats).
    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("3D/3dmodel.model", model_xml)


# --- Orchestration ---------------------------------------------------------

def _group_stls_by_tile(input_dir: Path) -> dict[str, list[tuple[str, Path]]]:
    """Scan for STL files and group them by tile ID.

    Returns a mapping: tile_id -> list of (part_name, file_path) pairs,
    sorted so "terrain" always comes first (it's the biggest piece and
    serves as the visual anchor in the slicer preview).
    """
    groups: dict[str, list[tuple[str, Path]]] = defaultdict(list)
    skipped: list[Path] = []

    for stl_path in sorted(input_dir.glob("*.stl")):
        m = _FILENAME_PATTERN.match(stl_path.name)
        if m is None:
            skipped.append(stl_path)
            continue
        tile = m.group("tile")
        part = m.group("part").lower()
        groups[tile].append((part, stl_path))

    if skipped:
        print(f"  Note: {len(skipped)} STL file(s) did not match the <tile>_<part>.stl "
              f"naming pattern and were skipped:")
        for p in skipped[:5]:
            print(f"    {p.name}")
        if len(skipped) > 5:
            print(f"    ... and {len(skipped) - 5} more")

    # Sort parts within each tile: terrain first, then alphabetical. Terrain being
    # first ensures it's object id=1 in the 3MF, which makes it the default
    # selected part when you open the file in a slicer.
    def sort_key(item):
        name = item[0]
        return (0 if name == "terrain" else 1, name)

    for tile in groups:
        groups[tile].sort(key=sort_key)

    return dict(groups)


def _bundle_tile(
    tile: str,
    parts: list[tuple[str, Path]],
    output_dir: Path,
    dry_run: bool,
) -> tuple[bool, str]:
    """Bundle one tile's STLs into a single 3MF. Returns (success, message)."""
    output_path = output_dir / f"{tile}.3mf"

    if dry_run:
        part_names = ", ".join(p[0] for p in parts)
        return True, f"  [dry-run] would write {output_path.name} ({len(parts)} parts: {part_names})"

    try:
        loaded: list[tuple[str, list, list]] = []
        for part_name, stl_path in parts:
            verts, tris = _read_stl(stl_path)
            loaded.append((part_name, verts, tris))
        _write_3mf(output_path, loaded)
        size_kb = output_path.stat().st_size / 1024
        part_names = ", ".join(p[0] for p in parts)
        return True, f"  [OK]  {output_path.name} ({len(parts)} parts: {part_names}) - {size_kb:.0f} KB"
    except Exception as exc:
        # Don't swallow -- include enough context to debug which tile/file broke
        return False, f"  [FAIL] {tile}: {exc}"


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bundle per-tile STLs into single 3MF files for slicer import."
    )
    parser.add_argument(
        "--input", "-i", type=Path, default=Path("."),
        help="Folder containing STL files (default: current directory)",
    )
    parser.add_argument(
        "--output", "-o", type=Path, default=None,
        help="Folder to write 3MF files (default: <input>/bundled)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would be bundled without writing any files",
    )
    args = parser.parse_args(argv)

    input_dir: Path = args.input.resolve()
    if not input_dir.is_dir():
        print(f"Error: input folder not found: {input_dir}", file=sys.stderr)
        return 2

    output_dir: Path = (args.output or input_dir / "bundled").resolve()
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)

    print(f"Input:  {input_dir}")
    print(f"Output: {output_dir}" + ("  [dry-run]" if args.dry_run else ""))
    print()

    groups = _group_stls_by_tile(input_dir)
    if not groups:
        print("No tiles found (expected files like dem_LDxxxxxxxx_terrain.stl).")
        return 1

    print(f"Found {len(groups)} tile(s):")
    print()
    successes = 0
    failures = 0
    for tile in sorted(groups):
        parts = groups[tile]
        ok, msg = _bundle_tile(tile, parts, output_dir, args.dry_run)
        print(msg)
        if ok:
            successes += 1
        else:
            failures += 1

    print()
    print(f"Done: {successes} succeeded, {failures} failed")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
