"""Main dock panel: Setup · Download · Composite · Indices · Filters/PCA · Unsupervised ·
Supervised · Accuracy · Change.  Rebuilt in place when the language changes."""
import csv
import math
import os
import random
import re
import tempfile

import numpy as np
from qgis.core import (QgsSettings, QgsContrastEnhancement, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsField, QgsFields, QgsGeometry, QgsMultiBandColorRenderer,
                       QgsProject, QgsRasterMinMaxOrigin, QgsSymbol,
                       QgsVectorFileWriter, QgsVectorLayer)
from qgis.gui import QgsFileWidget, QgsMapLayerComboBox, QgsFieldComboBox
from qgis.PyQt.QtCore import QDate, QPoint, QRect, QSize
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractButton, QAbstractItemView, QCheckBox, QColorDialog, QComboBox,
                                 QDateEdit, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
                                 QLabel, QLayout, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                                 QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
                                 QTableWidget, QTableWidgetItem, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from . import aoi as aoimod
from . import catalog, deps, plots, procs, report, tasks
from . import season_clusters as sc
from . import raster_io as rio
from .compat import (EA, web_url, CHECKABLE, CHECKED, EDITABLE, NO_EDIT, RESIZE_CONTENTS, SCROLL_OFF, SELECT_ROWS,
                     UNCHECKED, USER_ROLE, YES, NO, E, Qt, field_filter_numeric, layer_filter,
                     set_layer_filters, label_font)
from .i18n import language, set_language, tr
from .lessons import lesson
import logging

LOG = logging.getLogger(__name__)

GROUP = "LEE RS Lab"
HERE = os.path.dirname(__file__)


def _ftype(kind):
    from qgis.core import Qgis
    if Qgis.QGIS_VERSION_INT >= 33800:
        from qgis.PyQt.QtCore import QMetaType
        return E(QMetaType, "Type.Int" if kind == "int" else "Type.QString")
    from qgis.PyQt.QtCore import QVariant
    return QVariant.Int if kind == "int" else QVariant.String


def _multipolygon():
    try:
        from qgis.core import Qgis
        return Qgis.WkbType.MultiPolygon
    except Exception:  # noqa: BLE001
        from qgis.core import QgsWkbTypes
        return EA((Qgis, "WkbType.MultiPolygon"), (QgsWkbTypes, "Type.MultiPolygon"))


def default_out_dir():
    from qgis.core import QgsSettings
    d = QgsSettings().value("rs_lab/out_dir", "", type=str)
    return d or os.path.join(os.path.expanduser("~"), "RS_Lab")


# ============================================================ small widget helpers
def btn(text, cb=None, tip=None, primary=False):
    b = QPushButton(text)
    if cb:
        b.clicked.connect(cb)
    if tip:
        b.setToolTip(tip)
    if primary:
        b.setStyleSheet("QPushButton{background:#1f6fb2;color:white;font-weight:bold;padding:5px 10px;"
                        "border-radius:4px}QPushButton:disabled{background:#9db8cf}")
    return b


class FlowLayout(QLayout):
    """Lays buttons out left to right and wraps them onto the next line when the dock is narrow,
    so a row of buttons never forces the panel to be wide."""

    def __init__(self, parent=None, spacing=4):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        try:
            return Qt.Orientations()            # Qt5
        except AttributeError:
            return Qt.Orientation(0)            # Qt6

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do(rect, False)

    def sizeHint(self):
        w = h = 0
        for it in self._items:
            s = it.sizeHint()
            w += s.width() + self.spacing()
            h = max(h, s.height())
        return QSize(w, h)

    def minimumSize(self):
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        return s

    def _do(self, rect, test):
        x, y, line_h, sp = rect.x(), rect.y(), 0, self.spacing()
        for it in self._items:
            if it.isEmpty():
                continue
            hint = it.sizeHint()
            nx = x + hint.width()
            if nx > rect.right() + 1 and line_h > 0:
                x, y = rect.x(), y + line_h + sp
                nx, line_h = x + hint.width(), 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = nx + sp
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


def row(*widgets):
    """A row of widgets. A row made only of buttons wraps (FlowLayout); mixed rows stay horizontal."""
    real = [w for w in widgets if not (isinstance(w, str) and w == "stretch")]
    if len(real) >= 2 and all(isinstance(w, QAbstractButton) for w in real):
        h = FlowLayout()
        for w in real:
            h.addWidget(w)
        return h
    h = QHBoxLayout()
    for w in widgets:
        if isinstance(w, str) and w == "stretch":
            h.addStretch(1)
        else:
            h.addWidget(w)
    return h


def sub(lay, text):
    """Small bold sub-heading inside a section (replaces a framed QGroupBox)."""
    lab = QLabel("<b>%s</b>" % text)
    lab.setStyleSheet("color:#1f5f8b;margin-top:4px")
    lay.addWidget(lab)
    return lab


class Section(QWidget):
    """Collapsible section: a header button and a body. Sections of one page form an accordion
    (opening one closes the others) so a page is only as tall as the step you are working on."""

    def __init__(self, key, title, lesson_key=None, accordion=None):
        super().__init__()
        self.key, self.accordion = key, accordion
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self.title = title
        self.head = QPushButton("▸  " + title.replace("&", "&&"))
        self.head.setObjectName("sec_" + key)
        self.head.setCheckable(True)
        self.head.setFlat(True)
        self.head.setSizePolicy(E(QSizePolicy, "Policy.Ignored"), E(QSizePolicy, "Policy.Fixed"))
        self.head.setToolTip(title)
        self.head.setStyleSheet("QPushButton{font-weight:bold;text-align:left;padding:5px 6px;border:none;"
                                "border-bottom:1px solid #d5e1ec;background:#f3f7fb;color:#1f3f5b}"
                                "QPushButton:checked{background:#e3eef8;color:#1f5f8b}")
        v.addWidget(self.head)
        self.body = QWidget()
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(6, 4, 4, 8)
        self.body.setVisible(False)
        v.addWidget(self.body)
        if lesson_key:
            lab = QLabel(lesson(lesson_key, language()))
            lab.setWordWrap(True)
            lab.setTextFormat(E(Qt, "TextFormat.RichText"))
            lab.setStyleSheet("background:#f4f8fb;padding:6px;border-radius:4px")
            lab.setVisible(False)
            lb = QToolButton()
            lb.setText("📖 " + tr("Lesson"))
            lb.setCheckable(True)
            lb.setAutoRaise(True)
            lb.setStyleSheet("QToolButton{color:#1f6fb2;font-size:11px}")
            lb.toggled.connect(lab.setVisible)
            self.lay.addWidget(lb)
            self.lay.addWidget(lab)
        self.head.toggled.connect(self._toggled)

    def _toggled(self, on):
        self.body.setVisible(on)
        self.head.setText(("▾  " if on else "▸  ") + self.title.replace("&", "&&"))
        if on and self.accordion is not None:
            for s in self.accordion:
                if s is not self and s.head.isChecked():
                    s.head.setChecked(False)

    def open(self):
        self.head.setChecked(True)


class Page:
    """One tab: a scroll area holding collapsible sections (or plain content)."""

    def __init__(self, tabs, title, tip=None):
        self.inner = QWidget()
        self.lay = QVBoxLayout(self.inner)
        self.lay.setContentsMargins(2, 2, 2, 2)
        self.lay.setSpacing(2)
        self.sections = []
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(SCROLL_OFF)
        self.scroll.setFrameShape(E(QScrollArea, "Shape.NoFrame"))
        self.scroll.setWidget(self.inner)
        i = tabs.addTab(self.scroll, title)
        if tip:
            tabs.setTabToolTip(i, tip)

    def section(self, key, title, lesson_key=None):
        s = Section(key, title, lesson_key, self.sections)
        self.sections.append(s)
        self.lay.addWidget(s)
        return s


def table(headers, min_h=96, editable=False, hidden=False):
    """hidden=True for result tables: they stay out of the way until fill() puts rows in."""
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setMinimumHeight(min(min_h, 120))
    t.setMaximumHeight(max(min_h, 120) + 140)
    if hidden:
        t.setVisible(False)
    t.setSelectionBehavior(SELECT_ROWS)
    if not editable:
        t.setEditTriggers(NO_EDIT)
    t.horizontalHeader().setSectionResizeMode(RESIZE_CONTENTS)
    t.horizontalHeader().setStretchLastSection(True)
    t.verticalHeader().setVisible(False)
    return t


def fill(t, rows, fmt="%.3f"):
    t.setVisible(True)
    t.setRowCount(0)
    for r in rows:
        i = t.rowCount()
        t.insertRow(i)
        for j, v in enumerate(r):
            if isinstance(v, float):
                s = "—" if v != v else fmt % v
            else:
                s = str(v)
            t.setItem(i, j, QTableWidgetItem(s))


def non_file_providers():
    """Every raster provider except GDAL: web basemaps (XYZ/WMS like Google Satellite), WCS,
    ArcGIS services, PostGIS rasters, virtual rasters… — they have no file whose bands we can read."""
    try:
        from qgis.core import QgsProviderRegistry
        return [p for p in QgsProviderRegistry.instance().providerList() if p != "gdal"]
    except Exception:  # noqa: BLE001
        return ["wms", "wcs", "arcgismapserver", "postgresraster", "virtualraster", "mdal", "pdal", "vectortile"]


def raster_combo():
    c = QgsMapLayerComboBox()
    c.setFilters(layer_filter("raster"))
    c.setExcludedProviders(non_file_providers())   # only file-based (GDAL) rasters
    c.setAllowEmptyLayer(True)
    c.setLayer(None)                                # start empty instead of picking a random layer
    return c


def checklist(min_h=96):
    lw = QListWidget()
    lw.setMinimumHeight(min(min_h, 96))
    lw.setMaximumHeight(170)
    return lw


def checked_data(lw):
    out = []
    for i in range(lw.count()):
        it = lw.item(i)
        if it.checkState() == CHECKED:
            out.append(it.data(USER_ROLE))
    return out


def add_check(lw, text, data, on=True, tip=None):
    it = QListWidgetItem(text)
    it.setFlags(it.flags() | CHECKABLE)
    it.setCheckState(CHECKED if on else UNCHECKED)
    it.setData(USER_ROLE, data)
    if tip:
        it.setToolTip(tip)
    lw.addItem(it)
    return it


def layer_path(lyr):
    return rio.raster_path(lyr) if lyr is not None else None


def layer_info(lyr):
    """RasterInfo of a file-based raster layer, or None (web layer, missing file, unreadable)."""
    if lyr is None:
        return None
    try:
        if lyr.providerType() != "gdal":
            return None
        info = rio.RasterInfo(layer_path(lyr))
    except Exception:  # noqa: BLE001
        return None
    try:                                  # roles corrected by the user in Spectral indices › Band roles
        import json
        fix = lyr.customProperty("rslab_roles")
        if fix:
            info.roles = {k: int(v) for k, v in json.loads(fix).items() if 1 <= int(v) <= info.count}
            info.roles_guessed = False
    except Exception:  # noqa: BLE001
        LOG.debug("ignored error", exc_info=True)
    return info


