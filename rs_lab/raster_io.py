"""GDAL helpers: read/write rasters, band roles, block iteration, rasterizing training data,
plus QGIS styling helpers (main thread only)."""
import os
import tempfile

import numpy as np
from osgeo import gdal, ogr, osr

from . import catalog
from .compat import E
import logging

LOG = logging.getLogger(__name__)

gdal.UseExceptions()

DEFAULT_CLASSES = [
    (1, "Water", "#2b83ba"), (2, "Built-up", "#d7191c"), (3, "Rice / cropland", "#f2e35b"),
    (4, "Forest", "#1a7f3c"), (5, "Shrub / grassland", "#9bd06b"), (6, "Bare soil", "#c2a079"),
]

PALETTE = ["#2b83ba", "#d7191c", "#f2e35b", "#1a7f3c", "#9bd06b", "#c2a079", "#984ea3", "#ff7f00",
           "#a6cee3", "#fb9a99", "#b15928", "#6a3d9a", "#33a02c", "#e31a1c", "#1f78b4", "#ffff99",
           "#8dd3c7", "#bebada", "#80b1d3", "#fdb462"]


class RasterInfo:
    def __init__(self, path):
        ds = gdal.Open(path)
        self.path = path
        self.count = ds.RasterCount
        self.xsize, self.ysize = ds.RasterXSize, ds.RasterYSize
        self.gt = ds.GetGeoTransform()
        self.wkt = ds.GetProjection()
        self.meta = ds.GetMetadata() or {}
        self.descs, self.roles, self.nodata = [], {}, []
        for i in range(1, self.count + 1):
            b = ds.GetRasterBand(i)
            d = b.GetDescription() or "Band %d" % i
            self.descs.append(d)
            self.nodata.append(b.GetNoDataValue())
            r = catalog.role_from_desc(d)
            if r and r not in self.roles:
                self.roles[r] = i
        self.roles_guessed = False
        if not self.roles:
            try:
                xml = (ds.GetMetadata("xml:VRT") or [""])[0] if path.lower().endswith(".vrt") else ""
            except Exception:  # noqa: BLE001
                xml = ""
            self.roles = guess_roles(path, self.count, self.descs, xml, ds.GetRasterBand(1).DataType)
            self.roles_guessed = bool(self.roles)
        ds = None

    @property
    def pixel_area(self):
        a = abs(self.gt[1] * self.gt[5])
        srs = osr.SpatialReference(wkt=self.wkt) if self.wkt else None
        if srs is not None and srs.IsGeographic():
            # rough conversion of degrees^2 to m^2 at the image centre latitude
            lat = self.gt[3] + self.gt[5] * self.ysize / 2
            a = a * (111320.0 ** 2) * np.cos(np.radians(lat))
        return a

    def label(self, i):
        return "%d: %s" % (i, self.descs[i - 1])


LS89 = {1: "coastal", 2: "blue", 3: "green", 4: "red", 5: "nir", 6: "swir1", 7: "swir2"}
LS457 = {1: "blue", 2: "green", 3: "red", 4: "nir", 5: "swir1", 6: "tir", 7: "swir2"}
S2 = {"01": "coastal", "02": "blue", "03": "green", "04": "red", "05": "rededge1", "06": "rededge2",
      "07": "rededge3", "08": "nir", "8A": "nir2", "11": "swir1", "12": "swir2"}


