"""Step 3: satellite / aerial imagery, one GeoTIFF per tile.

The Blender add-on loads every overlapping image in its Imagery Folder fully
into memory as floats, so one image per tile (with a few pixels of overlap
so the tile's own image covers it edge to edge) is far lighter than one big
mosaic. Images are 8-bit RGB GeoTIFFs in the same CRS as the DEM tiles.
"""

import math
import os
import uuid

import numpy as np
from osgeo import gdal

from . import crs as crsmod
from . import gdalutil as gu
from . import net

MERC_C = 40075016.68557849          # Web Mercator world width, meters
MERC_HALF = MERC_C / 2.0

SOURCES = {
    "esri": {
        "label": "Esri World Imagery (global, up to ~0.3 m)",
        "kind": "xyz",
        "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "maxz": 18,
        "attribution": "Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User Community "
                       "(Esri World Imagery; check Esri's terms before sharing prints commercially)",
    },
    "naip": {
        "label": "USGS NAIP (United States, ~0.3-0.6 m, public domain)",
        "kind": "arcgis",
        "native_m": 0.6,
        "url": "https://imagery.nationalmap.gov/arcgis/rest/services/USGSNAIPImagery/ImageServer/exportImage",
        "params": {"bandIds": "0,1,2", "pixelType": "U8",
                   "interpolation": "RSP_BilinearInterpolation"},
        "attribution": "USDA NAIP imagery via USGS The National Map (public domain)",
    },
    "usgs": {
        "label": "USGS Imagery Only basemap (United States, ~1-2 m, public domain)",
        "kind": "xyz",
        "url": "https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}",
        "maxz": 16,
        "attribution": "USGS The National Map: Orthoimagery (public domain)",
    },
    "xyz": {
        "label": "Custom XYZ tile URL",
        "kind": "xyz",
        "url": "",
        "maxz": 19,
        "attribution": "",
    },
    "local": {
        "label": "Raster layer / files I already have",
        "kind": "local",
        "attribution": "",
    },
}


# ---------------------------------------------------------------------------
# XYZ tiles
# ---------------------------------------------------------------------------

def _decode(data):
    """Tile bytes -> uint8 RGB array (h, w, 3) and a 'has pixels' mask, or None."""
    name = f"/vsimem/ttp_{uuid.uuid4().hex}"
    gdal.FileFromMemBuffer(name, data)
    try:
        ds = gdal.Open(name)
        if ds is None:
            return None
        b1 = ds.GetRasterBand(1)
        if ds.RasterCount == 1 and b1.GetColorTable() is not None:
            ds = gdal.Translate("", ds, format="MEM", rgbExpand="rgba")
        a = ds.ReadAsArray()
    except Exception:
        return None
    finally:
        gdal.Unlink(name)
    if a is None:
        return None
    if a.ndim == 2:
        a = a[None, :, :]
    a = a.astype(np.uint8, copy=False)
    n = a.shape[0]
    if n == 1:
        rgb = np.repeat(a, 3, axis=0)
        alpha = None
    elif n == 2:
        rgb = np.repeat(a[:1], 3, axis=0)
        alpha = a[1]
    else:
        rgb = a[:3]
        alpha = a[3] if n >= 4 else None
    rgb = np.ascontiguousarray(np.transpose(rgb, (1, 2, 0)))
    mask = (alpha > 0) if alpha is not None else np.ones(rgb.shape[:2], bool)
    return rgb, mask


def _is_placeholder(rgb, mask):
    """'Map data not yet available' style tiles: one flat colour plus a little text."""
    if not mask.any():
        return True
    px = rgb[mask].reshape(-1, 3)
    if px.shape[0] < 64:
        return False
    packed = (px[:, 0].astype(np.uint32) << 16) | (px[:, 1].astype(np.uint32) << 8) | px[:, 2]
    vals, counts = np.unique(packed, return_counts=True)
    top = counts.max() / packed.size
    if top < 0.85:
        return False
    colour = vals[counts.argmax()]
    # Pure white (snow, cloud) and pure black are real data often enough; keep them.
    return colour not in (0xFFFFFF, 0x000000)


