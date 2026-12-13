"""Terrain Tile Prep dock: pick an area anywhere on Earth, choose the tile
grid and data sources, and build everything the Blender add-on needs."""

import json
import math
import os

from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
    QgsFeature, QgsFillSymbol, QgsGeometry, QgsHillshadeRenderer, QgsLayerTreeGroup,
    QgsPalLayerSettings, QgsPointXY, QgsProject, QgsProviderRegistry, QgsRasterLayer,
    QgsRectangle, QgsSettings, QgsTextBufferSettings, QgsTextFormat, QgsUnitTypes,
    QgsVectorFileWriter, QgsVectorLayer, QgsVectorLayerSimpleLabeling,
)
from qgis.gui import (
    QgsCollapsibleGroupBox, QgsExtentWidget, QgsFileWidget, QgsMapLayerComboBox,
    QgsProjectionSelectionWidget, QgsRubberBand,
)
from qgis.PyQt.QtCore import Qt, QTimer, QUrl
from qgis.PyQt.QtGui import QColor, QDesktopServices
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from .core import crs as crsmod
from .core import dem as demmod
from .core import fit as fitmod
from .core import gdalutil
from .core import grid as gridmod
from .core import imagery as imgmod
from .core import osm as osmmod
from .core import pipeline
from .task import PrepTask

SETTINGS_KEY = "terrain_tile_prep/state"
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")


def _layer_filter(name):
    """Qgis.LayerFilter in QGIS >= 3.34/4.x, QgsMapLayerProxyModel.Filter before."""
    if hasattr(Qgis, "LayerFilter"):
        return getattr(Qgis.LayerFilter, name)
    from qgis.core import QgsMapLayerProxyModel
    return getattr(QgsMapLayerProxyModel.Filter, name)


def _nice(v):
    """Round a pixel size to 1, 2, 2.5 or 5 x 10^n."""
    if v <= 0:
        return 1.0
    e = math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if m * 10 ** e >= v * 0.999:
            return round(m * 10 ** e, 6)
    return v


def _form():
    f = QFormLayout()
    f.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return f


def _info_label():
    lab = QLabel()
    lab.setWordWrap(True)
    lab.setTextFormat(Qt.TextFormat.RichText)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def _scroll(widget):
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setWidget(widget)
    return sa