def guess_roles(path, count, descs, vrt_xml="", dtype=None):
    """Band roles for an image whose band names do not say red / nir … — e.g. a stack the user built with
    QGIS Merge or Build Virtual Raster from single-band files. Uses, in order: Landsat / Sentinel-2 band numbers
    in the band names or (VRT) in each band's source file name, the sensor in the file name with the band count,
    then common band orders (4 bands = blue, green, red, nir; 3 bytes = red, green, blue)."""
    import re
    names = list(descs)
    if vrt_xml:
        for m in re.finditer(r'<VRTRasterBand[^>]*band="(\d+)"(.*?)</VRTRasterBand>', vrt_xml, re.S):
            src = re.search(r"<SourceFilename[^>]*>([^<]+)<", m.group(2))
            b = int(m.group(1))
            if src and 1 <= b <= count:
                names[b - 1] = names[b - 1] + " " + os.path.basename(src.group(1))
    hint = (os.path.basename(path) + " " + " ".join(names)).upper()
    landsat = LS89 if re.search(r"L[CO]0?[89]", hint) else LS457 if re.search(r"L[TE]0?[457]", hint) else None
    roles = {}
    for i, n in enumerate(names, 1):
        u = n.upper()
        m = re.search(r"(?<![A-Z0-9])B(0[1-9]|1[0-2]|8A)(?![0-9])", u)
        if m and landsat is None and m.group(1) in S2:
            roles.setdefault(S2[m.group(1)], i)
            continue
        m = re.search(r"(?:SR_|_)B(\d{1,2})(?![0-9A])", "_" + u)
        if m and landsat is not None and int(m.group(1)) in landsat:
            roles.setdefault(landsat[int(m.group(1))], i)
    if len(roles) >= 3:
        return roles
    six = {"blue": 1, "green": 2, "red": 3, "nir": 4, "swir1": 5, "swir2": 6}
    if landsat is LS89 and count == 7:                   # SR_B1 … SR_B7
        return {v: k for k, v in LS89.items()}
    if landsat is not None and count == 6:               # Landsat 8/9 B2–B7, Landsat 4–7 B1–B5, B7
        return six
    if count == 4:
        return {"blue": 1, "green": 2, "red": 3, "nir": 4}
    if count == 3 and dtype == gdal.GDT_Byte:
        return {"red": 1, "green": 2, "blue": 3}
    return {}


def read_band(path, i, window=None):
    ds = gdal.Open(path)
    b = ds.GetRasterBand(i)
    if window:
        x, y, w, h = window
        a = b.ReadAsArray(x, y, w, h).astype("float64")
    else:
        a = b.ReadAsArray().astype("float64")
    nd = b.GetNoDataValue()
    if nd is not None:
        a[a == nd] = np.nan
    return a


def read_stack(path, idxs, window=None):
    return np.stack([read_band(path, i, window) for i in idxs])


def iter_blocks(info, rows=512):
    for y in range(0, info.ysize, rows):
        yield (0, y, info.xsize, min(rows, info.ysize - y))


def sample_pixels(path, idxs, n=50000, seed=0):
    """Random sample of valid pixels (n, b) without reading everything at once."""
    info = RasterInfo(path)
    rng = np.random.default_rng(seed)
    per = max(1, n // max(1, int(np.ceil(info.ysize / 512))))
    out = []
    for win in iter_blocks(info):
        a = read_stack(path, idxs, win).reshape(len(idxs), -1).T
        a = a[np.isfinite(a).all(1)]
        if a.shape[0]:
            out.append(a[rng.choice(a.shape[0], min(per, a.shape[0]), replace=False)])
    return np.vstack(out) if out else np.empty((0, len(idxs)))


def create_like(path, info, nbands, dtype=gdal.GDT_Float32, nodata=None, descs=None):
    drv = gdal.GetDriverByName("GTiff")
    co = ["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER"]
    ds = drv.Create(path, info.xsize, info.ysize, nbands, dtype, co)
    ds.SetGeoTransform(info.gt)
    ds.SetProjection(info.wkt)
    for i in range(nbands):
        b = ds.GetRasterBand(i + 1)
        if nodata is not None:
            b.SetNoDataValue(nodata)
        if descs and i < len(descs):
            b.SetDescription(descs[i])
    return ds


def write_array(path, arr, info, dtype=gdal.GDT_Float32, nodata=None, descs=None, colors=None):
    arr = np.asarray(arr)
    if arr.ndim == 2:
        arr = arr[None]
    ds = create_like(path, info, arr.shape[0], dtype, nodata, descs)
    for i in range(arr.shape[0]):
        a = arr[i]
        if nodata is not None and np.issubdtype(a.dtype, np.floating):
            a = np.where(np.isfinite(a), a, nodata)
        ds.GetRasterBand(i + 1).WriteArray(a)
    if colors:
        ct = gdal.ColorTable()
        for v, hexc in colors.items():
            h = hexc.lstrip("#")
            ct.SetColorEntry(int(v), (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255))
        ds.GetRasterBand(1).SetRasterColorTable(ct)
    ds.FlushCache()
    ds = None
    return path


def rasterize_layer(vector_path, layer_name, field, info, all_touched=False):
    """Burn a vector field (class ids) onto the raster grid. Returns int32 array (0 = none)."""
    drv = gdal.GetDriverByName("MEM")
    ds = drv.Create("", info.xsize, info.ysize, 1, gdal.GDT_Int32)
    ds.SetGeoTransform(info.gt)
    ds.SetProjection(info.wkt)
    src = ogr.Open(vector_path)
    lyr = src.GetLayerByName(layer_name) if layer_name else src.GetLayer(0)
    opts = ["ATTRIBUTE=%s" % field]
    if all_touched:
        opts.append("ALL_TOUCHED=TRUE")
    gdal.RasterizeLayer(ds, [1], lyr, options=opts)
    a = ds.GetRasterBand(1).ReadAsArray()
    ds = None
    return a


def export_vector_for_raster(qgs_layer, info, selected_only=False):
    """Write a QGIS vector layer to a temp GeoPackage reprojected to the raster CRS."""
    from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransformContext,
                           QgsProject, QgsVectorFileWriter)
    tmp = os.path.join(tempfile.mkdtemp(prefix="rslab_v_"), "train.gpkg")
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = "train"
    opts.onlySelectedFeatures = selected_only
    crs = QgsCoordinateReferenceSystem()
    crs.createFromWkt(info.wkt)
    from qgis.core import QgsCoordinateTransform
    opts.ct = QgsCoordinateTransform(qgs_layer.crs(), crs, QgsProject.instance())
    ctx = QgsProject.instance().transformContext() if QgsProject.instance() else QgsCoordinateTransformContext()
    if hasattr(QgsVectorFileWriter, "writeAsVectorFormatV3"):
        res = QgsVectorFileWriter.writeAsVectorFormatV3(qgs_layer, tmp, ctx, opts)
    else:
        res = QgsVectorFileWriter.writeAsVectorFormatV2(qgs_layer, tmp, ctx, opts)
    if res[0] != E(QgsVectorFileWriter, "WriterError.NoError"):
        raise IOError("Could not export layer: %s" % (res[1] if len(res) > 1 else res))
    return tmp, "train"