class XYZFetcher:
    """Fetches XYZ tiles with a disk cache. Tiles that are missing, or are
    'no imagery here' placeholders, are replaced by the matching part of a
    parent tile from a coarser zoom level (up to max_up levels up)."""

    def __init__(self, url, cache_dir, feedback=None, log=None, threads=6, max_up=4):
        self.url = url.replace("${z}", "{z}").replace("${x}", "{x}").replace("${y}", "{y}")
        self.cache = cache_dir
        self.feedback = feedback
        self.log = log
        self.parallel = max(1, int(threads))
        self.max_up = max_up
        self.tile_px = None
        self.missing = 0
        self.fallbacks = 0
        self.failed = 0

    def _url(self, z, x, y):
        u = self.url
        if "{-y}" in u:
            u = u.replace("{-y}", str((1 << z) - 1 - y))
        return u.replace("{z}", str(z)).replace("{x}", str(x)).replace("{y}", str(y))

    def _path(self, z, x, y):
        return os.path.join(self.cache, str(z), str(x), f"{y}.bin")

    def _ensure(self, keys, is_canceled):
        """Download every tile in keys that isn't cached yet."""
        todo = [k for k in keys if not os.path.exists(self._path(*k))]
        if not todo:
            return
        urls = {self._url(*k): k for k in todo}
        got = net.fetch_many(list(urls), self.parallel, self.feedback, is_canceled)
        if is_canceled():
            raise gu.Cancelled()
        retry = []
        for u, k in urls.items():
            st, data = got.get(u, (None, b""))
            if st is None or st in (429,) or st >= 500:
                retry.append(k)
                continue
            self._store(k, data if st == 200 else b"")
        if retry:      # one slower second pass for network hiccups / busy servers
            got = net.fetch_many([self._url(*k) for k in retry], 2, self.feedback, is_canceled)
            for k in retry:
                st, data = got.get(self._url(*k), (None, b""))
                if st == 200:
                    self._store(k, data)
                elif st in (204, 403, 404):
                    self._store(k, b"")
                else:
                    self.failed += 1      # not cached: tried again next run

    def _store(self, k, data):
        p = self._path(*k)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def _load(self, k):
        p = self._path(*k)
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            data = f.read()
        if not data:
            return None
        dec = _decode(data)
        if dec is None or _is_placeholder(*dec):
            return None
        rgb = dec[0]
        if self.tile_px is None:
            self.tile_px = rgb.shape[0]
        if rgb.shape[0] != self.tile_px or rgb.shape[1] != self.tile_px:
            rgb = _resize_nn(rgb, self.tile_px)
        return rgb

    def mosaic(self, z, x0, x1, y0, y1, is_canceled):
        """Mosaic of tiles x0..x1, y0..y1 (inclusive) as an (H, W, 3) array."""
        wanted = [(z, x, y) for y in range(y0, y1 + 1) for x in range(x0, x1 + 1)]
        found = {}
        level = list(wanted)
        for up in range(self.max_up + 1):
            self._ensure(level, is_canceled)
            nxt = set()
            for k in level:
                a = self._load(k)
                if a is not None:
                    found[k] = a
                elif k[0] > 0 and up < self.max_up:
                    nxt.add((k[0] - 1, k[1] // 2, k[2] // 2))
            level = [k for k in nxt if k not in found]
            if not level:
                break
        t = self.tile_px or 256
        out = np.zeros(((y1 - y0 + 1) * t, (x1 - x0 + 1) * t, 3), np.uint8)
        for (zz, x, y) in wanted:
            arr = found.get((zz, x, y))
            if arr is None:
                for up in range(1, self.max_up + 1):
                    if zz - up < 0:
                        break
                    anc = found.get((zz - up, x >> up, y >> up))
                    if anc is not None:
                        f = 1 << up
                        sub = t // f
                        if sub < 1:
                            break
                        ox = (x % f) * sub
                        oy = (y % f) * sub
                        q = anc[oy:oy + sub, ox:ox + sub]
                        arr = np.repeat(np.repeat(q, f, axis=0), f, axis=1)
                        self.fallbacks += 1
                        break
            if arr is None:
                self.missing += 1
                continue
            if arr.shape[0] != t:
                arr = _resize_nn(arr, t)
            out[(y - y0) * t:(y - y0 + 1) * t, (x - x0) * t:(x - x0 + 1) * t] = arr
        return out, t


def _resize_nn(a, size):
    h, w = a.shape[:2]
    ri = (np.arange(size) * h // size)
    ci = (np.arange(size) * w // size)
    return a[ri][:, ci]


def _xyz_to_tile(fetcher, maxz, bounds, epsg, width, height, out_path, resample, is_canceled):
    """Render one output image from XYZ tiles."""
    b3857 = crsmod.transform_bounds(bounds, epsg, 3857)
    wgs = crsmod.transform_bounds(bounds, epsg, 4326)
    lat = (wgs[1] + wgs[3]) / 2.0
    ground_m = (bounds[2] - bounds[0]) * (crsmod.meters_per_unit(crsmod.srs_from_epsg(epsg)) or 1.0) / width
    merc_res = ground_m / max(0.05, math.cos(math.radians(lat)))
    z = int(math.ceil(math.log2(MERC_C / (256.0 * merc_res)) - 0.15))
    z = max(0, min(int(maxz), z))
    span = MERC_C / (1 << z)
    n = (1 << z) - 1
    x0 = max(0, int(math.floor((b3857[0] + MERC_HALF) / span)))
    x1 = min(n, int(math.floor((b3857[2] + MERC_HALF) / span)))
    y0 = max(0, int(math.floor((MERC_HALF - b3857[3]) / span)))
    y1 = min(n, int(math.floor((MERC_HALF - b3857[1]) / span)))
    arr, t = fetcher.mosaic(z, x0, x1, y0, y1, is_canceled)
    H, W = arr.shape[:2]
    mem = gdal.GetDriverByName("MEM").Create("", W, H, 3, gdal.GDT_Byte)
    mem.SetGeoTransform((-MERC_HALF + x0 * span, span / t, 0, MERC_HALF - y0 * span, 0, -span / t))
    mem.SetProjection(crsmod.srs_from_epsg(3857).ExportToWkt())
    for i in range(3):
        mem.GetRasterBand(i + 1).WriteArray(arr[:, :, i])
    gdal.Warp(out_path, mem, format="GTiff",
              outputBounds=bounds, width=width, height=height,
              dstSRS=f"EPSG:{epsg}", resampleAlg=resample,
              outputType=gdal.GDT_Byte, creationOptions=gu.GTIFF_RGB,
              multithread=True)
    mem = None
    return z


# ---------------------------------------------------------------------------
# Local rasters
# ---------------------------------------------------------------------------

def _local_rgb_vrt(files, cache_dir):
    """A VRT of the user's imagery with exactly three bands (R, G, B)."""
    os.makedirs(cache_dir, exist_ok=True)
    srcs = []
    for i, p in enumerate(files):
        ds = gdal.Open(p)
        n = ds.RasterCount
        b1 = ds.GetRasterBand(1)
        out = os.path.join(cache_dir, f"local_img_{i}.vrt")
        if n == 1 and b1.GetColorTable() is not None:
            gdal.Translate(out, ds, format="VRT", rgbExpand="rgb")
        elif n >= 3:
            gdal.Translate(out, ds, format="VRT", bandList=[1, 2, 3])
        else:
            gdal.Translate(out, ds, format="VRT", bandList=[1, 1, 1])
        srcs.append(out)
        ds = None
    if len(srcs) == 1:
        return srcs
    wkts = {gdal.Open(p).GetProjection() for p in srcs}
    if len(wkts) == 1:
        vrt = os.path.join(cache_dir, "local_imagery.vrt")
        gdal.BuildVRT(vrt, srcs)
        return [vrt]
    return srcs


# ---------------------------------------------------------------------------
# Step
# ---------------------------------------------------------------------------

def make_imagery(s, grid, tiles, paths, log, progress, is_canceled, feedback=None, on_output=None):
    key = s["img_source"]
    src = dict(SOURCES[key])
    if key == "xyz":
        src["url"] = s.get("img_url", "")
        if not src["url"]:
            raise RuntimeError("Enter an XYZ tile URL for the imagery.")
    maxz = int(s.get("img_maxz", src.get("maxz", 19)))
    epsg = s["epsg"]
    out_dir = paths["imagery"]
    os.makedirs(out_dir, exist_ok=True)
    gu.clear_rasters(out_dir, log)
    cache = os.path.join(paths["cache"], "imagery_" + key)
    os.makedirs(cache, exist_ok=True)

    n_px = int(s.get("img_px", 4096))
    buf = int(s.get("img_buffer_px", 8))
    res = grid["tile_w"] / n_px                       # CRS units per image pixel
    h_px = int(round(grid["tile_h"] / res))
    resample = s.get("img_resample", "bilinear")
    log(f"  {src['label']}")
    log(f"  {n_px} x {h_px} px per tile (+{buf} px overlap), "
        f"{res * grid['unit_m']:.2f} m per pixel")

    fetcher = None
    local_srcs = None
    if src["kind"] == "xyz":
        fetcher = XYZFetcher(src["url"], cache, feedback, log, threads=int(s.get("img_threads", 6)))
    elif src["kind"] == "local":
        files = list(s.get("img_files") or [])
        if not files:
            raise RuntimeError("Choose the imagery raster(s) to use.")
        local_srcs = _local_rgb_vrt(files, cache)

    todo = [t for t in tiles if t.get("file", True)]
    made = []
    zooms = set()
    for i, t in enumerate(todo):
        if is_canceled():
            raise gu.Cancelled()
        x0, y0, x1, y1 = t["bounds"]
        b = (x0 - buf * res, y0 - buf * res, x1 + buf * res, y1 + buf * res)
        w, h = n_px + 2 * buf, h_px + 2 * buf
        out = os.path.join(out_dir, t["name"] + ".tif")
        if src["kind"] == "xyz":
            zooms.add(_xyz_to_tile(fetcher, maxz, b, epsg, w, h, out, resample, is_canceled))
        elif src["kind"] == "arcgis":
            gu.arcgis_export(src["url"], b, w, h, epsg, src["params"], out,
                             os.path.join(cache, "chunks"), feedback=feedback, log=log,
                             is_canceled=is_canceled, creation=gu.GTIFF_RGB)
        else:
            gdal.Warp(out, local_srcs, format="GTiff", outputBounds=b, width=w, height=h,
                      dstSRS=f"EPSG:{epsg}", resampleAlg=resample, outputType=gdal.GDT_Byte,
                      creationOptions=gu.GTIFF_RGB, multithread=True,
                      warpOptions=["INIT_DEST=0"])
        made.append(out)
        log(f"  {t['name']}: imagery done ({i + 1}/{len(todo)})")
        if on_output:
            on_output("imagery_tile", out, t["name"])
        progress((i + 1) / max(1, len(todo)))

    if fetcher is not None:
        log(f"  Zoom level(s) used: {', '.join(str(z) for z in sorted(zooms))}")
        if fetcher.fallbacks:
            log(f"  {fetcher.fallbacks} map tile(s) had no imagery at that zoom; used a coarser level")
        if fetcher.failed:
            log(f"  {fetcher.failed} map tile(s) could not be downloaded (network); run Imagery again to fill them")
        if fetcher.missing:
            log(f"  {fetcher.missing} map tile(s) had no imagery at all (left black, which the "
                "add-on treats as 'no photo')")

    if made:
        gdal.BuildVRT(paths["imagery_vrt"], made)
    return {"files": made, "attribution": src.get("attribution", ""), "m_per_px": res * grid["unit_m"]}
