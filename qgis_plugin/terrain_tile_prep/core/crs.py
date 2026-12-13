"""Coordinate system helpers.

The Blender add-on (dem_to_3d_print.py) reads the EPSG code from each GeoTIFF
and does its own projection math without GDAL. It understands geographic
lat/lon, Web Mercator, UTM (WGS84 and the NAD83 realisations) and the three
Colorado State Plane zones. Anything else imports, but imagery and overlay
alignment fall back to guesses, so this plugin steers every output into a
CRS from that list. UTM (WGS84) is the default because it exists everywhere
on Earth and is metric.
"""

import math

from osgeo import osr

FTUS = 1200.0 / 3937.0

# Mirrors _crs_kind() in the Blender add-on. Keep the two in step.
_CO_SPCS = {
    26953, 26954, 26955, 2231, 2232, 2233, 2772, 2773, 2774, 2876, 2877, 2878,
    6429, 6427, 6431, 6430, 6428, 6432, 3503, 3501, 3505, 3504, 3502, 3506,
}


def addon_crs_kind(epsg):
    """What the Blender add-on calls this EPSG code, or None if it doesn't know it."""
    try:
        e = int(epsg)
    except (TypeError, ValueError):
        return None
    if e in (4326, 4269, 6318, 4152, 4759):
        return "geographic"
    if e in (3857, 900913, 102100, 102113):
        return "web mercator"
    if 26901 <= e <= 26923 or 6330 <= e <= 6348 or 3740 <= e <= 3751:
        return "UTM (NAD83)"
    if 32601 <= e <= 32660:
        return "UTM north (WGS84)"
    if 32701 <= e <= 32760:
        return "UTM south (WGS84)"
    if e in _CO_SPCS:
        return "Colorado State Plane"
    return None


def utm_epsg(lon, lat):
    """WGS84 UTM zone EPSG code for a point (326xx north, 327xx south)."""
    lon = ((lon + 180.0) % 360.0) - 180.0
    zone = int(math.floor((lon + 180.0) / 6.0)) + 1
    zone = max(1, min(60, zone))
    return (32600 if lat >= 0 else 32700) + zone


def srs_from_epsg(epsg):
    s = osr.SpatialReference()
    s.ImportFromEPSG(int(epsg))
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def srs_from_wkt(wkt):
    s = osr.SpatialReference()
    s.ImportFromWkt(wkt)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def meters_per_unit(srs):
    """Meters per linear unit of a projected CRS (1.0 for metric, None if geographic)."""
    if srs.IsGeographic():
        return None
    return float(srs.GetLinearUnits())


def transform_bounds(bounds, src, dst, densify=21):
    """Bounding box (xmin, ymin, xmax, ymax) of a rectangle after reprojection.

    src and dst are osr.SpatialReference objects or EPSG integers.
    """
    if not isinstance(src, osr.SpatialReference):
        src = srs_from_epsg(src)
    if not isinstance(dst, osr.SpatialReference):
        dst = srs_from_epsg(dst)
    ct = osr.CoordinateTransformation(src, dst)
    xmin, ymin, xmax, ymax = bounds
    if hasattr(ct, "TransformBounds"):
        return tuple(ct.TransformBounds(xmin, ymin, xmax, ymax, densify))
    xs, ys = [], []
    for i in range(densify + 1):
        t = i / densify
        for x, y in ((xmin + t * (xmax - xmin), ymin), (xmin + t * (xmax - xmin), ymax),
                     (xmin, ymin + t * (ymax - ymin)), (xmax, ymin + t * (ymax - ymin))):
            px, py, _ = ct.TransformPoint(x, y)
            xs.append(px)
            ys.append(py)
    return min(xs), min(ys), max(xs), max(ys)