def make_vrt_composite(path, bands, out_vrt):
    gdal.BuildVRT(out_vrt, [path], bandList=list(bands))
    return out_vrt


# =================================================================== QGIS styling (main thread)
def add_rgb_layer(path, name, rgb=(1, 2, 3), stretch="clip", group=None):
    from qgis.core import (QgsContrastEnhancement, QgsMultiBandColorRenderer, QgsRasterLayer,
                           QgsRasterMinMaxOrigin)
    lyr = QgsRasterLayer(path, name)
    if not lyr.isValid():
        return None
    r = QgsMultiBandColorRenderer(lyr.dataProvider(), *rgb)
    lyr.setRenderer(r)
    limits = {"clip": E(QgsRasterMinMaxOrigin, "Limits.CumulativeCut"), "minmax": E(QgsRasterMinMaxOrigin, "Limits.MinMax"),
              "std": E(QgsRasterMinMaxOrigin, "Limits.StdDev")}.get(stretch, E(QgsRasterMinMaxOrigin, "Limits.CumulativeCut"))
    lyr.setContrastEnhancement(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"), limits)
    _add(lyr, group)
    return lyr


def safe_range(vmin, vmax):
    """Finite, non-empty [vmin, vmax]. A zero or non-finite range (e.g. a mask where every pixel is 1, or an
    all-NaN band) makes QGIS compute an absurd label precision, which can crash Qt — so widen it here."""
    import math
    try:
        vmin, vmax = float(vmin), float(vmax)
    except (TypeError, ValueError):
        return 0.0, 1.0
    if not math.isfinite(vmin) or abs(vmin) > 1e30:
        vmin = 0.0
    if not math.isfinite(vmax) or abs(vmax) > 1e30:
        vmax = vmin + 1.0
    if vmax < vmin:
        vmin, vmax = vmax, vmin
    span = vmax - vmin
    if span <= 1e-9 * max(1.0, abs(vmin), abs(vmax)):
        vmin, vmax = vmin - 0.5, vmax + 0.5
    return vmin, vmax


def _label(v, span):
    """Short legend label with a sensible number of decimals for the range."""
    import math
    dec = 0 if span >= 50 else max(0, min(4, int(math.ceil(-math.log10(span / 10.0)))))
    return ("%.*f" % (dec, v)).rstrip("0").rstrip(".") if dec else "%.0f" % v


# ColorBrewer / matplotlib stops, so ramps work even when the QGIS style library is missing or incomplete
BUILTIN_RAMPS = {
    "RdYlGn": "a50026 d73027 f46d43 fdae61 fee08b ffffbf d9ef8b a6d96a 66bd63 1a9850 006837",
    "Spectral": "9e0142 d53e4f f46d43 fdae61 fee08b ffffbf e6f598 abdda4 66c2a5 3288bd 5e4fa2",
    "RdYlBu": "a50026 d73027 f46d43 fdae61 fee090 ffffbf e0f3f8 abd9e9 74add1 4575b4 313695",
    "RdBu": "67001f b2182b d6604d f4a582 fddbc7 f7f7f7 d1e5f0 92c5de 4393c3 2166ac 053061",
    "BrBG": "543005 8c510a bf812d dfc27d f6e8c3 f5f5f5 c7eae5 80cdc1 35978f 01665e 003c30",
    "PiYG": "8e0152 c51b7d de77ae f1b6da fde0ef f7f7f7 e6f5d0 b8e186 7fbc41 4d9221 276419",
    "Blues": "f7fbff deebf7 c6dbef 9ecae1 6baed6 4292c6 2171b5 08519c 08306b",
    "Greens": "f7fcf5 e5f5e0 c7e9c0 a1d99b 74c476 41ab5d 238b45 006d2c 00441b",
    "Reds": "fff5f0 fee0d2 fcbba1 fc9272 fb6a4a ef3b2c cb181d a50f15 67000d",
    "Oranges": "fff5eb fee6ce fdd0a2 fdae6b fd8d3c f16913 d94801 a63603 7f2704",
    "Purples": "fcfbfd efedf5 dadaeb bcbddc 9e9ac8 807dba 6a51a3 54278f 3f007d",
    "Greys": "ffffff f0f0f0 d9d9d9 bdbdbd 969696 737373 525252 252525 000000",
    "YlOrRd": "ffffcc ffeda0 fed976 feb24c fd8d3c fc4e2a e31a1c bd0026 800026",
    "YlOrBr": "ffffe5 fff7bc fee391 fec44f fe9929 ec7014 cc4c02 993404 662506",
    "YlGn": "ffffe5 f7fcb9 d9f0a3 addd8e 78c679 41ab5d 238443 006837 004529",
    "YlGnBu": "ffffd9 edf8b1 c7e9b4 7fcdbb 41b6c4 1d91c0 225ea8 253494 081d58",
    "PuBu": "fff7fb ece7f2 d0d1e6 a6bddb 74a9cf 3690c0 0570b0 045a8d 023858",
    "PuBuGn": "fff7fb ece2f0 d0d1e6 a6bddb 67a9cf 3690c0 02818a 016c59 014636",
    "Viridis": "440154 482878 3e4989 31688e 26828e 1f9e89 35b779 6ece58 b5de2b fde725",
    "Magma": "000004 180f3d 440f76 721f81 9e2f7f cd4071 f1605d fd9668 feca8d fcfdbf",
    "Inferno": "000004 1b0c41 4a0c6b 781c6d a52c60 cf4446 ed6925 fb9b06 f7d13d fcffa4",
    "Terrain": "333399 0294fa 24d36d b6f08a dbd085 92735e b8a19c ffffff",
}


def _gradient(colors):
    from qgis.core import QgsGradientColorRamp, QgsGradientStop
    from qgis.PyQt.QtGui import QColor
    cs = [QColor(c) for c in colors]
    cs = [c for c in cs if c.isValid()] or [QColor("#2b83ba"), QColor("#d7191c")]
    if len(cs) == 1:
        cs = cs * 2
    n = len(cs) - 1
    stops = [QgsGradientStop(i / float(n), cs[i]) for i in range(1, n)]
    return QgsGradientColorRamp(cs[0], cs[-1], False, stops)


def make_ramp(spec="Spectral"):
    """A colour ramp from: a QGIS style name ("RdYlGn", "viridis"; "_r" = reversed), a built-in copy of the
    common ColorBrewer / matplotlib ramps, or an Earth-Engine-style palette — a list or a comma-separated text of
    colour names or hex codes ("blue,white,green", ["FF0000", "00FF00"], "#d7191c,#2b83ba"). Never returns None."""
    import re
    if isinstance(spec, (list, tuple)):
        return _gradient([c if str(c).startswith("#") or not re.fullmatch(r"[0-9A-Fa-f]{6}", str(c)) else "#" + c
                          for c in spec])
    spec = str(spec or "Spectral").strip()
    if "," in spec:
        return make_ramp([c.strip() for c in spec.split(",") if c.strip()])
    rev = spec.lower().endswith("_r")
    name = spec[:-2] if rev else spec
    rp = None
    try:
        from qgis.core import QgsStyle
        st = QgsStyle.defaultStyle()
        if st is not None:
            real = next((n for n in st.colorRampNames() if n.lower() == name.lower()), None)
            rp = st.colorRamp(real) if real else None
    except Exception:  # noqa: BLE001
        rp = None
    if rp is None:
        key = next((k for k in BUILTIN_RAMPS if k.lower() == name.lower()), None)
        if key is None and re.fullmatch(r"#?[0-9A-Fa-f]{6}", name):
            return _gradient(["#ffffff", name if name.startswith("#") else "#" + name])
        rp = _gradient(["#" + c for c in BUILTIN_RAMPS[key or "Spectral"].split()])
    if rev:
        try:
            rp.invert()
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
    return rp


def add_single_layer(path, name, ramp="RdYlGn", vmin=None, vmax=None, group=None, band=1, classes=9):
    """Pseudocolour layer. The colour-ramp items and their labels are built here (not by
    QgsColorRampShader.classifyColorRamp), with a guarded min/max."""
    from qgis.core import (QgsColorRampShader, QgsRasterLayer, QgsRasterShader,
                           QgsSingleBandPseudoColorRenderer)
    lyr = QgsRasterLayer(path, name)
    if not lyr.isValid():
        return None
    if vmin is None or vmax is None:
        try:
            st = lyr.dataProvider().bandStatistics(band)
            vmin = st.minimumValue if vmin is None else vmin
            vmax = st.maximumValue if vmax is None else vmax
        except Exception:  # noqa: BLE001
            vmin, vmax = 0, 1
    vmin, vmax = safe_range(vmin, vmax)
    rp = make_ramp(ramp)
    span = vmax - vmin
    n = max(2, int(classes))
    items = []
    for i in range(n):
        t = i / float(n - 1)
        v = vmin + t * span
        items.append(QgsColorRampShader.ColorRampItem(v, rp.color(t), _label(v, span)))
    fn = QgsColorRampShader(vmin, vmax)
    try:                                   # QGIS ≥ 3.30 / Qt6
        from qgis.core import Qgis
        fn.setColorRampType(Qgis.ShaderInterpolationMethod.Linear)
    except Exception:  # noqa: BLE001
        fn.setColorRampType(E(QgsColorRampShader, "Type.Interpolated"))
    try:
        fn.setSourceColorRamp(rp.clone())
    except Exception:  # noqa: BLE001
        LOG.debug("ignored error", exc_info=True)
    fn.setColorRampItemList(items)
    shader = QgsRasterShader()
    shader.setRasterShaderFunction(fn)
    ren = QgsSingleBandPseudoColorRenderer(lyr.dataProvider(), band, shader)
    ren.setClassificationMin(vmin)
    ren.setClassificationMax(vmax)
    lyr.setRenderer(ren)
    _add(lyr, group)
    return lyr


def set_rgb_minmax(lyr, vmin, vmax):
    """Explicit stretch (same min/max on R, G and B), like GEE vis params."""
    from qgis.core import QgsContrastEnhancement
    vmin, vmax = safe_range(vmin, vmax)
    ren = lyr.renderer()
    prov = lyr.dataProvider()
    for i, setter in enumerate(("setRedContrastEnhancement", "setGreenContrastEnhancement", "setBlueContrastEnhancement")):
        band = (ren.redBand(), ren.greenBand(), ren.blueBand())[i]
        ce = QgsContrastEnhancement(prov.dataType(band))
        ce.setContrastEnhancementAlgorithm(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"))
        ce.setMinimumValue(vmin)
        ce.setMaximumValue(vmax)
        getattr(ren, setter)(ce)
    lyr.triggerRepaint()


def add_gray_layer(path, name, group=None, stretch=True):
    from qgis.core import (QgsContrastEnhancement, QgsRasterLayer, QgsRasterMinMaxOrigin,
                           QgsSingleBandGrayRenderer)
    lyr = QgsRasterLayer(path, name)
    if not lyr.isValid():
        return None
    lyr.setRenderer(QgsSingleBandGrayRenderer(lyr.dataProvider(), 1))
    if stretch:
        lyr.setContrastEnhancement(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"),
                                   E(QgsRasterMinMaxOrigin, "Limits.CumulativeCut"))
    _add(lyr, group)
    return lyr


# ------------------------------------------------------------------ translatable legend labels
# A class entry is (value, key, '#hex') or (value, key, '#hex', [args]).  `key` is the ENGLISH
# label (or a %-template such as "Cluster %s" / "%s → %s"); args are themselves English keys.
# The entries are stored on the layer so a language switch can relabel the legend.
CLASS_PROP = "rslab_classes"


def class_label(key, args=None):
    from .i18n import tr
    if args:
        try:
            return tr(key) % tuple(tr(str(a)) for a in args)
        except Exception:  # noqa: BLE001
            return key
    return tr(str(key))


def _norm(classes):
    out = []
    for c in classes:
        v, key, col = c[0], c[1], c[2]
        args = list(c[3]) if len(c) > 3 and c[3] else []
        out.append([int(v), str(key), str(col), [str(a) for a in args]])
    return out


def _paletted(lyr, entries):
    from qgis.core import QgsPalettedRasterRenderer
    from qgis.PyQt.QtGui import QColor
    cl = [QgsPalettedRasterRenderer.Class(v, QColor(col), class_label(key, args)) for v, key, col, args in entries]
    lyr.setRenderer(QgsPalettedRasterRenderer(lyr.dataProvider(), 1, cl))


def add_class_layer(path, name, classes, group=None):
    """classes: list of (value, english_key, '#hex'[, args]) — labels are shown in the current language."""
    import json
    from qgis.core import QgsRasterLayer
    lyr = QgsRasterLayer(path, name)
    if not lyr.isValid():
        return None
    entries = _norm(classes)
    _paletted(lyr, entries)
    lyr.setCustomProperty(CLASS_PROP, json.dumps(entries, ensure_ascii=False))
    _add(lyr, group)
    return lyr


def set_vector_classes(vl, classes, field):
    """Categorized style for a vector layer, with translatable labels ('<id> <name>')."""
    import json
    from qgis.core import QgsCategorizedSymbolRenderer, QgsRendererCategory, QgsSymbol
    from qgis.PyQt.QtGui import QColor
    entries = _norm(classes)
    cats = []
    for v, key, col, args in entries:
        sym = QgsSymbol.defaultSymbol(vl.geometryType())
        sym.setColor(QColor(col))
        sym.setOpacity(0.6)
        cats.append(QgsRendererCategory(v, sym, "%d %s" % (v, class_label(key, args))))
    vl.setRenderer(QgsCategorizedSymbolRenderer(field, cats))
    vl.setCustomProperty(CLASS_PROP, json.dumps(entries, ensure_ascii=False))


def relabel_layer(lyr):
    """Re-apply legend labels in the current language. Returns True if the layer changed."""
    import json
    raw = lyr.customProperty(CLASS_PROP)
    if not raw:
        return False
    try:
        entries = json.loads(raw)
    except Exception:  # noqa: BLE001
        return False
    from qgis.core import QgsRasterLayer, QgsVectorLayer
    if isinstance(lyr, QgsRasterLayer):
        _paletted(lyr, entries)
    elif isinstance(lyr, QgsVectorLayer):
        ren = lyr.renderer()
        if hasattr(ren, "categories"):
            labels = {v: "%d %s" % (v, class_label(k, a)) for v, k, _, a in entries}
            for i, cat in enumerate(ren.categories()):
                try:
                    v = int(cat.value())
                except Exception:  # noqa: BLE001
                    LOG.debug("ignored error", exc_info=True)
                    continue
                if v in labels:
                    ren.updateCategoryLabel(i, labels[v])
    lyr.triggerRepaint()
    return True


def _add(lyr, group=None):
    from qgis.core import QgsProject
    proj = QgsProject.instance()
    if group:
        root = proj.layerTreeRoot()
        g = root.findGroup(group) or root.insertGroup(0, group)
        proj.addMapLayer(lyr, False)
        g.insertLayer(0, lyr)
    else:
        proj.addMapLayer(lyr)


def raster_path(layer):
    src = layer.source()
    return src.split("|")[0]