class TerrainTilePrepDock(QDockWidget):

    def __init__(self, iface, parent=None):
        super().__init__("Terrain Tile Prep", parent)
        self.setObjectName("TerrainTilePrepDock")
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.task = None
        self._grp = None
        self._img_grp = None
        self._zoomed = False
        self._fit_fresh = False
        self._busy_crs = False
        self._grid = None
        self._target = QgsCoordinateReferenceSystem("EPSG:32613")

        self.rb_tiles = QgsRubberBand(self.canvas, Qgis.GeometryType.Polygon)
        self.rb_tiles.setStrokeColor(QColor(230, 40, 40, 220))
        self.rb_tiles.setFillColor(QColor(230, 40, 40, 18))
        self.rb_tiles.setWidth(2)
        self.rb_aoi = QgsRubberBand(self.canvas, Qgis.GeometryType.Polygon)
        self.rb_aoi.setStrokeColor(QColor(30, 110, 230, 230))
        self.rb_aoi.setFillColor(QColor(0, 0, 0, 0))
        self.rb_aoi.setLineStyle(Qt.PenStyle.DashLine)
        self.rb_aoi.setWidth(2)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.update_preview)

        root = QWidget()
        lay = QVBoxLayout(root)
        lay.setContentsMargins(4, 4, 4, 4)

        top = _form()
        self.name_edit = QLineEdit("Terrain")
        self.name_edit.setToolTip("Used for the project folder and tile names (<name>_RRCC). "
                                  "Digits are dropped so the row/column number stays the tile label.")
        top.addRow("Project name", self.name_edit)
        self.out_dir = QgsFileWidget()
        self.out_dir.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.out_dir.setToolTip("A folder named after the project is made inside this folder.")
        top.addRow("Output folder", self.out_dir)
        lay.addLayout(top)

        self.tabs = QTabWidget()
        self.tabs.addTab(_scroll(self._build_area_tab()), "Area")
        self.tabs.addTab(_scroll(self._build_dem_tab()), "Elevation")
        self.tabs.addTab(_scroll(self._build_imagery_tab()), "Imagery")
        self.tabs.addTab(_scroll(self._build_osm_tab()), "Features")
        self.tabs.addTab(self._build_run_tab(), "Run")
        lay.addWidget(self.tabs, 1)
        self.setWidget(root)
        # Long item texts must not force the dock wide.
        for combo in root.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)

        self._init_extent()
        self.refresh_layer_lists()
        self.load_state()
        self._connect_changes()
        prj = QgsProject.instance()
        prj.layersAdded.connect(self.refresh_layer_lists)
        prj.layersRemoved.connect(self.refresh_layer_lists)
        self.visibilityChanged.connect(self._on_visibility)
        self.schedule_preview()

    # ------------------------------------------------------------------ tabs

    def _build_area_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)

        gb = QgsCollapsibleGroupBox("Area of interest")
        gl = QVBoxLayout(gb)
        self.extent = QgsExtentWidget(None, QgsExtentWidget.WidgetStyle.CondensedStyle)
        gl.addWidget(self.extent)
        h = QHBoxLayout()
        h.addWidget(QLabel("Layer"))
        self.area_layer = QgsMapLayerComboBox()
        self.area_layer.setToolTip("Your DEM (or any layer) to take the area from")
        h.addWidget(self.area_layer, 1)
        b = QPushButton("Use its extent")
        b.clicked.connect(self.use_layer_extent)
        h.addWidget(b)
        gl.addLayout(h)
        h = QHBoxLayout()
        b = QPushButton("Use map view")
        b.clicked.connect(lambda: self.extent.setOutputExtentFromCurrent())
        h.addWidget(b)
        b = QPushButton("Draw on map")
        b.clicked.connect(lambda: self.extent.setOutputExtentFromDrawOnCanvas())
        h.addWidget(b)
        gl.addLayout(h)
        self.aoi_info = _info_label()
        gl.addWidget(self.aoi_info)
        v.addWidget(gb)

        gb = QgsCollapsibleGroupBox("Coordinate system for every output")
        f = _form()
        self.crs_auto = QRadioButton("Automatic: WGS 84 UTM zone of the area")
        self.crs_custom = QRadioButton("Choose:")
        bg = QButtonGroup(gb)
        bg.addButton(self.crs_auto)
        bg.addButton(self.crs_custom)
        self.crs_auto.setChecked(True)
        self.crs_widget = QgsProjectionSelectionWidget()
        self.crs_widget.setCrs(self._target)
        self.crs_widget.setEnabled(False)
        f.addRow(self.crs_auto)
        h = QHBoxLayout()
        h.addWidget(self.crs_custom)
        h.addWidget(self.crs_widget, 1)
        f.addRow(h)
        self.crs_info = _info_label()
        f.addRow(self.crs_info)
        gb.setLayout(f)
        v.addWidget(gb)

        gb = QgsCollapsibleGroupBox("Tiles")
        f = _form()
        self.tile_mode = QComboBox()
        self.tile_mode.addItem("Tile size on the ground", "size")
        self.tile_mode.addItem("Columns × rows (sized to fit the area)", "count")
        f.addRow("Define tiles by", self.tile_mode)
        self.tile_w = QDoubleSpinBox()
        self.tile_w.setRange(10, 500000)
        self.tile_w.setDecimals(1)
        self.tile_w.setSuffix(" m")
        self.tile_w.setValue(2000)
        self.tile_h = QDoubleSpinBox()
        self.tile_h.setRange(10, 500000)
        self.tile_h.setDecimals(1)
        self.tile_h.setSuffix(" m")
        self.tile_h.setValue(2000)
        self.square = QCheckBox("Square")
        self.square.setChecked(True)
        h = QHBoxLayout()
        h.addWidget(self.tile_w)
        h.addWidget(QLabel("x"))
        h.addWidget(self.tile_h)
        h.addWidget(self.square)
        self.size_row = QWidget()
        self.size_row.setLayout(h)
        h.setContentsMargins(0, 0, 0, 0)
        f.addRow("Tile size", self.size_row)
        self.cols = QSpinBox()
        self.cols.setRange(1, 200)
        self.cols.setValue(3)
        self.rows = QSpinBox()
        self.rows.setRange(1, 200)
        self.rows.setValue(3)
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.cols, 1)
        h.addWidget(QLabel("columns ×"))
        h.addWidget(self.rows, 1)
        h.addWidget(QLabel("rows"))
        self.counts_row = QWidget()
        self.counts_row.setLayout(h)
        self.cols_label = QLabel("Grid")
        f.addRow(self.cols_label, self.counts_row)
        self.align = QComboBox()
        self.align.addItem("Centred on the area", gridmod.ALIGN_CENTER)
        self.align.addItem("Start at the area's south-west corner", gridmod.ALIGN_SW)
        self.align.addItem("Snap to round coordinates (multiples of the tile size)", gridmod.ALIGN_SNAP)
        self.align_label = QLabel("Grid position")
        f.addRow(self.align_label, self.align)
        self.edge = QComboBox()
        self.edge.addItem("Cover the whole area (edge tiles reach past it)", gridmod.EDGE_EXTEND)
        self.edge.addItem("Only tiles that fit completely inside the area", gridmod.EDGE_INSIDE)
        self.edge_label = QLabel("Edges")
        f.addRow(self.edge_label, self.edge)
        self.print_w = QDoubleSpinBox()
        self.print_w.setRange(20, 1000)
        self.print_w.setDecimals(0)
        self.print_w.setSuffix(" mm")
        self.print_w.setValue(200)
        self.print_w.setToolTip("Printed width of one tile; the same as Output Width in Blender.")
        f.addRow("Printed tile width", self.print_w)
        self.fit_btn = QPushButton("Fit tiles to DEM")
        self.fit_btn.setToolTip(
            "Uses the raster chosen under Layer above. Sets the area to the largest rectangle that "
            "is completely covered by the DEM's data and the pixel size to the DEM's own. With "
            "'Columns × rows' you get exactly that grid, sized to fit; with 'Tile size' the size is "
            "nudged so a whole number of tiles fills the rectangle.")
        self.fit_btn.clicked.connect(self.fit_to_dem)
        f.addRow(self.fit_btn)
        self.fit_info = _info_label()
        f.addRow(self.fit_info)
        self.show_grid = QCheckBox("Show grid on map")
        self.show_grid.setChecked(True)
        self.add_grid_btn = QPushButton("Add as layer")
        self.add_grid_btn.clicked.connect(self.add_grid_layer)
        h = QHBoxLayout()
        h.addWidget(self.show_grid)
        h.addStretch(1)
        h.addWidget(self.add_grid_btn)
        f.addRow(h)
        gb.setLayout(f)
        v.addWidget(gb)

        self.grid_info = _info_label()
        v.addWidget(self.grid_info)
        v.addStretch(1)
        return w

    def _build_dem_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        f = _form()
        self.dem_source = QComboBox()
        for k, d in demmod.SOURCES.items():
            self.dem_source.addItem(d["label"], k)
        f.addRow("Source", self.dem_source)

        self.dem_layers = QListWidget()
        self.dem_layers.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.dem_layers.setMaximumHeight(140)
        self.dem_layers_label = QLabel("Raster layers in this project (tick the ones to use)")
        self.dem_layers_label.setWordWrap(True)
        f.addRow(self.dem_layers_label)
        f.addRow(self.dem_layers)
        self.dem_files = QgsFileWidget()
        self.dem_files.setStorageMode(QgsFileWidget.StorageMode.GetMultipleFiles)
        self.dem_files.setFilter("Rasters (*.tif *.tiff *.vrt *.img *.asc *.hgt *.dem *.bil *.flt);;All files (*)")
        self.dem_files_label = QLabel("…and/or files")
        f.addRow(self.dem_files_label, self.dem_files)
        self.vert_units = QComboBox()
        self.vert_units.addItem("Same as the source's horizontal units", "auto")
        self.vert_units.addItem("Meters", "m")
        self.vert_units.addItem("US survey feet", "ftus")
        self.vert_units.addItem("International feet", "ft")
        self.vert_units.setToolTip("Elevations are converted so Z uses the same unit as X/Y in the "
                                   "output CRS, which is what the Blender add-on expects.")
        self.vert_units_label = QLabel("Elevation units")
        f.addRow(self.vert_units_label, self.vert_units)

        self.px = QDoubleSpinBox()
        self.px.setRange(0.1, 1000)
        self.px.setDecimals(2)
        self.px.setSuffix(" m")
        self.px.setValue(10)
        self.px_match = QCheckBox("Same as source")
        self.px_match.setChecked(True)
        self.px_match.setToolTip("Keep every bit of the source's detail (its own pixel size). "
                                 "Untick to choose a coarser size for big areas.")
        h = QHBoxLayout()
        h.addWidget(self.px, 1)
        h.addWidget(self.px_match)
        f.addRow("Pixel size", h)
        self.resample = QComboBox()
        for k, lab in (("bilinear", "Bilinear (smooth, recommended)"), ("cubic", "Cubic"),
                       ("average", "Average (best when making it coarser)"), ("near", "Nearest")):
            self.resample.addItem(lab, k)
        f.addRow("Resampling", self.resample)
        self.fill_voids = QCheckBox("Fill holes in the data")
        self.fill_voids.setChecked(True)
        self.fill_voids.setToolTip("Small holes are interpolated. Areas with no data at all "
                                   "(outside coverage) are set to the lowest elevation.")
        f.addRow(self.fill_voids)
        self.flatten = QComboBox()
        self.flatten.addItem("Automatic (Copernicus only)", "auto")
        self.flatten.addItem("Always", "always")
        self.flatten.addItem("Never", "never")
        self.flatten.setToolTip("Copernicus is a surface model, so lakes are bumpy. This sets each "
                                "OpenStreetMap lake to one level (its median height) before the "
                                "tiles are cut. LiDAR DEMs (3DEP) already have flat water.")
        f.addRow("Flatten lakes", self.flatten)
        self.skip_empty = QCheckBox("Skip tiles with no data at all")
        self.skip_empty.setChecked(True)
        f.addRow(self.skip_empty)
        v.addLayout(f)
        self.dem_info = _info_label()
        v.addWidget(self.dem_info)
        v.addStretch(1)
        return w

    def _build_imagery_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.img_enabled = QCheckBox("Download imagery for each tile")
        self.img_enabled.setChecked(True)
        v.addWidget(self.img_enabled)
        f = _form()
        self.img_source = QComboBox()
        for k, d in imgmod.SOURCES.items():
            self.img_source.addItem(d["label"], k)
        f.addRow("Source", self.img_source)
        self.img_url = QLineEdit()
        self.img_url.setPlaceholderText("https://example.com/tiles/{z}/{x}/{y}.jpg")
        self.img_url_label = QLabel("Tile URL")
        f.addRow(self.img_url_label, self.img_url)
        self.img_maxz = QSpinBox()
        self.img_maxz.setRange(1, 23)
        self.img_maxz.setValue(18)
        self.img_maxz.setToolTip("Highest zoom level to request. Lower it if the finest level "
                                 "shows 'no imagery' placeholders in remote areas.")
        self.img_maxz_label = QLabel("Max zoom")
        f.addRow(self.img_maxz_label, self.img_maxz)
        self.img_layer = QgsMapLayerComboBox()
        self.img_layer.setFilters(_layer_filter("RasterLayer"))
        self.img_layer.setAllowEmptyLayer(True)
        self.img_layer_label = QLabel("Layer")
        f.addRow(self.img_layer_label, self.img_layer)
        self.img_px = QSpinBox()
        self.img_px.setRange(512, 16384)
        self.img_px.setSingleStep(256)
        self.img_px.setValue(2048)
        self.img_px.setSuffix(" px")
        self.img_px.setToolTip("Image width per tile. Enter the same number as the add-on's "
                               "Texture Size.")
        self.img_px_auto = QCheckBox("Suggested")
        self.img_px_auto.setChecked(True)
        self.img_px_auto.setToolTip("Enough pixels for what the printer can show, but no more than "
                                    "the imagery source really has.")
        h = QHBoxLayout()
        h.addWidget(self.img_px, 1)
        h.addWidget(self.img_px_auto)
        f.addRow("Pixels per tile", h)
        self.nozzle = QDoubleSpinBox()
        self.nozzle.setRange(0.1, 2.0)
        self.nozzle.setDecimals(2)
        self.nozzle.setSingleStep(0.05)
        self.nozzle.setValue(0.4)
        self.nozzle.setSuffix(" mm")
        self.nozzle.setToolTip("Nozzle / line width. Colour detail finer than about a quarter "
                               "of a line can't be printed.")
        f.addRow("Nozzle width", self.nozzle)
        v.addLayout(f)
        self.img_info = _info_label()
        v.addWidget(self.img_info)
        v.addStretch(1)
        return w

    def _build_osm_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.osm_enabled = QCheckBox("Download OSM features")
        self.osm_enabled.setChecked(True)
        v.addWidget(self.osm_enabled)
        self.osm_checks = {}
        defaults = {"roads": True, "trails": True, "runways": True, "taxiways": True,
                    "water": True, "buildings": True, "streams": True}
        for key, (label, field) in osmmod.LAYERS.items():
            cb = QCheckBox(label.split(" (")[0])
            cb.setToolTip(f"{label}. In Blender: {field}" if field else f"{label}. Not used by the add-on.")
            cb.setChecked(defaults.get(key, False))
            self.osm_checks[key] = cb
            v.addWidget(cb)

        f1 = _form()
        h = QHBoxLayout()
        self.drop_small = QCheckBox("Leave out buildings narrower than")
        self.drop_small.setChecked(True)
        self.min_bldg = QDoubleSpinBox()
        self.min_bldg.setRange(0.1, 5.0)
        self.min_bldg.setDecimals(2)
        self.min_bldg.setSingleStep(0.1)
        self.min_bldg.setValue(0.5)
        self.min_bldg.setSuffix(" mm")
        self.min_bldg.setToolTip("Measured on the print, across the footprint's short side. Below about "
                                 "one 0.4 mm line plus a little, a building prints as a blob or "
                                 "not at all.")
        h.addWidget(self.drop_small)
        h.addWidget(self.min_bldg)
        h.addStretch(1)
        f1.addRow(h)
        self.per_tile = QCheckBox("Also write each tile's own copy (osm/<tile>/), for faster imports")
        self.per_tile.setChecked(True)
        f1.addRow(self.per_tile)
        v.addLayout(f1)

        f0 = _form()
        self.osm_source = QComboBox()
        for k, lab in osmmod.SOURCES.items():
            self.osm_source.addItem(lab, k)
        self.osm_source.setToolTip("Overpass sends just this area but its public servers are often "
                                   "overloaded. A Geofabrik extract is a whole region (a US state is "
                                   "a few hundred MB), downloaded once and reused by every project there.")
        f0.addRow("Download from", self.osm_source)
        self.extract_dir = QgsFileWidget()
        self.extract_dir.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.extract_dir.setFilePath(os.path.join(QgsApplication.qgisSettingsDirPath(),
                                                  "terrain_tile_prep", "osm_extracts"))
        self.extract_dir.setToolTip("Where Geofabrik region extracts are kept, shared by all projects.")
        f0.addRow("Extract folder", self.extract_dir)
        v.addLayout(f0)

        adv = QgsCollapsibleGroupBox("Which roads and paths")
        adv.setCollapsed(True)
        f = _form()
        self.road_classes = QLineEdit(osmmod.DEFAULT_ROAD_CLASSES)
        self.road_classes.setToolTip("OSM highway=* values. Add 'service' for driveways and parking aisles.")
        f.addRow("Road types", self.road_classes)
        self.trail_classes = QLineEdit(osmmod.DEFAULT_TRAIL_CLASSES)
        self.trail_classes.setToolTip("OSM highway=* values. Sidewalks and crossings are always left out.")
        f.addRow("Path types", self.trail_classes)
        self.osm_server = QComboBox()
        self.osm_server.setEditable(True)
        for u in osmmod.SERVERS:
            self.osm_server.addItem(u)
        f.addRow("Overpass server", self.osm_server)
        adv.setLayout(f)
        v.addWidget(adv)

        gb = QgsCollapsibleGroupBox("Boundary for clip / fence")
        f = _form()
        self.boundary_layer = QgsMapLayerComboBox()
        self.boundary_layer.setFilters(_layer_filter("PolygonLayer"))
        self.boundary_layer.setAllowEmptyLayer(True)
        self.boundary_layer.setLayer(None)
        f.addRow("Polygon layer", self.boundary_layer)
        self.boundary_selected = QCheckBox("Selected features only")
        f.addRow(self.boundary_selected)
        gb.setLayout(f)
        v.addWidget(gb)
        note = QLabel(f"<small>{osmmod.ATTRIBUTION}</small>")
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch(1)
        return w

    def _build_run_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Steps to run"))
        self.step_checks = {}
        for key, label in (("dem", "1. Elevation (master DEM)"),
                           ("osm", "2. OpenStreetMap features (+ flatten lakes)"),
                           ("tiles", "3. Cut DEM tiles"),
                           ("imagery", "4. Imagery for each tile")):
            cb = QCheckBox(label)
            cb.setChecked(True)
            self.step_checks[key] = cb
            v.addWidget(cb)
        self.load_results = QCheckBox("Add layers to the map as they're made")
        self.load_results.setChecked(True)
        v.addWidget(self.load_results)

        h = QHBoxLayout()
        self.run_btn = QPushButton("Run")
        self.run_btn.setDefault(True)
        self.run_btn.clicked.connect(self.run)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel)
        self.open_btn = QPushButton("Open folder")
        self.open_btn.clicked.connect(self.open_folder)
        h.addWidget(self.run_btn)
        h.addWidget(self.cancel_btn)
        h.addStretch(1)
        h.addWidget(self.open_btn)
        v.addLayout(h)
        h = QHBoxLayout()
        b = QPushButton("Load settings from a project…")
        b.clicked.connect(self.load_from_project)
        h.addWidget(b)
        h.addStretch(1)
        v.addLayout(h)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        v.addWidget(self.progress)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        v.addWidget(self.log_view, 1)
        return w

    # --------------------------------------------------------------- set-up

    def _init_extent(self):
        canvas_crs = self.canvas.mapSettings().destinationCrs()
        ext = self.canvas.extent()
        self.extent.setOriginalExtent(ext, canvas_crs)
        self.extent.setCurrentExtent(ext, canvas_crs)
        self.extent.setMapCanvas(self.canvas)
        self._target = self._auto_crs_for(ext, canvas_crs) or self._target
        self.extent.setOutputCrs(self._target)
        self.extent.setOutputExtentFromUser(ext, canvas_crs)

    def _connect_changes(self):
        self.extent.extentChanged.connect(self._on_extent_changed)
        self.crs_auto.toggled.connect(self._on_crs_mode)
        self.crs_widget.crsChanged.connect(self._on_crs_mode)
        for wdg in (self.tile_w, self.tile_h, self.print_w, self.px):
            wdg.valueChanged.connect(self.schedule_preview)
        self.tile_w.valueChanged.connect(self._sync_square)
        self.square.toggled.connect(self._sync_square)
        self.square.toggled.connect(self.schedule_preview)
        self.cols.valueChanged.connect(self.schedule_preview)
        self.rows.valueChanged.connect(self.schedule_preview)
        for wdg in (self.tile_mode, self.align, self.edge, self.dem_source, self.img_source):
            wdg.currentIndexChanged.connect(self.schedule_preview)
        self.img_px.valueChanged.connect(self.schedule_preview)
        self.img_source.currentIndexChanged.connect(self._on_img_source)
        self.img_px_auto.toggled.connect(self.schedule_preview)
        self.nozzle.valueChanged.connect(self.schedule_preview)
        self.img_maxz.valueChanged.connect(self.schedule_preview)
        self.show_grid.toggled.connect(self.schedule_preview)
        self.px_match.toggled.connect(self.schedule_preview)
        self.img_enabled.toggled.connect(self.schedule_preview)
        self.dem_layers.itemChanged.connect(self.schedule_preview)
        self.dem_files.fileChanged.connect(self.schedule_preview)
        self.img_layer.layerChanged.connect(self.schedule_preview)

    def _on_visibility(self, visible):
        self.rb_tiles.setVisible(visible and self.show_grid.isChecked())
        self.rb_aoi.setVisible(visible and self.show_grid.isChecked())

    def cleanup(self):
        """Called when the plugin unloads."""
        try:
            prj = QgsProject.instance()
            prj.layersAdded.disconnect(self.refresh_layer_lists)
            prj.layersRemoved.disconnect(self.refresh_layer_lists)
        except Exception:
            pass
        for rb in (self.rb_tiles, self.rb_aoi):
            rb.reset(Qgis.GeometryType.Polygon)
            self.canvas.scene().removeItem(rb)
        if self.task is not None:
            self.task.cancel()

    def refresh_layer_lists(self, *_):
        checked = set(self._checked_dem_layer_ids())
        self.dem_layers.blockSignals(True)
        self.dem_layers.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.providerType() == "gdal" and lyr.bandCount() == 1:
                it = QListWidgetItem(lyr.name())
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if lyr.id() in checked else Qt.CheckState.Unchecked)
                it.setData(Qt.ItemDataRole.UserRole, lyr.id())
                self.dem_layers.addItem(it)
        self.dem_layers.blockSignals(False)

    def _checked_dem_layer_ids(self):
        out = []
        for i in range(self.dem_layers.count()):
            it = self.dem_layers.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                out.append(it.data(Qt.ItemDataRole.UserRole))
        return out

    # ------------------------------------------------------------------ CRS

    @staticmethod
    def _auto_crs_for(rect, rect_crs):
        if rect is None or rect.isEmpty() or not rect_crs.isValid():
            return None
        try:
            ct = QgsCoordinateTransform(rect_crs, WGS84, QgsProject.instance())
            c = ct.transform(rect.center())
        except Exception:
            return None
        return QgsCoordinateReferenceSystem(f"EPSG:{crsmod.utm_epsg(c.x(), c.y())}")

    def _on_extent_changed(self, *_):
        if self._busy_crs:
            return
        if self.crs_auto.isChecked():
            new = self._auto_crs_for(self.extent.outputExtent(), self._target)
            if new is not None and new.authid() != self._target.authid():
                self._set_target(new)
        self.schedule_preview()

    def _on_crs_mode(self, *_):
        self.crs_widget.setEnabled(self.crs_custom.isChecked())
        if self.crs_custom.isChecked():
            c = self.crs_widget.crs()
            if c.isValid():
                self._set_target(c)
        else:
            new = self._auto_crs_for(self.extent.outputExtent(), self._target)
            if new is not None:
                self._set_target(new)
        self.schedule_preview()

    def _set_target(self, crs):
        self._busy_crs = True
        try:
            self._target = crs
            self.extent.setOutputCrs(crs)
            if self.crs_auto.isChecked():
                self.crs_widget.blockSignals(True)
                self.crs_widget.setCrs(crs)
                self.crs_widget.blockSignals(False)
        finally:
            self._busy_crs = False

    def _unit_m(self):
        c = self._target
        if not c.isValid() or c.isGeographic():
            return None
        return QgsUnitTypes.fromUnitToUnitFactor(c.mapUnits(), Qgis.DistanceUnit.Meters)

    def _epsg(self):
        a = self._target.authid()
        if a.upper().startswith("EPSG:"):
            try:
                return int(a.split(":")[1])
            except ValueError:
                return None
        return None

    def _sync_square(self, *_):
        self.tile_h.setEnabled(not self.square.isChecked())
        if self.square.isChecked():
            self.tile_h.setValue(self.tile_w.value())

    # ---------------------------------------------------------------- grid

    def schedule_preview(self, *_):
        self._timer.start()

    def _counts(self):
        if self.tile_mode.currentData() == "count":
            return self.cols.value(), self.rows.value()
        return None

    def _tile_sizes(self, aoi, unit_m):
        if self.tile_mode.currentData() == "count":
            tw, th = gridmod.counts_tile_size(
                (aoi.xMinimum(), aoi.yMinimum(), aoi.xMaximum(), aoi.yMaximum()),
                self.cols.value(), self.rows.value(), self.px.value(), unit_m, self.square.isChecked())
        else:
            tw = self.tile_w.value()
            th = tw if self.square.isChecked() else self.tile_h.value()
        return tw, th

    def compute_grid(self):
        unit_m = self._unit_m()
        aoi = self.extent.outputExtent()
        if unit_m is None or aoi is None or aoi.isEmpty():
            return None
        tw, th = self._tile_sizes(aoi, unit_m)
        return gridmod.compute_grid(
            (aoi.xMinimum(), aoi.yMinimum(), aoi.xMaximum(), aoi.yMaximum()),
            tw, th, self.px.value(), unit_m=unit_m,
            align=self.align.currentData(), edge=self.edge.currentData(),
            prefix=gridmod.safe_prefix(self.name_edit.text()),
            counts=self._counts(), square=self.square.isChecked())

    def update_preview(self):
        is_count = self.tile_mode.currentData() == "count"
        self.tile_w.setEnabled(not is_count)
        self.tile_h.setEnabled(not is_count and not self.square.isChecked())
        for wdg in (self.counts_row, self.cols_label):
            wdg.setVisible(is_count)
        for wdg in (self.align, self.align_label, self.edge, self.edge_label):
            wdg.setVisible(not is_count)
        if self._fit_fresh:
            self._fit_fresh = False
        else:
            self.fit_info.setText("")
        self._update_source_widgets()
        self._sync_px()

        epsg = self._epsg()
        kind = crsmod.addon_crs_kind(epsg) if epsg else None
        if self._target.isGeographic():
            self.crs_info.setText(f"<b>{self._target.authid()}</b> is lat/lon. Choose a projected "
                                  "CRS (UTM) so tiles are measured in meters.")
        elif kind:
            self.crs_info.setText(f"<b>{self._target.authid()}</b> {self._target.description()}<br>"
                                  f"<span style='color:#2a7a2a'>The Blender add-on understands this CRS "
                                  f"({kind}).</span>")
        else:
            self.crs_info.setText(f"<b>{self._target.authid() or 'custom CRS'}</b> "
                                  f"{self._target.description()}<br><span style='color:#b03030'>The "
                                  "Blender add-on doesn't know this CRS, so imagery and overlays may "
                                  "not line up. Use UTM.</span>")

        try:
            g = self.compute_grid()
        except ValueError as e:
            g = None
            self.grid_info.setText(f"<span style='color:#b03030'>{e}</span>")
        self._grid = g
        aoi = self.extent.outputExtent()
        um = self._unit_m()
        if um and not aoi.isEmpty():
            self.aoi_info.setText(f"{aoi.width() * um / 1000:,.2f} × {aoi.height() * um / 1000:,.2f} km "
                                  f"in {self._target.authid()}")
        else:
            self.aoi_info.setText("")
        self.rb_tiles.reset(Qgis.GeometryType.Polygon)
        self.rb_aoi.reset(Qgis.GeometryType.Polygon)
        if g is None:
            self.dem_info.setText("")
            self.img_info.setText("")
            return

        info = gridmod.describe(g, self.print_w.value())
        if is_count:          # show the size the grid works out to
            for wdg, v in ((self.tile_w, g["tile_w_m"]), (self.tile_h, g["tile_h_m"])):
                wdg.blockSignals(True)
                wdg.setValue(v)
                wdg.blockSignals(False)
        warn = []
        n = info["tiles"]
        mp = info["master_px"][0] * info["master_px"][1] / 1e6
        tpx = max(info["tile_px"])
        if n > 400:
            warn.append(f"{n} tiles is a lot. Check the tile size.")
        if tpx > 3000:
            warn.append(f"{tpx} px per tile is heavy for Blender; a larger pixel size prints the same.")
        if tpx < 150:
            warn.append(f"Only {tpx} px per tile: the terrain will look blocky. Use a smaller pixel size.")
        if mp > 800:
            warn.append(f"The master DEM would be {mp:,.0f} megapixels. Use a larger pixel size or a smaller area.")
        txt = (f"<b>{info['cols']} × {info['rows']} = {n} tiles</b>, each "
               f"{info['tile_w_m']:,.1f} × {info['tile_h_m']:,.1f} m "
               f"({info['tile_px'][0]} × {info['tile_px'][1]} px)<br>"
               f"Printed: {info['print_tile_mm'][0]:.0f} × {info['print_tile_mm'][1]:.0f} mm per tile, "
               f"whole mosaic {info['mosaic_mm'][0]:.0f} × {info['mosaic_mm'][1]:.0f} mm<br>"
               f"Scale 1:{info['scale']:,.0f}; one DEM pixel = {info['mm_per_px']:.2f} mm on the print<br>"
               f"Area {info['area_km2']:,.2f} km²; master DEM {info['master_px'][0]:,} × "
               f"{info['master_px'][1]:,} px")
        if warn:
            txt += "<br><span style='color:#b03030'>" + "<br>".join(warn) + "</span>"
        self.grid_info.setText(txt)

        native = self._native_px()
        d = (f"Each tile: {info['tile_px'][0]} × {info['tile_px'][1]} px, "
             f"{info['mm_per_px']:.2f} mm per pixel on the print.")
        if native:
            d += f"<br>Source resolution about {native:g} m."
            if self.px.value() < native * 0.7:
                d += ("<br><span style='color:#b03030'>Finer than the source: bigger files, "
                      "no extra detail.</span>")
        if self.dem_source.currentData() == "3dep":
            d += ("<br>3DEP covers the United States only. Where 1 m lidar exists it is used; "
                  "elsewhere 10 or 30 m.")
        self.dem_info.setText(d)

        sug, why = self._suggest_img_px(g)
        if self.img_px_auto.isChecked() and self.img_px.value() != sug:
            self.img_px.blockSignals(True)
            self.img_px.setValue(sug)
            self.img_px.blockSignals(False)
        self.img_px.setEnabled(not self.img_px_auto.isChecked())
        n = self.img_px.value()
        res = g["tile_w_m"] / n
        self.img_info.setText(
            f"{res:.2f} m per image pixel on the ground, "
            f"{self.print_w.value() / n:.3f} mm on the print.<br>"
            f"Suggested <b>{sug} px</b>: {why}<br>"
            f"In Blender set Texture Size to {n}.<br>"
            f"<small>{imgmod.SOURCES[self.img_source.currentData()].get('attribution', '')}</small>")

        if self.show_grid.isChecked() and self.isVisible():
            rects = [QgsGeometry.fromRect(QgsRectangle(*t["bounds"])) for t in g["tiles"][:3000]]
            if len(g["tiles"]) > 3000:
                rects = [QgsGeometry.fromRect(QgsRectangle(*g["bounds"]))]
            self.rb_tiles.setToGeometry(QgsGeometry.collectGeometry(rects), self._target)
            self.rb_aoi.setToGeometry(QgsGeometry.fromRect(self.extent.outputExtent()), self._target)
            self.rb_tiles.setVisible(True)
            self.rb_aoi.setVisible(True)

    def _update_source_widgets(self):
        local = self.dem_source.currentData() == "local"
        for wdg in (self.dem_layers, self.dem_layers_label, self.dem_files, self.dem_files_label,
                    self.vert_units, self.vert_units_label):
            wdg.setVisible(local)
        key = self.img_source.currentData()
        kind = imgmod.SOURCES[key]["kind"]
        self.img_url.setVisible(key == "xyz")
        self.img_url_label.setVisible(key == "xyz")
        self.img_maxz.setVisible(kind == "xyz")
        self.img_maxz_label.setVisible(kind == "xyz")
        self.img_layer.setVisible(kind == "local")
        self.img_layer_label.setVisible(kind == "local")

    def _on_img_source(self, *_):
        """Each tile service has its own finest zoom level."""
        z = imgmod.SOURCES[self.img_source.currentData()].get("maxz")
        if z:
            self.img_maxz.setValue(int(z))

    def _source_img_res_m(self):
        """Approximate ground resolution (m) of the chosen imagery source here."""
        key = self.img_source.currentData()
        kind = imgmod.SOURCES[key]["kind"]
        if kind == "xyz":
            aoi = self.extent.outputExtent()
            lat = 0.0
            try:
                ct = QgsCoordinateTransform(self._target, WGS84, QgsProject.instance())
                lat = ct.transform(aoi.center()).y()
            except Exception:
                pass
            return 156543.03392804097 / (2 ** self.img_maxz.value()) * math.cos(math.radians(lat))
        if kind == "arcgis":
            return imgmod.SOURCES[key].get("native_m", 0.6)
        lyr = self.img_layer.currentLayer()
        if lyr is not None and lyr.providerType() == "gdal":
            path = QgsProviderRegistry.instance().decodeUri("gdal", lyr.source()).get("path")
            return self._file_px(path) if path else None
        return None

    def _suggest_img_px(self, g):
        """Pixels per tile: about 4 pixels per printed line width, capped by
        what the source really resolves. Rounded up to a multiple of 256."""
        detail = self.nozzle.value() / 4.0
        print_px = self.print_w.value() / detail
        why = (f"the printer can't show colour detail finer than about {detail:.2f} mm "
               f"(a quarter of a {self.nozzle.value():.2f} mm line), which is "
               f"{print_px:,.0f} px across a {self.print_w.value():.0f} mm tile")
        n = print_px
        src = self._source_img_res_m()
        if src:
            src_px = g["tile_w_m"] / src
            if src_px < print_px:
                n = src_px
                why += (f"; the source only has about {src:.2f} m pixels here, so more than "
                        f"{src_px:,.0f} px adds nothing")
            else:
                why += f"; the source (about {src:.2f} m pixels) has more than that"
        n = int(math.ceil(n / 256.0 - 0.1)) * 256     # nearest step, not a whole extra step for a few px
        return max(512, min(16384, n)), why

    def _dem_extra_files(self):
        txt = self.dem_files.filePath()
        return [p for p in QgsFileWidget.splitFilePaths(txt) if p] if txt else []

    def _dem_files(self):
        files = []
        prj = QgsProject.instance()
        for lid in self._checked_dem_layer_ids():
            lyr = prj.mapLayer(lid)
            if lyr is None:
                continue
            path = QgsProviderRegistry.instance().decodeUri("gdal", lyr.source()).get("path") or lyr.source()
            files.append(path)
        files += self._dem_extra_files()
        out = []
        for f in files:
            if f not in out:
                out.append(f)
        return out

    def _native_px(self):
        key = self.dem_source.currentData()
        native = demmod.SOURCES[key]["native_m"]
        if key == "local":
            files = self._dem_files()
            native = self._file_px(files[0]) if files else None
        return native

    def _file_px(self, path):
        """Pixel size of a raster in meters (cached per file)."""
        cache = self.__dict__.setdefault("_px_cache", {})
        try:
            key = (path, os.path.getmtime(path))
        except OSError:
            key = (path, 0)
        if key not in cache:
            try:
                cache[key] = round(gdalutil.native_pixel_size_m(path), 3)
            except Exception:
                cache[key] = None
        return cache[key]

    def _sync_px(self):
        """With 'Same as source' ticked, the pixel size follows the source."""
        self.px.setEnabled(not self.px_match.isChecked())
        if not self.px_match.isChecked():
            return
        native = self._native_px()
        if native and abs(self.px.value() - native) > 1e-6:
            self.px.blockSignals(True)
            self.px.setValue(native)
            self.px.blockSignals(False)

    def use_layer_extent(self):
        lyr = self.area_layer.currentLayer()
        if lyr is None:
            return
        self.extent.setOutputExtentFromUser(lyr.extent(), lyr.crs())
        self.schedule_preview()

    def fit_to_dem(self):
        """Area = largest rectangle full of DEM data; whole tiles inside it."""
        lyr = self.area_layer.currentLayer()
        if not isinstance(lyr, QgsRasterLayer) or lyr.providerType() != "gdal":
            QMessageBox.warning(self, "Terrain Tile Prep",
                                "Choose your DEM (a raster layer) in the Layer box above the button.")
            return
        path = QgsProviderRegistry.instance().decodeUri("gdal", lyr.source()).get("path") or lyr.source()
        if self.crs_auto.isChecked():
            new = self._auto_crs_for(lyr.extent(), lyr.crs())
            if new is not None:
                self._set_target(new)
        epsg = self._epsg()
        unit_m = self._unit_m()
        if not epsg or unit_m is None:
            QMessageBox.warning(self, "Terrain Tile Prep", "Choose a projected output CRS first.")
            return

        # Elevation comes from this DEM.
        self.dem_source.setCurrentIndex(self.dem_source.findData("local"))
        self.refresh_layer_lists()
        for i in range(self.dem_layers.count()):
            it = self.dem_layers.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == lyr.id():
                it.setCheckState(Qt.CheckState.Checked)
        native = self._file_px(path)
        if self.px_match.isChecked() and native:
            self.px.blockSignals(True)
            self.px.setValue(native)
            self.px.blockSignals(False)
        px = self.px.value()

        try:
            rect, full, cover = fitmod.data_rectangle(path, epsg)
        except Exception as e:
            QMessageBox.warning(self, "Terrain Tile Prep", f"Could not read the DEM:\n{e}")
            return
        if self._counts():
            cols, rows = self._counts()
            tw, th = gridmod.counts_tile_size(rect, cols, rows, px, unit_m, self.square.isChecked())
        else:
            tw, th, cols, rows = fitmod.fit_tiles(rect, self.tile_w.value(), self.tile_h.value(),
                                                  self.square.isChecked(), px, unit_m)
        for wdg in (self.tile_w, self.tile_h, self.align, self.edge):
            wdg.blockSignals(True)
        self.tile_w.setValue(tw)
        self.tile_h.setValue(th)
        self.align.setCurrentIndex(self.align.findData(gridmod.ALIGN_CENTER))
        self.edge.setCurrentIndex(self.edge.findData(gridmod.EDGE_INSIDE))
        for wdg in (self.tile_w, self.tile_h, self.align, self.edge):
            wdg.blockSignals(False)
        self._busy_crs = True
        try:
            self.extent.setOutputExtentFromUser(QgsRectangle(*rect), self._target)
        finally:
            self._busy_crs = False
        self._fit_fresh = True
        self.update_preview()
        used = (rect[2] - rect[0]) * (rect[3] - rect[1])
        tiles_area = cols * rows * tw * th / unit_m ** 2
        self.fit_info.setText(
            f"Fitted <b>{cols} × {rows}</b> tiles of {tw:,.1f} × {th:,.1f} m at {px:g} m pixels inside "
            f"the DEM's data. They cover {100 * tiles_area / used:.0f}% of the fully covered rectangle "
            f"({(rect[2] - rect[0]) * unit_m / 1000:.2f} × {(rect[3] - rect[1]) * unit_m / 1000:.2f} km).")

    def add_grid_layer(self):
        g = self.compute_grid()
        if g is None:
            return
        epsg = self._target.authid()
        lyr = QgsVectorLayer(f"Polygon?crs={epsg}&field=name:string(24)&field=row:integer&field=col:integer",
                             f"{gridmod.safe_prefix(self.name_edit.text())} tile grid (preview)", "memory")
        feats = []
        for t in g["tiles"]:
            f = QgsFeature(lyr.fields())
            f.setAttributes([t["name"], t["row"], t["col"]])
            f.setGeometry(QgsGeometry.fromRect(QgsRectangle(*t["bounds"])))
            feats.append(f)
        lyr.dataProvider().addFeatures(feats)
        lyr.updateExtents()
        self._style_grid(lyr)
        QgsProject.instance().addMapLayer(lyr)

    @staticmethod
    def _style_grid(lyr):
        sym = QgsFillSymbol.createSimple({"style": "no", "outline_color": "230,40,40",
                                          "outline_width": "0.6"})
        lyr.renderer().setSymbol(sym)
        pal = QgsPalLayerSettings()
        pal.fieldName = "name"
        pal.enabled = True
        fmt = QgsTextFormat()
        fmt.setSize(9)
        buf = QgsTextBufferSettings()
        buf.setEnabled(True)
        buf.setSize(1)
        fmt.setBuffer(buf)
        pal.setFormat(fmt)
        pal.placement = Qgis.LabelPlacement.OverPoint
        lyr.setLabeling(QgsVectorLayerSimpleLabeling(pal))
        lyr.setLabelsEnabled(True)
        lyr.triggerRepaint()

    # ------------------------------------------------------------ settings

    def gather(self):
        """Widget state as a JSON-able dict (also what the pipeline reads)."""
        aoi = self.extent.outputExtent()
        unit_m = self._unit_m() or 1.0
        tw, th = self._tile_sizes(aoi, unit_m) if not aoi.isEmpty() else (self.tile_w.value(), self.tile_h.value())
        img_key = self.img_source.currentData()
        s = {
            "project_name": self.name_edit.text().strip() or "Terrain",
            "out_dir": self.out_dir.filePath(),
            "crs_mode": "auto" if self.crs_auto.isChecked() else "custom",
            "epsg": self._epsg(),
            "aoi": [aoi.xMinimum(), aoi.yMinimum(), aoi.xMaximum(), aoi.yMaximum()],
            "tile_mode": self.tile_mode.currentData(),
            "tile_w_m": tw, "tile_h_m": th,
            "tile_w_ui": self.tile_w.value(), "tile_h_ui": self.tile_h.value(),
            "square": self.square.isChecked(), "cols": self.cols.value(), "rows": self.rows.value(),
            "align": self.align.currentData(), "edge": self.edge.currentData(),
            "print_width_mm": self.print_w.value(),
            "dem_source": self.dem_source.currentData(),
            "dem_files": self._dem_files() if self.dem_source.currentData() == "local" else [],
            "dem_extra_files": self._dem_extra_files(),
            "dem_layer_ids": self._checked_dem_layer_ids(),
            "dem_vert_units": self.vert_units.currentData(),
            "px_m": self.px.value(),
            "px_match": self.px_match.isChecked(),
            "dem_resample": self.resample.currentData(),
            "dem_fill_voids": self.fill_voids.isChecked(),
            "skip_empty_tiles": self.skip_empty.isChecked(),
            "dem_flatten_lakes": self.flatten.currentData(),
            "osm_drop_small_buildings": self.drop_small.isChecked(),
            "osm_min_building_mm": self.min_bldg.value(),
            "osm_per_tile": self.per_tile.isChecked(),
            "img_enabled": self.img_enabled.isChecked(),
            "img_source": img_key,
            "img_url": self.img_url.text().strip(),
            "img_maxz": self.img_maxz.value(),
            "img_files": [],
            "img_px": self.img_px.value(),
            "img_px_auto": self.img_px_auto.isChecked(),
            "nozzle_mm": self.nozzle.value(),
            "osm_enabled": self.osm_enabled.isChecked(),
            "osm_layers": {k: cb.isChecked() for k, cb in self.osm_checks.items()},
            "osm_road_classes": self.road_classes.text(),
            "osm_trail_classes": self.trail_classes.text(),
            "osm_server": self.osm_server.currentText().strip(),
            "osm_source": self.osm_source.currentData(),
            "osm_extract_dir": self.extract_dir.filePath(),
            "steps": {k: cb.isChecked() for k, cb in self.step_checks.items()},
            "load_results": self.load_results.isChecked(),
        }
        return s

    def apply(self, s):
        """Put a saved state back into the widgets."""
        def set_combo(combo, value):
            i = combo.findData(value)
            if i >= 0:
                combo.setCurrentIndex(i)

        self.name_edit.setText(s.get("project_name", "Terrain"))
        if s.get("out_dir"):
            self.out_dir.setFilePath(s["out_dir"])
        set_combo(self.tile_mode, s.get("tile_mode", "size"))
        self.square.setChecked(bool(s.get("square", True)))
        self.tile_w.setValue(float(s.get("tile_w_ui", s.get("tile_w_m", 2000))))
        self.tile_h.setValue(float(s.get("tile_h_ui", s.get("tile_h_m", 2000))))
        self.cols.setValue(int(s.get("cols", 3)))
        self.rows.setValue(int(s.get("rows", 3)))
        set_combo(self.align, s.get("align", gridmod.ALIGN_CENTER))
        set_combo(self.edge, s.get("edge", gridmod.EDGE_EXTEND))
        self.print_w.setValue(float(s.get("print_width_mm", 200)))
        set_combo(self.dem_source, s.get("dem_source", "cop30"))
        set_combo(self.vert_units, s.get("dem_vert_units", "auto"))
        self.px.setValue(float(s.get("px_m", 10)))
        self.px_match.setChecked(bool(s.get("px_match", True)))
        set_combo(self.resample, s.get("dem_resample", "bilinear"))
        self.fill_voids.setChecked(bool(s.get("dem_fill_voids", True)))
        self.skip_empty.setChecked(bool(s.get("skip_empty_tiles", True)))
        set_combo(self.flatten, s.get("dem_flatten_lakes", "auto"))
        self.drop_small.setChecked(bool(s.get("osm_drop_small_buildings", True)))
        self.min_bldg.setValue(float(s.get("osm_min_building_mm", 0.5)))
        self.per_tile.setChecked(bool(s.get("osm_per_tile", True)))
        files = [f for f in s.get("dem_extra_files", []) if f]
        self.dem_files.setFilePath(" ".join(f'"{f}"' for f in files) if files else "")
        ids = set(s.get("dem_layer_ids", []))
        for i in range(self.dem_layers.count()):
            it = self.dem_layers.item(i)
            if it.data(Qt.ItemDataRole.UserRole) in ids:
                it.setCheckState(Qt.CheckState.Checked)
        self.img_enabled.setChecked(bool(s.get("img_enabled", True)))
        set_combo(self.img_source, s.get("img_source", "esri"))
        self.img_url.setText(s.get("img_url", ""))
        self.img_maxz.setValue(int(s.get("img_maxz", 18)))
        self.img_px.setValue(int(s.get("img_px", 2048)))
        self.img_px_auto.setChecked(bool(s.get("img_px_auto", True)))
        self.nozzle.setValue(float(s.get("nozzle_mm", 0.4)))
        self.osm_enabled.setChecked(bool(s.get("osm_enabled", True)))
        for k, v in s.get("osm_layers", {}).items():
            if k in self.osm_checks:
                self.osm_checks[k].setChecked(bool(v))
        self.road_classes.setText(s.get("osm_road_classes", osmmod.DEFAULT_ROAD_CLASSES))
        self.trail_classes.setText(s.get("osm_trail_classes", osmmod.DEFAULT_TRAIL_CLASSES))
        if s.get("osm_server") and s["osm_server"] in osmmod.SERVERS:
            self.osm_server.setCurrentText(s["osm_server"])
        set_combo(self.osm_source, s.get("osm_source", "auto"))
        if s.get("osm_extract_dir"):
            self.extract_dir.setFilePath(s["osm_extract_dir"])
        for k, v in s.get("steps", {}).items():
            if k in self.step_checks:
                self.step_checks[k].setChecked(bool(v))
        self.load_results.setChecked(bool(s.get("load_results", True)))
        epsg = s.get("epsg")
        if epsg:
            crs = QgsCoordinateReferenceSystem(f"EPSG:{epsg}")
            if s.get("crs_mode") == "custom":
                self.crs_custom.setChecked(True)
                self.crs_widget.setCrs(crs)
            else:
                self.crs_auto.setChecked(True)
            self._set_target(crs)
            aoi = s.get("aoi")
            if aoi and len(aoi) == 4 and aoi[2] > aoi[0] and aoi[3] > aoi[1]:
                self._busy_crs = True
                try:
                    self.extent.setOutputExtentFromUser(QgsRectangle(*aoi), crs)
                finally:
                    self._busy_crs = False
        self._sync_square()
        self.schedule_preview()

    def save_state(self):
        try:
            QgsSettings().setValue(SETTINGS_KEY, json.dumps(self.gather()))
        except Exception:
            pass

    def load_state(self):
        raw = QgsSettings().value(SETTINGS_KEY, "")
        if not raw:
            self.dem_source.setCurrentIndex(0)
            self.px.setValue(30)
            self.tile_w.setValue(5000)
            return
        try:
            s = json.loads(raw)
        except Exception:
            return
        s.pop("aoi", None)            # start from the current map view, not last session's area
        s.pop("steps", None)          # every step ticked in a new session
        if s.get("crs_mode") != "custom":
            s.pop("epsg", None)        # automatic UTM follows the map view
        self.apply(s)

    def load_from_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load project.json", self.out_dir.filePath(),
                                              "Terrain Tile Prep project (project.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            s = data.get("settings", data)
        except Exception as e:
            QMessageBox.warning(self, "Terrain Tile Prep", f"Could not read {path}:\n{e}")
            return
        self.apply(s)
        g = s.get("aoi")
        if g and s.get("epsg"):
            ct = QgsCoordinateTransform(QgsCoordinateReferenceSystem(f"EPSG:{s['epsg']}"),
                                        self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
            try:
                self.canvas.setExtent(ct.transformBoundingBox(QgsRectangle(*g)).buffered(0.0))
                self.canvas.refresh()
            except Exception:
                pass
        self.log(f"Loaded settings from {path}")

    # ------------------------------------------------------------------ run

    def log(self, msg):
        self.log_view.appendPlainText(msg)

    def _validate(self, s):
        if not s["out_dir"]:
            return "Choose an output folder (top of the panel)."
        if not os.path.isdir(s["out_dir"]):
            try:
                os.makedirs(s["out_dir"], exist_ok=True)
            except OSError as e:
                return f"Can't create the output folder: {e}"
        if self._target.isGeographic():
            return "The output CRS is lat/lon. Choose a projected CRS such as UTM."
        if not s["epsg"]:
            return "The output CRS needs an EPSG code (for example a UTM zone)."
        if self._grid is None:
            return "The area of interest is empty. Set it on the Area tab."
        st = s["steps"]
        if not any(st.values()):
            return "Tick at least one step."
        if st.get("dem") and s["dem_source"] == "local" and not s["dem_files"]:
            return "Tick the elevation layers to use, or choose files (Elevation tab)."
        if st.get("imagery") and s["img_enabled"]:
            if s["img_source"] == "xyz" and not s["img_url"]:
                return "Enter the XYZ tile URL (Imagery tab)."
            if s["img_source"] == "local" and not self.img_layer.currentLayer():
                return "Choose the imagery layer (Imagery tab)."
        return None

    def _resolve_imagery_layer(self, s):
        """Turn the chosen imagery layer into a file list or an XYZ URL."""
        if s["img_source"] != "local":
            return None
        lyr = self.img_layer.currentLayer()
        prov = lyr.providerType()
        reg = QgsProviderRegistry.instance()
        if prov == "gdal":
            s["img_files"] = [reg.decodeUri("gdal", lyr.source()).get("path") or lyr.source()]
            return None
        if prov == "wms":
            parts = reg.decodeUri("wms", lyr.source())
            if parts.get("type") == "xyz" and parts.get("url"):
                s["img_source"] = "xyz"
                s["img_url"] = parts["url"]
                try:
                    s["img_maxz"] = min(int(parts.get("zmax", s["img_maxz"])), s["img_maxz"]) \
                        if parts.get("zmax") else s["img_maxz"]
                except (TypeError, ValueError):
                    pass
                return None
        return (f"The layer '{lyr.name()}' is a {prov} service. Use a file-based raster, an XYZ "
                "layer, or one of the listed sources.")

    def _write_boundary(self, s):
        lyr = self.boundary_layer.currentLayer()
        if lyr is None:
            return None
        paths = pipeline.project_paths(s)
        os.makedirs(os.path.dirname(paths["boundary_shp"]), exist_ok=True)
        opts = QgsVectorFileWriter.SaveVectorOptions()
        opts.driverName = "ESRI Shapefile"
        opts.fileEncoding = "UTF-8"
        opts.onlySelectedFeatures = self.boundary_selected.isChecked()
        opts.ct = QgsCoordinateTransform(lyr.crs(), self._target, QgsProject.instance())
        res = QgsVectorFileWriter.writeAsVectorFormatV3(
            lyr, paths["boundary_shp"], QgsProject.instance().transformContext(), opts)
        if getattr(res[0], "value", res[0]) != 0 or not os.path.exists(paths["boundary_shp"]):
            return f"Could not write the boundary shapefile: {res[1]}"
        self.log(f"Boundary written: {paths['boundary_shp']}")
        return None

    def run(self):
        if self.task is not None:
            return
        self.update_preview()
        s = self.gather()
        err = self._validate(s) or self._resolve_imagery_layer(s)
        if err:
            QMessageBox.warning(self, "Terrain Tile Prep", err)
            return
        n = len(self._grid["tiles"])
        if n > 100:
            r = QMessageBox.question(self, "Terrain Tile Prep",
                                     f"This grid has {n} tiles. Continue?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return
        self._release_outputs(s)
        err = self._write_boundary(s)
        if err:
            QMessageBox.warning(self, "Terrain Tile Prep", err)
            return
        self._start_group(s)
        if self.boundary_layer.currentLayer() is not None:
            self._on_output("boundary", pipeline.project_paths(s)["boundary_shp"], "Boundary")
        self.save_state()
        self.log_view.clear()
        self.progress.setValue(0)
        self.tabs.setCurrentIndex(self.tabs.count() - 1)
        self.task = PrepTask(s)
        self.task.message.connect(self.log)
        self.task.output.connect(self._on_output)
        self.task.progressChanged.connect(lambda p: self.progress.setValue(int(p)))
        self.task.taskCompleted.connect(self._done)
        self.task.taskTerminated.connect(self._done)
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        QgsApplication.taskManager().addTask(self.task)

    def cancel(self):
        if self.task is not None:
            self.log("Cancelling…")
            self.task.cancel()

    def _done(self):
        t = self.task
        self.task = None
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if self._img_grp is not None and not self._img_grp.children() and self._grp is not None:
            self._grp.removeChildNode(self._img_grp)
        self._img_grp = None
        if t is None:
            return
        if t.result is not None:
            self.progress.setValue(100)
            errs = t.result.get("errors") or []
            if errs:
                self.iface.messageBar().pushMessage(
                    "Terrain Tile Prep", "Finished with problems: " + "; ".join(errs)[:300],
                    Qgis.MessageLevel.Warning, 15)
            else:
                self.iface.messageBar().pushMessage(
                    "Terrain Tile Prep", f"Done: {t.result['paths']['root']}", Qgis.MessageLevel.Success, 8)
        elif t.cancelled:
            self.log("Cancelled.")
        else:
            self.log("\nFAILED:\n" + (t.error or "unknown error"))
            self.iface.messageBar().pushMessage("Terrain Tile Prep", "The run failed; see the log.",
                                                Qgis.MessageLevel.Critical, 8)

    # ---------------------------------------------------------- map layers

    def _release_outputs(self, s):
        """Take the files this run will rewrite off the map first. QGIS keeps
        files open, and on Windows an open file can't be replaced. Outputs of
        steps that aren't running stay on the map."""
        paths = pipeline.project_paths(s)
        st = s.get("steps", {})
        files, folders = [paths["grid_shp"]], []
        if st.get("dem"):
            files.append(paths["master"])
        if st.get("tiles"):
            folders.append(paths["dem_tiles"])
        if st.get("imagery") and s.get("img_enabled"):
            folders.append(paths["imagery"])
            files.append(paths["imagery_vrt"])
        if st.get("osm") and s.get("osm_enabled"):
            folders.append(paths["osm"])
        if self.boundary_layer.currentLayer() is not None:
            files.append(paths["boundary_shp"])
        norm = lambda x: os.path.normcase(os.path.abspath(x))
        files = {norm(f) for f in files}
        folders = [norm(f) + os.sep for f in folders]
        prj = QgsProject.instance()
        for lyr in list(prj.mapLayers().values()):
            src = lyr.source().split("|")[0]
            if not src or "://" in src or "?" in src:
                continue
            ap = norm(src)
            if ap in files or any(ap.startswith(f) for f in folders):
                prj.removeMapLayer(lyr.id())

    @staticmethod
    def _group_name(paths):
        return f"Terrain Tile Prep: {paths['prefix']}"

    def _start_group(self, s):
        self._grp = None
        self._img_grp = None
        self._zoomed = False
        if not s.get("load_results"):
            return
        paths = pipeline.project_paths(s)
        tree = QgsProject.instance().layerTreeRoot()
        self._grp = tree.findGroup(self._group_name(paths)) or tree.insertGroup(0, self._group_name(paths))
        self._img_grp = self._grp.findGroup("Imagery tiles")
        if self._img_grp is None:
            idx = len(self._grp.children())
            for i, ch in enumerate(self._grp.children()):
                if ch.name().startswith("Master DEM"):
                    idx = i
                    break
            self._img_grp = self._grp.insertGroup(idx, "Imagery tiles")
        self._img_grp.setExpanded(False)
        self._zoomed = bool(self._grp.findLayerIds())

    def _on_output(self, kind, path, label):
        """A file is finished: put it on the map (runs in the GUI thread)."""
        if self._grp is None or not os.path.exists(path):
            return
        prj = QgsProject.instance()
        # A file written again (the master DEM after lakes are flattened): replace its layer.
        same = os.path.normcase(os.path.abspath(path))
        for old in list(prj.mapLayers().values()):
            src = old.source().split("|")[0]
            if src and "://" not in src and os.path.normcase(os.path.abspath(src)) == same:
                prj.removeMapLayer(old.id())
        if kind in ("dem",):
            lyr = QgsRasterLayer(path, "Master DEM (hillshade)")
            if not lyr.isValid():
                return
            lyr.setRenderer(QgsHillshadeRenderer(lyr.dataProvider(), 1, 315, 45))
            prj.addMapLayer(lyr, False)
            self._grp.addLayer(lyr)
        elif kind == "imagery_tile":
            lyr = QgsRasterLayer(path, label)
            if not lyr.isValid() or self._img_grp is None:
                return
            prj.addMapLayer(lyr, False)
            self._img_grp.addLayer(lyr)
        else:
            names = {"grid": "Tile grid", "boundary": "Boundary"}
            lyr = QgsVectorLayer(path, names.get(kind, f"OSM {label.lower()}"), "ogr")
            if not lyr.isValid():
                return
            if kind == "grid":
                self._style_grid(lyr)
            prj.addMapLayer(lyr, False)
            self._grp.insertLayer(0, lyr)
        if not self._zoomed and kind in ("grid", "dem"):
            self._zoomed = True
            try:
                ct = QgsCoordinateTransform(lyr.crs(), self.canvas.mapSettings().destinationCrs(), prj)
                self.canvas.setExtent(ct.transformBoundingBox(lyr.extent()).buffered(
                    lyr.extent().width() * 0.0))
            except Exception:
                pass
        self.canvas.refresh()

    def open_folder(self):
        s = self.gather()
        p = pipeline.project_paths(s)["root"] if s["out_dir"] else ""
        if not (p and os.path.isdir(p)):
            p = s["out_dir"]
        if p and os.path.isdir(p):
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))