# ============================================================ panel
class Panel(QWidget):
    def __init__(self, plugin):
        super().__init__()
        self.plugin, self.iface = plugin, plugin.iface
        self.canvas = self.iface.mapCanvas()
        self.session = plugin.session
        self.aoi_geom = plugin.session.get("aoi_geom")
        self.admin = plugin.admin_backend
        self.rect_tool = None
        self.profile_tool = None
        self.proc = None
        self.build()
        if self.aoi_geom is None:
            from qgis.PyQt.QtCore import QTimer
            QTimer.singleShot(300, self.restore_aoi)

    # ------------------------------------------------------------ layout
    def build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(3, 3, 3, 3)
        root.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(3)
        title = QLabel("<b><span style='color:#1f6fb2'>LEE</span> RS Lab</b>")
        title.setToolTip("LEE · " + tr("Local Earth Engine") + " — " +
                         tr("Earth-Engine-style analysis that runs on your computer with free data — no login"))
        self.lang = QComboBox()
        self.lang.setObjectName("_lang")
        self.lang.addItem("English", "en")
        self.lang.addItem("ខ្មែរ (Khmer)", "km")
        self.lang.setCurrentIndex(1 if language() == "km" else 0)
        self.lang.currentIndexChanged.connect(self.on_lang)
        self.mode = QComboBox()                   # Basic = the short path for beginners; Advanced = every tool
        self.mode.setObjectName("_mode")
        self.mode.addItem(tr("Basic"), "basic")
        self.mode.addItem(tr("Advanced"), "advanced")
        self.mode.setToolTip(tr("Basic shows only the main steps; Advanced shows every tool (filters, PCA, "
                                "ISODATA, other algorithms, signatures, WorldCover training, polygons, LEE scripts)."))
        self.mode.setCurrentIndex(1 if QgsSettings().value("rs_lab/mode", "basic", type=str) == "advanced" else 0)
        from . import basemaps as bmod
        from qgis.PyQt.QtGui import QIcon
        bmb = QToolButton()                       # basemaps live in the panel (no second toolbar icon)
        bmb.setIcon(QIcon(os.path.join(HERE, "icons", "basemap.svg")))
        bmb.setToolTip(tr("Add a basemap"))
        bmb.setAutoRaise(True)
        bmb.setPopupMode(E(QToolButton, "ToolButtonPopupMode.InstantPopup"))
        bmb.setMenu(bmod.build_menu(bmb, tr))
        helpb = QToolButton()
        helpb.setText(tr("Help"))
        helpb.clicked.connect(self.show_help)
        repb = QToolButton()
        repb.setText("PDF")
        repb.setToolTip(tr("Report") + " — " + tr("Export a PDF lab report of the current results"))
        repb.clicked.connect(self.export_report)
        top.addWidget(title)
        top.addStretch(1)
        for w in (self.mode, self.lang, bmb, helpb, repb):
            top.addWidget(w)
        root.addLayout(top)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#555;font-size:11px")
        root.addWidget(self.status)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("_tabs")
        self.tabs.setDocumentMode(True)
        self.tabs.setUsesScrollButtons(True)      # macOS default is False → a long tab bar widens the dock
        self.tabs.setElideMode(E(Qt, "TextElideMode.ElideRight"))
        root.addWidget(self.tabs, 1)
        self.sec = {}
        P = self.p_data = Page(self.tabs, tr("1 Data"), tr("Area of interest, imagery download, more datasets, setup"))
        self.build_download(P)
        self.build_setup(P)
        P = self.p_enh = Page(self.tabs, tr("2 Enhance"), tr("Band combination, indices, filters, PCA"))
        self.build_composite(P)
        self.build_indices(P)
        self.build_filters(P)
        P = self.p_cls = Page(self.tabs, tr("3 Classify"), tr("Unsupervised, supervised, accuracy, clean-up"))
        self.build_classes(P)
        self.build_unsup(P)
        self.build_sup(P)
        self.build_accuracy(P)
        self.build_vector(P)
        self.build_layout(P)
        P = self.p_chg = Page(self.tabs, tr("4 Change"))
        self.build_change(P)
        P = self.p_lee = Page(self.tabs, tr("5 LEE"), "LEE · " + tr("Local Earth Engine"))
        self.build_script(P)
        self.script_page = P.scroll
        for p in (self.p_data, self.p_enh, self.p_cls, self.p_chg, self.p_lee):
            for s in p.sections:
                self.sec[s.key] = s
            p.lay.addStretch(1)
        for k in ("aoi", "composite", "unsup", "change"):   # first step of each page starts open
            self.sec[k].open()
        self.compact()
        self.mode.currentIndexChanged.connect(self.on_mode)
        self.apply_mode()
        self.refresh_status()

    def basic(self):
        return self.mode.currentData() != "advanced"

    def on_mode(self):
        QgsSettings().setValue("rs_lab/mode", self.mode.currentData())
        self.apply_mode()
        self.msg(tr("Basic mode: only the main steps are shown.") if self.basic()
                 else tr("Advanced mode: every tool is shown."), "ok")

    def apply_mode(self):
        """Hide the advanced tools in Basic mode (nothing is removed: switch to Advanced to get them back)."""
        adv = not self.basic()

        def form_row(form, field, *widgets):
            lab = form.labelForField(field)
            for w in ((lab,) if lab is not None else ()) + widgets:
                w.setVisible(adv)
        for k in ("filter", "pca", "vector"):
            self.sec[k].setVisible(adv)
        i = self.tabs.indexOf(self.p_lee.scroll)
        if hasattr(self.tabs, "setTabVisible"):
            if not adv and self.tabs.currentIndex() == i:
                self.tabs.setCurrentIndex(0)
            self.tabs.setTabVisible(i, adv)
        self.ds_script_btn.setVisible(adv)
        # unsupervised: K-means with k only
        if not adv and self.u_method.currentData() != "kmeans":
            self.u_method.setCurrentIndex(self.u_method.findData("kmeans"))
        form_row(self.u_form, self.u_method, self.u_method)
        form_row(self.u_form, self.u_iso_row, self.u_kmin, self.u_kmax)
        form_row(self.u_form, self.u_it, self.u_it)
        form_row(self.u_form, self.u_sample, self.u_sample)
        form_row(self.u_form, self.u_maj, self.u_maj)
        # supervised training: magic wand + drawing; WorldCover points and signatures are advanced
        self.wc_toggle.setVisible(adv)
        if not adv:
            self.wc_toggle.setChecked(False)
            self.jm_table.setVisible(False)
        self.sig_box.setVisible(adv)
        # supervised classify: one good algorithm, no extra parameters
        if not adv:
            k = "rf" if deps.has_module("sklearn") else "maxlik"
            if self.clf.currentData() != k:
                self.clf.setCurrentIndex(self.clf.findData(k))
        form_row(self.clf_form, self.clf, self.clf)
        form_row(self.clf_form, self.clf_param, self.clf_param_lab, self.clf_param)
        form_row(self.clf_form, self.s_maj, self.s_maj)
        if not adv:
            self.s_algo_note.setText("<small>%s: <b>%s</b></small>" % (tr("Algorithm"), self.clf.currentText()))
        self.s_algo_note.setVisible(not adv)

    def compact(self):
        """Let every widget shrink so the dock can be narrow: combo boxes do not size to their longest
        item, form labels go above their field when there is no room, long labels wrap."""
        policy = E(QComboBox, "SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon")
        for cb in self.findChildren(QComboBox):
            if cb is self.lang or cb is self.mode:
                continue
            cb.setSizeAdjustPolicy(policy)
            cb.setMinimumContentsLength(8)
            cb.setSizePolicy(E(QSizePolicy, "Policy.Expanding"), cb.sizePolicy().verticalPolicy())
            if not cb.toolTip():
                cb.currentIndexChanged.connect(lambda _=0, c=cb: c.setToolTip(c.currentText()))
                cb.setToolTip(cb.currentText())
        wrap = E(QFormLayout, "RowWrapPolicy.WrapLongRows")
        grow = E(QFormLayout, "FieldGrowthPolicy.AllNonFixedFieldsGrow")
        for f in self.findChildren(QFormLayout):
            f.setRowWrapPolicy(wrap)
            f.setFieldGrowthPolicy(grow)
            f.setVerticalSpacing(4)
        for lab in self.findChildren(QLabel):
            if not lab.wordWrap() and len(lab.text()) > 34:
                lab.setWordWrap(True)

    def go(self, key):
        """Show the section `key` (switch tab, open it)."""
        s = self.sec.get(key)
        if s is None:
            return
        for p in (self.p_data, self.p_enh, self.p_cls, self.p_chg, self.p_lee):
            if s in p.sections:
                self.tabs.setCurrentWidget(p.scroll)
                break
        s.open()

    # ------------------------------------------------------------ background tasks that survive a panel rebuild
    def _task(self, title, fn, args=(), kwargs=None, on_done=None):
        """tasks.run() owned by this panel. If the panel is rebuilt (language switch, new project) while
        the task runs, this panel is only hidden (retired) — its callbacks still find their widgets; the
        results are shown in the new panel, and this one is deleted when its last task ends."""
        self._busy = getattr(self, "_busy", 0) + 1

        def done(ok, res, err):
            try:
                if on_done:
                    on_done(ok, res, err)
            except RuntimeError as e:                    # a widget was deleted meanwhile — keep going
                from qgis.core import QgsMessageLog
                QgsMessageLog.logMessage("Panel callback skipped: %s" % e, "LEE RS Lab")
            finally:
                self._busy -= 1
                if getattr(self, "_retired", False):
                    live = self.plugin.panel
                    if live is not None and live is not self:
                        try:
                            live.rerender()
                            live.msg(tr("%s — finished.") % title, "ok" if ok else "warn")
                        except RuntimeError:
                            LOG.debug("ignored error", exc_info=True)
                    if self._busy <= 0:
                        self.plugin.release_panel(self)
        return tasks.run(title, fn, args, kwargs, done)

    def _bind_progress(self, task, bar_name):
        """Progress goes to the bar of the panel that is on screen now (not a deleted one)."""
        def upd(v):
            panel = self.plugin.panel or self
            bar = getattr(panel, bar_name, None)
            try:
                if bar is not None:
                    bar.setValue(int(v))
            except RuntimeError:
                LOG.debug("ignored error", exc_info=True)
        task.progressChanged.connect(upd)

    def _live(self):
        """The panel currently in the dock: results of a task go there, even if this panel was replaced."""
        P = self.plugin.panel
        try:
            if P is not None and P is not self and not getattr(P, "_retired", False):
                P.objectName()
                return P
        except RuntimeError:
            LOG.debug("ignored error", exc_info=True)
        return self

    def busy(self):
        return getattr(self, "_busy", 0) > 0

    def out_dir(self):
        d = self.outdir.filePath() or default_out_dir()
        os.makedirs(d, exist_ok=True)
        return d

    def msg(self, text, level="info"):
        self.status.setText(text)
        from qgis.core import Qgis
        lv = {"info": E(Qgis, "MessageLevel.Info"), "ok": E(Qgis, "MessageLevel.Success"), "warn": E(Qgis, "MessageLevel.Warning"), "err": E(Qgis, "MessageLevel.Critical")}[level]
        if level != "info":
            self.iface.messageBar().pushMessage("LEE RS Lab", text, lv, 8)

    def name(self, key, suffix=""):
        return tr(key) + suffix

    def tag(self, lyr, key, suffix=""):
        if lyr is not None:
            lyr.setCustomProperty("rslab_key", key)
            lyr.setCustomProperty("rslab_suffix", suffix)
        return lyr

    # ============================================================ 0 SETUP
    def build_setup(self, P):
        lay = P.section("setup", "⚙ " + tr("Setup"), "setup").lay
        self.ee_status = QLabel()
        self.ee_status.setWordWrap(True)
        lay.addWidget(self.ee_status)
        sub(lay, tr("Output folder"))
        self.outdir = QgsFileWidget()
        self.outdir.setObjectName("outdir")
        self.outdir.setStorageMode(E(QgsFileWidget, "StorageMode.GetDirectory"))
        self.outdir.setFilePath(default_out_dir())
        self.outdir.fileChanged.connect(lambda p: QgsSettings().setValue("rs_lab/out_dir", p))
        lay.addWidget(self.outdir)
        sub(lay, tr("Data sources (free, no login)"))
        lay.addWidget(QLabel("<small>%s</small>" % tr(
            "Imagery: Microsoft Planetary Computer and Earth Search (AWS). Boundaries: HDX, "
            "Open Development Cambodia, geoBoundaries. Basemaps: Esri, OSM, EOX, CARTO, Google.")))
        self.src_table = table([tr("Source"), tr("Status")], 110, hidden=True)
        lay.addWidget(self.src_table)
        self.cache_lab = QLabel()
        lay.addLayout(row(btn(tr("Test connections"), self.test_sources, primary=True),
                          btn(tr("Clear boundary cache"), self.clear_cache)))
        lay.addWidget(self.cache_lab)
        sub(lay, tr("Optional Python package"))
        self.btn_sk = btn(tr("Install scikit-learn (Random Forest, SVM)"), self.install_sklearn)
        self.btn_sk.setToolTip("%s %s" % (tr("Packages go to:"), deps.LIB_DIR))
        lay.addLayout(row(self.btn_sk, "stretch"))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(70)
        self.log.setMaximumHeight(160)
        self.log.setPlaceholderText(tr("Log"))
        lay.addWidget(self.log)

    SOURCE_TESTS = [
        ("Microsoft Planetary Computer (STAC)", "https://planetarycomputer.microsoft.com/api/stac/v1/collections/sentinel-2-l2a"),
        ("Earth Search — AWS (STAC)", "https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a"),
        ("HDX (boundaries)", "https://data.humdata.org/api/3/action/package_show?id=cod-ab-khm"),
        ("geoBoundaries (boundaries)", "https://www.geoboundaries.org/api/current/gbOpen/KHM/ADM0/"),
        ("Open Development Cambodia", "https://data.opendevelopmentcambodia.net/api/3/action/site_read"),
    ]

    def test_sources(self):
        rows = [[n, tr("testing…")] for n, _ in self.SOURCE_TESTS]
        fill(self.src_table, rows)
        tests = list(self.SOURCE_TESTS)

        def job(task):
            import time
            import urllib.request
            out = []
            for name, url in tests:
                t0 = time.time()
                try:
                    req = urllib.request.Request(web_url(url), headers={"User-Agent": "QGIS-RS-Lab/2.0"})  # noqa: S310  # nosec B310
                    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310  # nosec B310
                        r.read(2048)
                    out.append([name, "OK (%.1f s)" % (time.time() - t0)])
                except Exception as e:  # noqa: BLE001
                    out.append([name, "%s: %s" % (tr("failed"), str(e)[:80])])
            return out

        def done(ok, res, err):
            if res:
                fill(self.src_table, res)
        self._task(tr("Testing data sources"), job, on_done=done)

    def clear_cache(self):
        import shutil
        shutil.rmtree(aoimod.CACHE, ignore_errors=True)
        self.admin = self.plugin.admin_backend = None
        for cb in (self.cb_prov, self.cb_dist, self.cb_comm):
            cb.clear()
        self.refresh_status()
        self.msg(tr("Boundary cache cleared."), "ok")

    def refresh_status(self):
        def size(d):
            tot = 0
            for root, _, files in os.walk(d):
                for f in files:
                    try:
                        tot += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        LOG.debug("ignored error", exc_info=True)
            return tot / 1e6
        sk = deps.has_module("sklearn")
        self.ee_status.setText("%s · scikit-learn: <b>%s</b>" % (
            tr("No account or login needed"), tr("yes") if sk else tr("no")))
        self.btn_sk.setText(("✓ " + tr("scikit-learn is installed (Random Forest, SVM, kNN ready)")) if sk else
                            tr("Install scikit-learn (Random Forest, SVM)"))
        self.btn_sk.setEnabled(not sk)
        self.cache_lab.setText("<small>%s: %.0f MB</small>" % (tr("Boundary cache"), size(aoimod.CACHE)))
        self.status.setText("● " + tr("Ready — data from free open catalogues"))

    def _pip(self, pkgs):
        self.log.appendPlainText("pip install %s → %s" % (" ".join(pkgs), deps.LIB_DIR))
        os.makedirs(deps.LIB_DIR, exist_ok=True)

        def job(task):
            code, out = deps.run_pip(pkgs, True)
            return code, "%s\n%s" % (" ".join(deps.pip_command(pkgs, True)), out)

        def done(ok, res, err):
            if res:
                code, out = res
                self.log.appendPlainText(out[-4000:])
                ok = code == 0
            deps.add_lib_path()
            if ok:
                self.msg(tr("Installation finished. Restart QGIS if the module is not detected."), "ok")
            else:
                self.msg(tr("Installation failed — see the log.") + " " + (err or ""), "err")
            self.refresh_status()
        self._task(tr("Installing %s") % ", ".join(pkgs), job, on_done=done)
        self.msg(tr("Installing… this can take a few minutes."))

    def install_sklearn(self):
        self._pip(["scikit-learn"])

    # ============================================================ 1 DOWNLOAD
    def build_download(self, P):
        gl = P.section("aoi", tr("Area of interest (AOI)"), "download").lay
        self.aoi_src = QComboBox()
        self.aoi_src.setObjectName("aoi_src")
        for k, t in (("admin", tr("Administrative unit (country / province / district / commune)")),
                     ("canvas", tr("Current map extent")), ("draw", tr("Draw a rectangle on the map")),
                     ("layer", tr("Polygon layer (selected features, or all)"))):
            self.aoi_src.addItem(t, k)
        gl.addWidget(self.aoi_src)
        self.aoi_layer = QgsMapLayerComboBox()
        self.aoi_layer.setFilters(layer_filter("polygon"))
        gl.addWidget(self.aoi_layer)
        self.aoi_sel = QCheckBox(tr("Selected features only"))
        self.aoi_sel.setObjectName("aoi_sel")
        self.aoi_sel.setToolTip(tr("Use only the features selected on the map (Select Features tool or attribute "
                                   "table); untick to use the whole layer."))
        gl.addWidget(self.aoi_sel)
        self._aoi_sel_lyr = None
        self.aoi_layer.layerChanged.connect(self._watch_aoi_selection)
        self.admin_box = QWidget()
        al = QFormLayout(self.admin_box)
        al.setContentsMargins(0, 0, 0, 0)
        self.cb_country = QComboBox()
        self.cb_country.setObjectName("cb_country")
        self.cb_country.setMinimumContentsLength(18)
        km_ui = language() == "km"
        for c in aoimod.countries():
            self.cb_country.addItem("%s (%s)" % (c["km"], c["name"]) if km_ui and c.get("km") else c["name"],
                                    [c["iso3"], c["name"]])
        want = QgsSettings().value("rs_lab/country", "KHM", type=str) or "KHM"
        for i in range(self.cb_country.count()):
            if self.cb_country.itemData(i)[0] == want:
                self.cb_country.setCurrentIndex(i)
                break
        al.addRow(tr("Country"), self.cb_country)
        self.cb_prov, self.cb_dist, self.cb_comm = QComboBox(), QComboBox(), QComboBox()
        for c, n in ((self.cb_prov, "cb_prov"), (self.cb_dist, "cb_dist"), (self.cb_comm, "cb_comm")):
            c.setObjectName(n)
            c.setMinimumContentsLength(18)
        al.addRow(tr("Province"), self.cb_prov)
        al.addRow(tr("District"), self.cb_dist)
        al.addRow(tr("Commune"), self.cb_comm)
        self.admin_srcsel = QComboBox()
        self.admin_srcsel.setObjectName("admin_srcsel")
        self.admin_srcsel.addItem(tr("Auto (best source for the country)"), "auto")
        for src in aoimod.sources():
            self.admin_srcsel.addItem(src["name"], src.get("id"))
        al.addRow(tr("Source"), self.admin_srcsel)
        self.btn_admin = btn(tr("Load boundaries"), lambda: self.load_admin())
        al.addRow(row(self.btn_admin, btn(tr("From file…"), self.pick_admin_file)))
        self.admin_lab = QLabel()
        self.admin_lab.setWordWrap(True)
        self.admin_lab.setStyleSheet("color:#567")
        al.addRow(self.admin_lab)
        gl.addWidget(self.admin_box)
        self.cb_country.currentIndexChanged.connect(self.on_country)
        self.cb_prov.currentIndexChanged.connect(self.on_prov)
        self.cb_dist.currentIndexChanged.connect(self.on_dist)
        gl.addLayout(row(btn(tr("Use this AOI"), self.set_aoi, primary=True), btn(tr("Zoom"), self.zoom_aoi),
                         btn(tr("Add AOI to map"), self.add_aoi_layer)))
        self.aoi_keep = QCheckBox(tr("Keep the AOI as a layer (saved with the project)"))
        self.aoi_keep.setObjectName("aoi_keep")
        self.aoi_keep.setChecked(QgsSettings().value("rs_lab/aoi_layer", True, type=bool))
        self.aoi_keep.toggled.connect(lambda v: QgsSettings().setValue("rs_lab/aoi_layer", bool(v)))
        gl.addWidget(self.aoi_keep)
        self.aoi_lab = QLabel(tr("No AOI yet."))
        self.aoi_lab.setWordWrap(True)
        gl.addWidget(self.aoi_lab)
        self.auto_crs = QCheckBox(tr("Set the project CRS to the AOI's UTM zone"))
        self.auto_crs.setObjectName("auto_crs")
        self.auto_crs.setChecked(QgsSettings().value("rs_lab/auto_crs", True, type=bool))
        self.auto_crs.toggled.connect(lambda v: QgsSettings().setValue("rs_lab/auto_crs", v))
        gl.addWidget(self.auto_crs)
        self.aoi_src.currentIndexChanged.connect(self.on_aoi_src)
        self.on_aoi_src()

        gl = P.section("imagery", tr("Imagery — search scenes")).lay
        sf = QFormLayout()
        self.src = QComboBox()
        self.src.setObjectName("src")
        self.src.addItem(tr("Microsoft Planetary Computer (S2, Landsat, S1; free, no login)"), "planetary_computer")
        self.src.addItem(tr("Earth Search — AWS (Sentinel-2, free, no login)"), "earth_search")
        self.src.addItem(tr("Local files — band set from EarthExplorer / Copernicus Browser"), "local")
        sf.addRow(tr("Source"), self.src)
        gl.addLayout(sf)
        self.src_note = QLabel()
        self.src_note.setWordWrap(True)
        self.src_note.setStyleSheet("color:#356;font-size:11px")
        gl.addWidget(self.src_note)
        # ---- remote (GEE / STAC) settings
        self.remote_box = QWidget()
        f = QFormLayout(self.remote_box)
        f.setContentsMargins(0, 0, 0, 0)
        self.sensor = QComboBox()
        self.sensor.setObjectName("sensor")
        f.addRow(tr("Sensor"), self.sensor)
        today = QDate.currentDate()
        y = today.year() if today.month() >= 4 else today.year() - 1
        self.d0, self.d1 = QDateEdit(QDate(y - 1, 11, 1)), QDateEdit(QDate(y, 3, 31))
        for d, n in ((self.d0, "d0"), (self.d1, "d1")):
            d.setCalendarPopup(True)
            d.setDisplayFormat("yyyy-MM-dd")
            d.setObjectName(n)
        f.addRow(tr("Start date"), self.d0)
        f.addRow(tr("End date"), self.d1)
        self.cloud = QSpinBox()
        self.cloud.setObjectName("cloud")
        self.cloud.setRange(0, 100)
        self.cloud.setValue(30)
        self.cloud.setSuffix(" %")
        f.addRow(tr("Max scene cloud cover"), self.cloud)
        self.s1pass = QComboBox()
        self.s1pass.setObjectName("s1pass")
        for k in ("BOTH", "ASCENDING", "DESCENDING"):
            self.s1pass.addItem(k, k)
        f.addRow(tr("Sentinel-1 orbit pass"), self.s1pass)
        self.max_scenes = QSpinBox()
        self.max_scenes.setObjectName("max_scenes")
        self.max_scenes.setRange(1, 60)
        self.max_scenes.setValue(10)
        self.max_scenes_lab = QLabel(tr("Max scenes in composite (least cloudy first)"))
        f.addRow(self.max_scenes_lab, self.max_scenes)
        self.par = QSpinBox()
        self.par.setObjectName("par")
        self.par.setRange(1, 32)
        self.par.setValue(8)
        self.par.setToolTip(tr("More connections = faster on a good line; use 2–4 on a slow or shared connection."))
        self.par_lab = QLabel(tr("Parallel connections"))
        f.addRow(self.par_lab, self.par)
        f.addRow(row(btn(tr("Search scenes"), self.search, primary=True), "stretch"))
        self.scenes = table([tr("Date"), tr("Cloud %"), tr("Tile / path-row"), tr("Scene ID")], 120, hidden=True)
        self.scenes.setSelectionMode(E(QAbstractItemView, "SelectionMode.ExtendedSelection"))
        f.addRow(self.scenes)
        gl.addWidget(self.remote_box)
        # ---- local band files
        self.local_box = QWidget()
        ll = QVBoxLayout(self.local_box)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(QLabel(tr("Add the band files (GeoTIFF / JP2). Bands are recognised from the file names "
                               "(…_SR_B4.TIF, …_B04_10m.jp2) and put in band order.")))
        ll.addLayout(row(btn(tr("Add files…"), self.local_add_files), btn(tr("Add folder…"), self.local_add_folder),
                         btn(tr("Clear"), self.local_clear)))
        self.local_table = table([tr("Use"), tr("Band"), tr("Role"), tr("Pixel size"), tr("File")], 120, hidden=True)
        ll.addWidget(self.local_table)
        gl.addWidget(self.local_box)

        lay = P.section("product", tr("Composite & download")).lay
        f = QFormLayout()
        lay.addLayout(f)
        self.prod_box = QWidget()
        pf = QFormLayout(self.prod_box)
        pf.setContentsMargins(0, 0, 0, 0)
        self.method = QComboBox()
        self.method.setObjectName("method")
        for k, t in catalog.COMPOSITE_METHODS:
            self.method.addItem(tr(t), k)
        pf.addRow(tr("Composite"), self.method)
        self.product = QComboBox()
        self.product.setObjectName("product")
        self.product.addItem(tr("Raw DN (integers as stored, smaller files)"), "raw")
        self.product.addItem(tr("Scaled reflectance 0–1 (float)"), "scaled")
        pf.addRow(tr("Values"), self.product)
        self.mask = QCheckBox(tr("Mask clouds and shadows (SCL / QA_PIXEL)"))
        self.mask.setObjectName("mask")
        self.mask.setChecked(True)
        pf.addRow(self.mask)
        self.bands = checklist(110)
        pf.addRow(tr("Bands"), self.bands)
        pf.addRow(row(btn(tr("All"), lambda: self.set_all(self.bands, True)),
                      btn(tr("None"), lambda: self.set_all(self.bands, False)),
                      btn(tr("Visible + NIR + SWIR"), self.vnir_swir)))
        f.addRow(self.prod_box)
        self.scale = QSpinBox()
        self.scale.setObjectName("scale")
        self.scale.setRange(0, 1000)
        self.scale.setSuffix(" m")
        self.scale.setSpecialValueText(tr("finest band"))
        f.addRow(tr("Pixel size"), self.scale)
        self.crs = QComboBox()
        self.crs.setObjectName("crs")
        self.crs.addItem(tr("Auto UTM zone"), 0)
        self.crs.addItem("EPSG:32648 — WGS 84 / UTM 48N", 32648)
        self.crs.addItem("EPSG:32647 — WGS 84 / UTM 47N", 32647)
        f.addRow(tr("CRS"), self.crs)
        self.clip = QCheckBox(tr("Clip to AOI shape"))
        self.clip.setObjectName("clip")
        self.clip.setChecked(True)
        f.addRow(self.clip)
        self.fname = QLineEdit()
        self.fname.setObjectName("fname")
        self.fname.setPlaceholderText(tr("auto"))
        f.addRow(tr("File name"), self.fname)
        self.dl_prog = QProgressBar()
        self.dl_prog.setValue(0)
        self.btn_preview = btn(tr("Preview on map"), self.preview)
        self.btn_download = btn(tr("Download"), self.download, primary=True)
        lay.addLayout(row(self.btn_preview, self.btn_download))
        lay.addWidget(self.dl_prog)
        lay = P.section("datasets", tr("More datasets (DEM, land cover, water…)")).lay
        lay.addWidget(QLabel("<small>%s</small>" % tr("More datasets for the AOI (free, no login)")))
        mf = QFormLayout()
        lay.addLayout(mf)
        self.ds = QComboBox()
        self.ds.setObjectName("ds")
        for k, t in self.DATASET_CHOICES:
            self.ds.addItem(tr(t), k)
        mf.addRow(tr("Dataset"), self.ds)
        self.ds_year = QSpinBox()
        self.ds_year.setObjectName("ds_year")
        self.ds_year.setRange(2000, 2030)
        self.ds_year.setValue(2023)
        mf.addRow(tr("Year (land cover)"), self.ds_year)
        self.ds_script_btn = btn(tr("Open as script"), lambda: self.add_dataset(as_script=True))
        mf.addRow(row(btn(tr("Add to map"), self.add_dataset, primary=True), self.ds_script_btn))
        self.local_items = []
        self.stac_scenes = None
        self.sensor.currentIndexChanged.connect(self.on_sensor)
        self.src.setCurrentIndex(self.src.findData("planetary_computer"))   # default: free, no login, all sensors
        self.src.currentIndexChanged.connect(self.on_source)
        self.on_source()

    def set_all(self, lw, on):
        for i in range(lw.count()):
            lw.item(i).setCheckState(CHECKED if on else UNCHECKED)

    def vnir_swir(self):
        want = {"blue", "green", "red", "nir", "swir1", "swir2", "rededge1", "rededge2", "rededge3", "nir2",
                "vv", "vh"}
        for i in range(self.bands.count()):
            it = self.bands.item(i)
            it.setCheckState(CHECKED if it.data(USER_ROLE)[1] in want else UNCHECKED)

    def on_sensor(self):
        k = self.sensor.currentData()
        if k is None:
            return
        s = catalog.SENSORS[k]
        self.bands.clear()
        avail = None
        if self.source() != "local":
            from . import stac_engine as se
            avail = set(se.STAC[self.source()][k]["assets"])
        for b, role, wl, res in s["bands"]:
            if avail is not None and b not in avail:
                continue
            add_check(self.bands, "%s — %s (%s, %d m)" % (b, role, wl, res), (b, role, wl),
                      on=role in ("blue", "green", "red", "nir", "swir1", "swir2", "vv", "vh"))
        self.scale.setValue(s["res"])
        self.s1pass.setEnabled(k == "S1_GRD")
        self.cloud.setEnabled(k != "S1_GRD")
        self.mask.setEnabled(k != "S1_GRD")
        self.product.setEnabled(not s.get("float_native", False) and not s.get("dn_only", False))
        if s.get("dn_only"):
            self.product.setCurrentIndex(max(0, self.product.findData("raw")))
        # sensors that ended long ago (Landsat MSS): move the dates into their lifetime
        d0, d1 = self.d0.date().toString("yyyy-MM-dd"), self.d1.date().toString("yyyy-MM-dd")
        if (s.get("end") and d0 > s["end"]) or d1 < s.get("start", "0000"):
            from qgis.PyQt.QtCore import QDate
            y = QDate.currentDate().year()
            a, b = s.get("suggest") or ("%d-11-01" % (y - 1), "%d-03-31" % y)
            self.d0.setDate(QDate.fromString(a, "yyyy-MM-dd"))
            self.d1.setDate(QDate.fromString(b, "yyyy-MM-dd"))
            self.msg(tr("%s covers %s to %s — dates moved into that period.") % (
                s["label"].split(" — ")[0], s.get("start"), s.get("end") or tr("today")), "info")
        self.scenes.setRowCount(0)
        self.stac_scenes = None

    def on_aoi_src(self):
        k = self.aoi_src.currentData()
        self.aoi_layer.setVisible(k == "layer")
        self.aoi_sel.setVisible(k == "layer")
        if k == "layer":
            self._watch_aoi_selection(self.aoi_layer.currentLayer())
        self.admin_box.setVisible(k == "admin")
        if k == "draw":
            if self.rect_tool is None:
                self.rect_tool = aoimod.RectangleTool(self.canvas)
                self.rect_tool.drawn.connect(self.on_drawn)
            self.canvas.setMapTool(self.rect_tool)
            self.msg(tr("Drag a rectangle on the map."))
        if k == "admin":
            from qgis.PyQt.QtCore import QTimer
            QTimer.singleShot(200, self.auto_load_admin)

    def on_drawn(self, rect):
        g = QgsGeometry.fromRect(rect)
        self._set_aoi_geom(g, self.canvas.mapSettings().destinationCrs(), tr("Drawn rectangle"))

    def _set_aoi_geom(self, g, crs, label, keep_admin=False, add_layer=True):
        if not keep_admin:
            self.session.pop("aoi_admin", None)
        g = QgsGeometry(g)
        if crs.authid() != "EPSG:4326":
            g.transform(QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance()))
        self.aoi_geom = g
        self.session["aoi_geom"] = g
        self.session["aoi_label"] = label
        from qgis.core import QgsDistanceArea
        da = QgsDistanceArea()
        da.setSourceCrs(QgsCoordinateReferenceSystem("EPSG:4326"), QgsProject.instance().transformContext())
        da.setEllipsoid("WGS84")
        km2 = da.measureArea(g) / 1e6
        self.session["aoi_km2"] = km2
        self.aoi_lab.setText("<b>%s</b> — %.1f km²" % (label, km2))
        self.apply_aoi_crs()
        self.plugin.show_aoi(g)
        self._remember_aoi()
        if add_layer and self.aoi_keep.isChecked():
            self.add_aoi_layer(quiet=True)

    # --- the AOI is kept in the project (and as a layer), so it survives a plugin update or reopening
    def _remember_aoi(self):
        import json
        proj = QgsProject.instance()
        proj.writeEntry("rs_lab", "aoi_wkt", self.aoi_geom.asWkt(7))
        proj.writeEntry("rs_lab", "aoi_label", self.session.get("aoi_label", ""))
        proj.writeEntry("rs_lab", "aoi_admin", json.dumps(self.session.get("aoi_admin") or {}, ensure_ascii=False))

    def restore_aoi(self):
        """Take the AOI back from the project (entry or the AOI layer) when the panel starts or a project opens."""
        import json
        if self.aoi_geom is not None:
            return
        proj = QgsProject.instance()
        wkt = proj.readEntry("rs_lab", "aoi_wkt", "")[0]
        label = proj.readEntry("rs_lab", "aoi_label", "")[0]
        g = QgsGeometry.fromWkt(wkt) if wkt else None
        if g is None or g.isEmpty():
            g = None
            for lyr in proj.mapLayers().values():
                is_aoi = lyr.customProperty("rslab_aoi") or lyr.customProperty("rslab_key") == "AOI"
                if is_aoi and isinstance(lyr, QgsVectorLayer) and lyr.isValid():
                    feats = list(lyr.getFeatures())
                    if feats:
                        g = QgsGeometry.unaryUnion([f.geometry() for f in feats])
                        if lyr.crs().authid() != "EPSG:4326":
                            g.transform(QgsCoordinateTransform(lyr.crs(), QgsCoordinateReferenceSystem("EPSG:4326"),
                                                               proj))
                        try:
                            label = label or str(feats[0]["name_km" if language() == "km" else "name"] or "")
                        except KeyError:
                            label = label or lyr.name()
                        break
        if g is None or g.isEmpty():
            return
        try:
            adm = json.loads(proj.readEntry("rs_lab", "aoi_admin", "{}")[0] or "{}")
        except ValueError:
            adm = {}
        if adm:
            self.session["aoi_admin"] = adm
        self._set_aoi_geom(g, QgsCoordinateReferenceSystem("EPSG:4326"), label or tr("AOI"),
                           keep_admin=True, add_layer=False)
        if adm and adm.get("codes") is not None:
            self._restore_codes = list(adm.get("codes") or [])
            iso = adm.get("iso3")
            if iso and iso != self.country()[0]:
                i = next((k for k in range(self.cb_country.count())
                          if (self.cb_country.itemData(k) or [None])[0] == iso), -1)
                if i >= 0:
                    self.cb_country.setCurrentIndex(i)
            k = self.aoi_src.findData("admin")
            if k >= 0 and self.aoi_src.currentIndex() != k:
                self.aoi_src.setCurrentIndex(k)         # loads the boundaries, then _apply_restore_codes()
            elif self.admin is not None:
                self._apply_restore_codes()
            else:
                self.auto_load_admin()
        self.msg(tr("AOI restored from the project: %s") % (label or tr("AOI")), "ok")

    def apply_aoi_crs(self):
        """Download CRS 'Auto' shows the AOI's UTM zone; optionally switch the project CRS to it."""
        from . import basemaps as bmod
        if self.aoi_geom is None:
            return
        epsg, lab = bmod.utm_for(self.aoi_geom)
        self.crs.setItemText(0, "%s — EPSG:%d (%s)" % (tr("Auto UTM zone"), epsg, lab))
        if not self.auto_crs.isChecked():
            return
        crs, txt = bmod.display_crs_for(self.aoi_geom)
        proj = QgsProject.instance()
        if proj.crs().authid() != crs.authid():
            proj.setCrs(crs)
            self.canvas.setDestinationCrs(crs)
            self.msg(tr("Project CRS set to %s") % txt)

    def set_aoi(self):
        k = self.aoi_src.currentData()
        if k == "canvas":
            self._set_aoi_geom(QgsGeometry.fromRect(self.canvas.extent()), self.canvas.mapSettings().destinationCrs(),
                               tr("Map extent"))
        elif k == "draw":
            self.on_aoi_src()
        elif k == "layer":
            lyr = self.aoi_layer.currentLayer()
            if lyr is None:
                self.msg(tr("Choose a polygon layer."), "warn")
                return
            if self.aoi_sel.isChecked():
                feats = lyr.selectedFeatures()
                if not feats:
                    self.msg(tr("No features are selected. Select them on the map (Select Features tool) or in "
                                "the attribute table, or untick 'Selected features only'."), "warn")
                    return
            else:
                feats = list(lyr.getFeatures())
            if not feats:
                self.msg(tr("The layer has no features."), "warn")
                return
            g = QgsGeometry.unaryUnion([f.geometry() for f in feats])
            if len(feats) > 1 and lyr.crs().isGeographic():            # several units: one clean outline
                from .aoi import dissolve
                g = dissolve([f.geometry() for f in feats], fill_holes=False)
            self._set_aoi_geom(g, lyr.crs(), "%s (%d)" % (lyr.name(), len(feats)))
        else:
            self.admin_aoi()

    def _watch_aoi_selection(self, lyr=None):
        """Follow the selection of the AOI layer: show how many features are selected and tick
        'Selected features only' when the user selects some."""
        old = getattr(self, "_aoi_sel_lyr", None)
        if old is not None:
            try:
                old.selectionChanged.disconnect(self._on_aoi_selection)
            except (TypeError, RuntimeError):
                LOG.debug("ignored error", exc_info=True)
        self._aoi_sel_lyr = lyr if isinstance(lyr, QgsVectorLayer) else None
        if self._aoi_sel_lyr is not None:
            self._aoi_sel_lyr.selectionChanged.connect(self._on_aoi_selection)
        self._on_aoi_selection()

    def _on_aoi_selection(self, *_):
        try:
            lyr = self._aoi_sel_lyr
            n = lyr.selectedFeatureCount() if lyr is not None else 0
            self.aoi_sel.setText(tr("Selected features only") + (" (%d)" % n if lyr is not None else ""))
            self.aoi_sel.setChecked(n > 0)
        except RuntimeError:
            self._aoi_sel_lyr = None

    def zoom_aoi(self):
        if self.aoi_geom is None:
            return
        g = QgsGeometry(self.aoi_geom)
        g.transform(QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"),
                                           self.canvas.mapSettings().destinationCrs(), QgsProject.instance()))
        self.canvas.setExtent(g.boundingBox().buffered(g.boundingBox().width() * 0.05))
        self.canvas.refresh()

    # --- admin boundaries
    def load_admin(self, file_path=None):
        self.btn_admin.setEnabled(False)
        only = self.admin_srcsel.currentData()
        iso3, cname = self.country()
        t = aoimod.AdminLoadTask(None if only == "auto" else only, file_path, iso3, cname)
        self._admin_loading = True

        def done(ok):
            self._admin_loading = False
            try:
                self.btn_admin.setEnabled(True)
            except RuntimeError:      # panel was rebuilt meanwhile (language switch)
                return
            if t.backend is not None:
                self.admin = self.plugin.admin_backend = t.backend
                self.session.setdefault("sources", [])
                if t.backend.attribution not in self.session["sources"]:
                    self.session["sources"].append(t.backend.attribution)
                self.admin_lab.setText("<small>%s<br>%s</small>" % (t.backend.name, t.backend.describe()))
                self.msg(tr("Boundaries loaded from %s") % t.backend.name, "ok")
                self.fill_prov()
                self._apply_restore_codes()
                self._load_khmer_names(t.backend)
            else:
                self.msg(tr("Could not load boundaries: %s") % "; ".join(t.errors)[:600], "err")
        t.taskCompleted.connect(lambda: done(True))
        t.taskTerminated.connect(lambda: done(False))
        tasks._live.append(t)
        from qgis.core import QgsApplication
        QgsApplication.taskManager().addTask(t)
        self.msg(tr("Loading boundaries…"))

    def _load_khmer_names(self, backend):
        """The boundary files have no Khmer names: fetch them once from OpenStreetMap in the background,
        then rename the Province / District / Commune items in place (selections are kept)."""
        try:
            if not backend.needs_khmer():
                return
        except Exception:  # noqa: BLE001
            return
        t = aoimod.KhmerNamesTask(backend)

        def done(ok):
            try:
                if not ok or self.admin is not backend:
                    if t.error:
                        LOG.info(t.error)
                    return
                for lev, cb in ((1, self.cb_prov), (2, self.cb_dist), (3, self.cb_comm)):
                    if not backend.has_level(lev):
                        continue
                    km = {r["code"]: r["km"] for r in backend.records(lev)}
                    for i in range(cb.count()):
                        d = cb.itemData(i)
                        if isinstance(d, list) and km.get(d[0]):
                            d = [d[0], d[1], km[d[0]]]
                            cb.setItemData(i, d)
                            cb.setItemText(i, self._unit_text(d[1], d[2]))
                self.msg(tr("Khmer names of administrative units added from OpenStreetMap."), "ok")
            except RuntimeError:          # panel rebuilt meanwhile
                return
        t.taskCompleted.connect(lambda: done(True))
        t.taskTerminated.connect(lambda: done(False))
        tasks._live.append(t)
        from qgis.core import QgsApplication
        QgsApplication.taskManager().addTask(t)

    def country(self):
        d = self.cb_country.currentData() or ["KHM", "Cambodia"]
        return d[0], d[1]

    def on_country(self):
        iso3, _ = self.country()
        QgsSettings().setValue("rs_lab/country", iso3)
        for cb in (self.cb_prov, self.cb_dist, self.cb_comm):
            cb.clear()
        if self.admin is not None and getattr(self.admin, "iso3", None) != iso3:
            self.admin = self.plugin.admin_backend = None
            self.admin_lab.setText("")
        self.auto_load_admin()

    def auto_load_admin(self):
        """Boundaries of the chosen country load by themselves (cached after the first time)."""
        if self.aoi_src.currentData() != "admin" or getattr(self, "_admin_loading", False):
            return
        if self.admin is not None and getattr(self.admin, "iso3", "KHM") == self.country()[0]:
            if self.cb_prov.count() == 0:
                self.fill_prov()
            self._apply_restore_codes()
            return
        self.load_admin()

    def pick_admin_file(self):
        fn, _ = QFileDialog.getOpenFileName(self, tr("Boundary file (shapefile, GeoPackage, GeoJSON or zip)"), "",
                                            "Vector (*.shp *.gpkg *.geojson *.json *.zip)")
        if fn:
            self.load_admin(fn)

    def _unit_text(self, en, km):
        if language() == "km" and km:
            return "%s (%s)" % (km, en) if en and en != km else km
        return "%s  %s" % (en, km) if km else en

    def _fill(self, cb, items, whole=None):
        cb.blockSignals(True)
        cb.clear()
        if whole:
            cb.addItem(whole, aoimod.WHOLE)
        for code, en, km in items:
            cb.addItem(self._unit_text(en, km), [code, en, km])
        cb.blockSignals(False)

    @staticmethod
    def _code(cb):
        d = cb.currentData()
        return None if d is None or d == aoimod.WHOLE else d[0]

    def fill_prov(self):
        if self.admin is None:
            return
        try:
            self._fill(self.cb_prov, self.admin.units(1), tr("— whole country —"))
        except Exception as e:  # noqa: BLE001
            self.msg(str(e), "err")
            return
        self.on_prov()

    def _apply_restore_codes(self):
        """Select the saved province → district → commune in the boxes (after reopening a project);
        the AOI geometry itself is already restored, so nothing is recomputed."""
        codes = getattr(self, "_restore_codes", None)
        if not codes or self.admin is None:
            self._restore_codes = None
            return
        self._restore_codes = None
        if self.cb_prov.count() == 0:
            self.fill_prov()
        for cb, code, nxt in ((self.cb_prov, codes[0] if len(codes) > 0 else None, self.on_prov),
                              (self.cb_dist, codes[1] if len(codes) > 1 else None, self.on_dist),
                              (self.cb_comm, codes[2] if len(codes) > 2 else None, None)):
            if code is None:
                break
            i = next((k for k in range(cb.count()) if isinstance(cb.itemData(k), list)
                      and str(cb.itemData(k)[0]) == str(code)), -1)
            if i < 0:
                break
            cb.blockSignals(True)
            cb.setCurrentIndex(i)
            cb.blockSignals(False)
            if nxt:
                nxt()

    def on_prov(self):
        p = self._code(self.cb_prov)
        if self.admin is None or p is None:
            return
        try:
            items = self.admin.units(2, p) if self.admin.has_level(2) else []
        except Exception:  # noqa: BLE001
            items = []
        self._fill(self.cb_dist, items, tr("— whole province —"))
        self.on_dist()

    def on_dist(self):
        if self.admin is None:
            return
        d = self._code(self.cb_dist)
        items = []
        if d is not None and self.admin.has_level(3):
            try:
                items = self.admin.units(3, d)
            except Exception:  # noqa: BLE001
                items = []
        self._fill(self.cb_comm, items, tr("— whole district —"))

    def admin_aoi(self):
        if self.admin is None:
            self.msg(tr("Load the boundaries first."), "warn")
            return
        chain = [cb.currentData() for cb in (self.cb_prov, self.cb_dist, self.cb_comm)]
        chain = [d for d in chain if d is not None and d != aoimod.WHOLE]
        level = len(chain)
        code = chain[-1][0] if chain else None
        try:
            g = self.admin.geometry(level, code)
        except Exception as e:  # noqa: BLE001
            self.msg(str(e), "err")
            return
        if g is None or g.isEmpty():
            self.msg(tr("Boundary not found."), "warn")
            return
        iso3, cname = self.country()
        ckm = next((c.get("km", "") for c in aoimod.countries() if c["iso3"] == iso3), "")
        en = ", ".join([d[1] for d in reversed(chain)] + ([] if chain else [cname]))
        km = ", ".join([d[2] for d in reversed(chain) if d[2]] + ([] if chain or not ckm else [ckm]))
        units, ptype, pen = [], "", ""
        for lev, d in enumerate(chain, 1):
            try:
                kt = self.admin.km_type(lev, d[0], d[1], pen, ptype)
            except Exception:  # noqa: BLE001
                kt = aoimod.guess_km_type(lev, d[0], d[1], pen, ptype)
            units.append(dict(level=lev, code=d[0], en=d[1], km=d[2], kmt=kt))
            ptype, pen = kt, d[1]
        self.session["aoi_admin"] = dict(level=level, en=en, km=km, codes=[d[0] for d in chain], units=units,
                                         iso3=iso3, country=cname, country_km=ckm)
        lab = km if (language() == "km" and km) else en
        self._set_aoi_geom(g, QgsCoordinateReferenceSystem("EPSG:4326"), lab, keep_admin=True)
        self.zoom_aoi()

    def add_aoi_layer(self, quiet=False):
        """The AOI as a GeoPackage layer in the Layers panel (replaces the previous AOI layer)."""
        if self.aoi_geom is None:
            if not quiet:
                self.msg(tr("Set an AOI first."), "warn")
            return
        from osgeo import ogr, osr
        proj = QgsProject.instance()
        for lyr in list(proj.mapLayers().values()):
            if lyr.customProperty("rslab_aoi") or lyr.customProperty("rslab_key") == "AOI":
                proj.removeMapLayer(lyr.id())
        adm = self.session.get("aoi_admin") or {}
        label = adm.get("en") or self.session.get("aoi_label", "") or "AOI"
        slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_")[:40] or "aoi"
        os.makedirs(self.out_dir(), exist_ok=True)
        path = os.path.join(self.out_dir(), "aoi_%s.gpkg" % slug)
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                import time
                path = os.path.join(self.out_dir(), "aoi_%s_%s.gpkg" % (slug, time.strftime("%H%M%S")))
        ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(4326)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ol = ds.CreateLayer("aoi", srs, ogr.wkbMultiPolygon)
        for fld in ("name", "name_km"):
            ol.CreateField(ogr.FieldDefn(fld, ogr.OFTString))
        ol.CreateField(ogr.FieldDefn("area_km2", ogr.OFTReal))
        f = ogr.Feature(ol.GetLayerDefn())
        f.SetField("name", adm.get("en") or self.session.get("aoi_label", ""))
        f.SetField("name_km", adm.get("km", ""))
        f.SetField("area_km2", float(self.session.get("aoi_km2") or 0))
        geo = ogr.CreateGeometryFromWkt(self.aoi_geom.asWkt(7))
        f.SetGeometry(ogr.ForceToMultiPolygon(geo))
        ol.CreateFeature(f)
        ds = None
        vl = QgsVectorLayer(path + "|layername=aoi", self.name("AOI") + " — " + self.session.get("aoi_label", ""), "ogr")
        if not vl.isValid():
            self.msg(tr("Could not create the AOI layer."), "warn")
            return
        sym = QgsSymbol.defaultSymbol(vl.geometryType())
        sym.setColor(QColor(0, 0, 0, 0))
        try:
            sym.symbolLayer(0).setStrokeColor(QColor("#ff5a00"))
            sym.symbolLayer(0).setStrokeWidth(0.8)
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
        from qgis.core import QgsSingleSymbolRenderer
        vl.setRenderer(QgsSingleSymbolRenderer(sym))
        vl.setCustomProperty("rslab_aoi", "1")
        proj.addMapLayer(vl)
        self.tag(vl, "AOI", " — " + self.session.get("aoi_label", ""))
        if not quiet:
            self.msg(tr("Saved %s") % path, "ok")

    # --- source switching
    SOURCE_NOTES = {
        "earth_search": "Free, no login. Sentinel-2 L2A Cloud-Optimised GeoTIFFs on AWS. Only the AOI pixels are "
                        "read; clouds masked with the SCL band; composite computed on your computer.",
        "planetary_computer": "Free, no login. Sentinel-2 L2A, Landsat 5/7/8/9 Level-2, Landsat 1–5 MSS Level-1 "
                              "(1972–2013) and Sentinel-1 RTC (terrain-corrected, dB). Clouds masked with SCL / "
                              "QA_PIXEL; composite on your computer.",
        "local": "No internet needed. Use band files you downloaded yourself (USGS EarthExplorer, Copernicus "
                 "Browser, a SAFE folder…). They are stacked into one image with band roles.",
    }

    def source(self):
        return self.src.currentData()

    def on_source(self):
        src = self.source()
        self.src_note.setText(tr(self.SOURCE_NOTES[src]))
        local = src == "local"
        self.remote_box.setVisible(not local)
        self.prod_box.setVisible(not local)
        self.local_box.setVisible(local)
        self.btn_preview.setText(tr("Quick look (coarse)"))
        self.btn_preview.setEnabled(not local)
        self.max_scenes.setVisible(src != "local")
        self.max_scenes_lab.setVisible(src != "local")
        self.par.setVisible(src != "local")
        self.par_lab.setVisible(src != "local")
        if local:
            self.scale.setValue(0)
            return
        from . import stac_engine as se
        keys = se.sensors_for(src)
        cur = self.sensor.currentData()
        self.sensor.blockSignals(True)
        self.sensor.clear()
        for k in keys:
            lab = catalog.SENSORS[k]["label"]
            if src == "planetary_computer" and k == "S1_GRD":
                lab = "Sentinel-1 SAR RTC — VV+VH, dB (terrain corrected)"
            self.sensor.addItem(lab, k)
        if cur in keys:
            self.sensor.setCurrentIndex(keys.index(cur))
        self.sensor.blockSignals(False)
        self.stac_scenes = None
        self.on_sensor()

    def _check_ready(self):
        if self.aoi_geom is None and self.source() != "local":
            self.msg(tr("Set an AOI first."), "warn")
            return False
        return True

    def _show_scenes(self, res):
        fill(self.scenes, [[r["date"], ("%.1f" % r["cloud"]) if r["cloud"] is not None else "—", r["tile"], r["id"]]
                           for r in res])
        self.msg(tr("%d scenes found.") % len(res), "ok" if res else "warn")

    def search(self):
        if not self._check_ready():
            return
        from . import stac_engine as se
        p, src, geom = self._params(), self.source(), QgsGeometry(self.aoi_geom)

        def job(task):
            return se.search(src, p["sensor"], geom, p["start"], p["end"], p["max_cloud"], p["s1_orbit"], task=task)

        def done(ok, res, err):
            if not ok:
                self.msg(tr("Search failed: %s") % err, "err")
                return
            self.stac_scenes = dict(key=(src, p["sensor"], p["start"], p["end"], p["max_cloud"], p["s1_orbit"]),
                                    scenes=res)
            self._show_scenes(res)
        self._task(tr("Searching scenes"), job, on_done=done)
        self.msg(tr("Searching…"))

    def _params(self):
        """Search/download parameters from the Imagery section (restored — were missing in 2.0.2)."""
        return dict(sensor=self.sensor.currentData(), start=self.d0.date().toString("yyyy-MM-dd"),
                    end=self.d1.date().toString("yyyy-MM-dd"), max_cloud=self.cloud.value(),
                    s1_orbit=self.s1pass.currentData() or "BOTH")

    def _selected_ids(self):
        """Scene ids of the rows selected in the scenes table (column 'Scene ID')."""
        rows = sorted({i.row() for i in self.scenes.selectedIndexes()})
        col = self.scenes.columnCount() - 1
        return [self.scenes.item(r, col).text() for r in rows if self.scenes.item(r, col)]

    def preview(self):
        if not self._check_ready():
            return
        self._download_stac(quick=True)

    def download(self):
        if not self._check_ready():
            return
        src = self.source()
        if src == "local":
            return self._download_local()
        self._download_stac()

    def _out_path(self, default):
        fn = self.fname.text().strip() or default
        return os.path.join(self.out_dir(), fn if fn.lower().endswith(".tif") else fn + ".tif")

    def _after_download(self, out, p, bands, product, epsg, source_text, name=None, tag=None):
        self.dl_prog.setValue(100)
        info = rio.RasterInfo(out)
        rgb = [info.roles.get(r, 1) for r in ("red", "green", "blue")] if "red" in info.roles else [1, 1, 1]
        if "vv" in info.roles and "red" not in info.roles:
            rgb = [info.roles.get("vv", 1), info.roles.get("vh", 1), info.roles.get("vv", 1)]
        if info.count < 3 and "red" not in info.roles:
            rgb = [1, min(2, info.count), 1]
        lyr = rio.add_rgb_layer(out, name or os.path.basename(out)[:-4], rgb, "clip", tr(GROUP))
        if tag:
            self.tag(lyr, *tag)
        if p is not None:
            s = catalog.SENSORS.get(p["sensor"], {})
            self.session["download"] = {"Sensor": s.get("label", p["sensor"]), "Collection": source_text,
                                        "Dates": "%s → %s" % (p["start"], self.d1.date().toString("yyyy-MM-dd")),
                                        "Composite": self.method.currentText(), "Values": product,
                                        "Bands": ", ".join(bands), "Pixel size": "%g m" % abs(info.gt[1]),
                                        "CRS": "EPSG:%d" % epsg if epsg else info.wkt[:40],
                                        "AOI": self.session.get("aoi_label", ""), "File": out}
        else:
            self.session["download"] = {"Collection": source_text, "Bands": ", ".join(info.descs),
                                        "Pixel size": "%g m" % abs(info.gt[1]), "File": out}
        self.session.setdefault("sources", [])
        if source_text not in self.session["sources"]:
            self.session["sources"].append(source_text)
        if lyr and not tag:
            for cb in (self.c_raster, self.i_raster, self.f_raster, self.u_raster, self.s_raster):
                cb.setLayer(lyr)
        self.msg(tr("Saved %s") % out, "ok")

    # --- STAC (Earth Search / Planetary Computer)
    def _download_stac(self, quick=False):
        from . import basemaps as bmod
        from . import stac_engine as se
        src, p = self.source(), self._params()
        s = catalog.SENSORS[p["sensor"]]
        chosen = checked_data(self.bands)
        if quick:
            roles = {r: (b, r, w) for b, r, w, _ in s["bands"]}
            chosen = [roles[r] for r in (("vv", "vh") if p["sensor"] == "S1_GRD" else ("red", "green", "blue"))]
        if not chosen:
            self.msg(tr("Choose at least one band."), "warn")
            return
        bands = [c[0] for c in chosen]
        method = "leastcloudy" if quick and self.method.currentData() not in ("selected",) else self.method.currentData()
        ids = self._selected_ids()
        if method == "selected" and not ids:
            self.msg(tr("Select one or more scenes in the table first."), "warn")
            return
        scale = (self.scale.value() or s["res"]) * (8 if quick else 1)
        epsg = self.crs.currentData() or bmod.utm_for(self.aoi_geom)[0]
        product = "scaled" if (self.product.currentData() == "scaled" or p["sensor"] == "S1_GRD") else "raw"
        nsc = 1 if method in ("leastcloudy", "selected") else self.max_scenes.value()
        mb_tmp, mb_out = se.estimate_mb(self.aoi_geom, epsg, scale, len(bands), nsc)
        if not quick and mb_tmp > 1500:
            r = QMessageBox.question(self, tr("Large download"),
                                     tr("About %.0f MB will be downloaded. Continue?") % mb_tmp, YES | NO)
            if r != YES:
                return
        key = (src, p["sensor"], p["start"], p["end"], p["max_cloud"], p["s1_orbit"])
        scenes = self.stac_scenes["scenes"] if self.stac_scenes and self.stac_scenes["key"] == key else None
        if quick:
            out = os.path.join(tempfile.mkdtemp(prefix="rslab_ql_"), "quicklook.tif")
        else:
            out = self._out_path("%s_%s_%s_%s_%s" % (p["sensor"], src.split("_")[0], p["start"].replace("-", ""),
                                                     p["end"].replace("-", ""), method))
        descs = [catalog.band_desc(b, r, w) for b, r, w in chosen]
        meta = dict(RSLAB_SENSOR=p["sensor"], RSLAB_PRODUCT=product, RSLAB_START=p["start"], RSLAB_END=p["end"],
                    RSLAB_METHOD=method, RSLAB_SCALE=s["scale"] if product == "raw" else 1.0,
                    RSLAB_OFFSET=s["offset"] if product == "raw" else 0.0,
                    RSLAB_COLLECTION="%s / %s" % (src, se.STAC[src][p["sensor"]]["coll"]),
                    RSLAB_AOI=self.session.get("aoi_label", ""))
        log = []
        geom = QgsGeometry(self.aoi_geom)
        workers = self.par.value()

        def job(task):
            return se.download(task, src, p["sensor"], geom, p["start"], p["end"], p["max_cloud"], method, bands,
                               product, out, scale, epsg, self.clip.isChecked(), self.mask.isChecked(),
                               p["s1_orbit"], self.max_scenes.value(), ids, scenes, descs, meta, log,
                               workers=workers)

        def done(ok, res, err):
            P = self._live()
            for line in log:
                P.log.appendPlainText(line)
            if not ok or not res:
                P.msg(tr("Download failed: %s") % (err or tr("cancelled")), "err")
                return
            src_text = "%s — %s" % (s["label"], se._cfg()[src]["attribution"])
            if quick:
                sfx = " %s %s" % (p["sensor"], p["start"])
                P._after_download(res["path"], None, bands, product, epsg, src_text,
                                  self.name("Quick look", sfx), ("Quick look", sfx))
            else:
                P._after_download(res["path"], p, bands, product, epsg, src_text)
                P.msg(tr("Saved %s") % res["path"] + " — " + tr("%d scenes used.") % res["n_scenes"] +
                      " (%.0f s)" % res.get("seconds", 0), "ok")
        t = self._task(tr("Downloading imagery (%s)") % self.src.currentText().split(" (")[0], job, on_done=done)
        self._bind_progress(t, "dl_prog")
        self.dl_prog.setValue(0)
        self.msg(tr("Reading scenes from the cloud… (see progress bar; details in the Setup log)"))

    # --- local band files
    def local_add_files(self):
        fns, _ = QFileDialog.getOpenFileNames(self, tr("Band files"), "", "Raster (*.tif *.TIF *.tiff *.jp2)")
        if fns:
            self._local_plan([d["path"] for d in self.local_items] + fns)

    def local_add_folder(self):
        d = QFileDialog.getExistingDirectory(self, tr("Folder with band files"))
        if d:
            from . import local_stack as ls
            self._local_plan([x["path"] for x in self.local_items] + ls.scan_folder(d))

    def local_clear(self):
        self.local_items = []
        self.local_table.setRowCount(0)

    def _local_plan(self, paths):
        from . import local_stack as ls
        self.local_items = ls.plan(paths)
        self.local_table.setRowCount(0)
        self.local_table.setVisible(bool(self.local_items))
        for d in self.local_items:
            r = self.local_table.rowCount()
            self.local_table.insertRow(r)
            use = QTableWidgetItem()
            use.setFlags(use.flags() | CHECKABLE)
            skip = d["role"] in ("cirrus", "watervapour", "tir2")
            use.setCheckState(UNCHECKED if skip else CHECKED)
            self.local_table.setItem(r, 0, use)
            for j, v in enumerate([d["band"], d["role"] or "—", "%g m" % d["pixel"], os.path.basename(d["path"])], 1):
                self.local_table.setItem(r, j, QTableWidgetItem(v))
        sens = sorted(set(d["sensor"] for d in self.local_items))
        self.msg(tr("%d band files recognised (%s).") % (len(self.local_items), ", ".join(sens)), "ok"
                 if self.local_items else "warn")

    def _download_local(self):
        from . import local_stack as ls
        items = [d for r, d in enumerate(self.local_items)
                 if self.local_table.item(r, 0) and self.local_table.item(r, 0).checkState() == CHECKED]
        if not items:
            self.msg(tr("Add band files first."), "warn")
            return
        default = os.path.splitext(os.path.basename(items[0]["path"]))[0]
        default = re.sub(r"_(SR_|ST_)?B\d+[A]?(_\d+m)?$", "", default, flags=re.I) + "_stack"
        out = self._out_path(default)
        geom = QgsGeometry(self.aoi_geom) if self.aoi_geom is not None else None
        epsg = self.crs.currentData() or None

        def job(task):
            return ls.build(task, items, out, self.scale.value() or None, geom, epsg, self.clip.isChecked())

        def done(ok, res, err):
            if not ok or not res:
                self.msg(tr("Could not build the band set: %s") % (err or tr("cancelled")), "err")
                return
            self._live()._after_download(res["path"], None, [], "raw", None, "Local files (%s)" % res["sensor"])
        t = self._task(tr("Building band set"), job, on_done=done)
        self._bind_progress(t, "dl_prog")

    # --- search / preview / download
    # ============================================================ 2 COMPOSITE & ENHANCE
    def band_combo(self, objname):
        c = QComboBox()
        c.setObjectName(objname)
        return c

    def fill_bands(self, lyr, combos, defaults=None):
        info = layer_info(lyr)
        if info is None:
            for c in combos:
                c.clear()
            return None
        for k, c in enumerate(combos):
            cur = c.currentData()
            c.blockSignals(True)
            c.clear()
            for i in range(1, info.count + 1):
                c.addItem(info.label(i), i)
            if defaults and k < len(defaults) and defaults[k]:
                c.setCurrentIndex(defaults[k] - 1)
            elif cur and cur <= info.count:
                c.setCurrentIndex(cur - 1)
            c.blockSignals(False)
        return info

    def fill_band_list(self, lyr, lw, prefer=None):
        lw.clear()
        info = layer_info(lyr)
        if info is None:
            return None
        skip = {"tir", "tir2", "cirrus", "watervapour", "coastal", "pan"}
        for i in range(1, info.count + 1):
            role = catalog.role_from_desc(info.descs[i - 1])
            add_check(lw, info.label(i), i, on=(role not in skip) if prefer is None else (i in prefer))
        return info

    def build_composite(self, P):
        lay = P.section("composite", tr("Band combination & stretch"), "composite").lay
        f = QFormLayout()
        self.c_raster = raster_combo()
        self.c_raster.setObjectName("c_raster")
        f.addRow(tr("Image"), self.c_raster)
        self.preset = QComboBox()
        self.preset.setObjectName("preset")
        f.addRow(tr("Band combination"), self.preset)
        self.preset_note = QLabel()
        self.preset_note.setWordWrap(True)
        self.preset_note.setStyleSheet("color:#356")
        f.addRow(self.preset_note)
        self.cr, self.cg, self.cbb = self.band_combo("cr"), self.band_combo("cg"), self.band_combo("cbb")
        f.addRow(tr("Red channel"), self.cr)
        f.addRow(tr("Green channel"), self.cg)
        f.addRow(tr("Blue channel"), self.cbb)
        self.stretch = QComboBox()
        self.stretch.setObjectName("stretch")
        for k, t in (("clip", tr("Percent clip")), ("minmax", tr("Min–max")), ("std", tr("Standard deviation")),
                     ("histeq", tr("Histogram equalization (saved file)"))):
            self.stretch.addItem(t, k)
        f.addRow(tr("Contrast stretch"), self.stretch)
        self.plo, self.phi, self.nstd, self.gamma = QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox()
        for w, n, lo, hi, v, st in ((self.plo, "plo", 0, 49, 2, 0.5), (self.phi, "phi", 51, 100, 98, 0.5),
                                    (self.nstd, "nstd", 0.5, 5, 2, 0.5), (self.gamma, "gamma", 0.2, 5, 1, 0.1)):
            w.setObjectName(n)
            w.setRange(lo, hi)
            w.setValue(v)
            w.setSingleStep(st)
        f.addRow(tr("Clip low / high %"), row(self.plo, self.phi))
        f.addRow(tr("Std. dev. (n) / gamma"), row(self.nstd, self.gamma))
        lay.addLayout(f)
        self.c_auto = QCheckBox(tr("Apply automatically when a setting changes"))
        self.c_auto.setObjectName("c_auto")
        self.c_auto.setChecked(QgsSettings().value("rs_lab/auto_apply", True, type=bool))
        self.c_auto.toggled.connect(lambda v: QgsSettings().setValue("rs_lab/auto_apply", bool(v)))
        lay.addWidget(self.c_auto)
        lay.addLayout(row(btn(tr("Apply to layer"), self.apply_composite, primary=True),
                          btn(tr("Save enhanced RGB"), self.save_enhanced)))
        lay.addLayout(row(btn(tr("Histogram"), self.show_hist), btn(tr("Band statistics"), self.show_stats),
                          btn(tr("Spectral profile tool"), self.toggle_profile)))
        self.c_stats = table([tr("Band"), "Min", "Max", tr("Mean"), tr("Std"), tr("Median")], 110, hidden=True)
        lay.addWidget(self.c_stats)
        self.c_raster.layerChanged.connect(self.on_c_raster)
        self.preset.currentIndexChanged.connect(self.on_preset)
        # auto-apply: any change of combination, channel or stretch restyles the layer after a short pause
        from qgis.PyQt.QtCore import QTimer
        self._c_timer = QTimer(self)
        self._c_timer.setSingleShot(True)
        self._c_timer.setInterval(350)
        self._c_timer.timeout.connect(self._auto_composite)
        self._c_loading = False
        for w in (self.preset, self.cr, self.cg, self.cbb, self.stretch):
            w.currentIndexChanged.connect(self._queue_composite)
        for w in (self.plo, self.phi, self.nstd, self.gamma):
            w.valueChanged.connect(self._queue_composite)
        self.on_c_raster(self.c_raster.currentLayer())

    def _queue_composite(self, *_):
        if self.c_auto.isChecked() and not self._c_loading:
            self._c_timer.start()

    def _auto_composite(self):
        if self.c_auto.isChecked() and self.stretch.currentData() != "histeq" and self.c_raster.currentLayer():
            self.apply_composite()

    def on_c_raster(self, lyr):
        # choosing another image only fills the boxes; it never restyles that image by itself
        self._c_loading = True
        try:
            self._on_c_raster(lyr)
        finally:
            self._c_loading = False
            if hasattr(self, "_c_timer"):
                self._c_timer.stop()

    def _on_c_raster(self, lyr):
        info = self.fill_bands(lyr, [self.cr, self.cg, self.cbb])
        self.preset.blockSignals(True)
        self.preset.clear()
        self.preset.addItem(tr("Custom"), None)
        if info:
            for name, roles, note in catalog.PRESETS:
                if all(r in info.roles or r == "ratio" for r in roles) and not (roles[2] == "ratio"):
                    self.preset.addItem(tr(name), [info.roles[r] for r in roles] + [note])
            if "vv" in info.roles and "vh" in info.roles:
                self.preset.addItem(tr("SAR (VV, VH, VV)"), [info.roles["vv"], info.roles["vh"], info.roles["vv"],
                                                             "Radar: urban bright, water dark, vegetation green-ish."])
        self.preset.blockSignals(False)
        if self.preset.count() > 1:
            self.preset.setCurrentIndex(1)
            self.on_preset()
        if info and getattr(info, "roles_guessed", False):
            self.msg(tr("Band names do not say which band is red, NIR…; roles were guessed (%s). Check or "
                        "correct them in 2 Enhance › Spectral indices › Band roles.") %
                     ", ".join("%s=%d" % (r, b) for r, b in sorted(info.roles.items(), key=lambda x: x[1])), "warn")
        elif info and not info.roles:
            self.msg(tr("No band roles found, so only Custom combinations are possible. Set the roles in "
                        "2 Enhance › Spectral indices › Band roles to get natural colour and other presets."), "warn")

    def on_preset(self):
        d = self.preset.currentData()
        if not d:
            self.preset_note.setText("")
            return
        for c, b in zip((self.cr, self.cg, self.cbb), d[:3]):
            c.setCurrentIndex(b - 1)
        self.preset_note.setText(tr(d[3]))

    def apply_composite(self):
        lyr = self.c_raster.currentLayer()
        if lyr is None:
            return
        rgb = (self.cr.currentData(), self.cg.currentData(), self.cbb.currentData())
        if None in rgb:
            return
        ren = QgsMultiBandColorRenderer(lyr.dataProvider(), *rgb)
        lyr.setRenderer(ren)
        k = self.stretch.currentData()
        if k == "histeq":
            self.save_enhanced()
            return
        origin = {"clip": E(QgsRasterMinMaxOrigin, "Limits.CumulativeCut"), "minmax": E(QgsRasterMinMaxOrigin, "Limits.MinMax"),
                  "std": E(QgsRasterMinMaxOrigin, "Limits.StdDev")}[k]
        lyr.setContrastEnhancement(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"), origin,
                                   lyr.extent(), 250000,
                                   ) if False else None
        # set limits explicitly so the clip % and n·σ from the panel are used
        ren = lyr.renderer()
        mm = ren.minMaxOrigin() if hasattr(ren, "minMaxOrigin") else None
        if mm is not None:
            mm.setLimits(origin)
            mm.setCumulativeCutLower(self.plo.value() / 100.0)
            mm.setCumulativeCutUpper(self.phi.value() / 100.0)
            mm.setStdDevFactor(self.nstd.value())
            ren.setMinMaxOrigin(mm)
        provider = lyr.dataProvider()
        for band, setter in zip(rgb, ("setRedContrastEnhancement", "setGreenContrastEnhancement",
                                      "setBlueContrastEnhancement")):
            st = provider.bandStatistics(band)
            if k == "minmax":
                lo, hi = st.minimumValue, st.maximumValue
            elif k == "std":
                lo, hi = st.mean - self.nstd.value() * st.stdDev, st.mean + self.nstd.value() * st.stdDev
            else:
                lo, hi = provider.cumulativeCut(band, self.plo.value() / 100.0, self.phi.value() / 100.0)
            ce = QgsContrastEnhancement(provider.dataType(band))
            ce.setContrastEnhancementAlgorithm(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"))
            ce.setMinimumValue(lo)
            ce.setMaximumValue(hi)
            getattr(ren, setter)(ce)
        lyr.triggerRepaint()
        self.iface.layerTreeView().refreshLayerSymbology(lyr.id())
        self.msg(tr("Composite %s applied.") % "%d-%d-%d" % rgb)

    def save_enhanced(self):
        lyr = self.c_raster.currentLayer()
        if lyr is None:
            return
        rgb = (self.cr.currentData(), self.cg.currentData(), self.cbb.currentData())
        k = self.stretch.currentData()
        out_dir = self.out_dir()

        def done(ok, res, err):
            if not ok:
                self.msg(err or tr("failed"), "err")
                return
            sfx = " %d-%d-%d %s" % (rgb + (k,))
            l2 = rio.add_rgb_layer(res["path"], self.name("Enhanced", sfx), (1, 2, 3), "minmax", tr(GROUP))
            self.tag(l2, "Enhanced", sfx)
            self.msg(tr("Saved %s") % res["path"], "ok")
        self._task(tr("Enhancing image"), procs.enhance,
                   (layer_path(lyr), rgb, k, out_dir, self.plo.value(), self.phi.value(), self.nstd.value(),
                   self.gamma.value(), "enhanced_%d%d%d_%s" % (rgb + (k,))), on_done=done)

    def show_hist(self):
        lyr = self.c_raster.currentLayer()
        if lyr is None:
            return
        bands = [self.cr.currentData(), self.cg.currentData(), self.cbb.currentData()]

        def done(ok, res, err):
            if ok:
                plots.plot_histograms(tr("Histogram"), res["hists"], self)
            else:
                self.msg(err, "err")
        self._task(tr("Computing histograms"), procs.histograms, (layer_path(lyr), bands), on_done=done)

    def show_stats(self):
        lyr = self.c_raster.currentLayer()
        if lyr is None:
            return

        def done(ok, res, err):
            if ok:
                fill(self.c_stats, res["rows"], "%.4f")
            else:
                self.msg(err, "err")
        self._task(tr("Computing statistics"), procs.stats_table, (layer_path(lyr),), on_done=done)

    def toggle_profile(self):
        if self.profile_tool is None:
            self.profile_tool = plots.SpectralProfileTool(self.canvas, lambda: self.c_raster.currentLayer())
        if self.canvas.mapTool() is self.profile_tool:
            self.canvas.unsetMapTool(self.profile_tool)
            self.profile_tool.clear()
        else:
            self.profile_tool.clear()
            self.canvas.setMapTool(self.profile_tool)
            self.msg(tr("Click pixels on the map to plot their spectra (up to 8)."))

    # ============================================================ 3 INDICES
    def build_indices(self, P):
        lay = P.section("indices", tr("Spectral indices & band math"), "indices").lay
        f = QFormLayout()
        self.i_raster = raster_combo()
        self.i_raster.setObjectName("i_raster")
        f.addRow(tr("Image"), self.i_raster)
        lay.addLayout(f)
        self.role_table = table([tr("Role"), tr("Band")], 110, editable=False)
        roles_btn = QToolButton()
        roles_btn.setText(tr("Band roles (read from band names; change if needed):"))
        roles_btn.setCheckable(True)
        roles_btn.setAutoRaise(True)
        roles_btn.setToolButtonStyle(E(Qt, "ToolButtonStyle.ToolButtonTextBesideIcon"))
        roles_btn.setArrowType(E(Qt, "ArrowType.RightArrow"))
        roles_btn.toggled.connect(lambda on: (self.role_table.setVisible(on), roles_btn.setArrowType(
            E(Qt, "ArrowType.DownArrow" if on else "ArrowType.RightArrow"))))
        self.role_table.setVisible(False)
        lay.addWidget(roles_btn)
        lay.addWidget(self.role_table)
        self.do_scale = QCheckBox(tr("Convert raw DN to reflectance first"))
        self.do_scale.setObjectName("do_scale")
        self.i_scale, self.i_off = QDoubleSpinBox(), QDoubleSpinBox()
        for w, n in ((self.i_scale, "i_scale"), (self.i_off, "i_off")):
            w.setObjectName(n)
            w.setDecimals(7)
            w.setRange(-10, 10)
        self.i_scale.setValue(1)
        lay.addWidget(self.do_scale)
        lay.addLayout(row(QLabel(tr("scale")), self.i_scale, QLabel(tr("offset")), self.i_off))
        self.idx_list = checklist(120)
        for k, (fm, desc, _) in catalog.INDICES.items():
            add_check(self.idx_list, "%s — %s" % (k, tr(desc)), k, on=k in ("NDVI", "MNDWI"), tip=fm)
        lay.addWidget(self.idx_list)
        sub(lay, tr("Band math (your own formula)"))
        gf = QFormLayout()
        self.cx_name, self.cx_expr = QLineEdit("my_index"), QLineEdit()
        self.cx_name.setObjectName("cx_name")
        self.cx_expr.setObjectName("cx_expr")
        self.cx_expr.setPlaceholderText("(nir - red) / (nir + red)    or    b8 / b4")
        gf.addRow(tr("Name"), self.cx_name)
        gf.addRow(tr("Expression"), self.cx_expr)
        gf.addRow(QLabel("<small>%s</small>" % tr("Use role names (blue, green, red, nir, swir1, swir2, rededge1…) "
                                                  "or band numbers b1, b2…; functions: sqrt, log, exp, abs, where.")))
        lay.addLayout(gf)
        self.otsu = QCheckBox(tr("Also make an Otsu threshold mask (e.g. water / land)"))
        self.otsu.setObjectName("otsu")
        lay.addWidget(self.otsu)
        lay.addLayout(row(btn(tr("Compute indices"), self.run_indices, primary=True), "stretch"))
        self.idx_res = table([tr("Index"), "Min", "Max", tr("Mean"), "P2", "P98", "Otsu"], 110, hidden=True)
        lay.addWidget(self.idx_res)
        # ---- feature stack: original bands + indices (+ other layers) as ONE image for classification
        sub(lay, tr("Feature stack for classification"))
        lay.addWidget(QLabel("<small>%s</small>" % tr(
            "Adds the ticked index layers to the image bands, in one new image — plus, if you want, texture, other "
            "dates, Sentinel-1 and terrain. Classifiers then see greenness, water, pattern and seasonal change "
            "directly. Random Forest gains most; for Maximum Likelihood keep the list short.")))
        lay.addWidget(QLabel(tr("Indices to add (index layers of this image in the Layers panel):")))
        self.fs_idx = checklist(60)
        self.fs_idx.setObjectName("fs_idx")
        self.fs_idx.setToolTip(tr("Only ticked indices are added. Removing an index layer from the Layers panel "
                                  "also removes it from this list."))
        lay.addWidget(self.fs_idx)
        self.fs_idx_note = QLabel("<small>%s</small>" % tr("No index layers yet — press 'Compute indices' above first."))
        self.fs_idx_note.setWordWrap(True)
        lay.addWidget(self.fs_idx_note)
        self.fs_tex = QCheckBox(tr("Texture (GLCM contrast, dissimilarity, homogeneity, local std.) of band"))
        self.fs_tex.setObjectName("fs_tex")
        self.fs_tex.setToolTip(tr("Separates orchards, plantations and villages from crops and bare soil by "
                                  "their pattern, not their colour."))
        self.fs_tex_band = self.band_combo("fs_tex_band")
        self.fs_tex_win = QSpinBox()
        self.fs_tex_win.setObjectName("fs_tex_win")
        self.fs_tex_win.setRange(3, 15)
        self.fs_tex_win.setSingleStep(2)
        self.fs_tex_win.setValue(5)
        self.fs_tex_win.setPrefix(tr("window") + " ")
        lay.addWidget(self.fs_tex)
        lay.addLayout(row(self.fs_tex_band, self.fs_tex_win, "stretch"))
        lay.addWidget(QLabel(tr("Other dates of the same area (their indices and ΔNDVI are added):")))
        self.fs_dates = checklist(60)
        self.fs_dates.setObjectName("fs_dates")
        self.fs_dates.setToolTip(tr("e.g. a dry-season and a wet-season image: rice, other crops and forest "
                                    "change differently through the year."))
        lay.addWidget(self.fs_dates)
        lay.addWidget(QLabel(tr("Other layers (Sentinel-1, DEM, filters…):")))
        self.fs_extra = checklist(60)
        self.fs_extra.setObjectName("fs_extra")
        self.fs_extra.setToolTip(tr("Resampled to the image grid. Sentinel-1 adds VV, VH, VH−VV and RVI; "
                                    "a DEM adds elevation and slope."))
        lay.addWidget(self.fs_extra)
        self.fs_slope = QCheckBox(tr("Add slope for DEM layers"))
        self.fs_slope.setObjectName("fs_slope")
        self.fs_slope.setChecked(True)
        lay.addWidget(self.fs_slope)
        self.fs_sum = QLabel()
        self.fs_sum.setWordWrap(True)
        lay.addWidget(self.fs_sum)
        lay.addLayout(row(btn(tr("Build feature stack"), self.run_feature_stack, primary=True),
                          btn("↻", self.fill_fs_extra, tip=tr("Refresh the layer list")), "stretch"))
        for lw in (self.fs_extra, self.fs_dates, self.fs_idx):
            lw.itemChanged.connect(self.fs_summary)
        self.fs_tex.toggled.connect(self.fs_summary)
        self.fs_tex_band.currentIndexChanged.connect(self.fs_summary)
        prj = QgsProject.instance()
        prj.layersAdded.connect(self._on_layers_added)
        prj.layersRemoved.connect(self._fs_refresh_soon)
        self.i_raster.layerChanged.connect(self.on_i_raster)
        self.on_i_raster(self.i_raster.currentLayer())

    def fill_fs_extra(self):
        """Raster layers that can be added to a feature stack (not the image itself)."""
        try:
            from qgis.core import QgsRasterLayer
            cur = self.i_raster.currentLayer()
            was_x, was_d = set(checked_data(self.fs_extra)), set(checked_data(self.fs_dates))
            seen_i = {self.fs_idx.item(i).data(USER_ROLE) for i in range(self.fs_idx.count())}
            off_i = seen_i - set(checked_data(self.fs_idx))
            for lw in (self.fs_extra, self.fs_dates, self.fs_idx):
                lw.blockSignals(True)
                lw.clear()
            self.fill_bands(cur, [self.fs_tex_band], [layer_info(cur).roles.get("nir")] if layer_info(cur) else None)
            for lyr in QgsProject.instance().mapLayers().values():
                if not isinstance(lyr, QgsRasterLayer) or lyr is cur or not layer_path(lyr):
                    continue
                idx = self._index_of_layer(lyr, cur)
                if idx is not None:              # index layer of this image → the "Indices to add" list
                    add_check(self.fs_idx, idx, lyr.id(), on=lyr.id() not in off_i,
                              tip=lyr.customProperty("rslab_expr") or catalog.INDICES.get(idx, ("",))[0])
                    continue
                if lyr.customProperty("rslab_index"):
                    continue                     # index of another image: not a feature of this one
                if lyr.customProperty("rslab_key") in ("Classification", "Sieved map", "Clusters", "Change",
                                                       "From–to change", "Labelled clusters", "Land cover", "Otsu mask"):
                    continue                     # class maps are not features
                if lyr.providerType() != "gdal":
                    continue
                inf = layer_info(lyr)
                if inf is not None and "red" in inf.roles and "nir" in inf.roles:
                    add_check(self.fs_dates, lyr.name(), lyr.id(), on=lyr.id() in was_d)
                add_check(self.fs_extra, "%s (%d)" % (lyr.name(), lyr.bandCount()), lyr.id(), on=lyr.id() in was_x)
            for lw in (self.fs_extra, self.fs_dates, self.fs_idx):
                lw.blockSignals(False)
            self.fs_idx.setVisible(self.fs_idx.count() > 0)
            self.fs_idx_note.setVisible(self.fs_idx.count() == 0)
            self.fs_summary()
        except RuntimeError:
            return

    @staticmethod
    def _index_of_layer(lyr, cur):
        """Index name if `lyr` is a spectral-index layer computed from image `cur`, else None.
        Layers made before 2.6.2 carry no tag: a one-band layer named like a catalogue index counts."""
        if cur is None:
            return None
        name = lyr.customProperty("rslab_index")
        if name:
            src = lyr.customProperty("rslab_src")
            return str(name) if (not src or src == cur.id()) else None
        if lyr.bandCount() == 1 and lyr.name() in catalog.INDICES and not lyr.customProperty("rslab_key"):
            return lyr.name()
        return None

    def _fs_indices(self):
        """(catalogue index names, custom (name, expression) or None) from the ticked index layers."""
        names, custom = [], None
        for lid in checked_data(self.fs_idx):
            x = QgsProject.instance().mapLayer(lid)
            if x is None:
                continue
            n = self._index_of_layer(x, self.i_raster.currentLayer())
            expr = x.customProperty("rslab_expr")
            if expr and custom is None:
                custom = (n or "custom", str(expr))
            elif n in catalog.INDICES and n not in names:
                names.append(n)
        return names, custom

    def _newest_added(self):
        ids, self._added_ids = getattr(self, "_added_ids", []), []
        for lid in reversed(ids):
            lyr = QgsProject.instance().mapLayer(lid)
            if lyr is not None and lyr.customProperty("rslab_key") in self.LANDUSE_KEYS:
                return lyr
        return None

    def _on_layers_added(self, layers):
        try:
            self._added_ids = getattr(self, "_added_ids", []) + [lyr.id() for lyr in layers]
        except RuntimeError:
            return
        self._fs_refresh_soon()

    def _fs_refresh_soon(self, *_):
        """Layers were added / removed in the project: refresh the feature-stack lists (once, shortly after)."""
        try:
            if not hasattr(self, "_fs_timer"):
                from qgis.PyQt.QtCore import QTimer
                self._fs_timer = QTimer(self)
                self._fs_timer.setSingleShot(True)
                self._fs_timer.setInterval(400)
                self._fs_timer.timeout.connect(self.fill_fs_extra)
                self._fs_timer.timeout.connect(lambda: self.pick_layout_layer(prefer=self._newest_added()))
            self._fs_timer.start()
        except RuntimeError:
            return

    def _fs_parts(self):
        def names(lw):
            return [lw.item(i).text().rsplit(" (", 1)[0] for i in range(lw.count())
                    if lw.item(i).checkState() == CHECKED]
        parts = []
        nm, cu = self._fs_indices()
        idx = nm + ([cu[0]] if cu else [])
        if idx:
            parts.append(tr("indices") + ": " + ", ".join(idx))
        if self.fs_tex.isChecked():
            parts.append(tr("texture") + ": " + self.fs_tex_band.currentText().split("|")[0].strip())
        if names(self.fs_dates):
            parts.append(tr("dates") + ": " + ", ".join(names(self.fs_dates)))
        if names(self.fs_extra):
            parts.append(tr("layers") + ": " + ", ".join(names(self.fs_extra)))
        return parts

    def fs_summary(self, *_):
        try:
            parts = self._fs_parts()
            self.fs_sum.setText("<small><b>%s</b> %s</small>" % (
                tr("Will add:"), " · ".join(parts) if parts else tr("nothing ticked yet")))
        except (RuntimeError, AttributeError):
            return

    def run_feature_stack(self):
        lyr = self.i_raster.currentLayer()
        if lyr is None or not layer_info(lyr):
            self.msg(tr("Choose an image."), "warn")
            return
        names, custom = self._fs_indices()        # only the ticked index layers still in the Layers panel
        sc, off = (self.i_scale.value(), self.i_off.value()) if self.do_scale.isChecked() else (1.0, 0.0)

        def picked(lw):
            out = []
            for lid in checked_data(lw):
                x = QgsProject.instance().mapLayer(lid)
                if x is not None and layer_path(x):
                    out.append((layer_path(x), re.sub(r"[|()]", "-", x.name())[:30]))
            return out
        extras, dates = picked(self.fs_extra), picked(self.fs_dates)
        texture = (self.fs_tex_band.currentData(), self.fs_tex_win.value()) if self.fs_tex.isChecked() else None
        if not names and not custom and not extras and not dates and not texture:
            self.msg(tr("Tick at least one index layer, texture, date or layer to add."), "warn")
            return
        base = re.sub(r"[^\w\-]+", "_", lyr.name())[:40] or "image"

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            info = rio.RasterInfo(res["path"])
            rgb = [info.roles.get(r, 1) for r in ("nir", "red", "green")] if "nir" in info.roles else [1, 1, 1]
            new = rio.add_rgb_layer(res["path"], self.name("Feature stack") + " — " + lyr.name(), rgb, "clip",
                                    tr(GROUP))
            if new is None:
                self.msg(tr("Could not open %s") % res["path"], "err")
                return
            self.tag(new, "Feature stack", " — " + lyr.name())
            for cb in (self.s_raster, self.u_raster):
                cb.setLayer(new)
            self.fill_band_list(new, self.s_bands)
            self.fill_band_list(new, self.u_bands)
            added = res["added"]
            t = tr("Feature stack ready: %d image bands + %d added (%s). It is selected for classification.") % (
                res["n_orig"], len(added), ", ".join(added))
            if res["skipped"]:
                t += " " + tr("Skipped (band missing): %s") % "; ".join(res["skipped"])
            if self.s_raster2.currentLayer() is not None:
                t += " " + tr("For the second date, build a stack of that image with the same options.")
            self.msg(t, "ok")
        self._task(tr("Building feature stack"), procs.stack_features,
                   (layer_path(lyr), self.roles_from_table(), names, self.out_dir(), custom, sc, off, extras,
                    "stack_" + base, texture, dates, self.fs_slope.isChecked()), on_done=done)

    def on_i_raster(self, lyr):
        self.fill_fs_extra()
        self.role_table.setRowCount(0)
        info = layer_info(lyr)
        if info is None:
            return
        for role in catalog.ALL_ROLES:
            i = self.role_table.rowCount()
            self.role_table.insertRow(i)
            self.role_table.setItem(i, 0, QTableWidgetItem(role))
            cb = QComboBox()
            cb.addItem("—", None)
            for b in range(1, info.count + 1):
                cb.addItem(info.label(b), b)
            if role in info.roles:
                cb.setCurrentIndex(info.roles[role])
            cb.currentIndexChanged.connect(self._save_roles)
            self.role_table.setCellWidget(i, 1, cb)
        prod = info.meta.get("RSLAB_PRODUCT", "")
        self.do_scale.setChecked(prod == "raw")
        self.i_scale.setValue(float(info.meta.get("RSLAB_SCALE", 1.0)))
        self.i_off.setValue(float(info.meta.get("RSLAB_OFFSET", 0.0)))

    def _save_roles(self, *_):
        """Keep the roles chosen in the table on the layer (saved in the project) and use them everywhere."""
        import json
        lyr = self.i_raster.currentLayer()
        if lyr is None:
            return
        lyr.setCustomProperty("rslab_roles", json.dumps(self.roles_from_table()))
        if self.c_raster.currentLayer() is lyr:
            self.on_c_raster(lyr)

    def roles_from_table(self):
        out = {}
        for i in range(self.role_table.rowCount()):
            cb = self.role_table.cellWidget(i, 1)
            if cb and cb.currentData():
                out[self.role_table.item(i, 0).text()] = cb.currentData()
        return out

    def run_indices(self):
        lyr = self.i_raster.currentLayer()
        if lyr is None:
            return
        names = checked_data(self.idx_list)
        custom = (self.cx_name.text().strip(), self.cx_expr.text().strip()) if self.cx_expr.text().strip() else None
        sc, off = (self.i_scale.value(), self.i_off.value()) if self.do_scale.isChecked() else (1.0, 0.0)
        ramps = {"NDVI": "RdYlGn", "EVI": "RdYlGn", "SAVI": "RdYlGn", "GNDVI": "RdYlGn", "NDRE": "RdYlGn",
                 "NDWI": "Blues", "MNDWI": "Blues", "NDMI": "BrBG", "NDBI": "Reds", "UI": "Reds",
                 "NBR": "RdYlGn", "BSI": "YlOrBr", "RVI_SAR": "Greens"}

        def done(ok, res, err):
            if not ok:
                self.msg(err, "err")
                return
            rows = []
            self.session["indices"] = []
            for r in res["results"]:
                if "error" in r:
                    rows.append([r["name"], r["error"], "", "", "", "", ""])
                    continue
                l2 = rio.add_single_layer(r["path"], r["name"], ramps.get(r["name"], "Spectral"), r["p2"], r["p98"],
                                          tr(GROUP))
                if l2 is not None:                 # remembered so the feature stack lists the index layers
                    self.tag(l2, r["name"])        # key = its own name, so a language switch keeps the name
                    l2.setCustomProperty("rslab_index", r["name"])
                    l2.setCustomProperty("rslab_src", lyr.id())
                    if custom and r["name"] == (custom[0] or "custom"):
                        l2.setCustomProperty("rslab_expr", custom[1])
                if "mask" in r:
                    mk = rio.add_class_layer(r["mask"], self.name("Otsu mask", " " + r["name"]),
                                             [(1, "below threshold", "#e8e2c8"), (2, "above threshold", "#2b83ba")],
                                             tr(GROUP))
                    self.tag(mk, "Otsu mask", " " + r["name"])
                rows.append([r["name"], r["min"], r["max"], r["mean"], r["p2"], r["p98"], r.get("otsu", float("nan"))])
                self.session["indices"].append(rows[-1])
                _ = l2
            fill(self.idx_res, rows)
            self.msg(tr("Indices computed."), "ok")
        self._task(tr("Computing indices"), procs.compute_indices,
                   (layer_path(lyr), self.roles_from_table(), names, self.out_dir(), custom, sc, off,
                   self.otsu.isChecked()), on_done=done)

    # ============================================================ 4 FILTERS & PCA
    def build_filters(self, P):
        lay = P.section("filter", tr("Spatial filter"), "filters").lay
        f = QFormLayout()
        lay.addLayout(f)
        self.f_raster = raster_combo()
        self.f_raster.setObjectName("f_raster")
        f.addRow(tr("Image"), self.f_raster)
        self.f_band = self.band_combo("f_band")
        f.addRow(tr("Band"), self.f_band)
        self.f_kind = QComboBox()
        self.f_kind.setObjectName("f_kind")
        for k, t in (("mean", tr("Mean (low-pass)")), ("median", tr("Median (removes speckle/noise)")),
                     ("gaussian", tr("Gaussian (low-pass)")), ("highpass", tr("High-pass sharpen")),
                     ("sobel", tr("Sobel edges")), ("laplacian", tr("Laplacian edges")), ("emboss", tr("Emboss"))):
            self.f_kind.addItem(t, k)
        f.addRow(tr("Filter"), self.f_kind)
        self.f_k = QSpinBox()
        self.f_k.setObjectName("f_k")
        self.f_k.setRange(3, 15)
        self.f_k.setSingleStep(2)
        self.f_sigma = QDoubleSpinBox()
        self.f_sigma.setObjectName("f_sigma")
        self.f_sigma.setRange(0.3, 5)
        self.f_sigma.setValue(1.0)
        f.addRow(tr("Kernel size / sigma"), row(self.f_k, self.f_sigma))
        f.addRow(btn(tr("Apply filter"), self.run_filter, primary=True))
        gl = P.section("pca", tr("Principal Component Analysis")).lay
        self.p_raster_lab = QLabel()
        self.p_raster_lab.setStyleSheet("color:#567;font-size:11px")
        gl.addWidget(self.p_raster_lab)
        self.p_bands = checklist(100)
        gl.addWidget(self.p_bands)
        self.p_n = QSpinBox()
        self.p_n.setObjectName("p_n")
        self.p_n.setRange(1, 20)
        self.p_n.setValue(3)
        gl.addLayout(row(QLabel(tr("Components")), self.p_n, btn(tr("Run PCA"), self.run_pca, primary=True)))
        self.p_table = table([tr("Component"), tr("Eigenvalue"), tr("Explained %"), tr("Cumulative %")], 110,
                             hidden=True)
        gl.addWidget(self.p_table)
        self.p_load = table([tr("Band"), "PC1", "PC2", "PC3"], 110, hidden=True)
        self.p_load.setToolTip(tr("Loadings (eigenvectors):"))
        gl.addWidget(self.p_load)
        self.f_raster.layerChanged.connect(self.on_f_raster)
        self.on_f_raster(self.f_raster.currentLayer())

    def on_f_raster(self, lyr):
        info = self.fill_bands(lyr, [self.f_band])
        if info and "nir" in info.roles:
            self.f_band.setCurrentIndex(info.roles["nir"] - 1)
        self.fill_band_list(lyr, self.p_bands)
        self.p_raster_lab.setText("%s: <b>%s</b>" % (tr("Image"), lyr.name()) if lyr is not None else
                                  tr("Choose the image in the Spatial filter section."))

    def run_filter(self):
        lyr = self.f_raster.currentLayer()
        if lyr is None or self.f_band.currentData() is None:
            return
        k = self.f_kind.currentData()

        def done(ok, res, err):
            if ok:
                sfx = " %s b%d" % (k, self.f_band.currentData() or 0)
                self.tag(rio.add_gray_layer(res["path"], self.name("Filter", sfx), tr(GROUP)), "Filter", sfx)
                self.msg(tr("Saved %s") % res["path"], "ok")
            else:
                self.msg(err, "err")
        self._task(tr("Filtering"), procs.spatial_filter,
                   (layer_path(lyr), self.f_band.currentData(), k, self.out_dir(), self.f_k.value(),
                   self.f_sigma.value()), on_done=done)

    def run_pca(self):
        lyr = self.f_raster.currentLayer()
        bands = checked_data(self.p_bands)
        if lyr is None or len(bands) < 2:
            self.msg(tr("Choose an image and at least two bands."), "warn")
            return

        def done(ok, res, err):
            if not ok:
                self.msg(err, "err")
                return
            self.session["pca"] = res
            self.render_pca()
            n = res["n"]
            l2 = rio.add_rgb_layer(res["path"], self.name("PCA"), (1, min(2, n), min(3, n)), "std", tr(GROUP))
            self.tag(l2, "PCA")
            self.msg(tr("PCA done."), "ok")
        self._task(tr("PCA"), procs.pca_job, (layer_path(lyr), bands, self.p_n.value(), self.out_dir()), on_done=done)

    def render_pca(self):
        res = self.session.get("pca")
        if not res:
            return
        cum = np.cumsum(res["explained"])
        fill(self.p_table, [["PC%d" % (i + 1), float(e), float(x), float(c)]
                            for i, (e, x, c) in enumerate(zip(res["eig"], res["explained"], cum))], "%.3f")
        n = res["n"]
        self.p_load.setColumnCount(n + 1)
        self.p_load.setHorizontalHeaderLabels([tr("Band")] + ["PC%d" % (i + 1) for i in range(n)])
        fill(self.p_load, [[r[0].split("|")[0]] + r[1:] for r in res["loadings"]])

    # ============================================================ 5 UNSUPERVISED
    def build_unsup(self, P):
        lay = P.section("unsup", tr("Unsupervised (K-means, ISODATA)"), "unsupervised").lay
        # ---- multi-season feature stack, built locally with LEE (no login)
        ms = QLabel("<b>%s</b><br><small>%s</small>" % (
            tr("Multi-season stack (local, no login)"),
            tr("Sentinel-2 dry season (Feb–Apr) and green season (Sep–Nov) plus Sentinel-1 for the AOI of "
               "tab 1: separates evergreen from deciduous trees, paddy from upland crops, permanent from "
               "seasonal water, and built-up areas.")))
        ms.setWordWrap(True)
        lay.addWidget(ms)
        fm = QFormLayout()
        self.ms_year, self.ms_scenes, self.ms_scale = QSpinBox(), QSpinBox(), QSpinBox()
        for w, n, lo, hi, v in ((self.ms_year, "ms_year", 2017, 2035, QDate.currentDate().year() - 1),
                                (self.ms_scenes, "ms_scenes", 2, 20, 8), (self.ms_scale, "ms_scale", 0, 500, 0)):
            w.setObjectName(n)
            w.setRange(lo, hi)
            w.setValue(v)
        self.ms_scale.setSingleStep(10)
        self.ms_scale.setSpecialValueText(tr("auto"))
        self.ms_scale.setSuffix(" m")
        self.ms_s1 = QCheckBox(tr("Include Sentinel-1 radar"))
        self.ms_s1.setObjectName("ms_s1")
        self.ms_s1.setChecked(True)
        fm.addRow(tr("Year"), self.ms_year)
        fm.addRow(tr("Images per season (max)"), self.ms_scenes)
        fm.addRow(tr("Pixel size"), self.ms_scale)
        fm.addRow("", self.ms_s1)
        lay.addLayout(fm)
        lay.addLayout(row(btn(tr("Build multi-season stack"), self.build_season_stack,
                              tr("Downloads only the AOI and computes the stack on your computer. A province "
                                 "takes several minutes; a district or commune is much faster.")), "stretch"))
        f = QFormLayout()
        self.u_form = f
        self.u_raster = raster_combo()
        self.u_raster.setObjectName("u_raster")
        f.addRow(tr("Image"), self.u_raster)
        self.u_bands = checklist(100)
        f.addRow(tr("Bands"), self.u_bands)
        self.u_method = QComboBox()
        self.u_method.setObjectName("u_method")
        self.u_method.addItem("K-means", "kmeans")
        self.u_method.addItem("ISODATA", "isodata")
        f.addRow(tr("Method"), self.u_method)
        self.u_k, self.u_kmin, self.u_kmax, self.u_it = QSpinBox(), QSpinBox(), QSpinBox(), QSpinBox()
        for w, n, lo, hi, v in ((self.u_k, "u_k", 2, 50, 8), (self.u_kmin, "u_kmin", 2, 50, 3),
                                (self.u_kmax, "u_kmax", 2, 60, 16), (self.u_it, "u_it", 1, 200, 20)):
            w.setObjectName(n)
            w.setRange(lo, hi)
            w.setValue(v)
        f.addRow(tr("Number of clusters (k)"), self.u_k)
        self.u_iso_row = row(self.u_kmin, self.u_kmax)
        f.addRow(tr("ISODATA min / max clusters"), self.u_iso_row)
        self.u_method.currentIndexChanged.connect(self.on_u_method)
        f.addRow(tr("Iterations"), self.u_it)
        self.u_sample = QSpinBox()
        self.u_sample.setObjectName("u_sample")
        self.u_sample.setRange(1000, 1000000)
        self.u_sample.setSingleStep(10000)
        self.u_sample.setValue(60000)
        f.addRow(tr("Training sample (pixels)"), self.u_sample)
        self.u_maj = QSpinBox()
        self.u_maj.setObjectName("u_maj")
        self.u_maj.setRange(0, 15)
        self.u_maj.setSingleStep(2)
        f.addRow(tr("Majority filter (0 = off)"), self.u_maj)
        lay.addLayout(f)
        lay.addLayout(row(btn(tr("Run clustering"), self.run_unsup, primary=True), "stretch"))
        self.u_help = QLabel("<small>%s</small>" % tr(
            "Label the clusters: choose a class for each cluster — clusters with the same class are merged."))
        self.u_help.setWordWrap(True)
        self.u_table = table([tr("Cluster"), tr("Area (ha)"), "%", tr("Hint"), tr("→ class"), tr("Mean spectrum")],
                             240, editable=False, hidden=True)
        self.u_table.cellClicked.connect(self.cluster_example)
        self.u_after = QWidget()
        ua = QVBoxLayout(self.u_after)
        ua.setContentsMargins(0, 0, 0, 0)
        ua.addWidget(self.u_help)
        ua.addWidget(self.u_table)
        self.u_split_n = QSpinBox()
        self.u_split_n.setObjectName("u_split_n")
        self.u_split_n.setRange(2, 6)
        self.u_split_n.setValue(3)
        ua.addLayout(row(btn(tr("Suggest classes from hints"), self.suggest_clusters,
                             tr("Fills the empty → class boxes from the hints. Check them on the basemap.")),
                         btn(tr("Split selected cluster into"), self.split_selected_cluster,
                             tr("Re-clusters a mixed cluster into 2–6 sub-clusters.")), self.u_split_n))
        ua.addLayout(row(btn("🎨 " + tr("Classes (legend)") + "…", lambda: self.go("classes")),
                         btn(tr("Plot cluster spectra"), self.plot_clusters),
                         btn(tr("Create labelled map"), self.recode_clusters, primary=True)))
        self.u_after.setVisible(False)
        lay.addWidget(self.u_after)
        self.on_u_method()
        self.u_raster.layerChanged.connect(lambda lyr: self.fill_band_list(lyr, self.u_bands))
        self.fill_band_list(self.u_raster.currentLayer(), self.u_bands)

    def on_u_method(self):
        """K-means: k clusters. ISODATA: k is only the starting number; it splits/merges between min and max."""
        iso = self.u_method.currentData() == "isodata"
        self.u_kmin.setEnabled(iso)
        self.u_kmax.setEnabled(iso)
        lab = self.u_form.labelForField(self.u_k)
        if lab is not None:
            lab.setText(tr("Initial clusters (ISODATA)") if iso else tr("Number of clusters (k)"))
        for w in (self.u_kmin, self.u_kmax):
            w.setToolTip("" if iso else tr("Used by ISODATA only."))

    def run_unsup(self):
        lyr = self.u_raster.currentLayer()
        bands = checked_data(self.u_bands)
        if lyr is None or not bands:
            self.msg(tr("Choose an image and bands."), "warn")
            return
        m = self.u_method.currentData()

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            res["method"] = "K-means" if m == "kmeans" else "ISODATA"
            res["image"], res["band_idx"] = layer_path(lyr), list(bands)
            res["ids"] = list(range(1, res["k"] + 1))
            self.session["unsupervised"] = res
            res["src_layer"] = lyr.id() if lyr is not None else None
            self.render_unsup()
            self.style_clusters()
            self.msg(tr("%d clusters.") % res["k"], "ok")
        self._task(tr("Clustering"), procs.unsupervised,
                   (layer_path(lyr), bands, m, self.u_k.value(), self.out_dir(), self.u_it.value(),
                   self.u_sample.value(), self.u_kmin.value(), self.u_kmax.value(), self.u_maj.value()),
                   on_done=done)

    def style_clusters(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        cls = [(i, "%s %s", self._ucol(i), ["Cluster", str(i)]) for i in self._uids(res)]
        l2 = rio.add_class_layer(res["path"], self.name("Clusters", " (%s)" % res["method"]), cls, tr(GROUP))
        self.tag(l2, "Clusters", " (%s)" % res["method"])

    @staticmethod
    def _uids(res):
        return list(res.get("ids") or range(1, len(res["centres"]) + 1))

    @staticmethod
    def _ucol(cid):
        return rio.PALETTE[(int(cid) - 1) % len(rio.PALETTE)]

    def render_unsup(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        area = {v: (a, p) for v, _, a, p in res["areas"]}
        self.u_after.setVisible(True)
        self.u_table.setVisible(True)
        self.u_table.setRowCount(0)
        ids = self._uids(res)
        res["hints"] = {}
        for i, (cid, c) in enumerate(zip(ids, res["centres"])):
            r = self.u_table.rowCount()
            self.u_table.insertRow(r)
            a, p = area.get(cid, (0.0, 0.0))
            h = sc.hint(res["bands"], c)
            res["hints"][str(cid)] = h
            vals = ["%d" % cid, "%.1f" % a, "%.1f" % p, tr(sc.HINT_TEXT.get(h, "")), "",
                    ", ".join("%.3g" % v for v in c)]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if j == 0:
                    it.setBackground(QColor(self._ucol(cid)))
                if j == 3:
                    it.setToolTip("\n".join("%s: %.3g" % (sc._name(d), x) for d, x in zip(res["bands"], c)))
                self.u_table.setItem(r, j, it)
            cb = QComboBox()
            cb.addItem("—", None)
            for k, n, col in self.classes():
                cb.addItem("%d  %s" % (k, tr(n)), k)
                cb.setItemData(cb.count() - 1, QColor(col), E(Qt, "ItemDataRole.DecorationRole"))
            want = res.get("recode", {}).get(str(cid))
            if want is not None and cb.findData(want) >= 0:
                cb.setCurrentIndex(cb.findData(want))
            cb.currentIndexChanged.connect(lambda *_: self._save_recode())
            self.u_table.setCellWidget(r, 4, cb)
        self.u_table.setColumnWidth(3, 200)

    def suggest_clusters(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        n = 0
        for r, cid in enumerate(self._uids(res)):
            cb = self.u_table.cellWidget(r, 4)
            if cb is None or cb.currentData() is not None:
                continue
            k = sc.suggest_class(res.get("hints", {}).get(str(cid), "none"), self.classes())
            if k is not None and cb.findData(k) >= 0:
                cb.setCurrentIndex(cb.findData(k))
                n += 1
        self.msg(tr("%d clusters filled from hints — check them on the basemap.") % n, "ok")

    def cluster_example(self, row, col):
        """Click a cluster row → zoom to a random pixel of it (next click → another one)."""
        res = self.session.get("unsupervised")
        if not res or col == 4:
            return
        ids = self._uids(res)
        if row >= len(ids):
            return
        cid = ids[row]
        cache = res.setdefault("_examples", {})
        lst = cache.get(cid)
        if not lst:
            pts, wkt = sc.examples(res["path"], cid, 10)
            if not pts:
                self.msg(tr("No pixels in this cluster."), "warn")
                return
            lst = cache[cid] = dict(pts=pts, wkt=wkt, i=0)
        x, y = lst["pts"][lst["i"] % len(lst["pts"])]
        k = lst["i"] % len(lst["pts"]) + 1
        lst["i"] += 1
        from qgis.core import QgsPointXY, QgsRectangle
        from .basemaps import add_basemap
        add_basemap("esri_imagery")
        src = QgsCoordinateReferenceSystem.fromWkt(lst["wkt"])
        canvas = self.iface.mapCanvas()
        ct = QgsCoordinateTransform(src, canvas.mapSettings().destinationCrs(), QgsProject.instance())
        d = 350.0 if not src.isGeographic() else 0.0035
        canvas.setExtent(ct.transformBoundingBox(QgsRectangle(x - d, y - d, x + d, y + d)))
        canvas.refresh()
        g = QgsGeometry.fromPointXY(QgsPointXY(x, y)).buffer(d / 14.0, 12)
        try:
            from qgis.PyQt.QtCore import QTimer
            QTimer.singleShot(600, lambda: canvas.flashGeometries([g], src))
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
        self.msg(tr("Cluster %d: example %d of %d") % (cid, k, len(lst["pts"])))

    def split_selected_cluster(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        row = self.u_table.currentRow()
        ids = self._uids(res)
        if row < 0 or row >= len(ids):
            self.msg(tr("Select a cluster row first."), "warn")
            return
        if not res.get("image") or not os.path.exists(res["image"]):
            self.msg(tr("Run the clustering again (the image of this result is not known)."), "warn")
            return
        cid, n = ids[row], self.u_split_n.value()
        next_id = max(ids) + 1
        if next_id + n > 250:
            self.msg(tr("Too many clusters."), "warn")
            return
        keep = dict(res.get("recode", {}))
        keep.pop(str(cid), None)

        def done(ok, out, err):
            if not ok or not out:
                self.msg(err or tr("cancelled"), "err")
                return
            j = ids.index(cid)
            res["ids"] = ids[:j] + out["new_ids"] + ids[j + 1:]
            res["centres"] = res["centres"][:j] + out["centres"] + res["centres"][j + 1:]
            res["k"] = len(res["ids"])
            res["path"], res["areas"] = out["path"], out["areas"]
            res["recode"] = keep
            res.pop("_examples", None)
            self.render_unsup()
            self.style_clusters()
            self.msg(tr("Cluster %d split into %d.") % (cid, len(out["new_ids"])), "ok")
        self._task(tr("Split cluster"), sc.split_cluster,
                   (res["path"], res["image"], res["band_idx"], cid, n, next_id, self.out_dir()),
                   on_done=done)

    def build_season_stack(self):
        g = self.session.get("aoi_geom")
        if g is None:
            self.msg(tr("Set the area of interest first (tab 1)."), "warn")
            self.go("aoi")
            return
        g = QgsGeometry(g)                           # a copy for the worker thread
        year = self.ms_year.value()
        lines = []

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            from qgis.core import QgsRasterLayer
            lyr = QgsRasterLayer(res["path"], self.name("Multi-season stack", " %d" % year))
            if not lyr.isValid():
                self.msg(tr("Could not open %s") % res["path"], "err")
                return
            try:                                     # seasonal false colour: green-season, dry-season NDVI, water
                ren = QgsMultiBandColorRenderer(lyr.dataProvider(), 2, 1, 7)
                for setter, lo, hi in ((ren.setRedContrastEnhancement, 0.0, 0.9),
                                       (ren.setGreenContrastEnhancement, 0.0, 0.9),
                                       (ren.setBlueContrastEnhancement, -0.6, 0.4)):
                    ce = QgsContrastEnhancement(lyr.dataProvider().dataType(1))
                    ce.setContrastEnhancementAlgorithm(E(QgsContrastEnhancement, "ContrastEnhancementAlgorithm.StretchToMinimumMaximum"))
                    ce.setMinimumValue(lo)
                    ce.setMaximumValue(hi)
                    setter(ce)
                lyr.setRenderer(ren)
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
            QgsProject.instance().addMapLayer(lyr)
            self.tag(lyr, "Multi-season stack", " %d" % year)
            self.u_raster.setLayer(lyr)
            self.fill_band_list(lyr, self.u_bands, prefer=list(range(1, lyr.bandCount() + 1)))
            if self.u_k.value() < 12:
                self.u_k.setValue(15)
            self.msg(tr("Stack ready: %d bands, %g m pixels, %.0f%% of pixels complete. Now run clustering.")
                     % (len(res["bands"]), res["scale"], res["valid_pct"]), "ok")
        self._task(tr("Multi-season stack"), sc.build_season_stack,
                   (g, year, self.ms_scale.value() or None, self.out_dir(), self.ms_scenes.value(),
                    self.ms_s1.isChecked(), self.par.value(), lines.append),
                   on_done=done)

    def plot_clusters(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        series = [("%s %d" % ("Cluster", cid), c, self._ucol(cid), None)
                  for cid, c in zip(self._uids(res), res["centres"])]
        plots.plot_signatures(tr("Cluster mean spectra"), res["bands"], series, self)

    def _save_recode(self):
        res = self.session.get("unsupervised")
        mapping = {}
        ids = self._uids(res) if res else []
        for r in range(min(self.u_table.rowCount(), len(ids))):
            cb = self.u_table.cellWidget(r, 4)
            if cb is not None and cb.currentData() is not None:
                mapping[ids[r]] = int(cb.currentData())
        if res is not None:
            res["recode"] = {str(k): v for k, v in mapping.items()}
        return mapping

    def recode_clusters(self):
        res = self.session.get("unsupervised")
        if not res:
            return
        mapping = self._save_recode()
        if not mapping:
            self.msg(tr("Choose a class for each cluster first."), "warn")
            return
        res["recode"] = {str(k): v for k, v in mapping.items()}
        from osgeo import gdal
        info = rio.RasterInfo(res["path"])
        a = np.nan_to_num(rio.read_band(res["path"], 1)).astype("int32")
        lut = np.zeros(max(a.max(), max(mapping)) + 1, "int32")
        for k, v in mapping.items():
            lut[k] = v
        out = res["path"][:-4] + "_labelled.tif"
        rio.write_array(out, lut[a].astype("uint8"), info, gdal.GDT_Byte, 0)
        cl = [c for c in self.classes() if c[0] in set(mapping.values())]  # English keys, shown translated
        src = QgsProject.instance().mapLayer(res.get("src_layer") or "") or self.u_raster.currentLayer()
        sfx = " %d" % self._map_year(src)
        l2 = rio.add_class_layer(out, self.name("Land cover", sfx), cl, tr(GROUP))
        self.tag(l2, "Land cover", sfx)
        a2 = lut[a]
        res["areas"] = procs.R.class_areas(a2, info.pixel_area)
        res["labelled"] = out
        self.msg(tr("Saved %s") % out, "ok")

    # ============================================================ 6 SUPERVISED
    def classes(self):
        cl = self.session.get("classes") or [list(c) for c in rio.DEFAULT_CLASSES]
        return [tuple(c) for c in cl]

    _EXTRA_COLS = ("#e377c2", "#17becf", "#bcbd22", "#7f7f7f", "#9467bd", "#ff7f0e", "#8c564b", "#c5b0d5")

    def _trained_legend(self, ids, unclassified=False):
        """Legend for a classified map: only the given class ids (e.g. the ones that were trained),
        with names and colours from the class scheme. Ids missing from the scheme get 'Class <id>'."""
        scheme = {int(c[0]): tuple(c) for c in self.classes()}
        out = []
        for i, v in enumerate(sorted({int(x) for x in ids if int(x) != 0})):
            out.append(scheme.get(v) or (v, "Class %s", self._EXTRA_COLS[i % len(self._EXTRA_COLS)], [str(v)]))
        if unclassified:
            out.append((0, "Unclassified", "#000000"))
        return out

    SCHEMES = [
        ("rslab", "RS Lab default (6 classes)", [list(c) for c in rio.DEFAULT_CLASSES]),
        ("lulc", "LULC level 1 (8 classes)", [[1, "Forest", "#1a7431"], [2, "Agriculture", "#f2d43d"],
                                              [3, "Barren", "#b08a5a"], [4, "Built-up", "#d7191c"],
                                              [5, "Water", "#2b7cb5"], [6, "Grassland", "#a3d977"],
                                              [7, "Shrubland", "#8f9e3d"], [8, "Other", "#9e9e9e"]]),
        ("auto7", "Auto 7 (from ESA WorldCover)", [[1, "Water", "#0000ff"], [2, "Vegetation", "#228b22"],
                                                   [3, "Built-up", "#ff0000"], [4, "Bare soil", "#d2b48c"],
                                                   [5, "Wetland", "#00ced1"], [6, "Cropland", "#ffa500"],
                                                   [7, "Grassland", "#7fff00"]]),
        ("worldcover", "ESA WorldCover (11 classes)", [[10, "Tree cover", "#006400"], [20, "Shrubland", "#ffbb22"],
                                                       [30, "Grassland", "#ffff4c"], [40, "Cropland", "#f096ff"],
                                                       [50, "Built-up", "#fa0000"],
                                                       [60, "Bare / sparse vegetation", "#b4b4b4"],
                                                       [70, "Snow and ice", "#f0f0f0"], [80, "Permanent water", "#0064c8"],
                                                       [90, "Herbaceous wetland", "#0096a0"],
                                                       [95, "Mangroves", "#00cf75"], [100, "Moss and lichen", "#fae6a0"]]),
    ]
    # ESA WorldCover code → class id of the "auto7" scheme (as in the GEE LULC Toolkit)
    WC_TO_AUTO7 = {10: 2, 20: 2, 30: 7, 40: 6, 50: 3, 60: 4, 70: 4, 80: 1, 90: 5, 95: 5, 100: 2}

    def build_classes(self, P):
        lay = P.section("classes", "🎨 " + tr("Classes (legend)")).lay
        lay.addWidget(QLabel("<small>%s</small>" % tr(
            "One class list for the whole tab: cluster labelling, training, classification, accuracy, change and "
            "polygons. Double-click a colour to change it.")))
        self.scheme = QComboBox()
        self.scheme.setObjectName("scheme")
        for k, t, _ in self.SCHEMES:
            self.scheme.addItem(tr(t), k)
        lay.addLayout(row(self.scheme, btn(tr("Use scheme"), self.apply_scheme)))
        self.cls_table = table([tr("ID"), tr("Name"), tr("Colour")], 120, editable=True)
        self.cls_table.cellDoubleClicked.connect(self.pick_colour)
        lay.addWidget(self.cls_table)
        lay.addLayout(row(btn(tr("Add"), self.add_class), btn(tr("Remove"), self.del_class),
                          btn(tr("Save…"), self.save_classes), btn(tr("Open…"), self.load_classes)))
        self.render_classes()

    def apply_scheme(self):
        k = self.scheme.currentData()
        self.session["classes"] = [list(c) for c in next(c for kk, _, c in self.SCHEMES if kk == k)]
        self.render_classes()
        self.msg(tr("Class scheme: %s") % self.scheme.currentText(), "ok")

    def save_classes(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Save classes"), os.path.join(self.out_dir(), "classes.csv"),
                                            "CSV (*.csv)")
        if fn:
            with open(fn, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["id", "name", "colour"])
                w.writerows([list(c) for c in self.classes()])

    def load_classes(self):
        fn, _ = QFileDialog.getOpenFileName(self, tr("Open classes"), self.out_dir(), "CSV (*.csv)")
        if not fn:
            return
        out = []
        with open(fn, encoding="utf-8-sig") as f:
            for r in csv.reader(f):
                if len(r) >= 2 and r[0].strip().isdigit():
                    out.append([int(r[0]), r[1].strip(), (r[2].strip() if len(r) > 2 and r[2].strip() else
                                                          rio.PALETTE[(int(r[0]) - 1) % len(rio.PALETTE)])])
        if out:
            self.session["classes"] = out
            self.render_classes()

    def build_sup(self, P):
        lay = P.section("sup_train", tr("Supervised — classes & training"), "supervised").lay
        f = QFormLayout()
        self.s_raster = raster_combo()
        self.s_raster.setObjectName("s_raster")
        f.addRow(tr("Image"), self.s_raster)
        self.s_bands = checklist(100)
        f.addRow(tr("Bands"), self.s_bands)
        lay.addLayout(f)
        lay.addLayout(row(btn("🎨 " + tr("Classes (legend)") + "…", lambda: self.go("classes")), "stretch"))
        sub(lay, tr("Training data"))
        gf = QFormLayout()
        lay.addLayout(gf)
        gf.addRow(btn(tr("Create training layer (polygons)"), self.create_training))
        self.t_layer = QgsMapLayerComboBox()
        self.t_layer.setObjectName("t_layer")
        set_layer_filters(self.t_layer, "polygon", "point")
        gf.addRow(tr("Training layer"), self.t_layer)
        self.t_field = QgsFieldComboBox()
        self.t_field.setObjectName("t_field")
        self.t_field.setFilters(field_filter_numeric())
        self.t_layer.layerChanged.connect(self._t_layer_changed)
        self._t_layer_changed(self.t_layer.currentLayer())
        gf.addRow(tr("Class id field"), self.t_field)
        # ---- click-to-grow ("magic wand"): one click = one training polygon of similar, connected pixels
        self.mw_box = QWidget()
        ml = QVBoxLayout(self.mw_box)
        ml.setContentsMargins(0, 4, 0, 4)
        ml.setSpacing(3)
        mh = QLabel("<b>🪄 %s</b><br><small>%s</small>" % (
            tr("Magic wand (click-to-grow)"),
            tr("Pick a class, press Start, then click inside a field, a pond or a forest: similar connected "
               "pixels around the click become a training polygon. No drawing needed.")))
        mh.setWordWrap(True)
        ml.addWidget(mh)
        mwc = QWidget()
        self.mw_flow = FlowLayout(mwc, spacing=3)
        ml.addWidget(mwc)
        mf = QFormLayout()
        self.mw_tol = QDoubleSpinBox()
        self.mw_tol.setObjectName("mw_tol")
        self.mw_tol.setRange(0.2, 4.0)
        self.mw_tol.setSingleStep(0.1)
        self.mw_tol.setValue(1.0)
        self.mw_tol.setToolTip(tr("Smaller = only very similar pixels (tight polygons); larger = grows further."))
        self.mw_max = QDoubleSpinBox()
        self.mw_max.setObjectName("mw_max")
        self.mw_max.setRange(0.1, 500.0)
        self.mw_max.setDecimals(1)
        self.mw_max.setValue(5.0)
        self.mw_max.setSuffix(" ha")
        self.mw_max.setToolTip(tr("Largest polygon one click may create."))
        mf.addRow(tr("Similarity tolerance"), self.mw_tol)
        mf.addRow(tr("Max. area per click"), self.mw_max)
        ml.addLayout(mf)
        self.mw_start = btn(tr("Start clicking"), self.toggle_wand, primary=True)
        self.mw_start.setCheckable(True)
        self.mw_start.setStyleSheet(self.mw_start.styleSheet() + "QPushButton:checked{background:#c0392b}")
        ml.addLayout(row(self.mw_start, btn(tr("Undo last"), self.wand_undo)))
        self.mw_info = QLabel()
        self.mw_info.setWordWrap(True)
        self.mw_info.setStyleSheet("color:#356;font-size:11px")
        ml.addWidget(self.mw_info)
        gf.addRow(self.mw_box)
        self.wand_tool, self.mw_class, self.mw_undo = None, None, []
        self.mw_build_buttons()
        self.t_layer.layerChanged.connect(lambda *_: self.mw_counts())
        # ---- automatic training points from ESA WorldCover (idea from the GEE LULC Toolkit "Auto LULC")
        self.wc_box = QWidget()
        wl = QVBoxLayout(self.wc_box)
        wl.setContentsMargins(0, 2, 0, 2)
        wl.addWidget(QLabel("<small>%s</small>" % tr(
            "Or let ESA WorldCover (10 m, 2021) label the training points: classes become the Auto 7 scheme "
            "(water, vegetation, built-up, bare, wetland, cropland, grassland); only 'pure' pixels are used. "
            "WorldCover is a 2021 map — check the points if your image is from another year.")))
        self.wc_layer = raster_combo()
        self.wc_layer.setObjectName("wc_layer")
        self.wc_n = QSpinBox()
        self.wc_n.setObjectName("wc_n")
        self.wc_n.setRange(20, 5000)
        self.wc_n.setValue(300)
        self.wc_n.setSuffix(" / " + tr("class"))
        wf = QFormLayout()
        wf.addRow(tr("WorldCover layer"), self.wc_layer)
        wf.addRow(tr("Points per class"), self.wc_n)
        wl.addLayout(wf)
        wl.addLayout(row(btn(tr("Get WorldCover for the AOI"), self.get_worldcover),
                         btn(tr("Make training points"), self.wc_training, primary=True)))
        wbtn = self.wc_toggle = QToolButton()
        wbtn.setText(tr("Automatic training from ESA WorldCover"))
        wbtn.setCheckable(True)
        wbtn.setAutoRaise(True)
        wbtn.setToolButtonStyle(E(Qt, "ToolButtonStyle.ToolButtonTextBesideIcon"))
        wbtn.setArrowType(E(Qt, "ArrowType.RightArrow"))
        wbtn.toggled.connect(lambda on: (self.wc_box.setVisible(on), wbtn.setArrowType(
            E(Qt, "ArrowType.DownArrow" if on else "ArrowType.RightArrow"))))
        self.wc_box.setVisible(False)
        gf.addRow(wbtn)
        gf.addRow(self.wc_box)
        self.sig_box = QWidget()
        sgf = QFormLayout(self.sig_box)
        sgf.setContentsMargins(0, 0, 0, 0)
        sgf.addRow(row(btn(tr("Signatures + separability"), self.run_signatures),
                       btn(tr("Feature space plot"), self.feature_space)))
        self.fs_x, self.fs_y = self.band_combo("fs_x"), self.band_combo("fs_y")
        sgf.addRow(tr("Feature space X / Y"), row(self.fs_x, self.fs_y))
        gf.addRow(self.sig_box)
        self.jm_table = table([tr("Class pair"), "J–M"], 110, hidden=True)
        lay.addWidget(self.jm_table)
        lay = P.section("sup_clf", tr("Supervised — classify")).lay
        self.s_img_lab = QLabel()
        self.s_img_lab.setWordWrap(True)
        self.s_img_lab.setStyleSheet("color:#567;font-size:11px")
        lay.addWidget(self.s_img_lab)
        self.s_algo_note = QLabel()
        lay.addWidget(self.s_algo_note)
        gf = self.clf_form = QFormLayout()
        lay.addLayout(gf)
        self.clf = QComboBox()
        self.clf.setObjectName("clf")
        for k, t in (("maxlik", tr("Maximum Likelihood")), ("mindist", tr("Minimum Distance")),
                     ("sam", tr("Spectral Angle Mapper")), ("para", tr("Parallelepiped")),
                     ("rf", tr("Random Forest (scikit-learn)")), ("svm", tr("Support Vector Machine (scikit-learn)")),
                     ("knn", tr("k-Nearest Neighbours (scikit-learn)"))):
            self.clf.addItem(t, k)
        gf.addRow(tr("Algorithm"), self.clf)
        self.clf_param = QDoubleSpinBox()
        self.clf_param.setObjectName("clf_param")
        self.clf_param.setDecimals(3)
        self.clf_param.setRange(0, 100000)
        self.clf_param_lab = QLabel()
        gf.addRow(self.clf_param_lab, self.clf_param)
        self.s_maj = QSpinBox()
        self.s_maj.setObjectName("s_maj")
        self.s_maj.setRange(0, 15)
        self.s_maj.setSingleStep(2)
        gf.addRow(tr("Majority filter (0 = off)"), self.s_maj)
        self.s_raster2 = raster_combo()
        self.s_raster2.setObjectName("s_raster2")
        self.s_raster2.setToolTip(tr("Optional: an image of another date with the same bands (e.g. Landsat 2024). "
                                     "It is classified with the SAME trained model, ready for from → to change."))
        gf.addRow(tr("Also classify another date"), self.s_raster2)
        self.clf.currentIndexChanged.connect(self.on_clf)
        self.on_clf()
        lay.addLayout(row(btn(tr("Classify"), self.run_sup, primary=True), btn(tr("Area chart"), self.area_chart)))
        self.s_info = QLabel()
        self.s_info.setWordWrap(True)
        lay.addWidget(self.s_info)
        self.s_areas = table([tr("Class"), tr("Pixels"), tr("Area (ha)"), "%"], 110, hidden=True)
        lay.addWidget(self.s_areas)
        self.s_raster.layerChanged.connect(self.on_s_raster)
        self.t_layer.layerChanged.connect(lambda *_: self.update_s_img_lab())
        self.t_field.fieldChanged.connect(lambda *_: self.update_s_img_lab())
        self.on_s_raster(self.s_raster.currentLayer())

    def on_s_raster(self, lyr):
        info = self.fill_band_list(lyr, self.s_bands)
        d = [info.roles.get("red"), info.roles.get("nir")] if info else None
        self.fill_bands(lyr, [self.fs_x, self.fs_y], d)
        self.update_s_img_lab()

    def update_s_img_lab(self):
        lyr, tl = self.s_raster.currentLayer(), self.t_layer.currentLayer()
        self.s_img_lab.setText("%s: <b>%s</b> · %s: <b>%s</b> (%s)" % (
            tr("Image"), lyr.name() if lyr else "—", tr("Training layer"), tl.name() if tl else "—",
            self.t_field.currentField() or "—"))

    def on_clf(self):
        k = self.clf.currentData()
        lab, val, en = {"maxlik": (tr("Min. probability (0 = classify all)"), 0.0, True),
                        "mindist": (tr("Max. distance, std. dev. (0 = none)"), 0.0, True),
                        "sam": (tr("Max. angle, radians (0 = none)"), 0.0, True),
                        "para": (tr("Box size (± n std. dev.)"), 2.0, True),
                        "rf": (tr("Number of trees"), 200, True), "svm": (tr("C (regularisation)"), 10.0, True),
                        "knn": (tr("k neighbours"), 5, True)}[k]
        self.clf_param_lab.setText(lab)
        self.clf_param.setValue(val)
        self.clf_param.setEnabled(en)

    def render_classes(self):
        self.cls_table.setRowCount(0)
        for v, n, c in self.classes():
            r = self.cls_table.rowCount()
            self.cls_table.insertRow(r)
            self.cls_table.setItem(r, 0, QTableWidgetItem(str(v)))
            nit = QTableWidgetItem(tr(n))
            nit.setData(USER_ROLE, n)
            self.cls_table.setItem(r, 1, nit)
            it = QTableWidgetItem(c)
            it.setBackground(QColor(c))
            it.setFlags(it.flags() & ~EDITABLE)
            self.cls_table.setItem(r, 2, it)
        try:
            self.cls_table.itemChanged.disconnect()
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
        self.cls_table.itemChanged.connect(self.read_classes)
        self._refresh_class_users()

    def _refresh_class_users(self):
        """Class names changed → update the cluster → class drop-downs and the labelling buttons."""
        if getattr(self, "lb_flow", None) is not None:
            self.lb_build_buttons()
        if getattr(self, "mw_flow", None) is not None:
            self.mw_build_buttons()
        if getattr(self, "u_table", None) is not None and self.session.get("unsupervised"):
            self._save_recode()
            self.render_unsup()

    def read_classes(self, *a):
        out = []
        for r in range(self.cls_table.rowCount()):
            try:
                v = int(self.cls_table.item(r, 0).text())
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
                continue
            it = self.cls_table.item(r, 1)
            n = it.text() if it else str(v)
            key = it.data(USER_ROLE) if it else None
            if key and n == tr(key):
                n = key          # unchanged → keep the English key so it can be re-translated
            c = self.cls_table.item(r, 2).text() if self.cls_table.item(r, 2) else "#888888"
            out.append([v, n, c])
        self.session["classes"] = out
        self._refresh_class_users()

    def pick_colour(self, r, c):
        if c != 2:
            return
        col = QColorDialog.getColor(QColor(self.cls_table.item(r, 2).text()), self)
        if col.isValid():
            it = self.cls_table.item(r, 2)
            it.setText(col.name())
            it.setBackground(col)
            self.read_classes()

    def add_class(self):
        cl = self.classes()
        nid = max([c[0] for c in cl] + [0]) + 1
        cl.append((nid, "Class %d" % nid, rio.PALETTE[(nid - 1) % len(rio.PALETTE)]))
        self.session["classes"] = [list(c) for c in cl]
        self.render_classes()

    def del_class(self):
        r = self.cls_table.currentRow()
        if r < 0:
            return
        cl = self.classes()
        del cl[r]
        self.session["classes"] = [list(c) for c in cl]
        self.render_classes()

    def default_classes(self):
        self.session["classes"] = [list(c) for c in rio.DEFAULT_CLASSES]
        self.render_classes()

    def create_training(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Save training layer"), os.path.join(self.out_dir(), "training.gpkg"),
                                            "GeoPackage (*.gpkg)")
        if not fn:
            return
        vl = self._new_training_layer(fn)
        vl.startEditing()
        self.iface.setActiveLayer(vl)
        self.iface.actionAddFeature().trigger()
        self.msg(tr("Draw polygons; type the class id in the form. Save edits when finished."), "ok")

    def _new_training_layer(self, fn):
        """Empty polygon GeoPackage (class_id, class_name) in the image CRS, added and selected as training layer."""
        lyr = self.s_raster.currentLayer()
        crs = lyr.crs() if lyr else self.canvas.mapSettings().destinationCrs()
        if os.path.exists(fn):
            os.remove(fn)
        fields = QgsFields()
        fields.append(QgsField("class_id", _ftype("int")))
        fields.append(QgsField("class_name", _ftype("str")))
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "GPKG"
        opts.layerName = "training"
        w = QgsVectorFileWriter.create(fn, fields, _multipolygon(), crs,
                                       QgsProject.instance().transformContext(), opts)
        del w
        vl = QgsVectorLayer(fn + "|layername=training", self.name("Training areas"), "ogr")
        self.style_training(vl)
        QgsProject.instance().addMapLayer(vl)
        self.tag(vl, "Training areas")
        self.t_layer.setLayer(vl)
        self.t_field.setField("class_id")
        return vl

    # ------------------------------------------------------------ magic wand (click-to-grow training areas)
    def mw_build_buttons(self):
        while self.mw_flow.count():
            it = self.mw_flow.takeAt(0)
            if it is not None and it.widget() is not None:
                it.widget().deleteLater()
        self.mw_buttons = {}
        ids = [c[0] for c in self.classes()]
        if self.mw_class not in ids:
            self.mw_class = ids[0] if ids else None
        for cid, n, col in self.classes():
            b = QPushButton("%d %s" % (cid, tr(n)))
            b.setCheckable(True)
            dark = QColor(col).lightness() < 140
            b.setStyleSheet("QPushButton{background:%s;color:%s;border:1px solid #888;border-radius:4px;padding:3px 7px}"
                            "QPushButton:checked{border:3px solid #111;font-weight:bold}"
                            % (col, "white" if dark else "black"))
            b.setChecked(cid == self.mw_class)
            b.clicked.connect(lambda _=False, c=cid: self.mw_pick(c))
            self.mw_flow.addWidget(b)
            self.mw_buttons[cid] = b
        self.mw_counts()

    def mw_pick(self, cid):
        self.mw_class = cid
        for c, b in self.mw_buttons.items():
            b.setChecked(c == cid)
        if self.wand_tool is None or self.canvas.mapTool() is not self.wand_tool:
            self.toggle_wand()

    def _wand_layer(self, create=True):
        """The training layer if it is a polygon layer with class_id; else a new training_N.gpkg (no dialog)."""
        vl = self.t_layer.currentLayer()
        gt = vl.geometryType() if isinstance(vl, QgsVectorLayer) else None
        if gt is not None and int(getattr(gt, "value", gt)) == 2 and vl.fields().indexOf("class_id") >= 0:
            return vl
        if not create:
            return None
        fn = os.path.join(self.out_dir(), "training.gpkg")
        i = 1
        while os.path.exists(fn):
            fn = os.path.join(self.out_dir(), "training_%d.gpkg" % i)
            i += 1
        vl = self._new_training_layer(fn)
        self.msg(tr("New training layer: %s") % fn, "ok")
        return vl

    def toggle_wand(self):
        from qgis.gui import QgsMapToolEmitPoint
        if self.wand_tool is not None and self.canvas.mapTool() is self.wand_tool:
            self.canvas.unsetMapTool(self.wand_tool)
            self._wand_state(False)
            return
        if layer_info(self.s_raster.currentLayer()) is None:
            self._wand_state(False)
            self.msg(tr("Choose an image file layer (not a web basemap)."), "warn")
            return
        if self.mw_class is None:
            self._wand_state(False)
            self.msg(tr("Set the classes first."), "warn")
            return
        if self.wand_tool is None:
            self.wand_tool = QgsMapToolEmitPoint(self.canvas)
            self.wand_tool.canvasClicked.connect(self.wand_click)
            self.wand_tool.setCursor(E(Qt, "CursorShape.CrossCursor"))
            self.wand_tool.deactivated.connect(lambda: self._wand_state(False))
        self._wand_layer()
        self.canvas.setMapTool(self.wand_tool)
        self._wand_state(True)
        self.msg(tr("Magic wand on: click inside an area of the chosen class. Click Start again to stop."))

    def _wand_state(self, on):
        try:
            self.mw_start.setChecked(on)
            self.mw_start.setText(tr("Stop clicking") if on else tr("Start clicking"))
        except RuntimeError:                       # panel rebuilt (language change): old button is gone
            LOG.debug("ignored error", exc_info=True)

    def wand_click(self, pt, button=None):
        from . import grow
        from qgis.core import QgsFeature
        lyr = self.s_raster.currentLayer()
        path = layer_path(lyr)
        if layer_info(lyr) is None or self.mw_class is None:
            return
        bands = checked_data(self.s_bands) or list(range(1, lyr.bandCount() + 1))
        p = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), lyr.crs(),
                                   QgsProject.instance()).transform(pt)
        try:
            m, info = grow.grow_region(path, bands, p.x(), p.y(), self.mw_tol.value(), max_ha=self.mw_max.value())
        except Exception as e:  # noqa: BLE001
            self.msg(str(e), "err")
            return
        if m is None:
            self.msg(tr("Outside the image or no data there.") if info in ("outside", "nodata") else str(info), "warn")
            return
        if info["n"] < 4:
            self.msg(tr("Only %d similar pixel(s) — raise the tolerance or click nearer the middle of the area.")
                     % info["n"], "warn")
            return
        wkt = grow.mask_to_wkt(m, info)
        if not wkt:
            return
        g = QgsGeometry.fromWkt(wkt)
        vl = self._wand_layer()
        if vl.crs() != lyr.crs():
            g.transform(QgsCoordinateTransform(lyr.crs(), vl.crs(), QgsProject.instance()))
        g.convertToMultiType()
        name = next((n for c, n, _ in self.classes() if c == self.mw_class), "")
        f = QgsFeature(vl.fields())
        f.setGeometry(g)
        f.setAttribute("class_id", int(self.mw_class))
        if vl.fields().indexOf("class_name") >= 0:
            f.setAttribute("class_name", name)
        if vl.isEditable():
            vl.addFeature(f)
            fid = f.id()
        else:
            ok, out = vl.dataProvider().addFeatures([f])
            if not ok or not out:
                self.msg(tr("Could not add the polygon to the training layer."), "err")
                return
            fid = out[0].id()
        self.mw_undo.append((vl.id(), fid))
        vl.updateExtents()
        vl.triggerRepaint()
        ha = info["n"] * grow.pixel_area_m2(path, p.y()) / 10000.0
        capped = " — " + tr("reached the max. area") if info.get("capped") else ""
        self.msg(tr("%s: %d pixels (%.2f ha)") % (tr(name), info["n"], ha) + capped, "ok")
        self.mw_counts()

    def wand_undo(self):
        while self.mw_undo:
            lid, fid = self.mw_undo.pop()
            vl = QgsProject.instance().mapLayer(lid)
            if vl is None:
                continue
            if vl.isEditable():
                vl.deleteFeature(fid)
            else:
                vl.dataProvider().deleteFeatures([fid])
            vl.triggerRepaint()
            self.msg(tr("Removed the last polygon."))
            break
        self.mw_counts()

    def mw_counts(self):
        vl = self._wand_layer(create=False)
        if vl is None:
            self.mw_info.setText("<small>%s</small>" % tr("A training layer is created automatically at the first click."))
            return
        cnt = {}
        for f in vl.getFeatures():
            v = f["class_id"]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                cnt[int(v)] = cnt.get(int(v), 0) + 1
        names = {c[0]: tr(c[1]) for c in self.classes()}
        txt = ", ".join("%s %d" % (names.get(k, k), v) for k, v in sorted(cnt.items())) or "—"
        self.mw_info.setText("<small>%s (%s): %s</small>" % (tr("Polygons per class"), vl.name(), txt))

    def get_worldcover(self):
        if self.aoi_geom is None:
            self.msg(tr("Set an AOI first."), "warn")
            self.go("aoi")
            return
        self._wc_wait = True
        self.run_script(self._dataset_script("worldcover"), switch=False)
        self.msg(tr("Downloading ESA WorldCover for the AOI…"))

    def wc_training(self):
        img, wc = self.s_raster.currentLayer(), self.wc_layer.currentLayer()
        if layer_info(img) is None or layer_info(wc) is None:
            self.msg(tr("Choose the image (above) and the WorldCover layer."), "warn")
            return
        out = os.path.join(self.out_dir(), "training_worldcover.gpkg")
        i = 1
        while os.path.exists(out):
            out = os.path.join(self.out_dir(), "training_worldcover_%d.gpkg" % i)
            i += 1
        auto7 = next(c for k, _, c in self.SCHEMES if k == "auto7")

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            self.session["classes"] = [list(c) for c in auto7]
            self.scheme.setCurrentIndex(self.scheme.findData("auto7"))
            self.render_classes()
            vl = QgsVectorLayer(res["path"] + "|layername=training", self.name("Training points (WorldCover)"), "ogr")
            self.style_training(vl)
            QgsProject.instance().addMapLayer(vl)
            self.tag(vl, "Training points (WorldCover)")
            self.t_layer.setLayer(vl)
            self.t_field.setField("class_id")
            names = {c[0]: tr(c[1]) for c in auto7}
            self.msg(tr("%d training points: %s") % (res["n"], ", ".join(
                "%s %d" % (names.get(k, k), v) for k, v in sorted(res["counts"].items()))), "ok")
        self._task(tr("Training points from WorldCover"), procs.training_from_reference,
                   (layer_path(img), layer_path(wc), self.WC_TO_AUTO7, self.wc_n.value(), out), on_done=done)

    def style_training(self, vl):
        rio.set_vector_classes(vl, self.classes(), "class_id")

    CLASS_FIELDS = ("class_id", "classid", "class", "id_class", "lc_id", "code", "value")

    def _t_layer_changed(self, vl):
        """Set the layer and pick its class field (class_id, ...) instead of the first number field (fid)."""
        self.t_field.setLayer(vl)
        if vl is None:
            return
        names = {f.name().lower(): f.name() for f in vl.fields()}
        for n in self.CLASS_FIELDS:
            if n in names:
                self.t_field.setField(names[n])
                break
        else:
            if self.t_field.currentField().lower() == "fid":
                other = [f.name() for f in vl.fields() if f.name().lower() != "fid" and f.isNumeric()]
                if other:
                    self.t_field.setField(other[0])
        self._sync_classes_from_training(vl)

    @staticmethod
    def _training_classes(vl):
        """Class list [(id, name, '#hex'[, args])] stored on / shown by a training layer, or None.
        1) the list RS Lab stored on the layer, 2) the layer's categorized style ('<id> <name>' labels)."""
        import json
        if vl is None or not hasattr(vl, "renderer"):
            return None
        raw = vl.customProperty(rio.CLASS_PROP)
        if raw:
            try:
                out = []
                for e in json.loads(raw):        # (id, key, colour); a %-template is resolved to its label
                    key = rio.class_label(e[1], e[3]) if len(e) > 3 and e[3] else str(e[1])
                    out.append((int(e[0]), key, str(e[2])))
                if out:
                    return sorted(out)
            except Exception:  # noqa: BLE001
                LOG.debug("class list on layer not readable", exc_info=True)
        r = vl.renderer()
        if r is None or not hasattr(r, "categories"):
            return None
        out = []
        for cat in r.categories():
            try:
                v = int(float(cat.value()))
            except (TypeError, ValueError):
                continue
            lab = re.sub(r"^\s*%d\s*[-.:]?\s*" % v, "", cat.label() or "") or str(v)
            out.append((v, lab, cat.symbol().color().name() if cat.symbol() else "#888888"))
        return sorted(out) or None

    def _sync_classes_from_training(self, vl, say=True):
        """The class ids in the training layer were drawn with that layer's classes, so use them
        (names and colours) for the legend, tables and buttons — not a different scheme in the panel."""
        tc = self._training_classes(vl)
        if not tc:
            return False
        cur = [(int(c[0]), str(c[1]), str(c[2]).lower()) for c in self.classes()]
        new = [(int(c[0]), str(c[1]), str(c[2]).lower()) for c in tc]
        if cur == new:
            return False
        self.session["classes"] = [list(c) for c in tc]
        if getattr(self, "cls_table", None) is not None:
            self.render_classes()
        if say and getattr(self, "status", None) is not None:
            self.msg(tr("Classes taken from the training layer %s: %s") % (
                vl.name(), ", ".join("%d %s" % (c[0], tr(c[1])) for c in tc)), "warn")
        return True

    def _training(self):
        lyr = self.s_raster.currentLayer()
        tl = self.t_layer.currentLayer()
        fld = self.t_field.currentField()
        bands = checked_data(self.s_bands)
        if lyr is None or tl is None or not fld or not bands:
            self.msg(tr("Choose the image, bands, training layer and class id field."), "warn")
            return None
        if fld.lower() == "fid":
            self._t_layer_changed(tl)
            fld = self.t_field.currentField()
            if fld.lower() == "fid":
                self.msg(tr("'fid' is the feature number, not the class. Choose the class id field (e.g. class_id)."),
                         "warn")
                return None
            self.msg(tr("Class id field changed from 'fid' to '%s'.") % fld, "warn")
        if tl.isEditable() and tl.isModified():
            tl.commitChanges()
            tl.startEditing()
        info = layer_info(lyr)
        if info is None:
            self.msg(tr("Choose an image file layer (not a web basemap)."), "warn")
            return None
        self._sync_classes_from_training(tl)
        vec, ln = rio.export_vector_for_raster(tl, info)
        return lyr, bands, vec, ln, fld

    def run_signatures(self):
        t = self._training()
        if not t:
            return
        lyr, bands, vec, ln, fld = t
        names = {c[0]: (tr(c[1]), c[2]) for c in self.classes()}

        def done(ok, res, err):
            if not ok:
                self.msg(err, "err")
                return
            self.session["signatures"] = res
            series = [("%s (n=%d)" % (names.get(c, (str(c), None))[0], n), m, names.get(c, (None, None))[1], np.array(s))
                      for c, m, s, n in zip(res["classes"], res["means"], res["stds"], res["counts"])]
            plots.plot_signatures(tr("Training signatures (mean ± 1 std)"), res["bands"], series, self)
            rows = []
            cl = res["classes"]
            for i in range(len(cl)):
                for j in range(i + 1, len(cl)):
                    rows.append(["%s — %s" % (names.get(cl[i], (cl[i],))[0], names.get(cl[j], (cl[j],))[0]),
                                 float(res["jm"][i][j])])
            rows.sort(key=lambda r: r[1])
            fill(self.jm_table, rows)
            poor = [r[0] for r in rows if r[1] < 1.0]
            self.msg(tr("Poorly separated pairs: %s") % ", ".join(poor) if poor else tr("All class pairs separable."),
                     "warn" if poor else "ok")
        self._task(tr("Training signatures"), procs.signatures, (layer_path(lyr), bands, vec, ln, fld), on_done=done)

    def feature_space(self):
        t = self._training()
        if not t:
            return
        lyr, _, vec, ln, fld = t
        bx, by = self.fs_x.currentData(), self.fs_y.currentData()
        names = {c[0]: (tr(c[1]), c[2]) for c in self.classes()}

        def job(task):
            X, y = procs.training_samples(layer_path(lyr), [bx, by], vec, ln, fld, 3000)
            return X, y

        def done(ok, res, err):
            if not ok:
                self.msg(err, "err")
                return
            X, y = res
            cl = sorted(set(y.tolist()))
            plots.plot_scatter(tr("Feature space"), [X[y == c, 0] for c in cl], [X[y == c, 1] for c in cl],
                               self.fs_x.currentText(), self.fs_y.currentText(),
                               [names.get(c, (str(c),))[0] for c in cl], [names.get(c, (0, None))[1] for c in cl], self)
        self._task(tr("Feature space"), job, on_done=done)

    def run_sup(self):
        t = self._training()
        if not t:
            return
        lyr, bands, vec, ln, fld = t
        k = self.clf.currentData()
        if k in ("rf", "svm", "knn") and not deps.has_module("sklearn"):
            self.msg(tr("scikit-learn is not installed — install it in 1 Data › Setup."), "warn")
            self.go("setup")
            return
        pv = self.clf_param.value()
        params = {"maxlik": {"threshold": pv}, "mindist": {"max_dist": pv or None}, "sam": {"max_angle": pv or None},
                  "para": {"n_std": pv or 2.0}, "rf": {"n_trees": int(pv) or 200}, "svm": {"C": pv or 10.0},
                  "knn": {"k": int(pv) or 5}}[k]

        lyr2 = self.s_raster2.currentLayer()
        path2 = layer_path(lyr2) if (lyr2 is not None and lyr2 is not lyr and layer_info(lyr2)) else None

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            self.session["supervised"] = res
            self.render_sup()
            # legend = only the classes that were trained (not every class of the scheme)
            trained = sorted(int(c) for c in (res.get("train_counts") or {})) or [v for v, *_ in res["areas"]]
            rejects = k == "para" or (k in ("maxlik", "mindist", "sam") and pv > 0)
            cl = self._trained_legend(trained, unclassified=rejects)
            if res.get("path2"):
                n2 = " (%s) — %s" % (tr(res["classifier"]), lyr2.name())
                l3 = rio.add_class_layer(res["path2"], self.name("Classification", n2), cl, tr(GROUP))
                self.tag(l3, "Classification", " (%s) — %s" % (res["classifier"], lyr2.name()))
                n1 = " (%s) — %s" % (tr(res["classifier"]), lyr.name())
                d1, d2 = self._layer_date(lyr), self._layer_date(lyr2)
                first_is_1 = (d1 or "") <= (d2 or "")
                self._pending_change = (n1, l3, first_is_1)
            l2 = rio.add_class_layer(res["path"], self.name("Classification", " (%s)" % tr(res["classifier"])),
                                     cl, tr(GROUP))
            self.tag(l2, "Classification", " (%s)" % res["classifier"])
            self.a_class.setLayer(l2)
            self.v_raster.setLayer(l2)
            self.lo_layer.setLayer(l2)
            pend = getattr(self, "_pending_change", None)
            if pend and res.get("path2"):
                n1, l3, first_is_1 = pend
                l2.setName(self.name("Classification", n1))
                self.tag(l2, "Classification", " (%s) — %s" % (res["classifier"], lyr.name()))
                a, b = (l2, l3) if first_is_1 else (l3, l2)
                self.ch1.setLayer(a)
                self.ch2.setLayer(b)
                self.ch_mode.setCurrentIndex(self.ch_mode.findData("post"))
                self.msg(tr("Both dates classified with the same model — open 4 Change and press Detect change."), "ok")
            self._pending_change = None
            self.msg(tr("Classification finished."), "ok")
        self._task(tr("Classifying"), procs.supervised,
                   (layer_path(lyr), bands, vec, ln, fld, k, params, self.out_dir(), self.s_maj.value(),
                   path2), on_done=done)

    def render_sup(self):
        res = self.session.get("supervised")
        if not res:
            return
        names = {c[0]: tr(c[1]) for c in self.classes()}
        fill(self.s_areas, [[names.get(v, v), n, a, p] for v, n, a, p in res["areas"]], "%.2f")
        t = "%s: %s · %s: %d" % (tr("Classifier"), tr(res["classifier"]), tr("training pixels"), res["n_train"])
        t += " · %s: %.1f%%" % (tr("training accuracy (optimistic)"), 100 * res["train_oa"])
        if "oob" in res:
            t += " · OOB: %.1f%%" % (100 * res["oob"])
        if "importance" in res:
            imp = sorted(res["importance"], key=lambda x: -x[1])[:5]
            t += "<br>%s: %s" % (tr("Most important bands"), ", ".join("%s %.2f" % (b.split("|")[0], v) for b, v in imp))
        self.s_info.setText(t)

    def area_chart(self):
        res = self.session.get("supervised") or self.session.get("unsupervised")
        if not res:
            return
        names = {c[0]: (tr(c[1]), c[2]) for c in self.classes()}
        labs = [names.get(v, (str(v),))[0] for v, _, _, _ in res["areas"]]
        cols = [names.get(v, (0, "#888888"))[1] for v, _, _, _ in res["areas"]]
        plots.plot_bars(tr("Class area (ha)"), labs, [a for _, _, a, _ in res["areas"]], cols, "ha", self)

    # ============================================================ 7 ACCURACY
    def build_accuracy(self, P):
        lay = P.section("accuracy", tr("Accuracy assessment"), "accuracy").lay
        f = QFormLayout()
        self.a_class = raster_combo()
        self.a_class.setObjectName("a_class")
        f.addRow(tr("Classified map"), self.a_class)
        self.a_design = QComboBox()
        self.a_design.setObjectName("a_design")
        self.a_design.addItem(tr("Cochran total, proportional to class area (recommended)"), "prop")
        self.a_design.addItem(tr("Cochran total, equal per class"), "equal")
        self.a_design.addItem(tr("Fixed number per class"), "fixed")
        f.addRow(tr("Sample design"), self.a_design)
        self.a_p, self.a_e = QDoubleSpinBox(), QDoubleSpinBox()
        for w, n, v, lo, hi, st in ((self.a_p, "a_p", 0.85, 0.5, 0.99, 0.01), (self.a_e, "a_e", 0.05, 0.01, 0.2, 0.005)):
            w.setObjectName(n)
            w.setDecimals(3)
            w.setRange(lo, hi)
            w.setSingleStep(st)
            w.setValue(v)
        self.a_p.setToolTip(tr("Expected overall accuracy p"))
        self.a_e.setToolTip(tr("Margin of error e (± of the accuracy estimate)"))
        f.addRow(tr("Expected accuracy / margin"), row(self.a_p, self.a_e))
        self.a_min, self.a_n = QSpinBox(), QSpinBox()
        for w, n, v in ((self.a_min, "a_min", 20), (self.a_n, "a_n", 50)):
            w.setObjectName(n)
            w.setRange(0, 2000)
            w.setValue(v)
        self.a_min.setToolTip(tr("Minimum points per class (Olofsson et al. 2014 suggest 50–100 for validation)"))
        self.a_n.setToolTip(tr("Points per class (Fixed design)"))
        f.addRow(tr("Min. per class / fixed n"), row(self.a_min, self.a_n))
        self.a_ninfo = QLabel()
        self.a_ninfo.setStyleSheet("color:#356;font-size:11px")
        f.addRow(self.a_ninfo)
        for w in (self.a_p, self.a_e):
            w.valueChanged.connect(self.update_cochran)
        self.a_design.currentIndexChanged.connect(self.update_cochran)
        self.update_cochran()
        f.addRow(row(btn(tr("Generate validation points"), self.gen_points), "stretch"))
        self.a_ref = QgsMapLayerComboBox()
        self.a_ref.setObjectName("a_ref")
        set_layer_filters(self.a_ref, "polygon", "point")
        f.addRow(tr("Reference layer"), self.a_ref)
        self.a_field = QgsFieldComboBox()
        self.a_field.setObjectName("a_field")
        self.a_field.setFilters(field_filter_numeric())
        self.a_ref.layerChanged.connect(self.a_field.setLayer)
        self.a_field.setLayer(self.a_ref.currentLayer())
        f.addRow(tr("Reference class field"), self.a_field)
        lay.addLayout(f)
        # ---- labelling the points (from the GEE LULC Toolkit labelling dock)
        sub(lay, tr("Label the points"))
        self.lb_info = QLabel(tr("Choose the reference layer, then label each point by looking at high-resolution "
                                 "imagery (basemap button at the top)."))
        self.lb_info.setWordWrap(True)
        self.lb_info.setStyleSheet("font-size:11px")
        lay.addWidget(self.lb_info)
        lay.addLayout(row(btn("◀", lambda: self.lb_step(-1)), btn("▶", lambda: self.lb_step(1)),
                          btn(tr("Next unlabelled"), self.lb_next_empty), btn(tr("Clear label"), lambda: self.lb_assign(None))))
        self.lb_buttons = QWidget()
        self.lb_flow = FlowLayout(self.lb_buttons)
        lay.addWidget(self.lb_buttons)
        self.lb_hint = QCheckBox(tr("Show the map class (hint) — off for blind labelling"))
        self.lb_hint.setObjectName("lb_hint")
        lay.addWidget(self.lb_hint)
        self.lb_i, self.lb_marker = -1, None
        self.lb_build_buttons()
        self.a_ref.layerChanged.connect(lambda *_: self.lb_reset())
        self.a_field.fieldChanged.connect(lambda *_: self.lb_refresh(zoom=False))
        lay.addLayout(row(btn(tr("Compute accuracy"), self.run_accuracy, primary=True), btn(tr("Export CSV"), self.export_cm)))
        self.a_metrics = QLabel()
        self.a_metrics.setWordWrap(True)
        lay.addWidget(self.a_metrics)
        self.a_cm = table([""], 120, hidden=True)
        lay.addWidget(self.a_cm)
        self.a_area_lab = QLabel()
        self.a_area_lab.setWordWrap(True)
        self.a_area_lab.setVisible(False)
        lay.addWidget(self.a_area_lab)
        self.a_area = table([tr("Class"), tr("Mapped (ha)"), tr("Estimated (ha)"), tr("± 95% CI (ha)"),
                             tr("Producer's acc.")], 110, hidden=True)
        self.a_area.setToolTip(tr("Area-adjusted estimates (Olofsson et al. 2014): valid when the validation points are "
                                  "a stratified random sample by map class, as made by 'Generate validation points'."))
        lay.addWidget(self.a_area)

    def gen_points(self):
        lyr = self.a_class.currentLayer()
        if lyr is None:
            return
        out = os.path.join(self.out_dir(), "validation_points.gpkg")
        i = 1
        while os.path.exists(out):
            out = os.path.join(self.out_dir(), "validation_points_%d.gpkg" % i)
            i += 1

        def done(ok, res, err):
            if not ok:
                self.msg(err, "err")
                return
            vl = QgsVectorLayer(res["path"] + "|layername=validation_points", self.name("Validation points"), "ogr")
            QgsProject.instance().addMapLayer(vl)
            self.tag(vl, "Validation points")
            self.a_ref.setLayer(vl)
            self.a_field.setField("ref_class")
            self.msg(tr("%d points created. Label each point below (class buttons), then compute.") % res["n"], "ok")
            self.lb_reset()
            self.lb_next_empty()
        n_total = procs.cochran_n(self.a_p.value(), self.a_e.value())
        self._task(tr("Sampling points"), procs.sample_points_design,
                   (layer_path(lyr), self.a_design.currentData(), self.a_n.value(), n_total, self.a_min.value(), out),
                   on_done=done)

    def update_cochran(self, *_):
        d = self.a_design.currentData()
        n = procs.cochran_n(self.a_p.value(), self.a_e.value())
        self.a_p.setEnabled(d != "fixed")
        self.a_e.setEnabled(d != "fixed")
        self.a_min.setEnabled(d == "prop")
        self.a_n.setEnabled(d == "fixed")
        self.a_ninfo.setText(tr("Cochran n = z²·p·(1−p)/e² + 10%% = %d points") % n if d != "fixed" else "")

    # ---------------- point labelling
    def _lb_layer(self):
        vl = self.a_ref.currentLayer()
        fld = self.a_field.currentField()
        if vl is None or not fld or vl.fields().indexOf(fld) < 0:
            return None, None
        return vl, fld

    def lb_reset(self):
        self._lb_clear_marker()
        self.lb_i = -1
        self._lb_fids = []
        vl, _ = self._lb_layer()
        if vl is not None:
            self._lb_fids = sorted(f.id() for f in vl.getFeatures())
        self.lb_build_buttons()
        self.lb_refresh(zoom=False)

    def lb_build_buttons(self):
        while self.lb_flow.count():
            it = self.lb_flow.takeAt(0)
            if it is not None and it.widget() is not None:
                it.widget().deleteLater()
        for cid, n, col in self.classes():
            b = QPushButton("%d %s" % (cid, tr(n)))
            dark = QColor(col).lightness() < 140
            b.setStyleSheet("QPushButton{background:%s;color:%s;border:1px solid #888;border-radius:4px;padding:3px 7px}"
                            % (col, "white" if dark else "black"))
            b.clicked.connect(lambda _=False, c=cid: self.lb_assign(c))
            self.lb_flow.addWidget(b)

    def lb_step(self, d):
        if not getattr(self, "_lb_fids", None):
            self.lb_reset()
        if not self._lb_fids:
            return
        self.lb_i = (self.lb_i + d) % len(self._lb_fids)
        self.lb_refresh()

    def lb_next_empty(self):
        vl, fld = self._lb_layer()
        if vl is None:
            self.msg(tr("Choose the reference layer and field first."), "warn")
            return
        if not getattr(self, "_lb_fids", None):
            self.lb_reset()
        n = len(self._lb_fids)
        for k in range(1, n + 1):
            i = (self.lb_i + k) % n
            v = vl.getFeature(self._lb_fids[i])[fld]
            if v is None or str(v).strip() in ("", "0", "NULL"):
                self.lb_i = i
                self.lb_refresh()
                return
        self.msg(tr("All points are labelled — compute the accuracy."), "ok")

    def lb_assign(self, cid):
        vl, fld = self._lb_layer()
        if vl is None or self.lb_i < 0 or not self._lb_fids:
            return
        fid = self._lb_fids[self.lb_i]
        idx = vl.fields().indexOf(fld)
        if vl.isEditable():
            vl.changeAttributeValue(fid, idx, cid)
        else:
            vl.dataProvider().changeAttributeValues({fid: {idx: cid}})
            vl.reload()
        vl.triggerRepaint()
        if cid is not None:
            self.lb_next_empty()
        else:
            self.lb_refresh(zoom=False)

    def lb_refresh(self, zoom=True):
        vl, fld = self._lb_layer()
        if vl is None or self.lb_i < 0 or not getattr(self, "_lb_fids", None):
            if vl is not None and getattr(self, "_lb_fids", None):
                done_n = sum(1 for f in vl.getFeatures() if f[fld] not in (None, 0, "") and str(f[fld]) != "NULL")
                self.lb_info.setText(tr("%d of %d points labelled.") % (done_n, len(self._lb_fids)))
            return
        f = vl.getFeature(self._lb_fids[self.lb_i])
        names = {c[0]: tr(c[1]) for c in self.classes()}
        ref = f[fld]
        done_n = sum(1 for g in vl.getFeatures() if g[fld] not in (None, 0, "") and str(g[fld]) != "NULL")
        txt = "%s %d / %d · %s: <b>%s</b>" % (tr("Point"), self.lb_i + 1, len(self._lb_fids), tr("label"),
                                              names.get(ref, ref) if ref not in (None, 0, "") and str(ref) != "NULL"
                                              else "—")
        if self.lb_hint.isChecked() and vl.fields().indexOf("map_class") >= 0:
            txt += " · %s: %s" % (tr("map"), names.get(f["map_class"], f["map_class"]))
        txt += " · %s %d/%d" % (tr("done"), done_n, len(self._lb_fids))
        self.lb_info.setText(txt)
        if zoom and f.hasGeometry():
            from qgis.gui import QgsVertexMarker
            pt = QgsCoordinateTransform(vl.crs(), self.canvas.mapSettings().destinationCrs(),
                                        QgsProject.instance()).transform(f.geometry().centroid().asPoint())
            if self.lb_marker is None:
                self.lb_marker = QgsVertexMarker(self.canvas)
                self.lb_marker.setColor(QColor("#ff00ff"))
                self.lb_marker.setIconSize(22)
                self.lb_marker.setPenWidth(3)
                self.lb_marker.setIconType(E(QgsVertexMarker, "IconType.ICON_CIRCLE"))
            self.lb_marker.setCenter(pt)
            self.canvas.setCenter(pt)
            if self.canvas.scale() > 6000:
                self.canvas.zoomScale(3000)
            self.canvas.refresh()

    def _lb_clear_marker(self):
        m, self.lb_marker = getattr(self, "lb_marker", None), None
        if m is not None:
            try:
                self.canvas.scene().removeItem(m)
                self.canvas.refresh()
            except RuntimeError:
                LOG.debug("ignored error", exc_info=True)

    def run_accuracy(self):
        self._lb_clear_marker()                     # labelling is finished: remove the pink circle
        lyr, ref, fld = self.a_class.currentLayer(), self.a_ref.currentLayer(), self.a_field.currentField()
        if lyr is None or ref is None or not fld:
            self.msg(tr("Choose the classified map, reference layer and field."), "warn")
            return
        if ref.isEditable() and ref.isModified():
            ref.commitChanges()
        info = layer_info(lyr)
        if info is None:
            self.msg(tr("Choose an image file layer (not a web basemap)."), "warn")
            return
        vec, ln = rio.export_vector_for_raster(ref, info)

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            d = res.get("diag", {})
            if res.get("problem"):
                why = {"empty": tr("The reference layer has no features."),
                       "no_value": tr("The field '%s' is empty for all %d reference features. Open the attribute "
                                      "table, type the true class id of each point (from high-resolution imagery "
                                      "or the field), save the edits, then compute again.") % (fld, d.get("features", 0)),
                       "outside": tr("None of the reference points fall inside the classified map. Check that both "
                                     "cover the same area."),
                       "unclassified": tr("The reference points only fall on unclassified pixels (value 0) of the map.")
                       }[res["problem"]]
                self.a_metrics.setText("<span style='color:#c0392b'>%s</span>" % why)
                self.msg(why, "warn")
                if res["problem"] == "no_value":
                    self.iface.showAttributeTable(ref)
                return
            self.session["accuracy"] = res
            self.render_accuracy()
            extra = ""
            if d.get("no_value"):
                extra = " — " + tr("%d point(s) without a reference value were skipped") % d["no_value"]
            self.msg(tr("Overall accuracy %.1f%%, kappa %.3f (n = %d)") % (100 * res["oa"], res["kappa"], res["n"]) + extra,
                     "ok")
        self._task(tr("Accuracy assessment"), procs.accuracy, (layer_path(lyr), vec, ln, fld), on_done=done)

    def render_accuracy(self):
        acc = self.session.get("accuracy")
        if not acc:
            return
        names = {c[0]: tr(c[1]) for c in self.classes()}
        labs = [str(names.get(v, v)) for v in acc["labels"]]
        hdr = [tr("Map \\ Ref")] + labs + [tr("Total"), tr("User's acc.")]
        self.a_cm.setColumnCount(len(hdr))
        self.a_cm.setHorizontalHeaderLabels(hdr)
        rows = []
        for i, r in enumerate(acc["cm"]):
            rows.append([labs[i]] + [str(x) for x in r] + [str(sum(r)), float(acc["ua"][i])])
        cs = [sum(r[j] for r in acc["cm"]) for j in range(len(labs))]
        rows.append([tr("Total")] + [str(x) for x in cs] + [str(sum(cs)), ""])
        rows.append([tr("Producer's acc.")] + [float(x) for x in acc["pa"]] + ["", ""])
        fill(self.a_cm, rows)
        for i in range(len(labs)):
            it = self.a_cm.item(i, i + 1)
            if it:
                it.setBackground(QColor("#cfe8cf"))
        self.a_metrics.setText("<b>%s:</b> %.2f%% &nbsp; <b>Kappa:</b> %.3f &nbsp; <b>n</b> = %d<br><small>%s</small>" % (
            tr("Overall accuracy"), 100 * acc["oa"], acc["kappa"], acc["n"],
            tr("Rows = classified map, columns = reference. User's = 1 − commission, Producer's = 1 − omission.")))
        adj = acc.get("adjusted")
        if adj:
            self.a_area_lab.setVisible(True)
            self.a_area_lab.setText("<b>%s</b> (Olofsson et al. 2014)<br>%s: <b>%.2f%%</b> ± %.2f%%" % (
                tr("Area-adjusted estimates"), tr("Area-weighted overall accuracy"), 100 * adj["oa"],
                100 * adj["oa_ci"]))
            fill(self.a_area, [[labs[i], adj["mapped_ha"][i], adj["area_ha"][i], adj["ci_ha"][i], adj["pa"][i]]
                               for i in range(len(labs))], "%.2f")

    def export_cm(self):
        acc = self.session.get("accuracy")
        if not acc:
            return
        fn, _ = QFileDialog.getSaveFileName(self, tr("Export CSV"), os.path.join(self.out_dir(), "accuracy.csv"),
                                            "CSV (*.csv)")
        if not fn:
            return
        names = {c[0]: c[1] for c in self.classes()}
        labs = [names.get(v, v) for v in acc["labels"]]
        with open(fn, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["map\\ref"] + labs + ["total", "users_accuracy"])
            for i, r in enumerate(acc["cm"]):
                w.writerow([labs[i]] + r + [sum(r), acc["ua"][i]])
            w.writerow(["producers_accuracy"] + acc["pa"])
            w.writerow(["f1"] + acc["f1"])
            w.writerow(["overall_accuracy", acc["oa"]])
            w.writerow(["kappa", acc["kappa"]])
            adj = acc.get("adjusted")
            if adj:
                w.writerow([])
                w.writerow(["area_adjusted (Olofsson et al. 2014)"])
                w.writerow(["class", "mapped_ha", "estimated_ha", "ci95_ha", "producers_accuracy_adj"])
                for i, lab in enumerate(labs):
                    w.writerow([lab, adj["mapped_ha"][i], adj["area_ha"][i], adj["ci_ha"][i], adj["pa"][i]])
                w.writerow(["overall_accuracy_area_weighted", adj["oa"], "ci95", adj["oa_ci"]])
        self.msg(tr("Saved %s") % fn, "ok")

    # ============================================================ clean-up & vectorize (classified maps)
    def build_vector(self, P):
        lay = P.section("vector", tr("Clean up & export polygons")).lay
        lay.addWidget(QLabel("<small>%s</small>" % tr(
            "Sieve removes patches smaller than the minimum mapping unit (they take the class of their "
            "largest neighbour); polygons get class id, class name and area in ha — ready for GIS or a report.")))
        f = QFormLayout()
        lay.addLayout(f)
        self.v_raster = raster_combo()
        self.v_raster.setObjectName("v_raster")
        f.addRow(tr("Classified map"), self.v_raster)
        self.v_mmu = QDoubleSpinBox()
        self.v_mmu.setObjectName("v_mmu")
        self.v_mmu.setRange(0, 10000)
        self.v_mmu.setDecimals(2)
        self.v_mmu.setValue(0.5)
        self.v_mmu.setSuffix(" ha")
        self.v_mmu.setToolTip(tr("0 = no sieve"))
        f.addRow(tr("Minimum mapping unit"), self.v_mmu)
        self.v_eight = QCheckBox(tr("Diagonal pixels are connected (8-connectedness)"))
        self.v_eight.setObjectName("v_eight")
        self.v_eight.setChecked(True)
        f.addRow(self.v_eight)
        self.v_poly = QCheckBox(tr("Also export polygons (GeoPackage)"))
        self.v_poly.setObjectName("v_poly")
        self.v_poly.setChecked(True)
        f.addRow(self.v_poly)
        lay.addLayout(row(btn(tr("Run"), self.run_vector, primary=True), "stretch"))
        self.v_info = QLabel()
        self.v_info.setWordWrap(True)
        lay.addWidget(self.v_info)

    def run_vector(self):
        lyr = self.v_raster.currentLayer()
        info = layer_info(lyr)
        if info is None:
            self.msg(tr("Choose an image file layer (not a web basemap)."), "warn")
            return
        cl = self.classes()
        names = {c[0]: c[1] for c in cl}

        def done(ok, res, err):
            if not ok or not res:
                self.msg(err or tr("cancelled"), "err")
                return
            legend = self._trained_legend(res.get("values") or [c[0] for c in cl])   # only classes in the map
            sfx = " (%.2f ha)" % self.v_mmu.value()
            l2 = rio.add_class_layer(res["path"], self.name("Sieved map", sfx), legend, tr(GROUP))
            self.tag(l2, "Sieved map", sfx)
            txt = tr("Sieve: %d pixels (min. %d px) changed.") % (res["changed"], res["min_px"])
            if res.get("gpkg"):
                vl = QgsVectorLayer(res["gpkg"] + "|layername=classes", self.name("Class polygons"), "ogr")
                rio.set_vector_classes(vl, legend, "class_id")
                QgsProject.instance().addMapLayer(vl)
                self.tag(vl, "Class polygons")
                txt += " " + tr("%d polygons saved to %s") % (res["n_poly"], res["gpkg"])
            self.v_info.setText(txt)
            self.msg(txt, "ok")
        self._task(tr("Clean up & export polygons"), procs.sieve_vectorize,
                   (layer_path(lyr), self.v_mmu.value(), self.v_eight.isChecked(), self.v_poly.isChecked(),
                   self.out_dir(), names), on_done=done)

    # ============================================================ map layout (from the GEE LULC Toolkit)
    def build_layout(self, P):
        lay = P.section("layout", "🖨 " + tr("Map layout (print)")).lay
        lay.addWidget(QLabel("<small>%s</small>" % tr(
            "A4 map with title, legend, scale bar, north arrow, data sources and accuracy — opens in the QGIS "
            "layout designer for final touches and PDF/PNG export.")))
        f = QFormLayout()
        lay.addLayout(f)
        self.lo_layer = QgsMapLayerComboBox()
        self.lo_layer.setObjectName("lo_layer")
        self.lo_layer.setAllowEmptyLayer(True)
        f.addRow(tr("Main layer (legend)"), self.lo_layer)
        self.lo_title = QLineEdit()
        self.lo_title.setObjectName("lo_title")
        self.lo_title.setPlaceholderText(tr("auto"))
        f.addRow(tr("Title"), self.lo_title)
        self.lo_orient = QComboBox()
        self.lo_orient.setObjectName("lo_orient")
        self.lo_orient.addItem(tr("Landscape"), "L")
        self.lo_orient.addItem(tr("Portrait"), "P")
        f.addRow(tr("Page"), self.lo_orient)
        self.lo_acc = QCheckBox(tr("Add the accuracy line"))
        self.lo_acc.setObjectName("lo_acc")
        self.lo_acc.setChecked(True)
        f.addRow(self.lo_acc)
        lay.addLayout(row(btn(tr("Create map layout"), self.make_layout, primary=True), "stretch"))
        self.pick_layout_layer(force=True)

    def _layout_layers(self, main):
        """Layers the printed map needs, top to bottom: the AOI outline, the main map, one basemap (the
        top visible web / satellite layer). Indices, stacks, training layers and the rest are left out."""
        root = QgsProject.instance().layerTreeRoot()
        out = []
        aoi_l = next((n.layer() for n in root.findLayers() if n.layer() is not None and n.isVisible()
                      and (n.layer().customProperty("rslab_aoi") or n.layer().customProperty("rslab_key") == "AOI")),
                     None)
        if aoi_l is not None:
            out.append(aoi_l)
        if main is not None:
            out.append(main)
        base = next((n.layer() for n in root.findLayers() if n.layer() is not None and n.isVisible()
                     and (n.layer().customProperty("rslab_basemap") or n.layer().providerType() in ("wms", "xyz"))),
                    None)
        if base is not None:
            out.append(base)
        return out

    def _landuse_layers(self):
        """Land-cover / classified maps in Layers-panel order (top first = usually the newest)."""
        out = []
        for node in QgsProject.instance().layerTreeRoot().findLayers():
            lyr = node.layer()
            if lyr is not None and lyr.customProperty("rslab_key") in self.LANDUSE_KEYS:
                out.append(lyr)
        return out

    def pick_layout_layer(self, force=False, prefer=None):
        """Select the land-cover map in 'Main layer (legend)': the newly made one, or the top one."""
        try:
            cur = self.lo_layer.currentLayer()
            if prefer is not None and prefer.customProperty("rslab_key") in self.LANDUSE_KEYS:
                self.lo_layer.setLayer(prefer)
                return
            if not force and cur is not None and cur.customProperty("rslab_key") in self.LANDUSE_KEYS:
                return
            lu = self._landuse_layers()
            if lu:
                self.lo_layer.setLayer(lu[0])
        except RuntimeError:
            return

    def make_layout(self):
        from qgis.core import (Qgis, QgsApplication, QgsLayoutItemLabel, QgsLayoutItemLegend, QgsLayoutItemMap,
                               QgsLayoutItemPicture, QgsLayoutItemScaleBar, QgsLayoutPoint, QgsLayoutSize,
                               QgsPrintLayout, QgsRectangle, QgsScaleBarSettings, QgsUnitTypes)
        try:
            MM = Qgis.LayoutUnit.Millimeters
        except AttributeError:
            MM = EA((Qgis, "LayoutUnit.Millimeters"), (QgsUnitTypes, "LayoutUnit.LayoutMillimeters"))
        try:
            KM = Qgis.DistanceUnit.Kilometers
        except AttributeError:
            KM = EA((Qgis, "DistanceUnit.Kilometers"), (QgsUnitTypes, "DistanceUnit.DistanceKilometers"))
        proj = QgsProject.instance()
        lyr = self.lo_layer.currentLayer()
        title = self.lo_title.text().strip()
        if not title:
            title = self._auto_map_title(lyr)
        mgr = proj.layoutManager()
        name = "LEE RS Lab — " + title
        old = mgr.layoutByName(name)
        if old is not None:
            mgr.removeLayout(old)
        L = QgsPrintLayout(proj)
        L.initializeDefaults()                       # one A4 landscape page
        L.setName(name)
        portrait = self.lo_orient.currentData() == "P"
        if portrait:
            from qgis.core import QgsLayoutItemPage
            L.pageCollection().page(0).setPageSize("A4", E(QgsLayoutItemPage, "Orientation.Portrait"))
        W, H = (210.0, 297.0) if portrait else (297.0, 210.0)
        mgr.addLayout(L)
        m = 8.0
        side = 0.0 if portrait else 72.0             # right column for legend + notes (landscape)
        n_cls = 8
        if lyr is not None:
            try:
                n_cls = max(1, len(lyr.legendSymbologyItems()) - 1)     # minus 'Unclassified'
            except Exception:  # noqa: BLE001
                n_cls = 8
        LEG_ROW, LEG_HEAD = 5.0, 15.0                 # legend row height / title + layer name (mm), see _style_legend
        foot = max(62.0, 24.0 + LEG_HEAD + n_cls * LEG_ROW + 6) if portrait else 22.0
        ga = 7.0                                     # room for the grid frame + coordinate numbers
        mx, my = m + ga, 22.0 + ga - 2
        mw, mh = W - 2 * m - side - 2 * ga, H - 26 - foot - 2 * ga
        # title
        t = QgsLayoutItemLabel(L)
        t.setText(title)
        label_font(t, "Arial", 16, True)
        L.addLayoutItem(t)
        t.attemptMove(QgsLayoutPoint(m, 6, MM))
        t.attemptResize(QgsLayoutSize(W - 2 * m, 12, MM))
        # map
        mp = QgsLayoutItemMap(L)
        mp.setFrameEnabled(True)
        mp.setId("Map 1")
        keep = self._layout_layers(lyr)
        if keep:                       # fixed layer set: the map does not change when the canvas changes
            mp.setLayers(keep)
            mp.setKeepLayerSet(True)
            mp.setKeepLayerStyles(False)
        L.addLayoutItem(mp)
        mp.attemptMove(QgsLayoutPoint(mx, my, MM))
        mp.attemptResize(QgsLayoutSize(mw, mh, MM))
        crs = self.canvas.mapSettings().destinationCrs()
        mp.setCrs(crs)
        ext = None
        if self.aoi_geom is not None:
            g = QgsGeometry(self.aoi_geom)
            g.transform(QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), crs, proj))
            ext = g.boundingBox()
        elif lyr is not None:
            ext = QgsCoordinateTransform(lyr.crs(), crs, proj).transformBoundingBox(lyr.extent())
        if ext is None:
            ext = self.canvas.extent()
        ext = QgsRectangle(ext)
        ext.scale(1.05)
        mp.zoomToExtent(ext)
        # round scale: 31 234 → 32 000, 312 345 → 320 000 (rounded up, so the whole AOI still fits)
        sc = mp.scale()
        if sc > 0:
            unit = 10 ** max(0, math.floor(math.log10(sc)) - 1)
            nice = math.ceil(sc / unit - 1e-9) * unit
            mp.setScale(nice)
        self._map_grid(mp, crs)
        # north arrow
        svg = ""
        for d in QgsApplication.svgPaths():
            for nm in ("arrows/NorthArrow_02.svg", "arrows/NorthArrow_04.svg", "arrows/NorthArrow_11.svg"):
                if os.path.exists(os.path.join(d, nm)):
                    svg = svg or os.path.join(d, nm)
        if svg:
            na = QgsLayoutItemPicture(L)
            na.setPicturePath(svg)
            L.addLayoutItem(na)
            na.attemptResize(QgsLayoutSize(12, 16, MM))
            na.attemptMove(QgsLayoutPoint(mx + mw - 16, my + 4, MM))
            try:
                na.setLinkedMap(mp)                        # rotates with the map, stays true north
                na.setNorthMode(E(QgsLayoutItemPicture, "NorthMode.TrueNorth"))
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
        # scale bar
        sb = QgsLayoutItemScaleBar(L)
        sb.setStyle("Single Box")
        sb.setLinkedMap(mp)
        # Explicit, "nice" segment length: applyDefaultSize() reset the units to map units (metres) and
        # chose segments so short that the labels overlapped ("2,5005,000 m").
        sb.applyDefaultSize(KM)
        sb.setUnits(KM)
        sb.setUnitLabel("km")
        # Units = kilometres already converts metres → km; the "label unit multiplier" must stay 1
        # (1000 made a 10 km bar read "0.01 km").
        sb.setMapUnitsPerScaleBarUnit(1.0)
        width_km = mw * mp.scale() / 1e6 if mp.scale() > 0 else 10.0     # map width on the ground
        raw = max(width_km / 8.0, 0.001)            # 2 segments ≈ a quarter of the map width
        mag = 10 ** math.floor(math.log10(raw))
        step = next(f * mag for f in (1, 2, 5, 10) if f * mag >= raw)
        try:
            sb.setSegmentSizeMode(EA((Qgis, "ScaleBarSegmentSizeMode.Fixed"),
                                     (QgsScaleBarSettings, "SegmentSizeMode.SegmentSizeFixed")))
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
        sb.setUnitsPerSegment(step)
        sb.setNumberOfSegments(2)
        sb.setNumberOfSegmentsLeft(0)
        sb.setHeight(2.5)
        try:
            fmt = sb.textFormat()
            fmt.setSize(8)
            sb.setTextFormat(fmt)
        except Exception:  # noqa: BLE001
            LOG.debug("ignored error", exc_info=True)
        sb.update()
        L.addLayoutItem(sb)
        sb.attemptMove(QgsLayoutPoint(mx, my + mh + ga + 1, MM))
        # numeric scale, live from the map (stays right if the scale is changed in the designer)
        st = QgsLayoutItemLabel(L)
        st.setText("%s [%% '1:' || regexp_replace(format_number(round(map_get(item_variables('Map 1'), "
                   "'map_scale')), 0), '[,.\u00a0\u202f]', ' ') %%]" % tr("Scale"))
        label_font(st, "Arial", 8)
        L.addLayoutItem(st)
        st.attemptMove(QgsLayoutPoint(mx, my + mh + ga + 11, MM))
        st.attemptResize(QgsLayoutSize(70, 5, MM))
        # legend
        lg = QgsLayoutItemLegend(L)
        lg.setTitle(tr("Legend"))
        lg.setLinkedMap(mp)
        if lyr is not None:
            lg.setAutoUpdateModel(False)
            root = lg.model().rootGroup()
            root.clear()
            nl = root.addLayer(lyr)
            self._clean_legend(lg, nl)
        self._style_legend(lg)
        L.addLayoutItem(lg)
        lg.attemptMove(QgsLayoutPoint(W - m - side + 4 if not portrait else m, 22 if not portrait else my + mh + ga + 18, MM))
        # locator map: right column under the legend (landscape) when there is room, else the map's lower-right corner
        slot = None
        if not portrait:
            try:
                rows = len(lg.model().layerLegendNodes(lg.model().rootGroup().findLayers()[0])) if lyr else n_cls
            except Exception:  # noqa: BLE001
                rows = n_cls
            top = 22 + LEG_HEAD + rows * LEG_ROW + 6
            if H - 62 - top >= 26:
                slot = (W - m - side + 4, top, side - 8, H - 62 - top)
        self._inset_map(L, mp, crs, mx, my, mw, mh, MM, slot)
        # notes: sources, accuracy, CRS, date
        import datetime
        notes = []
        acc = self.session.get("accuracy")
        if self.lo_acc.isChecked() and acc:
            notes.append(tr("Overall accuracy %.1f%%, kappa %.3f (n = %d)") % (100 * acc["oa"], acc["kappa"], acc["n"]))
        notes.append("%s: %s (%s)" % (tr("Projection"), crs.description(), crs.authid()))
        notes.append(tr("Grid: map coordinates (%s)") % (tr("degrees") if crs.isGeographic() else tr("metres")))
        srcs = self.session.get("sources", [])
        if srcs:
            notes.append(tr("Data sources") + ": " + "; ".join(srcs[:4]))
        notes.append("LEE RS Lab · %s" % datetime.date.today().isoformat())
        nt = QgsLayoutItemLabel(L)
        nt.setText("\n".join(notes))
        label_font(nt, "Arial", 7)
        L.addLayoutItem(nt)
        if portrait:
            nt.attemptMove(QgsLayoutPoint(W / 2, my + mh + ga + 18, MM))
            nt.attemptResize(QgsLayoutSize(W / 2 - m, 40, MM))
        else:
            nt.attemptMove(QgsLayoutPoint(W - m - side + 4, H - 60, MM))
            nt.attemptResize(QgsLayoutSize(side - 4, 52, MM))
        self.iface.openLayoutDesigner(L)
        self.msg(tr("Layout '%s' created.") % name, "ok")

    LANDUSE_KEYS = ("Classification", "Sieved map", "Labelled clusters", "Land cover")

    @staticmethod
    def _style_legend(lg):
        """Compact legend: title 11 pt bold, layer name 9 pt, classes 8.5 pt, 6 × 4 mm swatches."""
        try:
            from qgis.core import QgsLegendStyle, QgsTextFormat
            from qgis.PyQt.QtGui import QFont
            lg.setSymbolWidth(6)
            lg.setSymbolHeight(4)
            for st, size, bold in ((E(QgsLegendStyle, "Style.Title"), 11, True),
                                   (E(QgsLegendStyle, "Style.Group"), 9, True),
                                   (E(QgsLegendStyle, "Style.Subgroup"), 9, False),
                                   (E(QgsLegendStyle, "Style.SymbolLabel"), 8.5, False)):
                f = QFont("Arial", int(size))
                f.setBold(bold)
                sty = lg.rstyle(st)
                try:
                    tf = QgsTextFormat.fromQFont(f)
                    tf.setSize(size)
                    sty.setTextFormat(tf)
                except Exception:  # noqa: BLE001
                    f.setPointSizeF(size)
                    sty.setFont(f)
            lg.rstyle(E(QgsLegendStyle, "Style.Symbol")).setMargin(E(QgsLegendStyle, "Side.Top"), 1.0)
        except Exception:  # noqa: BLE001
            LOG.debug("legend style kept", exc_info=True)

    @staticmethod
    def _nice(raw, steps=(1, 2, 2.5, 5, 10)):
        mag = 10 ** math.floor(math.log10(raw))
        return next(f * mag for f in steps if f * mag >= raw - 1e-12)

    def _map_grid(self, mp, crs):
        """Coordinate grid: thin lines, zebra frame, numbers outside the frame; left / right numbers run
        vertically (ascending), top / bottom horizontally. Metres as 470 000; degrees as 104°30'E."""
        try:
            from qgis.core import Qgis, QgsLayoutItemMapGrid as G
            from .compat import _has_path

            def en(new, old):
                return E(Qgis, new) if _has_path(Qgis, new) else E(G, old)
            ext = mp.extent()
            span = min(ext.width(), ext.height())
            if crs.isGeographic():
                iv = next((v for v in (0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2, 5) if span / v <= 7), 5)
            else:
                iv = self._nice(max(span / 6.0, 1.0), (1, 2, 5, 10))
            g = G("Grid", mp)
            mp.grids().addGrid(g)
            g.setEnabled(True)
            g.setCrs(crs)
            g.setIntervalX(iv)
            g.setIntervalY(iv)
            g.setStyle(en("MapGridStyle.Lines", "GridStyle.Solid"))
            try:
                g.setGridLineColor(QColor(60, 60, 60, 110))
                g.setGridLineWidth(0.12)
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
            g.setFrameStyle(en("MapGridFrameStyle.Zebra", "FrameStyle.Zebra"))
            g.setFrameWidth(1.2)
            g.setAnnotationEnabled(True)
            if crs.isGeographic():
                g.setAnnotationFormat(en("MapGridAnnotationFormat.DegreeMinuteSuffix", "AnnotationFormat.DegreeMinuteSuffix"))
            else:
                g.setAnnotationFormat(en("MapGridAnnotationFormat.CustomFormat", "AnnotationFormat.CustomFormat"))
                g.setAnnotationExpression("regexp_replace(format_number(@grid_number, 0), '[,.\u00a0\u202f]', ' ')")
            g.setAnnotationPrecision(0)
            g.setAnnotationFrameDistance(0.8)
            try:
                from qgis.core import QgsTextFormat
                from qgis.PyQt.QtGui import QFont
                tf = QgsTextFormat.fromQFont(QFont("Arial", 6))
                tf.setSize(6)
                g.setAnnotationTextFormat(tf)
            except Exception:  # noqa: BLE001
                from qgis.PyQt.QtGui import QFont
                g.setAnnotationFont(QFont("Arial", 6))
            outside = en("MapGridAnnotationPosition.OutsideMapFrame", "AnnotationPosition.OutsideMapFrame")
            show = en("MapGridComponentVisibility.ShowAll", "DisplayMode.ShowAll")
            for side, d_new, d_old in (("Left", "Vertical", "Vertical"),           # Vertical = ascending (bottom → top)
                                       ("Right", "Vertical", "Vertical"),
                                       ("Top", "Horizontal", "Horizontal"), ("Bottom", "Horizontal", "Horizontal")):
                bs = en("MapGridBorderSide." + side, "BorderSide." + side)
                g.setAnnotationPosition(outside, bs)
                g.setAnnotationDisplay(show, bs)
                g.setAnnotationDirection(en("MapGridAnnotationDirection." + d_new, "AnnotationDirection." + d_old), bs)
            mp.updateBoundingRect()
        except Exception:  # noqa: BLE001
            LOG.warning("map grid not added", exc_info=True)

    def _inset_map(self, L, mp, crs, mx, my, mw, mh, MM, slot=None):
        """Small locator map (country outline + basemap) in the lower-right corner, with the main map's extent in red."""
        try:
            from qgis.core import (QgsFeature, QgsFillSymbol, QgsLayoutItemMap, QgsLayoutPoint, QgsLayoutSize,
                                   QgsVectorLayer)
            proj = QgsProject.instance()
            outline = None
            if self.admin is not None:
                try:
                    outline = self.admin.geometry(0, None)
                except Exception:  # noqa: BLE001
                    outline = None
            if outline is None or outline.isEmpty():
                return
            for old in [lay for lay in proj.mapLayers().values() if lay.customProperty("rslab_inset")]:
                proj.removeMapLayer(old.id())
            vl = QgsVectorLayer("Polygon?crs=EPSG:4326", tr("Country outline (inset map)"), "memory")
            f = QgsFeature()
            f.setGeometry(outline)
            vl.dataProvider().addFeatures([f])
            vl.updateExtents()
            vl.renderer().setSymbol(QgsFillSymbol.createSimple(
                {"color": "238,238,228,255", "outline_color": "90,90,90,255", "outline_width": "0.2"}))
            vl.setCustomProperty("rslab_inset", True)
            proj.addMapLayer(vl, False)                     # not in the Layers panel
            g = QgsGeometry(outline)
            g.transform(QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), crs, proj))
            cext = g.boundingBox()
            if mp.extent().width() * mp.extent().height() > 0.45 * cext.width() * cext.height():
                return                                      # the main map already shows (most of) the country
            cext.scale(1.08)
            ratio = cext.height() / max(cext.width(), 1e-9)
            if slot:                                        # (x, y, max width, max height) in the side column
                iw = min(slot[2], 52.0)
                ih = iw * ratio
                if ih > min(slot[3], 45.0):
                    ih = min(slot[3], 45.0)
                    iw = ih / ratio
            else:
                iw = min(42.0, mw * 0.28)
                ih = max(22.0, min(40.0, iw * ratio))
            im = QgsLayoutItemMap(L)
            im.setId(tr("Inset map"))
            im.setFrameEnabled(True)
            im.setBackgroundColor(QColor(205, 225, 240))      # sea / outside the country
            im.setLayers([vl])
            im.setKeepLayerSet(True)
            im.setCrs(crs)
            L.addLayoutItem(im)
            if slot:
                im.attemptMove(QgsLayoutPoint(slot[0] + (slot[2] - iw) / 2, slot[1] + (slot[3] - ih) / 2, MM))
            else:
                im.attemptMove(QgsLayoutPoint(mx + mw - iw - 2, my + mh - ih - 2, MM))
            im.attemptResize(QgsLayoutSize(iw, ih, MM))
            im.zoomToExtent(cext)
            try:
                ov = im.overview()                          # first overview, created when missing
            except Exception:  # noqa: BLE001
                from qgis.core import QgsLayoutItemMapOverview
                ov = QgsLayoutItemMapOverview(tr("Map extent"), im)
                im.overviews().addOverview(ov)
            ov.setLinkedMap(mp)
            ov.setFrameSymbol(QgsFillSymbol.createSimple(
                {"color": "220,30,30,70", "outline_color": "220,30,30,255", "outline_width": "0.5"}))
            im.setZValue(mp.zValue() + 1)
        except Exception:  # noqa: BLE001
            LOG.warning("inset map not added", exc_info=True)

    def _map_year(self, lyr):
        """Year of the imagery: end of the download date range, else a year in the layer name / file, else today."""
        import datetime
        txt = [lyr.name()] if lyr is not None else []
        txt.append(str((self.session.get("download") or {}).get("Dates", "")))
        if lyr is not None:
            txt.append(os.path.basename(lyr.source()))
        for t in txt:
            ys = re.findall(r"(?<!\d)(19[7-9]\d|20[0-4]\d)(?!\d)", t)
            if ys:
                return int(ys[-1])
        return datetime.date.today().year

    def _auto_map_title(self, lyr):
        """Land-use map of <commune / district / province>, <year> — in Khmer:
        ផែនទីការប្រើប្រាស់ដី ក្នុងស្រុក… ខេត្ត… ឆ្នាំ…"""
        aoi = self.session.get("aoi_label", "")
        if lyr is None or lyr.customProperty("rslab_key") not in self.LANDUSE_KEYS:
            title = lyr.name() if lyr else tr("Map")
            return title + " — " + aoi if aoi and aoi not in title else title
        year = self._map_year(lyr)
        adm = self.session.get("aoi_admin") or {}
        units = adm.get("units") or []
        if not units and adm.get("level"):                 # project saved by an older version
            names = [n.strip() for n in str(adm.get("en", "")).split(",")][::-1]
            kms = [n.strip() for n in str(adm.get("km", "")).split(",")][::-1]
            codes = adm.get("codes") or []
            ptype, pen = "", ""
            for i, n in enumerate(names[:adm["level"]]):
                kt = aoimod.guess_km_type(i + 1, codes[i] if i < len(codes) else "", n, pen, ptype)
                units.append(dict(level=i + 1, en=n, km=kms[i] if len(kms) == len(names) else "", kmt=kt))
                ptype, pen = kt, n
        admin = getattr(self, "admin", None)
        for u in units:                     # Khmer names that arrived after the AOI was chosen (OSM lookup)
            if u.get("km") and u.get("kmt"):
                continue
            try:
                rec = next((r for r in admin.records(u["level"]) if r["code"] == u.get("code")), None) if admin else None
            except Exception:  # noqa: BLE001
                rec = None
            if rec:
                u["km"] = u.get("km") or rec.get("km", "")
                u["kmt"] = rec.get("kmt") or u.get("kmt", "")
            if u["level"] == 1 and not u.get("km"):
                u["km"] = aoimod.province_km(u.get("code", ""), u.get("en", ""))
        if language() == "km":
            digits = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
            if units:
                parts = [u.get("kmt", "") + (u.get("km") or (" " + u.get("en", "") + " ").rstrip())
                         for u in reversed(units)]
                where = " ក្នុង" + " ".join(parts)
            elif adm:
                where = " ក្នុង" + ("ប្រទេស" + (adm.get("country_km") or "កម្ពុជា"))
            else:
                where = (" — " + aoi) if aoi else ""
            return "ផែនទីការប្រើប្រាស់ដី%s ឆ្នាំ%s" % (where, str(year).translate(digits))
        en_word = {"ខេត្ត": "Province", "ស្រុក": "District", "ក្រុង": "Municipality", "ខណ្ឌ": "Khan",
                   "ឃុំ": "Commune", "សង្កាត់": "Sangkat"}
        if units:
            parts = []
            for u in reversed(units):
                if u.get("kmt") == "រាជធានី":
                    parts.append(u.get("en", ""))
                else:
                    parts.append(("%s %s" % (u.get("en", ""), en_word.get(u.get("kmt"), ""))).strip())
            where = " of " + ", ".join(parts)
        elif adm:
            where = " of " + (adm.get("country") or "Cambodia")
        else:
            where = (" — " + aoi) if aoi else ""
        return "Land use map%s, %d" % (where, year)

    @staticmethod
    def _clean_legend(lg, nl):
        """Hide the raster band line ("Band 1: class (Gray)") and the 'Unclassified' (0) class in the legend."""
        try:
            from qgis.core import QgsMapLayerLegendUtils
            from qgis.PyQt.QtCore import Qt
            model = lg.model()
            nodes = model.layerLegendNodes(nl)
            role = E(Qt, "ItemDataRole.DisplayRole")
            drop = {"unclassified", tr("Unclassified").strip().lower(), "មិនបានចាត់ថ្នាក់", "no data", "nodata"}
            keep = []
            for i, n in enumerate(nodes):
                txt = str(n.data(role) or "").strip()
                low = txt.lower()
                if type(n).__name__ == "QgsSimpleLegendNode" or re.match(r"^band \d+", low) or low in drop \
                        or re.match(r"^0\s+(unclassified|មិនបានចាត់ថ្នាក់)$", low):
                    continue
                keep.append(i)
            if keep and len(keep) < len(nodes):
                QgsMapLayerLegendUtils.setLegendNodeOrder(nl, keep)
                model.refreshLayerLegend(nl)
        except Exception:  # noqa: BLE001
            LOG.debug("legend clean-up skipped", exc_info=True)

    # ============================================================ 8 CHANGE
    def build_change(self, P):
        lay = P.section("change", tr("Change detection"), "change").lay
        self.ch_mode = QComboBox()
        self.ch_mode.setObjectName("ch_mode")
        self.ch_mode.addItem(tr("From → to: compare two classified maps"), "post")
        self.ch_mode.addItem(tr("Image differencing (index or band)"), "diff")
        lay.addWidget(self.ch_mode)
        f = QFormLayout()
        self.ch_form = f
        self.ch1, self.ch2 = raster_combo(), raster_combo()
        self.ch1.setObjectName("ch1")
        self.ch2.setObjectName("ch2")
        self.chb1, self.chb2 = self.band_combo("chb1"), self.band_combo("chb2")
        f.addRow(tr("Date 1 (before)"), self.ch1)
        f.addRow(tr("Band"), self.chb1)
        f.addRow(tr("Date 2 (after)"), self.ch2)
        f.addRow(tr("Band "), self.chb2)
        self.ch_k = QDoubleSpinBox()
        self.ch_k.setObjectName("ch_k")
        self.ch_k.setRange(0.1, 5)
        self.ch_k.setValue(1.5)
        f.addRow(tr("Threshold (mean ± k·std)"), self.ch_k)
        lay.addLayout(f)
        lay.addLayout(row(btn(tr("Detect change"), self.run_change, primary=True), "stretch"))
        self.ch_info = QLabel()
        self.ch_info.setWordWrap(True)
        lay.addWidget(self.ch_info)
        self.ch_table = table([""], 120, hidden=True)
        self.ch_table.setToolTip(tr("Rows = date 1 class, columns = date 2 class (ha). Diagonal = no change."))
        lay.addWidget(self.ch_table)
        # ---- from → to report (post-classification only)
        self.ch_post = QWidget()
        pl = QVBoxLayout(self.ch_post)
        pl.setContentsMargins(0, 0, 0, 0)
        sub(pl, tr("Gains and losses per class"))
        self.ch_gl = table([tr("Class"), tr("Date 1 (ha)"), tr("Date 2 (ha)"), tr("Gain"), tr("Loss"), tr("Net")],
                           110, hidden=True)
        pl.addWidget(self.ch_gl)
        sub(pl, tr("Largest changes (from → to)"))
        self.ch_tr = table([tr("From"), tr("To"), tr("Area (ha)"), tr("% of changed")], 110, hidden=True)
        pl.addWidget(self.ch_tr)
        pl.addLayout(row(btn("🌊 " + tr("Sankey diagram"), self.open_sankey, primary=True),
                         btn(tr("Area: date 1 vs date 2"), self.chart_change_areas),
                         btn(tr("Gains / losses chart"), self.chart_change), btn(tr("Export CSV"), self.export_change)))
        self.ch_sk_only = QCheckBox(tr("Sankey: changed areas only (hide 'no change')"))
        self.ch_sk_only.setObjectName("ch_sk_only")
        pl.addWidget(self.ch_sk_only)
        sub(pl, tr("Map one transition"))
        self.ch_from, self.ch_to = QComboBox(), QComboBox()
        pl.addLayout(row(self.ch_from, QLabel("→"), self.ch_to))
        pl.addLayout(row(btn(tr("Map this change"), self.map_transition, primary=True), "stretch"))
        self.ch_post.setVisible(False)
        lay.addWidget(self.ch_post)
        self.ch1.layerChanged.connect(lambda lyr: self.fill_bands(lyr, [self.chb1]))
        self.ch2.layerChanged.connect(lambda lyr: self.fill_bands(lyr, [self.chb2]))
        self.ch_mode.currentIndexChanged.connect(self.on_ch_mode)
        self.on_ch_mode()

    def on_ch_mode(self):
        diff = self.ch_mode.currentData() == "diff"
        for w in (self.chb1, self.chb2, self.ch_k):
            w.setVisible(diff)
            lab = self.ch_form.labelForField(w)
            if lab is not None:
                lab.setVisible(diff)
        for w, t in ((self.ch1, ("Date 1 (before)", "Classified map — date 1")),
                     (self.ch2, ("Date 2 (after)", "Classified map — date 2"))):
            lab = self.ch_form.labelForField(w)
            if lab is not None:
                lab.setText(tr(t[0] if diff else t[1]))
        self.ch_post.setVisible(not diff and bool(self.session.get("change", {}).get("cm")))

    def render_change(self):
        ch = self.session.get("change") or {}
        if not ch.get("cm"):
            return
        names = {c[0]: tr(c[1]) for c in self.classes()}
        labs, cm, pa = ch["labels"], np.array(ch["cm"], "float64"), ch["pixel_area"] / 1e4
        ha = cm * pa
        lab = [str(names.get(v, v)) for v in labs]
        self.ch_table.setColumnCount(len(labs) + 1)
        self.ch_table.setHorizontalHeaderLabels([tr("From \\ To (ha)")] + lab)
        fill(self.ch_table, [[lab[i]] + [float(x) for x in r] for i, r in enumerate(ha)], "%.1f")
        d1, d2, same = ha.sum(1), ha.sum(0), np.diag(ha)
        fill(self.ch_gl, [[lab[i], float(d1[i]), float(d2[i]), float(d2[i] - same[i]), float(d1[i] - same[i]),
                           float(d2[i] - d1[i])] for i in range(len(labs))], "%.1f")
        tot = float(ha.sum() - same.sum()) or 1.0
        trs = sorted(((ha[i, j], i, j) for i in range(len(labs)) for j in range(len(labs)) if i != j and ha[i, j] > 0),
                     reverse=True)
        fill(self.ch_tr, [[lab[i], lab[j], float(a), 100.0 * a / tot] for a, i, j in trs[:15]], "%.1f")
        for cb in (self.ch_from, self.ch_to):
            cur = cb.currentData()
            cb.clear()
            cb.addItem(tr("any class"), None)
            for v, n in zip(labs, lab):
                cb.addItem("%s  %s" % (v, n), v)
            if cur is not None and cb.findData(cur) >= 0:
                cb.setCurrentIndex(cb.findData(cur))
        if trs and self.ch_from.currentData() is None and self.ch_to.currentData() is None:
            self.ch_from.setCurrentIndex(self.ch_from.findData(labs[trs[0][1]]))
            self.ch_to.setCurrentIndex(self.ch_to.findData(labs[trs[0][2]]))
        self.ch_post.setVisible(self.ch_mode.currentData() == "post")

    def _change_dates(self):
        ch = self.session.get("change") or {}
        out = []
        for k, dflt in (("name1", "Date 1"), ("name2", "Date 2")):
            m = re.search(r"(19|20)\d\d", ch.get(k, "") or "")
            out.append(m.group(0) if m else tr(dflt))
        if out[0] == out[1]:
            out = [tr("Date 1"), tr("Date 2")]
        return out

    def _change_ok(self, need="cm"):
        """The last from → to result, or None when it is missing or was made from raw images (codes ≥ 1000)."""
        ch = self.session.get("change") or {}
        if not ch.get(need):
            self.msg(tr("Run Detect change first."), "warn")
            return None
        labs = [int(v) for v in ch.get("labels") or []]
        if labs and (max(labs) >= 1000 or len(labs) > 255):
            self.session.pop("change", None)
            self.msg(tr("This change result was made from two images, not two classified maps, so it has no "
                        "from → to classes. Classify both dates, then press Detect change again."), "warn")
            return None
        return ch

    def open_sankey(self):
        """Sankey diagram of the from → to flows (builder from the GEE LULC Toolkit; works offline)."""
        ch = self._change_ok("cm")
        if ch is None:
            return
        from . import sankey
        cls = {c[0]: (tr(c[1]), c[2]) for c in self.classes()}
        defs = [(v, cls.get(v, (str(v),))[0], cls.get(v, (0, rio.PALETTE[i % len(rio.PALETTE)]))[1])
                for i, v in enumerate(ch["labels"])]
        ha = np.array(ch["cm"], "float64") * ch["pixel_area"] / 1e4
        if self.ch_sk_only.isChecked():
            np.fill_diagonal(ha, 0.0)
        tot, chg = float(np.array(ch["cm"]).sum() * ch["pixel_area"] / 1e4), float(ha.sum() - np.trace(ha))
        d1, d2 = self._change_dates()
        aoi = self.session.get("aoi_label", "")
        path = os.path.join(self.out_dir(), "sankey_%s_%s.html" % (re.sub(r"\W+", "_", d1), re.sub(r"\W+", "_", d2)))
        sankey.write_sankey_html(ha.tolist(), defs, d1, d2, path=path,
                                 title="%s %s → %s%s" % (tr("Land-cover change"), d1, d2, (" — " + aoi) if aoi else ""),
                                 subtitle=tr("%s ha total · %s ha changed (%.1f%%)") % (
                                     "{:,.0f}".format(tot), "{:,.0f}".format(chg), 100.0 * chg / (tot or 1)),
                                 open_browser=False)
        from qgis.PyQt.QtCore import QUrl
        from qgis.PyQt.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        self.msg(tr("Saved %s") % path, "ok")

    def chart_change_areas(self):
        ch = self._change_ok("cm")
        if ch is None:
            return
        names = {c[0]: tr(c[1]) for c in self.classes()}
        ha = np.array(ch["cm"], "float64") * ch["pixel_area"] / 1e4
        d1, d2 = self._change_dates()
        plots.plot_grouped(tr("Class area (ha)"), [names.get(v, str(v)) for v in ch["labels"]],
                           ha.sum(1).tolist(), ha.sum(0).tolist(), d1, d2, "ha", self)

    def chart_change(self):
        ch = self._change_ok("cm")
        if ch is None:
            return
        names = {c[0]: (tr(c[1]), c[2]) for c in self.classes()}
        ha = np.array(ch["cm"], "float64") * ch["pixel_area"] / 1e4
        net = ha.sum(0) - ha.sum(1)
        labs = [names.get(v, (str(v),))[0] for v in ch["labels"]]
        cols = ["#1a9641" if x >= 0 else "#d7191c" for x in net]
        plots.plot_bars(tr("Net change per class (ha)"), labs, [float(x) for x in net], cols, "ha", self)

    def export_change(self):
        ch = self._change_ok("cm")
        if ch is None:
            return
        fn, _ = QFileDialog.getSaveFileName(self, tr("Export CSV"), os.path.join(self.out_dir(), "change_from_to.csv"),
                                            "CSV (*.csv)")
        if not fn:
            return
        names = {c[0]: c[1] for c in self.classes()}
        labs = [str(names.get(v, v)) for v in ch["labels"]]
        ha = np.array(ch["cm"], "float64") * ch["pixel_area"] / 1e4
        with open(fn, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["from\\to (ha)"] + labs + ["total_date1"])
            for i, r in enumerate(ha):
                w.writerow([labs[i]] + ["%.3f" % x for x in r] + ["%.3f" % r.sum()])
            w.writerow(["total_date2"] + ["%.3f" % x for x in ha.sum(0)] + ["%.3f" % ha.sum()])
            w.writerow([])
            w.writerow(["class", "date1_ha", "date2_ha", "gain_ha", "loss_ha", "net_ha"])
            for i, lab in enumerate(labs):
                d = ha[i, i]
                w.writerow([lab, ha[i].sum(), ha[:, i].sum(), ha[:, i].sum() - d, ha[i].sum() - d,
                            ha[:, i].sum() - ha[i].sum()])
        self.msg(tr("Saved %s") % fn, "ok")

    def map_transition(self):
        ch = self._change_ok("path")
        if ch is None:
            return
        a, b = self.ch_from.currentData(), self.ch_to.currentData()
        from osgeo import gdal
        info = rio.RasterInfo(ch["path"])
        code = np.nan_to_num(rio.read_band(ch["path"], 1)).astype("int64")
        fr, to = code // 1000, code % 1000
        m = (code > 0) & (fr != to)
        if a is not None:
            m &= fr == a
        if b is not None:
            m &= to == b
        names = {c[0]: tr(c[1]) for c in self.classes()}   # class names in the current language
        tag = "%s → %s" % (names.get(a, tr("any")) if a is not None else tr("any"),
                          names.get(b, tr("any")) if b is not None else tr("any"))
        out = os.path.join(self.out_dir(), "transition_%s_%s.tif" % (a if a is not None else "any",
                                                                     b if b is not None else "any"))
        rio.write_array(out, m.astype("uint8"), info, gdal.GDT_Byte, 0)
        col = next((c[2] for c in self.classes() if c[0] == b), "#e31a1c")
        lyr = rio.add_class_layer(out, self.name("Change", " " + tag), [(1, "%s → %s", col,
                                  [names.get(a, tr("any class")) if a is not None else tr("any class"),
                                   names.get(b, tr("any class")) if b is not None else tr("any class")])], tr(GROUP))
        self.tag(lyr, "Change", " " + tag)
        self.msg(tr("%s: %.1f ha") % (tag, m.sum() * info.pixel_area / 1e4), "ok")

    @staticmethod
    def _layer_date(lyr):
        """YYYY-MM-DD from RSLAB_START metadata or the layer/file name, for ordering dates."""
        info = layer_info(lyr)
        if info is not None and info.meta.get("RSLAB_START"):
            return info.meta["RSLAB_START"]
        m = re.search(r"(19|20)\d{2}-?\d{2}-?\d{2}", (lyr.name() if lyr else "") + " " + (layer_path(lyr) or ""))
        return m.group(0).replace("-", "") if m else None

    @staticmethod
    def _is_class_map(lyr):
        """A classified map: one band, whole numbers, few distinct values (checked on a thumbnail)."""
        info = layer_info(lyr)
        if info is None or info.count != 1:
            return False
        from osgeo import gdal
        ds = gdal.Open(layer_path(lyr))
        b = ds.GetRasterBand(1)
        w = min(400, ds.RasterXSize)
        h = max(1, int(ds.RasterYSize * w / max(1, ds.RasterXSize)))
        a = b.ReadAsArray(0, 0, ds.RasterXSize, ds.RasterYSize, w, h).astype("float64")
        nd = b.GetNoDataValue()
        a = a[np.isfinite(a)]
        if nd is not None:
            a = a[a != nd]
        if a.size == 0:
            return False
        return bool(np.all(a == np.round(a)) and np.unique(a).size <= 255 and a.max() < 1000)

    def run_change(self):
        l1, l2 = self.ch1.currentLayer(), self.ch2.currentLayer()
        if l1 is None or l2 is None:
            self.msg(tr("Choose two images."), "warn")
            return
        mode = self.ch_mode.currentData()
        if mode == "post":
            bad = [n for n, lyr in ((tr("Date 1"), l1), (tr("Date 2"), l2)) if not self._is_class_map(lyr)]
            if bad:
                why = tr("%s is an image, not a classified map. From → to needs two classified maps: classify each "
                         "date first (3 Classify › Supervised — classify › 'Also classify another date'), or choose "
                         "Image differencing for an index or band.") % " & ".join(bad)
                self.ch_info.setText("<span style='color:#c0392b'>%s</span>" % why)
                self.msg(why, "warn")
                self.session.pop("change", None)
                return
        keys = {c[0]: c[1] for c in self.classes()}
        if mode == "diff":
            def done(ok, res, err):
                if not ok:
                    self.msg(err, "err")
                    return
                self.tag(rio.add_single_layer(res["diff"], self.name("Difference"), "RdBu", None, None, tr(GROUP)),
                         "Difference")
                cl = [(1, "Decrease", "#d7191c"), (2, "No change", "#f0f0f0"), (3, "Increase", "#1a9641")]
                self.tag(rio.add_class_layer(res["cls"], self.name("Change"), cl, tr(GROUP)), "Change")
                self.ch_post.setVisible(False)
                lab = {1: tr("Decrease"), 2: tr("No change"), 3: tr("Increase")}
                self.ch_table.setColumnCount(4)
                self.ch_table.setHorizontalHeaderLabels([tr("Class"), tr("Pixels"), tr("Area (ha)"), "%"])
                fill(self.ch_table, [[lab.get(v, v), n, a, p] for v, n, a, p in res["areas"]], "%.2f")
                s = tr("Thresholds: decrease < %.4f, increase > %.4f") % (res["lo"], res["hi"])
                self.ch_info.setText(s)
                self.session["change"] = {"summary": s + "; " + "; ".join("%s %.1f ha" % (lab.get(v, v), a)
                                                                          for v, _, a, _ in res["areas"])}
                self.msg(tr("Change map created."), "ok")
            self._task(tr("Change detection"), procs.change_difference,
                       (layer_path(l1), self.chb1.currentData() or 1, layer_path(l2), self.chb2.currentData() or 1,
                       self.ch_k.value(), self.out_dir()), on_done=done)
        else:
            def done(ok, res, err):
                if not ok:
                    self.msg(err, "err")
                    return
                cl = []
                rnd = random.Random(1)  # noqa: S311  # nosec B311 - sampling, not security
                for code in res["codes"]:
                    a, b = divmod(code, 1000)
                    col = "#e8e8e8" if a == b else "#%06x" % rnd.randint(0x202020, 0xe0e0e0)
                    cl.append((code, "%s → %s", col, [keys.get(a, str(a)), keys.get(b, str(b))]))
                self.tag(rio.add_class_layer(res["path"], self.name("From–to change"), cl, tr(GROUP)), "From–to change")
                s = tr("Changed area: %.1f ha") % res["changed_ha"]
                self.ch_info.setText(s)
                self.session["change"] = {"summary": s, "cm": res["cm"], "labels": res["labels"],
                                          "pixel_area": res["pixel_area"], "path": res["path"],
                                          "name1": l1.name(), "name2": l2.name()}
                self.render_change()
                self.msg(s, "ok")
            self._task(tr("Change detection"), procs.change_postclass, (layer_path(l1), layer_path(l2), self.out_dir()),
                       on_done=done)

    # ============================================================ more datasets (generated LEE scripts)
    DATASET_CHOICES = [
        ("dem", "Elevation — Copernicus DEM 30 m (+ hillshade, slope)"),
        ("nasadem", "Elevation — NASADEM 30 m"),
        ("worldcover", "Land cover — ESA WorldCover 10 m (2020 or 2021)"),
        ("lulc", "Land cover — Esri / Impact Observatory annual 10 m (year)"),
        ("water", "Surface water occurrence 1984–2021 — JRC 30 m"),
        ("modis", "MODIS NDVI 250 m — median of the dates above"),
    ]

    def _dataset_script(self, k):
        d0, d1 = self.d0.date().toString("yyyy-MM-dd"), self.d1.date().toString("yyyy-MM-dd")
        if k == "dem":
            return ('dem = lee.Image.load("dem")\nMap.addLayer(dem, {"palette": "Spectral"}, "Elevation (m)")\n'
                    'Map.addLayer(dem.hillshade(), {}, "Hillshade")\n'
                    'Map.addLayer(dem.slope(), {"min": 0, "max": 30, "palette": "YlOrRd"}, "Slope (°)")\n')
        if k == "nasadem":
            return 'dem = lee.Image.load("nasadem")\nMap.addLayer(dem, {"palette": "Spectral"}, "NASADEM (m)")\n'
        if k == "worldcover":
            # ESA WorldCover exists for 2020 (v100) and 2021 (v200) only
            want = self.ds_year.value() if hasattr(self, "ds_year") else 2021
            y = 2020 if want <= 2020 else 2021
            if want not in (2020, 2021):
                self.msg(tr("ESA WorldCover exists only for 2020 and 2021 — using %d. For other years choose "
                            "'Esri / Impact Observatory annual' land cover.") % y, "warn")
            return ('wc = lee.Image.load("worldcover", %d)\nMap.addLayer(wc, {}, "ESA WorldCover %d")\n'
                    'print(wc.classAreas())\nChart.bars(wc.classAreas(), "WorldCover %d (ha)", "ha")\n' % (y, y, y))
        if k == "lulc":
            y = self.ds_year.value()
            return ('lc = lee.Image.load("lulc-annual", %d)\nMap.addLayer(lc, {}, "Land cover %d")\n'
                    'print(lc.classAreas())\nChart.bars(lc.classAreas(), "Land cover %d (ha)", "ha")\n' % (y, y, y))
        if k == "water":
            return ('occ = lee.Image.load("surface-water", bands="occurrence")\n'
                    'Map.addLayer(occ, {"min": 0, "max": 100, "palette": "Blues"}, "Water occurrence (%)")\n')
        return ('lee.config(scale=250)\nm = lee.ImageCollection("modis-ndvi").filterDate("%s", "%s").select("NDVI").median()\n'
                'Map.addLayer(m, {"min": 0, "max": 0.9, "palette": "RdYlGn"}, "MODIS NDVI median")\n' % (d0, d1))

    def add_dataset(self, as_script=False):
        code = self._dataset_script(self.ds.currentData())
        if as_script:
            self.code.setPlainText(code)
            self.tabs.setCurrentWidget(self.script_page)
            return
        self.run_script(code)

    # ============================================================ 9 SCRIPT (LEE — local Earth Engine)
    def build_script(self, P):
        lay = P.lay
        hdr = QLabel("<b>LEE — %s</b> · <small>%s</small>" % (
            tr("Local Earth Engine"), tr("Earth-Engine-style scripts that run on your computer with free data — no login.")))
        hdr.setWordWrap(True)
        hdr.setStyleSheet("background:#eef5fb;border-left:4px solid #1f6fb2;padding:4px")
        lay.addWidget(hdr)
        from qgis.PyQt.QtGui import QFont
        from .lee_examples import EXAMPLES
        self.examples = QComboBox()
        self.examples.setObjectName("examples")
        self.examples.addItem(tr("— examples —"), None)
        for t, code in EXAMPLES:
            self.examples.addItem(tr(t), code)
        self.examples.currentIndexChanged.connect(
            lambda i: self.examples.currentData() and self.code.setPlainText(self.examples.currentData()))
        lay.addWidget(self.examples)
        lay.addLayout(row(btn(tr("Open…"), self.open_script), btn(tr("Save…"), self.save_script),
                          btn(tr("API reference"), self.api_help)))
        self.code = QPlainTextEdit()
        self.code.setObjectName("code")
        f = QFont("Menlo")
        f.setStyleHint(E(QFont, "StyleHint.Monospace"))
        f.setPointSize(11)
        self.code.setFont(f)
        self.code.setMinimumHeight(220)
        self.code.setLineWrapMode(E(QPlainTextEdit, "LineWrapMode.NoWrap"))
        self.code.setPlainText(EXAMPLES[0][1])
        lay.addWidget(self.code)
        self.btn_run = btn(tr("Run"), lambda: self.run_script(), primary=True)
        self.btn_stop = btn(tr("Stop"), self.stop_script)
        self.btn_stop.setEnabled(False)
        lay.addLayout(row(self.btn_run, self.btn_stop))
        self.sc_prog = QProgressBar()
        lay.addWidget(self.sc_prog)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(f)
        self.out.setMinimumHeight(110)
        self.out.setPlaceholderText(tr("Output"))
        lay.addWidget(self.out)
        self.lee_use = QWidget()
        lu = QVBoxLayout(self.lee_use)
        lu.setContentsMargins(0, 4, 0, 0)
        sub(lu, tr("Use a result in the other tabs"))
        self.lee_layers = QComboBox()
        self.lee_layers.setObjectName("lee_layers")
        lu.addWidget(self.lee_layers)
        lu.addLayout(row(btn("→ " + tr("2 Enhance"), lambda: self.send_lee("enhance")),
                         btn("→ " + tr("3 Classify"), lambda: self.send_lee("classify")),
                         btn("→ " + tr("Accuracy / clean-up"), lambda: self.send_lee("classmap")),
                         btn("→ " + tr("Change: date 1"), lambda: self.send_lee("ch1")),
                         btn("→ " + tr("Change: date 2"), lambda: self.send_lee("ch2"))))
        self.lee_use.setVisible(False)
        lay.addWidget(self.lee_use)
        self._script_task = None

    def open_script(self):
        fn, _ = QFileDialog.getOpenFileName(self, tr("Open script"), self.out_dir(), "Python (*.py)")
        if fn:
            with open(fn, encoding="utf-8") as fh:
                self.code.setPlainText(fh.read())

    def save_script(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Save script"), os.path.join(self.out_dir(), "lee_script.py"),
                                            "Python (*.py)")
        if fn:
            with open(fn, "w", encoding="utf-8") as fh:
                fh.write(self.code.toPlainText())

    def api_help(self):
        from . import lee
        txt = [lee.__doc__.strip(), "", "Datasets:", lee.datasets(), "", "Image methods:"]
        for n in sorted(dir(lee.Image)):
            if not n.startswith("_"):
                doc = (getattr(lee.Image, n).__doc__ or "").strip().split("\n")[0]
                txt.append("  img.%s  %s" % (n, doc))
        txt += ["", "ImageCollection methods:"]
        for n in sorted(dir(lee.ImageCollection)):
            if not n.startswith("_"):
                doc = (getattr(lee.ImageCollection, n).__doc__ or "").strip().split("\n")[0]
                txt.append("  col.%s  %s" % (n, doc))
        txt += ["", "Map.addLayer(img, vis, name) · Chart.series([(date, value)], title) · Chart.bars({k: v}, title)",
                "lee.config(scale=30) · lee.aoi() · print(...)"]
        self.out.setPlainText("\n".join(txt))

    def stop_script(self):
        if self._script_task is not None:
            try:
                self._script_task.cancel()
            except RuntimeError:
                LOG.debug("ignored error", exc_info=True)

    def run_script(self, code=None, switch=True):
        from . import lee
        code = code if code is not None else self.code.toPlainText()
        if self.aoi_geom is None:
            self.msg(tr("Set an AOI first."), "warn")
            self.go("aoi")
            return
        geom = QgsGeometry(self.aoi_geom) if self.aoi_geom is not None else None
        out_dir, workers = self.out_dir(), self.par.value()
        lines = []
        self.out.setPlainText(tr("Running…"))
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)

        def job(task):
            return lee.run(code, geom, out_dir, task, lines.append, workers)

        def done(ok, res, err):
            self._script_task = None
            P = self._live()                     # the panel on screen (a rebuilt one if the language changed)
            P._script_task = None
            for pn in {id(self): self, id(P): P}.values():
                try:
                    pn.btn_run.setEnabled(True)
                    pn.btn_stop.setEnabled(False)
                except RuntimeError:
                    LOG.debug("ignored error", exc_info=True)
            P.out.setPlainText("\n".join(lines))
            if not ok or not res:
                P.out.appendPlainText("\n" + tr("Error:") + " " + (err or tr("cancelled")))
                P.msg(tr("Script failed: %s") % (err or tr("cancelled"))[:200], "err")
                return
            P._show_script_results(res)
            P.out.appendPlainText("\n" + tr("Finished in %.0f s") % res["seconds"])
            P.session.setdefault("sources", [])
            for s_ in ("LEE (local) — data from Microsoft Planetary Computer / Earth Search STAC catalogues",):
                if s_ not in P.session["sources"]:
                    P.session["sources"].append(s_)
        t = self._task(tr("Running LEE script"), job, on_done=done)
        self._bind_progress(t, "sc_prog")
        self._script_task = t

    def send_lee(self, target):
        """Send a LEE output layer to the image boxes of another tab and open that section."""
        lyr = QgsProject.instance().mapLayer(self.lee_layers.currentData() or "")
        if lyr is None:
            return
        if target == "enhance":
            for cb in (self.c_raster, self.i_raster, self.f_raster):
                cb.setLayer(lyr)
            self.go("composite")
        elif target == "classify":
            for cb in (self.u_raster, self.s_raster):
                cb.setLayer(lyr)
            self.go("unsup")
        elif target == "classmap":
            self.a_class.setLayer(lyr)
            self.v_raster.setLayer(lyr)
            self.go("accuracy")
        else:
            (self.ch1 if target == "ch1" else self.ch2).setLayer(lyr)
            self.go("change")
        self.msg(tr("%s is ready to use.") % lyr.name(), "ok")

    def _show_script_results(self, res):
        group = tr(GROUP) + " — " + tr("Script")
        added = []
        for L in res["layers"]:
            vis = L["vis"]
            if L["kind"] == "rgb":
                lyr = rio.add_rgb_layer(L["path"], L["name"], (1, 2, 3), "clip", group)
                if lyr is not None and "min" in vis and "max" in vis:
                    rio.set_rgb_minmax(lyr, vis["min"], vis["max"])
            elif L["kind"] == "class":
                lyr = rio.add_class_layer(L["path"], L["name"], L["legend"], group)
            elif vis.get("palette"):
                lyr = rio.add_single_layer(L["path"], L["name"], vis["palette"], vis.get("min"), vis.get("max"), group)
            else:
                lyr = rio.add_gray_layer(L["path"], L["name"], group)
            if lyr is not None and getattr(self, "_wc_wait", False) and "worldcover" in L["name"].lower():
                self.wc_layer.setLayer(lyr)
                self._wc_wait = False
                self.msg(tr("WorldCover ready — now press 'Make training points'."), "ok")
                continue
            if lyr is not None:
                added.append(lyr)
                boxes = (self.a_class, self.v_raster, self.ch1, self.ch2) if L["kind"] == "class" else \
                    (self.c_raster, self.i_raster, self.f_raster, self.u_raster, self.s_raster)
                for cb in boxes:
                    if cb.currentLayer() is None:
                        cb.setLayer(lyr)
                        if cb is self.ch1:       # date 1 taken → next class map goes to date 2
                            break
        if added:
            self.lee_layers.clear()
            for lyr in reversed(added):
                self.lee_layers.addItem(lyr.name(), lyr.id())
            self.lee_use.setVisible(True)
        for c in res["charts"]:
            if c["kind"] == "series" and c["data"]:
                plots.plot_series(c["title"], [d for d, _ in c["data"]], [v for _, v in c["data"]], c["ylabel"], self)
            elif c["kind"] == "bars" and c["data"]:
                items = sorted(c["data"].items(), key=lambda kv: -kv[1])
                plots.plot_bars(tr(c["title"]), [tr(str(k)) for k, _ in items], [v for _, v in items], None,
                                c["ylabel"], self)

    # ============================================================ language, state, help, report
    def on_lang(self):
        lang = self.lang.currentData()
        if lang != language():
            set_language(lang)
            self.plugin.rebuild_panel()

    def get_state(self):
        st = {}
        for w in self.findChildren(QWidget):
            n = w.objectName()
            if not n or n.startswith("qt_"):
                continue
            try:
                if isinstance(w, QgsMapLayerComboBox):
                    st[n] = w.currentLayer().id() if w.currentLayer() else None
                elif isinstance(w, QgsFieldComboBox):
                    st[n] = w.currentField()
                elif isinstance(w, QgsFileWidget):
                    st[n] = w.filePath()
                elif isinstance(w, QComboBox):
                    st[n] = w.currentIndex()
                elif isinstance(w, QLineEdit):
                    st[n] = w.text()
                elif isinstance(w, QPlainTextEdit) and n == "code":
                    st[n] = w.toPlainText()
                elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                    st[n] = w.value()
                elif isinstance(w, QCheckBox):
                    st[n] = w.isChecked()
                elif isinstance(w, QDateEdit):
                    st[n] = w.date().toString("yyyy-MM-dd")
                elif isinstance(w, QTabWidget):
                    st[n] = w.currentIndex()
                elif isinstance(w, QAbstractButton) and w.isCheckable():
                    st[n] = w.isChecked()
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
        st["_bands"] = [self.bands.item(i).checkState() == CHECKED for i in range(self.bands.count())]
        st["_scenes"] = [[self.scenes.item(r, c).text() if self.scenes.item(r, c) else ""
                          for c in range(self.scenes.columnCount())] for r in range(self.scenes.rowCount())]
        st["_stac"] = self.stac_scenes
        st["_local"] = [d["path"] for d in self.local_items]
        st["_local_use"] = [self.local_table.item(r, 0).checkState() == CHECKED
                            for r in range(self.local_table.rowCount()) if self.local_table.item(r, 0)]
        return st

    def set_state(self, st):
        order = ["src", "sensor", "cb_country", "aoi_src"]  # these rebuild other widgets, restore first
        self._pending_admin = [st.get("cb_prov", -1), st.get("cb_dist", -1), st.get("cb_comm", -1)]
        widgets = {w.objectName(): w for w in self.findChildren(QWidget) if w.objectName()}
        keys = [k for k in order if k in st] + [k for k in st if k not in order]
        keys.sort(key=lambda k: 1 if (k.startswith("sec_") and st.get(k)) else 0)   # open sections last
        for n in keys:
            w = widgets.get(n)
            v = st[n]
            if w is None or v is None or n in ("_lang", "_mode"):
                continue
            try:
                if isinstance(w, QgsMapLayerComboBox):
                    lyr = QgsProject.instance().mapLayer(v)
                    if lyr:
                        w.setLayer(lyr)
                elif isinstance(w, QgsFieldComboBox):
                    w.setField(v)
                elif isinstance(w, QgsFileWidget):
                    w.setFilePath(v)
                elif isinstance(w, QComboBox):
                    if 0 <= v < w.count():
                        w.setCurrentIndex(v)
                elif isinstance(w, QLineEdit):
                    w.setText(v)
                elif isinstance(w, QPlainTextEdit) and n == "code":
                    w.setPlainText(v)
                elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                    w.setValue(v)
                elif isinstance(w, QCheckBox):
                    w.setChecked(v)
                elif isinstance(w, QDateEdit):
                    w.setDate(QDate.fromString(v, "yyyy-MM-dd"))
                elif isinstance(w, QTabWidget):
                    w.setCurrentIndex(v)
                elif isinstance(w, QAbstractButton) and w.isCheckable():
                    w.setChecked(bool(v))
            except Exception:  # noqa: BLE001
                LOG.debug("ignored error", exc_info=True)
        for i, on in enumerate(st.get("_bands", [])):
            if i < self.bands.count():
                self.bands.item(i).setCheckState(CHECKED if on else UNCHECKED)
        if st.get("_scenes"):
            fill(self.scenes, st["_scenes"])
        self.stac_scenes = st.get("_stac")
        if st.get("_local"):
            self._local_plan(st["_local"])
            for r, on in enumerate(st.get("_local_use", [])):
                if self.local_table.item(r, 0):
                    self.local_table.item(r, 0).setCheckState(CHECKED if on else UNCHECKED)
        adm = self.session.get("aoi_admin")
        if adm:
            self.session["aoi_label"] = adm["km"] if (language() == "km" and adm.get("km")) else adm["en"]
        if self.session.get("aoi_geom") is not None:
            self.apply_aoi_crs()
            self.aoi_lab.setText("<b>%s</b> — %.1f km²" % (self.session.get("aoi_label", ""),
                                                           self.session.get("aoi_km2", 0)))
        self.apply_mode()

    def rerender(self):
        self.render_pca()
        self.render_unsup()
        self.render_sup()
        self.render_accuracy()
        self.render_change()
        if self.session.get("indices"):
            fill(self.idx_res, self.session["indices"])
        if self.admin is not None:
            idx = getattr(self, "_pending_admin", None) or \
                [cb.currentIndex() for cb in (self.cb_prov, self.cb_dist, self.cb_comm)]
            self._pending_admin = None
            self.fill_prov()       # re-label the units in the new language, keep the selection
            for cb, i, nxt in ((self.cb_prov, idx[0], self.on_prov), (self.cb_dist, idx[1], self.on_dist),
                               (self.cb_comm, idx[2], None)):
                if 0 <= i < cb.count():
                    cb.blockSignals(True)
                    cb.setCurrentIndex(i)
                    cb.blockSignals(False)
                    if nxt:
                        nxt()
            if getattr(self.admin, "describe", None):
                self.admin_lab.setText("<small>%s<br>%s</small>" % (self.admin.name, self.admin.describe()))

    def show_help(self):
        path = os.path.join(HERE, "help", "index_%s.html" % language())
        if not os.path.exists(path):
            path = os.path.join(HERE, "help", "index_en.html")
        from qgis.PyQt.QtCore import QUrl
        from qgis.PyQt.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def export_report(self):
        fn, _ = QFileDialog.getSaveFileName(self, tr("Save PDF report"),
                                            os.path.join(self.out_dir(), "RS_lab_report_%s.pdf" % language()), "PDF (*.pdf)")
        if not fn:
            return
        from . import basemaps as bmod
        cat = {b["id"]: b for b in bmod.catalogue()}
        for lyr in QgsProject.instance().mapLayers().values():   # basemap attribution in the report
            bid = lyr.customProperty("rslab_basemap")
            if bid in cat:
                txt = "%s — %s" % (cat[bid]["name"], cat[bid]["attribution"])
                self.session.setdefault("sources", [])
                if txt not in self.session["sources"]:
                    self.session["sources"].append(txt)
        try:
            cl = [(v, tr(n), c) for v, n, c in self.classes()]
            report.export_pdf(fn, self.session, self.canvas, cl)
            self.msg(tr("Saved %s") % fn, "ok")
            from qgis.PyQt.QtCore import QUrl
            from qgis.PyQt.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(fn))
        except Exception as e:  # noqa: BLE001
            self.msg(str(e), "err")

    def cleanup(self):
        self._watch_aoi_selection(None)
        prj = QgsProject.instance()
        for sig, slot in ((prj.layersAdded, self._on_layers_added), (prj.layersRemoved, self._fs_refresh_soon)):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        if getattr(self, "lb_marker", None) is not None:
            try:
                self.canvas.scene().removeItem(self.lb_marker)
            except RuntimeError:
                LOG.debug("ignored error", exc_info=True)
            self.lb_marker = None
        for t in (self.rect_tool, self.profile_tool, getattr(self, "wand_tool", None)):
            if t is not None and self.canvas.mapTool() is t:
                self.canvas.unsetMapTool(t)
