"""
DEM to 3D Print STL - HIGH PERFORMANCE VERSION
Optimized for systems with massive RAM (64GB+)

Version: 9.8 High-RAM - Blender 4.5+ compatible (including Blender 5.0+)
- NEW (9.8): N/E/S/W inlaid in the trunk faces (with the filename label)
  where there is room; the north arrow goes on the bottom only when N
  doesn't fit on the north wall, in a solid patch clear of the cells.
- NEW (9.8): BlenderGIS's <name>_bgis.tif/.wld temp files are deleted after
  import and never picked up as DEMs by a batch.
- NEW (9.7): Every real-world size (road/trail/runway/fence/water widths,
  heights, depths, building sizes, labels) has a unit menu: m, ft or mm on
  the print; switching converts the number. New print-friendly defaults.
- NEW (9.7): Adaptive hollow cells (quadtree): one big cell where the roof
  fits, split in four where it doesn't, down to Min Cell Size.
- FIX (9.6): Auto cut measured the lowest point after the base was
  extruded, so it cut below the extrusion and nothing was removed (507 mm
  tall tiles). It now uses the terrain surface.
- FIX (9.6): A boolean that silently does nothing (MANIFOLD refusing
  non-manifold input) is no longer counted as success.
- FIX (9.6): Shapefile segments that cross a tile with both ends outside
  are kept. Each step prints its time in the console.
- NEW (9.5): Each tile's files go in their own subfolder. 3MF bundling is
  built in (no external script) and runs after every tile. Since 9.14 the
  3MF holds one object with a part per STL (and the textured terrain with its
  colours), centred on the bed. "Re-bundle Output Folder" button.
- NEW (9.4): Satellite texture. GeoTIFF orthophotos from a folder are
  reprojected onto the tile and baked into a texture on the terrain's
  upward-facing surface; exported as <tile>_terrain.obj/.mtl/.png (or GLB)
  for full-color slicers. Other parts stay separate STLs.
- NEW (9.3): Trunk has rounded corners centred on the screw holes and walls
  that taper outward (10 deg) up to the sloped underside. Optional open-bottom
  hollow cells with pointed roofs, sized per tile, only where they fit.
  Screw holes default to 10 mm, limited per hole by the terrain above.
  Auto cut uses one shared elevation across a batch (tops line up), a set
  distance below the lowest point. Filename digits become a flush,
  separate-color label in the south face (_label.stl).
- NEW (9.2): Tapered trunk base. Short vertical wall at the tile edge, sloped
  underside, narrower base enclosing the mounting holes. Overlays that dip
  below the new underside are clipped to match.

COMPATIBILITY:
- Blender 4.5+: Uses FAST boolean solver, legacy STL exporter addon
- Blender 5.0+: Uses FLOAT/EXACT/MANIFOLD solvers, native C++ STL exporter
- Automatic detection of available APIs — no user configuration needed

FEATURES:
- Boundary clip — import a polygon shapefile (e.g. military base perimeter)
  and clip the terrain tile and all overlays to that boundary
  - Tiles fully inside the boundary are untouched
  - Tiles partially outside are cleanly cut at the boundary
  - Tiles fully outside the boundary produce an error/skip
  - Configurable subdivision for smooth curved boundary edges
- Mounting holes — cylindrical cutouts near corners for back-mounting tiles
  - Configurable diameter (default 3mm) and uses same depth as bowtie cutouts
  - Positioned 10% in from each corner for secure mounting
- Water body shapefile support — lakes, rivers, reservoirs as separate STL
- CityJSON building import (LoD2 3D buildings from German cadastral data)
  with correct terrain Z elevation alignment
- Bowtie alignment cutouts for tile registration (EXACT solver, per-cutout)
- Building/road/trail shapefile support with shrinkwrap workflow
- Road labels — auto-generated 3D street name labels from shapefile attributes
- Debossed filename and north arrow on tile bottom (independently toggleable)
- Raster CRS override for DEM files with missing/incorrect projection info
- Batch processing of entire DEM tile folders
- Multi-STL export for multi-material/multi-color printing
"""

bl_info = {
    "name": "DEM to 3D Print STL (High-RAM)",
    "author": "Christopher Jorgensen",
    "version": (9, 15, 0),
    "blender": (4, 5, 0),
    "location": "View3D > Sidebar > DEM Print",
    "description": "High-performance DEM processing for systems with 64GB+ RAM - Blender 4.5+ and 5.0+ compatible",
    "category": "Import-Export",
}

import bpy
import os
import time
import math
import json

try:
    import bmesh
    from mathutils import Vector
    from bpy.props import (
        StringProperty, 
        FloatProperty, 
        IntProperty, 
        BoolProperty,
        EnumProperty,
        FloatVectorProperty,
        PointerProperty
    )
    from bpy.types import Operator, Panel, PropertyGroup
except ImportError:
    pass


# -----------------------------------------------------------------------------
# Minimal shapefile reader (drop-in replacement for pyshp's `shapefile` module)
# -----------------------------------------------------------------------------
# Implements only the subset of the pyshp API used by this addon:
#   reader = MiniShapefileReader(base_path_or_shp_path)
#   reader.fields            # list of field descriptors; index 0 is deletion flag
#                            # each entry is (name, type_char, length, decimal)
#   reader.shapes()          # list of shape objects with .points, .parts, .shapeType
#   reader.records()         # list of records, indexable by column (list-like)
#
# Why this exists: pyshp isn't bundled with Blender, and asking users to pip
# install packages into Blender's Python is a pain. The DBF and SHP formats
# are both simple enough to parse directly in <150 lines.
#
# References:
#   SHP: ESRI Shapefile Technical Description, July 1998
#        https://www.esri.com/library/whitepapers/pdfs/shapefile.pdf
#   DBF: https://en.wikipedia.org/wiki/.dbf — dBase III/IV variant
import struct as _struct


class _MiniShape:
    """Minimal shape object matching pyshp's interface (points, parts, shapeType)."""
    __slots__ = ('points', 'parts', 'shapeType')
    
    def __init__(self, shape_type, points, parts):
        self.shapeType = shape_type
        self.points = points  # list of (x, y) tuples
        self.parts = parts    # list of ring start indices


class _MiniRecord(list):
    """Record that supports both index and attribute access (like pyshp)."""
    pass


class MiniShapefileReader:
    """Minimal stand-in for pyshp's shapefile.Reader.
    
    Reads enough of the SHP + DBF files to support road-label extraction.
    Does NOT support editing, writing, shape filtering, or .shx index reading.
    """
    
    # Shape type codes per ESRI spec
    NULL = 0
    POINT = 1
    POLYLINE = 3
    POLYGON = 5
    MULTIPOINT = 8
    POINT_Z = 11
    POLYLINE_Z = 13
    POLYGON_Z = 15
    MULTIPOINT_Z = 18
    POINT_M = 21
    POLYLINE_M = 23
    POLYGON_M = 25
    MULTIPOINT_M = 28
    
    # Types that have .parts and polyline/polygon points
    _PARTED_TYPES = {POLYLINE, POLYGON, POLYLINE_Z, POLYGON_Z, POLYLINE_M, POLYGON_M}
    # Types that have Z values in addition to X/Y
    _Z_TYPES = {POINT_Z, POLYLINE_Z, POLYGON_Z, MULTIPOINT_Z}
    
    def __init__(self, path):
        """Accepts either '.../foo' or '.../foo.shp'. Reads both .shp and .dbf."""
        if path.lower().endswith('.shp'):
            base = path[:-4]
        else:
            base = path
        self._shp_path = base + '.shp'
        self._dbf_path = base + '.dbf'
        self._shapes = None
        self._records = None
        self.fields = None  # populated lazily
        
        # Parse DBF header eagerly so .fields is available right away
        self._read_dbf_header()
    
    # ---- DBF parsing ----
    
    def _read_dbf_header(self):
        """Read the DBF header to populate self.fields and cache record layout."""
        with open(self._dbf_path, 'rb') as f:
            header = f.read(32)
            if len(header) < 32:
                raise ValueError(f"DBF header truncated: {self._dbf_path}")
            
            # Header layout:
            #   0:    version byte
            #   1:3:  last update (YYMMDD)
            #   4:7:  number of records (uint32 little-endian)
            #   8:9:  bytes in header (uint16)
            #   10:11: bytes per record (uint16)
            self._n_records = _struct.unpack('<I', header[4:8])[0]
            header_len = _struct.unpack('<H', header[8:10])[0]
            self._record_len = _struct.unpack('<H', header[10:12])[0]
            
            # Field descriptors are 32 bytes each, starting at byte 32, terminated by 0x0D
            n_fields = (header_len - 32 - 1) // 32
            
            # pyshp convention: self.fields[0] is a synthetic DeletionFlag entry
            self.fields = [('DeletionFlag', 'C', 1, 0)]
            self._field_offsets = []  # byte offset within a record for each real field
            self._field_lengths = []
            self._field_types = []
            
            byte_offset = 1  # first byte of record is deletion flag
            for _ in range(n_fields):
                fd = f.read(32)
                if len(fd) < 32 or fd[0] == 0x0D:
                    break
                # Field descriptor layout:
                #   0:10: field name (null-padded ASCII)
                #   11:   field type (C/N/F/D/L/M)
                #   16:   field length (byte)
                #   17:   decimal count (byte)
                name = fd[0:11].split(b'\x00', 1)[0].decode('ascii', errors='replace')
                ftype = chr(fd[11])
                flen = fd[16]
                fdec = fd[17]
                self.fields.append((name, ftype, flen, fdec))
                self._field_offsets.append(byte_offset)
                self._field_lengths.append(flen)
                self._field_types.append(ftype)
                byte_offset += flen
            
            # Cache position where records start
            self._records_start = header_len
    
    def _read_dbf_records(self):
        """Parse all DBF records into a list of _MiniRecord objects."""
        if self._records is not None:
            return self._records
        
        records = []
        with open(self._dbf_path, 'rb') as f:
            f.seek(self._records_start)
            for _ in range(self._n_records):
                buf = f.read(self._record_len)
                if len(buf) < self._record_len:
                    break
                # Skip deleted records (first byte is '*' = 0x2A)
                if buf[0:1] == b'*':
                    records.append(_MiniRecord())
                    continue
                
                rec = _MiniRecord()
                for i, (offset, flen, ftype) in enumerate(
                    zip(self._field_offsets, self._field_lengths, self._field_types)
                ):
                    raw = buf[offset:offset + flen]
                    val = self._parse_dbf_field(raw, ftype)
                    rec.append(val)
                records.append(rec)
        
        self._records = records
        return records
    
    @staticmethod
    def _parse_dbf_field(raw, ftype):
        """Convert raw DBF bytes to a Python value based on field type."""
        s = raw.decode('latin-1', errors='replace').strip()
        if ftype == 'C':
            return s
        elif ftype in ('N', 'F'):
            if not s or s in ('*', '-'):
                return None
            try:
                if '.' in s:
                    return float(s)
                return int(s)
            except ValueError:
                return None
        elif ftype == 'L':
            return s.upper() in ('T', 'Y', '1')
        elif ftype == 'D':
            return s  # date as YYYYMMDD string; pyshp returns date objects but we don't need that
        else:
            return s
    
    # ---- SHP parsing ----
    
    def _read_shp(self):
        """Parse the .shp file and return list of _MiniShape objects."""
        if self._shapes is not None:
            return self._shapes
        
        shapes = []
        with open(self._shp_path, 'rb') as f:
            # File header is 100 bytes; we skip it (don't need file-level bbox)
            f.seek(100)
            
            while True:
                # Record header: 8 bytes (record number + content length, both big-endian)
                rec_header = f.read(8)
                if len(rec_header) < 8:
                    break
                # Content length is in 16-bit words, so *2 for bytes
                content_len_words = _struct.unpack('>I', rec_header[4:8])[0]
                content_len = content_len_words * 2
                
                content = f.read(content_len)
                if len(content) < content_len:
                    break
                
                shape_type = _struct.unpack('<I', content[0:4])[0]
                
                if shape_type == self.NULL:
                    shapes.append(_MiniShape(shape_type, [], []))
                    continue
                
                if shape_type == self.POINT or shape_type == self.POINT_Z or shape_type == self.POINT_M:
                    x, y = _struct.unpack('<dd', content[4:20])
                    shapes.append(_MiniShape(shape_type, [(x, y)], []))
                    continue
                
                # POLYLINE / POLYGON / MULTIPOINT (and Z/M variants)
                # Layout: shape_type(4) + bbox(32) + num_parts(4) + num_points(4) +
                #         parts[num_parts](num_parts*4) + points[num_points](num_points*16)
                if shape_type in self._PARTED_TYPES:
                    num_parts = _struct.unpack('<I', content[36:40])[0]
                    num_points = _struct.unpack('<I', content[40:44])[0]
                    parts_end = 44 + num_parts * 4
                    parts = list(_struct.unpack(f'<{num_parts}I', content[44:parts_end]))
                    points_end = parts_end + num_points * 16
                    raw_points = _struct.unpack(
                        f'<{num_points * 2}d',
                        content[parts_end:points_end]
                    )
                    points = [(raw_points[i * 2], raw_points[i * 2 + 1]) for i in range(num_points)]
                    shapes.append(_MiniShape(shape_type, points, parts))
                    continue
                
                if shape_type == self.MULTIPOINT or shape_type == self.MULTIPOINT_Z:
                    num_points = _struct.unpack('<I', content[36:40])[0]
                    end = 40 + num_points * 16
                    raw_points = _struct.unpack(f'<{num_points * 2}d', content[40:end])
                    points = [(raw_points[i * 2], raw_points[i * 2 + 1]) for i in range(num_points)]
                    shapes.append(_MiniShape(shape_type, points, []))
                    continue
                
                # Unknown shape type — record a null shape to keep indices aligned with records
                shapes.append(_MiniShape(shape_type, [], []))
        
        self._shapes = shapes
        return shapes
    
    # ---- Public API (matches pyshp) ----
    
    def shapes(self):
        return self._read_shp()
    
    def records(self):
        return self._read_dbf_records()
    
    def __len__(self):
        return self._n_records
    
    def close(self):
        pass  # Nothing to close; files are opened/closed per-method


def _import_shapefile_module():
    """Return a module-like object exposing Reader.
    
    Tries the real pyshp package first (`import shapefile`); falls back to our
    minimal reader. This lets existing code that does `import shapefile` keep
    working if pyshp is ever installed, while also working out of the box.
    """
    try:
        import shapefile as _sf  # real pyshp
        return _sf
    except ImportError:
        # Return a shim module with Reader attribute
        class _ShimModule:
            Reader = MiniShapefileReader
        return _ShimModule()


# -----------------------------------------------------------------------------


def _set_bool_solver(bool_mod, preferred='EXACT'):
    """Set boolean solver with Blender version compatibility.
    
    Blender 5.0+ has: FLOAT, EXACT, MANIFOLD
    Blender 4.5-4.x had: FAST (renamed to FLOAT in 5.0), EXACT
    Blender 3.x had: FAST, EXACT
    
    This helper maps old solver names to new ones and falls back
    gracefully if the preferred solver is not available.
    """
    # Map old names to new (FAST was renamed to FLOAT in Blender 5.0)
    solver_map = {'FAST': 'FLOAT'}
    solver = solver_map.get(preferred, preferred)
    
    # Try the preferred solver first
    try:
        bool_mod.solver = solver
    except TypeError:
        # Preferred solver not available — try fallback chain
        # Try FAST first (for Blender 4.x), then others
        for fallback in ['FAST', 'FLOAT', 'EXACT', 'MANIFOLD']:
            try:
                bool_mod.solver = fallback
                break
            except TypeError:
                continue


def _export_stl(filepath, use_selection=True, global_scale=1.0, ascii_format=False):
    """Export STL with Blender version compatibility.
    
    Blender 4.1+ uses bpy.ops.wm.stl_export (C++ native, 3-10x faster)
    Blender 4.0 and below use bpy.ops.export_mesh.stl (Python addon)
    
    Both paths produce identical output — only performance differs.
    """
    if hasattr(bpy.ops.wm, 'stl_export'):
        # Blender 4.1+ native C++ exporter
        bpy.ops.wm.stl_export(
            filepath=filepath,
            export_selected_objects=use_selection,
            global_scale=global_scale,
            ascii_format=ascii_format
        )
    elif hasattr(bpy.ops.export_mesh, 'stl'):
        # Legacy Python addon exporter
        bpy.ops.export_mesh.stl(
            filepath=filepath,
            use_selection=use_selection,
            global_scale=global_scale,
            ascii=ascii_format
        )
    else:
        raise RuntimeError("No STL exporter available. Install the legacy STL addon from Blender Extensions.")



# ===========================================================================
# Satellite imagery support (v9.4): projections, GeoTIFF headers, PNG output
# ---------------------------------------------------------------------------
# Blender ships without GDAL or pyproj, so the transforms needed to line up
# imagery with a DEM are implemented here with numpy. Covered: geographic
# lat/lon, Web Mercator, every UTM zone (NAD83, NAD83(HARN), NAD83(2011),
# WGS84) and the three Colorado State Plane zones (all NAD83 realisations,
# metres and US survey feet). All NAD83 variants and WGS84 are treated as the
# same datum (they differ by about 1 m, a quarter of a millimetre on a
# 200 mm tile). If pyproj is importable it is used instead.
# ===========================================================================

_GRS80_A = 6378137.0
_GRS80_F = 1.0 / 298.257222101
_FTUS = 1200.0 / 3937.0

_CO_SPCS = {   # lat_1, lat_2, lat_0, lon_0 (degrees); FE/FN 914401.8289 / 304800.6096 m
    "north": (40.7833333333333, 39.7166666666667, 39.3333333333333, -105.5),
    "central": (39.75, 38.45, 37.8333333333333, -105.5),
    "south": (38.4333333333333, 37.2333333333333, 36.6666666666667, -105.5),
}
_CO_EPSG = {
    26953: ("north", 1.0), 26954: ("central", 1.0), 26955: ("south", 1.0),
    2231: ("north", _FTUS), 2232: ("central", _FTUS), 2233: ("south", _FTUS),
    2772: ("north", 1.0), 2773: ("central", 1.0), 2774: ("south", 1.0),
    2876: ("north", _FTUS), 2877: ("central", _FTUS), 2878: ("south", _FTUS),
    6429: ("north", 1.0), 6427: ("central", 1.0), 6431: ("south", 1.0),
    6430: ("north", _FTUS), 6428: ("central", _FTUS), 6432: ("south", _FTUS),
    3503: ("north", 1.0), 3501: ("central", 1.0), 3505: ("south", 1.0),
    3504: ("north", _FTUS), 3502: ("central", _FTUS), 3506: ("south", _FTUS),
}


def _crs_kind(epsg):
    """Describe a supported EPSG code, or return None."""
    e = int(epsg)
    if e in (4326, 4269, 6318, 4152, 4759):
        return ("geog",)
    if e in (3857, 900913, 102100, 102113):
        return ("merc",)
    if 26901 <= e <= 26923:
        return ("utm", e - 26900, False)
    if 32601 <= e <= 32660:
        return ("utm", e - 32600, False)
    if 32701 <= e <= 32760:
        return ("utm", e - 32700, True)
    if 6330 <= e <= 6348:
        return ("utm", e - 6329, False)
    if 3740 <= e <= 3749:
        return ("utm", e - 3730, False)
    if e in (3750, 3751):
        return ("utm", e - 3746, False)
    if e in _CO_EPSG:
        zone, unit = _CO_EPSG[e]
        return ("lcc", zone, unit)
    return None


def _tm_consts():
    f = _GRS80_F
    n = f / (2 - f)
    A = _GRS80_A / (1 + n) * (1 + n ** 2 / 4 + n ** 4 / 64)
    alpha = (n / 2 - 2 * n ** 2 / 3 + 5 * n ** 3 / 16,
             13 * n ** 2 / 48 - 3 * n ** 3 / 5,
             61 * n ** 3 / 240)
    beta = (n / 2 - 2 * n ** 2 / 3 + 37 * n ** 3 / 96,
            n ** 2 / 48 + n ** 3 / 15,
            17 * n ** 3 / 480)
    delta = (2 * n - 2 * n ** 2 / 3 - 2 * n ** 3,
             7 * n ** 2 / 3 - 8 * n ** 3 / 5,
             56 * n ** 3 / 15)
    return n, A, alpha, beta, delta


def _utm_fwd(lon, lat, zone, south):
    import numpy as np
    n, A, alpha, _b, _d = _tm_consts()
    k0 = 0.9996
    lon0 = math.radians(-183.0 + 6.0 * zone)
    phi = np.radians(lat); lam = np.radians(lon) - lon0
    c = 2 * math.sqrt(n) / (1 + n)
    t = np.sinh(np.arctanh(np.sin(phi)) - c * np.arctanh(c * np.sin(phi)))
    xi_p = np.arctan2(t, np.cos(lam))
    eta_p = np.arctanh(np.sin(lam) / np.sqrt(1 + t * t))
    E = eta_p.copy(); N = xi_p.copy()
    for j, a in enumerate(alpha, start=1):
        E += a * np.cos(2 * j * xi_p) * np.sinh(2 * j * eta_p)
        N += a * np.sin(2 * j * xi_p) * np.cosh(2 * j * eta_p)
    return 500000.0 + k0 * A * E, (10000000.0 if south else 0.0) + k0 * A * N


def _utm_inv(x, y, zone, south):
    import numpy as np
    n, A, _a, beta, delta = _tm_consts()
    k0 = 0.9996
    lon0 = math.radians(-183.0 + 6.0 * zone)
    xi = (y - (10000000.0 if south else 0.0)) / (k0 * A)
    eta = (x - 500000.0) / (k0 * A)
    xi_p = xi.copy(); eta_p = eta.copy()
    for j, b in enumerate(beta, start=1):
        xi_p -= b * np.sin(2 * j * xi) * np.cosh(2 * j * eta)
        eta_p -= b * np.cos(2 * j * xi) * np.sinh(2 * j * eta)
    chi = np.arcsin(np.sin(xi_p) / np.cosh(eta_p))
    phi = chi.copy()
    for j, d in enumerate(delta, start=1):
        phi += d * np.sin(2 * j * chi)
    lam = lon0 + np.arctan2(np.sinh(eta_p), np.cos(xi_p))
    return np.degrees(lam), np.degrees(phi)


def _lcc_consts(zone):
    lat1, lat2, lat0, lon0 = (math.radians(v) for v in _CO_SPCS[zone])
    a = _GRS80_A
    e = math.sqrt(2 * _GRS80_F - _GRS80_F ** 2)
    m = lambda p: math.cos(p) / math.sqrt(1 - (e * math.sin(p)) ** 2)
    t = lambda p: math.tan(math.pi / 4 - p / 2) / ((1 - e * math.sin(p)) / (1 + e * math.sin(p))) ** (e / 2)
    nn = (math.log(m(lat1)) - math.log(m(lat2))) / (math.log(t(lat1)) - math.log(t(lat2)))
    F = m(lat1) / (nn * t(lat1) ** nn)
    rho0 = a * F * t(lat0) ** nn
    return a, e, nn, F, rho0, lon0


def _lcc_fwd(lon, lat, zone):
    import numpy as np
    a, e, nn, F, rho0, lon0 = _lcc_consts(zone)
    phi = np.radians(lat)
    t = np.tan(np.pi / 4 - phi / 2) / ((1 - e * np.sin(phi)) / (1 + e * np.sin(phi))) ** (e / 2)
    rho = a * F * t ** nn
    theta = nn * (np.radians(lon) - lon0)
    return 914401.8289 + rho * np.sin(theta), 304800.6096 + rho0 - rho * np.cos(theta)


def _lcc_inv(x, y, zone):
    import numpy as np
    a, e, nn, F, rho0, lon0 = _lcc_consts(zone)
    dx = x - 914401.8289
    dy = rho0 - (y - 304800.6096)
    rho = np.sign(nn) * np.sqrt(dx * dx + dy * dy)
    t = (rho / (a * F)) ** (1.0 / nn)
    theta = np.arctan2(dx, dy)
    lam = theta / nn + lon0
    phi = np.pi / 2 - 2 * np.arctan(t)
    for _ in range(8):
        phi = np.pi / 2 - 2 * np.arctan(t * ((1 - e * np.sin(phi)) / (1 + e * np.sin(phi))) ** (e / 2))
    return np.degrees(lam), np.degrees(phi)


def _to_lonlat(x, y, epsg):
    import numpy as np
    k = _crs_kind(epsg)
    if k is None:
        raise ValueError(f"EPSG:{epsg} is not supported by the built-in projections")
    if k[0] == "geog":
        return np.asarray(x, float), np.asarray(y, float)
    if k[0] == "merc":
        R = 6378137.0
        return np.degrees(x / R), np.degrees(2 * np.arctan(np.exp(y / R)) - np.pi / 2)
    if k[0] == "utm":
        return _utm_inv(np.asarray(x, float), np.asarray(y, float), k[1], k[2])
    return _lcc_inv(np.asarray(x, float) * k[2], np.asarray(y, float) * k[2], k[1])


def _from_lonlat(lon, lat, epsg):
    import numpy as np
    k = _crs_kind(epsg)
    if k is None:
        raise ValueError(f"EPSG:{epsg} is not supported by the built-in projections")
    if k[0] == "geog":
        return np.asarray(lon, float), np.asarray(lat, float)
    if k[0] == "merc":
        R = 6378137.0
        return R * np.radians(lon), R * np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))
    if k[0] == "utm":
        return _utm_fwd(np.asarray(lon, float), np.asarray(lat, float), k[1], k[2])
    xm, ym = _lcc_fwd(np.asarray(lon, float), np.asarray(lat, float), k[1])
    return xm / k[2], ym / k[2]


def transform_points(x, y, src_epsg, dst_epsg):
    """Transform coordinate arrays between two EPSG codes."""
    import numpy as np
    x = np.asarray(x, float); y = np.asarray(y, float)
    if int(src_epsg) == int(dst_epsg):
        return x, y
    try:
        from pyproj import Transformer
        tr = Transformer.from_crs(int(src_epsg), int(dst_epsg), always_xy=True)
        return tr.transform(x, y)
    except Exception:
        pass
    lon, lat = _to_lonlat(x, y, src_epsg)
    return _from_lonlat(lon, lat, dst_epsg)


def read_geotiff_header(path):
    """Read size, georeferencing and EPSG code from a GeoTIFF (no pixel data).

    Returns dict(width, height, x0, y0, sx, sy, epsg) where (x0, y0) is the
    outer top-left corner of the image and sx, sy are pixel sizes (sy > 0,
    rows run south). Georeferencing comes from GeoTIFF tags or a .tfw/.wld
    world file next to the image. epsg is None if the file doesn't say.
    """
    import struct
    with open(path, "rb") as f:
        bo = f.read(2)
        if bo not in (b"II", b"MM"):
            raise ValueError("not a TIFF file")
        en = "<" if bo == b"II" else ">"
        magic = struct.unpack(en + "H", f.read(2))[0]
        big = magic == 43
        if big:
            f.read(4)
            ifd = struct.unpack(en + "Q", f.read(8))[0]
        else:
            ifd = struct.unpack(en + "I", f.read(4))[0]
        f.seek(ifd)
        n = struct.unpack(en + ("Q" if big else "H"), f.read(8 if big else 2))[0]
        sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8,
                 11: 4, 12: 8, 16: 8, 17: 8, 18: 8}
        fmts = {1: "B", 2: "c", 3: "H", 4: "I", 5: "II", 6: "b", 7: "B", 8: "h",
                9: "i", 10: "ii", 11: "f", 12: "d", 16: "Q", 17: "q", 18: "Q"}
        tags = {}
        entry_len = 20 if big else 12
        raw = f.read(n * entry_len)
        for i in range(n):
            e = raw[i * entry_len:(i + 1) * entry_len]
            if big:
                tag, typ, cnt = struct.unpack(en + "HHQ", e[:12]); val = e[12:20]
            else:
                tag, typ, cnt = struct.unpack(en + "HHI", e[:8]); val = e[8:12]
            if tag not in (256, 257, 33550, 33922, 34264, 34735) or typ not in sizes:
                continue
            nbytes = sizes[typ] * cnt
            if nbytes > len(val):
                off = struct.unpack(en + ("Q" if big else "I"), val)[0]
                pos = f.tell(); f.seek(off); data = f.read(nbytes); f.seek(pos)
            else:
                data = val[:nbytes]
            fmt = fmts[typ]
            per = len(fmt)
            vals = struct.unpack(en + fmt * cnt, data[:sizes[typ] * cnt]) if per == 1 else \
                struct.unpack(en + fmt * cnt, data)
            tags[tag] = vals
    hdr = {"width": tags[256][0], "height": tags[257][0], "epsg": None}
    keys = tags.get(34735)
    raster_type = 1
    if keys and len(keys) >= 4:
        for i in range(keys[3]):
            kid, loc, cnt, val = keys[4 + 4 * i: 8 + 4 * i]
            if loc != 0:
                continue
            if kid == 1025:
                raster_type = val
            elif kid == 3072 and val not in (0, 32767):
                hdr["epsg"] = val
            elif kid == 2048 and val not in (0, 32767) and hdr["epsg"] is None:
                hdr["epsg"] = val
    if 34264 in tags:
        m = tags[34264]
        hdr.update(x0=m[3], y0=m[7], sx=m[0], sy=-m[5])
    elif 33550 in tags and 33922 in tags:
        sx, sy = tags[33550][0], tags[33550][1]
        I, J, _K, X, Y, _Z = tags[33922][:6]
        hdr.update(x0=X - I * sx, y0=Y + J * sy, sx=sx, sy=sy)
        if raster_type == 2:          # PixelIsPoint: tiepoint is a pixel centre
            hdr["x0"] -= sx / 2; hdr["y0"] += sy / 2
    else:
        base = os.path.splitext(path)[0]
        for ext in (".tfw", ".tifw", ".wld", ".TFW"):
            if os.path.exists(base + ext):
                with open(base + ext) as w:
                    A, D, B, E, C, F = (float(v) for v in w.read().split()[:6])
                hdr.update(x0=C - A / 2, y0=F - E / 2, sx=A, sy=-E)
                break
        else:
            raise ValueError("no georeferencing (GeoTIFF tags or world file)")
    return hdr


def write_png_rgb(path, rgb):
    """Write an (H, W, 3) uint8 array as a PNG (no colour management)."""
    import struct, zlib
    import numpy as np
    h, w, _ = rgb.shape
    rows = np.empty((h, 1 + w * 3), dtype=np.uint8)
    rows[:, 0] = 0
    rows[:, 1:] = rgb.reshape(h, w * 3)

    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)))
        f.write(chunk(b"IEND", b""))


_IMAGERY_HEADERS = {}     # path -> (mtime, header)
_IMAGERY_PIXELS = {}      # path -> (mtime, uint8 array H x W x 3), at most 2 kept


def _imagery_index(folder):
    """Headers of every GeoTIFF in a folder (cached by modification time)."""
    out = []
    if not folder or not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith((".tif", ".tiff")) or _is_bgis_artifact(name):
            continue
        p = os.path.join(folder, name)
        mt = os.path.getmtime(p)
        cached = _IMAGERY_HEADERS.get(p)
        if cached and cached[0] == mt:
            out.append((p, cached[1]))
            continue
        try:
            hdr = read_geotiff_header(p)
        except Exception as e:
            print(f"  Imagery: skipping {name}: {e}")
            continue
        _IMAGERY_HEADERS[p] = (mt, hdr)
        out.append((p, hdr))
    return out


def _imagery_pixels(path):
    """RGB pixels of an imagery file as uint8 (rows north to south)."""
    import numpy as np
    mt = os.path.getmtime(path)
    hit = _IMAGERY_PIXELS.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    img = bpy.data.images.load(path, check_existing=False)
    try:
        img.colorspace_settings.name = 'Non-Color'
    except Exception:
        pass
    img.alpha_mode = 'CHANNEL_PACKED'
    w, h = img.size
    ch = img.channels
    buf = np.empty(w * h * ch, dtype=np.float32)
    img.pixels.foreach_get(buf)
    bpy.data.images.remove(img)
    arr = buf.reshape(h, w, ch)[::-1, :, :3]
    if ch == 1 or ch == 2:
        arr = np.repeat(buf.reshape(h, w, ch)[::-1, :, :1], 3, axis=2)
    rgb = np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8)
    del buf, arr
    while len(_IMAGERY_PIXELS) >= 2:
        _IMAGERY_PIXELS.pop(next(iter(_IMAGERY_PIXELS)))
    _IMAGERY_PIXELS[path] = (mt, rgb)
    return rgb


def _dem_crs_epsg(context, props):
    """EPSG of the coordinates the DEM was imported in, or None."""
    s = props.raster_crs.strip().upper().replace("EPSG:", "")
    if s.isdigit():
        return int(s)
    try:
        hdr = read_geotiff_header(bpy.path.abspath(props.dem_file))
        if hdr.get("epsg"):
            return int(hdr["epsg"])
    except Exception:
        pass
    scene = context.scene
    for val in (getattr(getattr(scene, "geoscn", None), "crs", None), scene.get("SRID")):
        if val:
            v = str(val).upper().replace("EPSG:", "")
            if v.isdigit():
                return int(v)
    return None


def _is_bgis_artifact(path):
    """BlenderGIS writes <name>_bgis.tif / _bgis.wld next to a DEM it imports."""
    return os.path.splitext(os.path.basename(path))[0].lower().endswith("_bgis")


def _bgis_files_for(dem_path):
    folder = os.path.dirname(dem_path) or "."
    stem = os.path.splitext(os.path.basename(dem_path))[0].lower() + "_bgis"
    try:
        return {os.path.join(folder, f) for f in os.listdir(folder)
                if os.path.splitext(f)[0].lower() == stem}
    except OSError:
        return set()


def _geoscn_origin(scene):
    try:
        g = scene.geoscn
        if g.crsx or g.crsy:
            return float(g.crsx), float(g.crsy)
    except Exception:
        pass
    try:
        return float(scene["crs x"]), float(scene["crs y"])
    except Exception:
        return 0.0, 0.0



def _same_bounds(obj, before, tol=1e-6):
    """True if obj's bounding box equals `before` (a list of 8 corner tuples)."""
    now = [tuple(c) for c in obj.bound_box]
    return all(abs(a - b) <= tol * max(1.0, abs(a)) for p, q in zip(now, before) for a, b in zip(p, q))


# ===========================================================================
# 3MF bundling (built in since v9.5; replaces the external bundle_tile_stls.py)
# ---------------------------------------------------------------------------
# Each tile's parts are packed into one <tile>.3mf in the tile's folder: one
# object whose parts (3MF components) are the terrain and every overlay, so
# the slicer keeps them aligned and each part can get its own filament. A
# textured terrain (<tile>_terrain.obj) goes in with per-triangle colours from
# its vertex colours or texture (3MF colour group); overlays get a plain
# colour. The object is centred on a 256 mm bed with its bottom at z = 0.
# ===========================================================================

BUNDLE_PART_SUFFIXES = ("terrain", "buildings", "roads", "trails", "runways", "taxiways",
                        "fence", "water", "streams", "road_labels", "label")


def _bundle_pattern():
    import re
    alt = "|".join(re.escape(p) for p in BUNDLE_PART_SUFFIXES)
    return re.compile(rf"^(?P<tile>.+)_(?P<part>(?:{alt})(?:_body\d+)?)\.stl$", re.IGNORECASE)


def _read_stl_corners(path):
    """Read an STL (binary or ASCII) into a float32 array of triangle
    corners, shape (3 * triangles, 3)."""
    import numpy as np
    import struct
    import re
    with open(path, "rb") as f:
        data = f.read()
    v = None
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if len(data) >= 84 + 50 * n and n > 0:
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)),
                                                      ("a", "<u2")]), count=n, offset=84)
            v = np.ascontiguousarray(rec["v"].reshape(-1, 3))
    if v is None:   # ASCII STL
        nums = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)
        if not nums:
            raise ValueError(f"no triangles in {os.path.basename(path)}")
        v = np.array(nums, dtype=np.float32)
    return v


def _read_stl_indexed(path):
    """Read an STL into (vertices float32 Nx3, triangles int Mx3), sharing
    identical vertices so the 3MF isn't three times larger than needed."""
    import numpy as np
    v = _read_stl_corners(path)
    key = v.view(np.dtype((np.void, 12))).ravel()
    _u, first, inv = np.unique(key, return_index=True, return_inverse=True)
    return v[first], inv.reshape(-1, 3).astype(np.int64)


def _read_png_rgb(path):
    """Read an 8-bit RGB PNG written by write_png_rgb() (no row filters).
    Returns (H, W, 3) uint8 or None."""
    import struct, zlib
    import numpy as np
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat = 8, []
    w = h = None
    while pos < len(data):
        ln, = struct.unpack(">I", data[pos:pos + 4]); typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ctype = struct.unpack(">IIBB", body[:10])
            if depth != 8 or ctype != 2:
                return None
        elif typ == b"IDAT":
            idat.append(body)
        pos += 12 + ln
    raw = np.frombuffer(zlib.decompress(b"".join(idat)), dtype=np.uint8).reshape(h, 1 + w * 3)
    if raw[:, 0].any():
        return None            # filtered rows: not one of ours
    return raw[:, 1:].reshape(h, w, 3)


def _read_obj_mesh(path):
    """Vertices, triangles and (if present) vertex colours of an OBJ.
    Faces with more than three corners are fan-split (our exports are
    already triangulated)."""
    import numpy as np
    with open(path, "rb") as f:
        lines = f.read().split(b"\n")
    vl = [l[2:] for l in lines if l.startswith(b"v ")]
    fl = [l[2:].split() for l in lines if l.startswith(b"f ")]
    del lines
    first = vl[0].split() if vl else []
    ncol = len(first)
    V = np.array(b" ".join(vl).split(), dtype=np.float64).reshape(len(vl), ncol)
    del vl
    tris = []
    for corners in fl:
        idx = [int(c.split(b"/")[0]) for c in corners]
        for k in range(1, len(idx) - 1):
            tris.append((idx[0], idx[k], idx[k + 1]))
    T = np.array(tris, dtype=np.int64)
    T = np.where(T < 0, T + len(V), T - 1)
    cols = V[:, 3:6] if ncol >= 6 else None
    return V[:, :3].astype(np.float32), T, cols


def _terrain_triangle_colors(V, T, vcols, png):
    """One sRGB colour per triangle: the average of its vertex colours, or
    the baked texture at its centre (photo on upward faces, the base-colour
    strip elsewhere)."""
    import numpy as np
    if vcols is not None:
        return np.clip(vcols[T].mean(axis=1) * 255.0 + 0.5, 0, 255).astype(np.uint8)
    img = _read_png_rgb(png) if png and os.path.exists(png) else None
    if img is None:
        return None
    H, N = img.shape[:2]
    M = H - IMAGERY_PAD
    P = V[T]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    up = n[:, 2] > 0.01 * np.linalg.norm(n, axis=1)
    c = P.mean(axis=1)
    x0, x1 = V[:, 0].min(), V[:, 0].max(); y0, y1 = V[:, 1].min(), V[:, 1].max()
    cu = np.clip(((c[:, 0] - x0) / (x1 - x0) * N).astype(np.int64), 0, N - 1)
    rv = np.clip(((1 - (c[:, 1] - y0) / (y1 - y0)) * M).astype(np.int64), 0, M - 1)
    out = img[rv, cu].copy()
    out[~up] = img[H - 1, 0]
    return out


BED_CENTER = (128.0, 128.0)   # Bambu X1/P1/A1 bed centre; fits larger beds too


def _write_3mf(path, parts, name="tile"):
    """Write parts as ONE object with several parts (3MF components), so a
    slicer keeps them aligned and each part can get its own filament.

    parts: [(part name, verts, tris), ...] or (part name, verts, tris,
    colors) where colors is an (n_tris, 3) uint8 array (per-triangle sRGB,
    written as a 3MF colour group) or one (r, g, b) tuple for the part.
    The object is placed with its footprint centred on BED_CENTER and its
    bottom at z = 0."""
    import zipfile
    import numpy as np
    content_types = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
                     '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
                     '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
                     '</Types>\n')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            '  <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
            '</Relationships>\n')
    lo = np.min([p[1].min(axis=0) for p in parts], axis=0)
    hi = np.max([p[1].max(axis=0) for p in parts], axis=0)
    tx = BED_CENTER[0] - (lo[0] + hi[0]) / 2.0
    ty = BED_CENTER[1] - (lo[1] + hi[1]) / 2.0
    tz = -lo[2]
    # colour groups: per-triangle palettes (quantised to 6 bits per channel)
    # and one shared group for the single-colour parts
    groups = []            # (group id, list of "#RRGGBB")
    part_props = []        # per part: None | ("tri", gid, tri_index_array) | ("obj", gid, idx)
    flat_cols = []
    next_id = len(parts) + 2
    for part in parts:
        cols = part[3] if len(part) > 3 else None
        if cols is None:
            part_props.append(None)
        elif isinstance(cols, tuple):
            hexc = "#%02X%02X%02X" % tuple(int(c) for c in cols)
            if hexc not in flat_cols:
                flat_cols.append(hexc)
            part_props.append(("obj", None, flat_cols.index(hexc)))
        else:
            q = (np.asarray(cols, dtype=np.uint8) >> 2).astype(np.int64)
            key = (q[:, 0] << 12) | (q[:, 1] << 6) | q[:, 2]
            uk, inv = np.unique(key, return_inverse=True)
            r = ((uk >> 12) & 63) * 4 + 2; g = ((uk >> 6) & 63) * 4 + 2; b = (uk & 63) * 4 + 2
            groups.append((next_id, ["#%02X%02X%02X" % c for c in zip(r, g, b)]))
            part_props.append(("tri", next_id, inv.ravel()))
            next_id += 1
    flat_gid = next_id if flat_cols else None
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        with zf.open("3D/3dmodel.model", "w", force_zip64=True) as f:
            w = lambda s_: f.write(s_.encode("utf-8"))
            w('<?xml version="1.0" encoding="UTF-8"?>\n'
              '<model unit="millimeter" xml:lang="en-US" '
              'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
              'xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02">\n'
              ' <resources>\n')
            for gid, cl in groups:
                w(f'  <m:colorgroup id="{gid}">\n')
                w("".join(f'   <m:color color="{c}"/>\n' for c in cl))
                w('  </m:colorgroup>\n')
            if flat_gid:
                w(f'  <m:colorgroup id="{flat_gid}">\n')
                w("".join(f'   <m:color color="{c}"/>\n' for c in flat_cols))
                w('  </m:colorgroup>\n')
            for oid, (part, pp) in enumerate(zip(parts, part_props), start=1):
                pname, verts, tris = part[0], part[1], part[2]
                attr = ""
                if pp and pp[0] == "tri":
                    attr = f' pid="{pp[1]}" pindex="0"'
                elif pp and pp[0] == "obj":
                    attr = f' pid="{flat_gid}" pindex="{pp[2]}"'
                w(f'  <object id="{oid}" type="model" name="{pname}"{attr}>\n   <mesh>\n    <vertices>\n')
                vl = verts.tolist()
                for i in range(0, len(vl), 100000):
                    w("".join('<vertex x="%.7g" y="%.7g" z="%.7g"/>\n' % tuple(r)
                              for r in vl[i:i + 100000]))
                w('    </vertices>\n    <triangles>\n')
                tl = tris.tolist()
                if pp and pp[0] == "tri":
                    gid, ci = pp[1], pp[2].tolist()
                    for i in range(0, len(tl), 100000):
                        w("".join('<triangle v1="%d" v2="%d" v3="%d" pid="%d" p1="%d"/>\n'
                                  % (r[0], r[1], r[2], gid, c)
                                  for r, c in zip(tl[i:i + 100000], ci[i:i + 100000])))
                else:
                    for i in range(0, len(tl), 100000):
                        w("".join('<triangle v1="%d" v2="%d" v3="%d"/>\n' % tuple(r)
                                  for r in tl[i:i + 100000]))
                w('    </triangles>\n   </mesh>\n  </object>\n')
            aid = len(parts) + 1
            w(f'  <object id="{aid}" type="model" name="{name}">\n   <components>\n')
            for oid in range(1, len(parts) + 1):
                w(f'    <component objectid="{oid}"/>\n')
            w('   </components>\n  </object>\n')
            w(' </resources>\n <build>\n')
            w(f'  <item objectid="{aid}" transform="1 0 0 0 1 0 0 0 1 {tx:.4f} {ty:.4f} {tz:.4f}"/>\n')
            w(' </build>\n</model>\n')
    os.replace(tmp, path)


def bundle_folder(folder, only_tile=None):
    """Bundle every tile found in `folder` (or just `only_tile`).

    Returns a list of written .3mf paths.
    """
    pat = _bundle_pattern()
    groups = {}
    for name in sorted(os.listdir(folder)):
        m = pat.match(name)
        if not m:
            continue
        tile = m.group("tile")
        if only_tile and tile != only_tile:
            continue
        groups.setdefault(tile, []).append((m.group("part").lower(), os.path.join(folder, name)))
    written = []
    for tile, parts in sorted(groups.items()):
        obj_path = os.path.join(folder, f"{tile}_terrain.obj")
        textured = os.path.exists(obj_path)
        if textured:
            parts = [p for p in parts if not p[0].startswith("terrain")]
        parts.sort(key=lambda p: (0 if p[0].startswith("terrain") else 1, p[0]))
        out = os.path.join(folder, f"{tile}.3mf")
        stale = os.path.join(folder, f"{tile}_parts.3mf")
        t0 = time.time()
        loaded = []
        if textured:
            V, T, vc = _read_obj_mesh(obj_path)
            tc = _terrain_triangle_colors(V, T, vc, os.path.join(folder, f"{tile}_terrain.png"))
            loaded.append(("terrain", V, T, tc))
        for part, path in parts:
            v, t = _read_stl_indexed(path)
            col = PREVIEW_COLORS.get(part.split("_body")[0])
            loaded.append((part, v, t, tuple(int(c * 255 + 0.5) for c in col) if col else None))
        if not loaded:
            continue
        _write_3mf(out, loaded, name=tile)
        if os.path.exists(stale):
            os.remove(stale)
        print(f"  3MF: {os.path.basename(out)} ({', '.join(p[0] for p in loaded)}) "
              f"{os.path.getsize(out) / 1e6:.1f} MB in {time.time() - t0:.1f}s"
              + ("  [terrain from the OBJ, with its colours]" if textured else ""))
        written.append(out)
    return written


# ---------------------------------------------------------------------------
# Batch result preview
# ---------------------------------------------------------------------------
IMAGERY_PAD = 16          # rows of base colour under the photo in baked textures
PREVIEW_COLLECTION = "DEM Batch Result"
PREVIEW_COLORS = {
    "terrain": (0.1, 0.3, 0.1), "buildings": (0.7, 0.1, 0.1), "roads": (0.05, 0.05, 0.05),
    "trails": (0.4, 0.25, 0.1), "runways": (0.2, 0.2, 0.2), "taxiways": (0.4, 0.4, 0.4),
    "fence": (0.6, 0.6, 0.65), "water": (0.1, 0.3, 0.8), "streams": (0.1, 0.3, 0.8),
    "road_labels": (1.0, 1.0, 1.0),
    "label": (0.95, 0.95, 0.95),
}


def _previous_outputs(root, stem):
    """Files an earlier run wrote for tile `stem`, in `root` or `root/stem`."""
    import re
    alt = "|".join(re.escape(p) for p in BUNDLE_PART_SUFFIXES)
    st = re.escape(stem)
    pats = [re.compile(rf"^{st}_(?:{alt})(?:_body\d+)?\.(?:stl|obj|mtl|png|glb)$", re.IGNORECASE),
            re.compile(rf"^{st}(?:_parts)?\.3mf$", re.IGNORECASE)]
    found = []
    for folder in (root, os.path.join(root, stem)):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and any(p.match(name) for p in pats):
                found.append(path)
    return sorted(found)


def _tile_output_files(root, stems=None):
    """Find exported parts under `root` (and one level of tile folders).

    Returns {tile: [(part, path), ...]}. A textured terrain (OBJ, else GLB)
    replaces the terrain STL so the preview shows the photo.
    """
    import re
    alt = "|".join(re.escape(p) for p in BUNDLE_PART_SUFFIXES)
    pat = re.compile(rf"^(?P<tile>.+)_(?P<part>{alt})(?P<body>_body\d+)?\.(?P<ext>stl|obj|glb)$",
                     re.IGNORECASE)
    folders = [root] + [os.path.join(root, d) for d in sorted(os.listdir(root))
                        if os.path.isdir(os.path.join(root, d))]
    tiles = {}
    for folder in folders:
        for name in sorted(os.listdir(folder)):
            m = pat.match(name)
            if not m:
                continue
            tile, part, ext = m.group("tile"), m.group("part").lower(), m.group("ext").lower()
            if stems is not None and tile not in stems:
                continue
            tiles.setdefault(tile, {}).setdefault(part, []).append((ext, os.path.join(folder, name)))
    out = {}
    for tile, parts in tiles.items():
        items = []
        for part, files in sorted(parts.items(), key=lambda kv: (kv[0] != "terrain", kv[0])):
            if part == "terrain":
                tex = [f for f in files if f[0] == "obj"] or [f for f in files if f[0] == "glb"]
                if tex:
                    items.append((part, tex[0][1]))
                    continue
            items += [(part, path) for ext, path in files if ext == "stl"]
        if items:
            out[tile] = items
    return out


def _cluster_simplify(V, T, target):
    """Simplify a triangle mesh to roughly `target` triangles by vertex
    clustering on a uniform 3D grid. Cheap in time and memory, unlike
    Blender's Decimate modifier, which needs several GB for a tile with
    millions of triangles. Good enough for a viewport preview; not for
    printing."""
    import numpy as np
    if len(T) <= target:
        return V, T
    lo = V.min(axis=0)
    ext = np.maximum(V.max(axis=0) - lo, 1e-6)
    # About two triangles per grid cell on the top surface
    c = math.sqrt(ext[0] * ext[1] / max(target / 2.0, 1.0))
    for _attempt in range(4):
        q = np.floor((V - lo) / c).astype(np.int64)
        dims = q.max(axis=0) + 1
        key = (q[:, 0] * dims[1] + q[:, 1]) * dims[2] + q[:, 2]
        del q
        _uk, inv = np.unique(key, return_inverse=True)
        del key
        inv = inv.ravel()
        cnt = np.bincount(inv).astype(np.float64)
        P = np.column_stack([np.bincount(inv, weights=V[:, k]) / cnt for k in range(3)])
        T2 = inv[T]
        keep = (T2[:, 0] != T2[:, 1]) & (T2[:, 1] != T2[:, 2]) & (T2[:, 0] != T2[:, 2])
        T2 = T2[keep]
        srt = np.ascontiguousarray(np.sort(T2, axis=1))
        _u, first = np.unique(srt.view(np.dtype((np.void, srt.dtype.itemsize * 3))).ravel(),
                              return_index=True)
        T2 = T2[np.sort(first)]
        if len(T2) <= 1.3 * target:
            break
        c *= math.sqrt(len(T2) / target)
    used = np.unique(T2)
    remap = np.full(len(P), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return P[used].astype(np.float32), remap[T2]


def _mesh_from_arrays(name, V, T):
    """Build a Blender mesh from vertices (N,3) and triangles (M,3)."""
    import numpy as np
    me = bpy.data.meshes.new(name)
    me.vertices.add(len(V))
    me.vertices.foreach_set("co", np.asarray(V, dtype=np.float32).ravel())
    me.loops.add(T.size)
    me.loops.foreach_set("vertex_index", np.asarray(T, dtype=np.int32).ravel())
    me.polygons.add(len(T))
    me.polygons.foreach_set("loop_start", np.arange(0, T.size, 3, dtype=np.int32))
    try:    # read-only (derived from loop_start) in Blender 4.0+
        me.polygons.foreach_set("loop_total", np.full(len(T), 3, dtype=np.int32))
    except (AttributeError, TypeError, RuntimeError):
        pass
    me.update(calc_edges=True)
    return me


def _mesh_arrays_from_object(obj):
    """World-space vertices and triangles of a mesh object.

    Uses Blender's own triangulation (loop triangles), which handles the
    concave n-gons an OBJ can contain, such as a flat bottom wrapped around
    cell openings. A simple fan would bridge the openings."""
    import numpy as np
    me = obj.data
    nv = len(me.vertices)
    co = np.empty(nv * 3, dtype=np.float32); me.vertices.foreach_get("co", co)
    co = co.reshape(nv, 3).astype(np.float64)
    m = np.array(obj.matrix_world)
    co = (co @ m[:3, :3].T + m[:3, 3]).astype(np.float32)
    me.calc_loop_triangles()
    nt = len(me.loop_triangles)
    T = np.empty(nt * 3, dtype=np.int64)
    me.loop_triangles.foreach_get("vertices", T)
    return co, T.reshape(nt, 3)


def _png_size(path):
    import struct
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return w, h


def _preview_imagery_uvs(me, x_bounds, y_bounds, img_w, img_h):
    """Same mapping export_textured_terrain() uses: photo on faces that point
    up, base-colour strip on sides and underside."""
    import numpy as np
    nv, nl, npoly = len(me.vertices), len(me.loops), len(me.polygons)
    co = np.empty(nv * 3); me.vertices.foreach_get("co", co); co = co.reshape(nv, 3)
    vi = np.empty(nl, dtype=np.int64); me.loops.foreach_get("vertex_index", vi)
    nrm = np.empty(npoly * 3); me.polygons.foreach_get("normal", nrm); nrm = nrm.reshape(npoly, 3)
    totals = np.empty(npoly, dtype=np.int64); me.polygons.foreach_get("loop_total", totals)
    top = np.repeat(nrm[:, 2] > 0.01, totals)
    (x0, x1), (y0, y1) = x_bounds, y_bounds
    pad = IMAGERY_PAD
    N, H = img_w, img_h
    M = H - pad
    u = np.clip((co[vi, 0] - x0) / (x1 - x0), 0.5 / N, 1 - 0.5 / N)
    v = np.clip((pad + (co[vi, 1] - y0) / (y1 - y0) * M) / H, (pad + 0.5) / H, 1 - 0.5 / H)
    u[~top] = 0.5
    v[~top] = (pad / 2) / H
    uvl = me.uv_layers.new(name="Imagery")
    uvl.data.foreach_set("uv", np.column_stack([u, v]).ravel().astype(np.float32))


def _preview_material(part):
    name = f"Preview_{part}"
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        col = PREVIEW_COLORS.get(part, (0.5, 0.5, 0.5))
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (*col, 1.0)
        mat.diffuse_color = (*col, 1.0)
    return mat


def _preview_texture_material(png):
    """Material showing a baked terrain texture (for OBJs that carry their
    colours on the vertices, which the viewport's texture mode can't show)."""
    name = "Preview_" + os.path.basename(png)
    mat = bpy.data.materials.get(name)
    if mat is None:
        img = bpy.data.images.load(png, check_existing=True)
        img["dem_batch_preview"] = True
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        tn = nt.nodes.new('ShaderNodeTexImage')
        tn.image = img
        nt.links.new(tn.outputs['Color'], bsdf.inputs['Base Color'])
    return mat


def _import_with_blender(path):
    """Import an OBJ/GLB/STL with Blender's importer; returns the new mesh objects."""
    before = set(bpy.data.objects)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path, forward_axis='Y', up_axis='Z')
    elif ext == ".glb":
        bpy.ops.import_scene.gltf(filepath=path)
    else:
        bpy.ops.wm.stl_import(filepath=path)
    return [o for o in bpy.data.objects if o not in before and o.type == 'MESH']


def clear_batch_preview():
    """Remove a previous batch preview and free its meshes."""
    root = bpy.data.collections.get(PREVIEW_COLLECTION)
    if root is None:
        return
    for coll in list(root.children_recursive) + [root]:
        for obj in list(coll.objects):
            me = obj.data if obj.type == 'MESH' else None
            bpy.data.objects.remove(obj, do_unlink=True)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)
    for coll in list(root.children_recursive):
        bpy.data.collections.remove(coll)
    bpy.data.collections.remove(root)
    for img in list(bpy.data.images):
        if img.users == 0 and img.get("dem_batch_preview"):
            bpy.data.images.remove(img)


def show_batch_preview(context, root, stems=None, detail='PREVIEW', target_tris=200000):
    """Load the exported tiles from `root` side by side in one collection.

    detail='PREVIEW' simplifies each terrain to about `target_tris`
    triangles (roads, labels and other parts load as exported);
    detail='FULL' loads everything at full resolution.
    Tiles keep the positions they were exported at, so they sit next to
    each other the way they do on the board.
    Returns (tiles shown, total triangles).
    """
    import numpy as np
    t0 = time.time()
    clear_batch_preview()
    tiles = _tile_output_files(root, stems)
    if not tiles:
        return 0, 0
    top = bpy.data.collections.new(PREVIEW_COLLECTION)
    context.scene.collection.children.link(top)
    total = 0
    textured_any = False
    for tile, parts in sorted(tiles.items()):
        tcoll = bpy.data.collections.new(tile)
        top.children.link(tcoll)
        for part, path in parts:
            ext = os.path.splitext(path)[1].lower()
            label = f"{tile}_{part}"
            try:
                if ext == ".stl" and (detail == 'FULL' or part != "terrain"):
                    V = _read_stl_corners(path)
                    T = np.arange(len(V), dtype=np.int64).reshape(-1, 3)
                    if detail == 'FULL' or len(T) < 50000:
                        # weld identical corners so shading is smooth
                        key = V.view(np.dtype((np.void, 12))).ravel()
                        _u, first, inv = np.unique(key, return_index=True, return_inverse=True)
                        V, T = V[first], inv.reshape(-1, 3)
                    me = _mesh_from_arrays(label, V, T)
                    mat = _preview_material(part)
                elif ext == ".stl":
                    V = _read_stl_corners(path)
                    T = np.arange(len(V), dtype=np.int64).reshape(-1, 3)
                    V, T = _cluster_simplify(V, T, target_tris)
                    me = _mesh_from_arrays(label, V, T)
                    mat = _preview_material(part)
                else:
                    objs = _import_with_blender(path)
                    if not objs:
                        continue
                    src = objs[0]
                    png = os.path.splitext(path)[0] + ".png"
                    has_tex = any(n.type == 'TEX_IMAGE' and n.image
                                  for m_ in src.data.materials if m_ and m_.node_tree
                                  for n in m_.node_tree.nodes)
                    if ext == ".obj" and not has_tex and os.path.exists(png):
                        mat = _preview_texture_material(png)
                    else:
                        mat = src.data.materials[0] if src.data.materials else _preview_material(part)
                    if ext in (".obj", ".glb") and detail == 'PREVIEW':
                        V, T = _mesh_arrays_from_object(src)
                        xb = (float(V[:, 0].min()), float(V[:, 0].max()))
                        yb = (float(V[:, 1].min()), float(V[:, 1].max()))
                        for o in objs:
                            m_ = o.data
                            bpy.data.objects.remove(o, do_unlink=True)
                            if m_.users == 0:
                                bpy.data.meshes.remove(m_)
                        V, T = _cluster_simplify(V, T, target_tris)
                        me = _mesh_from_arrays(label, V, T)
                        png = os.path.splitext(path)[0] + ".png"
                        size = _png_size(png) if os.path.exists(png) else None
                        if size:
                            _preview_imagery_uvs(me, xb, yb, *size)
                    else:
                        for o in objs:
                            for c in list(o.users_collection):
                                c.objects.unlink(o)
                            tcoll.objects.link(o)
                            o.name = label
                            total += len(o.data.polygons)
                            if ext == ".obj" and not has_tex and os.path.exists(png) \
                                    and not o.data.uv_layers:
                                V_, _T = _mesh_arrays_from_object(o)
                                size = _png_size(png)
                                if size:
                                    _preview_imagery_uvs(o.data, (float(V_[:, 0].min()), float(V_[:, 0].max())),
                                                         (float(V_[:, 1].min()), float(V_[:, 1].max())), *size)
                                    o.data.materials.clear()
                                    o.data.materials.append(mat)
                        if ext in (".obj", ".glb"):
                            textured_any = True
                        continue
                    if ext in (".obj", ".glb"):
                        textured_any = True
                        if mat is not None and mat.node_tree:
                            for n in mat.node_tree.nodes:
                                if n.type == 'TEX_IMAGE' and n.image:
                                    n.image["dem_batch_preview"] = True
                me.materials.append(mat)
                obj = bpy.data.objects.new(label, me)
                tcoll.objects.link(obj)
                total += len(T)
            except Exception as e:
                print(f"  Preview: could not load {os.path.basename(path)}: {e}")
    # Point the 3D views at the result
    screen = getattr(context, "screen", None)
    if screen:
        for area in screen.areas:
            if area.type != 'VIEW_3D':
                continue
            shading = area.spaces.active.shading
            if textured_any and shading.type == 'SOLID' and shading.color_type == 'MATERIAL':
                shading.color_type = 'TEXTURE'
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None:
                continue
            try:
                for o in context.view_layer.objects:
                    o.select_set(False)
                with context.temp_override(area=area, region=region):
                    bpy.ops.view3d.view_all(center=False)
            except Exception:
                pass
    print(f"  Batch preview: {len(tiles)} tile(s), {total:,} triangles "
          f"({'full detail' if detail == 'FULL' else 'simplified terrain'}) "
          f"in {time.time() - t0:.1f}s")
    return len(tiles), total


# ---------------------------------------------------------------------------
# Shapefile attributes (BlenderGIS imports the geometry but drops the fields)
# ---------------------------------------------------------------------------
_REPROJ_LIBS = None


def _bgis_can_reproject():
    """BlenderGIS reads a shapefile's .prj only with GDAL installed; without
    it the import tries to reproject from an unknown CRS and fails."""
    global _REPROJ_LIBS
    if _REPROJ_LIBS is None:
        try:
            __import__("osgeo")
            _REPROJ_LIBS = True
        except Exception:
            _REPROJ_LIBS = False
    return _REPROJ_LIBS


def _import_shapefile(filepath):
    """bpy.ops.importgis.shapefile, without the reprojection BlenderGIS can't
    do here. Without GDAL/pyproj it can't read the .prj and fails with a
    traceback; the shapes are then imported as being in the scene's CRS,
    which is right when they share the DEM's CRS (the QGIS plugin's always
    do)."""
    if _bgis_can_reproject():
        return bpy.ops.importgis.shapefile(filepath=filepath)
    crs = ""
    try:
        crs = bpy.context.scene.get("SRID", "") or ""     # BlenderGIS keeps the scene CRS here
    except Exception:
        pass
    if crs:
        return bpy.ops.importgis.shapefile(filepath=filepath, shpCRS=crs)
    return bpy.ops.importgis.shapefile(filepath=filepath)


def _read_shp_meta(path):
    """Per record of a .shp: (bbox, part point counts). Null shapes give
    (None, [])."""
    import struct
    out = []
    with open(path, "rb") as f:
        f.seek(100)
        while True:
            head = f.read(8)
            if len(head) < 8:
                break
            _num, clen = struct.unpack(">ii", head)
            content = f.read(clen * 2)
            stype = struct.unpack("<i", content[:4])[0]
            if stype == 0 or len(content) < 44:
                out.append((None, []))
                continue
            bbox = struct.unpack("<4d", content[4:36])
            nparts, npts = struct.unpack("<2i", content[36:44])
            parts = list(struct.unpack(f"<{nparts}i", content[44:44 + 4 * nparts]))
            ends = parts[1:] + [npts]
            out.append((bbox, [e - s_ for s_, e in zip(parts, ends)]))
    return out


def _read_dbf(path):
    """Records of a dBase (.dbf) file as dicts of stripped strings, with
    lower-case field names."""
    import struct
    enc = "utf-8"
    cpg = os.path.splitext(path)[0] + ".cpg"
    if os.path.exists(cpg):
        try:
            enc = open(cpg).read().strip() or enc
        except OSError:
            pass
    with open(path, "rb") as f:
        head = f.read(32)
        nrec, hlen, rlen = struct.unpack("<IHH", head[4:12])
        fields = []
        while True:
            d = f.read(32)
            if not d or d[0] == 0x0D:
                break
            name = d[:11].split(b"\x00")[0].decode("ascii", "replace").strip().lower()
            fields.append((name, d[16]))
        f.seek(hlen)
        recs = []
        for _ in range(nrec):
            r = f.read(rlen)
            if len(r) < rlen:
                break
            pos, rec = 1, {}
            for name, ln in fields:
                try:
                    rec[name] = r[pos:pos + ln].decode(enc, "replace").strip()
                except LookupError:
                    rec[name] = r[pos:pos + ln].decode("utf-8", "replace").strip()
                pos += ln
            recs.append(rec)
    return recs


def _attr_number(rec, names):
    """First positive number among the named fields ("12", "12.5 m", "3;4")."""
    import re
    for n in names:
        v = rec.get(n, "")
        m = re.match(r"\s*([0-9]+(?:[.,][0-9]+)?)", v or "")
        if m:
            x = float(m.group(1).replace(",", "."))
            if x > 0:
                return x
    return None


def _write_shp_subset(src, dst, keep):
    """Copy the records numbered in `keep` from shapefile `src` to `dst`
    (.shp, .shx, .dbf, plus .prj/.cpg), byte for byte."""
    import struct, shutil
    keep = sorted(set(keep))
    with open(src, "rb") as f:
        head = bytearray(f.read(100))
        recs = []
        while True:
            h = f.read(8)
            if len(h) < 8:
                break
            _n, clen = struct.unpack(">ii", h)
            recs.append(f.read(clen * 2))
    sel = [recs[i] for i in keep if i < len(recs)]
    # bounding box of the kept shapes
    xs0, ys0, xs1, ys1 = [], [], [], []
    for c in sel:
        if len(c) >= 36 and struct.unpack("<i", c[:4])[0] != 0:
            b = struct.unpack("<4d", c[4:36])
            xs0.append(b[0]); ys0.append(b[1]); xs1.append(b[2]); ys1.append(b[3])
    bbox = (min(xs0), min(ys0), max(xs1), max(ys1)) if xs0 else (0.0, 0.0, 0.0, 0.0)
    base = os.path.splitext(dst)[0]
    shp_len = 100 + sum(8 + len(c) for c in sel)
    head[24:28] = struct.pack(">i", shp_len // 2)
    head[36:68] = struct.pack("<4d", *bbox)
    shx_head = bytearray(head)
    shx_head[24:28] = struct.pack(">i", (100 + 8 * len(sel)) // 2)
    with open(base + ".shp", "wb") as f, open(base + ".shx", "wb") as x:
        f.write(head); x.write(shx_head)
        off = 100
        for i, c in enumerate(sel):
            f.write(struct.pack(">ii", i + 1, len(c) // 2)); f.write(c)
            x.write(struct.pack(">ii", off // 2, len(c) // 2))
            off += 8 + len(c)
    sbase = os.path.splitext(src)[0]
    with open(sbase + ".dbf", "rb") as f:
        dh = bytearray(f.read(32))
        nrec, hlen, rlen = struct.unpack("<IHH", dh[4:12])
        f.seek(0)
        header = bytearray(f.read(hlen))
        rows = [f.read(rlen) for _ in range(nrec)]
    header[4:8] = struct.pack("<I", len([i for i in keep if i < len(rows)]))
    with open(base + ".dbf", "wb") as f:
        f.write(header)
        for i in keep:
            if i < len(rows):
                f.write(rows[i])
        f.write(b"\x1a")
    for ext in (".prj", ".cpg"):
        if os.path.exists(sbase + ext):
            shutil.copy(sbase + ext, base + ext)


ROAD_CLASSES_MAJOR = {"motorway", "trunk", "primary", "motorway_link", "trunk_link", "primary_link"}
ROAD_CLASSES_MEDIUM = {"secondary", "tertiary", "secondary_link", "tertiary_link"}
TRAIL_CLASSES_WIDE = {"track"}
STREAM_CLASSES_WIDE = {"river", "canal"}


class _Override:
    """The settings with a few values replaced."""

    def __init__(self, props, **values):
        object.__setattr__(self, "_p", props)
        object.__setattr__(self, "_v", values)

    def __getattr__(self, name):
        v = object.__getattribute__(self, "_v")
        if name in v:
            return v[name]
        return getattr(object.__getattribute__(self, "_p"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_p"), name, value)


def _attr_signed(rec, name):
    """A field as a number (negative allowed), or None when empty/NULL."""
    import re
    m = re.match(r"\s*(-?[0-9]+(?:[.,][0-9]+)?)\s*$", (rec or {}).get(name, "") or "")
    return float(m.group(1).replace(",", ".")) if m else None


BUILDING_HEIGHT_FIELDS = ("height", "building_h", "bldg_heigh", "bldg_height", "hgt", "h_m")
BUILDING_LEVEL_FIELDS = ("levels", "building_l", "building:levels", "b_levels", "floors",
                         "stories", "storeys", "num_floors")
FLOWING_WATER_TAGS = {"river", "stream", "canal", "ditch", "drain", "riverbank", "rapids",
                      "tidal_channel", "brook", "wadi", "fish_pass", "oxbow"}


# ---------------------------------------------------------------------------
# Settings from the QGIS "Terrain Tile Prep" plugin
# ---------------------------------------------------------------------------
QGIS_OSM_LAYERS = (            # plugin layer name -> (enable property, path property)
    ("roads", "add_roads", "road_shapefile"),
    ("trails", "add_trails", "trail_shapefile"),
    ("streams", "add_streams", "stream_shapefile"),
    ("water", "add_water", "water_shapefile"),
    ("buildings", "add_buildings", "building_shapefile"),
    ("runways", "add_runways", "runway_shapefile"),
    ("taxiways", "add_taxiways", "taxiway_shapefile"),
)


def _shp_feature_count(path):
    """Number of records in a shapefile, from its .shx index (0 if unknown)."""
    shx = os.path.splitext(path)[0] + ".shx"
    try:
        return max((os.path.getsize(shx) - 100) // 8, 0)
    except OSError:
        return 0


def _read_qgis_readme(path):
    """'Label ....... value' lines from README_BLENDER.txt as a dict."""
    import re
    out = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"^(\S.*?)\s\.{3,}\s(.*)$", line.rstrip())
            if m:
                out[m.group(1).strip().lower()] = m.group(2).strip()
    return out


def apply_qgis_project(props, path):
    """Fill in the add-on settings from a Terrain Tile Prep project.

    `path` may be the plugin's project.json or README_BLENDER.txt (the JSON
    next to it is used when present). Paths are taken relative to the
    project folder, so a moved or copied project still works. Returns a
    list of (setting, value) pairs that were set.
    """
    folder = os.path.dirname(os.path.abspath(path))
    data, readme = None, {}
    if path.lower().endswith(".json"):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        readme = _read_qgis_readme(path)
        pj = os.path.join(folder, "project.json")
        if os.path.exists(pj):
            with open(pj, encoding="utf-8") as f:
                data = json.load(f)
    data = data or {}
    settings = data.get("settings", {})
    changes = []

    def setp(name, value):
        if hasattr(props, name):
            try:
                setattr(props, name, value)
                changes.append((name, value))
            except (TypeError, ValueError) as e:
                print(f"  Could not set {name}: {e}")

    def find(sub, name, readme_key=None, json_path=None):
        """A file or folder of the project: next to the settings file first,
        then the absolute path the plugin wrote."""
        cand = [os.path.join(folder, sub, name) if name else os.path.join(folder, sub)]
        if json_path:
            cand.append(json_path)
        if readme_key and readme.get(readme_key):
            cand.append(readme[readme_key])
        for c in cand:
            if c and os.path.exists(c):
                return c
        return None

    # DEM tiles for the batch
    tiles = data.get("tiles") or []
    dem_dir = find("dem_tiles", None, "batch input folder",
                   os.path.dirname(tiles[0]["file"]) if tiles and tiles[0].get("file") else None)
    if dem_dir:
        setp("batch_folder", dem_dir)
        setp("batch_recursive", False)
    # Print size
    width = settings.get("print_width_mm") or (data.get("print", {}).get("print_tile_mm") or [None])[0]
    if not width and readme.get("output width (mm)"):
        try:
            width = float(readme["output width (mm)"])
        except ValueError:
            width = None
    if width:
        setp("output_width", float(width))
    # One shared cut so the tile tops line up
    setp("auto_cut_elevation", True)
    setp("batch_shared_cut", True)
    # Imagery
    img_dir = find("imagery", None, "imagery folder")
    img_on = settings.get("img_enabled", img_dir is not None)
    has_imgs = bool(img_dir) and any(n.lower().endswith((".tif", ".tiff"))
                                     for n in os.listdir(img_dir))
    if img_on and has_imgs:
        setp("imagery_enabled", True)
        setp("imagery_folder", img_dir)
        setp("imagery_crs", "")
        px = settings.get("img_px")
        if not px and readme.get("texture size (px)"):
            try:
                px = int(readme["texture size (px)"])
            except ValueError:
                px = None
        if px:
            setp("imagery_resolution", int(px))
    else:
        setp("imagery_enabled", False)
    # OpenStreetMap layers: turn on each one the project has features for
    osm_paths = data.get("osm_layers", {})
    readme_keys = {"roads": "road shapefile", "trails": "trail shapefile",
                   "water": "water shapefile", "buildings": "building shapefile",
                   "streams": "stream shapefile"}
    osm_rel = data.get("osm_layers_rel", {})
    for layer, flag, prop in QGIS_OSM_LAYERS:
        shp = find("osm", layer + ".shp", readme_keys.get(layer), osm_paths.get(layer))
        if not shp and osm_rel.get(layer) and os.path.exists(os.path.join(folder, osm_rel[layer])):
            shp = os.path.join(folder, osm_rel[layer])
        if shp and _shp_feature_count(shp) > 0:
            setp(prop, shp)
            setp(flag, True)
            if layer == "buildings":
                setp("building_source", 'SHAPEFILE')
        elif hasattr(props, flag) and getattr(props, flag):
            setp(flag, False)
    if any(n == "add_roads" and v for n, v in changes):
        setp("add_road_labels", True)
    # Boundary (only filled in; clipping stays as it was)
    bnd = find("grid", "boundary.shp")
    if bnd:
        setp("boundary_shapefile", bnd)
    # Outputs go in the project's print/ folder, not among the DEM tiles
    out_dir = os.path.join(folder, data.get("output_dir") or "print")
    try:
        os.makedirs(out_dir, exist_ok=True)
        setp("output_path", out_dir + os.sep)
    except OSError as e:
        print(f"  Could not create {out_dir}: {e}")
    return changes


_TRACKED_ID_TYPES = ("meshes", "curves", "materials", "images", "textures")


def _snapshot_ids():
    return {k: {i.as_pointer() for i in getattr(bpy.data, k)} for k in _TRACKED_ID_TYPES}


def _free_new_orphans(snapshot):
    """Remove data blocks created since `snapshot` that nothing uses any more.

    Deleting an object leaves its mesh behind in memory until the file is
    saved and reopened, so without this a batch holds on to every tile it
    has processed.
    """
    freed = 0
    for _pass in range(3):
        for k in _TRACKED_ID_TYPES:
            coll = getattr(bpy.data, k)
            for idb in list(coll):
                if idb.users == 0 and idb.as_pointer() not in snapshot[k]:
                    coll.remove(idb)
                    freed += 1
    return freed


# ===========================================================================
# Lengths with selectable units (v9.7)
# ---------------------------------------------------------------------------
# Every real-world size (road width, building height, ...) has a unit menu:
# meters, feet, or millimeters on the finished print. Switching the unit
# converts the number. Processing reads them through _LengthsInMeters, so the
# rest of the code keeps working in meters.
# Values live in "<name>_len"; the old "<name>" properties (always meters)
# are kept only so older .blend files still load.
# ===========================================================================

LENGTH_UNIT_ITEMS = [
    ('M', "m", "Meters, real-world size"),
    ('FT', "ft", "Feet, real-world size"),
    ('MM', "mm print", "Millimeters on the finished print"),
]
_UNIT_TO_M = {'M': 1.0, 'FT': 0.3048}

# name: (label, default value, default unit, description)
LENGTH_SPECS = {
    "extrude_depth": ("Base Thickness", 7000.0, 'M',
                      "How far the terrain is extruded down before the flat cut; only needs to "
                      "exceed the relief"),
    "building_height": ("Building Height", 12.0, 'M',
                        "Height of buildings whose shapefile gives no height or levels"),
    "building_depth": ("Building Depth", 1.5, 'MM', "How far buildings extend below the terrain surface"),
    "building_level_height": ("Height per Level", 3.0, 'M',
                              "Storey height for buildings that have a levels count but no height"),
    "road_width": ("Road Width", 1.2, 'MM', "Width of roads"),
    "road_height": ("Road Height", 0.6, 'MM', "How far roads stand above the terrain"),
    "road_depth": ("Road Depth", 1.5, 'MM', "How far roads extend below the terrain surface"),
    "road_label_size": ("Label Size", 3.0, 'MM', "Size of road name text"),
    "road_label_height": ("Label Height", 0.4, 'MM', "How far road names stand above the road"),
    "road_label_min_length": ("Min Road Length", 100.0, 'M', "Shorter roads get no name label"),
    "trail_width": ("Trail Width", 0.8, 'MM', "Width of trails"),
    "trail_height": ("Trail Height", 0.4, 'MM', "How far trails stand above the terrain"),
    "trail_depth": ("Trail Depth", 1.5, 'MM', "How far trails extend below the terrain surface"),
    "stream_width": ("Stream Width", 0.6, 'MM', "Width of streams and rivers drawn as lines"),
    "stream_height": ("Stream Height", 0.4, 'MM', "How far streams stand above the terrain"),
    "stream_depth": ("Stream Depth", 1.5, 'MM', "How far streams extend below the terrain surface"),
    "runway_width": ("Runway Width", 45.0, 'M', "Width of runways"),
    "runway_height": ("Runway Height", 0.4, 'MM', "How far runways stand above the terrain"),
    "runway_depth": ("Runway Depth", 1.5, 'MM', "How far runways extend below the terrain surface"),
    "taxiway_width": ("Taxiway Width", 23.0, 'M', "Width of taxiways"),
    "taxiway_height": ("Taxiway Height", 0.4, 'MM', "How far taxiways stand above the terrain"),
    "taxiway_depth": ("Taxiway Depth", 1.5, 'MM', "How far taxiways extend below the terrain surface"),
    "fence_width": ("Fence Width", 0.8, 'MM', "Width of the boundary fence"),
    "fence_height": ("Fence Height", 1.5, 'MM', "How far the fence stands above the terrain"),
    "fence_depth": ("Fence Depth", 1.5, 'MM', "How far the fence extends below the terrain surface"),
    "water_height": ("Water Height", 0.4, 'MM', "How far water surfaces stand above the terrain"),
    "water_depth": ("Water Depth", 1.5, 'MM', "How far water bodies extend below the terrain surface"),
    "hybrid_overlap_distance": ("Overlap Distance", 15.0, 'M',
                                "Overlap used when combining building sources"),
}


def _crs_unit_m(epsg):
    """Meters per CRS unit for the coordinate systems this add-on knows."""
    k = _crs_kind(epsg) if epsg else None
    if k is None:
        return None
    if k[0] == "lcc":
        return k[2]
    if k[0] == "geog":
        return None
    return 1.0


def _estimate_m_per_mm(props):
    """Ground meters per millimeter of print, from the DEM file's header (used
    only to convert numbers in the panel when switching to or from mm)."""
    path = bpy.path.abspath(props.dem_file) if props.dem_file else ""
    if not (path and os.path.isfile(path)):
        folder = bpy.path.abspath(props.batch_folder) if props.batch_folder else ""
        if folder and os.path.isdir(folder):
            tifs = [f for f in sorted(os.listdir(folder)) if f.lower().endswith((".tif", ".tiff"))]
            path = os.path.join(folder, tifs[0]) if tifs else ""
    if not (path and os.path.isfile(path)):
        return None
    try:
        hdr = read_geotiff_header(path)
    except Exception:
        return None
    epsg = None
    s = props.raster_crs.strip().upper().replace("EPSG:", "")
    if s.isdigit():
        epsg = int(s)
    elif hdr.get("epsg"):
        epsg = hdr["epsg"]
    unit = _crs_unit_m(epsg)
    if unit is None:
        return None
    return hdr["width"] * hdr["sx"] * unit / props.output_width


def _make_unit_update(name):
    def update(self, context):
        old = getattr(self, name + "_unit_prev") or 'M'
        new = getattr(self, name + "_unit")
        if old == new:
            return
        v = getattr(self, name + "_len")
        mpm = _estimate_m_per_mm(self) if 'MM' in (old, new) else None
        if 'MM' in (old, new) and not mpm:
            print(f"  {name}: can't convert to/from print mm until a DEM file (or batch folder) "
                  f"is set; the number was left as is")
            setattr(self, name + "_unit_prev", new)
            return
        meters = v * mpm if old == 'MM' else v * _UNIT_TO_M[old]
        setattr(self, name + "_len", meters / mpm if new == 'MM' else meters / _UNIT_TO_M[new])
        setattr(self, name + "_unit_prev", new)
    return update


def _add_length_properties(cls):
    for name, (label, default, unit, desc) in LENGTH_SPECS.items():
        cls.__annotations__[name + "_len"] = FloatProperty(
            name=label, description=desc, default=default, min=0.0, precision=2)
        cls.__annotations__[name + "_unit"] = EnumProperty(
            name="Unit", description="Unit for " + label.lower(), items=LENGTH_UNIT_ITEMS,
            default=unit, update=_make_unit_update(name))
        cls.__annotations__[name + "_unit_prev"] = StringProperty(default=unit, options={'HIDDEN'})


class _LengthsInMeters:
    """Read-through view of the settings that returns every length in
    LENGTH_SPECS in meters, whatever unit it is set in. Everything else (and
    every assignment) passes straight through to the real settings."""

    def __init__(self, props, m_per_mm, overrides=None):
        object.__setattr__(self, "_p", props)
        object.__setattr__(self, "_mpm", m_per_mm)
        object.__setattr__(self, "_ov", dict(overrides or {}))

    def __getattr__(self, name):
        p = object.__getattribute__(self, "_p")
        ov = object.__getattribute__(self, "_ov")
        if name in ov:
            return ov[name]
        if name in LENGTH_SPECS:
            v = getattr(p, name + "_len")
            u = getattr(p, name + "_unit")
            return v * object.__getattribute__(self, "_mpm") if u == 'MM' else v * _UNIT_TO_M[u]
        return getattr(p, name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_p"), name, value)


def _draw_length(layout, props, name):
    row = layout.row(align=True)
    row.prop(props, name + "_len")
    row.prop(props, name + "_unit", text="")



class DEMPrintProperties(PropertyGroup):
    """Properties for DEM processing"""
    
    dem_file: StringProperty(
        name="DEM File",
        description="Select your DEM file",
        default="",
        subtype='FILE_PATH'
    )
    
    raster_crs: StringProperty(
        name="Raster CRS",
        description="EPSG code for the DEM (e.g. EPSG:4326, EPSG:4414). Leave blank to auto-detect",
        default=""
    )
    
    output_width: FloatProperty(
        name="Output Width (mm)",
        description="Width of 3D print",
        default=200.0,
        min=10.0,
        max=1000.0
    )
    
    maintain_aspect: BoolProperty(
        name="Maintain Aspect Ratio",
        description="Keep terrain proportions",
        default=True
    )
    
    subdivision_levels: IntProperty(
        name="Subdivision Levels",
        description="Detail level - with 256GB RAM you can go HIGH!",
        default=11,
        min=1,
        max=15
    )
    
    extrude_depth: FloatProperty(
        name="Base Thickness (m)",
        description="Thickness of solid base (for mountains use 5000-10000m)",
        default=7000.0,
        min=100.0,
        max=20000.0
    )
    
    auto_cut_elevation: BoolProperty(
        name="Auto Calculate Cut",
        description="Cut the flat bottom a set distance below the lowest terrain point "
                    "(across the whole batch when Shared Batch Cut is on)",
        default=True
    )
    
    base_below_lowest: FloatProperty(
        name="Base Below Lowest Point (mm)",
        description="With Auto Calculate Cut: how far below the lowest terrain point the "
                    "flat bottom sits, at final print size. 12 mm leaves room for the full "
                    "10 mm mounting holes under the lowest terrain",
        default=12.0,
        min=0.5,
        max=50.0
    )
    
    batch_shared_cut: BoolProperty(
        name="Shared Batch Cut",
        description="Batch only: scan every tile first and cut all of them at one elevation "
                    "below the lowest point of any tile, so tile tops line up on a flat board",
        default=True
    )
    
    batch_scan_levels: IntProperty(
        name="Scan Detail",
        description="Subdivision level used when scanning tiles for the shared cut "
                    "(9 = 512 x 512 samples per tile)",
        default=9,
        min=6,
        max=11
    )
    
    cut_elevation: FloatProperty(
        name="Manual Cut Elevation",
        description="Absolute Z value (in DEM native units) to cut the flat bottom at. "
                    "This is an absolute elevation, NOT a thickness. "
                    "For ftUS DEMs, enter in feet; for metric DEMs, enter in meters. "
                    "Only used when Auto Calculate Cut is off.",
        default=0.0
    )
    
    text_depth: FloatProperty(
        name="Text Depth (mm)",
        description="Deboss depth at final print scale (1mm recommended)",
        default=1.0,
        min=0.1,
        max=5.0
    )
    
    add_north_arrow: BoolProperty(
        name="Add North Arrow",
        description="Add debossed 'N' with arrow pointing north on bottom",
        default=True
    )
    
    deboss_filename: BoolProperty(
        name="Deboss Filename",
        description="(Replaced by Label in v9.3; kept so older .blend files load)",
        default=False
    )
    
    label_mode: EnumProperty(
        name="Label",
        description="How to mark each tile with the numbers from its filename",
        items=[
            ('SIDE', "Inlay on Side", "Separate-color part set flush into the south face "
                     "(the trunk face with a trunk base). Exported as _label.stl"),
            ('BOTTOM', "Deboss Bottom", "Cut the full filename into the bottom (pre-9.3 behavior)"),
            ('NONE', "None", "No label"),
        ],
        default='SIDE'
    )
    
    compass_letters: BoolProperty(
        name="Compass Letters on Walls",
        description="Inlay N, E, S and W in the trunk faces (same color as the filename "
                    "label) wherever the face is tall enough",
        default=True
    )
    
    label_height: FloatProperty(
        name="Label Height (mm)",
        description="Height of the digits; reduced automatically to fit the face",
        default=6.0,
        min=2.5,
        max=20.0
    )
    
    label_depth: FloatProperty(
        name="Label Depth (mm)",
        description="How deep the label part sits into the face",
        default=0.6,
        min=0.2,
        max=2.0
    )
    
    # Water body shapefile support
    add_water: BoolProperty(
        name="Add Water Bodies",
        description="Import water features from shapefile and project onto terrain",
        default=False
    )
    
    water_shapefile: StringProperty(
        name="Water Shapefile",
        description="Path to shapefile containing water body polygons (lakes, rivers, etc.)",
        default="",
        subtype='FILE_PATH'
    )
    
    water_height: FloatProperty(
        name="Water Height (m)",
        description="Height of water features above terrain surface",
        default=3.0,
        min=0.1,
        max=50.0
    )
    
    water_depth: FloatProperty(
        name="Water Depth (m)",
        description="How far water features extend below terrain surface",
        default=10.0,
        min=1.0,
        max=50.0
    )
    
    # Bowtie alignment cutouts (triangular prisms)
    add_alignment_cutouts: BoolProperty(
        name="Add Alignment Cutouts",
        description="Add triangular bowtie cutouts on bottom edges for tile alignment",
        default=False
    )
    
    cutout_size: FloatProperty(
        name="Cutout Size (mm)",
        description="Size of the triangular cutout (width of triangle base)",
        default=5.0,
        min=1.0,
        max=20.0
    )
    
    cutout_depth: FloatProperty(
        name="Cutout Depth (mm)",
        description="How deep the cutout extends into the model from the bottom",
        default=3.0,
        min=0.5,
        max=10.0
    )
    
    cutout_inset: FloatProperty(
        name="Cutout Position (%)",
        description="Position of cutout along edge as percentage from corner (25 = quarter way)",
        default=25.0,
        min=5.0,
        max=45.0
    )
    
    cutout_edge_inset: FloatProperty(
        name="Edge Inset (%)",
        description="Triangle position relative to edge (100=apex at edge, 0=apex outside tile)",
        default=50.0,
        min=0.0,
        max=100.0
    )
    
    # Mounting holes for back-mounting tiles
    add_mounting_holes: BoolProperty(
        name="Add Mounting Holes",
        description="Add cylindrical holes near corners for mounting tiles from the back",
        default=False
    )
    
    mounting_hole_diameter: FloatProperty(
        name="Hole Diameter (mm)",
        description="Diameter of mounting holes (for screws or pins)",
        default=3.0,
        min=1.0,
        max=10.0
    )
    
    mounting_hole_inset: FloatProperty(
        name="Corner Inset (%)",
        description="Position of holes as percentage from corner (10 = 10% in from corner)",
        default=10.0,
        min=5.0,
        max=25.0
    )
    
    mounting_hole_depth: FloatProperty(
        name="Hole Depth (mm)",
        description="Screw hole depth from the bottom. Each hole is made shallower if needed "
                    "to leave at least 2 mm of material under the terrain surface above it",
        default=10.0,
        min=1.0,
        max=50.0
    )
    
    # Satellite imagery texture (v9.4)
    imagery_enabled: BoolProperty(
        name="Satellite Texture",
        description="Drape orthophoto imagery over the terrain's top surface and export a "
                    "textured OBJ/GLB for full-color slicers (FullSpectrum, ColorStack, Bambu "
                    "mixed filaments). Other parts stay separate STLs",
        default=False
    )
    
    imagery_folder: StringProperty(
        name="Imagery Folder",
        description="Folder of georeferenced GeoTIFFs (e.g. NAIP or county orthophotos). Tiles "
                    "may straddle several images; any coordinate system the add-on knows is fine",
        subtype='DIR_PATH',
        default=""
    )
    
    imagery_crs: StringProperty(
        name="Imagery CRS",
        description="Only if the GeoTIFFs don't carry their coordinate system, e.g. EPSG:26913",
        default=""
    )
    
    imagery_resolution: IntProperty(
        name="Texture Size (px)",
        description="Texture width in pixels. 4096 on a 200 mm tile is about 0.05 mm per "
                    "pixel, well below what a 0.4 mm nozzle can show",
        default=4096,
        min=512,
        max=16384
    )
    
    imagery_base_color: FloatVectorProperty(
        name="Side Color",
        description="Single color for the sides, underside and anything the imagery doesn't "
                    "cover",
        subtype='COLOR',
        size=3,
        min=0.0,
        max=1.0,
        default=(0.45, 0.40, 0.33)
    )
    
    imagery_keep_stl: BoolProperty(
        name="Keep Terrain STL",
        description="Also keep the plain terrain STL when a textured terrain is written. Off "
                    "saves one large file per tile; the textured OBJ/GLB replaces it",
        default=False
    )
    
    imagery_format: EnumProperty(
        name="Textured Format",
        description="File type for the textured terrain",
        items=[
            ('VCOL', "OBJ, Colors in File", "One OBJ with the photo's colours stored on its "
                     "vertices (no MTL or texture needed; for slicers that ignore materials). "
                     "Detail follows the mesh density"),
            ('OBJ', "OBJ + Texture", "OBJ + MTL + PNG texture"),
            ('GLB', "GLB", "Single binary glTF file with the texture inside"),
            ('BOTH', "OBJ + Texture and GLB", "Write the textured OBJ and a GLB"),
        ],
        default='VCOL'
    )
    
    # Tapered "trunk" base (v9.2)
    use_trunk_base: BoolProperty(
        name="Tapered Trunk Base",
        description="Undercut the tile sides. Keeps a short vertical wall at the top edge, "
                    "then slopes the underside inward to a narrower base (the trunk) that "
                    "encloses the mounting holes. Stops tall side walls from bowing and "
                    "keeps neighboring tiles from touching below the top band",
        default=True
    )
    
    trunk_edge_wall: FloatProperty(
        name="Edge Wall (mm)",
        description="Height of the vertical wall just below the terrain surface at each "
                    "tile edge, before the underside starts sloping inward",
        default=2.5,
        min=0.8,
        max=10.0
    )
    
    trunk_overhang_angle: FloatProperty(
        name="Overhang Angle (deg)",
        description="Slope of the underside, measured from vertical. 45 prints without "
                    "supports on most printers. Where two sides meet at a corner the "
                    "valley comes out about 10 degrees flatter",
        default=45.0,
        min=20.0,
        max=60.0
    )
    
    trunk_taper_angle: FloatProperty(
        name="Trunk Taper (deg)",
        description="The trunk walls lean outward by this angle going up, until they meet "
                    "the sloped underside. 0 = vertical walls",
        default=10.0,
        min=0.0,
        max=30.0
    )
    
    trunk_edge_gap: FloatProperty(
        name="Trunk Edge Gap (mm)",
        description="Closest the leaning trunk wall may come to the tile edge. On tall "
                    "tiles the wall goes vertical here, so the sloped underside still has "
                    "room below the edge wall and neighbouring tiles only touch along the "
                    "edge wall",
        default=3.0,
        min=0.5,
        max=15.0
    )
    
    trunk_hollow: EnumProperty(
        name="Trunk Fill",
        description="Whether to hollow the trunk into open-bottom cells",
        items=[
            ('AUTO', "Hollow Where It Fits", "Split the trunk into open-bottom cells with pointed "
                     "roofs. Cells are only hollowed where the tile is tall enough; the cell "
                     "size is picked per tile. Shallow tiles stay solid"),
            ('SOLID', "Solid", "Leave the trunk solid (the slicer's infill fills it)"),
        ],
        default='AUTO'
    )
    
    trunk_wall: FloatProperty(
        name="Trunk Wall (mm)",
        description="Thickness of the trunk's outer wall around hollow cells (at the bed; "
                    "it thickens going up because of the taper)",
        default=3.0,
        min=1.2,
        max=10.0
    )
    
    cell_rib: FloatProperty(
        name="Rib Thickness (mm)",
        description="Thickness of the ribs between hollow cells",
        default=1.6,
        min=0.8,
        max=6.0
    )
    
    cell_min_size: FloatProperty(
        name="Min Cell Size (mm)",
        description="Smallest hollow cell. Cells start as one big cavity and are split in "
                    "four wherever the roof doesn't fit under the terrain, down to this size",
        default=12.0,
        min=6.0,
        max=100.0
    )
    
    cell_roof_angle: FloatProperty(
        name="Cell Roof Angle (deg)",
        description="Slope of each cell's pointed roof, measured from vertical. Larger values "
                    "give flatter roofs that fit shallower tiles but need a printer that "
                    "handles the overhang",
        default=60.0,
        min=30.0,
        max=70.0
    )
    
    trunk_hole_margin: FloatProperty(
        name="Wall Past Holes (mm)",
        description="Material between the outer edge of each mounting hole and the outside "
                    "of the trunk. The trunk size follows from the hole position and "
                    "diameter set under Mounting Holes",
        default=4.0,
        min=1.0,
        max=20.0
    )
    
    # Building shapefile support
    add_buildings: BoolProperty(
        name="Add Buildings",
        description="Import buildings from shapefile or CityJSON and project onto terrain",
        default=False
    )
    
    building_source: EnumProperty(
        name="Building Source",
        description="Choose the source format for building data",
        items=[
            ('SHAPEFILE', "Shapefile", "Import 2D building footprints from shapefile"),
            ('CITYJSON', "CityJSON", "Import 3D LoD2 buildings from CityJSON file"),
            ('HYBRID', "Hybrid (CityJSON + Shapefile)", "Use CityJSON LoD2 where available, fill gaps from shapefile"),
        ],
        default='SHAPEFILE'
    )
    
    hybrid_overlap_distance: FloatProperty(
        name="Overlap Distance (m)",
        description="Max distance between building centroids to consider them the same building (shapefile building is dropped if a CityJSON building is within this distance)",
        default=15.0,
        min=1.0,
        max=50.0
    )
    
    building_shapefile: StringProperty(
        name="Building Shapefile",
        description="Path to shapefile containing building footprints",
        default="",
        subtype='FILE_PATH'
    )
    
    building_cityjson: StringProperty(
        name="CityJSON File",
        description="Path to CityJSON file containing 3D buildings (LoD2)",
        default="",
        subtype='FILE_PATH'
    )
    
    cityjson_use_lod: EnumProperty(
        name="LoD Level",
        description="Level of Detail to import from CityJSON",
        items=[
            ('highest', "Highest Available", "Use the highest LoD available for each building"),
            ('2', "LoD 2", "Use LoD 2 (detailed roof shapes)"),
            ('1', "LoD 1", "Use LoD 1 (block models)"),
            ('0', "LoD 0", "Use LoD 0 (footprints)"),
        ],
        default='highest'
    )
    
    building_height: FloatProperty(
        name="Building Height (m)",
        description="Height of buildings above terrain surface (for shapefile only)",
        default=12.0,
        min=1.0,
        max=100.0
    )
    
    building_depth: FloatProperty(
        name="Building Depth (m)",
        description="How far buildings extend below terrain surface",
        default=10.0,
        min=1.0,
        max=50.0
    )
    
    cityjson_height_exaggeration: FloatProperty(
        name="CityJSON Height Exaggeration",
        description="Multiplier for CityJSON building heights above their ground floor. "
                    "Real buildings (3-15m) may appear small at typical print scales "
                    "(200mm = 3km, so 9m = 0.6mm). Increase above 1.0 for visibility. "
                    "1.0 = real scale (default), 3.0-5.0 = common for city blocks",
        default=1.0,
        min=1.0,
        max=50.0
    )
    
    # Road shapefile support
    add_roads: BoolProperty(
        name="Add Roads",
        description="Import roads from shapefile and project onto terrain",
        default=False
    )
    
    road_shapefile: StringProperty(
        name="Road Shapefile",
        description="Path to shapefile containing road lines/polygons",
        default="",
        subtype='FILE_PATH'
    )
    
    road_width: FloatProperty(
        name="Road Width (m)",
        description="Width of roads (for line shapefiles)",
        default=40.0,
        min=1.0,
        max=100.0
    )
    
    road_height: FloatProperty(
        name="Road Height (m)",
        description="Height of roads above terrain surface",
        default=1.5,
        min=0.1,
        max=20.0
    )
    
    road_depth: FloatProperty(
        name="Road Depth (m)",
        description="How far roads extend below terrain surface",
        default=20.0,
        min=1.0,
        max=50.0
    )
    
    add_road_labels: BoolProperty(
        name="Add Road Labels",
        description="Generate street name labels as separate STL",
        default=False
    )
    
    road_label_size: FloatProperty(
        name="Label Size (m)",
        description="Height of road label text in meters",
        default=30.0,
        min=5.0,
        max=100.0
    )
    
    road_label_height: FloatProperty(
        name="Label Height (m)",
        description="Height/thickness of label text",
        default=5.0,
        min=1.0,
        max=20.0
    )
    
    road_label_min_length: FloatProperty(
        name="Min Road Length (m)",
        description="Minimum road segment length to label",
        default=100.0,
        min=10.0,
        max=500.0
    )
    
    # Streams (line features, e.g. OSM waterway=stream/river centrelines)
    add_streams: BoolProperty(
        name="Add Streams",
        description="Import streams and rivers drawn as lines (centrelines) and project "
                    "them onto the terrain, like trails. Use Water Bodies for lakes and "
                    "for rivers mapped as areas",
        default=False
    )
    
    stream_shapefile: StringProperty(
        name="Stream Shapefile",
        description="Path to a line shapefile of streams/rivers",
        default="",
        subtype='FILE_PATH'
    )
    
    width_by_class: BoolProperty(
        name="Widths by Road Class",
        description="When the road/trail shapefile has a 'highway' field (OSM), draw "
                    "motorways/trunk/primary wider and residential/service narrower than Road "
                    "Width, and tracks wider than footpaths",
        default=True
    )
    
    road_major_scale: FloatProperty(
        name="Major Roads",
        description="Width of motorway, trunk and primary roads, as a multiple of Road Width",
        default=1.5, min=0.25, max=4.0
    )
    
    road_minor_scale: FloatProperty(
        name="Minor Roads",
        description="Width of residential, service and other small roads, as a multiple of "
                    "Road Width (secondary and tertiary roads use Road Width)",
        default=0.75, min=0.25, max=4.0
    )
    
    trail_track_scale: FloatProperty(
        name="Tracks",
        description="Width of tracks (unpaved vehicle roads), as a multiple of Trail Width",
        default=1.25, min=0.25, max=4.0
    )
    
    stream_river_scale: FloatProperty(
        name="Rivers",
        description="Width of rivers and canals drawn as lines, as a multiple of Stream "
                    "Width (when the shapefile has a 'waterway' field)",
        default=2.0, min=0.25, max=6.0
    )
    
    level_bridges: BoolProperty(
        name="Level Bridge Decks",
        description="Roads and trails marked as bridges (OSM 'bridge', or 'layer' above 0) run "
                    "straight from one end to the other instead of dipping into the valley "
                    "they cross. Never lower than the ground under them",
        default=True
    )
    
    use_tile_layers: BoolProperty(
        name="Use Per-Tile Layer Files",
        description="If a shapefile's folder has a subfolder named after the DEM tile with the "
                    "same file in it (the QGIS plugin writes osm/<tile>/roads.shp etc.), use "
                    "that smaller file for the tile. Much faster on big grids",
        default=True
    )
    
    water_level_mode: EnumProperty(
        name="Water Surface",
        description="How the top of each water polygon is shaped",
        items=[
            ('AUTO', "Lakes Level, Rivers Follow Terrain",
             "Lakes, ponds and reservoirs get a flat surface at the water level; polygons "
             "tagged river/stream/canal (or long and thin when untagged) follow the terrain"),
            ('LEVEL', "All Level", "Every water polygon gets a flat surface"),
            ('FOLLOW', "All Follow Terrain", "Every water polygon follows the terrain"),
        ],
        default='AUTO'
    )
    
    building_use_fields: BoolProperty(
        name="Heights From Shapefile",
        description="Use each building's height field, or its levels count x Height per "
                    "Level, when the shapefile has them (OSM 'height' and 'building:levels'). "
                    "Buildings without either get Building Height",
        default=True
    )
    
    building_height_scale: FloatProperty(
        name="Height Scale",
        description="Multiply every building height (1 = true height). Real houses are "
                    "well under a millimetre tall at 1:12,000",
        default=1.0,
        min=0.1,
        max=20.0
    )
    
    close_tile_seams: BoolProperty(
        name="Close Seams Between Tiles",
        description="BlenderGIS places terrain points at pixel centres, so each tile stops "
                    "half a pixel short of its true edge and neighbouring tiles end up one "
                    "pixel apart. Stretch the terrain out to the tile's true edges (a "
                    "fraction of a percent) so tiles meet exactly",
        default=True
    )
    
    # Trail shapefile support
    add_trails: BoolProperty(
        name="Add Trails",
        description="Import trails/paths from shapefile and project onto terrain",
        default=False
    )
    
    trail_shapefile: StringProperty(
        name="Trail Shapefile",
        description="Path to shapefile containing trail/path lines",
        default="",
        subtype='FILE_PATH'
    )
    
    trail_width: FloatProperty(
        name="Trail Width (m)",
        description="Width of trails (for line shapefiles)",
        default=10.0,
        min=0.5,
        max=50.0
    )
    
    trail_height: FloatProperty(
        name="Trail Height (m)",
        description="Height of trails above terrain surface",
        default=1.0,
        min=0.1,
        max=10.0
    )
    
    trail_depth: FloatProperty(
        name="Trail Depth (m)",
        description="How far trails extend below terrain surface",
        default=10.0,
        min=1.0,
        max=30.0
    )
    
    # Runway shapefile support
    add_runways: BoolProperty(
        name="Add Runways",
        description="Import airport runways from shapefile and project onto terrain",
        default=False
    )
    
    runway_shapefile: StringProperty(
        name="Runway Shapefile",
        description="Path to shapefile containing runway centerlines",
        default="",
        subtype='FILE_PATH'
    )
    
    runway_width: FloatProperty(
        name="Runway Width (m)",
        description="Width of runways. Typical: 45m (150ft) for military/large airports, 23m for regional",
        default=45.0,
        min=5.0,
        max=100.0
    )
    
    runway_height: FloatProperty(
        name="Runway Height (m)",
        description="Height of runway above terrain surface",
        default=0.5,
        min=0.1,
        max=10.0
    )
    
    runway_depth: FloatProperty(
        name="Runway Depth (m)",
        description="How far runways extend below terrain surface",
        default=10.0,
        min=1.0,
        max=30.0
    )
    
    # Taxiway shapefile support
    add_taxiways: BoolProperty(
        name="Add Taxiways",
        description="Import airport taxiways from shapefile and project onto terrain",
        default=False
    )
    
    taxiway_shapefile: StringProperty(
        name="Taxiway Shapefile",
        description="Path to shapefile containing taxiway centerlines",
        default="",
        subtype='FILE_PATH'
    )
    
    taxiway_width: FloatProperty(
        name="Taxiway Width (m)",
        description="Width of taxiways. Typical: 23m (75ft) for military/large, 15m for regional",
        default=23.0,
        min=3.0,
        max=50.0
    )
    
    taxiway_height: FloatProperty(
        name="Taxiway Height (m)",
        description="Height of taxiway above terrain surface",
        default=0.3,
        min=0.1,
        max=10.0
    )
    
    taxiway_depth: FloatProperty(
        name="Taxiway Depth (m)",
        description="How far taxiways extend below terrain surface",
        default=10.0,
        min=1.0,
        max=30.0
    )
    
    # Border fence support (perimeter fence from polygon or line shapefile)
    add_fence: BoolProperty(
        name="Add Border Fence",
        description="Import a boundary polygon or line shapefile and render it as a thin fence along the edge. Useful for military base perimeters, property lines, etc.",
        default=False
    )
    
    fence_shapefile: StringProperty(
        name="Fence Shapefile",
        description="Path to shapefile. Can be polygon (perimeter outline will be extracted) or line (used directly)",
        default="",
        subtype='FILE_PATH'
    )
    
    fence_width: FloatProperty(
        name="Fence Width (m)",
        description="Fence thickness in meters. For print visibility use 6-10m (cartographic exaggeration — real fences are too thin to print)",
        default=8.0,
        min=0.5,
        max=50.0
    )
    
    fence_height: FloatProperty(
        name="Fence Height (m)",
        description="Fence height above terrain. For print visibility use 15-30m (cartographic exaggeration — real fences are ~3m)",
        default=20.0,
        min=1.0,
        max=100.0
    )
    
    fence_depth: FloatProperty(
        name="Fence Depth (m)",
        description="How far fence extends below terrain for printability",
        default=10.0,
        min=1.0,
        max=30.0
    )
    
    # Boundary clip (military base border)
    clip_to_boundary: BoolProperty(
        name="Clip to Boundary",
        description="Clip terrain and overlays to a polygon shapefile boundary (e.g. military base perimeter)",
        default=False
    )
    
    boundary_shapefile: StringProperty(
        name="Boundary Shapefile",
        description="Path to polygon shapefile defining the clip boundary",
        default="",
        subtype='FILE_PATH'
    )
    
    boundary_subdivisions: IntProperty(
        name="Boundary Subdivisions",
        description="Subdivision levels for boundary polygon before boolean (higher = smoother curved edges, more RAM)",
        default=5,
        min=0,
        max=8
    )
    
    output_path: StringProperty(
        name="Output Folder",
        description="Where to save STL files",
        default="",
        subtype='DIR_PATH'
    )
    
    cleanup_bgis_files: BoolProperty(
        name="Remove BlenderGIS Temp Files",
        description="Delete the <name>_bgis.tif / _bgis.wld copies BlenderGIS writes next to "
                    "each DEM it imports, once they're no longer needed",
        default=True
    )
    
    replace_old_outputs: BoolProperty(
        name="Replace Previous Outputs",
        description="Before a tile is processed, delete the files an earlier run made for "
                    "it (STL, OBJ, MTL, PNG, GLB, 3MF), so parts you've since turned off "
                    "don't linger in the folder, the 3MF or the batch preview. Other "
                    "files in the folder are never touched",
        default=True
    )
    
    output_tile_folders: BoolProperty(
        name="Folder per Tile",
        description="Write each tile's files into its own subfolder (named after the DEM) "
                    "inside the output folder",
        default=True
    )
    
    bundle_3mf: BoolProperty(
        name="Bundle 3MF",
        description="After each tile is exported, pack all its parts into one <tile>.3mf: "
                    "one object with a part per STL, plus the textured terrain with its "
                    "colours, centred on the bed",
        default=True
    )
    
    # Pre-9.5 external bundler settings (no longer used; kept so old .blend files load)
    run_bundler_after_batch: BoolProperty(
        name="Auto-bundle STLs to 3MF after batch",
        description="After batch processing completes, run an external Python script that "
                    "groups each tile's STLs into a single .3mf file. 3MF bundles preserve "
                    "each part separately so you can assign different colors/filaments in "
                    "your slicer. Single-tile runs do not trigger the bundler",
        default=False
    )
    
    bundler_script_path: StringProperty(
        name="Bundler Script",
        description="Path to bundle_tile_stls.py. Leave blank to skip bundling",
        default="",
        subtype='FILE_PATH'
    )
    
    bundler_output_path: StringProperty(
        name="3MF Output Folder",
        description="Where to write .3mf bundles. Leave blank to use <STL folder>/bundled",
        default="",
        subtype='DIR_PATH'
    )
    
    use_smooth_relief: BoolProperty(
        name="Smooth Relief",
        description="Use smooth interpolation",
        default=True
    )
    
    fill_nodata: BoolProperty(
        name="Fill NoData Values",
        description="Fill missing data",
        default=True
    )
    
    # Batch processing
    batch_folder: StringProperty(
        name="Batch Input Folder",
        description="Folder containing DEM files to process",
        default="",
        subtype='DIR_PATH'
    )
    
    batch_recursive: BoolProperty(
        name="Include Subfolders",
        description="Search for DEM files in subfolders too",
        default=False
    )

    batch_show_result: EnumProperty(
        name="Show Batch When Done",
        description="After a batch, load the exported tiles side by side in a "
                    "'DEM Batch Result' collection",
        items=[
            ('PREVIEW', "Preview", "Simplified terrain, light on memory (recommended for "
                                   "big batches)"),
            ('FULL', "Full Detail", "Every tile at full print resolution. Needs a lot of "
                                    "memory for big batches"),
            ('NONE', "Don't Show", "Leave the scene empty, as before"),
        ],
        default='PREVIEW'
    )

    batch_preview_triangles: IntProperty(
        name="Preview Triangles per Tile",
        description="Terrain detail for the batch preview. 200,000 per tile keeps a "
                    "25-tile batch around 5 million triangles in the viewport",
        default=200000,
        min=20000,
        max=2000000,
        step=10000
    )



_add_length_properties(DEMPrintProperties)

class DEMPRINT_OT_Process(Operator):
    """Process DEM to 3D printable STL - HIGH PERFORMANCE"""
    bl_idname = "demprint.process"
    bl_label = "Process DEM to STL"
    bl_options = {'REGISTER', 'UNDO'}
    
    # Default unit scale: 1 meter = 1 DEM unit (overridden in execute() after DEM import).
    # When DEM is in US Survey Feet, self._unit_scale will be 3.2808...
    # When DEM is metric, self._unit_scale stays at 1.0
    _unit_scale = 1.0
    _unit_label = "m"
    
    def to_dem(self, meters):
        """Convert a value from meters to the DEM's native units.
        
        Example: to_dem(40) on a US Survey Foot DEM returns 131.2 (40m as ftUS).
        All user-facing distance properties are in meters and should be
        passed through this method before being applied in Blender/DEM space.
        """
        return meters * self._unit_scale
    
    @classmethod
    def poll(cls, context):
        props = context.scene.dem_print_props
        if not props.dem_file or not os.path.exists(props.dem_file):
            return False
        
        valid_extensions = ['.tif', '.tiff', '.asc', '.dem', '.hgt', '.img']
        file_ext = os.path.splitext(props.dem_file)[1].lower()
        
        return file_ext in valid_extensions
    
    def _step(self, msg):
        """Report a step and print how long the previous one took."""
        now = time.time()
        last = getattr(self, "_step_last", None)
        if last is not None:
            print(f"  [{now - last[1]:.1f}s] {last[0]}")
        self._step_last = (msg, now)
        self.report({'INFO'}, msg)

    def execute(self, context):
        props = context.scene.dem_print_props
        
        start_time = time.time()
        
        if not hasattr(bpy.ops, 'importgis') or not hasattr(bpy.ops.importgis, 'georaster'):
            self.report({'ERROR'}, "BlenderGIS not found!")
            return {'CANCELLED'}
        
        print("\n" + "="*70)
        print("DEM TO STL PROCESSING - HIGH PERFORMANCE MODE v" + ".".join(str(v) for v in bl_info["version"]))
        print("="*70)
        print(f"Subdivision level: {props.subdivision_levels}")
        print(f"Input: {os.path.basename(props.dem_file)}")
        print(f"Output width: {props.output_width}mm")
        if props.add_buildings:
            if props.building_source == 'CITYJSON' and props.building_cityjson:
                print(f"Buildings (CityJSON): {os.path.basename(props.building_cityjson)}")
            elif props.building_source == 'SHAPEFILE' and props.building_shapefile:
                print(f"Buildings (Shapefile): {os.path.basename(props.building_shapefile)}")
        if props.add_roads and props.road_shapefile:
            print(f"Roads: {os.path.basename(props.road_shapefile)}")
        if props.add_trails and props.trail_shapefile:
            print(f"Trails: {os.path.basename(props.trail_shapefile)}")
        if props.add_streams and props.stream_shapefile:
            print(f"Streams: {os.path.basename(props.stream_shapefile)}")
        if props.add_runways and props.runway_shapefile:
            print(f"Runways: {os.path.basename(props.runway_shapefile)}")
        if props.add_taxiways and props.taxiway_shapefile:
            print(f"Taxiways: {os.path.basename(props.taxiway_shapefile)}")
        if props.add_fence and props.fence_shapefile:
            print(f"Border fence: {os.path.basename(props.fence_shapefile)}")
        if props.clip_to_boundary and props.boundary_shapefile:
            print(f"Boundary clip: {os.path.basename(props.boundary_shapefile)}")
        print("="*70 + "\n")
        
        if props.replace_old_outputs:
            stem = os.path.splitext(os.path.basename(props.dem_file))[0]
            out_root = bpy.path.abspath(props.output_path) if props.output_path else ""
            if not (out_root and os.path.isdir(out_root)):
                out_root = os.path.dirname(props.dem_file)
            old_files = _previous_outputs(out_root, stem)
            for path in old_files:
                try:
                    os.remove(path)
                except OSError as e:
                    print(f"  Could not remove old output {os.path.basename(path)}: {e}")
            if old_files:
                print(f"Removed {len(old_files)} output file(s) from the previous run")
        
        try:
            # Step 1: Import DEM
            self._step("Step 1/11: Importing DEM...")
            dem_obj = self.import_dem(context, props)
            if not dem_obj:
                return {'CANCELLED'}
            
            dem_obj_name = dem_obj.name
            dem_width = dem_obj.dimensions.x
            dem_height = dem_obj.dimensions.y
            
            # Detect DEM units and set conversion factor (self._unit_scale, self._unit_label)
            # This is used by all downstream methods to convert user-specified meters
            # to the DEM's native units (e.g. multiplying by 3.28 for US ft DEMs).
            self._unit_scale, self._unit_label = self._get_dem_unit_scale(context, props)
            if self._unit_scale != 1.0:
                print(f"✓ DEM units detected: {self._unit_label} "
                      f"(1m = {self._unit_scale:.4f} {self._unit_label})")
                print(f"  All user-specified distances (meters) will be converted to DEM units")
            else:
                print(f"✓ DEM units: {self._unit_label}")
            
            print(f"✓ Imported: {dem_width:.0f}×{dem_height:.0f} {self._unit_label}")
            
            # From here on, every length setting reads in meters, whatever unit
            # it is set in (mm on the print use this tile's actual scale).
            _m_per_mm = (dem_width / self._unit_scale) / props.output_width
            props = _LengthsInMeters(props, _m_per_mm, self._tile_layer_overrides(props))
            print(f"  Print scale: 1 mm = {_m_per_mm:.2f} m ({_m_per_mm / 0.3048:.2f} ft)")
            
            # Step 2: Set subdivision
            self._step(f"Step 2/11: Setting subdivision (level {props.subdivision_levels})...")
            self.set_subdivision_level(dem_obj, props.subdivision_levels)
            
            # Step 3: Apply modifiers
            self._step("Step 3/11: Applying modifiers...")
            print("  This is the slowest step - please be patient...")
            
            bpy.context.view_layer.update()
            
            if not self.apply_modifiers(dem_obj):
                self.report({'ERROR'}, "Failed to apply modifiers")
                return {'CANCELLED'}
            
            dem_obj = bpy.data.objects.get(dem_obj_name)
            final_vertices = len(dem_obj.data.vertices)
            print(f"✓ Modifiers applied: {final_vertices:,} vertices")
            # The displacement is baked into the mesh now; BlenderGIS's
            # _bgis copies of the DEM are no longer needed.
            self._cleanup_bgis(props)
            
            # Lowest point of the terrain surface, measured BEFORE the base is
            # extruded (afterwards the lowest vertex is the bottom of the
            # extrusion, which made auto cut cut nothing).
            import numpy as _np
            _co = _np.empty(len(dem_obj.data.vertices) * 3)
            dem_obj.data.vertices.foreach_get("co", _co)
            _mw = _np.array(dem_obj.matrix_world)
            self._terrain_min_z = float((_co.reshape(-1, 3) @ _mw[2, :3] + _mw[2, 3]).min())
            print(f"  Lowest terrain point: {self._terrain_min_z:.2f}")
            if props.close_tile_seams:
                self._stretch_to_tile_edges(dem_obj, props)
            
            # Step 4: Extrude base
            self._step(f"Step 4/11: Creating base ({props.extrude_depth}m)...")
            self.extrude_base(dem_obj, self.to_dem(props.extrude_depth))
            
            # Step 5: Cut flat bottom
            self._step("Step 5/11: Cutting flat bottom...")
            cut_elev = self.calculate_cut_elevation(dem_obj, props)
            print(f"  Cutting at elevation: {cut_elev:.2f} {self._unit_label}")
            self.cut_flat_bottom(dem_obj, cut_elev)
            
            dem_obj = bpy.data.objects.get(dem_obj_name)
            
            # Verify terrain survived the flat bottom cut
            if dem_obj is None or len(dem_obj.data.vertices) == 0:
                self.report({'ERROR'}, 
                    f"Flat bottom cut at {cut_elev:.2f} {self._unit_label} destroyed the mesh! "
                    f"Try disabling Auto Calculate Cut and setting a lower Manual Cut Elevation.")
                return {'CANCELLED'}
            
            print(f"  Terrain after cut: {len(dem_obj.data.vertices):,} vertices")
            
            # Step 6: Add buildings (before scaling, after terrain is complete)
            building_obj = None
            if props.add_buildings:
                self._step("Step 6/11: Adding buildings...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                
                if props.building_source == 'CITYJSON' and props.building_cityjson and os.path.exists(props.building_cityjson):
                    building_obj = self.add_buildings_cityjson(context, dem_obj, props)
                elif props.building_source == 'SHAPEFILE' and props.building_shapefile and os.path.exists(props.building_shapefile):
                    building_obj = self.add_buildings(context, dem_obj, props)
                elif props.building_source == 'HYBRID':
                    has_cityjson = props.building_cityjson and os.path.exists(props.building_cityjson)
                    has_shapefile = props.building_shapefile and os.path.exists(props.building_shapefile)
                    if has_cityjson and has_shapefile:
                        building_obj = self.add_buildings_hybrid(context, dem_obj, props)
                    elif has_cityjson:
                        print("  Hybrid mode: only CityJSON available, using CityJSON only")
                        building_obj = self.add_buildings_cityjson(context, dem_obj, props)
                    elif has_shapefile:
                        print("  Hybrid mode: only shapefile available, using shapefile only")
                        building_obj = self.add_buildings(context, dem_obj, props)
                    else:
                        print("  No valid building files specified for hybrid mode")
                else:
                    print("  No valid building file specified")
            else:
                self._step("Step 6/11: Skipping buildings...")
            
            # Step 7: Add roads (before scaling, after terrain is complete)
            road_obj = None
            if props.add_roads and props.road_shapefile and os.path.exists(props.road_shapefile):
                self._step("Step 7/12: Adding roads...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                road_obj = self._lines_by_class(context, dem_obj, props, "roads")
            else:
                self._step("Step 7/12: Skipping roads...")
            
            # Step 8: Add trails (before scaling, after terrain is complete)
            trail_obj = None
            if props.add_trails and props.trail_shapefile and os.path.exists(props.trail_shapefile):
                self._step("Step 8/12: Adding trails...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                trail_obj = self._lines_by_class(context, dem_obj, props, "trails")
            else:
                self._step("Step 8/12: Skipping trails...")
            
            # Step 8a: Add runways (reuses the trail mechanism with different width/name)
            runway_obj = None
            if props.add_runways and props.runway_shapefile and os.path.exists(props.runway_shapefile):
                self._step("Adding runways...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                runway_obj = self.add_trails(
                    context, dem_obj, props,
                    shapefile=props.runway_shapefile,
                    width=props.runway_width,
                    height=props.runway_height,
                    depth=props.runway_depth,
                    feature_name="runways",
                    object_name="Runways",
                )
            
            # Step 8a2: Add taxiways (reuses the trail mechanism)
            taxiway_obj = None
            if props.add_taxiways and props.taxiway_shapefile and os.path.exists(props.taxiway_shapefile):
                self._step("Adding taxiways...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                taxiway_obj = self.add_trails(
                    context, dem_obj, props,
                    shapefile=props.taxiway_shapefile,
                    width=props.taxiway_width,
                    height=props.taxiway_height,
                    depth=props.taxiway_depth,
                    feature_name="taxiways",
                    object_name="Taxiways",
                )
            
            # Step 8a2b: Add streams (line features, reuses the trail mechanism)
            stream_obj = None
            if props.add_streams and props.stream_shapefile and os.path.exists(props.stream_shapefile):
                self._step("Adding streams...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                stream_obj = self._lines_by_class(context, dem_obj, props, "streams")
            
            # Step 8a3: Add border fence (handles both polygon and line shapefiles;
            # polygons get their interior faces stripped to leave only the perimeter edges)
            fence_obj = None
            if props.add_fence and props.fence_shapefile and os.path.exists(props.fence_shapefile):
                self._step("Adding border fence...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                fence_obj = self.add_fence(context, dem_obj, props)
            
            # Step 8b: Add road labels if enabled
            labels_obj = None
            if props.add_road_labels and props.road_shapefile and os.path.exists(props.road_shapefile):
                self._step("Generating road labels...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                labels_obj = self.add_road_labels(context, dem_obj, road_obj, props)
            
            # Step 8d: Add water bodies (before scaling, after terrain is complete)
            water_obj = None
            if props.add_water and props.water_shapefile and os.path.exists(props.water_shapefile):
                self._step("Adding water bodies...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                water_obj = self.add_water_bodies(context, dem_obj, props)
            
            # Step 8c: Clip to boundary shapefile (military base perimeter, etc.)
            boundary_clipped = False
            if props.clip_to_boundary and props.boundary_shapefile and os.path.exists(props.boundary_shapefile):
                self._step("Clipping to boundary shapefile...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                clip_result = self.clip_to_boundary(context, dem_obj, props,
                                                     building_obj=building_obj,
                                                     road_obj=road_obj,
                                                     trail_obj=trail_obj,
                                                     labels_obj=labels_obj,
                                                     water_obj=water_obj)
                if clip_result == 'OUTSIDE':
                    self.report({'WARNING'}, "Tile is entirely outside the boundary — skipping")
                    return {'CANCELLED'}
                elif clip_result == 'ERROR':
                    self.report({'ERROR'}, "Boundary clip failed")
                    return {'CANCELLED'}
                # clip_result == 'CLIPPED' or 'INSIDE' — continue processing
                boundary_clipped = (clip_result == 'CLIPPED')
                
                # Re-fetch objects since booleans may have replaced them
                dem_obj = bpy.data.objects.get(dem_obj_name)
                if dem_obj is None or len(dem_obj.data.vertices) == 0:
                    self.report({'ERROR'}, "Boundary clip destroyed terrain mesh!")
                    return {'CANCELLED'}
                
                # Re-fetch overlay objects (they may have been clipped too)
                if building_obj and building_obj.name not in bpy.data.objects:
                    building_obj = None
                if road_obj and road_obj.name not in bpy.data.objects:
                    road_obj = None
                if trail_obj and trail_obj.name not in bpy.data.objects:
                    trail_obj = None
                if labels_obj and labels_obj.name not in bpy.data.objects:
                    labels_obj = None
                if water_obj and water_obj.name not in bpy.data.objects:
                    water_obj = None
            else:
                if props.clip_to_boundary:
                    print("  Boundary clip enabled but no valid shapefile specified — skipping")
            
            # Step 9: Add text
            label_obj = None
            label_text = None
            if props.label_mode == 'SIDE':
                import re as _re
                _base = os.path.splitext(os.path.basename(props.dem_file))[0]
                _runs = _re.findall(r"\d+", _base)
                label_text = max(_runs, key=len) if _runs else _base
            if props.label_mode == 'BOTTOM':
                self._step("Step 9/12: Adding debossed text...")
                filename = os.path.splitext(os.path.basename(props.dem_file))[0]
                dem_obj = bpy.data.objects.get(dem_obj_name)
                self.add_text_before_scale(context, dem_obj, filename, props)
                
                dem_obj = bpy.data.objects.get(dem_obj_name)
                if dem_obj is None or len(dem_obj.data.vertices) == 0:
                    self.report({'ERROR'}, "Text boolean destroyed mesh!")
                    return {'CANCELLED'}
            else:
                self._step("Step 9/12: Skipping filename deboss...")
                # Still add north arrow if enabled (without filename text). With a
                # trunk base the arrow is placed later, only if N doesn't fit on a wall.
                if props.add_north_arrow and not props.use_trunk_base:
                    dem_obj = bpy.data.objects.get(dem_obj_name)
                    min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
                    bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
                    model_width_m = dem_obj.dimensions.x
                    text_size_m = model_width_m * 0.12
                    future_scale = props.output_width / (model_width_m * 1000)
                    depth_m = props.text_depth / 1000 / future_scale
                    extension = depth_m * 2
                    self.create_north_arrow(context, bbox, min_z, text_size_m, depth_m, extension)
                    
                    # Apply the north arrow boolean
                    deboss_objects = [o for o in list(context.scene.objects) 
                                     if "Deboss_" in o.name]
                    if deboss_objects:
                        bpy.ops.object.select_all(action='DESELECT')
                        for deboss_obj in deboss_objects:
                            deboss_obj.select_set(True)
                        context.view_layer.objects.active = deboss_objects[0]
                        if len(deboss_objects) > 1:
                            bpy.ops.object.join()
                        
                        deboss_cutter = context.active_object
                        deboss_cutter.name = "Arrow_Deboss_Cutter"
                        
                        dem_obj = bpy.data.objects.get(dem_obj_name)
                        bpy.context.view_layer.objects.active = dem_obj
                        bpy.ops.object.select_all(action='DESELECT')
                        dem_obj.select_set(True)
                        
                        bool_mod = dem_obj.modifiers.new(name="Boolean_Arrow", type='BOOLEAN')
                        bool_mod.operation = 'DIFFERENCE'
                        bool_mod.object = deboss_cutter
                        _set_bool_solver(bool_mod, 'FLOAT')
                        
                        try:
                            bpy.ops.object.modifier_apply(modifier=bool_mod.name)
                        except Exception as e:
                            print(f"  North arrow boolean failed: {e}")
                        
                        bpy.data.objects.remove(deboss_cutter, do_unlink=True)
                        print(f"✓ North arrow debossed (no filename)")
            
            # Step 10: Add alignment cutouts
            if props.add_alignment_cutouts and props.use_trunk_base:
                print("  Skipping bowtie cutouts: they sit on the bottom edge, which the "
                      "tapered trunk base removes")
            elif props.add_alignment_cutouts:
                self._step("Step 10/12: Adding bowtie alignment cutouts...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                self.add_alignment_cutouts(context, dem_obj, props)
            else:
                self._step("Step 10/12: Skipping alignment cutouts...")
            
            # Step 10b: Add mounting holes
            if props.add_mounting_holes:
                self._step("Adding mounting holes...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                self.add_mounting_holes(context, dem_obj, props)
            
            # Step 10c: Tapered trunk base (undercut sides, clip overlays to match)
            if props.use_trunk_base:
                self._step("Shaping tapered trunk base...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                _ok, label_obj = self.shape_trunk_base(
                    context, dem_obj,
                    [building_obj, road_obj, trail_obj, runway_obj,
                     taxiway_obj, fence_obj, labels_obj, water_obj, stream_obj],
                    props, label_text=label_text,
                    compass=props.compass_letters, north_arrow=props.add_north_arrow)
                dem_obj = bpy.data.objects.get(dem_obj_name)
                if dem_obj is None or len(dem_obj.data.vertices) == 0:
                    self.report({'ERROR'}, "Trunk base destroyed the terrain mesh!")
                    return {'CANCELLED'}
            
            # Side label on a plain box tile (no trunk): inlay in the south wall
            if label_text and not props.use_trunk_base:
                dem_obj = bpy.data.objects.get(dem_obj_name)
                label_obj = self.add_box_side_label(context, dem_obj, label_text, props)
            
            # Satellite texture: bake while still in DEM coordinates
            imagery_info = None
            if props.imagery_enabled:
                self._step("Baking satellite texture...")
                dem_obj = bpy.data.objects.get(dem_obj_name)
                try:
                    imagery_info = self.bake_imagery_texture(context, dem_obj, props)
                except Exception as e:
                    import traceback; traceback.print_exc()
                    print(f"  Imagery: failed ({e}); continuing without texture")
            
            # Step 11: Scale to print size
            self._step("Step 11/12: Scaling to print size...")
            dem_obj = bpy.data.objects.get(dem_obj_name)
            scale = self.calculate_scale(dem_obj, props)
            self.scale_object(dem_obj, scale)
            
            # Scale buildings too if they exist
            if building_obj:
                building_obj.scale = scale
                bpy.context.view_layer.objects.active = building_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Buildings scaled to match terrain")
            
            # Scale roads too if they exist
            if road_obj:
                road_obj.scale = scale
                bpy.context.view_layer.objects.active = road_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Roads scaled to match terrain")
            
            # Scale trails too if they exist
            if trail_obj:
                trail_obj.scale = scale
                bpy.context.view_layer.objects.active = trail_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Trails scaled to match terrain")
            
            # Scale runways
            if runway_obj:
                runway_obj.scale = scale
                bpy.context.view_layer.objects.active = runway_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Runways scaled to match terrain")
            
            # Scale taxiways
            if taxiway_obj:
                taxiway_obj.scale = scale
                bpy.context.view_layer.objects.active = taxiway_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Taxiways scaled to match terrain")
            
            # Scale streams
            if stream_obj:
                stream_obj.scale = scale
                bpy.context.view_layer.objects.active = stream_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Streams scaled to match terrain")
            
            # Scale border fence
            if fence_obj:
                fence_obj.scale = scale
                bpy.context.view_layer.objects.active = fence_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Border fence scaled to match terrain")
            
            # Scale road labels too if they exist
            if labels_obj:
                labels_obj.scale = scale
                bpy.context.view_layer.objects.active = labels_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Road labels scaled to match terrain")
            
            if label_obj:
                label_obj.scale = scale
                bpy.context.view_layer.objects.active = label_obj
                bpy.ops.object.select_all(action='DESELECT')
                label_obj.select_set(True)
                bpy.ops.object.transform_apply(scale=True)
            
            # Scale water bodies too if they exist
            if water_obj:
                water_obj.scale = scale
                bpy.context.view_layer.objects.active = water_obj
                bpy.ops.object.transform_apply(scale=True)
                print(f"  Water bodies scaled to match terrain")
            
            # Assign materials for visualization
            # Colors: terrain=dark green, roads=black, labels=white, trails=brown, buildings=red
            print("  Assigning visualization materials...")
            
            mat_terrain = self.create_material("Terrain_Green", (0.1, 0.3, 0.1))  # Dark green
            mat_roads = self.create_material("Roads_Black", (0.05, 0.05, 0.05))   # Black
            mat_labels = self.create_material("Labels_White", (1.0, 1.0, 1.0))    # White
            mat_trails = self.create_material("Trails_Brown", (0.4, 0.25, 0.1))   # Brown
            mat_buildings = self.create_material("Buildings_Red", (0.7, 0.1, 0.1)) # Red
            mat_water = self.create_material("Water_Blue", (0.1, 0.3, 0.8))       # Blue
            mat_runways = self.create_material("Runways_Gray", (0.2, 0.2, 0.2))    # Dark gray
            mat_taxiways = self.create_material("Taxiways_LtGray", (0.4, 0.4, 0.4)) # Medium gray
            mat_fence = self.create_material("Fence_Silver", (0.6, 0.6, 0.65))      # Silver/chain-link color
            mat_label = self.create_material("Label_White", (0.95, 0.95, 0.95))
            
            dem_obj = bpy.data.objects.get(dem_obj_name)
            self.assign_material(dem_obj, mat_terrain)
            
            if building_obj:
                self.assign_material(building_obj, mat_buildings)
            if road_obj:
                self.assign_material(road_obj, mat_roads)
            if trail_obj:
                self.assign_material(trail_obj, mat_trails)
            if labels_obj:
                self.assign_material(labels_obj, mat_labels)
            if water_obj:
                self.assign_material(water_obj, mat_water)
            if stream_obj:
                self.assign_material(stream_obj, mat_water)
            if runway_obj:
                self.assign_material(runway_obj, mat_runways)
            if taxiway_obj:
                self.assign_material(taxiway_obj, mat_taxiways)
            if fence_obj:
                self.assign_material(fence_obj, mat_fence)
            if label_obj:
                self.assign_material(label_obj, mat_label)
            
            # Step 12: Export
            self._step("Step 12/12: Exporting STL...")
            dem_obj = bpy.data.objects.get(dem_obj_name)
            
            if boundary_clipped:
                # Boundary clip may produce multiple disconnected bodies —
                # export each as a separate STL file
                print("  Boundary clip active — checking for multiple bodies...")
                output_files = self.separate_and_export_stl(context, dem_obj, props, "_terrain")
                output_file = output_files[0] if output_files else None
                
                if building_obj:
                    bldg_files = self.separate_and_export_stl(context, building_obj, props, "_buildings")
                    print(f"  Buildings exported: {len(bldg_files)} file(s)")
                
                if road_obj:
                    road_files = self.separate_and_export_stl(context, road_obj, props, "_roads")
                    print(f"  Roads exported: {len(road_files)} file(s)")
                
                if trail_obj:
                    trail_files = self.separate_and_export_stl(context, trail_obj, props, "_trails")
                    print(f"  Trails exported: {len(trail_files)} file(s)")
                
                if labels_obj:
                    label_files = self.separate_and_export_stl(context, labels_obj, props, "_road_labels")
                    print(f"  Road labels exported: {len(label_files)} file(s)")
                
                if water_obj:
                    water_files = self.separate_and_export_stl(context, water_obj, props, "_water")
                    print(f"  Water bodies exported: {len(water_files)} file(s)")
                
                if stream_obj:
                    stream_files = self.separate_and_export_stl(context, stream_obj, props, "_streams")
                    print(f"  Streams exported: {len(stream_files)} file(s)")
                
                if runway_obj:
                    runway_files = self.separate_and_export_stl(context, runway_obj, props, "_runways")
                    print(f"  Runways exported: {len(runway_files)} file(s)")
                
                if taxiway_obj:
                    taxiway_files = self.separate_and_export_stl(context, taxiway_obj, props, "_taxiways")
                    print(f"  Taxiways exported: {len(taxiway_files)} file(s)")
                
                if fence_obj:
                    fence_files = self.separate_and_export_stl(context, fence_obj, props, "_fence")
                    print(f"  Border fence exported: {len(fence_files)} file(s)")
                
                if label_obj:
                    label_files = self.separate_and_export_stl(context, label_obj, props, "_label")
                    print(f"  Label exported: {len(label_files)} file(s)")
            else:
                output_file = self.export_stl(dem_obj, props, "_terrain")
                
                # Export buildings separately if they exist
                if building_obj:
                    building_output = self.export_stl(building_obj, props, "_buildings")
                    print(f"  Buildings exported: {os.path.basename(building_output)}")
                
                # Export roads separately if they exist
                if road_obj:
                    road_output = self.export_stl(road_obj, props, "_roads")
                    print(f"  Roads exported: {os.path.basename(road_output)}")
                
                # Export trails separately if they exist
                if trail_obj:
                    trail_output = self.export_stl(trail_obj, props, "_trails")
                    print(f"  Trails exported: {os.path.basename(trail_output)}")
                
                # Export road labels separately if they exist
                if labels_obj:
                    labels_output = self.export_stl(labels_obj, props, "_road_labels")
                    print(f"  Road labels exported: {os.path.basename(labels_output)}")
                
                # Export water bodies separately if they exist
                if water_obj:
                    water_output = self.export_stl(water_obj, props, "_water")
                    print(f"  Water bodies exported: {os.path.basename(water_output)}")
                
                if stream_obj:
                    stream_output = self.export_stl(stream_obj, props, "_streams")
                    print(f"  Streams exported: {os.path.basename(stream_output)}")
                
                # Export runways separately if they exist
                if runway_obj:
                    runway_output = self.export_stl(runway_obj, props, "_runways")
                    print(f"  Runways exported: {os.path.basename(runway_output)}")
                
                # Export taxiways separately if they exist
                if taxiway_obj:
                    taxiway_output = self.export_stl(taxiway_obj, props, "_taxiways")
                    print(f"  Taxiways exported: {os.path.basename(taxiway_output)}")
                
                # Export border fence separately if it exists
                if fence_obj:
                    fence_output = self.export_stl(fence_obj, props, "_fence")
                    print(f"  Border fence exported: {os.path.basename(fence_output)}")
                
                if label_obj:
                    label_output = self.export_stl(label_obj, props, "_label")
                    print(f"  Label exported: {os.path.basename(label_output)}")
            
            # Textured terrain (OBJ/GLB) for full-color slicers
            if imagery_info:
                dem_obj = bpy.data.objects.get(dem_obj_name)
                if dem_obj is not None and dem_obj.type == 'MESH':
                    try:
                        if self.export_textured_terrain(context, dem_obj, props, imagery_info) \
                                and not props.imagery_keep_stl:
                            _stl = self._output_base(props, "_terrain") + ".stl"
                            if os.path.exists(_stl):
                                os.remove(_stl)
                                print(f"  Removed {os.path.basename(_stl)} (textured terrain replaces it)")
                    except Exception as e:
                        import traceback; traceback.print_exc()
                        print(f"  Imagery: textured export failed ({e})")
                else:
                    print("  Imagery: terrain was split into several bodies; textured export skipped")
            
            # Pack this tile's STLs into a 3MF
            if props.bundle_3mf:
                try:
                    bundle_folder(self._tile_dir(props),
                                  only_tile=os.path.splitext(os.path.basename(props.dem_file))[0])
                except Exception as e:
                    import traceback; traceback.print_exc()
                    print(f"  3MF bundling failed: {e}")
            
            self._step("Done")
            self._step_last = None
            elapsed_time = time.time() - start_time
            
            # Print summary — use first terrain piece if separated
            if output_file and os.path.exists(output_file):
                # Try to find the terrain object for summary
                summary_obj = bpy.data.objects.get(dem_obj_name)
                if summary_obj is None:
                    # Object was separated — find the largest piece
                    for obj_check in bpy.data.objects:
                        if obj_check.name.startswith(dem_obj_name):
                            summary_obj = obj_check
                            break
                if summary_obj:
                    self.print_summary(summary_obj, output_file, dem_width, dem_height, final_vertices, elapsed_time)
            
            
            if elapsed_time < 60:
                time_str = f"{elapsed_time:.1f} seconds"
            elif elapsed_time < 3600:
                time_str = f"{int(elapsed_time // 60)}m {int(elapsed_time % 60)}s"
            else:
                time_str = f"{int(elapsed_time // 3600)}h {int((elapsed_time % 3600) // 60)}m"
            
            self._step(f"✓ SUCCESS! {os.path.basename(output_file) if output_file else 'exported'} ({time_str})")
            
            return {'FINISHED'}
            
        except Exception as e:
            import traceback
            self.report({'ERROR'}, f"Error: {str(e)}")
            print("\n" + "="*70)
            print("ERROR:")
            traceback.print_exc()
            print("="*70 + "\n")
            return {'CANCELLED'}
    
    def create_material(self, name, color):
        """Create a material with the given name and RGB color (0-1 range)"""
        mat = bpy.data.materials.get(name)
        if mat is None:
            mat = bpy.data.materials.new(name=name)
        mat.use_nodes = True
        
        # Get the principled BSDF node
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (color[0], color[1], color[2], 1.0)
        
        # Also set viewport display color for Solid shading mode
        mat.diffuse_color = (color[0], color[1], color[2], 1.0)
        
        return mat
    
    def assign_material(self, obj, material):
        """Assign a material to an object"""
        if obj is None:
            return
        
        # Clear existing materials
        obj.data.materials.clear()
        # Add the new material
        obj.data.materials.append(material)
        
        # Set object color for viewport solid mode with Object color option
        obj.color = material.diffuse_color
    
    def _level_bridge_decks(self, obj):
        """Make each bridge (a connected chain of edges) run straight from one
        end to the other instead of following the ground into the valley it
        crosses. Never lower than the ground under it."""
        import numpy as np
        me = obj.data
        n = len(me.vertices)
        if n < 2 or not len(me.edges):
            return
        M = np.array(obj.matrix_world)
        co = np.empty(n * 3); me.vertices.foreach_get("co", co); co = co.reshape(n, 3)
        w = co @ M[:3, :3].T + M[:3, 3]
        ed = np.empty(len(me.edges) * 2, dtype=np.int64); me.edges.foreach_get("vertices", ed)
        ed = ed.reshape(-1, 2)
        adj = [[] for _ in range(n)]
        for a_, b_ in ed:
            adj[a_].append(b_); adj[b_].append(a_)
        seen = np.zeros(n, dtype=bool)
        lifted = 0
        for start in range(n):
            if seen[start]:
                continue
            comp, stack = [], [start]
            seen[start] = True
            while stack:
                v = stack.pop(); comp.append(v)
                for u in adj[v]:
                    if not seen[u]:
                        seen[u] = True; stack.append(u)
            ends = [v for v in comp if len(adj[v]) == 1]
            if len(ends) < 2:
                continue
            E = w[ends, :2]
            d = ((E[:, None, :] - E[None, :, :]) ** 2).sum(-1)
            i, j = np.unravel_index(np.argmax(d), d.shape)
            pa, pb = w[ends[i]], w[ends[j]]
            seg = pb[:2] - pa[:2]
            L2 = float(seg @ seg)
            if L2 <= 0:
                continue
            idx = np.array(comp)
            t = np.clip(((w[idx, :2] - pa[:2]) @ seg) / L2, 0.0, 1.0)
            deck = pa[2] + t * (pb[2] - pa[2])
            newz = np.maximum(deck, w[idx, 2])
            lifted += int((newz > w[idx, 2] + 1e-9).sum())
            w[idx, 2] = newz
        Minv = np.linalg.inv(M)
        co = w @ Minv[:3, :3].T + Minv[:3, 3]
        me.vertices.foreach_set("co", co.ravel())
        me.update()
        print(f"  Bridge decks levelled ({lifted:,} points lifted off the ground)")

    def _lines_by_class(self, context, dem_obj, props, kind):
        """Roads, trails or streams with widths from their OSM class, and
        bridges with level decks.

        Roads: motorway/trunk/primary at Major Road Scale x Road Width,
        secondary/tertiary at Road Width, the rest at Minor Road Scale.
        Trails: tracks at Track Scale x Trail Width, paths at Trail Width.
        Streams: rivers and canals at River Scale x Stream Width.
        Bridges (a 'bridge' value, or 'layer' above 0) on roads and trails
        are built separately with level decks. The layer is split into one
        shapefile per group (records copied as they are) and each is built
        with its own width, then joined."""
        import tempfile, shutil
        shp = {"roads": props.road_shapefile, "trails": props.trail_shapefile,
               "streams": props.stream_shapefile}[kind]

        def build(path, width, bridges=False):
            pr = _Override(props, _flatten_bridges=bridges) if bridges else props
            if kind == "roads":
                return self.add_roads(context, dem_obj,
                                      _Override(pr, road_shapefile=path, road_width=width))
            if kind == "trails":
                return self.add_trails(context, dem_obj, pr, shapefile=path, width=width)
            return self.add_trails(context, dem_obj, pr, shapefile=path, width=width,
                                   height=props.stream_height, depth=props.stream_depth,
                                   feature_name="streams", object_name="Streams")

        base = {"roads": props.road_width, "trails": props.trail_width,
                "streams": props.stream_width}[kind]
        try:
            recs = _read_dbf(os.path.splitext(shp)[0] + ".dbf")
        except Exception:
            recs = None
        by_class = getattr(props, "width_by_class", True)
        level = getattr(props, "level_bridges", True) and kind != "streams"
        key_field = "waterway" if kind == "streams" else "highway"
        if not recs or (not by_class and not level) or \
                (key_field not in recs[0] and "bridge" not in recs[0] and "layer" not in recs[0]):
            return build(shp, base)

        def scale_of(r):
            h = (r.get(key_field) or "").lower()
            if not by_class:
                return "all", 1.0
            if kind == "roads":
                if h in ROAD_CLASSES_MAJOR:
                    return "major", props.road_major_scale
                if h in ROAD_CLASSES_MEDIUM:
                    return "medium", 1.0
                return "minor", props.road_minor_scale
            if kind == "trails":
                return ("tracks", props.trail_track_scale) if h in TRAIL_CLASSES_WIDE else ("paths", 1.0)
            return ("rivers", props.stream_river_scale) if h in STREAM_CLASSES_WIDE else ("streams", 1.0)

        def is_bridge(r):
            if not level:
                return False
            b = (r.get("bridge") or "").strip().lower()
            if b and b not in ("no", "0", "false", "f", "n"):
                return True
            lay = _attr_signed(r, "layer")
            return lay is not None and lay > 0

        groups = {}
        for i, r in enumerate(recs):
            g, sc = scale_of(r)
            br = is_bridge(r)
            groups.setdefault((g, br), [sc, []])[1].append(i)
        if len(groups) == 1:
            (g, br), (sc, _idx) = next(iter(groups.items()))
            if not br and abs(sc - 1.0) < 1e-9:
                return build(shp, base)
        tmp = tempfile.mkdtemp(prefix="demprint_")
        parts = []
        try:
            for (g, br), (scale, idx) in sorted(groups.items()):
                tag = g + ("_bridges" if br else "")
                sub = os.path.join(tmp, f"{kind}_{tag}.shp")
                _write_shp_subset(shp, sub, idx)
                w = base * scale
                print(f"  {kind.capitalize()} ({tag.replace('_', ', ')}): {len(idx)} feature(s) "
                      f"at {w:.2f} m wide")
                o = build(sub, w, bridges=br)
                if o is not None:
                    o.name = f"{kind}_{tag}"
                    parts.append(o)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if not parts:
            return None
        bpy.ops.object.select_all(action='DESELECT')
        for o in parts:
            o.select_set(True)
        context.view_layer.objects.active = parts[0]
        if len(parts) > 1:
            bpy.ops.object.join()
        obj = context.view_layer.objects.active
        obj.name = {"roads": "Roads", "trails": "Trails", "streams": "Streams"}[kind]
        return obj

    TILE_LAYER_PROPS = ("road_shapefile", "trail_shapefile", "stream_shapefile", "water_shapefile",
                        "building_shapefile", "runway_shapefile", "taxiway_shapefile")

    def _tile_layer_overrides(self, props):
        """Use this tile's own copy of each shapefile when there is one:
        <layer folder>/<tile name>/<layer file> (the QGIS plugin writes these
        with just the features that touch the tile). An existing tile folder
        without the layer means the tile has none of it."""
        if not getattr(props, "use_tile_layers", True):
            return {}
        stem = os.path.splitext(os.path.basename(props.dem_file))[0]
        out, used, none = {}, [], []
        for name in self.TILE_LAYER_PROPS:
            path = getattr(props, name, "")
            if not path:
                continue
            path = bpy.path.abspath(path)
            tdir = os.path.join(os.path.dirname(path), stem)
            if not os.path.isdir(tdir):
                continue
            tile_path = os.path.join(tdir, os.path.basename(path))
            if os.path.exists(tile_path) and _shp_feature_count(tile_path) > 0:
                out[name] = tile_path
                used.append(os.path.splitext(os.path.basename(path))[0])
            else:
                out[name] = ""
                none.append(os.path.splitext(os.path.basename(path))[0])
        if used:
            print(f"  Per-tile layers: {', '.join(used)}")
        if none:
            print(f"  Nothing on this tile in: {', '.join(none)}")
        return out

    def _stretch_to_tile_edges(self, dem_obj, props):
        """Stretch the terrain surface out to the DEM tile's true edges.

        BlenderGIS samples the DEM at pixel centres, so the mesh spans one
        pixel less than the tile (half a pixel short on every side) and
        neighbouring tiles end up one pixel apart. Scale x and y about the
        tile centre so the mesh covers the full tile; heights don't change.
        """
        import numpy as np
        try:
            hdr = read_geotiff_header(bpy.path.abspath(props.dem_file))
        except Exception:
            print("  Seams: not a GeoTIFF with georeferencing; tile left as imported")
            return
        if not hdr.get("sx"):
            print("  Seams: DEM has no pixel size; tile left as imported")
            return
        me = dem_obj.data
        n = len(me.vertices)
        co = np.empty(n * 3); me.vertices.foreach_get("co", co); co = co.reshape(n, 3)
        M = np.array(dem_obj.matrix_world)
        w = co @ M[:3, :3].T + M[:3, 3]
        lo, hi = w.min(axis=0), w.max(axis=0)
        fac = []
        for axis, npx, px in ((0, hdr["width"], hdr["sx"]), (1, hdr["height"], hdr["sy"])):
            span = hi[axis] - lo[axis]
            if abs(span - (npx - 1) * px) < 0.25 * px:
                fac.append(npx * px / span)
            else:
                fac.append(1.0)          # already full width (or an unexpected import)
        if fac == [1.0, 1.0]:
            print("  Seams: terrain already reaches the tile edges")
            return
        c = (lo + hi) / 2.0
        w[:, 0] = c[0] + (w[:, 0] - c[0]) * fac[0]
        w[:, 1] = c[1] + (w[:, 1] - c[1]) * fac[1]
        Minv = np.linalg.inv(M)
        co = w @ Minv[:3, :3].T + Minv[:3, 3]
        me.vertices.foreach_set("co", co.ravel())
        me.update()
        print(f"  Seams: stretched terrain {100 * (fac[0] - 1):.3f}% x {100 * (fac[1] - 1):.3f}% "
              f"to the tile's true edges ({hdr['width']} x {hdr['height']} px)")

    def _cleanup_bgis(self, props):
        """Delete this DEM's <name>_bgis.* copies once the mesh no longer needs
        them. BlenderGIS rewrites them on every import, so leftovers from
        earlier runs go too."""
        if not props.cleanup_bgis_files:
            return
        for f in sorted(_bgis_files_for(props.dem_file)):
            for img in list(bpy.data.images):
                if img.filepath and os.path.normcase(bpy.path.abspath(img.filepath)) == os.path.normcase(f) \
                        and img.users == 0:
                    bpy.data.images.remove(img)
            try:
                os.remove(f)
                print(f"  Removed BlenderGIS temp file {os.path.basename(f)}")
            except OSError as e:
                print(f"  Could not remove {os.path.basename(f)}: {e}")

    def import_dem(self, context, props):
        """Import DEM using BlenderGIS"""
        before = set(context.scene.objects)
        self._bgis_before = _bgis_files_for(props.dem_file)
        
        # Track the user's CRS for our own use (storing on scene so other methods see it)
        crs = props.raster_crs.strip()
        if crs:
            if crs.upper().startswith('EPSG:'):
                crs_normalized = f"EPSG:{crs[5:].strip()}"
            else:
                crs_normalized = f"EPSG:{crs}"
            # Store on scene so the CityJSON code path can pick it up
            context.scene["dem_to_3d_print_crs"] = crs_normalized
            print(f"  User-specified CRS: {crs_normalized}")
        
        # Try with rastCRS first (BlenderGIS only accepts EPSG:3857 or EPSG:4326 here)
        # If that fails, fall back to import without it.
        try:
            print("Importing DEM file with BlenderGIS...")
            
            # Build import kwargs
            import_kwargs = {
                'filepath': props.dem_file,
                'importMode': 'DEM',
                'subdivision': 'subsurf',
                'demInterpolation': bool(props.use_smooth_relief),
                'fillNodata': bool(props.fill_nodata),
            }
            
            # Only pass rastCRS to BlenderGIS if it's a value BlenderGIS accepts
            # (the operator's enum is restricted to EPSG:3857 and EPSG:4326)
            if crs and crs_normalized in ('EPSG:3857', 'EPSG:4326'):
                import_kwargs['rastCRS'] = crs_normalized
                print(f"  Passing rastCRS={crs_normalized} to BlenderGIS")
            elif crs:
                print(f"  Note: {crs_normalized} is not in BlenderGIS's accepted list")
                print(f"        ({crs_normalized} will still be used by our addon for projection math)")
                print(f"        DEM will import in its native projected coordinates")
            
            result = bpy.ops.importgis.georaster(**import_kwargs)
            
            if result != {'FINISHED'}:
                print(f"Import failed: {result}")
                return None
                
        except Exception as e:
            print(f"Import error: {str(e)}")
            return None
        
        after = set(context.scene.objects)
        new = after - before
        
        if len(new) == 0:
            return None
        
        dem_obj = list(new)[0]
        print(f"  Imported object: {dem_obj.name}")
        
        return dem_obj
    
    def set_subdivision_level(self, obj, levels):
        """Set subdivision level"""
        for mod in obj.modifiers:
            if mod.type == 'SUBSURF':
                mod.levels = levels
                mod.render_levels = levels
                print(f"✓ Updated subdivision: {levels} levels")
                return
        
        mod = obj.modifiers.new(name="Subdivision", type='SUBSURF')
        mod.levels = levels
        mod.render_levels = levels
        print(f"✓ Added subdivision: {levels} levels")
        
        bpy.context.view_layer.update()
    
    def apply_modifiers(self, obj):
        """Apply all modifiers"""
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        
        modifiers = list(obj.modifiers)
        total = len(modifiers)
        
        for i, mod in enumerate(modifiers):
            print(f"  Applying modifier {i+1}/{total}: {mod.name} ({mod.type})...")
            
            try:
                bpy.ops.object.modifier_apply(modifier=mod.name)
                bpy.context.view_layer.update()
                print(f"    ✓ Applied - {len(obj.data.vertices):,} vertices")
            except Exception as e:
                print(f"    ✗ Failed: {str(e)}")
                return False
        
        return True
    
    def extrude_base(self, obj, depth):
        """Extrude to create solid base"""
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, -depth)}
        )
        bpy.ops.object.mode_set(mode='OBJECT')
        print(f"✓ Base extruded: {depth:.1f} {self._unit_label}")
    
    def calculate_cut_elevation(self, obj, props):
        """Calculate cut elevation. Returns value in DEM native units.
        
        Note: props.cut_elevation is entered as an ABSOLUTE Z VALUE in DEM units,
        because it must be compared against the terrain's Z coordinates (which are
        always in the DEM's native units). This is different from `extrude_depth`,
        `road_width`, etc. which are entered in meters and need unit conversion.
        
        The "1 unit" safety margin in auto-mode stays in DEM units (~0.3m on ftUS
        DEMs — sufficient margin without creating visible artifacts).
        """
        min_z = getattr(self, "_terrain_min_z", None)
        if min_z is None:
            min_z = min((obj.matrix_world @ v.co).z for v in obj.data.vertices)
        if not props.auto_cut_elevation:
            return props.cut_elevation
        k = obj.dimensions.x / props.output_width   # DEM units per final mm
        margin = props.base_below_lowest * k
        shared = bpy.context.scene.get("dem_batch_cut_elevation")
        if shared is not None:
            cut = float(shared)
            print(f"  Using shared batch cut: {cut:.2f} {self._unit_label}")
            if min_z <= cut:
                print(f"  WARNING: this tile's lowest point ({min_z:.2f}) is at or below the "
                      f"shared cut. The scan missed it; raise Scan Detail and re-run. "
                      f"The low spot will be cut open.")
            elif min_z - cut < 0.5 * margin:
                print(f"  NOTE: base under this tile's lowest point is only "
                      f"{(min_z - cut)/k:.1f} mm (scan missed a low spot)")
            return cut
        return min_z - margin
    
    def cut_flat_bottom(self, obj, cut_elevation):
        """Boolean cut for flat bottom
        
        Creates a very tall cube that extends far below the cut elevation
        to ensure complete cutting regardless of terrain height.
        """
        bbox = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
        min_x = min(v.x for v in bbox)
        max_x = max(v.x for v in bbox)
        min_y = min(v.y for v in bbox)
        max_y = max(v.y for v in bbox)
        min_z = min(v.z for v in bbox)
        max_z = max(v.z for v in bbox)
        
        model_width = max(max_x - min_x, max_y - min_y)
        model_height = max_z - min_z
        
        # Make cutter much larger than model in all dimensions
        cutter_xy_size = model_width * 3
        # Cutter height needs to extend from well below cut_elevation to handle any terrain
        # Use 10x the model height or 50000m, whichever is larger
        cutter_z_size = max(model_height * 10, 50000)
        
        # Position cutter so its TOP is at cut_elevation
        cutter_z = cut_elevation - (cutter_z_size / 2)
        cutter_center_x = (min_x + max_x) / 2
        cutter_center_y = (min_y + max_y) / 2
        
        print(f"  Cutter: {cutter_xy_size:.0f}m x {cutter_xy_size:.0f}m x {cutter_z_size:.0f}m")
        print(f"  Cutter Z range: {cutter_z - cutter_z_size/2:.0f} to {cutter_z + cutter_z_size/2:.0f}")
        
        bpy.ops.mesh.primitive_cube_add(
            size=1,
            location=(cutter_center_x, cutter_center_y, cutter_z)
        )
        cutter = bpy.context.active_object
        cutter.name = "Bottom_Cutter"
        cutter.scale = (cutter_xy_size, cutter_xy_size, cutter_z_size)
        bpy.ops.object.transform_apply(scale=True)
        
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        
        bool_mod = obj.modifiers.new(name="Boolean_FlatBottom", type='BOOLEAN')
        bool_mod.operation = 'DIFFERENCE'
        bool_mod.object = cutter
        _set_bool_solver(bool_mod, 'EXACT')
        
        try:
            bpy.ops.object.modifier_apply(modifier=bool_mod.name)
        except:
            # Fallback to FAST solver
            bool_mod = obj.modifiers.new(name="Boolean_Retry", type='BOOLEAN')
            bool_mod.operation = 'DIFFERENCE'
            bool_mod.object = cutter
            _set_bool_solver(bool_mod, 'FLOAT')
            bpy.ops.object.modifier_apply(modifier=bool_mod.name)
        
        bpy.data.objects.remove(cutter, do_unlink=True)
        print(f"✓ Flat bottom at {cut_elevation:.2f} {self._unit_label}")
    
    def make_manifold(self, obj):
        """Fix non-manifold geometry for clean STL export"""
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Remove doubles/merge close vertices
        bpy.ops.mesh.remove_doubles(threshold=0.001)
        
        # Fill holes
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.mesh.select_non_manifold(extend=False)
        
        # Try to fill non-manifold edges
        try:
            bpy.ops.mesh.fill_holes(sides=0)
        except:
            pass
        
        # Delete loose geometry
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.delete_loose()
        
        # Recalculate normals
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.normals_make_consistent(inside=False)
        
        bpy.ops.object.mode_set(mode='OBJECT')
    
    def clip_to_boundary(self, context, dem_obj, props, building_obj=None, road_obj=None, trail_obj=None, labels_obj=None, water_obj=None):
        """Clip terrain and overlay objects to a polygon boundary shapefile.
        
        Uses Boolean INTERSECT to keep only the portion of the terrain (and overlays)
        that falls inside the boundary polygon. The boundary polygon is extruded into a
        tall solid volume before the boolean operation.
        
        Args:
            context: Blender context
            dem_obj: The terrain mesh object
            props: Addon properties
            building_obj: Optional buildings mesh
            road_obj: Optional roads mesh
            trail_obj: Optional trails mesh
            labels_obj: Optional road labels mesh
            water_obj: Optional water bodies mesh
        
        Returns:
            'INSIDE'  — tile is fully inside the boundary, no clipping needed
            'CLIPPED' — tile was partially outside and has been clipped
            'OUTSIDE' — tile is entirely outside the boundary
            'ERROR'   — something went wrong during the clip process
        """
        print("\n" + "-"*60)
        print("BOUNDARY CLIP")
        print("-"*60)
        print(f"  Boundary shapefile: {os.path.basename(props.boundary_shapefile)}")
        print(f"  Subdivision levels: {props.boundary_subdivisions}")
        
        dem_obj_name = dem_obj.name
        
        # Safety check: ensure terrain mesh has vertices
        if dem_obj is None or len(dem_obj.data.vertices) == 0:
            print("  ERROR: Terrain mesh has no vertices — cannot clip")
            print("  This usually means an earlier processing step (e.g. flat bottom cut) failed")
            return 'ERROR'
        
        # =====================================================================
        # STEP 1: Get terrain bounds
        # =====================================================================
        print("\n  [Step 1/8] Calculating terrain bounds...")
        terrain_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        terrain_min_x = min(v.x for v in terrain_bbox)
        terrain_max_x = max(v.x for v in terrain_bbox)
        terrain_min_y = min(v.y for v in terrain_bbox)
        terrain_max_y = max(v.y for v in terrain_bbox)
        terrain_min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        terrain_max_z = max((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        terrain_center_x = (terrain_min_x + terrain_max_x) / 2
        terrain_center_y = (terrain_min_y + terrain_max_y) / 2
        terrain_height_range = terrain_max_z - terrain_min_z
        
        print(f"    Terrain X: [{terrain_min_x:.1f}, {terrain_max_x:.1f}]")
        print(f"    Terrain Y: [{terrain_min_y:.1f}, {terrain_max_y:.1f}]")
        print(f"    Terrain Z: [{terrain_min_z:.1f}, {terrain_max_z:.1f}] (range: {terrain_height_range:.1f}m)")
        print(f"    Terrain center: ({terrain_center_x:.1f}, {terrain_center_y:.1f})")
        
        # =====================================================================
        # STEP 2: Import boundary shapefile
        # =====================================================================
        print("\n  [Step 2/8] Importing boundary shapefile...")
        
        before = set(context.scene.objects)
        imported = False
        
        # Method 1: Default import
        try:
            print("    Attempting default shapefile import...")
            result = _import_shapefile(props.boundary_shapefile)
            if result == {'FINISHED'}:
                imported = True
                print("    ✓ Default import succeeded")
        except Exception as e:
            print(f"    Default import failed: {str(e)[:100]}")
        
        # Method 2: EPSG:3857
        if not imported:
            try:
                print("    Attempting import with EPSG:3857...")
                result = bpy.ops.importgis.shapefile(
                    filepath=props.boundary_shapefile,
                    shpCRS='EPSG:3857',
                )
                if result == {'FINISHED'}:
                    imported = True
                    print("    ✓ EPSG:3857 import succeeded")
            except Exception as e:
                print(f"    EPSG:3857 import failed: {str(e)[:100]}")
        
        # Method 3: WGS84
        if not imported:
            try:
                print("    Attempting import with EPSG:4326...")
                result = bpy.ops.importgis.shapefile(
                    filepath=props.boundary_shapefile,
                    shpCRS='EPSG:4326',
                )
                if result == {'FINISHED'}:
                    imported = True
                    print("    ✓ EPSG:4326 import succeeded")
            except Exception as e:
                print(f"    EPSG:4326 import failed: {str(e)[:100]}")
        
        if not imported:
            print("    ERROR: Could not import boundary shapefile")
            print("    TIP: Ensure the shapefile has a valid .prj file")
            print("         Or reproject in QGIS to EPSG:3857 and try again")
            return 'ERROR'
        
        after = set(context.scene.objects)
        new_objs = list(after - before)
        
        if not new_objs:
            print("    ERROR: No objects imported from boundary shapefile")
            return 'ERROR'
        
        boundary_obj = new_objs[0]
        boundary_obj.name = "Boundary_Clip_Import"
        initial_verts = len(boundary_obj.data.vertices)
        initial_edges = len(boundary_obj.data.edges)
        initial_faces = len(boundary_obj.data.polygons)
        
        print(f"    Imported: {initial_verts:,} vertices, {initial_edges:,} edges, {initial_faces:,} faces")
        
        if initial_verts == 0:
            print("    ERROR: Boundary shapefile has no vertices")
            bpy.data.objects.remove(boundary_obj, do_unlink=True)
            return 'ERROR'
        
        # Check boundary bounds
        bnd_bbox = [boundary_obj.matrix_world @ Vector(corner) for corner in boundary_obj.bound_box]
        bnd_min_x = min(v.x for v in bnd_bbox)
        bnd_max_x = max(v.x for v in bnd_bbox)
        bnd_min_y = min(v.y for v in bnd_bbox)
        bnd_max_y = max(v.y for v in bnd_bbox)
        
        print(f"    Boundary X: [{bnd_min_x:.1f}, {bnd_max_x:.1f}]")
        print(f"    Boundary Y: [{bnd_min_y:.1f}, {bnd_max_y:.1f}]")
        
        # =====================================================================
        # STEP 3: Check overlap between terrain and boundary
        # =====================================================================
        print("\n  [Step 3/8] Checking terrain/boundary overlap...")
        
        # Check if bounding boxes overlap at all
        x_overlap = terrain_min_x < bnd_max_x and terrain_max_x > bnd_min_x
        y_overlap = terrain_min_y < bnd_max_y and terrain_max_y > bnd_min_y
        
        if not x_overlap or not y_overlap:
            print("    Bounding boxes DO NOT overlap — tile is entirely outside the boundary")
            bpy.data.objects.remove(boundary_obj, do_unlink=True)
            return 'OUTSIDE'
        
        # Check if terrain is fully inside boundary bounding box
        # (not a perfect check since boundary is a polygon, but a good heuristic)
        terrain_inside_bbox = (bnd_min_x <= terrain_min_x and bnd_max_x >= terrain_max_x and
                               bnd_min_y <= terrain_min_y and bnd_max_y >= terrain_max_y)
        
        if terrain_inside_bbox:
            print("    Terrain bounding box is fully inside boundary bounding box")
            print("    Performing detailed point-in-polygon check...")
            
            # Sample terrain corner points and check if they're inside the boundary polygon
            # using a 2D raycasting approach on the boundary mesh
            test_points = [
                (terrain_min_x, terrain_min_y),  # SW corner
                (terrain_max_x, terrain_min_y),  # SE corner
                (terrain_min_x, terrain_max_y),  # NW corner
                (terrain_max_x, terrain_max_y),  # NE corner
                (terrain_center_x, terrain_center_y),  # Center
            ]
            
            # Use the boundary mesh edges to check if points are inside polygon
            all_inside = self._check_points_inside_boundary_mesh(boundary_obj, test_points)
            
            if all_inside:
                print("    ✓ All terrain corners and center are inside the boundary polygon")
                print("    Tile is fully inside the boundary — no clipping needed")
                bpy.data.objects.remove(boundary_obj, do_unlink=True)
                return 'INSIDE'
            else:
                print("    Some terrain points are outside the boundary polygon — clipping required")
        else:
            print("    Terrain extends beyond boundary bounding box — clipping required")
        
        # =====================================================================
        # STEP 4: Prepare boundary mesh — separate islands, fill, subdivide,
        #         extrude each into a solid, then UNION into one clip volume.
        #
        # This handles BOTH disconnected polygons (Ft Carson + Cheyenne Mtn)
        # AND overlapping/intersecting polygons cleanly.
        # =====================================================================
        print("\n  [Step 4/8] Preparing boundary mesh...")
        
        # Flatten all boundary vertices to Z=0 (we only care about the XY shape)
        bpy.context.view_layer.objects.active = boundary_obj
        bpy.ops.object.select_all(action='DESELECT')
        boundary_obj.select_set(True)
        
        mesh = boundary_obj.data
        for vert in mesh.vertices:
            vert.co.z = 0.0
        mesh.update()
        print(f"    Flattened boundary vertices to Z=0")
        
        # Clean up before fill
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.remove_doubles(threshold=0.1)
        bpy.ops.object.mode_set(mode='OBJECT')
        
        # Calculate extrusion parameters now (used per-island later)
        z_margin = max(terrain_height_range * 2, 10000)
        extrude_bottom = terrain_min_z - z_margin
        extrude_top = terrain_max_z + z_margin
        extrude_total = extrude_top - extrude_bottom
        subdiv_levels = props.boundary_subdivisions
        
        already_has_faces = len(mesh.polygons) > 0
        
        if already_has_faces:
            print(f"    Boundary already has {len(mesh.polygons):,} faces")
        else:
            print(f"    Boundary has no faces — will fill from {len(mesh.edges):,} edges")
        
        # ---------------------------------------------------------------
        # Separate into individual polygon islands so we can process each
        # independently. This prevents fill() from bridging disconnected
        # polygons AND allows us to union overlapping ones cleanly.
        # ---------------------------------------------------------------
        bpy.context.view_layer.objects.active = boundary_obj
        bpy.ops.object.select_all(action='DESELECT')
        boundary_obj.select_set(True)
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.separate(type='LOOSE')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        # Collect all boundary island objects
        island_objects = [obj for obj in context.scene.objects
                          if obj.name.startswith("Boundary_Clip_Import")]
        
        if not island_objects:
            island_objects = [boundary_obj]
        
        print(f"    Found {len(island_objects)} polygon island(s)")
        
        # ---------------------------------------------------------------
        # Process each island: fill faces (if needed) → subdivide → extrude
        # into a watertight solid column
        # ---------------------------------------------------------------
        print(f"\n  [Step 5/8] Building solid clip volumes per island...")
        print(f"    Subdivision levels: {subdiv_levels}")
        print(f"    Clip volume Z: [{extrude_bottom:.1f}, {extrude_top:.1f}] (height: {extrude_total:.1f}m)")
        
        solid_objects = []   # Successfully extruded island solids
        islands_skipped = 0
        
        for i, island_obj in enumerate(island_objects):
            island_verts = len(island_obj.data.vertices)
            island_edges = len(island_obj.data.edges)
            island_faces = len(island_obj.data.polygons)
            
            print(f"\n    Island {i+1}/{len(island_objects)}: '{island_obj.name}' — "
                  f"{island_verts:,} verts, {island_edges:,} edges, {island_faces:,} faces")
            
            if island_verts < 3:
                print(f"      Skipping (too few vertices)")
                islands_skipped += 1
                bpy.data.objects.remove(island_obj, do_unlink=True)
                continue
            
            bpy.context.view_layer.objects.active = island_obj
            bpy.ops.object.select_all(action='DESELECT')
            island_obj.select_set(True)
            
            # --- Fill faces if needed ---
            if island_faces == 0:
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.select_all(action='SELECT')
                
                filled = False
                try:
                    bpy.ops.mesh.fill()
                    filled = True
                    print(f"      ✓ fill() succeeded")
                except Exception as e:
                    print(f"      fill() failed: {e}")
                
                if not filled:
                    try:
                        bpy.ops.mesh.select_all(action='SELECT')
                        bpy.ops.mesh.edge_face_add()
                        filled = True
                        print(f"      ✓ edge_face_add() succeeded")
                    except Exception as e2:
                        print(f"      edge_face_add() failed: {e2}")
                
                if filled:
                    try:
                        bpy.ops.mesh.select_all(action='SELECT')
                        bpy.ops.mesh.beautify_fill()
                    except:
                        pass
                
                bpy.ops.object.mode_set(mode='OBJECT')
                
                island_faces = len(island_obj.data.polygons)
                if island_faces == 0:
                    print(f"      WARNING: Could not create faces — skipping island")
                    islands_skipped += 1
                    bpy.data.objects.remove(island_obj, do_unlink=True)
                    continue
                
                print(f"      Filled: {island_faces:,} faces")
            
            # --- Subdivide ---
            if subdiv_levels > 0:
                pre_v = len(island_obj.data.vertices)
                subsurf = island_obj.modifiers.new(name="Subdivide_Island", type='SUBSURF')
                subsurf.subdivision_type = 'SIMPLE'
                subsurf.levels = subdiv_levels
                subsurf.render_levels = subdiv_levels
                try:
                    bpy.ops.object.modifier_apply(modifier=subsurf.name)
                    post_v = len(island_obj.data.vertices)
                    print(f"      Subdivided: {pre_v:,} → {post_v:,} verts")
                except Exception as e:
                    print(f"      WARNING: Subdivision failed: {e}")
            
            # --- Extrude into solid column ---
            # Move all vertices to the bottom Z plane
            for vert in island_obj.data.vertices:
                vert.co.z = extrude_bottom
            island_obj.data.update()
            
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.extrude_region_move(
                TRANSFORM_OT_translate={"value": (0, 0, extrude_total)}
            )
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.remove_doubles(threshold=0.01)
            bpy.ops.mesh.normals_make_consistent(inside=False)
            bpy.ops.object.mode_set(mode='OBJECT')
            
            solid_verts = len(island_obj.data.vertices)
            solid_faces = len(island_obj.data.polygons)
            print(f"      Extruded solid: {solid_verts:,} verts, {solid_faces:,} faces")
            
            solid_objects.append(island_obj)
        
        # ---------------------------------------------------------------
        # Check we have at least one valid solid
        # ---------------------------------------------------------------
        if not solid_objects:
            print("\n    ERROR: No valid polygon islands could be processed")
            print("    TIP: Ensure boundary shapefile contains closed polygon(s)")
            # Clean up any remaining island objects
            for obj in island_objects:
                if obj.name in bpy.data.objects:
                    bpy.data.objects.remove(obj, do_unlink=True)
            return 'ERROR'
        
        print(f"\n    Solid volumes built: {len(solid_objects)}, skipped: {islands_skipped}")
        
        # ---------------------------------------------------------------
        # STEP 6 + 7: Clip terrain (and overlays) per island.
        #
        # We CANNOT join multi-body solids into one clip volume —
        # Blender's EXACT INTERSECT solver returns the clip volume
        # geometry instead of the clipped terrain when the operand
        # contains multiple bodies.
        #
        # Instead: for each island solid, DUPLICATE the terrain,
        # INTERSECT the duplicate with that single solid, and collect
        # the resulting terrain pieces. Then join them.
        # ---------------------------------------------------------------
        print(f"\n  [Step 6/8] Clipping terrain per island (INTERSECT)...")
        
        dem_obj = bpy.data.objects.get(dem_obj_name)
        pre_verts = len(dem_obj.data.vertices)
        
        terrain_pieces = []
        
        for i, island_solid in enumerate(solid_objects):
            island_name = island_solid.name
            island_verts = len(island_solid.data.vertices)
            
            print(f"\n    Island {i+1}/{len(solid_objects)}: {island_name} ({island_verts:,} verts)")
            
            # Duplicate the original terrain
            bpy.ops.object.select_all(action='DESELECT')
            dem_obj = bpy.data.objects.get(dem_obj_name)
            dem_obj.select_set(True)
            bpy.context.view_layer.objects.active = dem_obj
            bpy.ops.object.duplicate()
            terrain_copy = bpy.context.active_object
            terrain_copy.name = f"Terrain_Clip_{i+1}"
            
            print(f"      Duplicated terrain: {len(terrain_copy.data.vertices):,} verts")
            
            # Boolean INTERSECT this copy with the island solid
            bpy.context.view_layer.objects.active = terrain_copy
            bpy.ops.object.select_all(action='DESELECT')
            terrain_copy.select_set(True)
            
            bool_mod = terrain_copy.modifiers.new(
                name=f"Boolean_Clip_{i+1}", type='BOOLEAN')
            bool_mod.operation = 'INTERSECT'
            bool_mod.object = island_solid
            _set_bool_solver(bool_mod, 'EXACT')
            
            clip_ok = False
            try:
                bpy.ops.object.modifier_apply(modifier=bool_mod.name)
                clip_ok = True
                print(f"      ✓ EXACT intersect succeeded")
            except Exception as e:
                print(f"      EXACT failed: {e}")
                try:
                    bool_mod2 = terrain_copy.modifiers.new(
                        name=f"Boolean_Clip_{i+1}_retry", type='BOOLEAN')
                    bool_mod2.operation = 'INTERSECT'
                    bool_mod2.object = island_solid
                    _set_bool_solver(bool_mod2, 'FLOAT')
                    bpy.ops.object.modifier_apply(modifier=bool_mod2.name)
                    clip_ok = True
                    print(f"      ✓ FAST intersect succeeded")
                except Exception as e2:
                    print(f"      FAST also failed: {e2}")
            
            post_verts = len(terrain_copy.data.vertices)
            
            if clip_ok and post_verts > 0:
                terrain_pieces.append(terrain_copy)
                print(f"      Result: {post_verts:,} verts")
            else:
                print(f"      No terrain in this island — removing")
                bpy.data.objects.remove(terrain_copy, do_unlink=True)
        
        print(f"\n    Terrain pieces clipped: {len(terrain_pieces)}/{len(solid_objects)}")
        
        if not terrain_pieces:
            print("    ERROR: No terrain survived any island clip")
            # Clean up
            for s in solid_objects:
                if s.name in bpy.data.objects:
                    bpy.data.objects.remove(s, do_unlink=True)
            return 'OUTSIDE'
        
        # Delete original terrain
        dem_obj = bpy.data.objects.get(dem_obj_name)
        if dem_obj:
            bpy.data.objects.remove(dem_obj, do_unlink=True)
        
        # Join all terrain pieces into one object with the original name
        if len(terrain_pieces) == 1:
            terrain_pieces[0].name = dem_obj_name
        else:
            bpy.ops.object.select_all(action='DESELECT')
            for piece in terrain_pieces:
                piece.select_set(True)
            bpy.context.view_layer.objects.active = terrain_pieces[0]
            bpy.ops.object.join()
            bpy.context.active_object.name = dem_obj_name
        
        dem_obj = bpy.data.objects.get(dem_obj_name)
        post_verts = len(dem_obj.data.vertices)
        print(f"    Joined terrain: {post_verts:,} verts (from {pre_verts:,})")
        
        # =====================================================================
        # STEP 7: Clip overlay objects per island
        # =====================================================================
        print(f"\n  [Step 7/8] Clipping overlay objects to boundary...")
        
        overlay_objects = [
            (building_obj, "Buildings"),
            (road_obj, "Roads"),
            (trail_obj, "Trails"),
            (labels_obj, "Road labels"),
            (water_obj, "Water bodies"),
        ]
        
        clipped_overlays = 0
        for overlay, name in overlay_objects:
            if overlay is None:
                continue
            if overlay.name not in bpy.data.objects:
                print(f"    {name}: object no longer exists — skipping")
                continue
            if len(overlay.data.vertices) == 0:
                print(f"    {name}: no vertices — skipping")
                continue
            
            print(f"    Clipping {name}...")
            overlay_name = overlay.name
            pre = len(overlay.data.vertices)
            
            overlay_pieces = []
            for i, island_solid in enumerate(solid_objects):
                if island_solid.name not in bpy.data.objects:
                    continue
                
                # Duplicate overlay
                bpy.ops.object.select_all(action='DESELECT')
                overlay = bpy.data.objects.get(overlay_name)
                if overlay is None:
                    break
                overlay.select_set(True)
                bpy.context.view_layer.objects.active = overlay
                bpy.ops.object.duplicate()
                overlay_copy = bpy.context.active_object
                overlay_copy.name = f"{name}_Clip_{i+1}"
                
                bpy.context.view_layer.objects.active = overlay_copy
                bpy.ops.object.select_all(action='DESELECT')
                overlay_copy.select_set(True)
                
                bool_mod = overlay_copy.modifiers.new(
                    name=f"Boolean_Clip_{name}_{i+1}", type='BOOLEAN')
                bool_mod.operation = 'INTERSECT'
                bool_mod.object = island_solid
                _set_bool_solver(bool_mod, 'EXACT')
                
                try:
                    bpy.ops.object.modifier_apply(modifier=bool_mod.name)
                    if len(overlay_copy.data.vertices) > 0:
                        overlay_pieces.append(overlay_copy)
                    else:
                        bpy.data.objects.remove(overlay_copy, do_unlink=True)
                except Exception as e:
                    # Try FAST
                    try:
                        bool_mod2 = overlay_copy.modifiers.new(
                            name=f"Boolean_Clip_{name}_{i+1}_retry", type='BOOLEAN')
                        bool_mod2.operation = 'INTERSECT'
                        bool_mod2.object = island_solid
                        _set_bool_solver(bool_mod2, 'FLOAT')
                        bpy.ops.object.modifier_apply(modifier=bool_mod2.name)
                        if len(overlay_copy.data.vertices) > 0:
                            overlay_pieces.append(overlay_copy)
                        else:
                            bpy.data.objects.remove(overlay_copy, do_unlink=True)
                    except:
                        bpy.data.objects.remove(overlay_copy, do_unlink=True)
            
            # Delete original overlay, join pieces with original name
            overlay = bpy.data.objects.get(overlay_name)
            if overlay:
                bpy.data.objects.remove(overlay, do_unlink=True)
            
            if overlay_pieces:
                if len(overlay_pieces) == 1:
                    overlay_pieces[0].name = overlay_name
                else:
                    bpy.ops.object.select_all(action='DESELECT')
                    for piece in overlay_pieces:
                        piece.select_set(True)
                    bpy.context.view_layer.objects.active = overlay_pieces[0]
                    bpy.ops.object.join()
                    bpy.context.active_object.name = overlay_name
                
                post = len(bpy.data.objects[overlay_name].data.vertices)
                print(f"      ✓ {name} clipped: {pre:,} → {post:,} vertices ({len(overlay_pieces)} piece(s))")
                clipped_overlays += 1
            else:
                print(f"      {name}: no geometry inside boundary")
        
        if clipped_overlays > 0:
            print(f"    Clipped {clipped_overlays} overlay object(s)")
        else:
            print(f"    No overlay objects to clip")
        
        # =====================================================================
        # STEP 8: Clean up island solids
        # =====================================================================
        print(f"\n  [Step 8/8] Cleaning up...")
        for s in solid_objects:
            if s.name in bpy.data.objects:
                bpy.data.objects.remove(s, do_unlink=True)
        print(f"    Removed {len(solid_objects)} clip volume(s)")
        
        # Final verification
        dem_obj = bpy.data.objects.get(dem_obj_name)
        final_verts = len(dem_obj.data.vertices)
        final_faces = len(dem_obj.data.polygons)
        
        print(f"\n  " + "-"*60)
        print(f"  BOUNDARY CLIP COMPLETE")
        print(f"  Terrain: {final_verts:,} vertices, {final_faces:,} faces")
        
        # Report new terrain dimensions
        new_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        new_min_x = min(v.x for v in new_bbox)
        new_max_x = max(v.x for v in new_bbox)
        new_min_y = min(v.y for v in new_bbox)
        new_max_y = max(v.y for v in new_bbox)
        print(f"  New terrain extent: X[{new_min_x:.1f}, {new_max_x:.1f}] Y[{new_min_y:.1f}, {new_max_y:.1f}]")
        print(f"  " + "-"*60 + "\n")
        
        return 'CLIPPED'
    
    def _check_points_inside_boundary_mesh(self, boundary_obj, test_points):
        """Check if all 2D test points are inside the boundary polygon mesh.
        
        Uses a simple 2D ray casting algorithm (even-odd rule) against the
        boundary mesh edges projected onto the XY plane.
        
        Args:
            boundary_obj: The boundary mesh object (flat at Z=0 or similar)
            test_points: List of (x, y) tuples to test
        
        Returns:
            True if ALL points are inside the polygon, False otherwise
        """
        mesh = boundary_obj.data
        world_matrix = boundary_obj.matrix_world
        
        # Collect all edges as 2D line segments
        edges_2d = []
        for edge in mesh.edges:
            v0 = world_matrix @ mesh.vertices[edge.vertices[0]].co
            v1 = world_matrix @ mesh.vertices[edge.vertices[1]].co
            edges_2d.append(((v0.x, v0.y), (v1.x, v1.y)))
        
        if not edges_2d:
            print("      WARNING: No edges in boundary mesh for point-in-polygon test")
            return False
        
        for px, py in test_points:
            crossings = 0
            for (x0, y0), (x1, y1) in edges_2d:
                # Ray casting: count crossings of a ray from (px, py) going +X
                if (y0 <= py < y1) or (y1 <= py < y0):
                    # Compute X coordinate of intersection
                    if y1 != y0:
                        t = (py - y0) / (y1 - y0)
                        x_intersect = x0 + t * (x1 - x0)
                        if x_intersect > px:
                            crossings += 1
            
            inside = (crossings % 2) == 1
            if not inside:
                print(f"      Point ({px:.1f}, {py:.1f}) is OUTSIDE the boundary")
                return False
        
        return True
    
    def add_buildings(self, context, dem_obj, props):
        """Import building footprints from a shapefile and build them as
        flat-roofed prisms on the terrain; see _build_buildings()."""
        print(f"  Importing buildings from: {os.path.basename(props.building_shapefile)}")
        
        before = set(context.scene.objects)
        imported = False
        
        # Method 1: Try importing with default settings
        try:
            result = _import_shapefile(props.building_shapefile)
            if result == {'FINISHED'}:
                imported = True
        except Exception as e:
            print(f"  Standard import failed: {str(e)[:100]}")
        
        # Method 2: Try with explicit CRS settings if first attempt failed
        if not imported:
            print("  Attempting import with explicit CRS (EPSG:3857)...")
            try:
                # Try setting both source and target CRS to same value to skip reprojection
                result = bpy.ops.importgis.shapefile(
                    filepath=props.building_shapefile,
                    shpCRS='EPSG:3857',  # Assume source is EPSG:3857
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:3857 import failed: {str(e)[:100]}")
        
        # Method 3: Try with WGS84
        if not imported:
            print("  Attempting import with EPSG:4326 (WGS84)...")
            try:
                result = bpy.ops.importgis.shapefile(
                    filepath=props.building_shapefile,
                    shpCRS='EPSG:4326',
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:4326 import failed: {str(e)[:100]}")
        
        # Method 4: Try direct geometry import using pyshp if BlenderGIS fails
        if not imported:
            print("  Attempting direct shapefile read...")
            try:
                imported = self.import_shapefile_direct(context, props.building_shapefile)
            except Exception as e:
                print(f"  Direct import failed: {str(e)[:100]}")
        
        if not imported:
            print("  ERROR: Could not import shapefile")
            print("  TIP: Fix the shapefile's .prj file in QGIS:")
            print("       1. Open shapefile in QGIS")
            print("       2. Right-click layer → Export → Save Features As")
            print("       3. Set CRS to EPSG:3857")
            print("       4. Save as new shapefile")
            return None
        
        after = set(context.scene.objects)
        new_objs = list(after - before)
        
        if not new_objs:
            print("  No objects imported from shapefile")
            return None
        
        return self._build_buildings(context, dem_obj, props, new_objs)
    
    def add_water_bodies(self, context, dem_obj, props):
        """Import water polygons (lakes, ponds, rivers mapped as areas) from a
        shapefile and build them on the terrain; see _build_water()."""
        print(f"  Importing water bodies from: {os.path.basename(props.water_shapefile)}")
        
        before = set(context.scene.objects)
        imported = False
        
        # Method 1: Try importing with default settings
        try:
            result = _import_shapefile(props.water_shapefile)
            if result == {'FINISHED'}:
                imported = True
        except Exception as e:
            print(f"  Standard import failed: {str(e)[:100]}")
        
        # Method 2: Try with explicit CRS settings if first attempt failed
        if not imported:
            print("  Attempting import with explicit CRS (EPSG:3857)...")
            try:
                result = bpy.ops.importgis.shapefile(
                    filepath=props.water_shapefile,
                    shpCRS='EPSG:3857',
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:3857 import failed: {str(e)[:100]}")
        
        # Method 3: Try with WGS84
        if not imported:
            print("  Attempting import with EPSG:4326 (WGS84)...")
            try:
                result = bpy.ops.importgis.shapefile(
                    filepath=props.water_shapefile,
                    shpCRS='EPSG:4326',
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:4326 import failed: {str(e)[:100]}")
        
        # Method 4: Try direct geometry import
        if not imported:
            print("  Attempting direct shapefile read...")
            try:
                imported = self.import_shapefile_direct(context, props.water_shapefile)
            except Exception as e:
                print(f"  Direct import failed: {str(e)[:100]}")
        
        if not imported:
            print("  ERROR: Could not import water shapefile")
            print("  TIP: Fix the shapefile's .prj file in QGIS:")
            print("       1. Open shapefile in QGIS")
            print("       2. Right-click layer → Export → Save Features As")
            print("       3. Set CRS to match your DEM's CRS")
            print("       4. Save as new shapefile")
            return None
        
        after = set(context.scene.objects)
        new_objs = list(after - before)
        
        if not new_objs:
            print("  No objects imported from water shapefile")
            return None
        
        return self._build_water(context, dem_obj, props, new_objs)
    
    def _tile_frame(self, dem_obj, props):
        mw = dem_obj.matrix_world
        bb = [mw @ Vector(c) for c in dem_obj.bound_box]
        f = dict(min_x=min(v.x for v in bb), max_x=max(v.x for v in bb),
                 min_y=min(v.y for v in bb), max_y=max(v.y for v in bb),
                 top_z=max(v.z for v in bb), base_z=min(v.z for v in bb))
        f["k"] = (f["max_x"] - f["min_x"]) / props.output_width   # DEM units per print mm
        return f

    def _terrain_sampler(self, context, dem_obj, fr):
        """Function (x, y) -> terrain surface z (nan off the terrain)."""
        from mathutils.bvhtree import BVHTree
        mw = dem_obj.matrix_world
        bvh = BVHTree.FromObject(dem_obj, context.evaluated_depsgraph_get())
        inv = mw.inverted()
        ray_dir = (inv.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        ray_z = fr["top_z"] + 10.0 * fr["k"]
        tiny = 0.01 * fr["k"]

        def sample(x, y):
            x = min(max(x, fr["min_x"] + tiny), fr["max_x"] - tiny)
            y = min(max(y, fr["min_y"] + tiny), fr["max_y"] - tiny)
            hit, _n, _f, _d = bvh.ray_cast(inv @ Vector((x, y, ray_z)), ray_dir)
            return float("nan") if hit is None else (mw @ hit).z
        return sample

    def _import_polygons(self, context, shp_path, imported_objs, fr):
        """Polygons near this tile from a BlenderGIS shapefile import:
        a list of dict(outer, holes, attrs), coordinates in Blender units.

        BlenderGIS gives one face per ring (holes included) and drops the
        attribute table. Faces are matched back to their records (in order,
        or by position when the order doesn't fit) so each polygon gets its
        fields; holes are rings inside an odd number of other rings of the
        same feature (ring direction isn't trusted: QGIS writes some outer
        rings the "wrong" way round)."""
        import numpy as np
        faces = []        # (ring array, loop count)
        for o in imported_objs:
            if o.type == 'MESH':
                mwo = o.matrix_world
                verts = o.data.vertices
                for poly in o.data.polygons:
                    pts = []
                    for vi in poly.vertices:
                        q = mwo @ verts[vi].co
                        if not pts or abs(q.x - pts[-1][0]) + abs(q.y - pts[-1][1]) > 1e-9:
                            pts.append((q.x, q.y))
                    if len(pts) > 3 and abs(pts[0][0] - pts[-1][0]) + abs(pts[0][1] - pts[-1][1]) < 1e-9:
                        pts.pop()
                    faces.append((np.array(pts) if len(pts) >= 3 else None, poly.loop_total))
            me = o.data if o.type == 'MESH' else None
            bpy.data.objects.remove(o, do_unlink=True)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)

        # --- faces -> records
        recs, face_rec = None, None
        try:
            meta = _read_shp_meta(shp_path)
            dbf = os.path.splitext(shp_path)[0] + ".dbf"
            recs = _read_dbf(dbf) if os.path.exists(dbf) else None
        except Exception as e:
            print(f"  Could not read the shapefile's attribute table: {e}")
            meta = None
        if meta is not None and recs is not None:
            expected = [(ri, n - 1) for ri, (bb, parts) in enumerate(meta) for n in parts if n - 1 >= 3]
            if len(expected) == len(faces) and \
                    sum(1 for (ri, n), (_r, lt) in zip(expected, faces) if n == lt) >= 0.9 * len(faces):
                face_rec = [ri for ri, _n in expected]
            else:
                # by position: the record whose bounding box holds the ring
                ox, oy = _geoscn_origin(context.scene)
                boxes = [(i, bb) for i, (bb, _p) in enumerate(meta) if bb]
                face_rec, hits = [], 0
                for ring, _lt in faces:
                    if ring is None:
                        face_rec.append(None); continue
                    cx = float(ring[:, 0].mean()) + ox; cy = float(ring[:, 1].mean()) + oy
                    cand = [(abs((bb[2] - bb[0]) * (bb[3] - bb[1])), i) for i, bb in boxes
                            if bb[0] <= cx <= bb[2] and bb[1] <= cy <= bb[3]]
                    face_rec.append(min(cand)[1] if cand else None)
                    hits += bool(cand)
                if hits < 0.9 * max(len(faces), 1):
                    face_rec = None
            if face_rec is None:
                print("  Attribute table could not be matched to the shapes; using default settings")

        rings = [r for r, _lt in faces]
        rrec = face_rec if face_rec is not None else [None] * len(faces)
        keep = [i for i, r in enumerate(rings) if r is not None]
        if not keep:
            return []

        def ring_area(r):
            x, y = r[:, 0], r[:, 1]
            return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))

        def inside(pt, r):
            x, y = r[:, 0], r[:, 1]
            x2, y2 = np.roll(x, -1), np.roll(y, -1)
            cross = (y > pt[1]) != (y2 > pt[1])
            with np.errstate(divide='ignore', invalid='ignore'):
                xi = x + (pt[1] - y) * (x2 - x) / (y2 - y)
            return int(np.count_nonzero(cross & (pt[0] < xi))) % 2 == 1

        boxes = {i: (rings[i][:, 0].min(), rings[i][:, 0].max(), rings[i][:, 1].min(), rings[i][:, 1].max())
                 for i in keep}
        areas = {i: abs(ring_area(rings[i])) for i in keep}
        margin = 2.0 * fr["k"]
        near = [i for i in keep if boxes[i][1] >= fr["min_x"] - margin and boxes[i][0] <= fr["max_x"] + margin
                and boxes[i][3] >= fr["min_y"] - margin and boxes[i][2] <= fr["max_y"] + margin]
        depth, parent = {}, {}
        for i in near:
            pt = rings[i][0]
            cont = [j for j in near if j != i and areas[j] > areas[i] and
                    (face_rec is None or rrec[j] == rrec[i]) and
                    boxes[j][0] <= boxes[i][0] and boxes[j][1] >= boxes[i][1] and
                    boxes[j][2] <= boxes[i][2] and boxes[j][3] >= boxes[i][3] and inside(pt, rings[j])]
            depth[i] = len(cont)
            if cont:
                parent[i] = min(cont, key=lambda j: areas[j])
        polys = {i: dict(outer=rings[i], holes=[], box=boxes[i],
                         attrs=(recs[rrec[i]] if (recs is not None and rrec[i] is not None
                                                  and rrec[i] < len(recs)) else None))
                 for i in near if depth[i] % 2 == 0}
        for i in near:
            if depth[i] % 2 == 1 and parent.get(i) in polys:
                polys[parent[i]]["holes"].append(rings[i])
        return list(polys.values())

    def _prism_mesh(self, name, polys, z_lo, z_hi):
        """One mesh of vertical prisms (polygons with their holes)."""
        import numpy as np
        from mathutils.geometry import tessellate_polygon
        V, F = [], []
        for pg in polys:
            loops = [pg["outer"]] + pg["holes"]
            flat = np.concatenate(loops)
            lo = pg.get("z_lo", z_lo); hi = pg.get("z_hi", z_hi)
            try:
                tris = tessellate_polygon([[Vector((q[0], q[1], 0.0)) for q in lp] for lp in loops])
            except Exception as e:
                print(f"  Polygon skipped (could not triangulate: {e})")
                continue
            if not tris:
                continue
            base = len(V); npt = len(flat)
            V += [(q[0], q[1], hi) for q in flat] + [(q[0], q[1], lo) for q in flat]
            for t in tris:
                F.append((base + t[0], base + t[1], base + t[2]))
                F.append((base + npt + t[2], base + npt + t[1], base + npt + t[0]))
            off = 0
            for lp in loops:
                m = len(lp)
                for q in range(m):
                    a_, b_ = base + off + q, base + off + (q + 1) % m
                    F.append((a_, b_, b_ + npt, a_ + npt))
                off += m
        if not F:
            return None
        bm = bmesh.new()
        bv = [bm.verts.new(v) for v in V]
        for f in F:
            try:
                bm.faces.new([bv[i] for i in f])
            except ValueError:
                pass
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me); bm.free()
        return me

    @staticmethod
    def _rasterize(poly, X, Y):
        """Boolean mask of grid points inside a polygon's outer ring."""
        import numpy as np
        r = poly["outer"]
        x, y = r[:, 0], r[:, 1]
        x2, y2 = np.roll(x, -1), np.roll(y, -1)
        Px, Py = X.ravel(), Y.ravel()
        res = np.zeros(Px.shape, dtype=bool)
        for k in range(len(x)):
            if y[k] == y2[k]:
                continue
            c = (y[k] > Py) != (y2[k] > Py)
            xi = x[k] + (Py - y[k]) * (x2[k] - x[k]) / (y2[k] - y[k])
            res ^= c & (Px < xi)
        return res.reshape(X.shape)

    def _build_water(self, context, dem_obj, props, imported_objs):
        """Turn imported water polygons into a solid on the terrain.

        Lakes, ponds and reservoirs get a flat surface at the water level
        (the median terrain height inside the outline; LiDAR DEMs flatten
        water). Rivers and other flowing water follow the terrain. Each
        polygon is triangulated with its islands into a prism, and the
        prisms are intersected with a slab that runs from Water Depth below
        to Water Height above the water surface, over this tile only.
        """
        import numpy as np
        fr = self._tile_frame(dem_obj, props)
        k = fr["k"]
        polys = self._import_polygons(context, props.water_shapefile, imported_objs, fr)
        if not polys:
            print("  No water on this tile")
            return None
        mode = getattr(props, "water_level_mode", 'AUTO')

        def flowing(pg):
            if mode == 'LEVEL':
                return False
            if mode == 'FOLLOW':
                return True
            a = pg["attrs"]
            if a:
                vals = {str(v).lower() for v in a.values() if v}
                if vals & FLOWING_WATER_TAGS:
                    return True
                if a.get("water") or a.get("natural") or a.get("landuse") or a.get("fclass"):
                    return False
            # untagged: long and thin looks like a river
            r = pg["outer"]
            per = float(np.sum(np.hypot(*(np.roll(r, -1, axis=0) - r).T)))
            x, y = r[:, 0], r[:, 1]
            area = abs(0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
            return per > 0 and 4 * math.pi * area / per ** 2 < 0.05

        for pg in polys:
            pg["flow"] = flowing(pg)
        n_level = sum(1 for pg in polys if not pg["flow"])
        n_holes = sum(len(pg["holes"]) for pg in polys)
        print(f"  Water: {len(polys)} polygon(s) on or near this tile "
              f"({n_level} level, {len(polys) - n_level} following the terrain)"
              + (f", {n_holes} island(s)" if n_holes else ""))

        prism_me = self._prism_mesh("Water_Prism", polys, fr["base_z"] - 10 * k, fr["top_z"] + 10 * k)
        if prism_me is None:
            print("  WARNING: no water polygons could be built")
            return None
        prism = bpy.data.objects.new("Water_Prism", prism_me)
        context.collection.objects.link(prism)

        # --- slab over the water's footprint on this tile
        step = 0.4 * k
        fx0 = max(fr["min_x"], min(pg["box"][0] for pg in polys) - step)
        fx1 = min(fr["max_x"], max(pg["box"][1] for pg in polys) + step)
        fy0 = max(fr["min_y"], min(pg["box"][2] for pg in polys) - step)
        fy1 = min(fr["max_y"], max(pg["box"][3] for pg in polys) + step)

        def drop_prism():
            bpy.data.objects.remove(prism, do_unlink=True)
            if prism_me.users == 0:
                bpy.data.meshes.remove(prism_me)

        if fx1 - fx0 < step or fy1 - fy0 < step:
            drop_prism()
            print("  No water on this tile")
            return None
        xs = np.linspace(fx0, fx1, max(2, int(math.ceil((fx1 - fx0) / step)) + 1))
        ys = np.linspace(fy0, fy1, max(2, int(math.ceil((fy1 - fy0) / step)) + 1))
        nx, ny = len(xs), len(ys)
        sample = self._terrain_sampler(context, dem_obj, fr)
        T = np.array([[sample(x, y) for x in xs] for y in ys])
        if np.isnan(T).all():
            drop_prism()
            print("  WARNING: could not sample the terrain under the water")
            return None
        if np.isnan(T).any():
            T = np.where(np.isnan(T), np.nanmin(T), T)
        X, Y = np.meshgrid(xs, ys)
        S = T.copy()                      # water surface before Water Height
        owner = np.full(T.shape, -1)
        levels = []
        n_given = 0
        for idx, pg in enumerate(polys):
            if pg["flow"]:
                continue
            m = self._rasterize(pg, X, Y)
            given = _attr_signed(pg["attrs"], "level") if pg["attrs"] else None
            if not m.any():
                # small pond between grid points: use the terrain at its centre
                c = pg["outer"].mean(axis=0)
                lvl = sample(float(c[0]), float(c[1]))
                m = (np.abs(X - c[0]) <= step) & (np.abs(Y - c[1]) <= step)
            else:
                lvl = float(np.median(T[m]))
            if given is not None:
                lvl = given          # from the QGIS plugin, measured on the full DEM
                n_given += 1
            if not np.isfinite(lvl):
                continue
            # one grid step past the outline, so the surface stays flat to the shore
            grow = m.copy()
            grow[1:, :] |= m[:-1, :]; grow[:-1, :] |= m[1:, :]
            grow[:, 1:] |= m[:, :-1]; grow[:, :-1] |= m[:, 1:]
            grow &= (owner < 0) | m
            S[grow] = lvl
            owner[grow] = idx
            levels.append(lvl)
        if levels:
            print(f"  Level water surfaces: {len(levels)} (e.g. {levels[0]:.1f} {self._unit_label})"
                  + (f"; {n_given} level(s) from the shapefile" if n_given else ""))
        up = self.to_dem(props.water_height)
        down = self.to_dem(props.water_depth)
        top = np.column_stack([X.ravel(), Y.ravel(), (S + up).ravel()])
        bot = np.column_stack([X.ravel(), Y.ravel(), (np.minimum(T, S) - down).ravel()])
        Vs = np.concatenate([top, bot])
        N = nx * ny
        J, I = np.meshgrid(np.arange(ny - 1), np.arange(nx - 1), indexing='ij')
        a_ = (J * nx + I).ravel(); b_ = a_ + 1; c_ = a_ + nx + 1; d_ = a_ + nx
        tris = [np.column_stack([a_, b_, c_]), np.column_stack([a_, c_, d_]),
                np.column_stack([a_, c_, b_]) + N, np.column_stack([a_, d_, c_]) + N]
        ring_ids = ([i for i in range(nx)] + [j * nx + nx - 1 for j in range(1, ny)] +
                    [(ny - 1) * nx + i for i in range(nx - 2, -1, -1)] +
                    [j * nx for j in range(ny - 2, 0, -1)])
        rp = np.array(ring_ids); rq = np.roll(rp, -1)
        tris += [np.column_stack([rp, rp + N, rq + N]), np.column_stack([rp, rq + N, rq])]
        slab_me = _mesh_from_arrays("Water_Bodies", Vs.astype(np.float32), np.concatenate(tris))
        water_obj = bpy.data.objects.new("Water_Bodies", slab_me)
        context.collection.objects.link(water_obj)

        ok = self._boolean_apply(water_obj, prism, 'INTERSECT', "water outline")
        drop_prism()
        if not ok or len(water_obj.data.polygons) == 0:
            print("  WARNING: water outline could not be applied; no water on this tile")
            me = water_obj.data
            bpy.data.objects.remove(water_obj, do_unlink=True)
            if me.users == 0:
                bpy.data.meshes.remove(me)
            return None
        print(f"✓ Water bodies added: {len(water_obj.data.polygons):,} faces "
              f"({props.water_height:.2f} m above, {props.water_depth:.2f} m below the surface)")
        return water_obj

    def _build_buildings(self, context, dem_obj, props, imported_objs):
        """Buildings as flat-roofed prisms from their exact footprints.

        Height per building: the shapefile's height field, else levels x
        Height per Level, else Building Height (all times Height Scale). The
        roof sits that far above the ground under the footprint (median),
        and the walls reach Building Depth below its lowest point, so the
        building is seated in the terrain on a slope too. Buildings that
        cross the tile edge are cut there."""
        import numpy as np
        fr = self._tile_frame(dem_obj, props)
        k = fr["k"]
        polys = self._import_polygons(context, props.building_shapefile, imported_objs, fr)
        # only footprints that reach into the tile
        polys = [pg for pg in polys if pg["box"][1] > fr["min_x"] and pg["box"][0] < fr["max_x"]
                 and pg["box"][3] > fr["min_y"] and pg["box"][2] < fr["max_y"]]
        if not polys:
            print("  No buildings on this tile")
            return None
        sample = self._terrain_sampler(context, dem_obj, fr)
        use_fields = getattr(props, "building_use_fields", True)
        per_level = props.building_level_height
        scale = getattr(props, "building_height_scale", 1.0)
        down = self.to_dem(props.building_depth)
        n_h = n_l = n_d = 0
        heights = []
        crosses = False
        for pg in polys:
            h = None
            a = pg["attrs"] if use_fields else None
            if a:
                h = _attr_number(a, BUILDING_HEIGHT_FIELDS)
                if h is not None:
                    n_h += 1
                else:
                    lv = _attr_number(a, BUILDING_LEVEL_FIELDS)
                    if lv is not None:
                        h = lv * per_level
                        n_l += 1
            if h is None:
                h = props.building_height
                n_d += 1
            h *= scale
            heights.append(h)
            r = pg["outer"]
            pts = r if len(r) <= 64 else r[np.linspace(0, len(r) - 1, 64).astype(int)]
            zs = [sample(float(q[0]), float(q[1])) for q in pts]
            c = r.mean(axis=0)
            zs.append(sample(float(c[0]), float(c[1])))
            zs = np.array([z for z in zs if np.isfinite(z)])
            if len(zs) == 0:
                pg["skip"] = True
                continue
            ground = float(np.median(zs))
            roof = ground + self.to_dem(h)
            roof = max(roof, float(zs.max()) + 0.25 * self.to_dem(h))
            pg["z_hi"] = roof
            pg["z_lo"] = float(zs.min()) - down
            b = pg["box"]
            crosses |= b[0] < fr["min_x"] or b[1] > fr["max_x"] or b[2] < fr["min_y"] or b[3] > fr["max_y"]
        polys = [pg for pg in polys if not pg.get("skip")]
        if not polys:
            return None
        me = self._prism_mesh("Buildings", polys, 0.0, 0.0)
        if me is None:
            return None
        bobj = bpy.data.objects.new("Buildings", me)
        context.collection.objects.link(bobj)
        if crosses:
            cut = bpy.data.meshes.new("Building_Tile_Box")
            bm = bmesh.new()
            bmesh.ops.create_cube(bm, size=1.0)
            for v in bm.verts:
                v.co.x = fr["min_x"] if v.co.x < 0 else fr["max_x"]
                v.co.y = fr["min_y"] if v.co.y < 0 else fr["max_y"]
                v.co.z = fr["base_z"] - 100 * k if v.co.z < 0 else fr["top_z"] + 1000 * k
            bm.to_mesh(cut); bm.free()
            box = bpy.data.objects.new("Building_Tile_Box", cut)
            context.collection.objects.link(box)
            self._boolean_apply(bobj, box, 'INTERSECT', "buildings at the tile edge")
            bpy.data.objects.remove(box, do_unlink=True)
            bpy.data.meshes.remove(cut)
        src = []
        if n_h: src.append(f"{n_h} from height")
        if n_l: src.append(f"{n_l} from levels")
        if n_d: src.append(f"{n_d} default {props.building_height:.0f} m")
        print(f"✓ Buildings: {len(polys)} on this tile, {min(heights):.1f}-{max(heights):.1f} m tall "
              f"({', '.join(src)})")
        return bobj
    
    def add_buildings_cityjson(self, context, dem_obj, props):
        """Import 3D buildings from CityJSON file
        
        CityJSON files contain full 3D geometry (LoD2) with roof shapes.
        This method:
        1. Parses CityJSON and extracts building geometry
        2. Creates mesh objects for each building
        3. Transforms coordinates to match terrain's Blender position
        4. Calculates Z offset to align buildings with terrain surface
        5. Clips to terrain bounds
        """
        print(f"  Importing CityJSON buildings from: {os.path.basename(props.building_cityjson)}")
        
        # Get terrain bounds in Blender coordinates
        terrain_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        terrain_min_x = min(v.x for v in terrain_bbox)
        terrain_max_x = max(v.x for v in terrain_bbox)
        terrain_min_y = min(v.y for v in terrain_bbox)
        terrain_max_y = max(v.y for v in terrain_bbox)
        terrain_min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        terrain_max_z = max((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        terrain_width = terrain_max_x - terrain_min_x
        terrain_height = terrain_max_y - terrain_min_y
        
        print(f"  Terrain Blender bounds: X[{terrain_min_x:.0f}, {terrain_max_x:.0f}] Y[{terrain_min_y:.0f}, {terrain_max_y:.0f}]")
        print(f"  Terrain Z range: [{terrain_min_z:.0f}, {terrain_max_z:.0f}]")
        
        # Get real-world origin from BlenderGIS geoscene
        # BlenderGIS stores the CRS origin in scene properties — multiple access methods:
        #   1. scene.geoscn.crsx / .crsy (newer geoscn class API)
        #   2. scene["crs x"] / scene["crs y"] (raw scene custom properties)
        #   3. Filename parsing fallback
        geoscn_origin_x = 0
        geoscn_origin_y = 0
        
        # Method 1: Try the geoscn class API
        scene = context.scene
        if hasattr(scene, 'geoscn'):
            geoscn = scene.geoscn
            if hasattr(geoscn, 'crsx') and hasattr(geoscn, 'crsy'):
                try:
                    geoscn_origin_x = float(geoscn.crsx)
                    geoscn_origin_y = float(geoscn.crsy)
                    print(f"  BlenderGIS origin (via geoscn): ({geoscn_origin_x:.1f}, {geoscn_origin_y:.1f})")
                except (TypeError, ValueError):
                    pass
        
        # Method 2: Try raw scene custom properties (BlenderGIS keeps these)
        if geoscn_origin_x == 0 and geoscn_origin_y == 0:
            try:
                if "crs x" in scene and "crs y" in scene:
                    geoscn_origin_x = float(scene["crs x"])
                    geoscn_origin_y = float(scene["crs y"])
                    print(f"  BlenderGIS origin (via scene props): ({geoscn_origin_x:.1f}, {geoscn_origin_y:.1f})")
            except (TypeError, ValueError, KeyError):
                pass
        
        # If BlenderGIS origin not found, try to extract from DEM filename
        # Format: dgm1_32_XXX_YYYY.tif where XXX is easting/1000, YYYY is northing/1000
        if geoscn_origin_x == 0 and geoscn_origin_y == 0:
            dem_name = os.path.basename(props.dem_file)
            import re
            match = re.search(r'(\d+)_(\d+)_(\d+)_(\d+)', dem_name)
            if match:
                # Pattern: dgm1_32_XXX_YYYY
                easting_km = int(match.group(3))
                northing_km = int(match.group(4))
                # DEM tiles are 1km x 1km, coordinates are SW corner
                geoscn_origin_x = easting_km * 1000 + terrain_width / 2
                geoscn_origin_y = northing_km * 1000 + terrain_height / 2
                print(f"  Extracted origin from filename: ({geoscn_origin_x:.0f}, {geoscn_origin_y:.0f})")
        
        # Calculate real-world bounds of terrain
        real_min_x = geoscn_origin_x + terrain_min_x
        real_max_x = geoscn_origin_x + terrain_max_x
        real_min_y = geoscn_origin_y + terrain_min_y
        real_max_y = geoscn_origin_y + terrain_max_y
        
        print(f"  Terrain real-world bounds: X[{real_min_x:.0f}, {real_max_x:.0f}] Y[{real_min_y:.0f}, {real_max_y:.0f}]")
        
        # Load CityJSON file
        try:
            with open(props.building_cityjson, 'r', encoding='utf-8') as f:
                cityjson = json.load(f)
        except Exception as e:
            print(f"  ERROR: Could not load CityJSON file: {e}")
            return None
        
        # Check CityJSON version and structure
        cj_version = cityjson.get('version', 'unknown')
        print(f"  CityJSON version: {cj_version}")
        
        # Get transform parameters (CityJSON uses compressed coordinates)
        transform = cityjson.get('transform', {})
        scale = transform.get('scale', [1, 1, 1])
        translate = transform.get('translate', [0, 0, 0])
        
        print(f"  CityJSON Transform - Scale: {scale}, Translate: {translate}")
        
        # Get vertices (shared vertex list)
        vertices_raw = cityjson.get('vertices', [])
        if not vertices_raw:
            print("  ERROR: No vertices found in CityJSON")
            return None
        
        # Sample real-world XY values to detect coordinate system
        sample_xy = []
        sample_step = max(1, len(vertices_raw) // 1000)
        for i in range(0, len(vertices_raw), sample_step):
            v = vertices_raw[i]
            sample_xy.append((v[0] * scale[0] + translate[0],
                             v[1] * scale[1] + translate[1]))
        
        sample_xs = [p[0] for p in sample_xy]
        sample_ys = [p[1] for p in sample_xy]
        cj_x_range = (min(sample_xs), max(sample_xs))
        cj_y_range = (min(sample_ys), max(sample_ys))
        cj_x_span = cj_x_range[1] - cj_x_range[0]
        cj_y_span = cj_y_range[1] - cj_y_range[0]
        
        print(f"  CityJSON XY range (real-world):")
        print(f"    X: [{cj_x_range[0]:.4f}, {cj_x_range[1]:.4f}] (span: {cj_x_span:.4f})")
        print(f"    Y: [{cj_y_range[0]:.4f}, {cj_y_range[1]:.4f}] (span: {cj_y_span:.4f})")
        
        # ---- Detect geographic coordinates (lat/lon in degrees) ----
        # Heuristic: if absolute X is in [-180, 180], absolute Y is in [-90, 90],
        # AND the coordinate spans are tiny (< 5 degrees), it's almost certainly lat/lon
        is_geographic = (
            -180.0 <= cj_x_range[0] and cj_x_range[1] <= 180.0 and
            -90.0 <= cj_y_range[0] and cj_y_range[1] <= 90.0 and
            cj_x_span < 5.0 and cj_y_span < 5.0
        )
        
        # Also detect tile-scale spans (if buildings span < 1 unit, definitely not meters
        # for a real-world city tile)
        if cj_x_span < 1.0 and cj_y_span < 1.0:
            is_geographic = True
        
        # Also try to read CRS from CityJSON metadata
        cj_metadata = cityjson.get('metadata', {})
        cj_crs = (cj_metadata.get('referenceSystem', '') or 
                  cj_metadata.get('crs', '') or '')
        if cj_crs:
            print(f"  CityJSON declared CRS: {cj_crs}")
            # Common geographic CRS identifiers
            geo_crs_markers = ['4326', '4269', 'WGS 84', 'WGS84', 'NAD83', 'CRS84']
            if any(m in str(cj_crs) for m in geo_crs_markers):
                is_geographic = True
                print(f"  CRS metadata indicates geographic coordinates")
        
        # ---- If geographic, reproject lat/lon to local meters ----
        # We project lat/lon to local meters using equirectangular projection.
        # The projection center MUST be the DEM tile's geographic center —
        # using the building centroid would offset everything if the buildings
        # extend beyond the DEM (common with regional CityJSON files covering
        # a whole county or city).
        #
        # We obtain the DEM's geographic center automatically from BlenderGIS,
        # which stores it in scene["latitude"] and scene["longitude"] as
        # custom properties of the scene origin. BlenderGIS keeps these in sync
        # with the projected origin (crsx, crsy) whenever it can do the math.
        reproject_geographic = False
        proj_center_lon = 0.0
        proj_center_lat = 0.0
        meters_per_deg_lat = 111320.0
        meters_per_deg_lon = 111320.0
        
        if is_geographic:
            print(f"  GEOGRAPHIC COORDINATES DETECTED (lat/lon in degrees)")
            print(f"  Will reproject to local meters using equirectangular projection")
            
            # Read DEM's geographic center from BlenderGIS scene properties.
            # BlenderGIS stores this as scene custom properties (kept up-to-date
            # whenever it can do the math, e.g. when CRS is WGS84 or CRS info exists).
            # CAUTION: When BlenderGIS lacks GDAL/PyProj it cannot compute lat/lon
            # for projected CRSs and may store stale/wrong values from a previous scene.
            # We therefore CROSS-CHECK against our own CRS-based projection if possible.
            dem_lat_bgis = None
            dem_lon_bgis = None
            
            # Method 1: Via geoscn class
            if hasattr(scene, 'geoscn'):
                geoscn = scene.geoscn
                try:
                    if hasattr(geoscn, 'lon') and hasattr(geoscn, 'lat'):
                        lon_v = float(geoscn.lon); lat_v = float(geoscn.lat)
                        if lon_v != 0.0 or lat_v != 0.0:
                            dem_lon_bgis = lon_v; dem_lat_bgis = lat_v
                except (TypeError, ValueError):
                    pass
            
            # Method 2: Raw scene custom properties
            if dem_lat_bgis is None or dem_lon_bgis is None:
                try:
                    if "latitude" in scene and "longitude" in scene:
                        lat_v = float(scene["latitude"]); lon_v = float(scene["longitude"])
                        if lat_v != 0.0 or lon_v != 0.0:
                            dem_lat_bgis = lat_v; dem_lon_bgis = lon_v
                except (TypeError, ValueError, KeyError):
                    pass
            
            if dem_lat_bgis is not None:
                print(f"  BlenderGIS reports DEM lat/lon: ({dem_lon_bgis:.6f}°, {dem_lat_bgis:.6f}°)")
            
            # Method 3: Compute lat/lon from projected origin via known CRS (our own math)
            # This is more reliable than BlenderGIS without GDAL/PyProj.
            dem_lat_crs = None
            dem_lon_crs = None
            
            # Read SRID — user-supplied takes priority (they know better than BlenderGIS).
            # Order: user input → geoscn.crs → scene["SRID"]
            dem_srid = ""
            if props.raster_crs.strip():
                dem_srid = props.raster_crs.strip()
            if not dem_srid and hasattr(scene, 'geoscn'):
                geoscn = scene.geoscn
                if hasattr(geoscn, 'crs'):
                    try:
                        dem_srid = str(geoscn.crs) if geoscn.crs else ""
                    except (AttributeError, TypeError):
                        dem_srid = ""
            if not dem_srid:
                try:
                    if "SRID" in scene:
                        dem_srid = str(scene["SRID"])
                except (KeyError, TypeError):
                    dem_srid = ""
            
            if dem_srid:
                print(f"  DEM CRS: {dem_srid}")
            
            if dem_srid and (geoscn_origin_x != 0 or geoscn_origin_y != 0):
                result = self._project_to_wgs84(geoscn_origin_x, geoscn_origin_y, dem_srid)
                if result is not None:
                    dem_lon_crs, dem_lat_crs = result
                    print(f"  Computed DEM lat/lon from CRS: ({dem_lon_crs:.6f}°, {dem_lat_crs:.6f}°)")
            
            # Decide which value to trust
            dem_lat = None
            dem_lon = None
            
            if dem_lat_crs is not None and dem_lat_bgis is not None:
                # Both available — check if they agree (within ~10km, i.e. ~0.1°)
                disagreement = max(abs(dem_lat_crs - dem_lat_bgis),
                                   abs(dem_lon_crs - dem_lon_bgis))
                if disagreement > 0.1:
                    print(f"  ⚠ BlenderGIS lat/lon disagrees with CRS-computed value by {disagreement:.2f}°")
                    print(f"  ⚠ BlenderGIS values are likely STALE (from a previous scene)")
                    print(f"  ⚠ Using CRS-computed lat/lon instead")
                    dem_lat = dem_lat_crs
                    dem_lon = dem_lon_crs
                else:
                    print(f"  ✓ BlenderGIS and CRS-computed lat/lon agree")
                    dem_lat = dem_lat_crs
                    dem_lon = dem_lon_crs
            elif dem_lat_crs is not None:
                # Only CRS-computed available
                dem_lat = dem_lat_crs
                dem_lon = dem_lon_crs
            elif dem_lat_bgis is not None:
                # Only BlenderGIS available — trust it (if user has GDAL it's accurate)
                dem_lat = dem_lat_bgis
                dem_lon = dem_lon_bgis
                print(f"  Using BlenderGIS lat/lon (no CRS-based verification possible)")
            
            # Fallback 2: use CityJSON centroid (legacy behavior, won't align correctly
            # for wide-area CityJSON files but will work for tile-matched data)
            if dem_lat is None or dem_lon is None or (dem_lat == 0.0 and dem_lon == 0.0):
                proj_center_lon = (cj_x_range[0] + cj_x_range[1]) / 2
                proj_center_lat = (cj_y_range[0] + cj_y_range[1]) / 2
                print(f"  ⚠ BlenderGIS has no geographic origin set for this scene")
                print(f"  ⚠ Falling back to CityJSON centroid: ({proj_center_lon:.4f}°, {proj_center_lat:.4f}°)")
                print(f"  ⚠ This works ONLY if your CityJSON covers exactly the DEM tile area.")
                print(f"  ⚠ For wide-area CityJSON files, manually set the scene CRS in BlenderGIS,")
                print(f"  ⚠ then re-import the DEM so BlenderGIS computes its lat/lon origin.")
            else:
                proj_center_lon = dem_lon
                proj_center_lat = dem_lat
                print(f"  Using DEM geographic center as projection origin")
            
            proj_center_lat_rad = math.radians(proj_center_lat)
            
            # Meters per degree at projection center (equirectangular)
            meters_per_deg_lon = 111320.0 * math.cos(proj_center_lat_rad)
            print(f"  Meters per degree: lat={meters_per_deg_lat:.1f}, lon={meters_per_deg_lon:.1f}")
            
            # Calculate building extent in meters
            cj_x_meters_span = cj_x_span * meters_per_deg_lon
            cj_y_meters_span = cj_y_span * meters_per_deg_lat
            print(f"  Building data extent: {cj_x_meters_span:.0f}m × {cj_y_meters_span:.0f}m")
            print(f"  Terrain tile extent: {(terrain_max_x - terrain_min_x):.0f}m × {(terrain_max_y - terrain_min_y):.0f}m")
            
            if cj_x_meters_span > (terrain_max_x - terrain_min_x) * 5:
                print(f"  NOTE: CityJSON covers an area MUCH larger than the DEM tile.")
                print(f"        Most buildings will be outside the tile and discarded — this is expected.")
            
            # Try to use the DEM's native CRS for CityJSON reprojection.
            # This is much more accurate than equirectangular approximation —
            # equirectangular is off by ~50m at 5mi from scene origin.
            # We project CityJSON lat/lon → DEM-CRS meters → subtract scene origin → to DEM units.
            use_native_crs_projection = False
            scene_origin_x_m = 0.0
            scene_origin_y_m = 0.0
            if dem_srid:
                # Project the scene origin (in DEM CRS) to WGS84, then to meters in DEM CRS
                scene_origin_result = self._project_wgs84_to_crs(dem_lon, dem_lat, dem_srid)
                if scene_origin_result is not None:
                    scene_origin_x_m, scene_origin_y_m = scene_origin_result
                    # Do a roundtrip test to verify the forward projection works
                    test_result = self._project_wgs84_to_crs(dem_lon + 0.01, dem_lat + 0.01, dem_srid)
                    if test_result is not None:
                        use_native_crs_projection = True
                        print(f"  ✓ Using DEM's native CRS ({dem_srid}) for CityJSON projection (accurate)")
                        print(f"    Scene origin in CRS: ({scene_origin_x_m:.1f}, {scene_origin_y_m:.1f}) m")
                    else:
                        print(f"  Native CRS test failed, falling back to equirectangular")
                else:
                    print(f"  Could not forward-project via CRS, using equirectangular (less accurate)")
            else:
                print(f"  No CRS specified, using equirectangular (less accurate ~50m at 5mi from origin)")
            
            reproject_geographic = True
        
        # First pass: analyze CityJSON Z range to determine offset needed
        # Sample some vertices to get the Z range of buildings
        sample_z_values = []
        for i in range(0, len(vertices_raw), sample_step):
            v = vertices_raw[i]
            real_z = v[2] * scale[2] + translate[2]
            sample_z_values.append(real_z)
        
        cityjson_min_z = min(sample_z_values)
        cityjson_max_z = max(sample_z_values)
        
        print(f"  CityJSON Z range (real-world): [{cityjson_min_z:.0f}, {cityjson_max_z:.0f}]")
        
        # Calculate Z offset: the difference between CityJSON ground level and terrain elevation
        # CityJSON buildings typically have their ground level at real-world elevation
        # BlenderGIS terrain also uses real-world elevation
        # BUT: there may be a systematic offset between the two datasets
        
        # Method: Compare the minimum Z of CityJSON (likely ground floors) with terrain Z range
        # If CityJSON min Z is close to terrain Z range, no offset needed
        # If there's a large discrepancy, calculate offset
        
        # Calculate Z offset: difference between CityJSON ground level and terrain elevation.
        # Both terms must be in the same unit to subtract. Terrain Z is in DEM native
        # units (ftUS for Colorado State Plane). CityJSON Z is in meters per spec.
        # Convert cityjson_min_z to DEM units (equivalent to multiplying by unit_scale).
        z_offset = 0.0
        
        cityjson_min_z_dem = self.to_dem(cityjson_min_z)
        cityjson_max_z_dem = self.to_dem(cityjson_max_z)
        
        # Check if CityJSON Z values are in a completely different range than terrain
        # This indicates the datasets use different Z references
        z_mismatch_threshold = self.to_dem(100)
        if cityjson_min_z_dem > terrain_max_z + z_mismatch_threshold or cityjson_max_z_dem < terrain_min_z - z_mismatch_threshold:
            # Large mismatch - likely different Z reference systems
            # Estimate offset by aligning CityJSON ground (min Z) with terrain average
            terrain_avg_z = (terrain_min_z + terrain_max_z) / 2
            z_offset = terrain_avg_z - cityjson_min_z_dem
            print(f"  Z MISMATCH DETECTED: CityJSON and terrain use different Z references")
            print(f"  Calculated Z offset: {z_offset:.1f} {self._unit_label}")
        else:
            # Z ranges overlap - check if fine-tuning is needed
            # The CityJSON ground floor Z should be close to terrain Z at the same XY location
            print(f"  Z ranges compatible - buildings should align with terrain")
        
        # Transform vertices to real-world coordinates, then to Blender coordinates
        vertices = []
        if reproject_geographic:
            # Lat/lon → DEM-space coordinates. Two methods:
            # 
            # 1. NATIVE CRS PROJECTION (when use_native_crs_projection=True):
            #    Uses the DEM's actual CRS (e.g. LCC for Colorado State Plane) to
            #    project CityJSON lat/lon. This is exact — matches what QGIS does.
            #    Per-vertex cost: ~1 transcendental call, still very fast.
            # 
            # 2. EQUIRECTANGULAR FALLBACK (when native CRS not supported):
            #    Simple flat-earth approximation. Accurate at the projection origin,
            #    but ~50m off at 5 miles away. Only used if we couldn't set up #1.
            #
            # Both produce coords relative to scene origin in METERS, then we convert
            # to DEM units (ftUS for ftUS-based DEMs) to match Blender/terrain coords.
            #
            # All three axes need meters → DEM-unit conversion:
            # - X, Y come from either projection (in meters)
            # - Z comes from CityJSON height (meters, e.g. 6m for 2-story building)
            for v in vertices_raw:
                real_lon = v[0] * scale[0] + translate[0]
                real_lat = v[1] * scale[1] + translate[1]
                real_z_m = v[2] * scale[2] + translate[2]  # meters (from CityJSON)
                
                if use_native_crs_projection:
                    # Project lat/lon → DEM CRS (in meters), then subtract scene origin
                    # to get local meters relative to scene origin.
                    vtx_x_m, vtx_y_m = self._project_wgs84_to_crs(real_lon, real_lat, dem_srid)
                    local_x_m = vtx_x_m - scene_origin_x_m
                    local_y_m = vtx_y_m - scene_origin_y_m
                else:
                    # Equirectangular approximation
                    local_x_m = (real_lon - proj_center_lon) * meters_per_deg_lon
                    local_y_m = (real_lat - proj_center_lat) * meters_per_deg_lat
                
                # Convert to DEM units (1.0 for metric DEM, ~3.28 for ftUS DEM)
                # No terrain_center offset — scene origin maps DIRECTLY to Blender (0, 0)
                blender_x = self.to_dem(local_x_m)
                blender_y = self.to_dem(local_y_m)
                # Z: convert CityJSON meters to DEM units, then apply z_offset (already in DEM units)
                blender_z = self.to_dem(real_z_m) + z_offset
                
                vertices.append((blender_x, blender_y, blender_z))
        else:
            # Standard: real-world projected coords → Blender coords (subtract geoscn origin)
            # Both are already in DEM units so no conversion needed for X and Y.
            # Z: CityJSON is always in meters per spec, but if CRS is projected in meters too,
            # we assume Z is also meters = DEM units. Convert for safety.
            for v in vertices_raw:
                real_x = v[0] * scale[0] + translate[0]
                real_y = v[1] * scale[1] + translate[1]
                real_z_m = v[2] * scale[2] + translate[2]
                blender_x = real_x - geoscn_origin_x
                blender_y = real_y - geoscn_origin_y
                # Z conversion: CityJSON heights are in meters; terrain Z is in DEM units
                blender_z = self.to_dem(real_z_m) + z_offset
                vertices.append((blender_x, blender_y, blender_z))
        
        print(f"  Total vertices in file: {len(vertices):,}")
        
        # Sample vertex to verify transformation
        if vertices:
            sample_real = (vertices_raw[0][0] * scale[0] + translate[0],
                          vertices_raw[0][1] * scale[1] + translate[1])
            sample_blender = (vertices[0][0], vertices[0][1])
            print(f"  Sample vertex - Real: ({sample_real[0]:.0f}, {sample_real[1]:.0f}) -> Blender: ({sample_blender[0]:.0f}, {sample_blender[1]:.0f})")
        
        # Get city objects (buildings)
        city_objects = cityjson.get('CityObjects', {})
        
        # Filter for buildings only
        buildings = {k: v for k, v in city_objects.items() 
                    if v.get('type', '').startswith('Building')}
        
        # Count by type for diagnostics
        type_counts = {}
        for v in buildings.values():
            t = v.get('type', 'Unknown')
            type_counts[t] = type_counts.get(t, 0) + 1
        
        with_geometry = sum(1 for v in buildings.values() if v.get('geometry'))
        with_children = sum(1 for v in buildings.values() if v.get('children'))
        
        print(f"  Found {len(buildings)} building objects ({with_geometry} with geometry, {with_children} with children)")
        for t, c in sorted(type_counts.items()):
            print(f"    {t}: {c}")
        
        if not buildings:
            print("  WARNING: No buildings found in CityJSON")
            return None
        
        # Collect all building geometry
        all_verts = []
        all_faces = []
        vert_offset = 0
        buildings_in_bounds = 0
        buildings_outside = 0
        buildings_no_geometry = 0
        buildings_no_lod = 0
        buildings_no_verts = 0
        buildings_no_faces = 0
        
        for bldg_id, bldg_data in buildings.items():
            geometry = bldg_data.get('geometry', [])
            
            if not geometry:
                buildings_no_geometry += 1
                continue
            
            # Select appropriate LoD
            selected_geom = None
            if props.cityjson_use_lod == 'highest':
                # Find highest LoD
                best_lod = -1
                for geom in geometry:
                    lod = geom.get('lod', 0)
                    if isinstance(lod, str):
                        try:
                            lod = float(lod)
                        except:
                            lod = 0
                    if lod > best_lod:
                        best_lod = lod
                        selected_geom = geom
            else:
                # Find specific LoD
                target_lod = props.cityjson_use_lod
                for geom in geometry:
                    lod = str(geom.get('lod', '0'))
                    if lod == target_lod or lod.startswith(target_lod):
                        selected_geom = geom
                        break
                # Fallback to any geometry
                if not selected_geom and geometry:
                    selected_geom = geometry[0]
            
            if not selected_geom:
                buildings_no_lod += 1
                continue
            
            # Extract boundaries (faces)
            boundaries = selected_geom.get('boundaries', [])
            geom_type = selected_geom.get('type', '')
            
            # Check if building is within terrain bounds (check first vertex)
            building_verts = set()
            self._collect_vertex_indices(boundaries, building_verts)
            
            if not building_verts:
                buildings_no_verts += 1
                continue
            
            # Check if building OVERLAPS the terrain tile. Previously we checked
            # "does any vertex fall inside the tile" — which fails for buildings
            # larger than the portion they cover, where the building's corners sit
            # outside the tile even though its middle crosses through. The correct
            # test is bounding-box overlap between the building's AABB and the tile.
            bldg_min_x = float('inf')
            bldg_max_x = float('-inf')
            bldg_min_y = float('inf')
            bldg_max_y = float('-inf')
            for vi in building_verts:
                if vi < len(vertices):
                    vx, vy, _ = vertices[vi]
                    if vx < bldg_min_x: bldg_min_x = vx
                    if vx > bldg_max_x: bldg_max_x = vx
                    if vy < bldg_min_y: bldg_min_y = vy
                    if vy > bldg_max_y: bldg_max_y = vy
            
            # Standard AABB overlap test: two rectangles overlap iff neither is
            # entirely on one side of the other on either axis.
            in_bounds = (
                bldg_max_x >= terrain_min_x and bldg_min_x <= terrain_max_x and
                bldg_max_y >= terrain_min_y and bldg_min_y <= terrain_max_y
            )
            
            if not in_bounds:
                buildings_outside += 1
                continue
            
            buildings_in_bounds += 1
            
            # Process geometry based on type
            faces = self._extract_cityjson_faces(boundaries, geom_type)
            
            # Add vertices and faces to the combined mesh, sharing vertices within
            # a single building. In CityJSON, all faces of one building reference
            # the same shared vertex indices (e.g. the 4 top corners are also
            # referenced by the 4 side walls and the bottom face). If we duplicate
            # verts per face-reference, the mesh becomes a pile of disconnected
            # polygons — remove_doubles merges them catastrophically, OR (after
            # our rebuild fix) normals_make_consistent has no topology to propagate
            # through and ends up orienting faces inconsistently (roofs pointing
            # DOWN, which renders as backface-culled/invisible).
            # 
            # Fix: for each building, keep a map from source CityJSON index to the
            # output index we assigned. All faces within one building share verts.
            building_index_map: dict[int, int] = {}
            for face_indices in faces:
                new_face = []
                for vi in face_indices:
                    if vi >= len(vertices):
                        continue  # invalid index, skip this vertex
                    if vi not in building_index_map:
                        vx, vy, vz = vertices[vi]
                        all_verts.append((vx, vy, vz))
                        building_index_map[vi] = vert_offset
                        vert_offset += 1
                    new_face.append(building_index_map[vi])
                
                if len(new_face) >= 3:
                    all_faces.append(new_face)
        
        print(f"  Buildings in terrain bounds: {buildings_in_bounds}")
        print(f"  Buildings outside bounds: {buildings_outside}")
        if buildings_no_geometry > 0:
            print(f"  Buildings skipped (no geometry): {buildings_no_geometry}")
        if buildings_no_lod > 0:
            print(f"  Buildings skipped (no matching LoD): {buildings_no_lod}")
        if buildings_no_verts > 0:
            print(f"  Buildings skipped (no vertex indices): {buildings_no_verts}")
        total_skipped = buildings_outside + buildings_no_geometry + buildings_no_lod + buildings_no_verts
        print(f"  Total processed: {buildings_in_bounds}, Total skipped: {total_skipped}")
        print(f"  Total vertices collected: {len(all_verts):,}")
        print(f"  Total faces collected: {len(all_faces):,}")
        
        if not all_verts or not all_faces:
            print("  WARNING: No building geometry within terrain bounds")
            return None
        
        # Create mesh
        mesh = bpy.data.meshes.new("Buildings_CityJSON")
        
        # Create mesh from vertices and faces
        mesh.from_pydata(all_verts, [], all_faces)
        mesh.update()
        
        # Create object
        building_obj = bpy.data.objects.new("Buildings", mesh)
        context.collection.objects.link(building_obj)
        
        print(f"  Created mesh: {len(mesh.vertices):,} vertices, {len(mesh.polygons):,} faces")
        
        # Clean up mesh
        bpy.context.view_layer.objects.active = building_obj
        bpy.ops.object.select_all(action='DESELECT')
        building_obj.select_set(True)
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        # remove_doubles threshold is in object-space units. Our buildings are in
        # DEM units (meters or ftUS). A threshold of 0.001 DEM units = 0.3mm for
        # ftUS tiles, which SHOULD be safe — but some CityJSON files produce
        # massive vertex collapse here (90%+ verts merged), turning 3D buildings
        # into flat planes.
        #
        # The underlying cause: when CityJSON buildings are projected to a CRS
        # far from the projection's origin (like EPSG:6428 Colorado Central
        # State Plane), tiny floating-point errors accumulate at the ~millimeter
        # scale across the projection. Verts that represent physically distinct
        # building corners land within 0.001 units of each other due to this
        # noise, and remove_doubles merges them.
        #
        # Fix: snapshot vert count, run merge with a very tight threshold, and
        # REVERT by re-importing the data if the merge is catastrophic.
        verts_before_merge = len(building_obj.data.vertices)
        
        bpy.ops.mesh.remove_doubles(threshold=0.0001)  # 10x tighter than before
        bpy.ops.mesh.normals_make_consistent(inside=False)
        bpy.ops.object.mode_set(mode='OBJECT')
        
        verts_after_merge = len(building_obj.data.vertices)
        merge_loss_pct = 100 * (verts_before_merge - verts_after_merge) / max(verts_before_merge, 1)
        
        # Guard: if we lost more than 50% of verts to merging, the threshold was
        # catastrophically too loose. Rebuild the mesh from the raw CityJSON data
        # we collected earlier, skipping the merge entirely. Better to ship a
        # slightly "noisy" mesh than a flat cardboard cut-out.
        if merge_loss_pct > 50 and all_verts:
            print(f"  WARNING: remove_doubles merged {merge_loss_pct:.0f}% of verts "
                  f"({verts_before_merge} -> {verts_after_merge}) — rebuilding mesh "
                  f"without merge to preserve building geometry")
            # Wipe and rebuild from raw data
            old_mesh = building_obj.data
            new_mesh = bpy.data.meshes.new(old_mesh.name + "_rebuilt")
            new_mesh.from_pydata(all_verts, [], all_faces)
            new_mesh.update()
            building_obj.data = new_mesh
            bpy.data.meshes.remove(old_mesh)
            # Recompute normals only (no merge)
            bpy.context.view_layer.objects.active = building_obj
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.normals_make_consistent(inside=False)
            bpy.ops.object.mode_set(mode='OBJECT')
            print(f"  Rebuilt: {len(building_obj.data.vertices):,} vertices")
        
        verts_before_cleanup = len(building_obj.data.vertices) if all_verts else 0
        print(f"  After cleanup: {len(building_obj.data.vertices):,} vertices")
        if all_verts and len(building_obj.data.vertices) < len(all_verts) * 0.1:
            print(f"  WARNING: Cleanup removed >90% of vertices — possible coordinate issue")
            print(f"           If buildings appear merged, try the diagnostic tools to investigate")
        
        # =====================================================================
        # Z ALIGNMENT: Adjust each building individually to match terrain elevation
        # =====================================================================
        # PREVIOUSLY (broken): we applied a single median Z offset to ALL buildings.
        # That only works on flat terrain. On sloped terrain, buildings at the low
        # end poke below the ground and buildings at the high end float above it,
        # because their original CityJSON Z values don't account for the local
        # terrain slope.
        #
        # NOW: identify each building as a connected mesh island via bmesh, then
        # compute a separate Z offset per building by raycasting from its own
        # centroid. Each building gets planted on its own terrain elevation.
        
        print(f"  Aligning buildings to terrain elevation (per-building)...")
        
        # Get building Z range before alignment, for diagnostic output
        building_z_values = [v.co.z for v in building_obj.data.vertices]
        building_min_z = min(building_z_values)
        building_max_z = max(building_z_values)
        print(f"  Building Z range (before alignment): [{building_min_z:.1f}, {building_max_z:.1f}]")
        
        from mathutils.bvhtree import BVHTree
        terrain_bvh = BVHTree.FromObject(dem_obj, context.evaluated_depsgraph_get())
        
        # Step 1: find connected components (each building is its own island)
        bm = bmesh.new()
        bm.from_mesh(building_obj.data)
        bm.verts.ensure_lookup_table()
        
        visited = set()
        islands: list[set[int]] = []  # each island is a set of vertex indices
        for v in bm.verts:
            if v.index in visited:
                continue
            island = set()
            stack = [v]
            while stack:
                cur = stack.pop()
                if cur.index in visited:
                    continue
                visited.add(cur.index)
                island.add(cur.index)
                for edge in cur.link_edges:
                    other = edge.other_vert(cur)
                    if other.index not in visited:
                        stack.append(other)
            islands.append(island)
        
        print(f"  Found {len(islands)} building islands to align")
        
        # Step 2: compute per-building Z offset by raycasting terrain at building centroid
        ray_height = terrain_max_z + self.to_dem(1000)  # ray origin far above terrain
        aligned_count = 0
        failed_count = 0
        offsets_applied: list[float] = []
        
        for island in islands:
            if not island:
                continue
            # Centroid of this building (XY average), and its own min Z (ground floor)
            cx = sum(bm.verts[i].co.x for i in island) / len(island)
            cy = sum(bm.verts[i].co.y for i in island) / len(island)
            building_min_z_island = min(bm.verts[i].co.z for i in island)
            
            # Clamp centroid to the terrain tile's XY bounds. For buildings that
            # straddle the tile boundary, the raw centroid may land OUTSIDE the
            # tile (e.g. if the building is mostly in the neighboring tile),
            # causing the raycast to miss and the building to be left at its
            # original uncorrected Z — which is underground, since CityJSON Z
            # values typically start at ~0 while terrain is at 5000+ ftUS.
            # 
            # We use a small inset from the edge (1% of tile size) because rays
            # cast exactly on the bbox boundary can graze-miss the terrain mesh.
            tile_w = terrain_max_x - terrain_min_x
            tile_h = terrain_max_y - terrain_min_y
            inset_x = tile_w * 0.01
            inset_y = tile_h * 0.01
            sample_x = max(terrain_min_x + inset_x, min(terrain_max_x - inset_x, cx))
            sample_y = max(terrain_min_y + inset_y, min(terrain_max_y - inset_y, cy))
            
            # Raycast terrain at the (clamped) sample point
            ray_origin = Vector((sample_x, sample_y, ray_height))
            ray_dir = Vector((0, 0, -1))
            hit_location, _, _, _ = terrain_bvh.ray_cast(ray_origin, ray_dir)
            
            if hit_location is None:
                failed_count += 1
                continue
            
            terrain_z_here = hit_location.z
            # Offset so this building's ground floor sits on terrain
            offset = terrain_z_here - building_min_z_island
            offsets_applied.append(offset)
            
            # Apply the offset to every vert in this island
            for vi in island:
                bm.verts[vi].co.z += offset
            aligned_count += 1
        
        bm.to_mesh(building_obj.data)
        bm.free()
        building_obj.data.update()
        
        if offsets_applied:
            print(f"  Aligned {aligned_count} buildings (failed to raycast {failed_count})")
            print(f"  Per-building offsets range: [{min(offsets_applied):.1f}, "
                  f"{max(offsets_applied):.1f}] "
                  f"(median {sorted(offsets_applied)[len(offsets_applied)//2]:.1f})")
            
            # Diagnostic: Z range after alignment
            building_z_values = [v.co.z for v in building_obj.data.vertices]
            building_min_z = min(building_z_values)
            building_max_z = max(building_z_values)
            print(f"  Building Z range (after alignment): [{building_min_z:.1f}, {building_max_z:.1f}]")
            print(f"  Terrain Z range: [{terrain_min_z:.1f}, {terrain_max_z:.1f}]")
        else:
            print(f"  WARNING: Could not raycast terrain under any building — buildings left unshifted")
        
        # Bisect at terrain boundaries. use_fill=True seals each cut with a new
        # face so buildings that straddle the tile edge end in a flat cap rather
        # than an open hole — this is what gives the tile its clean edge and
        # produces a printable manifold solid for STL export.
        print(f"  Cutting buildings at terrain boundaries...")
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at all 4 edges
        bpy.ops.mesh.bisect(plane_co=(terrain_min_x, 0, 0), plane_no=(1, 0, 0),
                            use_fill=True, clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(terrain_max_x, 0, 0), plane_no=(-1, 0, 0),
                            use_fill=True, clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(0, terrain_min_y, 0), plane_no=(0, 1, 0),
                            use_fill=True, clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(0, terrain_max_y, 0), plane_no=(0, -1, 0),
                            use_fill=True, clear_inner=True, clear_outer=False)
        
        bpy.ops.object.mode_set(mode='OBJECT')
        
        # Extend ONLY the bottom of each building downward for print stability.
        # The building itself sits at correct terrain elevation (set by raycasting
        # alignment above). We want to add a "skirt" that goes underground to:
        #   (a) ensure the building solid intersects the terrain solid cleanly
        #   (b) give the 3D printer a robust base to print on
        # 
        # Approach: bmesh-find the lowest vertices (the building's bottom face,
        # which sits near terrain), then move ONLY those vertices down. The top/walls
        # stay at their correct real-world heights.
        depth_dem = self.to_dem(props.building_depth)
        exaggeration = props.cityjson_height_exaggeration
        print(f"  Adding {props.building_depth}m underground skirt ({depth_dem:.2f} {self._unit_label}) — building itself stays at terrain level")
        if exaggeration > 1.01:
            print(f"  Applying {exaggeration:.1f}x height exaggeration for print visibility")
            print(f"    (real CityJSON building heights are 3-15m, which is <1mm at 200mm/3km print scale)")
        
        if depth_dem > 0 and len(building_obj.data.vertices) > 0:
            bm = bmesh.new()
            bm.from_mesh(building_obj.data)
            bm.verts.ensure_lookup_table()
            
            # For each connected island, find its lowest vertices and push them down.
            # This handles multiple buildings correctly — each building's own floor
            # gets extended, not pulled to some global lowest-Z plane.
            visited = set()
            islands = []
            for v in bm.verts:
                if v.index in visited:
                    continue
                # BFS to collect this island
                island = set()
                stack = [v]
                while stack:
                    cur = stack.pop()
                    if cur.index in visited:
                        continue
                    visited.add(cur.index)
                    island.add(cur.index)
                    for edge in cur.link_edges:
                        other = edge.other_vert(cur)
                        if other.index not in visited:
                            stack.append(other)
                islands.append(island)
            
            # Snap-tolerance for "at ground level" — accept vertices within this range
            # of the island minimum. CityJSON LoD1/LoD2 buildings have flat bottoms,
            # but numerical precision varies. Use 0.1m worth of DEM units.
            snap_tol = self.to_dem(0.1)
            
            ground_vert_count = 0
            for island in islands:
                # Find this island's minimum Z (ground floor) and max Z (roof)
                island_min_z = min(bm.verts[i].co.z for i in island)
                island_max_z = max(bm.verts[i].co.z for i in island)
                real_height = island_max_z - island_min_z
                
                # FIRST: exaggerate the building height so it's visible at print scale.
                # We scale every non-ground-floor vertex's height above the ground
                # floor by the exaggeration factor. Ground-floor verts stay put so
                # the building remains planted on terrain. The next step (skirt) pushes
                # those ground verts down to form the underground base.
                #
                # Example: a 9m building with 5x exaggeration becomes a 45m building;
                # at 200mm/3km print scale that's 3mm tall instead of 0.6mm tall.
                if exaggeration > 1.01 and real_height > snap_tol:
                    for vi in island:
                        v = bm.verts[vi]
                        height_above_ground = v.co.z - island_min_z
                        if height_above_ground > snap_tol:
                            v.co.z = island_min_z + height_above_ground * exaggeration
                
                # SECOND: push ground-floor verts down to form the underground skirt.
                # This is identical to the original behavior — we just run it after
                # the exaggeration so the roof stays at its new (exaggerated) height
                # and only the base extends underground.
                for vi in island:
                    v = bm.verts[vi]
                    if v.co.z - island_min_z < snap_tol:
                        v.co.z -= depth_dem
                        ground_vert_count += 1
            
            bm.to_mesh(building_obj.data)
            bm.free()
            building_obj.data.update()
            print(f"    Lowered {ground_vert_count} ground-floor vertices across {len(islands)} buildings")
        
        final_verts = len(building_obj.data.vertices)
        if final_verts == 0:
            print("  WARNING: No building geometry remaining after clipping")
            bpy.data.objects.remove(building_obj, do_unlink=True)
            return None
        
        print(f"✓ CityJSON buildings added: {final_verts:,} vertices")
        
        return building_obj
    
    def add_buildings_hybrid(self, context, dem_obj, props):
        """Import buildings using CityJSON for LoD2 where available,
        fill gaps with shapefile footprints.
        
        Strategy:
        1. Import CityJSON buildings (high quality LoD2 with roofs)
        2. Import shapefile buildings (wider coverage, extruded footprints)
        3. Calculate XY centroids for each building island in both meshes
        4. Remove shapefile buildings whose centroid is within overlap_distance
           of any CityJSON building centroid (CityJSON takes priority)
        5. Join remaining shapefile gap-fill buildings with CityJSON buildings
        """
        print("\n" + "-"*60)
        print("HYBRID BUILDING IMPORT (CityJSON + Shapefile gap-fill)")
        print("-"*60)
        
        # ---- Phase 1: Import CityJSON buildings ----
        print("\n  [Phase 1] Importing CityJSON buildings...")
        cityjson_obj = self.add_buildings_cityjson(context, dem_obj, props)
        
        if cityjson_obj is None:
            print("  CityJSON import produced no buildings — falling back to shapefile only")
            return self.add_buildings(context, dem_obj, props)
        
        cityjson_obj.name = "Buildings_CityJSON_Temp"
        cityjson_verts = len(cityjson_obj.data.vertices)
        print(f"  CityJSON buildings: {cityjson_verts:,} vertices")
        
        # ---- Calculate CityJSON building centroids ----
        print("\n  [Phase 2] Calculating CityJSON building centroids...")
        cityjson_centroids = self._get_island_centroids(cityjson_obj)
        print(f"  CityJSON building count: {len(cityjson_centroids)}")
        
        # ---- Phase 3: Import shapefile buildings ----
        print("\n  [Phase 3] Importing shapefile buildings...")
        shapefile_obj = self.add_buildings(context, dem_obj, props)
        
        if shapefile_obj is None:
            print("  Shapefile import produced no buildings — using CityJSON only")
            cityjson_obj.name = "Buildings"
            return cityjson_obj
        
        shapefile_obj.name = "Buildings_Shapefile_Temp"
        shapefile_verts = len(shapefile_obj.data.vertices)
        print(f"  Shapefile buildings: {shapefile_verts:,} vertices")
        
        # ---- Phase 4: Find and remove overlapping shapefile buildings ----
        print(f"\n  [Phase 4] Removing shapefile buildings that overlap CityJSON...")
        print(f"  Overlap distance threshold: {props.hybrid_overlap_distance:.1f}m")
        
        shapefile_centroids = self._get_island_centroids(shapefile_obj)
        total_shp_buildings = len(shapefile_centroids)
        overlapping = 0
        gap_fill = total_shp_buildings
        print(f"  Shapefile building count: {total_shp_buildings}")
        
        if not shapefile_centroids or not cityjson_centroids:
            print("  Cannot compare — using both as-is")
        else:
            # For each shapefile building, check if a CityJSON building is nearby
            overlap_threshold = props.hybrid_overlap_distance
            overlap_threshold_sq = overlap_threshold * overlap_threshold
            
            # Identify shapefile vertex indices to DELETE (buildings covered by CityJSON)
            verts_to_delete = set()
            overlapping = 0
            gap_fill = 0
            
            for shp_centroid, shp_vert_indices in shapefile_centroids:
                sx, sy = shp_centroid
                
                # Check distance to all CityJSON centroids
                is_overlap = False
                for cj_centroid, _ in cityjson_centroids:
                    cx, cy = cj_centroid
                    dist_sq = (sx - cx)**2 + (sy - cy)**2
                    if dist_sq <= overlap_threshold_sq:
                        is_overlap = True
                        break
                
                if is_overlap:
                    overlapping += 1
                    verts_to_delete.update(shp_vert_indices)
                else:
                    gap_fill += 1
            
            print(f"  Shapefile buildings overlapping CityJSON: {overlapping} (will be removed)")
            print(f"  Shapefile buildings as gap-fill: {gap_fill} (will be kept)")
            
            # Delete overlapping vertices from shapefile mesh
            if verts_to_delete:
                bpy.context.view_layer.objects.active = shapefile_obj
                bpy.ops.object.select_all(action='DESELECT')
                shapefile_obj.select_set(True)
                
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.select_all(action='DESELECT')
                bpy.ops.object.mode_set(mode='OBJECT')
                
                mesh = shapefile_obj.data
                for vi in verts_to_delete:
                    if vi < len(mesh.vertices):
                        mesh.vertices[vi].select = True
                
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.delete(type='VERT')
                bpy.ops.object.mode_set(mode='OBJECT')
                
                remaining = len(shapefile_obj.data.vertices)
                print(f"  Shapefile after removing overlaps: {remaining:,} vertices")
        
        # ---- Phase 5: Join CityJSON + gap-fill shapefile buildings ----
        print(f"\n  [Phase 5] Joining CityJSON and gap-fill buildings...")
        
        shp_remaining = len(shapefile_obj.data.vertices)
        
        if shp_remaining == 0:
            # No gap-fill needed — just use CityJSON
            print("  No gap-fill buildings remaining — using CityJSON only")
            bpy.data.objects.remove(shapefile_obj, do_unlink=True)
            cityjson_obj.name = "Buildings"
            final_obj = cityjson_obj
        else:
            # Join both into one mesh
            bpy.ops.object.select_all(action='DESELECT')
            cityjson_obj.select_set(True)
            shapefile_obj.select_set(True)
            bpy.context.view_layer.objects.active = cityjson_obj
            bpy.ops.object.join()
            
            final_obj = bpy.context.active_object
            final_obj.name = "Buildings"
            
            print(f"  Joined mesh: {len(final_obj.data.vertices):,} vertices")
        
        # Final count
        final_centroids = self._get_island_centroids(final_obj)
        
        print(f"\n  " + "-"*60)
        print(f"  HYBRID BUILDING IMPORT COMPLETE")
        print(f"    CityJSON buildings: {len(cityjson_centroids)}")
        print(f"    Shapefile gap-fill: {gap_fill}")
        print(f"    Total buildings: {len(final_centroids)}")
        print(f"    Total vertices: {len(final_obj.data.vertices):,}")
        print(f"  " + "-"*60 + "\n")
        
        return final_obj
    
    def _get_island_centroids(self, obj):
        """Calculate XY centroid and vertex indices for each loose part (island) in a mesh.
        
        Returns:
            List of ((centroid_x, centroid_y), set_of_vertex_indices) tuples
        """
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        
        visited = set()
        islands = []
        
        for v in bm.verts:
            if v.index in visited:
                continue
            
            # BFS to find all connected vertices
            island_verts = set()
            queue = [v]
            while queue:
                current = queue.pop()
                if current.index in visited:
                    continue
                visited.add(current.index)
                island_verts.add(current.index)
                for edge in current.link_edges:
                    other = edge.other_vert(current)
                    if other.index not in visited:
                        queue.append(other)
            
            # Calculate XY centroid using world coordinates
            xs = []
            ys = []
            for vi in island_verts:
                co = obj.matrix_world @ bm.verts[vi].co
                xs.append(co.x)
                ys.append(co.y)
            
            if xs:
                centroid = (sum(xs) / len(xs), sum(ys) / len(ys))
                islands.append((centroid, island_verts))
        
        bm.free()
        return islands
    
    def _get_dem_unit_scale(self, context, props):
        """Determine the DEM's linear unit and return scale factor from meters → DEM units.
        
        Examples:
            metric CRS (UTM, meters) → returns 1.0 (1m of DEM = 1m real)
            US Survey Foot CRS (EPSG:2232, 6428)   → returns 3.28083333... (1m = 3.28 ftUS)
            International Foot CRS                 → returns 3.28083989... (1m = 3.28 ft)
        
        So to convert a value the user gave in meters to DEM units, MULTIPLY by this scale.
        
        Returns a tuple (scale_factor, unit_label) where unit_label is human-readable
        (e.g. "m", "ftUS", "ft") for logging purposes.
        """
        # Priority: user-specified CRS → scene["dem_to_3d_print_crs"] (our storage) →
        #          geoscn.crs → scene["SRID"]
        scene = context.scene
        srid = ""
        
        if props.raster_crs.strip():
            srid = props.raster_crs.strip()
        elif "dem_to_3d_print_crs" in scene:
            try:
                srid = str(scene["dem_to_3d_print_crs"])
            except (KeyError, TypeError):
                pass
        if not srid:
            # The DEM file's own GeoTIFF tags. BlenderGIS can fail to read them
            # (then its scene CRS is just a default label, often EPSG:3857).
            try:
                _hdr = read_geotiff_header(bpy.path.abspath(props.dem_file))
                if _hdr.get("epsg"):
                    srid = f"EPSG:{_hdr['epsg']}"
            except Exception:
                pass
        if not srid and hasattr(scene, 'geoscn'):
            geoscn = scene.geoscn
            if hasattr(geoscn, 'crs'):
                try:
                    srid = str(geoscn.crs) if geoscn.crs else ""
                except (AttributeError, TypeError):
                    pass
        if not srid:
            try:
                if "SRID" in scene:
                    srid = str(scene["SRID"])
            except (KeyError, TypeError):
                pass
        
        if not srid:
            # No CRS info — assume meters (the safe default for worldwide DEMs)
            return (1.0, "m (assumed)")
        
        # Parse EPSG code
        srid_upper = str(srid).strip().upper()
        epsg = None
        if srid_upper.startswith('EPSG:'):
            try: epsg = int(srid_upper[5:])
            except ValueError: pass
        elif srid_upper.startswith('AUTH:'):
            try: epsg = int(srid_upper[5:])
            except ValueError: pass
        else:
            try: epsg = int(srid_upper)
            except ValueError: pass
        
        if epsg is None:
            return (1.0, "m (CRS unrecognized, assumed)")
        
        # Check US Survey Foot CRSs (all our SPCS LCC entries tagged 'usft')
        SPCS_LCC = self._spcs_lcc_params()
        SPCS_TM = self._spcs_tm_params()
        if epsg in SPCS_LCC:
            units = SPCS_LCC[epsg][6]
        elif epsg in SPCS_TM:
            units = SPCS_TM[epsg][5]
        else:
            # Most other CRSs we support (UTM, Web Mercator, Gauss-Krüger, WGS84)
            # are in meters
            units = 'm'
        
        # Scale factor: DEM units per meter
        # User input is in meters; to convert to DEM units, multiply by this
        if units == 'usft':
            # US Survey Foot: 1 m = 3937/1200 ftUS ≈ 3.28083333
            return (3937.0/1200.0, "ftUS")
        elif units == 'ft':
            # International Foot: 1 m = 1/0.3048 ft ≈ 3.28083990
            return (1.0/0.3048, "ft")
        else:
            return (1.0, "m")
    
    def _project_to_wgs84(self, x, y, srid):
        """Convert projected coordinates (x, y) in a known CRS to WGS84 (lon, lat).
        
        Closed-form inverse projection for the most common metric CRSs.
        Returns (lon, lat) in degrees, or None if the CRS is not supported.
        
        Supported CRSs:
        - EPSG:3857 (Web Mercator / Pseudo-Mercator)
        - EPSG:326xx (WGS84 / UTM Northern Hemisphere zones 1-60)
        - EPSG:327xx (WGS84 / UTM Southern Hemisphere zones 1-60)
        - EPSG:269xx (NAD83 / UTM Northern Hemisphere zones — same math as WGS84 UTM)
        - EPSG:25828-25838 (ETRS89 / UTM zones 28N-38N — same math)
        - EPSG:31466-31469 (DHDN / Gauss-Krüger zones 2-5, German legacy)
        - EPSG:5650-5683 (ETRS89 / UTM with zone-prefixed easting; 32-prefix Germany)
        - EPSG:4647 (ETRS89 / UTM zone 32N with zone-prefixed easting; common in Germany)
        - EPSG:4326, 4979, 4269 (already geographic — just returns as-is)
        """
        # Parse SRID — accept "EPSG:1234", "1234", "AUTH:1234", proj4 strings
        srid_str = str(srid).strip().upper()
        epsg = None
        
        # Try to extract EPSG code
        if srid_str.startswith('EPSG:'):
            try:
                epsg = int(srid_str[5:])
            except ValueError:
                epsg = None
        elif srid_str.startswith('AUTH:'):
            try:
                epsg = int(srid_str[5:])
            except ValueError:
                epsg = None
        else:
            try:
                epsg = int(srid_str)
            except ValueError:
                # Try to extract from proj4 string with +init=epsg:NNNN
                import re
                m = re.search(r'\+init\s*=\s*epsg:(\d+)', srid_str.lower())
                if m:
                    epsg = int(m.group(1))
        
        if epsg is None:
            print(f"    Unrecognized SRID format: {srid}")
            return None
        
        # Already geographic — pass through
        if epsg in (4326, 4269, 4979, 4258):
            return (x, y)  # already (lon, lat)
        
        # Web Mercator
        if epsg == 3857 or epsg == 900913:
            return self._inv_web_mercator(x, y)
        
        # UTM family — WGS84 (326xx N, 327xx S), NAD83 (269xx), ETRS89 (258xx)
        # All use the same Transverse Mercator math (different ellipsoids
        # produce <1m difference at tile scale, ignored here)
        zone = None
        northern = True
        if 32601 <= epsg <= 32660:  # WGS84 / UTM northern
            zone = epsg - 32600
            northern = True
        elif 32701 <= epsg <= 32760:  # WGS84 / UTM southern
            zone = epsg - 32700
            northern = False
        elif 26901 <= epsg <= 26960:  # NAD83 / UTM northern
            zone = epsg - 26900
            northern = True
        elif 25828 <= epsg <= 25838:  # ETRS89 / UTM zones 28N-38N
            zone = epsg - 25800
            northern = True
        
        if zone is not None:
            return self._inv_utm(x, y, zone, northern)
        
        # ETRS89 / UTM zone NN with zone-prefixed easting (German "32" or "33" prefix)
        # EPSG:4647 = zone 32N with prefix; common in modern German DEMs.
        # Easting like 32500000 means "zone 32, true easting 500000"
        if epsg == 4647:
            zone = 32
            true_x = x - 32_000_000
            return self._inv_utm(true_x, y, zone, True)
        
        # ETRS89 / UTM with zone prefix — EPSG:5650-5652 = zones 31-33
        if 5650 <= epsg <= 5652:
            zone = epsg - 5619  # 5650→31, 5651→32, 5652→33
            true_x = x - zone * 1_000_000
            return self._inv_utm(true_x, y, zone, True)
        
        # German DHDN / Gauss-Krüger (legacy German projection, EPSG:31466-31469)
        # Zone N has central meridian at 3*N degrees east
        if 31466 <= epsg <= 31469:
            zone = epsg - 31464  # 31466→2, 31467→3, 31468→4, 31469→5
            return self._inv_gauss_kruger(x, y, zone)
        
        # US State Plane Coordinate System (NAD83 / NAD83(HARN) / NAD83(2011))
        # — Lambert Conformal Conic 2SP zones for east-west states like Colorado.
        # Includes meter and US survey foot variants; we apply unit conversion if needed.
        # The dictionary key is EPSG code; values are
        # (lat0, lon0, lat1, lat2, x0, y0, units) where units is 'm', 'ft', or 'usft'.
        SPCS_LCC = self._spcs_lcc_params()
        if epsg in SPCS_LCC:
            lat0, lon0, lat1, lat2, x0, y0, units = SPCS_LCC[epsg]
            # Convert input to meters if necessary
            if units == 'usft':
                # US Survey Foot = 1200/3937 meters exactly
                x_m = x * 1200.0 / 3937.0
                y_m = y * 1200.0 / 3937.0
                x0_m = x0 * 1200.0 / 3937.0
                y0_m = y0 * 1200.0 / 3937.0
            elif units == 'ft':
                # International Foot = 0.3048 meters exactly
                x_m = x * 0.3048
                y_m = y * 0.3048
                x0_m = x0 * 0.3048
                y0_m = y0 * 0.3048
            else:
                x_m, y_m, x0_m, y0_m = x, y, x0, y0
            return self._inv_lcc_2sp(x_m, y_m, lat0, lon0, lat1, lat2, x0_m, y0_m)
        
        # US State Plane Transverse Mercator zones (north-south states like Florida East)
        # Use the same UTM math but with custom k0, central meridian, false easting/northing.
        SPCS_TM = self._spcs_tm_params()
        if epsg in SPCS_TM:
            lat0, lon0, k0, x0, y0, units = SPCS_TM[epsg]
            if units == 'usft':
                x_m = x * 1200.0 / 3937.0
                y_m = y * 1200.0 / 3937.0
                x0_m = x0 * 1200.0 / 3937.0
                y0_m = y0 * 1200.0 / 3937.0
            elif units == 'ft':
                x_m = x * 0.3048
                y_m = y * 0.3048
                x0_m = x0 * 0.3048
                y0_m = y0 * 0.3048
            else:
                x_m, y_m, x0_m, y0_m = x, y, x0, y0
            return self._inv_transverse_mercator(x_m, y_m, lat0, lon0, k0, x0_m, y0_m)
        
        print(f"    EPSG:{epsg} not supported — add to _project_to_wgs84() if needed")
        return None
    
    def _spcs_lcc_params(self):
        """State Plane Coordinate System parameters for Lambert Conformal Conic 2SP zones.
        
        Returns dict mapping EPSG → (lat_origin, central_meridian, std_parallel_1,
        std_parallel_2, false_easting, false_northing, units).
        
        Covers NAD83, NAD83(HARN), NAD83(NSRS2007), NAD83(2011) — all use identical
        projection parameters; only the datum tags differ.
        """
        return {
            # ----- Colorado (3 zones × meters/usft × 4 datum versions) -----
            # Colorado North
            2231: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 3000000, 1000000, 'usft'),  # NAD83 ftUS
            26953: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 914401.8289, 304800.6096, 'm'),  # NAD83 m
            2772: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 914401.8289, 304800.6096, 'm'),  # NAD83(HARN) m
            2876: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 3000000, 1000000, 'usft'),  # NAD83(HARN) ftUS
            3501: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 914401.8289, 304800.6096, 'm'),  # NAD83(NSRS2007) m
            3500: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 3000000, 1000000, 'usft'),  # NAD83(NSRS2007) ftUS
            6427: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 3000000, 1000000, 'usft'),  # NAD83(2011) ftUS
            6429: (39.3333333333333, -105.5, 39.7166666666667, 40.7833333333333, 914401.8289, 304800.6096, 'm'),  # NAD83(2011) m
            # Colorado Central
            2232: (37.8333333333333, -105.5, 38.45, 39.75, 3000000, 1000000, 'usft'),  # NAD83 ftUS
            26954: (37.8333333333333, -105.5, 38.45, 39.75, 914401.8289, 304800.6096, 'm'),  # NAD83 m
            2773: (37.8333333333333, -105.5, 38.45, 39.75, 914401.8289, 304800.6096, 'm'),  # NAD83(HARN) m
            2877: (37.8333333333333, -105.5, 38.45, 39.75, 3000000, 1000000, 'usft'),  # NAD83(HARN) ftUS
            3503: (37.8333333333333, -105.5, 38.45, 39.75, 914401.8289, 304800.6096, 'm'),
            3502: (37.8333333333333, -105.5, 38.45, 39.75, 3000000, 1000000, 'usft'),
            6428: (37.8333333333333, -105.5, 38.45, 39.75, 3000000, 1000000, 'usft'),  # NAD83(2011) ftUS
            6430: (37.8333333333333, -105.5, 38.45, 39.75, 914401.8289, 304800.6096, 'm'),  # NAD83(2011) m
            # Colorado South
            2233: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 3000000, 1000000, 'usft'),
            26955: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 914401.8289, 304800.6096, 'm'),
            2774: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 914401.8289, 304800.6096, 'm'),
            2878: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 3000000, 1000000, 'usft'),
            3505: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 914401.8289, 304800.6096, 'm'),
            3504: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 3000000, 1000000, 'usft'),
            6431: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 3000000, 1000000, 'usft'),  # NAD83(2011) ftUS
            6432: (36.6666666666667, -105.5, 37.2333333333333, 38.4333333333333, 914401.8289, 304800.6096, 'm'),  # NAD83(2011) m
            # ----- A few other common LCC State Plane zones (add more as needed) -----
            # California Zone III (lat origin 36.5, central meridian -120.5, parallels 37.0667 38.4333)
            2227: (36.5, -120.5, 37.0666666666667, 38.4333333333333, 2000000, 500000, 'usft'),
            26943: (36.5, -120.5, 37.0666666666667, 38.4333333333333, 609601.2192024384, 152400.3048006096, 'm'),
            # Texas Central (lat origin 29.6667, central meridian -100.333, parallels 30.1167 31.8833)
            2277: (29.6666666666667, -100.333333333333, 30.1166666666667, 31.8833333333333, 2296583.333333, 9842500.0/3.2808333333, 'usft'),
            32139: (29.6666666666667, -100.333333333333, 30.1166666666667, 31.8833333333333, 700000, 3000000, 'm'),
        }
    
    def _spcs_tm_params(self):
        """State Plane Coordinate System parameters for Transverse Mercator zones.
        
        Returns dict mapping EPSG → (lat_origin, central_meridian, scale_factor,
        false_easting, false_northing, units).
        """
        return {
            # ----- A few common SPCS Transverse Mercator zones (extend as needed) -----
            # Florida East (NAD83 m / ftUS)
            26958: (24.3333333333333, -81.0, 0.999941177, 200000, 0, 'm'),
            2236: (24.3333333333333, -81.0, 0.999941177, 656166.667, 0, 'usft'),
            # Hawaii Zone 3 (NAD83 m)
            26963: (21.1666666666667, -158.0, 0.99999, 500000, 0, 'm'),
            # Alaska Zone 4 (NAD83 m / ftUS)
            26934: (54.0, -150.0, 0.9999, 500000, 0, 'm'),
        }
    
    def _inv_web_mercator(self, x, y):
        """Inverse Web Mercator (EPSG:3857) → WGS84 lon/lat in degrees."""
        R = 6378137.0  # WGS84 equatorial radius
        lon = math.degrees(x / R)
        lat = math.degrees(2 * math.atan(math.exp(y / R)) - math.pi / 2)
        return (lon, lat)
    
    def _inv_utm(self, easting, northing, zone, northern=True):
        """Inverse UTM (Transverse Mercator) → WGS84 lon/lat in degrees.
        
        Uses the standard USGS Snyder series expansion. Accurate to ~1mm at
        normal UTM ranges (within 3° of central meridian).
        
        Args:
            easting: UTM easting in meters (false easting 500000 already added)
            northing: UTM northing in meters (false northing 10000000 added in S)
            zone: UTM zone number (1-60)
            northern: True for northern hemisphere
        """
        # WGS84 ellipsoid parameters
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)            # eccentricity squared
        e_p2 = e2 / (1 - e2)        # second eccentricity squared
        k0 = 0.9996                 # UTM scale factor
        
        # Strip false easting / false northing
        x = easting - 500000.0
        y = northing if northern else (northing - 10000000.0)
        
        # Central meridian for this zone
        lon0 = math.radians(-183 + 6 * zone)
        
        # Footpoint latitude (Snyder eq 7-19)
        M = y / k0
        mu = M / (a * (1 - e2/4 - 3*e2*e2/64 - 5*e2*e2*e2/256))
        
        e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
        phi1 = (mu
                + (3*e1/2 - 27*e1**3/32) * math.sin(2*mu)
                + (21*e1**2/16 - 55*e1**4/32) * math.sin(4*mu)
                + (151*e1**3/96) * math.sin(6*mu))
        
        sin_phi1 = math.sin(phi1)
        cos_phi1 = math.cos(phi1)
        tan_phi1 = math.tan(phi1)
        
        N1 = a / math.sqrt(1 - e2 * sin_phi1**2)
        T1 = tan_phi1**2
        C1 = e_p2 * cos_phi1**2
        R1 = a * (1 - e2) / (1 - e2 * sin_phi1**2)**1.5
        D = x / (N1 * k0)
        
        # Latitude
        lat = phi1 - (N1 * tan_phi1 / R1) * (
            D**2/2
            - (5 + 3*T1 + 10*C1 - 4*C1**2 - 9*e_p2) * D**4/24
            + (61 + 90*T1 + 298*C1 + 45*T1**2 - 252*e_p2 - 3*C1**2) * D**6/720
        )
        
        # Longitude
        lon = lon0 + (
            D
            - (1 + 2*T1 + C1) * D**3/6
            + (5 - 2*C1 + 28*T1 - 3*C1**2 + 8*e_p2 + 24*T1**2) * D**5/120
        ) / cos_phi1
        
        return (math.degrees(lon), math.degrees(lat))
    
    def _inv_gauss_kruger(self, easting, northing, zone):
        """Inverse Gauss-Krüger (German DHDN) → WGS84 lon/lat in degrees.
        
        Same math as UTM but with k0=1.0 (no scale reduction), false easting
        of zone*1e6 + 500000, and central meridian at 3°*zone.
        
        Note: This returns coordinates in the DHDN datum. The shift to WGS84
        is small (~1m) and ignored here, well within the accuracy needed for
        building placement on a 3m DEM.
        """
        # Bessel ellipsoid (used by DHDN) — but at tile scale the difference
        # vs WGS84 is well under a meter, so we use WGS84 to avoid datum shift
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)
        e_p2 = e2 / (1 - e2)
        k0 = 1.0  # no scale reduction in Gauss-Krüger
        
        # Strip zone prefix from easting (e.g. zone 3 → easting starts with "3500000")
        x = easting - zone * 1_000_000 - 500000.0
        y = northing
        
        # Central meridian for this zone (3° intervals)
        lon0 = math.radians(3.0 * zone)
        
        # Footpoint latitude
        M = y / k0
        mu = M / (a * (1 - e2/4 - 3*e2*e2/64 - 5*e2*e2*e2/256))
        
        e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
        phi1 = (mu
                + (3*e1/2 - 27*e1**3/32) * math.sin(2*mu)
                + (21*e1**2/16 - 55*e1**4/32) * math.sin(4*mu)
                + (151*e1**3/96) * math.sin(6*mu))
        
        sin_phi1 = math.sin(phi1)
        cos_phi1 = math.cos(phi1)
        tan_phi1 = math.tan(phi1)
        
        N1 = a / math.sqrt(1 - e2 * sin_phi1**2)
        T1 = tan_phi1**2
        C1 = e_p2 * cos_phi1**2
        R1 = a * (1 - e2) / (1 - e2 * sin_phi1**2)**1.5
        D = x / (N1 * k0)
        
        lat = phi1 - (N1 * tan_phi1 / R1) * (
            D**2/2
            - (5 + 3*T1 + 10*C1 - 4*C1**2 - 9*e_p2) * D**4/24
            + (61 + 90*T1 + 298*C1 + 45*T1**2 - 252*e_p2 - 3*C1**2) * D**6/720
        )
        
        lon = lon0 + (
            D
            - (1 + 2*T1 + C1) * D**3/6
            + (5 - 2*C1 + 28*T1 - 3*C1**2 + 8*e_p2 + 24*T1**2) * D**5/120
        ) / cos_phi1
        
        return (math.degrees(lon), math.degrees(lat))
    
    def _inv_lcc_2sp(self, x, y, lat0_deg, lon0_deg, lat1_deg, lat2_deg, x0, y0):
        """Inverse Lambert Conformal Conic 2SP (EPSG method 9802) → WGS84 lon/lat.
        
        Used by US State Plane Coordinate System for east-west oriented zones
        (Colorado, California, Texas Central, etc.) and many European national grids.
        
        Args:
            x, y: easting/northing in meters (input must be converted from feet first)
            lat0_deg: latitude of false origin (degrees)
            lon0_deg: longitude of false origin / central meridian (degrees)
            lat1_deg: first standard parallel (degrees)
            lat2_deg: second standard parallel (degrees)
            x0: false easting (meters)
            y0: false northing (meters)
        """
        # WGS84 / GRS80 ellipsoid (effectively identical for projection purposes)
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)
        e = math.sqrt(e2)
        
        lat0 = math.radians(lat0_deg)
        lon0 = math.radians(lon0_deg)
        lat1 = math.radians(lat1_deg)
        lat2 = math.radians(lat2_deg)
        
        # Helper: isometric latitude function
        def t_of(lat):
            sin_lat = math.sin(lat)
            return math.tan(math.pi/4 - lat/2) / ((1 - e*sin_lat) / (1 + e*sin_lat))**(e/2)
        
        # Helper: m function (radius of small circle of latitude)
        def m_of(lat):
            sin_lat = math.sin(lat)
            return math.cos(lat) / math.sqrt(1 - e2 * sin_lat**2)
        
        m1 = m_of(lat1)
        m2 = m_of(lat2)
        t1 = t_of(lat1)
        t2 = t_of(lat2)
        t0 = t_of(lat0)
        
        # Cone constant
        if abs(lat1 - lat2) < 1e-10:
            n = math.sin(lat1)
        else:
            n = (math.log(m1) - math.log(m2)) / (math.log(t1) - math.log(t2))
        
        F = m1 / (n * t1**n)
        rho0 = a * F * t0**n
        
        # Inverse projection
        dx = x - x0
        dy = y - y0
        rho_y = rho0 - dy
        
        # Sign of n affects which "side" rho is on
        sign_n = 1.0 if n >= 0 else -1.0
        rho_p = sign_n * math.sqrt(dx**2 + rho_y**2)
        
        if rho_p == 0:
            return (lon0_deg, 90.0 if n > 0 else -90.0)
        
        t_p = (rho_p / (a * F))**(1.0 / n)
        
        # Theta — angle from central meridian
        theta = math.atan2(sign_n * dx, sign_n * rho_y)
        
        # Iterate to find latitude (Snyder eq 7-9)
        # Start with chi = pi/2 - 2*atan(t_p), iterate up to 15 times
        lat = math.pi/2 - 2 * math.atan(t_p)
        for _ in range(15):
            sin_lat = math.sin(lat)
            new_lat = math.pi/2 - 2 * math.atan(t_p * ((1 - e*sin_lat) / (1 + e*sin_lat))**(e/2))
            if abs(new_lat - lat) < 1e-12:
                lat = new_lat
                break
            lat = new_lat
        
        lon = theta / n + lon0
        
        return (math.degrees(lon), math.degrees(lat))
    
    def _fwd_lcc_2sp(self, lon_deg, lat_deg, lat0_deg, lon0_deg, lat1_deg, lat2_deg, x0, y0):
        """Forward Lambert Conformal Conic 2SP: WGS84 (lon, lat) → projected (x, y) in meters.
        
        This is the inverse of _inv_lcc_2sp. Used for projecting CityJSON lat/lon
        coordinates directly into the DEM's CRS (e.g. Colorado State Plane) without
        the accuracy loss of equirectangular approximation.
        
        Returns (x, y) in METERS (before unit conversion to ftUS if applicable).
        """
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)
        e = math.sqrt(e2)
        
        lat0 = math.radians(lat0_deg)
        lon0 = math.radians(lon0_deg)
        lat1 = math.radians(lat1_deg)
        lat2 = math.radians(lat2_deg)
        lat = math.radians(lat_deg)
        lon = math.radians(lon_deg)
        
        def t_of(la):
            sl = math.sin(la)
            return math.tan(math.pi/4 - la/2) / ((1 - e*sl) / (1 + e*sl))**(e/2)
        def m_of(la):
            sl = math.sin(la)
            return math.cos(la) / math.sqrt(1 - e2 * sl**2)
        
        m1 = m_of(lat1)
        m2 = m_of(lat2)
        t1 = t_of(lat1)
        t2 = t_of(lat2)
        t0 = t_of(lat0)
        
        if abs(lat1 - lat2) < 1e-10:
            n = math.sin(lat1)
        else:
            n = (math.log(m1) - math.log(m2)) / (math.log(t1) - math.log(t2))
        
        F = m1 / (n * t1**n)
        rho0 = a * F * t0**n
        rho = a * F * t_of(lat)**n
        theta = n * (lon - lon0)
        
        x = rho * math.sin(theta) + x0
        y = rho0 - rho * math.cos(theta) + y0
        
        return (x, y)
    
    def _fwd_utm(self, lon_deg, lat_deg, zone, northern=True):
        """Forward UTM: WGS84 (lon, lat) → UTM (easting, northing) in meters."""
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)
        e_p2 = e2 / (1 - e2)
        k0 = 0.9996
        
        lat = math.radians(lat_deg)
        lon = math.radians(lon_deg)
        lon0 = math.radians(-183 + 6 * zone)
        
        sin_lat = math.sin(lat)
        cos_lat = math.cos(lat)
        tan_lat = math.tan(lat)
        
        N = a / math.sqrt(1 - e2 * sin_lat**2)
        T = tan_lat**2
        C = e_p2 * cos_lat**2
        A = cos_lat * (lon - lon0)
        
        M = a * ((1 - e2/4 - 3*e2**2/64 - 5*e2**3/256) * lat
                 - (3*e2/8 + 3*e2**2/32 + 45*e2**3/1024) * math.sin(2*lat)
                 + (15*e2**2/256 + 45*e2**3/1024) * math.sin(4*lat)
                 - (35*e2**3/3072) * math.sin(6*lat))
        
        x = k0*N*(A + (1-T+C)*A**3/6 + (5-18*T+T**2+72*C-58*e_p2)*A**5/120) + 500000
        y = k0*(M + N*tan_lat*(A**2/2 + (5-T+9*C+4*C**2)*A**4/24
                               + (61-58*T+T**2+600*C-330*e_p2)*A**6/720))
        if not northern:
            y += 10000000
        return (x, y)
    
    def _project_wgs84_to_crs(self, lon_deg, lat_deg, srid):
        """Project WGS84 lat/lon to the target CRS's projected coordinates IN METERS.
        
        This is the complement of _project_to_wgs84. Used to project CityJSON
        lat/lon vertices directly into the DEM's CRS without equirectangular approximation.
        
        Returns (x, y) in METERS (NOT the CRS's native units — unit conversion is
        handled separately by self.to_dem()). Returns None if CRS not supported.
        """
        srid_str = str(srid).strip().upper()
        epsg = None
        if srid_str.startswith('EPSG:'):
            try: epsg = int(srid_str[5:])
            except ValueError: pass
        elif srid_str.startswith('AUTH:'):
            try: epsg = int(srid_str[5:])
            except ValueError: pass
        else:
            try: epsg = int(srid_str)
            except ValueError: pass
        
        if epsg is None:
            return None
        
        # Already geographic → return as-is (interpret "x, y" as lon, lat)
        if epsg in (4326, 4269, 4979, 4258):
            return (lon_deg, lat_deg)
        
        # Web Mercator
        if epsg == 3857 or epsg == 900913:
            R = 6378137.0
            x = math.radians(lon_deg) * R
            y = math.log(math.tan(math.pi/4 + math.radians(lat_deg)/2)) * R
            return (x, y)
        
        # UTM family
        zone = None
        northern = True
        if 32601 <= epsg <= 32660:
            zone = epsg - 32600; northern = True
        elif 32701 <= epsg <= 32760:
            zone = epsg - 32700; northern = False
        elif 26901 <= epsg <= 26960:
            zone = epsg - 26900; northern = True
        elif 25828 <= epsg <= 25838:
            zone = epsg - 25800; northern = True
        
        if zone is not None:
            return self._fwd_utm(lon_deg, lat_deg, zone, northern)
        
        # ETRS89 / UTM with zone prefix
        if epsg == 4647:
            x, y = self._fwd_utm(lon_deg, lat_deg, 32, True)
            return (x + 32_000_000, y)
        if 5650 <= epsg <= 5652:
            zone = epsg - 5619
            x, y = self._fwd_utm(lon_deg, lat_deg, zone, True)
            return (x + zone * 1_000_000, y)
        
        # State Plane LCC 2SP
        SPCS_LCC = self._spcs_lcc_params()
        if epsg in SPCS_LCC:
            lat0, lon0, lat1, lat2, x0, y0, units = SPCS_LCC[epsg]
            # Convert x0/y0 to meters for the projection math
            if units == 'usft':
                x0_m = x0 * 1200.0 / 3937.0
                y0_m = y0 * 1200.0 / 3937.0
            elif units == 'ft':
                x0_m = x0 * 0.3048
                y0_m = y0 * 0.3048
            else:
                x0_m, y0_m = x0, y0
            # Project and return METERS (caller applies unit conversion)
            return self._fwd_lcc_2sp(lon_deg, lat_deg, lat0, lon0, lat1, lat2, x0_m, y0_m)
        
        return None
    
    def _inv_transverse_mercator(self, x, y, lat0_deg, lon0_deg, k0, x0, y0):
        """Inverse generic Transverse Mercator → WGS84 lon/lat.
        
        Used by State Plane TM zones, custom national grids, etc.
        Same math as UTM but with custom origin and scale factor.
        """
        a = 6378137.0
        f = 1.0 / 298.257223563
        e2 = f * (2 - f)
        e_p2 = e2 / (1 - e2)
        
        lat0 = math.radians(lat0_deg)
        lon0 = math.radians(lon0_deg)
        
        # Strip false easting / northing
        x_local = x - x0
        y_local = y - y0
        
        # M0 = meridional arc at lat0
        M0 = a * ((1 - e2/4 - 3*e2*e2/64 - 5*e2*e2*e2/256) * lat0
                  - (3*e2/8 + 3*e2*e2/32 + 45*e2*e2*e2/1024) * math.sin(2*lat0)
                  + (15*e2*e2/256 + 45*e2*e2*e2/1024) * math.sin(4*lat0)
                  - (35*e2*e2*e2/3072) * math.sin(6*lat0))
        
        M = M0 + y_local / k0
        mu = M / (a * (1 - e2/4 - 3*e2*e2/64 - 5*e2*e2*e2/256))
        
        e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
        phi1 = (mu
                + (3*e1/2 - 27*e1**3/32) * math.sin(2*mu)
                + (21*e1**2/16 - 55*e1**4/32) * math.sin(4*mu)
                + (151*e1**3/96) * math.sin(6*mu))
        
        sin_phi1 = math.sin(phi1)
        cos_phi1 = math.cos(phi1)
        tan_phi1 = math.tan(phi1)
        
        N1 = a / math.sqrt(1 - e2 * sin_phi1**2)
        T1 = tan_phi1**2
        C1 = e_p2 * cos_phi1**2
        R1 = a * (1 - e2) / (1 - e2 * sin_phi1**2)**1.5
        D = x_local / (N1 * k0)
        
        lat = phi1 - (N1 * tan_phi1 / R1) * (
            D**2/2
            - (5 + 3*T1 + 10*C1 - 4*C1**2 - 9*e_p2) * D**4/24
            + (61 + 90*T1 + 298*C1 + 45*T1**2 - 252*e_p2 - 3*C1**2) * D**6/720
        )
        
        lon = lon0 + (
            D
            - (1 + 2*T1 + C1) * D**3/6
            + (5 - 2*C1 + 28*T1 - 3*C1**2 + 8*e_p2 + 24*T1**2) * D**5/120
        ) / cos_phi1
        
        return (math.degrees(lon), math.degrees(lat))
    
    def _collect_vertex_indices(self, boundaries, vertex_set):
        """Recursively collect all vertex indices from CityJSON boundaries"""
        if isinstance(boundaries, int):
            vertex_set.add(boundaries)
        elif isinstance(boundaries, list):
            for item in boundaries:
                self._collect_vertex_indices(item, vertex_set)
    
    def _extract_cityjson_faces(self, boundaries, geom_type):
        """Extract face lists from CityJSON boundaries based on geometry type"""
        faces = []
        
        if geom_type == 'MultiSurface' or geom_type == 'CompositeSurface':
            # boundaries is a list of surfaces, each surface is a list of rings
            for surface in boundaries:
                if isinstance(surface, list) and len(surface) > 0:
                    # First ring is exterior, rest are holes (ignore holes for now)
                    exterior = surface[0] if isinstance(surface[0], list) else surface
                    if len(exterior) >= 3:
                        faces.append(exterior)
        
        elif geom_type == 'Solid':
            # boundaries is a list of shells, first shell is exterior
            for shell in boundaries:
                if isinstance(shell, list):
                    for surface in shell:
                        if isinstance(surface, list) and len(surface) > 0:
                            exterior = surface[0] if isinstance(surface[0], list) else surface
                            if len(exterior) >= 3:
                                faces.append(exterior)
        
        elif geom_type == 'MultiSolid' or geom_type == 'CompositeSolid':
            # Multiple solids
            for solid in boundaries:
                if isinstance(solid, list):
                    for shell in solid:
                        if isinstance(shell, list):
                            for surface in shell:
                                if isinstance(surface, list) and len(surface) > 0:
                                    exterior = surface[0] if isinstance(surface[0], list) else surface
                                    if len(exterior) >= 3:
                                        faces.append(exterior)
        
        else:
            # Try to handle as generic nested list
            self._extract_faces_recursive(boundaries, faces)
        
        return faces
    
    def _extract_faces_recursive(self, data, faces):
        """Recursively extract faces from nested lists"""
        if not isinstance(data, list) or len(data) == 0:
            return
        
        # Check if this is a face (list of integers)
        if all(isinstance(x, int) for x in data):
            if len(data) >= 3:
                faces.append(data)
            return
        
        # Check if first element is a list of integers (surface with rings)
        if isinstance(data[0], list) and len(data[0]) > 0 and all(isinstance(x, int) for x in data[0]):
            if len(data[0]) >= 3:
                faces.append(data[0])  # exterior ring only
            return
        
        # Otherwise recurse
        for item in data:
            self._extract_faces_recursive(item, faces)
    
    def import_shapefile_direct(self, context, filepath):
        """Fallback: Import shapefile directly using pyshp (or our minimal reader) without BlenderGIS"""
        try:
            shapefile = _import_shapefile_module()
        except Exception as e:
            print(f"  shapefile reader not available: {e}")
            return False
        
        try:
            sf = shapefile.Reader(filepath)
            shapes = sf.shapes()
            
            if not shapes:
                print("  No shapes found in shapefile")
                return False
            
            print(f"  Reading {len(shapes)} shapes directly...")
            
            all_verts = []
            all_edges = []
            vert_offset = 0
            
            for shape in shapes:
                if shape.shapeType in [5, 15, 25]:  # Polygon types
                    points = shape.points
                    parts = list(shape.parts) + [len(points)]
                    
                    for i in range(len(parts) - 1):
                        start = parts[i]
                        end = parts[i + 1]
                        ring_points = points[start:end]
                        
                        for j, pt in enumerate(ring_points):
                            all_verts.append((pt[0], pt[1], 0))
                            if j > 0:
                                all_edges.append((vert_offset + j - 1, vert_offset + j))
                        # Close the ring
                        if len(ring_points) > 2:
                            all_edges.append((vert_offset + len(ring_points) - 1, vert_offset))
                        vert_offset += len(ring_points)
            
            if not all_verts:
                print("  No vertices extracted from shapefile")
                return False
            
            # Create mesh
            mesh = bpy.data.meshes.new("Buildings_Direct")
            mesh.from_pydata(all_verts, all_edges, [])
            mesh.update()
            
            obj = bpy.data.objects.new("Buildings", mesh)
            context.collection.objects.link(obj)
            
            print(f"  Direct import: {len(all_verts)} vertices, {len(all_edges)} edges")
            return True
            
        except Exception as e:
            print(f"  Direct shapefile read error: {e}")
            return False
    
    def add_roads(self, context, dem_obj, props):
        """Import roads from shapefile and project onto terrain
        
        Workflow matching manual process:
        1. Import shapefile as mesh (sparse line vertices)
        2. Subdivide to densify (6 levels simple)
        3. Lift above terrain and shrinkwrap
        4. Prune vertices that didn't shrinkwrap (still high)
        5. Convert to curve, add rectangular profile, convert back to mesh
        """
        print(f"  Importing roads from: {os.path.basename(props.road_shapefile)}")
        
        # Get terrain bounds BEFORE importing roads
        terrain_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        terrain_min_x = min(v.x for v in terrain_bbox)
        terrain_max_x = max(v.x for v in terrain_bbox)
        terrain_min_y = min(v.y for v in terrain_bbox)
        terrain_max_y = max(v.y for v in terrain_bbox)
        terrain_center_x = (terrain_min_x + terrain_max_x) / 2
        terrain_center_y = (terrain_min_y + terrain_max_y) / 2
        terrain_max_z = max((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        terrain_min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        print(f"  Terrain center: ({terrain_center_x:.0f}, {terrain_center_y:.0f})")
        print(f"  Terrain bounds: X[{terrain_min_x:.0f}, {terrain_max_x:.0f}] Y[{terrain_min_y:.0f}, {terrain_max_y:.0f}]")
        
        before = set(context.scene.objects)
        imported = False
        
        # Try importing shapefile
        try:
            result = _import_shapefile(props.road_shapefile)
            if result == {'FINISHED'}:
                imported = True
        except Exception as e:
            print(f"  Standard import failed: {str(e)[:100]}")
        
        if not imported:
            print("  Attempting import with explicit CRS (EPSG:3857)...")
            try:
                result = bpy.ops.importgis.shapefile(
                    filepath=props.road_shapefile,
                    shpCRS='EPSG:3857',
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:3857 import failed: {str(e)[:100]}")
        
        if not imported:
            print("  Attempting import with EPSG:4326 (WGS84)...")
            try:
                result = bpy.ops.importgis.shapefile(
                    filepath=props.road_shapefile,
                    shpCRS='EPSG:4326',
                )
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  EPSG:4326 import failed: {str(e)[:100]}")
        
        if not imported:
            print("  ERROR: Could not import road shapefile")
            return None
        
        after = set(context.scene.objects)
        new_objs = list(after - before)
        
        if not new_objs:
            print("  No NEW objects imported from shapefile")
            return None
        
        road_obj = new_objs[0]
        road_obj.name = "Roads_Import"
        initial_verts = len(road_obj.data.vertices)
        print(f"  Imported {initial_verts:,} vertices")
        
        if initial_verts == 0:
            print("  WARNING: Road shapefile imported but has no vertices")
            bpy.data.objects.remove(road_obj, do_unlink=True)
            return None
        
        # Check road bounds
        road_bbox = [road_obj.matrix_world @ Vector(corner) for corner in road_obj.bound_box]
        road_min_x = min(v.x for v in road_bbox)
        road_max_x = max(v.x for v in road_bbox)
        road_min_y = min(v.y for v in road_bbox)
        road_max_y = max(v.y for v in road_bbox)
        print(f"  Road bounds: X[{road_min_x:.0f}, {road_max_x:.0f}] Y[{road_min_y:.0f}, {road_max_y:.0f}]")
        
        # Store original bounds for coordinate transformation in road labels
        road_obj["original_min_x"] = road_min_x
        road_obj["original_max_x"] = road_max_x
        road_obj["original_min_y"] = road_min_y
        road_obj["original_max_y"] = road_max_y
        
        # Note: We do NOT apply CRS offset - the shapefile covers a larger area
        # and shrinkwrap + pruning will extract just the portion over our terrain
        
        # Pre-prune: Remove vertices far outside terrain XY bounds BEFORE subdivision
        # But keep vertices that are part of edges crossing into the terrain
        margin = 500  # Larger margin to catch roads approaching terrain
        
        bpy.context.view_layer.objects.active = road_obj
        bpy.ops.object.select_all(action='DESELECT')
        road_obj.select_set(True)
        
        mesh = road_obj.data
        
        # First, identify which vertices are inside the extended bounds
        inside_bounds = set()
        for i, vert in enumerate(mesh.vertices):
            world_co = road_obj.matrix_world @ vert.co
            if (terrain_min_x - margin <= world_co.x <= terrain_max_x + margin and
                terrain_min_y - margin <= world_co.y <= terrain_max_y + margin):
                inside_bounds.add(i)
        
        # Now find vertices connected to inside vertices (keep these too)
        _wco = [road_obj.matrix_world @ v.co for v in mesh.vertices]
        connected_to_inside = set(inside_bounds)
        for edge in mesh.edges:
            v0, v1 = edge.vertices
            a, b = _wco[v0], _wco[v1]
            # Keep an edge if either end is inside, or if its bounding box
            # overlaps the tile: a long segment can cross the tile with both
            # ends outside (common for sparse OSM roads in the mountains).
            if (v0 in inside_bounds or v1 in inside_bounds or
                    (min(a.x, b.x) <= terrain_max_x + margin and max(a.x, b.x) >= terrain_min_x - margin and
                     min(a.y, b.y) <= terrain_max_y + margin and max(a.y, b.y) >= terrain_min_y - margin)):
                connected_to_inside.add(v0)
                connected_to_inside.add(v1)
        
        # Select vertices that are NOT connected to any inside vertex
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        outside_verts = 0
        for i, vert in enumerate(mesh.vertices):
            if i not in connected_to_inside:
                vert.select = True
                outside_verts += 1
        
        if outside_verts > 0:
            print(f"  Pre-pruning {outside_verts:,} disconnected vertices outside terrain")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
            print(f"  After pre-prune: {len(road_obj.data.vertices):,} vertices")
        
        if len(road_obj.data.vertices) == 0:
            print("  WARNING: No road vertices within terrain bounds")
            bpy.data.objects.remove(road_obj, do_unlink=True)
            return None
        
        # Step 1: Subdivide to densify the sparse line mesh
        print(f"  Subdividing 6 levels to densify lines...")
        bpy.context.view_layer.objects.active = road_obj
        bpy.ops.object.select_all(action='DESELECT')
        road_obj.select_set(True)
        
        subsurf = road_obj.modifiers.new(name="Subdivide", type='SUBSURF')
        subsurf.subdivision_type = 'SIMPLE'
        subsurf.levels = 6
        subsurf.render_levels = 6
        bpy.ops.object.modifier_apply(modifier=subsurf.name)
        
        print(f"  After subdivision: {len(road_obj.data.vertices):,} vertices")
        
        # Step 2: Lift above terrain
        lift_height = terrain_max_z + self.to_dem(500)
        road_obj.location.z = lift_height
        bpy.ops.object.transform_apply(location=True)
        print(f"  Lifted to Z={lift_height:.0f} {self._unit_label}")
        
        # Step 3: Shrinkwrap to terrain
        shrinkwrap = road_obj.modifiers.new(name="Shrinkwrap", type='SHRINKWRAP')
        shrinkwrap.target = dem_obj
        shrinkwrap.wrap_method = 'PROJECT'
        shrinkwrap.use_project_z = True
        shrinkwrap.use_negative_direction = True
        shrinkwrap.use_positive_direction = False
        
        bpy.ops.object.modifier_apply(modifier=shrinkwrap.name)
        print(f"  Shrinkwrap applied")
        
        # Step 4: Prune vertices that didn't shrinkwrap (still above terrain)
        threshold_z = terrain_max_z + self.to_dem(100)
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        mesh = road_obj.data
        high_verts = 0
        for vert in mesh.vertices:
            world_co = road_obj.matrix_world @ vert.co
            if world_co.z > threshold_z:
                vert.select = True
                high_verts += 1
        
        if high_verts > 0:
            print(f"  Found {high_verts:,} vertices that didn't shrinkwrap")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
        
        remaining_verts = len(road_obj.data.vertices)
        print(f"  After pruning: {remaining_verts:,} vertices")
        if getattr(props, "_flatten_bridges", False):
            self._level_bridge_decks(road_obj)
        
        if remaining_verts == 0:
            print("  WARNING: No road vertices remaining")
            bpy.data.objects.remove(road_obj, do_unlink=True)
            return None
        
        # Step 5: Convert to curve, add profile, convert back
        print(f"  Converting to curve for profile extrusion...")
        
        # IMPORTANT: Preserve original bounds before curve conversion destroys the object
        # These are needed for road label coordinate mapping
        preserved_bounds = {
            "original_min_x": road_obj.get("original_min_x"),
            "original_max_x": road_obj.get("original_max_x"),
            "original_min_y": road_obj.get("original_min_y"),
            "original_max_y": road_obj.get("original_max_y"),
        }
        
        bpy.context.view_layer.objects.active = road_obj
        bpy.ops.object.select_all(action='DESELECT')
        road_obj.select_set(True)
        bpy.ops.object.convert(target='CURVE')
        
        road_curve = bpy.context.active_object
        
        # Create rectangular profile (scaled to DEM units)
        half_width = self.to_dem(props.road_width) / 2
        half_height = self.to_dem(props.road_height + props.road_depth) / 2
        
        curve_data = bpy.data.curves.new('Road_Profile', type='CURVE')
        curve_data.dimensions = '2D'
        
        polyline = curve_data.splines.new('POLY')
        polyline.points.add(3)  # 4 points for rectangle
        polyline.points[0].co = (-half_width, -half_height, 0, 1)
        polyline.points[1].co = (half_width, -half_height, 0, 1)
        polyline.points[2].co = (half_width, half_height, 0, 1)
        polyline.points[3].co = (-half_width, half_height, 0, 1)
        polyline.use_cyclic_u = True
        
        bevel_obj = bpy.data.objects.new('Road_Profile', curve_data)
        context.collection.objects.link(bevel_obj)
        
        road_curve.data.bevel_mode = 'OBJECT'
        road_curve.data.bevel_object = bevel_obj
        road_curve.data.use_fill_caps = True
        print(f"  Applied {props.road_width:.2f}m x {props.road_height + props.road_depth:.2f}m profile")
        
        # Convert back to mesh
        bpy.ops.object.select_all(action='DESELECT')
        road_curve.select_set(True)
        bpy.context.view_layer.objects.active = road_curve
        bpy.ops.object.convert(target='MESH')
        road_obj = bpy.context.active_object
        road_obj.name = "Roads"
        
        # Restore preserved bounds for road label coordinate mapping
        for key, value in preserved_bounds.items():
            if value is not None:
                road_obj[key] = value
        
        # Clean up bevel object
        bpy.data.objects.remove(bevel_obj, do_unlink=True)
        
        print(f"  Converted to mesh: {len(road_obj.data.vertices):,} vertices")
        
        # Position so road_height is above terrain, road_depth below
        road_obj.location.z = self.to_dem(props.road_height) - half_height
        bpy.ops.object.transform_apply(location=True)
        
        # Final cleanup
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        expected_min_z = terrain_min_z - self.to_dem(props.road_depth) - self.to_dem(100)
        expected_max_z = terrain_max_z + self.to_dem(props.road_height) + self.to_dem(100)
        
        mesh = road_obj.data
        stray_verts = 0
        for vert in mesh.vertices:
            world_co = road_obj.matrix_world @ vert.co
            if world_co.z < expected_min_z or world_co.z > expected_max_z:
                vert.select = True
                stray_verts += 1
        
        if stray_verts > 0:
            print(f"  Removing {stray_verts:,} stray vertices")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
        
        # Bisect on all 4 sides to cleanly cut roads at terrain boundary
        print(f"  Cutting roads at terrain boundaries...")
        bpy.context.view_layer.objects.active = road_obj
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at min X (West edge) - plane normal points +X, cut everything below
        bpy.ops.mesh.bisect(
            plane_co=(terrain_min_x, 0, 0),
            plane_no=(1, 0, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at max X (East edge) - plane normal points -X, cut everything above
        bpy.ops.mesh.bisect(
            plane_co=(terrain_max_x, 0, 0),
            plane_no=(-1, 0, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at min Y (South edge) - plane normal points +Y
        bpy.ops.mesh.bisect(
            plane_co=(0, terrain_min_y, 0),
            plane_no=(0, 1, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at max Y (North edge) - plane normal points -Y
        bpy.ops.mesh.bisect(
            plane_co=(0, terrain_max_y, 0),
            plane_no=(0, -1, 0),
            clear_inner=True,
            clear_outer=False
        )
        
        bpy.ops.object.mode_set(mode='OBJECT')
        print(f"  After boundary cuts: {len(road_obj.data.vertices):,} vertices")
        
        print(f"✓ Roads added: {len(road_obj.data.vertices):,} vertices")
        
        return road_obj
    
    def add_trails(self, context, dem_obj, props,
                   shapefile=None, width=None, height=None, depth=None,
                   feature_name="trails", object_name="Trails",
                   preimported_obj=None):
        """Import line features from shapefile and project onto terrain.
        
        Used for trails, runways, taxiways, and fences — any line feature that needs
        to be shrinkwrapped to terrain and extruded with a rectangular profile.
        
        All dimensional parameters are in METERS; unit conversion to DEM native
        units happens inside via self.to_dem().
        
        Args:
            shapefile: Path to shapefile. If None, uses props.trail_shapefile.
                       Ignored if preimported_obj is provided.
            width: Cross-section width in meters. If None, uses props.trail_width.
            height: Height above terrain in meters. If None, uses props.trail_height.
            depth: Depth below terrain in meters. If None, uses props.trail_depth.
            feature_name: Human-readable label for log messages ("trails", "runways", etc.)
            object_name: Blender object name for the resulting mesh.
            preimported_obj: A Blender mesh object that has already been imported and
                            pre-processed (e.g. for fences, where a polygon needs
                            face-removal first). If provided, shapefile import is skipped
                            and this object is used directly.
        """
        # Use defaults from props when parameters aren't specified (backward-compat)
        if shapefile is None:
            shapefile = props.trail_shapefile
        if width is None:
            width = props.trail_width
        if height is None:
            height = props.trail_height
        if depth is None:
            depth = props.trail_depth
        
        if preimported_obj is not None:
            print(f"  Processing pre-imported {feature_name} geometry")
        else:
            print(f"  Importing {feature_name} from: {os.path.basename(shapefile)}")
        
        # Get terrain bounds BEFORE importing
        terrain_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        terrain_min_x = min(v.x for v in terrain_bbox)
        terrain_max_x = max(v.x for v in terrain_bbox)
        terrain_min_y = min(v.y for v in terrain_bbox)
        terrain_max_y = max(v.y for v in terrain_bbox)
        terrain_center_x = (terrain_min_x + terrain_max_x) / 2
        terrain_center_y = (terrain_min_y + terrain_max_y) / 2
        terrain_max_z = max((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        terrain_min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        print(f"  Terrain center: ({terrain_center_x:.0f}, {terrain_center_y:.0f})")
        print(f"  Terrain bounds: X[{terrain_min_x:.0f}, {terrain_max_x:.0f}] Y[{terrain_min_y:.0f}, {terrain_max_y:.0f}]")
        
        before = set(context.scene.objects)
        imported = False
        
        # If a pre-imported object was provided, use it directly and skip shapefile import
        if preimported_obj is not None:
            trail_obj = preimported_obj
            trail_obj.name = f"{object_name}_Import"
            imported = True
        else:
            # Try importing shapefile
            try:
                result = _import_shapefile(shapefile)
                if result == {'FINISHED'}:
                    imported = True
            except Exception as e:
                print(f"  Standard import failed: {str(e)[:100]}")
            
            if not imported:
                print("  Attempting import with explicit CRS (EPSG:3857)...")
                try:
                    result = bpy.ops.importgis.shapefile(
                        filepath=shapefile,
                        shpCRS='EPSG:3857',
                    )
                    if result == {'FINISHED'}:
                        imported = True
                except Exception as e:
                    print(f"  EPSG:3857 import failed: {str(e)[:100]}")
            
            if not imported:
                print("  Attempting import with EPSG:4326 (WGS84)...")
                try:
                    result = bpy.ops.importgis.shapefile(
                        filepath=shapefile,
                        shpCRS='EPSG:4326',
                    )
                    if result == {'FINISHED'}:
                        imported = True
                except Exception as e:
                    print(f"  EPSG:4326 import failed: {str(e)[:100]}")
            
            if not imported:
                print(f"  ERROR: Could not import {feature_name} shapefile")
                return None
            
            after = set(context.scene.objects)
            new_objs = list(after - before)
            
            if not new_objs:
                print("  No NEW objects imported from shapefile")
                return None
            
            trail_obj = new_objs[0]
            trail_obj.name = f"{object_name}_Import"
        initial_verts = len(trail_obj.data.vertices)
        print(f"  Imported {initial_verts:,} vertices")
        
        if initial_verts == 0:
            print(f"  WARNING: {feature_name} shapefile imported but has no vertices")
            bpy.data.objects.remove(trail_obj, do_unlink=True)
            return None
        
        # Check trail bounds
        trail_bbox = [trail_obj.matrix_world @ Vector(corner) for corner in trail_obj.bound_box]
        trail_min_x = min(v.x for v in trail_bbox)
        trail_max_x = max(v.x for v in trail_bbox)
        trail_min_y = min(v.y for v in trail_bbox)
        trail_max_y = max(v.y for v in trail_bbox)
        print(f"  Trail bounds: X[{trail_min_x:.0f}, {trail_max_x:.0f}] Y[{trail_min_y:.0f}, {trail_max_y:.0f}]")
        
        # Note: We do NOT apply CRS offset - the shapefile covers a larger area
        # and shrinkwrap + pruning will extract just the portion over our terrain
        
        # Pre-prune: Remove vertices far outside terrain XY bounds BEFORE subdivision
        # But keep vertices that are part of edges crossing into the terrain
        margin = 500  # Larger margin to catch trails approaching terrain
        
        bpy.context.view_layer.objects.active = trail_obj
        bpy.ops.object.select_all(action='DESELECT')
        trail_obj.select_set(True)
        
        mesh = trail_obj.data
        
        # First, identify which vertices are inside the extended bounds
        inside_bounds = set()
        for i, vert in enumerate(mesh.vertices):
            world_co = trail_obj.matrix_world @ vert.co
            if (terrain_min_x - margin <= world_co.x <= terrain_max_x + margin and
                terrain_min_y - margin <= world_co.y <= terrain_max_y + margin):
                inside_bounds.add(i)
        
        # Now find vertices connected to inside vertices (keep these too)
        _wco = [trail_obj.matrix_world @ v.co for v in mesh.vertices]
        connected_to_inside = set(inside_bounds)
        for edge in mesh.edges:
            v0, v1 = edge.vertices
            a, b = _wco[v0], _wco[v1]
            # Keep an edge if either end is inside, or if its bounding box
            # overlaps the tile: a long segment can cross the tile with both
            # ends outside (common for sparse OSM roads in the mountains).
            if (v0 in inside_bounds or v1 in inside_bounds or
                    (min(a.x, b.x) <= terrain_max_x + margin and max(a.x, b.x) >= terrain_min_x - margin and
                     min(a.y, b.y) <= terrain_max_y + margin and max(a.y, b.y) >= terrain_min_y - margin)):
                connected_to_inside.add(v0)
                connected_to_inside.add(v1)
        
        # Select vertices that are NOT connected to any inside vertex
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        outside_verts = 0
        for i, vert in enumerate(mesh.vertices):
            if i not in connected_to_inside:
                vert.select = True
                outside_verts += 1
        
        if outside_verts > 0:
            print(f"  Pre-pruning {outside_verts:,} disconnected vertices outside terrain")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
            print(f"  After pre-prune: {len(trail_obj.data.vertices):,} vertices")
        
        if len(trail_obj.data.vertices) == 0:
            print("  WARNING: No trail vertices within terrain bounds")
            bpy.data.objects.remove(trail_obj, do_unlink=True)
            return None
        
        # Step 1: Subdivide to densify the sparse line mesh
        print(f"  Subdividing 6 levels to densify lines...")
        bpy.context.view_layer.objects.active = trail_obj
        bpy.ops.object.select_all(action='DESELECT')
        trail_obj.select_set(True)
        
        subsurf = trail_obj.modifiers.new(name="Subdivide", type='SUBSURF')
        subsurf.subdivision_type = 'SIMPLE'
        subsurf.levels = 6
        subsurf.render_levels = 6
        bpy.ops.object.modifier_apply(modifier=subsurf.name)
        
        print(f"  After subdivision: {len(trail_obj.data.vertices):,} vertices")
        
        # Step 2: Lift above terrain
        lift_height = terrain_max_z + self.to_dem(500)
        trail_obj.location.z = lift_height
        bpy.ops.object.transform_apply(location=True)
        print(f"  Lifted to Z={lift_height:.0f} {self._unit_label}")
        
        # Step 3: Shrinkwrap to terrain
        shrinkwrap = trail_obj.modifiers.new(name="Shrinkwrap", type='SHRINKWRAP')
        shrinkwrap.target = dem_obj
        shrinkwrap.wrap_method = 'PROJECT'
        shrinkwrap.use_project_z = True
        shrinkwrap.use_negative_direction = True
        shrinkwrap.use_positive_direction = False
        
        bpy.ops.object.modifier_apply(modifier=shrinkwrap.name)
        print(f"  Shrinkwrap applied")
        
        # Step 4: Prune vertices that didn't shrinkwrap
        threshold_z = terrain_max_z + self.to_dem(100)
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        mesh = trail_obj.data
        high_verts = 0
        for vert in mesh.vertices:
            world_co = trail_obj.matrix_world @ vert.co
            if world_co.z > threshold_z:
                vert.select = True
                high_verts += 1
        
        if high_verts > 0:
            print(f"  Found {high_verts:,} vertices that didn't shrinkwrap")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
        
        remaining_verts = len(trail_obj.data.vertices)
        print(f"  After pruning: {remaining_verts:,} vertices")
        if getattr(props, "_flatten_bridges", False):
            self._level_bridge_decks(trail_obj)
        
        if remaining_verts == 0:
            print("  WARNING: No trail vertices remaining")
            bpy.data.objects.remove(trail_obj, do_unlink=True)
            return None
        
        # Step 5: Convert to curve, add profile, convert back
        print(f"  Converting to curve for profile extrusion...")
        bpy.context.view_layer.objects.active = trail_obj
        bpy.ops.object.select_all(action='DESELECT')
        trail_obj.select_set(True)
        bpy.ops.object.convert(target='CURVE')
        
        trail_curve = bpy.context.active_object
        
        # Force Z-UP twist mode on the path curve. Without this, Blender computes
        # the profile orientation using the curve's Frenet frame, which can rotate
        # the profile unexpectedly along curves that bend in 3D (e.g. fences that
        # wrap around a polygon perimeter on varying terrain). Z_UP mode keeps the
        # profile's up-vector aligned with world +Z everywhere along the path, so
        # the profile's height dimension stays vertical regardless of path direction.
        # 
        # Note: the attribute lives on the Curve data, not on individual Splines.
        # Blender 4.x uses `twist_mode`; some newer builds may also expose
        # `normal_mode`. Try both for compatibility.
        try:
            if hasattr(trail_curve.data, 'twist_mode'):
                trail_curve.data.twist_mode = 'Z_UP'
            if hasattr(trail_curve.data, 'normal_mode'):
                trail_curve.data.normal_mode = 'Z_UP'
        except (TypeError, AttributeError) as e:
            print(f"  Note: could not set Z_UP twist mode ({e}) — curve may tilt unexpectedly")
        
        # Create rectangular profile (scaled to DEM units)
        half_width = self.to_dem(width) / 2
        half_height = self.to_dem(height + depth) / 2
        
        curve_data = bpy.data.curves.new(f'{object_name}_Profile', type='CURVE')
        curve_data.dimensions = '2D'
        
        polyline = curve_data.splines.new('POLY')
        polyline.points.add(3)  # 4 points for rectangle
        polyline.points[0].co = (-half_width, -half_height, 0, 1)
        polyline.points[1].co = (half_width, -half_height, 0, 1)
        polyline.points[2].co = (half_width, half_height, 0, 1)
        polyline.points[3].co = (-half_width, half_height, 0, 1)
        polyline.use_cyclic_u = True
        
        bevel_obj = bpy.data.objects.new(f'{object_name}_Profile', curve_data)
        context.collection.objects.link(bevel_obj)
        
        trail_curve.data.bevel_mode = 'OBJECT'
        trail_curve.data.bevel_object = bevel_obj
        trail_curve.data.use_fill_caps = True
        print(f"  Applied {width:.2f}m x {height + depth:.2f}m profile")
        
        # Convert back to mesh
        bpy.ops.object.select_all(action='DESELECT')
        trail_curve.select_set(True)
        bpy.context.view_layer.objects.active = trail_curve
        bpy.ops.object.convert(target='MESH')
        trail_obj = bpy.context.active_object
        trail_obj.name = object_name
        
        # Clean up bevel object
        bpy.data.objects.remove(bevel_obj, do_unlink=True)
        
        print(f"  Converted to mesh: {len(trail_obj.data.vertices):,} vertices")
        
        # Position so height is above terrain, depth below
        trail_obj.location.z = self.to_dem(height) - half_height
        bpy.ops.object.transform_apply(location=True)
        
        # Final cleanup
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        expected_min_z = terrain_min_z - self.to_dem(depth) - self.to_dem(100)
        expected_max_z = terrain_max_z + self.to_dem(height) + self.to_dem(100)
        
        mesh = trail_obj.data
        stray_verts = 0
        for vert in mesh.vertices:
            world_co = trail_obj.matrix_world @ vert.co
            if world_co.z < expected_min_z or world_co.z > expected_max_z:
                vert.select = True
                stray_verts += 1
        
        if stray_verts > 0:
            print(f"  Removing {stray_verts:,} stray vertices")
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.delete(type='VERT')
            bpy.ops.object.mode_set(mode='OBJECT')
        
        # Bisect on all 4 sides to cleanly cut trails at terrain boundary
        print(f"  Cutting trails at terrain boundaries...")
        bpy.context.view_layer.objects.active = trail_obj
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at min X (West edge)
        bpy.ops.mesh.bisect(
            plane_co=(terrain_min_x, 0, 0),
            plane_no=(1, 0, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at max X (East edge)
        bpy.ops.mesh.bisect(
            plane_co=(terrain_max_x, 0, 0),
            plane_no=(-1, 0, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at min Y (South edge)
        bpy.ops.mesh.bisect(
            plane_co=(0, terrain_min_y, 0),
            plane_no=(0, 1, 0),
            clear_inner=True,
            clear_outer=False
        )
        bpy.ops.mesh.select_all(action='SELECT')
        
        # Cut at max Y (North edge)
        bpy.ops.mesh.bisect(
            plane_co=(0, terrain_max_y, 0),
            plane_no=(0, -1, 0),
            clear_inner=True,
            clear_outer=False
        )
        
        bpy.ops.object.mode_set(mode='OBJECT')
        print(f"  After boundary cuts: {len(trail_obj.data.vertices):,} vertices")
        
        print(f"✓ Trails added: {len(trail_obj.data.vertices):,} vertices")
        
        return trail_obj
    
    def add_fence(self, context, dem_obj, props):
        """Import a boundary shapefile (polygon or line) and render as a thin fence.
        
        The shapefile can be either:
        - A POLYGON shapefile (e.g. military base perimeter from OSM landuse=military).
          Interior faces are deleted, leaving only boundary edges.
        - A LINE shapefile (fence already stored as lines).
        
        After pre-processing, delegates to add_trails() which handles the actual
        shrinkwrap-to-terrain and profile extrusion (same workflow as trails).
        """
        print(f"  Importing border fence from: {os.path.basename(props.fence_shapefile)}")
        
        # Step 1: Import the shapefile
        before = set(context.scene.objects)
        imported = False
        
        try:
            result = _import_shapefile(props.fence_shapefile)
            if result == {'FINISHED'}:
                imported = True
        except Exception as e:
            print(f"  Standard import failed: {str(e)[:100]}")
        
        if not imported:
            for crs in ('EPSG:3857', 'EPSG:4326'):
                try:
                    result = bpy.ops.importgis.shapefile(
                        filepath=props.fence_shapefile, shpCRS=crs,
                    )
                    if result == {'FINISHED'}:
                        imported = True
                        print(f"  Imported with {crs}")
                        break
                except Exception as e:
                    print(f"  {crs} import failed: {str(e)[:80]}")
        
        if not imported:
            print("  ERROR: Could not import fence shapefile")
            return None
        
        new_objs = list(set(context.scene.objects) - before)
        if not new_objs:
            print("  No NEW objects imported from fence shapefile")
            return None
        
        fence_obj = new_objs[0]
        has_faces = len(fence_obj.data.polygons) > 0
        initial_verts = len(fence_obj.data.vertices)
        
        if initial_verts == 0:
            print("  WARNING: Fence shapefile has no geometry")
            bpy.data.objects.remove(fence_obj, do_unlink=True)
            return None
        
        # Step 2: If polygon, delete interior faces to leave only boundary edges.
        # A polygon with N vertices and M faces becomes just the N boundary edges.
        if has_faces:
            print(f"  Polygon detected ({initial_verts:,} verts, {len(fence_obj.data.polygons):,} faces)")
            print(f"  Extracting boundary edges by removing interior faces...")
            
            bpy.context.view_layer.objects.active = fence_obj
            bpy.ops.object.select_all(action='DESELECT')
            fence_obj.select_set(True)
            bpy.ops.object.mode_set(mode='EDIT')
            
            # Delete all faces, keep vertices and edges
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.delete(type='ONLY_FACE')
            
            # Now we have edges only. Some shapefiles import polygons as a full
            # triangulated mesh — in that case we'd have interior edges too.
            # Select non-boundary edges (edges NOT on a boundary of the original
            # polygon) by selecting all, then using "select boundary loop" inverse.
            # A simpler and more robust approach: since we deleted all faces,
            # interior edges are those with zero connected faces — but ALL edges
            # now have zero faces. We need another heuristic.
            #
            # Best heuristic: interior edges connect two vertices that would have
            # been "interior" to the polygon. Unfortunately, after face deletion
            # we can't distinguish. So we use a different approach upstream:
            # BlenderGIS imports polygons as n-gons (single face per ring), so
            # after deleting faces there are no interior edges at all.
            # 
            # If the mesh was triangulated, users can pre-process in QGIS.
            
            # Remove any loose vertices (not connected to any edge)
            bpy.ops.mesh.select_all(action='DESELECT')
            bpy.ops.mesh.select_mode(type='VERT')
            bpy.ops.mesh.select_loose()
            bpy.ops.mesh.delete(type='VERT')
            
            bpy.ops.object.mode_set(mode='OBJECT')
            print(f"  After face removal: {len(fence_obj.data.vertices):,} verts, "
                  f"{len(fence_obj.data.edges):,} edges")
        else:
            print(f"  Line geometry detected ({initial_verts:,} verts, "
                  f"{len(fence_obj.data.edges):,} edges)")
        
        if len(fence_obj.data.vertices) == 0:
            print("  WARNING: No fence geometry remaining after pre-processing")
            bpy.data.objects.remove(fence_obj, do_unlink=True)
            return None
        
        # Step 3: Delegate to add_trails() with the pre-processed mesh and fence params.
        # This reuses all the shrinkwrap, profile extrusion, and bounds-cutting logic
        # we already debugged for trails.
        return self.add_trails(
            context, dem_obj, props,
            width=props.fence_width,
            height=props.fence_height,
            depth=props.fence_depth,
            feature_name="fence",
            object_name="Fence",
            preimported_obj=fence_obj,
        )
    
    def add_road_labels(self, context, dem_obj, road_obj, props):
        """Generate street name labels as separate meshes that extrude DOWN through roads
        
        Strategy: Extract road centerlines from the actual road mesh in Blender,
        then match each centerline segment to a road name from the shapefile.
        Labels are created extruding downward for multi-color 3D printing.
        """
        import math
        print(f"  Generating road labels...")
        
        if road_obj is None:
            print("  ERROR: No road object available")
            return None
        
        # Use real pyshp if installed, else fall back to our minimal built-in reader
        try:
            shapefile = _import_shapefile_module()
        except Exception as e:
            print(f"  ERROR: Could not load shapefile reader: {e}")
            return None
        
        # Get terrain info
        terrain_bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        terrain_min_x = min(v.x for v in terrain_bbox)
        terrain_max_x = max(v.x for v in terrain_bbox)
        terrain_min_y = min(v.y for v in terrain_bbox)
        terrain_max_y = max(v.y for v in terrain_bbox)
        terrain_max_z = max((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        terrain_min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        print(f"  Terrain bounds: X[{terrain_min_x:.0f}, {terrain_max_x:.0f}] Y[{terrain_min_y:.0f}, {terrain_max_y:.0f}]")
        
        # Read shapefile for names
        try:
            shp_path = props.road_shapefile
            if shp_path.lower().endswith('.shp'):
                shp_base = shp_path[:-4]
            else:
                shp_base = shp_path
            
            dbf_path = shp_base + '.dbf'
            if not os.path.exists(dbf_path):
                alt_base = shp_base.replace(' ', '_')
                if os.path.exists(alt_base + '.dbf'):
                    shp_base = alt_base
                else:
                    print(f"  ERROR: Cannot find .dbf file at {dbf_path}")
                    return None
            
            sf = shapefile.Reader(shp_base)
            print(f"  Reading names from: {shp_base}")
        except Exception as e:
            print(f"  ERROR: Cannot read shapefile: {e}")
            return None
        
        fields = [f[0] for f in sf.fields[1:]]
        name_field_idx = None
        for i, f in enumerate(fields):
            if f.lower() == 'name':
                name_field_idx = i
                break
        
        # Roads with only a route number (OSM 'ref', e.g. "US 76") get that
        ref_field_idx = next((i for i, f in enumerate(fields) if f.lower() == 'ref'), None)
        if name_field_idx is None and ref_field_idx is None:
            print("  ERROR: No 'name' field found in shapefile")
            return None
        
        shapes = sf.shapes()
        records = sf.records()
        
        # Get ALL shapefile points to determine bounds
        all_shp_points = []
        for shape in shapes:
            all_shp_points.extend(shape.points)
        
        if not all_shp_points:
            print("  ERROR: No points in shapefile")
            return None
        
        shp_min_x = min(p[0] for p in all_shp_points)
        shp_max_x = max(p[0] for p in all_shp_points)
        shp_min_y = min(p[1] for p in all_shp_points)
        shp_max_y = max(p[1] for p in all_shp_points)
        
        print(f"  Shapefile bounds: X[{shp_min_x:.0f}, {shp_max_x:.0f}] Y[{shp_min_y:.0f}, {shp_max_y:.0f}]")
        
        # Get the ORIGINAL road bounds that were stored during import
        # These represent where BlenderGIS placed the full shapefile data in Blender coordinates
        # The shapefile covers multiple tiles, so we need to match shapefile min to Blender min
        if road_obj is not None and "original_min_x" in road_obj:
            orig_road_min_x = road_obj["original_min_x"]
            orig_road_max_x = road_obj["original_max_x"]
            orig_road_min_y = road_obj["original_min_y"]
            orig_road_max_y = road_obj["original_max_y"]
            print(f"  Original road Blender bounds: X[{orig_road_min_x:.0f}, {orig_road_max_x:.0f}] Y[{orig_road_min_y:.0f}, {orig_road_max_y:.0f}]")
        else:
            # Fallback: use current road bounds (less accurate after pruning)
            if road_obj is not None:
                road_bbox = [road_obj.matrix_world @ Vector(corner) for corner in road_obj.bound_box]
                orig_road_min_x = min(v.x for v in road_bbox)
                orig_road_max_x = max(v.x for v in road_bbox)
                orig_road_min_y = min(v.y for v in road_bbox)
                orig_road_max_y = max(v.y for v in road_bbox)
                print(f"  Road Blender bounds (current, fallback): X[{orig_road_min_x:.0f}, {orig_road_max_x:.0f}] Y[{orig_road_min_y:.0f}, {orig_road_max_y:.0f}]")
            else:
                print("  ERROR: No road object and no stored bounds")
                return None
        
        # Calculate offset: blender_coord = shapefile_coord - offset
        # The shapefile min corner maps to the Blender min corner (where BlenderGIS placed it)
        # So: orig_road_min = shp_min - offset  →  offset = shp_min - orig_road_min
        offset_x = shp_min_x - orig_road_min_x
        offset_y = shp_min_y - orig_road_min_y
        # Better: BlenderGIS's scene origin is exactly that offset. (The road
        # object's stored bounds stop matching the file when roads are built
        # in several width classes, which put labels beside the wrong roads.)
        _ox, _oy = _geoscn_origin(context.scene)
        if _ox or _oy:
            offset_x, offset_y = _ox, _oy
        
        print(f"  Coordinate offset: ({offset_x:.0f}, {offset_y:.0f})")
        
        # Build list of named roads with their geometry in BLENDER coordinates
        named_roads = []
        for shape, record in zip(shapes, records):
            name = record[name_field_idx] if name_field_idx is not None else ""
            if (not name or not str(name).strip()) and ref_field_idx is not None:
                name = record[ref_field_idx]
            if not name or not str(name).strip():
                continue
            
            name = str(name).strip().split(";")[0]
            points = shape.points
            if len(points) < 2:
                continue
            
            # Convert all points to Blender coordinates
            # blender_coord = shapefile_coord - offset
            blender_points = [(p[0] - offset_x, p[1] - offset_y) for p in points]
            
            # Check if any part of this road is within terrain bounds (with margin)
            margin = 100  # meters
            has_inside = False
            for bp in blender_points:
                if (terrain_min_x - margin <= bp[0] <= terrain_max_x + margin and
                    terrain_min_y - margin <= bp[1] <= terrain_max_y + margin):
                    has_inside = True
                    break
            
            # Also check if segments cross the terrain
            if not has_inside:
                for i in range(len(blender_points) - 1):
                    p1, p2 = blender_points[i], blender_points[i+1]
                    seg_min_x, seg_max_x = min(p1[0], p2[0]), max(p1[0], p2[0])
                    seg_min_y, seg_max_y = min(p1[1], p2[1]), max(p1[1], p2[1])
                    if (seg_min_x <= terrain_max_x + margin and seg_max_x >= terrain_min_x - margin and
                        seg_min_y <= terrain_max_y + margin and seg_max_y >= terrain_min_y - margin):
                        has_inside = True
                        break
            
            if has_inside:
                named_roads.append((name, blender_points))
        
        print(f"  Found {len(named_roads)} named roads potentially intersecting terrain")
        
        # A road is usually several OSM ways with the same name; try the one
        # with the most length on this tile first, so long (major) roads get
        # their label on a long stretch instead of on a short stub.
        def _len_on_tile(pts):
            t = 0.0
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                if (terrain_min_x <= x1 <= terrain_max_x and terrain_min_y <= y1 <= terrain_max_y and
                        terrain_min_x <= x2 <= terrain_max_x and terrain_min_y <= y2 <= terrain_max_y):
                    t += math.hypot(x2 - x1, y2 - y1)
            return t
        named_roads.sort(key=lambda r: -_len_on_tile(r[1]))
        
        if not named_roads:
            print("  WARNING: No named roads found in terrain area")
            print("  This may indicate a coordinate system mismatch")
            return None
        
        # For each named road, find the midpoint of the portion inside the terrain
        labeled_roads = []
        seen_names = set()
        
        for name, blender_points in named_roads:
            if name in seen_names:
                continue
            
            # Find segments inside terrain and calculate midpoint
            inside_segments = []
            for i in range(len(blender_points) - 1):
                p1, p2 = blender_points[i], blender_points[i+1]
                
                p1_inside = (terrain_min_x <= p1[0] <= terrain_max_x and
                            terrain_min_y <= p1[1] <= terrain_max_y)
                p2_inside = (terrain_min_x <= p2[0] <= terrain_max_x and
                            terrain_min_y <= p2[1] <= terrain_max_y)
                
                if p1_inside or p2_inside:
                    inside_segments.append((p1, p2))
                else:
                    # Check crossing
                    seg_min_x, seg_max_x = min(p1[0], p2[0]), max(p1[0], p2[0])
                    seg_min_y, seg_max_y = min(p1[1], p2[1]), max(p1[1], p2[1])
                    if (seg_min_x <= terrain_max_x and seg_max_x >= terrain_min_x and
                        seg_min_y <= terrain_max_y and seg_max_y >= terrain_min_y):
                        inside_segments.append((p1, p2))
            
            if not inside_segments:
                continue
            
            # Calculate total length
            inside_length = sum(
                ((seg[1][0] - seg[0][0])**2 + (seg[1][1] - seg[0][1])**2)**0.5
                for seg in inside_segments
            )
            
            if inside_length < self.to_dem(props.road_label_min_length):
                continue
            
            # Find midpoint
            target_dist = inside_length / 2
            current_dist = 0
            mid_x, mid_y = inside_segments[0][0]
            angle = 0
            
            for seg in inside_segments:
                p1, p2 = seg
                seg_len = ((p2[0] - p1[0])**2 + (p2[1] - p1[1])**2)**0.5
                
                if current_dist + seg_len >= target_dist:
                    t = (target_dist - current_dist) / seg_len if seg_len > 0 else 0
                    mid_x = p1[0] + t * (p2[0] - p1[0])
                    mid_y = p1[1] + t * (p2[1] - p1[1])
                    angle = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
                    break
                current_dist += seg_len
            
            # Abbreviate name first to get accurate length estimate
            abbrev_name = name
            for full, abbr in [(' Street', ' St'), (' Avenue', ' Ave'), (' Boulevard', ' Blvd'),
                              (' Drive', ' Dr'), (' Road', ' Rd'), (' Lane', ' Ln'),
                              (' Court', ' Ct'), (' Place', ' Pl'), (' Circle', ' Cir'),
                              (' Trail', ' Tr'), (' Way', ' Wy'), (' Heights', ' Hts')]:
                if abbrev_name.endswith(full):
                    abbrev_name = abbrev_name[:-len(full)] + abbr
                    break
            
            # Estimate label dimensions
            # Text width is roughly 0.6 * size * num_characters
            # Text height is roughly 0.8 * size
            label_size_dem = self.to_dem(props.road_label_size)
            est_label_width = len(abbrev_name) * label_size_dem * 0.6
            est_label_height = label_size_dem * 0.8
            
            # Make sure angle results in left-to-right readable text
            label_angle = angle
            if label_angle > math.pi / 2 or label_angle < -math.pi / 2:
                label_angle = label_angle + math.pi
            
            # Calculate the four corners of the label bounding box
            # relative to center point, considering rotation
            half_w = est_label_width / 2
            half_h = est_label_height / 2
            cos_a = math.cos(label_angle)
            sin_a = math.sin(label_angle)
            
            # Four corners relative to center
            corners = [
                (-half_w * cos_a - half_h * sin_a + mid_x, -half_w * sin_a + half_h * cos_a + mid_y),
                ( half_w * cos_a - half_h * sin_a + mid_x,  half_w * sin_a + half_h * cos_a + mid_y),
                ( half_w * cos_a + half_h * sin_a + mid_x,  half_w * sin_a - half_h * cos_a + mid_y),
                (-half_w * cos_a + half_h * sin_a + mid_x, -half_w * sin_a - half_h * cos_a + mid_y),
            ]
            
            # Check if ALL corners are inside terrain bounds with margin
            margin = self.to_dem(props.road_label_size) * 0.5  # Small margin from edge
            all_inside = True
            for cx, cy in corners:
                if (cx < terrain_min_x + margin or cx > terrain_max_x - margin or
                    cy < terrain_min_y + margin or cy > terrain_max_y - margin):
                    all_inside = False
                    break
            
            if not all_inside:
                # Label would extend outside tile - skip this road
                continue
            
            labeled_roads.append((name, mid_x, mid_y, angle, inside_length))
            seen_names.add(name)
        
        print(f"  Found {len(labeled_roads)} roads to label")
        
        if not labeled_roads:
            return None
        
        # Abbreviate common road name suffixes
        abbreviations = {
            ' Street': ' St',
            ' Avenue': ' Ave',
            ' Boulevard': ' Blvd',
            ' Drive': ' Dr',
            ' Road': ' Rd',
            ' Lane': ' Ln',
            ' Court': ' Ct',
            ' Place': ' Pl',
            ' Circle': ' Cir',
            ' Trail': ' Tr',
            ' Way': ' Wy',
            ' Terrace': ' Ter',
            ' Highway': ' Hwy',
            ' Parkway': ' Pkwy',
            ' Heights': ' Hts',
            ' Point': ' Pt',
            ' Square': ' Sq',
            ' North': ' N',
            ' South': ' S',
            ' East': ' E',
            ' West': ' W',
        }
        
        def abbreviate_name(name):
            for full, abbrev in abbreviations.items():
                if name.endswith(full):
                    name = name[:-len(full)] + abbrev
                    break
            return name
        
        # Filter out overlapping labels
        min_distance = self.to_dem(props.road_label_size) * 3  # Minimum distance between labels
        filtered_roads = []
        
        for name, x, y, angle, length in labeled_roads:
            # Check distance to all already-added labels
            too_close = False
            for _, ox, oy, _, _ in filtered_roads:
                dist = ((x - ox)**2 + (y - oy)**2)**0.5
                if dist < min_distance:
                    too_close = True
                    break
            
            if not too_close:
                filtered_roads.append((name, x, y, angle, length))
        
        print(f"  After overlap filtering: {len(filtered_roads)} labels")
        
        if not filtered_roads:
            return None
        
        # Calculate how deep labels need to go to penetrate through roads
        # Labels should go from above road surface down through the road depth
        total_label_depth = self.to_dem(props.road_height + props.road_depth + props.road_label_height)
        
        print(f"  Label extrusion: {props.road_height + props.road_depth + props.road_label_height:.1f}m total depth (through road)")
        
        # Create text objects for each label
        # Strategy: Create 2D text, shrinkwrap to terrain, THEN solidify downward
        # This makes labels follow terrain contours while maintaining thickness
        label_objects = []
        
        for name, x, y, angle, length in filtered_roads:
            # Abbreviate the name
            abbrev_name = abbreviate_name(name)
            
            # Create text high above terrain (will be shrinkwrapped down)
            # NO extrusion yet - we'll add thickness after shrinkwrap
            bpy.ops.object.text_add(location=(x, y, terrain_max_z + self.to_dem(500)))
            text_obj = context.active_object
            text_obj.data.body = abbrev_name
            text_obj.data.size = self.to_dem(props.road_label_size)
            text_obj.data.align_x = 'CENTER'
            text_obj.data.align_y = 'CENTER'
            text_obj.data.extrude = 0  # No extrusion - just 2D text
            
            # Rotate around Z to align with road direction
            # Make sure text reads left-to-right (flip if pointing left)
            road_angle = angle
            if road_angle > math.pi / 2 or road_angle < -math.pi / 2:
                road_angle = road_angle + math.pi
            text_obj.rotation_euler = (0, 0, road_angle)
            
            # Convert to mesh (still 2D at this point)
            bpy.ops.object.convert(target='MESH')
            mesh_obj = context.active_object
            
            # Shrinkwrap to terrain - this makes the 2D text follow terrain contours
            shrinkwrap = mesh_obj.modifiers.new(name="Shrinkwrap", type='SHRINKWRAP')
            shrinkwrap.target = dem_obj
            shrinkwrap.wrap_method = 'PROJECT'
            shrinkwrap.use_project_z = True
            shrinkwrap.use_negative_direction = True
            shrinkwrap.use_positive_direction = False
            shrinkwrap.offset = self.to_dem(props.road_height + 0.5)  # Place at road surface height
            
            bpy.ops.object.modifier_apply(modifier=shrinkwrap.name)
            
            # NOW add thickness by extruding in edit mode
            # This is cleaner than Solidify for text meshes
            bpy.context.view_layer.objects.active = mesh_obj
            bpy.ops.object.mode_set(mode='EDIT')
            bpy.ops.mesh.select_all(action='SELECT')
            
            # Extrude downward
            bpy.ops.mesh.extrude_region_move(
                TRANSFORM_OT_translate={"value": (0, 0, -total_label_depth)}
            )
            
            # Clean up - merge any duplicate vertices
            bpy.ops.mesh.select_all(action='SELECT')
            bpy.ops.mesh.remove_doubles(threshold=0.1)
            
            bpy.ops.object.mode_set(mode='OBJECT')
            
            # Raise the label so top surface is slightly above road surface
            # The shrinkwrap placed the text AT road surface level
            # Move up so there's a small gap above the road
            label_raise = 1.5  # meters above road surface
            mesh_obj.location.z += label_raise
            
            # Apply transforms
            bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
            
            label_objects.append(mesh_obj)
            print(f"    Label: '{abbrev_name}' at ({x:.0f}, {y:.0f})")
        
        if not label_objects:
            return None
        
        # Join all labels into one object (they're already shrinkwrapped individually)
        bpy.ops.object.select_all(action='DESELECT')
        for obj in label_objects:
            obj.select_set(True)
        context.view_layer.objects.active = label_objects[0]
        if len(label_objects) > 1:
            bpy.ops.object.join()
        
        labels_obj = context.active_object
        labels_obj.name = "Road_Labels"
        
        # Bisect at terrain boundaries
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        
        bpy.ops.mesh.bisect(plane_co=(terrain_min_x, 0, 0), plane_no=(1, 0, 0),
                           clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(terrain_max_x, 0, 0), plane_no=(-1, 0, 0),
                           clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(0, terrain_min_y, 0), plane_no=(0, 1, 0),
                           clear_inner=True, clear_outer=False)
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.bisect(plane_co=(0, terrain_max_y, 0), plane_no=(0, -1, 0),
                           clear_inner=True, clear_outer=False)
        
        bpy.ops.object.mode_set(mode='OBJECT')
        
        print(f"✓ Road labels added: {len(filtered_roads)} labels, {len(labels_obj.data.vertices):,} vertices")
        
        return labels_obj
    
    def add_text_before_scale(self, context, dem_obj, text_string, props):
        """Add DEBOSSED text and north arrow"""
        dem_obj_name = dem_obj.name
        
        min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        center_x = sum(v.x for v in bbox) / 8
        center_y = sum(v.y for v in bbox) / 8
        
        model_width_m = dem_obj.dimensions.x
        text_size_m = model_width_m * 0.12
        
        future_scale = props.output_width / (model_width_m * 1000)
        depth_m = props.text_depth / 1000 / future_scale
        
        # Extension both above and below for complete penetration
        extension = depth_m * 2
        total_depth = depth_m + extension * 2  # extend both directions
        
        print(f"  Text size: {text_size_m:.1f}m, depth: {depth_m:.3f}m")
        
        bpy.ops.object.text_add(location=(center_x, center_y, min_z))
        text_obj = context.active_object
        text_obj.data.body = text_string
        text_obj.data.size = text_size_m
        text_obj.data.align_x = 'CENTER'
        text_obj.data.align_y = 'CENTER'
        text_obj.data.extrude = total_depth
        text_obj.rotation_euler = (3.14159, 0, 0)
        
        bpy.ops.object.convert(target='MESH')
        text_mesh = context.active_object
        text_mesh.name = "Text_Cutter"
        
        bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY', center='BOUNDS')
        # Position so it extends both above and below min_z
        text_mesh.location = (center_x, center_y, min_z + depth_m/2)
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        
        if props.add_north_arrow:
            self.create_north_arrow(context, bbox, min_z, text_size_m, depth_m, extension)
        
        # Join all deboss elements
        bpy.ops.object.select_all(action='DESELECT')
        deboss_objects = [o for o in list(context.scene.objects) 
                         if "Deboss_" in o.name or o.name == "Text_Cutter"]
        
        for deboss_obj in deboss_objects:
            deboss_obj.select_set(True)
        
        if len(deboss_objects) > 1:
            context.view_layer.objects.active = text_mesh
            bpy.ops.object.join()
        elif len(deboss_objects) == 1:
            context.view_layer.objects.active = deboss_objects[0]
        
        deboss_cutter = context.active_object
        deboss_cutter.name = "Final_Deboss_Cutter"
        
        dem_obj = bpy.data.objects.get(dem_obj_name)
        
        bpy.context.view_layer.objects.active = dem_obj
        bpy.ops.object.select_all(action='DESELECT')
        dem_obj.select_set(True)
        
        bool_mod = dem_obj.modifiers.new(name="Boolean_Deboss", type='BOOLEAN')
        bool_mod.operation = 'DIFFERENCE'
        bool_mod.object = deboss_cutter
        _set_bool_solver(bool_mod, 'FLOAT')
        
        try:
            bpy.ops.object.modifier_apply(modifier=bool_mod.name)
        except Exception as e:
            print(f"  Boolean failed: {e}")
        
        bpy.data.objects.remove(deboss_cutter, do_unlink=True)
        print(f"✓ Text debossed: '{text_string}'")
    
    def create_north_arrow(self, context, bbox, min_z, text_size_m, depth_m, extension):
        """Create north arrow with N and triangle
        
        FIXED: Now extends both above AND below min_z for complete penetration
        Uses direct mesh creation instead of extrude to avoid crashes.
        """
        max_x = max(v.x for v in bbox)
        max_y = max(v.y for v in bbox)
        min_x = min(v.x for v in bbox)
        min_y = min(v.y for v in bbox)
        
        arrow_x = min_x + (max_x - min_x) * 0.85
        arrow_y = min_y + (max_y - min_y) * 0.85
        
        total_depth = depth_m + extension * 2
        
        # Create "N" letter
        bpy.ops.object.text_add(location=(arrow_x, arrow_y, min_z))
        north_n = context.active_object
        north_n.data.body = "N"
        north_n.data.size = text_size_m * 0.6
        north_n.data.align_x = 'CENTER'
        north_n.data.align_y = 'CENTER'
        north_n.data.extrude = total_depth
        north_n.rotation_euler = (3.14159, 0, 0)
        
        bpy.ops.object.convert(target='MESH')
        bpy.ops.object.origin_set(type='ORIGIN_GEOMETRY', center='BOUNDS')
        # Position to extend both above and below
        north_n.location = (arrow_x, arrow_y, min_z + depth_m/2)
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        north_n.name = "Deboss_N"
        
        # Create arrow triangle as a proper triangular prism (no extrude)
        arrow_offset = text_size_m * 0.5
        arrow_size = text_size_m * 0.3
        
        # Z coordinates for the prism
        z_bottom = min_z - extension
        z_top = min_z + depth_m + extension
        
        # Triangle vertices - apex points north (+Y)
        apex = (arrow_x, arrow_y + arrow_offset + arrow_size)
        base_left = (arrow_x - arrow_size * 0.4, arrow_y + arrow_offset)
        base_right = (arrow_x + arrow_size * 0.4, arrow_y + arrow_offset)
        
        # Create prism vertices (bottom triangle + top triangle)
        verts = [
            # Bottom face (z_bottom)
            (apex[0], apex[1], z_bottom),
            (base_left[0], base_left[1], z_bottom),
            (base_right[0], base_right[1], z_bottom),
            # Top face (z_top)
            (apex[0], apex[1], z_top),
            (base_left[0], base_left[1], z_top),
            (base_right[0], base_right[1], z_top),
        ]
        
        # Faces: bottom, top, and 3 sides
        faces = [
            (0, 2, 1),     # Bottom (reversed winding for outward normal)
            (3, 4, 5),     # Top
            (0, 1, 4, 3),  # Side 1 (apex to base_left)
            (1, 2, 5, 4),  # Side 2 (base_left to base_right)
            (2, 0, 3, 5),  # Side 3 (base_right to apex)
        ]
        
        mesh = bpy.data.meshes.new("Arrow_Mesh")
        mesh.from_pydata(verts, [], faces)
        mesh.update()
        
        arrow_obj = bpy.data.objects.new("Deboss_Arrow", mesh)
        context.collection.objects.link(arrow_obj)
        
        print(f"  Added north arrow at ({arrow_x:.1f}, {arrow_y:.1f})")
    
    def add_alignment_cutouts(self, context, dem_obj, props):
        """Add triangular prism (bowtie) alignment cutouts on the 4 edges
        
        Creates triangular prisms pointing OUTWARD from each edge. When two tiles meet,
        the triangular cutouts form a bowtie shape for alignment pins.
        
        Edge Inset:
        - 100% = apex exactly at edge (full triangle visible on this tile)
        - 0% = apex outside tile (triangle not visible on this tile, only on adjacent)
        
        Uses EXACT boolean solver and processes each cutout individually for reliability.
        """
        dem_obj_name = dem_obj.name
        print(f"  Adding bowtie alignment cutouts")
        
        bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        min_x = min(v.x for v in bbox)
        max_x = max(v.x for v in bbox)
        min_y = min(v.y for v in bbox)
        max_y = max(v.y for v in bbox)
        min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        model_width_m = dem_obj.dimensions.x
        future_scale = props.output_width / (model_width_m * 1000)
        
        # Convert mm settings to meters
        size_m = (props.cutout_size / 1000) / future_scale
        depth_m = (props.cutout_depth / 1000) / future_scale
        half_size = size_m / 2
        
        inset_pct = props.cutout_inset / 100.0  # Position along edge
        
        # Extension below surface - make it generous for clean boolean operations
        extension_m = depth_m * 2
        
        width = max_x - min_x
        height = max_y - min_y
        
        print(f"  Triangle size: {size_m:.3f}m ({props.cutout_size:.1f}mm final)")
        print(f"  Cutout depth: {depth_m:.3f}m ({props.cutout_depth:.1f}mm final)")
        
        edge_inset_pct = props.cutout_edge_inset / 100.0
        edge_offset = half_size * (2 * edge_inset_pct - 1)
        
        print(f"  Edge inset: {props.cutout_edge_inset:.0f}% (offset: {edge_offset:.3f}m)")
        
        # Z coordinates - extend further for reliable boolean
        z_bottom = min_z - extension_m
        z_top = min_z + depth_m + (extension_m * 0.1)  # Slight extension above too
        
        # Cutout configurations: (center_x, center_y, rotation_angle, name)
        cutout_configs = [
            # South edge - triangles point -Y (outward/south)
            (min_x + width * inset_pct, min_y + edge_offset, math.pi, "South_W"),
            (max_x - width * inset_pct, min_y + edge_offset, math.pi, "South_E"),
            # North edge - triangles point +Y (outward/north)  
            (min_x + width * inset_pct, max_y - edge_offset, 0, "North_W"),
            (max_x - width * inset_pct, max_y - edge_offset, 0, "North_E"),
            # West edge - triangles point -X (outward/west)
            (min_x + edge_offset, min_y + height * inset_pct, math.pi/2, "West_S"),
            (min_x + edge_offset, max_y - height * inset_pct, math.pi/2, "West_N"),
            # East edge - triangles point +X (outward/east)
            (max_x - edge_offset, min_y + height * inset_pct, -math.pi/2, "East_S"),
            (max_x - edge_offset, max_y - height * inset_pct, -math.pi/2, "East_N"),
        ]
        
        successful_cuts = 0
        failed_cuts = 0
        
        # Process each cutout individually for reliability
        for cx, cy, rot_z, name in cutout_configs:
            cos_r = math.cos(rot_z)
            sin_r = math.sin(rot_z)
            
            # Local triangle: apex at (0, +half_size), base at y=-half_size
            local_pts = [
                (0, half_size),           # Apex
                (-half_size, -half_size), # Base left  
                (half_size, -half_size),  # Base right
            ]
            
            # Transform to world coordinates
            prism_verts = []
            for lx, ly in local_pts:
                wx = lx * cos_r - ly * sin_r + cx
                wy = lx * sin_r + ly * cos_r + cy
                prism_verts.append((wx, wy, z_bottom))
            for lx, ly in local_pts:
                wx = lx * cos_r - ly * sin_r + cx
                wy = lx * sin_r + ly * cos_r + cy
                prism_verts.append((wx, wy, z_top))
            
            prism_faces = [
                (0, 2, 1),        # Bottom
                (3, 4, 5),        # Top
                (0, 1, 4, 3),     # Side 1
                (1, 2, 5, 4),     # Side 2
                (2, 0, 3, 5),     # Side 3
            ]
            
            # Create individual mesh for this cutout
            mesh = bpy.data.meshes.new(f"Cutout_{name}_Mesh")
            mesh.from_pydata(prism_verts, [], prism_faces)
            mesh.update()
            
            cutout_obj = bpy.data.objects.new(f"Cutout_{name}", mesh)
            context.collection.objects.link(cutout_obj)
            
            # Get fresh reference to DEM object
            dem_obj = bpy.data.objects.get(dem_obj_name)
            if dem_obj is None or len(dem_obj.data.vertices) == 0:
                print(f"    ERROR: DEM object missing for {name}!")
                bpy.data.objects.remove(cutout_obj, do_unlink=True)
                failed_cuts += 1
                continue
            
            # Apply boolean with EXACT solver
            bpy.context.view_layer.objects.active = dem_obj
            bpy.ops.object.select_all(action='DESELECT')
            dem_obj.select_set(True)
            
            bool_mod = dem_obj.modifiers.new(name=f"Boolean_{name}", type='BOOLEAN')
            bool_mod.operation = 'DIFFERENCE'
            bool_mod.object = cutout_obj
            _set_bool_solver(bool_mod, 'EXACT')  # More reliable than FAST
            
            try:
                bpy.ops.object.modifier_apply(modifier=bool_mod.name)
                successful_cuts += 1
                print(f"    ✓ {name}: ({cx:.1f}, {cy:.1f})")
            except Exception as e:
                print(f"    ✗ {name} boolean failed: {e}")
                # Try with FAST solver as fallback
                try:
                    bool_mod2 = dem_obj.modifiers.new(name=f"Boolean_{name}_retry", type='BOOLEAN')
                    bool_mod2.operation = 'DIFFERENCE'
                    bool_mod2.object = cutout_obj
                    _set_bool_solver(bool_mod2, 'FLOAT')
                    bpy.ops.object.modifier_apply(modifier=bool_mod2.name)
                    successful_cuts += 1
                    print(f"    ✓ {name}: ({cx:.1f}, {cy:.1f}) [FAST fallback]")
                except Exception as e2:
                    print(f"    ✗ {name} fallback also failed: {e2}")
                    failed_cuts += 1
            
            # Clean up cutout object
            bpy.data.objects.remove(cutout_obj, do_unlink=True)
        
        print(f"✓ Bowtie alignment cutouts: {successful_cuts}/8 successful")
        if failed_cuts > 0:
            print(f"  WARNING: {failed_cuts} cutouts failed")
    
    def add_mounting_holes(self, context, dem_obj, props):
        """Add cylindrical mounting holes near the 4 corners
        
        Creates cylinders that are subtracted from the bottom of the model,
        allowing the tile to be mounted from the back with screws or pins.
        """
        dem_obj_name = dem_obj.name
        print(f"  Adding mounting holes")
        
        bbox = [dem_obj.matrix_world @ Vector(corner) for corner in dem_obj.bound_box]
        min_x = min(v.x for v in bbox)
        max_x = max(v.x for v in bbox)
        min_y = min(v.y for v in bbox)
        max_y = max(v.y for v in bbox)
        min_z = min((dem_obj.matrix_world @ v.co).z for v in dem_obj.data.vertices)
        
        model_width_m = dem_obj.dimensions.x
        future_scale = props.output_width / (model_width_m * 1000)
        
        # Convert mm settings to meters (pre-scale)
        diameter_m = (props.mounting_hole_diameter / 1000) / future_scale
        radius_m = diameter_m / 2
        
        depth_m = (props.mounting_hole_depth / 1000) / future_scale
        k_mm = (1.0 / 1000) / future_scale          # DEM units per final mm
        cover = 2.0 * k_mm                          # keep under the terrain surface
        
        # Terrain height over each hole, to keep the hole from breaking through
        from mathutils.bvhtree import BVHTree
        _dg = context.evaluated_depsgraph_get()
        _bvh = BVHTree.FromObject(dem_obj, _dg)
        _mw = dem_obj.matrix_world
        _inv = _mw.inverted()
        _dir = (_inv.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        _top = max(v.z for v in bbox) + 10.0
        def _terrain_min_near(px, py, r):
            vals = []
            for a in range(12):
                for rr in (0.0, r):
                    sx = px + rr * math.cos(a * math.pi / 6)
                    sy = py + rr * math.sin(a * math.pi / 6)
                    hit = _bvh.ray_cast(_inv @ Vector((sx, sy, _top)), _dir)[0]
                    if hit is not None:
                        vals.append((_mw @ hit).z)
            return min(vals) if vals else None
        
        # Extension below surface to ensure clean cut
        extension_m = 1.0
        
        width = max_x - min_x
        height = max_y - min_y
        
        # Inset from corners
        inset_pct = props.mounting_hole_inset / 100.0
        inset_x = width * inset_pct
        inset_y = height * inset_pct
        
        print(f"  Hole diameter: {diameter_m:.3f}m ({props.mounting_hole_diameter:.1f}mm final)")
        print(f"  Hole depth: {props.mounting_hole_depth:.1f}mm final (limited per hole by terrain)")
        print(f"  Corner inset: {inset_pct*100:.0f}%")
        
        # Z coordinates for cylinders (z_top is set per hole below)
        z_bottom = min_z - extension_m
        
        # 4 corner positions
        hole_positions = [
            (min_x + inset_x, min_y + inset_y, "SW"),  # Southwest corner
            (max_x - inset_x, min_y + inset_y, "SE"),  # Southeast corner
            (min_x + inset_x, max_y - inset_y, "NW"),  # Northwest corner
            (max_x - inset_x, max_y - inset_y, "NE"),  # Northeast corner
        ]
        
        # Create cylinder geometry
        # Use 16 segments for a smooth circle
        segments = 16
        
        all_verts = []
        all_faces = []
        vert_offset = 0
        
        for cx, cy, name in hole_positions:
            t_min = _terrain_min_near(cx, cy, radius_m + k_mm)
            this_depth = depth_m
            if t_min is not None:
                this_depth = min(depth_m, t_min - min_z - cover)
            if this_depth < 1.0 * k_mm:
                print(f"    {name} corner: skipped (terrain too low above it)")
                continue
            if this_depth < depth_m - 1e-9:
                print(f"    {name} corner: depth limited to {this_depth / k_mm:.1f}mm by terrain")
            z_top = min_z + this_depth
            # Create circle vertices at bottom and top
            bottom_verts = []
            top_verts = []
            
            for i in range(segments):
                angle = 2 * math.pi * i / segments
                vx = cx + radius_m * math.cos(angle)
                vy = cy + radius_m * math.sin(angle)
                bottom_verts.append((vx, vy, z_bottom))
                top_verts.append((vx, vy, z_top))
            
            # Add center vertices for top and bottom caps
            bottom_center = (cx, cy, z_bottom)
            top_center = (cx, cy, z_top)
            
            # Add vertices to the list
            # Order: bottom circle, top circle, bottom center, top center
            all_verts.extend(bottom_verts)
            all_verts.extend(top_verts)
            all_verts.append(bottom_center)
            all_verts.append(top_center)
            
            v = vert_offset
            
            # Create faces
            # Side faces (quads connecting bottom and top circles)
            for i in range(segments):
                i_next = (i + 1) % segments
                face = (
                    v + i,                    # bottom current
                    v + i_next,               # bottom next
                    v + segments + i_next,    # top next
                    v + segments + i,         # top current
                )
                all_faces.append(face)
            
            # Bottom cap (triangles from center to edge)
            bottom_center_idx = v + 2 * segments
            for i in range(segments):
                i_next = (i + 1) % segments
                face = (bottom_center_idx, v + i_next, v + i)  # Reversed winding for outward normal
                all_faces.append(face)
            
            # Top cap (triangles from center to edge)
            top_center_idx = v + 2 * segments + 1
            for i in range(segments):
                i_next = (i + 1) % segments
                face = (top_center_idx, v + segments + i, v + segments + i_next)
                all_faces.append(face)
            
            vert_offset += 2 * segments + 2  # circle verts + 2 center verts
            
            print(f"    {name} corner: ({cx:.1f}, {cy:.1f})")
        
        # Create mesh
        mesh = bpy.data.meshes.new("Mounting_Holes_Mesh")
        mesh.from_pydata(all_verts, [], all_faces)
        mesh.update()
        
        holes_obj = bpy.data.objects.new("Mounting_Holes_Combined", mesh)
        context.collection.objects.link(holes_obj)
        
        # Apply boolean
        dem_obj = bpy.data.objects.get(dem_obj_name)
        if dem_obj is None or len(dem_obj.data.vertices) == 0:
            print(f"  ERROR: DEM object missing!")
            bpy.data.objects.remove(holes_obj, do_unlink=True)
            return
        
        bpy.context.view_layer.objects.active = dem_obj
        bpy.ops.object.select_all(action='DESELECT')
        dem_obj.select_set(True)
        
        bool_mod = dem_obj.modifiers.new(name="Boolean_MountingHoles", type='BOOLEAN')
        bool_mod.operation = 'DIFFERENCE'
        bool_mod.object = holes_obj
        _set_bool_solver(bool_mod, 'EXACT')  # More reliable than FAST
        
        try:
            bpy.ops.object.modifier_apply(modifier=bool_mod.name)
        except Exception as e:
            print(f"  Boolean failed with EXACT, trying FAST: {e}")
            # Fallback to FAST
            try:
                bool_mod2 = dem_obj.modifiers.new(name="Boolean_MountingHoles_retry", type='BOOLEAN')
                bool_mod2.operation = 'DIFFERENCE'
                bool_mod2.object = holes_obj
                _set_bool_solver(bool_mod2, 'FLOAT')
                bpy.ops.object.modifier_apply(modifier=bool_mod2.name)
            except Exception as e2:
                print(f"  Boolean also failed with FAST: {e2}")
        
        bpy.data.objects.remove(holes_obj, do_unlink=True)
        print(f"✓ Mounting holes added (4 corners)")
    
    def shape_trunk_base(self, context, dem_obj, overlay_objs, props, label_text=None,
                         compass=False, north_arrow=False):
        """Shape the tile underside: thin top band, sloped underside, tapered
        rounded trunk, and (optionally) open-bottom hollow cells.

        Layout, from the top edge down:
          - Edge band: props.trunk_edge_wall of vertical wall below the
            terrain surface at every tile edge.
          - Flare: below the band the underside slopes inward at
            props.trunk_overhang_angle from vertical.
          - Trunk: a rounded rectangle on the bed whose corner arcs are centred
            on the mounting holes (radius = hole radius + props.trunk_hole_margin).
            Its walls lean outward by props.trunk_taper_angle going up, until
            they meet the flare.
          - Cells (props.trunk_hollow == 'AUTO'): the trunk interior, inside a
            wall of props.trunk_wall, is split by ribs of props.cell_rib into
            open-bottom cells. Each cell has a pointed roof sloping at
            props.cell_roof_angle from vertical, so it prints without support.
            A cell is hollowed only if its roof fits under the terrain with
            room to spare; the cell size is chosen per tile to remove the most
            volume. Bosses around the screw holes stay solid.

        Everything is one height field L(x,y): material is kept where
        z >= L(x,y). An "envelope" solid with that underside is intersected
        with the terrain and with every overlay that dips below it.

        Returns (ok, label_obj). label_obj is the separate-colour filename
        label (or None).
        """
        import numpy as np
        from mathutils.bvhtree import BVHTree

        dem_obj_name = dem_obj.name
        # The fast MANIFOLD boolean needs a watertight terrain. Weld any
        # near-duplicate vertices left by earlier booleans and report what's left.
        _b = bmesh.new(); _b.from_mesh(dem_obj.data)
        bmesh.ops.remove_doubles(_b, verts=_b.verts[:], dist=1e-4)
        _nm = sum(1 for e in _b.edges if not e.is_manifold)
        _b.to_mesh(dem_obj.data); _b.free(); dem_obj.data.update()
        print(f"  Terrain before trunk: {len(dem_obj.data.polygons):,} faces, "
              f"{_nm:,} non-manifold edges" + ("" if _nm == 0 else
              " (fast solver will refuse it; the slower EXACT solver is used instead)"))
        mw = dem_obj.matrix_world
        bbox = [mw @ Vector(c) for c in dem_obj.bound_box]
        min_x = min(v.x for v in bbox); max_x = max(v.x for v in bbox)
        min_y = min(v.y for v in bbox); max_y = max(v.y for v in bbox)
        base_z = min(v.z for v in bbox)
        top_z = max(v.z for v in bbox)
        width = max_x - min_x
        height = max_y - min_y
        cx = (min_x + max_x) / 2.0
        cy = (min_y + max_y) / 2.0

        k = width / props.output_width          # DEM units per final mm

        band = props.trunk_edge_wall * k
        cot_f = 1.0 / math.tan(math.radians(props.trunk_overhang_angle))
        cot_r = 1.0 / math.tan(math.radians(props.cell_roof_angle))
        taper = props.trunk_taper_angle
        cot_t = (1.0 / math.tan(math.radians(taper))) if taper > 0.1 else None
        tan_t = math.tan(math.radians(taper)) if taper > 0.1 else 0.0
        hole_r = (props.mounting_hole_diameter / 2.0) * k
        pct = props.mounting_hole_inset / 100.0
        hx = width * pct                         # hole centre inset (W/E)
        hy = height * pct                        # hole centre inset (S/N)
        R0 = hole_r + props.trunk_hole_margin * k  # trunk corner radius
        ix = hx - R0                             # trunk inset at the bed
        iy = hy - R0
        t_wall = props.trunk_wall * k
        gap = props.trunk_edge_gap * k
        s_cap = max(min(ix, iy) - gap, 0.0)      # most the trunk may grow outward
        h_cap = s_cap / tan_t if tan_t > 0 else float("inf")   # height where it stops
        rib = props.cell_rib * k
        boss_r = hole_r + 2.5 * k                # solid boss around each hole

        step = 0.5 * k
        eps = 0.02 * k
        skin = 1.2 * k        # min material between flare underside and terrain
        roof_skin = 1.6 * k   # min material between a cell roof and terrain
        min_cav = 5.0 * k     # a cell needs this much straight wall to be hollowed
        drop = 1.0 * k
        out = 2.0 * k
        tiny = 0.01 * k

        print(f"  Tile: {width/k:.1f} x {height/k:.1f} mm; edge wall "
              f"{props.trunk_edge_wall:.1f} mm; flare {props.trunk_overhang_angle:.0f} deg; "
              f"trunk taper {taper:.0f} deg")
        print(f"  Trunk at the bed: {(width-2*ix)/k:.1f} x {(height-2*iy)/k:.1f} mm, "
              f"corner radius {R0/k:.1f} mm (centred on the holes)")
        if tan_t > 0:
            print(f"  Trunk walls go vertical {props.trunk_edge_gap:.1f} mm from the edge, "
                  f"{h_cap/k:.0f} mm above the bed")
        if ix < 1.0 * k or iy < 1.0 * k:
            print("  WARNING: trunk inset under 1 mm (holes too close to the edge "
                  "or Wall Past Holes too large). Skipping trunk base.")
            return False, None

        # ---------------------------------------------------------------
        # Terrain sampling
        # ---------------------------------------------------------------
        depsgraph = context.evaluated_depsgraph_get()
        bvh = BVHTree.FromObject(dem_obj, depsgraph)
        inv = mw.inverted()
        ray_dir = (inv.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        ray_z = top_z + 10.0 * k

        def sample(x, y):
            x = min(max(x, min_x + tiny), max_x - tiny)
            y = min(max(y, min_y + tiny), max_y - tiny)
            hit, _n, _i, _d = bvh.ray_cast(inv @ Vector((x, y, ray_z)), ray_dir)
            return np.nan if hit is None else (mw @ hit).z

        # Coarse uniform grid for all terrain samples and decisions
        xs0 = np.arange(min_x - out, max_x + out + step * 0.5, step)
        ys0 = np.arange(min_y - out, max_y + out + step * 0.5, step)
        T0 = np.empty((len(ys0), len(xs0)))
        for j, y in enumerate(ys0):
            for i, x in enumerate(xs0):
                T0[j, i] = sample(x, y)
        print(f"  Sampled terrain on {len(xs0)} x {len(ys0)} grid")

        def edge_profile(coords, fixed_is_x, fixed):
            prof = np.empty(len(coords))
            for i, c in enumerate(coords):
                vals = [sample(fixed, c + d) if fixed_is_x else sample(c + d, fixed)
                        for d in (-0.5 * step, 0.0, 0.5 * step)]
                vals = [v for v in vals if not np.isnan(v)]
                prof[i] = min(vals) if vals else np.nan
            return prof

        prof_w0 = edge_profile(ys0, True, min_x)
        prof_e0 = edge_profile(ys0, True, max_x)
        prof_s0 = edge_profile(xs0, False, min_y)
        prof_n0 = edge_profile(xs0, False, max_y)

        # ---------------------------------------------------------------
        # Footprints (signed distance, negative inside)
        # ---------------------------------------------------------------
        def sdf_rrect(X, Y, half_x, half_y, r):
            r = max(r, 1e-9)
            qx = np.abs(X - cx) - (half_x - r)
            qy = np.abs(Y - cy) - (half_y - r)
            outside = np.hypot(np.maximum(qx, 0.0), np.maximum(qy, 0.0))
            inside = np.minimum(np.maximum(qx, qy), 0.0)
            return outside + inside - r

        bhx, bhy = width / 2.0 - ix, height / 2.0 - iy          # trunk at bed
        ihx, ihy = bhx - t_wall, bhy - t_wall                   # cell region
        ir = max(R0 - t_wall, 0.0)
        holes = [(min_x + hx, min_y + hy), (max_x - hx, min_y + hy),
                 (min_x + hx, max_y - hy), (max_x - hx, max_y - hy)]

        def cell_roof(X, Y, U, d_in, d_boss, rect):
            """Roof base height z0 for one cell (None if it has no interior),
            plus the in-cell mask and distance-to-wall used for the roof."""
            x0, x1, y0, y1 = rect
            d = np.minimum.reduce([X - x0, x1 - X, Y - y0, y1 - Y, d_in, d_boss])
            m = d > 0
            if not m.any():
                return None, m, d
            return float(np.min(U[m] - d[m] * cot_r)), m, d

        # Adaptive cells (quadtree), like adaptive cubic infill: try one cell
        # over the whole trunk; if its pointed roof fits under the terrain with
        # at least min_cav of straight wall, keep it, otherwise split it in
        # four (or in two, along the long side of a long node) and try again,
        # down to props.cell_min_size. Nodes that never fit stay solid.
        cells = []
        if props.trunk_hollow == 'AUTO' and ihx > 5 * k and ihy > 5 * k:
            X0, Y0 = np.meshgrid(xs0, ys0)
            U0 = np.where(np.isnan(T0), -np.inf, T0 - roof_skin)
            d_in0 = -sdf_rrect(X0, Y0, ihx, ihy, ir)
            d_boss0 = np.min(np.stack([np.hypot(X0 - hxx, Y0 - hyy) - boss_r
                                       for hxx, hyy in holes]), axis=0)
            root = (cx - ihx, cx + ihx, cy - ihy, cy + ihy)
            min_node = max(props.cell_min_size * k, 4 * rib)

            def cell_rect(node):
                x0, x1, y0, y1 = node
                h = rib / 2.0
                return (x0 + (h if x0 > root[0] + 1e-9 else 0.0),
                        x1 - (h if x1 < root[1] - 1e-9 else 0.0),
                        y0 + (h if y0 > root[2] + 1e-9 else 0.0),
                        y1 - (h if y1 < root[3] - 1e-9 else 0.0))

            def visit(node):
                rect = cell_rect(node)
                # only the coarse-grid window around this node
                i0 = max(int(np.searchsorted(xs0, rect[0])) - 1, 0)
                i1 = min(int(np.searchsorted(xs0, rect[1])) + 1, len(xs0))
                j0 = max(int(np.searchsorted(ys0, rect[2])) - 1, 0)
                j1 = min(int(np.searchsorted(ys0, rect[3])) + 1, len(ys0))
                win = (slice(j0, j1), slice(i0, i1))
                z0, _m, _d = cell_roof(X0[win], Y0[win], U0[win], d_in0[win], d_boss0[win], rect)
                if z0 is not None and z0 - base_z >= min_cav:
                    cells.append(rect)
                    return
                x0, x1, y0, y1 = node
                w, h = x1 - x0, y1 - y0
                split_x = w / 2.0 >= min_node and w >= 0.67 * h
                split_y = h / 2.0 >= min_node and h >= 0.67 * w
                if not (split_x or split_y):
                    return                      # too small to split: stays solid
                xm, ym = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                xsp = [(x0, xm), (xm, x1)] if split_x else [(x0, x1)]
                ysp = [(y0, ym), (ym, y1)] if split_y else [(y0, y1)]
                for (a, b) in xsp:
                    for (c, d) in ysp:
                        visit((a, b, c, d))

            visit(root)
            if cells:
                sizes = sorted(set(round(max(r[1] - r[0], r[3] - r[2]) / k) for r in cells), reverse=True)
                print(f"  Hollow cells: {len(cells)} (sizes {', '.join(f'{s} mm' for s in sizes)})")
            else:
                print("  Hollow cells: tile too shallow for any to fit; trunk stays solid")

        # ---------------------------------------------------------------
        # Final grid: coarse grid plus exact break lines
        # ---------------------------------------------------------------
        def axis_lines(lo, hi, inset, bounds):
            special = [lo, hi, lo + inset, hi - inset]
            if tan_t > 0 and s_cap > 0:
                # exact grid lines where the trunk wall turns vertical
                special += [lo + gap - eps, lo + gap, hi - gap, hi - gap + eps]
            for (a, b) in bounds:
                special += [a, a + eps, b - eps, b]
            uni = np.arange(lo - out, hi + out + step * 0.5, step)
            sp = np.array(sorted(set(special)))
            keep = [u for u in uni if np.min(np.abs(sp - u)) > eps * 1.5]
            return np.array(sorted(keep + list(sp)))

        xs = axis_lines(min_x, max_x, ix, [(r[0], r[1]) for r in cells])
        ys = axis_lines(min_y, max_y, iy, [(r[2], r[3]) for r in cells])
        nx, ny = len(xs), len(ys)

        # Terrain at the final grid: bilinear from the coarse samples
        def interp2(xq, yq):
            T0f = np.where(np.isnan(T0), np.inf, T0)
            i = np.clip(np.searchsorted(xs0, xq) - 1, 0, len(xs0) - 2)
            j = np.clip(np.searchsorted(ys0, yq) - 1, 0, len(ys0) - 2)
            tx = np.clip((xq - xs0[i]) / step, 0, 1)
            ty = np.clip((yq - ys0[j]) / step, 0, 1)
            J, I = np.meshgrid(j, i, indexing='ij')
            TY, TX = np.meshgrid(ty, tx, indexing='ij')
            return ((T0f[J, I] * (1 - TX) + T0f[J, I + 1] * TX) * (1 - TY) +
                    (T0f[J + 1, I] * (1 - TX) + T0f[J + 1, I + 1] * TX) * TY)
        T = interp2(xs, ys)

        def prof_at(coords, coords0, prof0):
            p = np.where(np.isnan(prof0), -1e18, prof0)
            v = np.interp(coords, coords0, p)
            return np.where(v < -1e17, np.nan, v)
        prof_w = prof_at(ys, ys0, prof_w0); prof_e = prof_at(ys, ys0, prof_e0)
        prof_s = prof_at(xs, xs0, prof_s0); prof_n = prof_at(xs, xs0, prof_n0)

        X, Y = np.meshgrid(xs, ys)
        uw = np.maximum(X - min_x, 0.0); ue = np.maximum(max_x - X, 0.0)
        us = np.maximum(Y - min_y, 0.0); un = np.maximum(max_y - Y, 0.0)

        def flare(prof, u):
            f = prof - band - u * cot_f
            return np.where(np.isnan(f), -np.inf, f)
        L_flare = np.maximum.reduce([flare(prof_w[:, None], uw), flare(prof_e[:, None], ue),
                                     flare(prof_s[None, :], us), flare(prof_n[None, :], un)])
        sdf_base = sdf_rrect(X, Y, bhx, bhy, R0)
        deep = base_z - drop
        # The trunk wall continues below the bed (down to `deep`) rather than
        # stopping exactly at it: a surface lying in the same plane as the
        # tile's flat bottom makes the EXACT boolean blow up.
        if cot_t is None:
            Z_taper = np.where(sdf_base > 0, np.inf, deep)
        else:
            Z_taper = np.maximum(base_z + sdf_base * cot_t, deep)
            # Stop leaning outward Trunk Edge Gap short of the tile edge: above
            # that height the trunk wall is vertical, so on tall tiles the
            # flare still has room and tiles only touch along the edge wall.
            Z_taper = np.where(sdf_base > s_cap + tiny, np.inf, Z_taper)
        L = np.minimum(L_flare, Z_taper)
        active = L > deep

        # Skin limit near the edges, then keep descending inward past any dip
        inside = (X >= min_x) & (X <= max_x) & (Y >= min_y) & (Y <= max_y)
        need = active & inside
        Tp = np.pad(np.where(np.isfinite(T), T, np.inf), 1, constant_values=np.inf)
        Tmin = np.min(np.stack([Tp[dj:dj + ny, di:di + nx]
                                for dj in range(3) for di in range(3)]), axis=0)
        L_skin = np.where(need, np.minimum(L, Tmin - skin), L)
        clamped = need & (L_skin < L - 1e-9)
        L = L_skin
        if clamped.any():
            mid_x = (xs > min_x + ix) & (xs < max_x - ix)
            mid_y = (ys > min_y + iy) & (ys < max_y - iy)

            def sweep(Lv, Cv, coords, inward_rows, lanes):
                cap = np.full(Lv.shape[1], np.inf)
                prev = None
                for r in inward_rows:
                    if prev is not None:
                        cap = cap - abs(coords[r] - coords[prev]) * cot_f
                    cap = np.where(Cv[r] & lanes, np.minimum(cap, Lv[r]), cap)
                    Lv[r] = np.where(lanes, np.minimum(Lv[r], cap), Lv[r])
                    prev = r
            sweep(L.T, clamped.T, xs, [i for i in range(nx) if min_x <= xs[i] <= min_x + ix], mid_y)
            sweep(L.T, clamped.T, xs, [i for i in range(nx) if max_x - ix <= xs[i] <= max_x][::-1], mid_y)
            sweep(L, clamped, ys, [j for j in range(ny) if min_y <= ys[j] <= min_y + iy], mid_x)
            sweep(L, clamped, ys, [j for j in range(ny) if max_y - iy <= ys[j] <= max_y][::-1], mid_x)
            print(f"  Skin limit applied at {int(clamped.sum()):,} points (terrain dips near an edge)")
        L = np.maximum(L, deep)

        if cells:
            U = np.where(np.isfinite(T), T - roof_skin, -np.inf)
            d_in = -sdf_rrect(X, Y, ihx, ihy, ir)
            d_boss = np.min(np.stack([np.hypot(X - hxx, Y - hyy) - boss_r
                                      for hxx, hyy in holes]), axis=0)
            C = np.full(X.shape, -np.inf)
            for rect in cells:
                z0, m, d = cell_roof(X, Y, U, d_in, d_boss, rect)
                if z0 is not None:
                    C[m] = z0 + d[m] * cot_r
            L = np.maximum(L, C)

        # ---------------------------------------------------------------
        # Envelope solid
        # ---------------------------------------------------------------
        all_objs = [dem_obj] + [o for o in overlay_objs if o is not None]
        z_top = max(max((o.matrix_world @ Vector(c)).z for c in o.bound_box)
                    for o in all_objs) + 5.0 * k

        bm = bmesh.new()
        bot = {}

        def bv(j, i):
            v = bot.get((j, i))
            if v is None:
                v = bm.verts.new((xs[i], ys[j], L[j, i]))
                bot[(j, i)] = v
            return v

        # With no cells, the middle of the trunk is flat: one polygon instead
        # of thousands of triangles keeps the boolean fast.
        flat = None
        if not cells:
            c = 0.3 * R0 + eps
            fx = [i for i in range(nx) if min_x + ix + c <= xs[i] <= max_x - ix - c]
            fy = [j for j in range(ny) if min_y + iy + c <= ys[j] <= max_y - iy - c]
            if len(fx) > 2 and len(fy) > 2 and np.all(L[fy[0]:fy[-1] + 1, fx[0]:fx[-1] + 1] <= deep + 1e-9):
                flat = (fx[0], fx[-1], fy[0], fy[-1])
        for j in range(ny - 1):
            for i in range(nx - 1):
                if flat and flat[0] <= i < flat[1] and flat[2] <= j < flat[3]:
                    continue
                a, b, c_, d = bv(j, i), bv(j, i + 1), bv(j + 1, i + 1), bv(j + 1, i)
                bm.faces.new((a, d, c_)); bm.faces.new((a, c_, b))
        if flat:
            ia, ib, ja, jb = flat
            floor = ([bv(ja, i) for i in range(ia, ib + 1)] +
                     [bv(j, ib) for j in range(ja + 1, jb + 1)] +
                     [bv(jb, i) for i in range(ib - 1, ia - 1, -1)] +
                     [bv(j, ia) for j in range(jb - 1, ja, -1)])
            bm.faces.new(list(reversed(floor)))
        ring = ([(0, i) for i in range(nx)] + [(j, nx - 1) for j in range(1, ny)] +
                [(ny - 1, i) for i in range(nx - 2, -1, -1)] + [(j, 0) for j in range(ny - 2, 0, -1)])
        top = [bm.verts.new((xs[i], ys[j], z_top)) for (j, i) in ring]
        bm.faces.new(top)
        for n in range(len(ring)):
            m = (n + 1) % len(ring)
            bm.faces.new((bv(*ring[n]), bv(*ring[m]), top[m], top[n]))
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        env_mesh = bpy.data.meshes.new("Trunk_Envelope_Mesh")
        bm.to_mesh(env_mesh)
        bm.free()
        env = bpy.data.objects.new("Trunk_Envelope", env_mesh)
        context.collection.objects.link(env)
        print(f"  Envelope: {len(env_mesh.polygons):,} faces")

        # ---------------------------------------------------------------
        # Filename label, compass letters and north arrow: flush inlays in
        # the trunk faces (one separate-colour part, exported as _label.stl)
        # ---------------------------------------------------------------
        label_obj = None
        parts = []                      # inlay objects, joined at the end
        bottom_used = []                # (x0, x1, y0, y1) already taken on the bottom
        denom = 1.0 - tan_t * cot_f
        margin = 1.0 * k
        st, ct = math.sin(math.radians(taper)), math.cos(math.radians(taper))
        if cot_t is None:
            st, ct = 0.0, 1.0
        # name: (edge profile, coords along face, face centre, inset, outward, right,
        #        base point fn(along offset, height), half length of the straight part)
        faces = {
            "south": (prof_s, xs, cx, iy, (0.0, -1.0), (1.0, 0.0),
                      lambda a, sh: (cx + a, min_y + iy - sh * tan_t), width / 2 - hx),
            "east": (prof_e, ys, cy, ix, (1.0, 0.0), (0.0, 1.0),
                     lambda a, sh: (max_x - ix + sh * tan_t, cy + a), height / 2 - hy),
            "west": (prof_w, ys, cy, ix, (-1.0, 0.0), (0.0, -1.0),
                     lambda a, sh: (min_x + ix - sh * tan_t, cy - a), height / 2 - hy),
            "north": (prof_n, xs, cx, iy, (0.0, 1.0), (-1.0, 0.0),
                      lambda a, sh: (cx - a, max_y - iy + sh * tan_t), width / 2 - hx),
        }
        room_report = {}

        def face_room(name, along, half_span):
            """Height of the trunk face (above the bed) over a stretch of it."""
            prof, coords, centre, inset, out_v, right_v, _bp, _hl = faces[name]
            # `along` runs in the face's reading direction; convert to coords
            sign = right_v[0] + right_v[1]
            c0 = centre + sign * along
            sel = (coords >= c0 - half_span) & (coords <= c0 + half_span)
            pv = prof[sel]
            pv = pv[~np.isnan(pv)]
            if len(pv) == 0 or denom <= 0:
                return 0.0
            # Only the leaning part of the wall: above h_cap it is vertical
            return min(max((pv.min() - band - base_z - inset * cot_f) / denom, 0.0), h_cap)

        def put_on_face(name, text, h, along):
            _p, _c, _ce, _i, (ox, oy), (rx, ry), base_pt, _hl = faces[name]
            sh = margin + h / 2.0
            px, py = base_pt(along, sh)
            basis = ((rx, ry, 0.0), (ox * st, oy * st, ct), (ox * ct, oy * ct, -st))
            part, cutter = self._make_inlay_label(
                context, text, h, props.label_depth * k, Vector((px, py, base_z + sh)),
                0.0, k, basis=basis)
            ok = self._boolean_apply(env, cutter, 'DIFFERENCE', f"'{text}' recess")
            bpy.data.objects.remove(cutter, do_unlink=True)
            if not ok:
                bpy.data.objects.remove(part, do_unlink=True)
                return None
            parts.append(part)
            return part

        def width_along(obj, right):
            co = [obj.matrix_world @ v.co for v in obj.data.vertices]
            pr = [c.x * right[0] + c.y * right[1] for c in co]
            return max(pr) - min(pr)

        def bottom_spot(half_w, half_h, prefer_north=False):
            """Centre of a solid patch on the bottom, inside the trunk, clear of
            hollow cells and of anything already placed there."""
            ys_try = np.arange(min_y + iy + half_h + 1.5 * k, max_y - iy - half_h, 2.0 * k)
            if prefer_north:
                ys_try = ys_try[::-1]
            xs_try = np.arange(min_x + ix + half_w + 1.5 * k, max_x - ix - half_w, 4.0 * k)
            cands = [(cx, yy) for yy in ys_try] + [(xx, yy) for yy in ys_try[::2] for xx in xs_try]
            for (px, py) in cands:
                if any(px - half_w < r[1] and px + half_w > r[0] and
                       py - half_h < r[3] and py + half_h > r[2] for r in bottom_used):
                    continue
                mx = (xs >= px - half_w) & (xs <= px + half_w)
                my = (ys >= py - half_h) & (ys <= py + half_h)
                sub = np.ix_(my, mx)
                if np.all(L[sub] <= deep + 1e-9) and np.all(sdf_base[sub] < -1.0 * k):
                    bottom_used.append((px - half_w, px + half_w, py - half_h, py + half_h))
                    return px, py
            return None

        BOTTOM = ((-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0))   # reads from below

        def put_on_bottom(text, h, spot):
            part, cutter = self._make_inlay_label(
                context, text, h, props.label_depth * k, Vector((spot[0], spot[1], base_z)),
                0.0, k, basis=BOTTOM)
            ok = self._boolean_apply(env, cutter, 'DIFFERENCE', f"'{text}' recess")
            bpy.data.objects.remove(cutter, do_unlink=True)
            if not ok:
                bpy.data.objects.remove(part, do_unlink=True)
                return None
            parts.append(part)
            return part

        h_label = props.label_height * k

        # 1. Filename digits: first trunk face with room (S, E, W, N), else the bottom
        label_face, label_half = None, 0.0
        if label_text:
            est_half = 0.4 * h_label * len(label_text) + 2 * k
            for name in ("south", "east", "west", "north"):
                avail = face_room(name, 0.0, est_half)
                room_report[name] = avail
                h = min(h_label, avail - 2 * margin)
                if h < 2.5 * k:
                    continue
                part = put_on_face(name, label_text, h, 0.0)
                if part:
                    label_face = name
                    label_half = width_along(part, faces[name][5]) / 2.0
                    print(f"  Label '{label_text}' inlaid in {name} trunk face ({h/k:.1f} mm tall)")
                    break
            if label_face is None:
                spot = bottom_spot(0.4 * h_label * len(label_text) + 1.0 * k, h_label / 2 + 1.0 * k)
                if spot and put_on_bottom(label_text, h_label, spot):
                    print(f"  Label '{label_text}' inlaid in the bottom (trunk faces too short: "
                          + ", ".join(f"{n} {v/k:.1f}" for n, v in room_report.items())
                          + " mm); reads from below")
                else:
                    print("  Label skipped: trunk faces too short and no solid patch on the bottom")

        # 2. Compass letters, one per trunk face where there is room. On the
        #    face that carries the filename, the letter goes beside it.
        placed_letters = []
        if compass:
            for name, letter in (("north", "N"), ("east", "E"), ("south", "S"), ("west", "W")):
                half_len = faces[name][7]
                h = h_label
                along = 0.0
                if name == label_face:
                    along = label_half + 3.0 * k + 0.4 * h
                    if along + 0.4 * h > half_len - 2 * k:
                        continue
                avail = face_room(name, along, 0.5 * h + 1.0 * k)
                h = min(h, avail - 2 * margin)
                if h < 3.0 * k:
                    continue
                if name == label_face:
                    along = label_half + 3.0 * k + 0.4 * h
                if put_on_face(name, letter, h, along):
                    placed_letters.append(letter)
            if placed_letters:
                print(f"  Compass letters on trunk faces: {', '.join(placed_letters)}"
                      + ("" if len(placed_letters) == 4 else
                         f" (no room for {', '.join(l for l in 'NESW' if l not in placed_letters)})"))
            else:
                print("  Compass letters: no trunk face tall enough")

        # 3. North arrow on the bottom, only when north isn't marked on a wall
        if north_arrow and "N" not in placed_letters:
            H = 1.6 * h_label
            spot = bottom_spot(0.3 * H + 1.0 * k, (H + 1.5 * k + h_label) / 2 + 1.0 * k,
                               prefer_north=True)
            if spot:
                ax, ay = spot[0], spot[1] - (h_label + 1.5 * k) / 2      # N goes past the tip
                outline = [(0.0, 0.5), (0.3, 0.05), (0.09, 0.05), (0.09, -0.5),
                           (-0.09, -0.5), (-0.09, 0.05), (-0.3, 0.05)]
                pts = [(ax + u * H, ay + w * H) for (u, w) in outline]
                for nm, lo, hi in (("Arrow", base_z, base_z + props.label_depth * k),
                                   ("Arrow_Cutter", base_z - 0.3 * k, base_z + props.label_depth * k)):
                    bmA = bmesh.new()
                    vb = [bmA.verts.new((x, y, lo)) for (x, y) in pts]
                    vt = [bmA.verts.new((x, y, hi)) for (x, y) in pts]
                    bmA.faces.new(vb[::-1]); bmA.faces.new(vt)
                    for i in range(len(pts)):
                        j = (i + 1) % len(pts)
                        bmA.faces.new((vb[i], vb[j], vt[j], vt[i]))
                    bmesh.ops.recalc_face_normals(bmA, faces=bmA.faces[:])
                    meA = bpy.data.meshes.new(nm); bmA.to_mesh(meA); bmA.free()
                    obA = bpy.data.objects.new(nm, meA); context.collection.objects.link(obA)
                    if nm == "Arrow":
                        arrow_part = obA
                    else:
                        arrow_cut = obA
                ok = self._boolean_apply(env, arrow_cut, 'DIFFERENCE', "arrow recess")
                bpy.data.objects.remove(arrow_cut, do_unlink=True)
                if ok:
                    parts.append(arrow_part)
                    put_on_bottom("N", h_label, (spot[0], spot[1] + (H + 1.5 * k) / 2))
                    print("  North arrow inlaid in the bottom (no room for N on the north wall)")
                else:
                    bpy.data.objects.remove(arrow_part, do_unlink=True)
            else:
                print("  North arrow skipped: no solid patch on the bottom")

        # Join every inlay into one label object
        if parts:
            bpy.ops.object.select_all(action='DESELECT')
            for o in parts:
                o.select_set(True)
            context.view_layer.objects.active = parts[0]
            if len(parts) > 1:
                bpy.ops.object.join()
            label_obj = context.view_layer.objects.active
            label_obj.name = "Label"

        # ---------------------------------------------------------------
        # Intersect terrain and overlays with the envelope
        # ---------------------------------------------------------------
        L_grid = (xs, ys, L)
        terrain_ok = self._boolean_apply(dem_obj, env, 'INTERSECT', "Terrain", keep_on_fail=True)
        if terrain_ok:
            for obj in overlay_objs:
                if obj is None or obj.type != 'MESH' or len(obj.data.vertices) == 0:
                    continue
                if self._dips_below_envelope(obj, L_grid):
                    # Solid booleans mangle meshes that aren't watertight (road
                    # and trail ribbons often aren't), so only clip closed ones.
                    _b = bmesh.new(); _b.from_mesh(obj.data)
                    _open = any(not e.is_manifold for e in _b.edges)
                    _b.free()
                    if _open:
                        print(f"    {obj.name}: not watertight; left unclipped under the trunk")
                        continue
                    self._boolean_apply(obj, env, 'INTERSECT', obj.name, keep_on_fail=True,
                                        nochange_ok=True)
        elif label_obj:
            bpy.data.objects.remove(label_obj, do_unlink=True)
            label_obj = None

        bpy.data.objects.remove(env, do_unlink=True)
        if env_mesh.users == 0:
            bpy.data.meshes.remove(env_mesh)
        print("✓ Trunk base shaped" if terrain_ok else
              "  WARNING: trunk base could not be applied; tile keeps straight sides")
        return terrain_ok, label_obj

    def add_box_side_label(self, context, dem_obj, text, props):
        """Inlay the label flush into the south wall of a plain (box) tile."""
        import numpy as np
        from mathutils.bvhtree import BVHTree
        mw = dem_obj.matrix_world
        bbox = [mw @ Vector(c) for c in dem_obj.bound_box]
        min_x = min(v.x for v in bbox); max_x = max(v.x for v in bbox)
        min_y = min(v.y for v in bbox)
        base_z = min(v.z for v in bbox); top_z = max(v.z for v in bbox)
        k = (max_x - min_x) / props.output_width
        cx = (min_x + max_x) / 2.0
        dg = context.evaluated_depsgraph_get()
        bvh = BVHTree.FromObject(dem_obj, dg)
        inv = mw.inverted()
        d = (inv.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        span = props.label_height * k * 0.75 * len(text) / 2 + 2 * k
        zs = []
        for x in np.linspace(cx - span, cx + span, 60):
            hit = bvh.ray_cast(inv @ Vector((x, min_y + 0.01 * k, top_z + 10 * k)), d)[0]
            if hit is not None:
                zs.append((mw @ hit).z)
        if not zs:
            print("  Label skipped: could not find the south edge")
            return None
        avail = min(zs) - base_z
        h_txt = min(props.label_height * k, avail - 2.0 * k)
        if h_txt < 2.5 * k:
            # Too short: inlay in the bottom centre instead, reading from below
            cy = (min_y + max(v.y for v in bbox)) / 2.0
            label_obj, cutter = self._make_inlay_label(
                context, text, props.label_height * k, props.label_depth * k,
                Vector((cx, cy, base_z)), 0.0, k,
                basis=((-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0)))
            print(f"  South wall only ~{avail/k:.1f} mm tall; label goes on the bottom")
        else:
            origin = Vector((cx, min_y, base_z + 1.0 * k + h_txt / 2.0))
            label_obj, cutter = self._make_inlay_label(context, text, h_txt,
                                                       props.label_depth * k, origin, 0.0, k)
        ok = self._boolean_apply(dem_obj, cutter, 'DIFFERENCE', "label recess")
        bpy.data.objects.remove(cutter, do_unlink=True)
        if not ok:
            bpy.data.objects.remove(label_obj, do_unlink=True)
            return None
        print(f"  Label '{text}' inlaid in south wall ({h_txt/k:.1f} mm tall)")
        return label_obj
    
    def _tile_dir(self, props):
        """Folder this tile's files go into (created if needed)."""
        name = os.path.splitext(os.path.basename(props.dem_file))[0]
        root = bpy.path.abspath(props.output_path) if props.output_path else ""
        if not (root and os.path.isdir(root)):
            root = os.path.dirname(props.dem_file)
        folder = os.path.join(root, name) if props.output_tile_folders else root
        os.makedirs(folder, exist_ok=True)
        return folder

    def _output_base(self, props, suffix):
        name = os.path.splitext(os.path.basename(props.dem_file))[0]
        return os.path.join(self._tile_dir(props), f"{name}{suffix}")

    def bake_imagery_texture(self, context, dem_obj, props):
        """Render the satellite imagery for this tile into a PNG texture.

        Runs before scaling, while the terrain is still in DEM coordinates.
        The texture is a north-up image of exactly the tile's footprint,
        resampled from every GeoTIFF in props.imagery_folder that covers it
        (reprojected if the imagery uses a different coordinate system).
        A strip of the base colour is added along the bottom of the image:
        sides, underside and cells are mapped there, so only the upward-facing
        terrain carries the photo.

        Returns a dict used later by export_textured_terrain(), or None.
        """
        import numpy as np
        folder = bpy.path.abspath(props.imagery_folder)
        index = _imagery_index(folder)
        if not index:
            print(f"  Imagery: no GeoTIFFs found in {folder}")
            return None
        dem_epsg = _dem_crs_epsg(context, props)
        if dem_epsg is None:
            print("  Imagery: the DEM's coordinate system is unknown; set Raster CRS "
                  "(e.g. EPSG:2232) under DEM import")
            return None

        mw = dem_obj.matrix_world
        bbox = [mw @ Vector(c) for c in dem_obj.bound_box]
        ox, oy = _geoscn_origin(context.scene)
        x0 = min(v.x for v in bbox) + ox; x1 = max(v.x for v in bbox) + ox
        y0 = min(v.y for v in bbox) + oy; y1 = max(v.y for v in bbox) + oy

        N = int(props.imagery_resolution)
        M = max(16, int(round(N * (y1 - y0) / (x1 - x0))))
        pad = IMAGERY_PAD
        base = np.array([round(c * 255) for c in props.imagery_base_color[:3]], dtype=np.uint8)
        tex = np.empty((M, N, 3), dtype=np.uint8)
        filled = np.zeros((M, N), dtype=bool)
        xs = x0 + (np.arange(N) + 0.5) * (x1 - x0) / N
        ys = y1 - (np.arange(M) + 0.5) * (y1 - y0) / M        # row 0 = north edge

        used = []
        reprojected = set()
        # An image named like the DEM tile (per-tile imagery from the QGIS
        # plugin) goes first; once the tile is covered the rest are skipped.
        _stem = os.path.splitext(os.path.basename(props.dem_file))[0].lower()
        index = sorted(index, key=lambda e: os.path.splitext(os.path.basename(e[0]))[0].lower() != _stem)
        for path, hdr in index:
            img_epsg = int(props.imagery_crs.upper().replace("EPSG:", "")) \
                if props.imagery_crs.strip() else hdr.get("epsg")
            if img_epsg is None:
                print(f"  Imagery: {os.path.basename(path)} has no CRS; set Imagery CRS")
                continue
            try:
                cx, cy = transform_points([x0, x1, x1, x0, (x0 + x1) / 2],
                                          [y0, y0, y1, y1, (y0 + y1) / 2], dem_epsg, img_epsg)
            except ValueError as e:
                print(f"  Imagery: {e}")
                return None
            ix0 = hdr["x0"]; ix1 = hdr["x0"] + hdr["width"] * hdr["sx"]
            iy1 = hdr["y0"]; iy0 = hdr["y0"] - hdr["height"] * hdr["sy"]
            if max(cx) < ix0 or min(cx) > ix1 or max(cy) < iy0 or min(cy) > iy1:
                continue
            rgb = _imagery_pixels(path)
            h, w, _ = rgb.shape
            hit_any = False
            for r0 in range(0, M, 256):
                r1 = min(M, r0 + 256)
                X, Y = np.meshgrid(xs, ys[r0:r1])
                if img_epsg != dem_epsg:
                    X, Y = transform_points(X.ravel(), Y.ravel(), dem_epsg, img_epsg)
                    X = np.asarray(X).reshape(r1 - r0, N); Y = np.asarray(Y).reshape(r1 - r0, N)
                col = (X - hdr["x0"]) / hdr["sx"] - 0.5
                row = (hdr["y0"] - Y) / hdr["sy"] - 0.5
                inside = (col >= 0) & (col <= w - 1) & (row >= 0) & (row <= h - 1)
                todo = inside & ~filled[r0:r1]
                if not todo.any():
                    continue
                c = col[todo]; r = row[todo]
                c0 = np.minimum(np.floor(c).astype(np.int64), w - 2); r0i = np.minimum(np.floor(r).astype(np.int64), h - 2)
                fc = (c - c0)[:, None]; fr = (r - r0i)[:, None]
                p = (rgb[r0i, c0] * (1 - fc) * (1 - fr) + rgb[r0i, c0 + 1] * fc * (1 - fr) +
                     rgb[r0i + 1, c0] * (1 - fc) * fr + rgb[r0i + 1, c0 + 1] * fc * fr)
                # Pure black is "no data" in most orthophoto products
                ok = p.max(axis=1) > 0.5
                block = tex[r0:r1]; fblock = filled[r0:r1]
                idx = np.nonzero(todo)
                sel = (idx[0][ok], idx[1][ok])
                block[sel] = np.clip(p[ok] + 0.5, 0, 255).astype(np.uint8)
                fblock[sel] = True
                hit_any = True
            if hit_any:
                used.append(os.path.basename(path))
                if img_epsg != dem_epsg:
                    reprojected.add(img_epsg)
            if filled.all():
                break

        coverage = filled.mean()
        if coverage == 0:
            print("  Imagery: no GeoTIFF in the folder covers this tile")
            return None
        tex[~filled] = base
        out = np.empty((M + pad, N, 3), dtype=np.uint8)
        out[:M] = tex
        out[M:] = base
        png = self._output_base(props, "_terrain") + ".png"
        write_png_rgb(png, out)
        print(f"  Imagery: {N} x {M} px texture from {', '.join(used)}; "
              f"{coverage*100:.1f}% of the tile covered"
              + ("" if coverage > 0.999 else " (gaps use the base color)"))
        for e in sorted(reprojected):
            print(f"  Imagery reprojected EPSG:{e} -> EPSG:{dem_epsg}")
        return {"png": png, "M": M, "N": N, "pad": pad, "tex": out}

    def export_textured_terrain(self, context, dem_obj, props, info):
        """UV-map the (scaled, exported) terrain to the baked texture and
        export it as a textured OBJ (and/or GLB) next to the STLs."""
        import numpy as np
        me = dem_obj.data
        nv = len(me.vertices); nl = len(me.loops); npoly = len(me.polygons)
        co = np.empty(nv * 3); me.vertices.foreach_get("co", co); co = co.reshape(nv, 3)
        m = np.array(dem_obj.matrix_world)
        co = co @ m[:3, :3].T + m[:3, 3]
        vi = np.empty(nl, dtype=np.int64); me.loops.foreach_get("vertex_index", vi)
        nrm = np.empty(npoly * 3); me.polygons.foreach_get("normal", nrm); nrm = nrm.reshape(npoly, 3)
        totals = np.empty(npoly, dtype=np.int64); me.polygons.foreach_get("loop_total", totals)
        poly_of_loop = np.repeat(np.arange(npoly), totals)
        top = (nrm @ m[:3, :3].T)[:, 2] > 0.01          # upward-facing faces get the photo
        x0, x1 = co[:, 0].min(), co[:, 0].max()
        y0, y1 = co[:, 1].min(), co[:, 1].max()
        M, N, pad = info["M"], info["N"], info["pad"]
        H = M + pad
        u = (co[vi, 0] - x0) / (x1 - x0)
        v = (pad + (co[vi, 1] - y0) / (y1 - y0) * M) / H
        u = np.clip(u, 0.5 / N, 1 - 0.5 / N)
        v = np.clip(v, (pad + 0.5) / H, 1 - 0.5 / H)
        side = ~top[poly_of_loop]
        u[side] = 0.5
        v[side] = (pad / 2) / H
        for layer in list(me.uv_layers):
            me.uv_layers.remove(layer)
        uvl = me.uv_layers.new(name="Imagery")
        uvl.data.foreach_set("uv", np.column_stack([u, v]).ravel().astype(np.float32))

        img = bpy.data.images.load(info["png"], check_existing=False)
        mat = bpy.data.materials.new("Terrain_Imagery")
        mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
        tex_node = nt.nodes.new('ShaderNodeTexImage')
        tex_node.image = img
        tex_node.interpolation = 'Closest'
        nt.links.new(tex_node.outputs['Color'], bsdf.inputs['Base Color'])
        me.materials.clear()
        me.materials.append(mat)

        bpy.ops.object.select_all(action='DESELECT')
        dem_obj.select_set(True)
        context.view_layer.objects.active = dem_obj
        base = self._output_base(props, "_terrain")
        written = []
        if props.imagery_format == 'VCOL':
            # Photo colour on every vertex of an upward-facing face, base
            # colour on the rest; written as "v x y z r g b" lines.
            tex = info.get("tex")
            if tex is None:
                tex = np.zeros((H, N, 3), dtype=np.uint8)
            vtop = np.zeros(nv, dtype=bool)
            vtop[vi[top[poly_of_loop]]] = True
            cu = np.clip(((co[:, 0] - x0) / (x1 - x0) * N).astype(np.int64), 0, N - 1)
            rv = np.clip(((1.0 - (co[:, 1] - y0) / (y1 - y0)) * M).astype(np.int64), 0, M - 1)
            rgb = np.where(vtop[:, None], tex[rv, cu], tex[H - 1, 0][None, :]).astype(np.float32) / 255.0
            for ca in list(me.color_attributes):
                me.color_attributes.remove(ca)
            ca = me.color_attributes.new("Imagery", 'BYTE_COLOR', 'POINT')
            ca.data.foreach_set("color_srgb", np.column_stack([rgb, np.ones(nv, np.float32)]).ravel())
            me.color_attributes.active_color = ca
            bpy.ops.wm.obj_export(filepath=base + ".obj", export_selected_objects=True,
                                  export_uv=False, export_normals=False, export_materials=False,
                                  export_colors=True, export_triangulated_mesh=True,
                                  forward_axis='Y', up_axis='Z',
                                  apply_modifiers=True, global_scale=1.0)
            mtl = base + ".mtl"
            if os.path.exists(mtl):
                os.remove(mtl)
            written += [base + ".obj"]
            print(f"  Vertex colours: {int(vtop.sum()):,} of {nv:,} vertices carry the photo")
        if props.imagery_format in ('OBJ', 'BOTH'):
            bpy.ops.wm.obj_export(filepath=base + ".obj", export_selected_objects=True,
                                  export_uv=True, export_normals=False, export_materials=True,
                                  export_triangulated_mesh=True,
                                  path_mode='STRIP', forward_axis='Y', up_axis='Z',
                                  apply_modifiers=True, global_scale=1.0)
            written += [base + ".obj", base + ".mtl", info["png"]]
        if props.imagery_format in ('GLB', 'BOTH'):
            bpy.ops.export_scene.gltf(filepath=base + ".glb", export_format='GLB',
                                      use_selection=True, export_texcoords=True,
                                      export_normals=False, export_materials='EXPORT')
            written.append(base + ".glb")
        print(f"  Textured terrain: {int(top.sum()):,} of {npoly:,} faces carry the photo; "
              f"wrote {', '.join(os.path.basename(w) for w in written)}")
        return written

    def _boolean_apply(self, obj, cutter, operation, label, keep_on_fail=True, nochange_ok=False):
        """Apply a boolean (EXACT, then FLOAT); restore the original on failure."""
        backup = obj.data.copy()
        n_before = len(obj.data.vertices)
        before_bounds = [tuple(c) for c in obj.bound_box]
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        ok = False
        # MANIFOLD (Blender 4.5+) is fast and light on memory for watertight
        # meshes; EXACT can need tens of GB when many cell walls cross the
        # tile's large flat bottom face. Fall back to EXACT, then FLOAT.
        for solver in ('MANIFOLD', 'EXACT', 'FLOAT'):
            mod = obj.modifiers.new(name="Boolean_Trunk", type='BOOLEAN')
            available = mod.bl_rna.properties['solver'].enum_items.keys()
            if solver == 'MANIFOLD' and 'MANIFOLD' not in available:
                obj.modifiers.remove(mod)
                continue
            mod.operation = operation
            mod.object = cutter
            _set_bool_solver(mod, solver)
            try:
                bpy.ops.object.modifier_apply(modifier=mod.name)
            except Exception as e:
                print(f"    {label}: {solver} boolean failed: {e}")
                if mod.name in obj.modifiers:
                    obj.modifiers.remove(mod)
                continue
            nv = len(obj.data.vertices)
            if nv > 0 and nv == n_before and _same_bounds(obj, before_bounds):
                # MANIFOLD refuses non-manifold input with only a warning and
                # leaves the mesh untouched; treat that as a failure.
                if nochange_ok:
                    # a watertight overlay that only grazes the envelope: nothing to trim
                    print(f"    {label}: nothing to trim")
                    bpy.data.meshes.remove(backup)
                    return True
                print(f"    {label}: {solver} boolean changed nothing, trying next solver")
                old = obj.data
                obj.data = backup.copy()
                bpy.data.meshes.remove(old)
                continue
            if nv > 0:
                ok = True
                break
            print(f"    {label}: {solver} boolean emptied the mesh, retrying")
            old = obj.data
            obj.data = backup.copy()
            bpy.data.meshes.remove(old)
        if ok:
            bpy.data.meshes.remove(backup)
            print(f"    {label}: {n_before:,} -> {len(obj.data.vertices):,} verts")
        else:
            old = obj.data
            obj.data = backup
            if old is not backup and old.users == 0:
                bpy.data.meshes.remove(old)
            print(f"    {label}: left unchanged (boolean failed)")
        return ok

    def _make_inlay_label(self, context, text, height, depth, origin, tilt_deg, k, basis=None):
        """Build a flush inlay label and the matching recess cutter.

        The label lies on a wall that faces south (-Y) and leans outward by
        tilt_deg going up. Text reads left-to-right for someone looking at the
        wall from the south. The label fills [0, depth] into the wall; the
        cutter is the same outline from 0.3 mm outside the wall to the same
        depth, so the recess matches the label exactly.
        Returns (label_obj, cutter_obj).
        """
        from mathutils import Matrix

        def text_mesh(name, z_lo, z_hi):
            cu = bpy.data.curves.new(name, 'FONT')
            cu.body = text
            cu.align_x = 'CENTER'
            cu.align_y = 'CENTER'
            cu.size = 1.0
            cu.extrude = (z_hi - z_lo) / 2.0
            tmp = bpy.data.objects.new(name + "_tmp", cu)
            context.collection.objects.link(tmp)
            dg = context.evaluated_depsgraph_get()
            me = bpy.data.meshes.new_from_object(tmp.evaluated_get(dg))
            bpy.data.objects.remove(tmp, do_unlink=True)
            bpy.data.curves.remove(cu)
            xs_ = [v.co.x for v in me.vertices]; ys_ = [v.co.y for v in me.vertices]
            s = height / max(max(ys_) - min(ys_), 1e-9)
            mx = (max(xs_) + min(xs_)) / 2; my = (max(ys_) + min(ys_)) / 2
            zc = (z_hi + z_lo) / 2.0
            for v in me.vertices:
                v.co = Vector(((v.co.x - mx) * s, (v.co.y - my) * s, v.co.z + zc))
            # remove_doubles / normals for a clean closed solid
            b = bmesh.new(); b.from_mesh(me)
            bmesh.ops.remove_doubles(b, verts=b.verts[:], dist=1e-6 * max(height, 1.0))
            bmesh.ops.recalc_face_normals(b, faces=b.faces[:])
            b.to_mesh(me); b.free()
            return me

        t = math.radians(tilt_deg)
        if basis is None:
            # local x -> world +X, local y (text up) -> up the wall, local z -> out of the wall
            basis = ((1.0, 0.0, 0.0),
                     (0.0, -math.sin(t), math.cos(t)),
                     (0.0, -math.cos(t), -math.sin(t)))
        bx, by, bz = basis
        rot = Matrix(((bx[0], by[0], bz[0]),
                      (bx[1], by[1], bz[1]),
                      (bx[2], by[2], bz[2]))).to_4x4()
        xf = Matrix.Translation(origin) @ rot
        objs = []
        for name, lo, hi in (("Label", -depth, 0.0), ("Label_Cutter", -depth, 0.3 * k)):
            me = text_mesh(name, lo, hi)
            me.transform(xf)
            ob = bpy.data.objects.new(name, me)
            context.collection.objects.link(ob)
            objs.append(ob)
        return objs[0], objs[1]

    def _dips_below_envelope(self, obj, L_grid):
        """True if any vertex of obj sits below the envelope underside L(x,y)."""
        import numpy as np
        xs, ys, L = L_grid
        n = len(obj.data.vertices)
        co = np.empty(n * 3)
        obj.data.vertices.foreach_get("co", co)
        co = co.reshape(n, 3)
        m = np.array(obj.matrix_world)
        co = co @ m[:3, :3].T + m[:3, 3]
        x = np.clip(co[:, 0], xs[0], xs[-1])
        y = np.clip(co[:, 1], ys[0], ys[-1])
        i = np.clip(np.searchsorted(xs, x) - 1, 0, len(xs) - 2)
        j = np.clip(np.searchsorted(ys, y) - 1, 0, len(ys) - 2)
        tx = (x - xs[i]) / np.maximum(xs[i + 1] - xs[i], 1e-12)
        ty = (y - ys[j]) / np.maximum(ys[j + 1] - ys[j], 1e-12)
        # Use the higher of the cell's corners: conservative "might dip" test
        Lc = np.maximum.reduce([L[j, i], L[j, i + 1], L[j + 1, i], L[j + 1, i + 1]])
        return bool(np.any(co[:, 2] < Lc))
    
    def calculate_scale(self, obj, props):
        # Scale so final dimensions are in mm (1 Blender unit = 1mm)
        current_width_m = obj.dimensions.x
        target_width_mm = props.output_width
        scale_factor = target_width_mm / (current_width_m * 1000)
        final_scale = scale_factor * 1000
        return (final_scale, final_scale, final_scale)
    
    def scale_object(self, obj, scale):
        obj.scale = scale
        bpy.ops.object.transform_apply(scale=True)
        final = obj.dimensions
        print(f"✓ Scaled to: {final.x:.1f}×{final.y:.1f}×{final.z:.1f}mm")
    
    def separate_and_export_stl(self, context, obj, props, suffix=""):
        """Separate object by loose parts and export each as an individual STL.
        
        If the object contains multiple disconnected bodies (e.g. after boundary
        clip with a multipolygon boundary), each body is exported as a separate
        STL file with an indexed suffix.
        
        Single-body objects are exported normally with no index suffix.
        
        Args:
            context: Blender context
            obj: The mesh object to export
            props: Addon properties (for output path and DEM filename)
            suffix: Base suffix (e.g. "_terrain", "_buildings")
        
        Returns:
            List of output file paths
        """
        obj_name = obj.name
        
        # Count loose parts without actually separating yet
        # Use bmesh to count connected islands
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        
        visited = set()
        island_count = 0
        for v in bm.verts:
            if v.index not in visited:
                island_count += 1
                # BFS to mark all connected vertices
                queue = [v]
                while queue:
                    current = queue.pop()
                    if current.index in visited:
                        continue
                    visited.add(current.index)
                    for edge in current.link_edges:
                        other = edge.other_vert(current)
                        if other.index not in visited:
                            queue.append(other)
        bm.free()
        
        print(f"  {obj_name}: {island_count} body/bodies detected")
        
        # Single body — export normally
        if island_count <= 1:
            output = self.export_stl(obj, props, suffix)
            return [output]
        
        # Multiple bodies — separate, export each, clean up
        print(f"  Separating {obj_name} into {island_count} bodies for individual export...")
        
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        
        # Track what exists before separate
        before = set(bpy.data.objects.keys())
        
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.separate(type='LOOSE')
        bpy.ops.object.mode_set(mode='OBJECT')
        
        after = set(bpy.data.objects.keys())
        
        # Collect all pieces (original name may have changed)
        piece_names = []
        for name in after:
            # Original object keeps its name or gets .001, separated parts get .002, .003 etc.
            if name == obj_name or name.startswith(obj_name):
                piece_names.append(name)
        
        # Sort by name for consistent ordering
        piece_names.sort()
        
        # Sort pieces by vertex count (largest first) so body1 is the main body
        piece_names.sort(key=lambda n: len(bpy.data.objects[n].data.vertices), reverse=True)
        
        print(f"  Separated into {len(piece_names)} pieces")
        
        output_files = []
        for i, piece_name in enumerate(piece_names):
            piece_obj = bpy.data.objects.get(piece_name)
            if piece_obj is None or len(piece_obj.data.vertices) == 0:
                print(f"    Body {i+1}: empty — skipping")
                continue
            
            piece_verts = len(piece_obj.data.vertices)
            piece_faces = len(piece_obj.data.polygons)
            body_suffix = f"{suffix}_body{i+1}"
            
            output = self.export_stl(piece_obj, props, body_suffix)
            output_files.append(output)
            print(f"    Body {i+1}: {piece_verts:,} verts, {piece_faces:,} faces → "
                  f"{os.path.basename(output)}")
        
        print(f"  Exported {len(output_files)} body STL files")
        return output_files
    
    def export_stl(self, obj, props, suffix=""):
        """Export to STL"""
        output = self._output_base(props, suffix) + ".stl"
        
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        
        # Fix non-manifold geometry before export
        self.make_manifold(obj)
        
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        
        print(f"  Writing STL: {os.path.basename(output)}")
        
        _export_stl(
            filepath=output,
            use_selection=True,
            global_scale=1.0,
            ascii_format=False
        )
            
        return output
    
    def print_summary(self, obj, output, dem_width, dem_height, vertices, elapsed_time):
        size = os.path.getsize(output) / (1024 * 1024)
        dims = obj.dimensions
        faces = len(obj.data.polygons)
        
        if elapsed_time < 60:
            time_str = f"{elapsed_time:.1f} seconds"
        elif elapsed_time < 3600:
            time_str = f"{int(elapsed_time // 60)} minutes {int(elapsed_time % 60)} seconds"
        else:
            time_str = f"{int(elapsed_time // 3600)} hours {int((elapsed_time % 3600) // 60)} minutes"
        
        print("\n" + "="*70)
        print("PROCESSING COMPLETE")
        print("="*70)
        print(f"Source DEM: {dem_width:.0f}×{dem_height:.0f}m")
        print(f"Print size: {dims.x:.1f}×{dims.y:.1f}×{dims.z:.1f}mm")
        print(f"Mesh: {vertices:,} vertices, {faces:,} faces")
        print(f"Output: {os.path.basename(output)}")
        print(f"File size: {size:.1f} MB")
        print(f"Time: {time_str}")
        print("="*70 + "\n")


class DEMPRINT_OT_BatchProcess(Operator):
    """Batch process multiple DEM files"""
    bl_idname = "demprint.batch_process"
    bl_label = "Batch Process DEMs"
    bl_options = {'REGISTER'}
    
    @classmethod
    def poll(cls, context):
        props = context.scene.dem_print_props
        return props.batch_folder and os.path.isdir(props.batch_folder)
    
    def scan_batch_cut(self, context, props, dem_files):
        """Import every tile at low detail to find the lowest point in the batch.

        Returns the shared cut elevation (DEM units) or None. The cut sits
        props.base_below_lowest mm (at print scale) below the lowest point.
        """
        import numpy as np
        print("\n" + "=" * 70)
        print(f"SCANNING {len(dem_files)} TILES FOR SHARED CUT ELEVATION")
        print("=" * 70)
        lowest = None
        k_max = 0.0
        original = props.dem_file
        for n, path in enumerate(dem_files):
            props.dem_file = path
            bpy.ops.object.select_all(action='SELECT')
            bpy.ops.object.delete(use_global=False)
            obj = DEMPRINT_OT_Process.import_dem(self, context, props)
            if obj is None:
                print(f"  [{n+1}/{len(dem_files)}] {os.path.basename(path)}: import failed, skipped")
                continue
            for mod in obj.modifiers:
                if mod.type == 'SUBSURF':
                    mod.levels = props.batch_scan_levels
            dg = context.evaluated_depsgraph_get()
            ev = obj.evaluated_get(dg)
            me = ev.to_mesh()
            co = np.empty(len(me.vertices) * 3)
            me.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            m = np.array(obj.matrix_world)
            z = co @ m[2, :3] + m[2, 3]
            x = co @ m[0, :3] + m[0, 3]
            zmin = float(z.min())
            k = float(x.max() - x.min()) / props.output_width
            ev.to_mesh_clear()
            lowest = zmin if lowest is None else min(lowest, zmin)
            k_max = max(k_max, k)
            print(f"  [{n+1}/{len(dem_files)}] {os.path.basename(path)}: lowest {zmin:.2f}")
            bpy.ops.object.select_all(action='SELECT')
            bpy.ops.object.delete(use_global=False)
            for coll in (bpy.data.meshes, bpy.data.textures, bpy.data.images):
                for block in list(coll):
                    if block.users == 0:
                        coll.remove(block)
            DEMPRINT_OT_Process._cleanup_bgis(self, props)
        props.dem_file = original
        if lowest is None:
            return None
        cut = lowest - props.base_below_lowest * k_max
        print(f"  Lowest point in batch: {lowest:.2f}; shared cut: {cut:.2f} "
              f"({props.base_below_lowest:.1f} mm below)")
        print("=" * 70 + "\n")
        return cut
    
    def execute(self, context):
        props = context.scene.dem_print_props
        
        # Find all DEM files
        valid_extensions = ['.tif', '.tiff', '.asc', '.dem', '.hgt', '.img']
        dem_files = []
        
        if props.batch_recursive:
            for root, dirs, files in os.walk(props.batch_folder):
                for f in files:
                    if os.path.splitext(f)[1].lower() in valid_extensions and not _is_bgis_artifact(f):
                        dem_files.append(os.path.join(root, f))
        else:
            for f in os.listdir(props.batch_folder):
                if os.path.splitext(f)[1].lower() in valid_extensions and not _is_bgis_artifact(f):
                    dem_files.append(os.path.join(props.batch_folder, f))
        
        if not dem_files:
            self.report({'ERROR'}, "No DEM files found in folder")
            return {'CANCELLED'}
        
        dem_files.sort()
        
        # Shared cut: one bottom elevation for every tile so tops line up
        if "dem_batch_cut_elevation" in context.scene:
            del context.scene["dem_batch_cut_elevation"]
        if props.auto_cut_elevation and props.batch_shared_cut:
            shared_cut = self.scan_batch_cut(context, props, dem_files)
            if shared_cut is not None:
                context.scene["dem_batch_cut_elevation"] = shared_cut
        
        print("\n" + "="*70)
        print("BATCH PROCESSING")
        print("="*70)
        print(f"Found {len(dem_files)} DEM files")
        if props.add_buildings and props.building_shapefile:
            print(f"Using building shapefile: {os.path.basename(props.building_shapefile)}")
        print("="*70 + "\n")
        
        # Store original DEM file setting
        original_dem = props.dem_file
        clear_batch_preview()
        
        successful = 0
        done_stems = set()
        failed = 0
        batch_start = time.time()
        
        for i, dem_path in enumerate(dem_files):
            print(f"\n{'='*70}")
            print(f"BATCH {i+1}/{len(dem_files)}: {os.path.basename(dem_path)}")
            print(f"{'='*70}")
            
            # Set the DEM file
            props.dem_file = dem_path
            
            # Clear existing objects
            bpy.ops.object.select_all(action='SELECT')
            bpy.ops.object.delete(use_global=False)
            snapshot = _snapshot_ids()
            
            # Process this DEM (building_shapefile stays the same for all tiles)
            try:
                result = bpy.ops.demprint.process()
                if result == {'FINISHED'}:
                    successful += 1
                    done_stems.add(os.path.splitext(os.path.basename(dem_path))[0])
                else:
                    failed += 1
                    print(f"  FAILED: {dem_path}")
            except Exception as e:
                failed += 1
                print(f"  ERROR: {e}")
            
            # Clear scene for next file, and free the tile's meshes, images
            # and materials (deleting objects alone keeps them in memory)
            bpy.ops.object.select_all(action='SELECT')
            bpy.ops.object.delete(use_global=False)
            freed = _free_new_orphans(snapshot)
            print(f"  Freed {freed} data blocks from this tile")
        
        # Restore original setting
        props.dem_file = original_dem
        if "dem_batch_cut_elevation" in context.scene:
            del context.scene["dem_batch_cut_elevation"]
        
        batch_elapsed = time.time() - batch_start
        
        print("\n" + "="*70)
        print("BATCH COMPLETE")
        print("="*70)
        print(f"Processed: {len(dem_files)} files")
        print(f"Successful: {successful}")
        print(f"Failed: {failed}")
        if batch_elapsed < 60:
            print(f"Total time: {batch_elapsed:.1f} seconds")
        elif batch_elapsed < 3600:
            print(f"Total time: {int(batch_elapsed // 60)}m {int(batch_elapsed % 60)}s")
        else:
            print(f"Total time: {int(batch_elapsed // 3600)}h {int((batch_elapsed % 3600) // 60)}m")
        print("="*70 + "\n")
        
        if props.batch_show_result != 'NONE' and done_stems:
            root = bpy.path.abspath(props.output_path) if props.output_path else ""
            roots = [root] if root and os.path.isdir(root) else \
                sorted({os.path.dirname(d) for d in dem_files})
            for r in roots:
                try:
                    show_batch_preview(context, r, done_stems, props.batch_show_result,
                                       props.batch_preview_triangles)
                except Exception as e:
                    import traceback; traceback.print_exc()
                    print(f"  Batch preview failed: {e}")
        
        self.report({'INFO'}, f"Batch complete: {successful} successful, {failed} failed")
        
        return {'FINISHED'}


class DEMPRINT_OT_LoadQGISProject(Operator):
    """Fill in the settings from a QGIS Terrain Tile Prep project (project.json or
README_BLENDER.txt): batch folder, print width, imagery, OSM layers and output folder"""
    bl_idname = "demprint.load_qgis_project"
    bl_label = "Load QGIS Tile Prep Project"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: StringProperty(subtype='FILE_PATH')
    filter_glob: StringProperty(default="*.json;*.txt", options={'HIDDEN'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.filepath or not os.path.exists(self.filepath):
            self.report({'ERROR'}, "Pick the project's project.json or README_BLENDER.txt")
            return {'CANCELLED'}
        try:
            changes = apply_qgis_project(context.scene.dem_print_props, self.filepath)
        except Exception as e:
            self.report({'ERROR'}, f"Could not read the project: {e}")
            return {'CANCELLED'}
        print(f"\nLoaded QGIS project settings from {self.filepath}:")
        for name, value in changes:
            print(f"  {name} = {value}")
        self.report({'INFO'}, f"Loaded {len(changes)} settings from the QGIS project")
        return {'FINISHED'}


class DEMPRINT_OT_ShowOutput(Operator):
    """Load every tile in the output folder side by side (simplified or full detail,
    per Show Batch When Done)"""
    bl_idname = "demprint.show_output"
    bl_label = "Show Output Folder"

    def execute(self, context):
        props = context.scene.dem_print_props
        root = bpy.path.abspath(props.output_path) if props.output_path else ""
        if not (root and os.path.isdir(root)):
            self.report({'ERROR'}, "Set an Output folder first")
            return {'CANCELLED'}
        detail = props.batch_show_result if props.batch_show_result != 'NONE' else 'PREVIEW'
        n, tris = show_batch_preview(context, root, None, detail, props.batch_preview_triangles)
        if not n:
            self.report({'WARNING'}, "No exported tiles found in the output folder")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Showing {n} tile(s), {tris:,} triangles")
        return {'FINISHED'}


class DEMPRINT_OT_BundleOutput(Operator):
    """Pack the STLs in the output folder (and its tile subfolders) into 3MF files"""
    bl_idname = "demprint.bundle_output"
    bl_label = "Re-bundle Output Folder"

    def execute(self, context):
        props = context.scene.dem_print_props
        root = bpy.path.abspath(props.output_path) if props.output_path else ""
        if not (root and os.path.isdir(root)):
            self.report({'ERROR'}, "Set an Output folder first")
            return {'CANCELLED'}
        folders = [root] + [os.path.join(root, d) for d in sorted(os.listdir(root))
                            if os.path.isdir(os.path.join(root, d))]
        written = []
        for folder in folders:
            written += bundle_folder(folder)
        self.report({'INFO'}, f"Wrote {len(written)} 3MF file(s)")
        return {'FINISHED'}


class DEMPRINT_PT_MainPanel(Panel):
    bl_label = "DEM to 3D Print"
    bl_idname = "DEMPRINT_PT_main"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'DEM Print'
    
    def draw(self, context):
        layout = self.layout
        props = context.scene.dem_print_props
        
        layout.operator("demprint.load_qgis_project", icon='IMPORT',
                        text="Load QGIS Tile Prep Project...")
        
        # Input
        box = layout.box()
        box.label(text="Input:", icon='FILE')
        box.prop(props, "dem_file", text="DEM")
        box.prop(props, "raster_crs", text="CRS (e.g. EPSG:4414)")
        box.prop(props, "output_path", text="Output")
        box.prop(props, "output_tile_folders")
        box.prop(props, "replace_old_outputs")
        box.prop(props, "cleanup_bgis_files")
        box.prop(props, "bundle_3mf")
        
        # Print size
        box = layout.box()
        box.label(text="Print Size:", icon='ARROW_LEFTRIGHT')
        box.prop(props, "output_width")
        box.prop(props, "close_tile_seams")
        
        # Quality
        box = layout.box()
        box.label(text="Quality:", icon='SETTINGS')
        box.prop(props, "subdivision_levels")
        box.prop(props, "use_smooth_relief")
        box.prop(props, "fill_nodata")
        
        # Base
        box = layout.box()
        box.label(text="Base:", icon='MESH_CUBE')
        _draw_length(box, props, "extrude_depth")
        box.prop(props, "auto_cut_elevation")
        if props.auto_cut_elevation:
            box.prop(props, "base_below_lowest")
            box.prop(props, "batch_shared_cut")
            if props.batch_shared_cut:
                box.prop(props, "batch_scan_levels")
        else:
            box.prop(props, "cut_elevation")
        box.separator()
        box.prop(props, "use_trunk_base")
        if props.use_trunk_base:
            box.prop(props, "trunk_edge_wall")
            box.prop(props, "trunk_overhang_angle")
            box.prop(props, "trunk_taper_angle")
            box.prop(props, "trunk_edge_gap")
            box.prop(props, "trunk_hole_margin")
            box.prop(props, "trunk_hollow")
            if props.trunk_hollow == 'AUTO':
                box.prop(props, "trunk_wall")
                box.prop(props, "cell_rib")
                box.prop(props, "cell_min_size")
                box.prop(props, "cell_roof_angle")
            inset = (props.output_width * props.mounting_hole_inset / 100.0
                     - props.mounting_hole_diameter / 2.0 - props.trunk_hole_margin)
            box.label(text=f"Trunk inset ~{inset:.1f} mm from each edge", icon='INFO')
            if inset < 1.0:
                box.label(text="Holes too close to edge for a trunk", icon='ERROR')
            if props.add_alignment_cutouts:
                box.label(text="Bowtie cutouts are skipped with this on", icon='ERROR')
        
        # Text
        box = layout.box()
        box.label(text="Satellite Texture", icon='IMAGE_DATA')
        box.prop(props, "imagery_enabled")
        if props.imagery_enabled:
            box.prop(props, "imagery_folder")
            box.prop(props, "imagery_crs")
            box.prop(props, "imagery_resolution")
            box.prop(props, "imagery_base_color")
            box.prop(props, "imagery_format")
            box.prop(props, "imagery_keep_stl")
        
        box = layout.box()
        box.label(text="Text:", icon='FONT_DATA')
        box.prop(props, "label_mode")
        if props.label_mode == 'SIDE':
            box.prop(props, "label_height")
            box.prop(props, "label_depth")
        elif props.label_mode == 'BOTTOM':
            box.prop(props, "text_depth")
        box.prop(props, "compass_letters")
        box.prop(props, "add_north_arrow",
                 text="North Arrow on Bottom" + (" (if no room for N on wall)" if props.use_trunk_base else ""))
        
        # Alignment cutouts
        box = layout.box()
        box.label(text="Tile Alignment:", icon='MOD_LATTICE')
        box.prop(props, "add_alignment_cutouts")
        if props.add_alignment_cutouts:
            box.prop(props, "cutout_size")
            box.prop(props, "cutout_depth")
            box.prop(props, "cutout_inset")
            box.prop(props, "cutout_edge_inset")
            box.label(text="Triangular bowtie connectors", icon='INFO')
        
        # Mounting holes
        box.separator()
        box.prop(props, "add_mounting_holes")
        if props.add_mounting_holes:
            box.prop(props, "mounting_hole_diameter")
            box.prop(props, "mounting_hole_inset")
            box.prop(props, "mounting_hole_depth")
        
        # Buildings
        box = layout.box()
        box.label(text="Buildings:", icon='HOME')
        box.prop(props, "add_buildings")
        if props.add_buildings:
            box.prop(props, "building_source", text="Source")
            
            if props.building_source == 'SHAPEFILE':
                box.prop(props, "building_shapefile", text="Shapefile")
                box.prop(props, "building_use_fields")
                if props.building_use_fields:
                    _draw_length(box, props, "building_level_height")
                _draw_length(box, props, "building_height")
                box.prop(props, "building_height_scale")
                _draw_length(box, props, "building_depth")
                box.label(text="Footprints with flat roofs at their own height", icon='INFO')
            
            elif props.building_source == 'CITYJSON':
                box.prop(props, "building_cityjson", text="CityJSON")
                box.prop(props, "cityjson_use_lod", text="LoD")
                _draw_length(box, props, "building_depth")
                box.prop(props, "cityjson_height_exaggeration", text="Height Exag.")
                box.label(text="3D LoD2 buildings with roof shapes", icon='INFO')
            
            elif props.building_source == 'HYBRID':
                box.prop(props, "building_cityjson", text="CityJSON")
                box.prop(props, "cityjson_use_lod", text="LoD")
                box.prop(props, "building_shapefile", text="Shapefile")
                _draw_length(box, props, "building_height")
                _draw_length(box, props, "building_depth")
                box.prop(props, "cityjson_height_exaggeration", text="CityJSON Height Exag.")
                _draw_length(box, props, "hybrid_overlap_distance")
                box.label(text="CityJSON LoD2 + shapefile gap-fill", icon='INFO')
            
            box.label(text="Exported as separate STL", icon='EXPORT')
        
        # Building Diagnostics (always visible when buildings enabled)
        if props.add_buildings:
            box.separator()
            box.label(text="Diagnostics:", icon='VIEWZOOM')
            
            if props.building_source in ('CITYJSON', 'HYBRID') and props.building_cityjson:
                box.operator("demprint.diagnose_cityjson", icon='FILE_TEXT', 
                            text="Analyze CityJSON File")
            
            # Only show if a Buildings object exists in the scene
            if bpy.data.objects.get("Buildings"):
                box.operator("demprint.diagnose_buildings", icon='MESH_DATA',
                            text="Count Buildings in Mesh")
        
        # Roads
        box = layout.box()
        box.label(text="Roads:", icon='TRACKING')
        box.prop(props, "add_roads")
        if props.add_roads:
            box.prop(props, "road_shapefile", text="Shapefile")
            _draw_length(box, props, "road_width")
            box.prop(props, "width_by_class")
            if props.width_by_class:
                row = box.row(align=True)
                row.prop(props, "road_major_scale")
                row.prop(props, "road_minor_scale")
            box.prop(props, "level_bridges")
            _draw_length(box, props, "road_height")
            _draw_length(box, props, "road_depth")
            box.label(text="Exported as separate STL", icon='INFO')
            box.separator()
            box.prop(props, "add_road_labels")
            if props.add_road_labels:
                _draw_length(box, props, "road_label_size")
                _draw_length(box, props, "road_label_height")
                _draw_length(box, props, "road_label_min_length")
                box.label(text="Labels exported as separate STL", icon='INFO')
        
        # Trails
        box = layout.box()
        box.label(text="Trails:", icon='CURVE_PATH')
        box.prop(props, "add_trails")
        if props.add_trails:
            box.prop(props, "trail_shapefile", text="Shapefile")
            _draw_length(box, props, "trail_width")
            if props.width_by_class:
                box.prop(props, "trail_track_scale")
            _draw_length(box, props, "trail_height")
            _draw_length(box, props, "trail_depth")
            box.label(text="Exported as separate STL", icon='INFO')
        
        # Runways
        box = layout.box()
        box.label(text="Runways:", icon='IPO_LINEAR')
        box.prop(props, "add_runways")
        if props.add_runways:
            box.prop(props, "runway_shapefile", text="Shapefile")
            _draw_length(box, props, "runway_width")
            _draw_length(box, props, "runway_height")
            _draw_length(box, props, "runway_depth")
            box.label(text="Exported as separate STL", icon='INFO')
        
        # Taxiways
        box = layout.box()
        box.label(text="Taxiways:", icon='IPO_LINEAR')
        box.prop(props, "add_taxiways")
        if props.add_taxiways:
            box.prop(props, "taxiway_shapefile", text="Shapefile")
            _draw_length(box, props, "taxiway_width")
            _draw_length(box, props, "taxiway_height")
            _draw_length(box, props, "taxiway_depth")
            box.label(text="Exported as separate STL", icon='INFO')
        
        # Border Fence (polygon perimeter or line shapefile)
        box = layout.box()
        box.label(text="Border Fence:", icon='MESH_GRID')
        box.prop(props, "add_fence")
        if props.add_fence:
            box.prop(props, "fence_shapefile", text="Shapefile")
            _draw_length(box, props, "fence_width")
            _draw_length(box, props, "fence_height")
            _draw_length(box, props, "fence_depth")
            box.label(text="Polygon perimeter or line input", icon='INFO')
            box.label(text="Exported as separate STL", icon='INFO')
        
        # Water Bodies
        box = layout.box()
        box.label(text="Water Bodies:", icon='MOD_WAVE')
        box.prop(props, "add_water")
        if props.add_water:
            box.prop(props, "water_shapefile", text="Shapefile")
            box.prop(props, "water_level_mode", text="Surface")
            _draw_length(box, props, "water_height")
            _draw_length(box, props, "water_depth")
            box.label(text="Lakes and rivers mapped as areas", icon='INFO')
            box.label(text="Exported as separate STL", icon='EXPORT')
        
        # Streams
        box = layout.box()
        box.label(text="Streams:", icon='MOD_OCEAN')
        box.prop(props, "add_streams")
        if props.add_streams:
            box.prop(props, "stream_shapefile", text="Shapefile")
            _draw_length(box, props, "stream_width")
            if props.width_by_class:
                box.prop(props, "stream_river_scale")
            _draw_length(box, props, "stream_height")
            _draw_length(box, props, "stream_depth")
            box.label(text="Streams and rivers drawn as lines", icon='INFO')
            box.label(text="Exported as _streams STL (water colour)", icon='EXPORT')
        
        # Boundary Clip
        box = layout.box()
        box.label(text="Boundary Clip:", icon='MOD_BOOLEAN')
        box.prop(props, "clip_to_boundary")
        if props.clip_to_boundary:
            box.prop(props, "boundary_shapefile", text="Shapefile")
            box.prop(props, "boundary_subdivisions")
            box.label(text="Clips terrain to polygon boundary", icon='INFO')
            box.label(text="(e.g. military base perimeter)", icon='INFO')
        
        # Process button
        layout.separator()
        row = layout.row()
        row.scale_y = 2.0
        
        file_ok = props.dem_file != "" and os.path.exists(props.dem_file)
        
        if file_ok:
            valid_extensions = ['.tif', '.tiff', '.asc', '.dem', '.hgt', '.img']
            file_ext = os.path.splitext(props.dem_file)[1].lower()
            
            if file_ext in valid_extensions:
                row.operator("demprint.process", icon='PLAY', text="Process DEM")
            else:
                row.enabled = False
                row.label(text=f"Invalid: {file_ext}", icon='ERROR')
        else:
            row.enabled = False
            row.label(text="Select DEM file", icon='INFO')
        
        # Batch Processing Section
        layout.separator()
        box = layout.box()
        box.label(text="Batch Processing:", icon='FILE_FOLDER')
        box.prop(props, "batch_folder", text="DEM Folder")
        box.prop(props, "batch_recursive")
        box.prop(props, "use_tile_layers")
        box.prop(props, "batch_show_result")
        if props.batch_show_result == 'PREVIEW':
            box.prop(props, "batch_preview_triangles")
        
        if props.add_buildings and props.building_shapefile:
            box.label(text=f"Buildings: {os.path.basename(props.building_shapefile)}", icon='HOME')
        
        # Count files in folder
        if props.batch_folder and os.path.isdir(props.batch_folder):
            valid_extensions = ['.tif', '.tiff', '.asc', '.dem', '.hgt', '.img']
            count = 0
            if props.batch_recursive:
                for root, dirs, files in os.walk(props.batch_folder):
                    count += sum(1 for f in files if os.path.splitext(f)[1].lower() in valid_extensions
                                 and not _is_bgis_artifact(f))
            else:
                count = sum(1 for f in os.listdir(props.batch_folder) 
                           if os.path.splitext(f)[1].lower() in valid_extensions
                           and not _is_bgis_artifact(f))
            box.label(text=f"Found {count} DEM files", icon='INFO')
            
            row = box.row()
            row.scale_y = 1.5
            row.operator("demprint.batch_process", icon='PLAY', text=f"Process All ({count})")
        else:
            box.label(text="Select folder to batch process", icon='INFO')
        
        # Re-bundle existing output (e.g. after changing parts by hand)
        sub_box = box.box()
        sub_box.label(text="Output folder:", icon='PACKAGE')
        sub_box.operator("demprint.bundle_output", icon='FILE_REFRESH',
                         text="Re-bundle Output Folder")
        sub_box.operator("demprint.show_output", icon='HIDE_OFF',
                         text="Show Output Folder")


class DEMPRINT_OT_DiagnoseBuildings(Operator):
    """Separate the Buildings mesh by loose parts to count individual buildings"""
    bl_idname = "demprint.diagnose_buildings"
    bl_label = "Diagnose Buildings Mesh"
    bl_options = {'REGISTER', 'UNDO'}
    
    @classmethod
    def poll(cls, context):
        return bpy.data.objects.get("Buildings") is not None
    
    def execute(self, context):
        building_obj = bpy.data.objects.get("Buildings")
        if building_obj is None:
            self.report({'ERROR'}, "No 'Buildings' object found in scene")
            return {'CANCELLED'}
        
        print("\n" + "="*70)
        print("BUILDINGS DIAGNOSTIC")
        print("="*70)
        
        total_verts = len(building_obj.data.vertices)
        total_faces = len(building_obj.data.polygons)
        print(f"  Total vertices: {total_verts:,}")
        print(f"  Total faces: {total_faces:,}")
        
        # Count loose parts using bmesh BFS (non-destructive)
        bm = bmesh.new()
        bm.from_mesh(building_obj.data)
        bm.verts.ensure_lookup_table()
        
        visited = set()
        islands = []  # list of (vert_count, face_count, min_x, min_y, max_x, max_y)
        
        for v in bm.verts:
            if v.index in visited:
                continue
            
            # BFS to find all connected vertices in this island
            island_verts = set()
            queue = [v]
            while queue:
                current = queue.pop()
                if current.index in visited:
                    continue
                visited.add(current.index)
                island_verts.add(current.index)
                for edge in current.link_edges:
                    other = edge.other_vert(current)
                    if other.index not in visited:
                        queue.append(other)
            
            # Calculate island bounds and face count
            island_xs = []
            island_ys = []
            for vi in island_verts:
                co = building_obj.matrix_world @ bm.verts[vi].co
                island_xs.append(co.x)
                island_ys.append(co.y)
            
            # Count faces in this island
            island_face_count = 0
            for face in bm.faces:
                if face.verts[0].index in island_verts:
                    island_face_count += 1
            
            if island_xs:
                islands.append({
                    'verts': len(island_verts),
                    'faces': island_face_count,
                    'min_x': min(island_xs),
                    'max_x': max(island_xs),
                    'min_y': min(island_ys),
                    'max_y': max(island_ys),
                })
        
        bm.free()
        
        # Sort by vertex count (largest first)
        islands.sort(key=lambda x: x['verts'], reverse=True)
        
        print(f"\n  Individual buildings (loose parts): {len(islands)}")
        print(f"  {'#':>4}  {'Verts':>8}  {'Faces':>8}  {'X Range':>20}  {'Y Range':>20}")
        print(f"  {'─'*4}  {'─'*8}  {'─'*8}  {'─'*20}  {'─'*20}")
        
        for i, island in enumerate(islands):
            x_range = f"[{island['min_x']:.0f}, {island['max_x']:.0f}]"
            y_range = f"[{island['min_y']:.0f}, {island['max_y']:.0f}]"
            print(f"  {i+1:4d}  {island['verts']:8,}  {island['faces']:8,}  {x_range:>20}  {y_range:>20}")
            if i >= 49:  # Cap at 50 for readability
                remaining = len(islands) - 50
                if remaining > 0:
                    print(f"  ... and {remaining} more buildings")
                break
        
        # Summary stats
        if islands:
            vert_counts = [i['verts'] for i in islands]
            print(f"\n  Summary:")
            print(f"    Buildings found: {len(islands)}")
            print(f"    Largest: {max(vert_counts):,} vertices")
            print(f"    Smallest: {min(vert_counts):,} vertices")
            print(f"    Average: {sum(vert_counts) // len(vert_counts):,} vertices")
        
        print("="*70 + "\n")
        
        self.report({'INFO'}, f"Buildings mesh contains {len(islands)} separate buildings — see console for details")
        
        return {'FINISHED'}


class DEMPRINT_OT_DiagnoseCityJSON(Operator):
    """Analyze a CityJSON file and report building counts, types, and bounds"""
    bl_idname = "demprint.diagnose_cityjson"
    bl_label = "Analyze CityJSON File"
    bl_options = {'REGISTER'}
    
    @classmethod
    def poll(cls, context):
        props = context.scene.dem_print_props
        return (props.building_cityjson and 
                os.path.exists(props.building_cityjson))
    
    def execute(self, context):
        props = context.scene.dem_print_props
        filepath = props.building_cityjson
        
        print("\n" + "="*70)
        print("CITYJSON FILE ANALYSIS")
        print("="*70)
        print(f"  File: {os.path.basename(filepath)}")
        print(f"  Size: {os.path.getsize(filepath) / (1024*1024):.1f} MB")
        
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                cj = json.load(f)
        except Exception as e:
            self.report({'ERROR'}, f"Could not load CityJSON: {e}")
            return {'CANCELLED'}
        
        print(f"  CityJSON version: {cj.get('version', 'unknown')}")
        
        # Transform info
        transform = cj.get('transform', {})
        scale = transform.get('scale', [1, 1, 1])
        translate = transform.get('translate', [0, 0, 0])
        print(f"  Transform scale: {scale}")
        print(f"  Transform translate: {translate}")
        
        # Vertices
        verts = cj.get('vertices', [])
        print(f"  Total vertices: {len(verts):,}")
        
        if verts:
            # Calculate real-world bounds
            sample_step = max(1, len(verts) // 5000)
            xs, ys, zs = [], [], []
            for i in range(0, len(verts), sample_step):
                v = verts[i]
                xs.append(v[0] * scale[0] + translate[0])
                ys.append(v[1] * scale[1] + translate[1])
                zs.append(v[2] * scale[2] + translate[2])
            
            x_span = max(xs) - min(xs)
            y_span = max(ys) - min(ys)
            
            print(f"  Real-world bounds (sampled):")
            print(f"    X: [{min(xs):.4f}, {max(xs):.4f}] (span: {x_span:.4f})")
            print(f"    Y: [{min(ys):.4f}, {max(ys):.4f}] (span: {y_span:.4f})")
            print(f"    Z: [{min(zs):.4f}, {max(zs):.4f}]")
            
            # Detect geographic coordinates
            is_geographic = (
                -180.0 <= min(xs) and max(xs) <= 180.0 and
                -90.0 <= min(ys) and max(ys) <= 90.0 and
                x_span < 5.0 and y_span < 5.0
            )
            
            if is_geographic:
                cy = (min(ys) + max(ys)) / 2
                m_per_lon = 111320.0 * math.cos(math.radians(cy))
                m_per_lat = 111320.0
                est_x_m = x_span * m_per_lon
                est_y_m = y_span * m_per_lat
                print(f"  ⚠ COORDINATES APPEAR TO BE LAT/LON IN DEGREES")
                print(f"    Estimated extent in meters: {est_x_m:.0f}m × {est_y_m:.0f}m")
                print(f"    Center: ({(min(xs)+max(xs))/2:.4f}°, {cy:.4f}°)")
                print(f"    The addon will reproject these to local meters")
            else:
                print(f"  Coordinates appear to be projected (meters or similar)")
        
        # Check for CRS metadata
        cj_metadata = cj.get('metadata', {})
        cj_crs = (cj_metadata.get('referenceSystem', '') or 
                  cj_metadata.get('crs', '') or 'not specified')
        print(f"  Declared CRS: {cj_crs}")
        
        # City objects
        objects = cj.get('CityObjects', {})
        print(f"\n  Total CityObjects: {len(objects)}")
        
        # Count by type
        type_counts = {}
        has_geometry = 0
        has_children = 0
        has_parents = 0
        geom_types = {}
        lod_counts = {}
        
        for obj_id, obj_data in objects.items():
            obj_type = obj_data.get('type', 'Unknown')
            type_counts[obj_type] = type_counts.get(obj_type, 0) + 1
            
            geometry = obj_data.get('geometry', [])
            if geometry:
                has_geometry += 1
                for geom in geometry:
                    gt = geom.get('type', 'Unknown')
                    geom_types[gt] = geom_types.get(gt, 0) + 1
                    lod = str(geom.get('lod', 'none'))
                    lod_counts[lod] = lod_counts.get(lod, 0) + 1
            
            if obj_data.get('children'):
                has_children += 1
            if obj_data.get('parents'):
                has_parents += 1
        
        print(f"\n  Types:")
        for t, c in sorted(type_counts.items()):
            print(f"    {t}: {c}")
        
        print(f"\n  With geometry: {has_geometry}")
        print(f"  With children (parent objects): {has_children}")
        print(f"  With parents (child parts): {has_parents}")
        
        if geom_types:
            print(f"\n  Geometry types:")
            for gt, c in sorted(geom_types.items()):
                print(f"    {gt}: {c}")
        
        if lod_counts:
            print(f"\n  LoD levels:")
            for lod, c in sorted(lod_counts.items()):
                print(f"    LoD {lod}: {c}")
        
        # Check which buildings are Building vs BuildingPart
        building_types = {k: v for k, v in objects.items() 
                         if v.get('type', '').startswith('Building')}
        parent_buildings = {k: v for k, v in building_types.items() 
                          if v.get('type') == 'Building'}
        building_parts = {k: v for k, v in building_types.items() 
                         if v.get('type') == 'BuildingPart'}
        
        parents_with_geom = sum(1 for v in parent_buildings.values() if v.get('geometry'))
        parts_with_geom = sum(1 for v in building_parts.values() if v.get('geometry'))
        
        print(f"\n  Building breakdown:")
        print(f"    Building (parent): {len(parent_buildings)} ({parents_with_geom} with geometry)")
        print(f"    BuildingPart: {len(building_parts)} ({parts_with_geom} with geometry)")
        
        # Get terrain bounds if a DEM has been imported
        terrain_info = ""
        for obj in context.scene.objects:
            if obj.type == 'MESH' and 'dem' in obj.name.lower():
                bbox = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
                t_min_x = min(v.x for v in bbox)
                t_max_x = max(v.x for v in bbox)
                t_min_y = min(v.y for v in bbox)
                t_max_y = max(v.y for v in bbox)
                print(f"\n  Current terrain bounds (from '{obj.name}'):")
                print(f"    X: [{t_min_x:.1f}, {t_max_x:.1f}]")
                print(f"    Y: [{t_min_y:.1f}, {t_max_y:.1f}]")
                
                # Count buildings that would fall in bounds
                if verts:
                    # Need geoscn origin for proper comparison
                    geoscn_x, geoscn_y = 0, 0
                    scene = context.scene
                    if hasattr(scene, 'geoscn'):
                        geoscn = scene.geoscn
                        if hasattr(geoscn, 'crsx') and hasattr(geoscn, 'crsy'):
                            geoscn_x = geoscn.crsx
                            geoscn_y = geoscn.crsy
                    
                    in_bounds_count = 0
                    out_bounds_count = 0
                    no_geom_count = 0
                    
                    for bldg_id, bldg_data in building_types.items():
                        geometry = bldg_data.get('geometry', [])
                        if not geometry:
                            no_geom_count += 1
                            continue
                        
                        # Get first geometry's vertex indices
                        bldg_verts = set()
                        for geom in geometry:
                            boundaries = geom.get('boundaries', [])
                            # Simple recursive collection
                            def collect(data, s):
                                if isinstance(data, int):
                                    s.add(data)
                                elif isinstance(data, list):
                                    for item in data:
                                        collect(item, s)
                            collect(boundaries, bldg_verts)
                        
                        # Check bounds of first few vertices
                        found_inside = False
                        for vi in list(bldg_verts)[:10]:
                            if vi < len(verts):
                                v = verts[vi]
                                bx = v[0] * scale[0] + translate[0] - geoscn_x
                                by = v[1] * scale[1] + translate[1] - geoscn_y
                                if t_min_x <= bx <= t_max_x and t_min_y <= by <= t_max_y:
                                    found_inside = True
                                    break
                        
                        if found_inside:
                            in_bounds_count += 1
                        else:
                            out_bounds_count += 1
                    
                    print(f"\n  Buildings vs current terrain:")
                    print(f"    Would be inside terrain: {in_bounds_count}")
                    print(f"    Would be outside terrain: {out_bounds_count}")
                    print(f"    No geometry to check: {no_geom_count}")
                break
        
        print("="*70 + "\n")
        
        self.report({'INFO'}, 
                    f"CityJSON: {len(building_types)} building objects "
                    f"({has_geometry} with geometry) — see console for full analysis")
        
        return {'FINISHED'}


classes = (
    DEMPrintProperties,
    DEMPRINT_OT_Process,
    DEMPRINT_OT_BatchProcess,
    DEMPRINT_OT_BundleOutput,
    DEMPRINT_OT_ShowOutput,
    DEMPRINT_OT_LoadQGISProject,
    DEMPRINT_OT_DiagnoseBuildings,
    DEMPRINT_OT_DiagnoseCityJSON,
    DEMPRINT_PT_MainPanel,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.dem_print_props = PointerProperty(type=DEMPrintProperties)
    print("\n" + "="*70)
    print("DEM to 3D Print STL v" + ".".join(str(v) for v in bl_info["version"]))
    print("="*70)
    print("Features: Boundary clip, Water bodies, Mounting holes, CityJSON, Shapefiles, Batch")
    print("Compatibility: Blender 4.5+ and 5.0+")
    print("Location: Sidebar (N) → DEM Print tab")
    print("="*70 + "\n")

def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.dem_print_props

if __name__ == "__main__":
    register()
