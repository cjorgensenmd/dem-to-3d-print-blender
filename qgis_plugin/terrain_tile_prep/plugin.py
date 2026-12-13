import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon

try:                                   # Qt6 / QGIS 4
    from qgis.PyQt.QtGui import QAction
except ImportError:                    # Qt5 / QGIS 3
    from qgis.PyQt.QtWidgets import QAction

MENU = "&Terrain Tile Prep"


class TerrainTilePrepPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.dock = None

    def initGui(self):
        icon = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.action = QAction(icon, "Terrain Tile Prep", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.setToolTip("Prepare DEM tiles, imagery and OpenStreetMap layers for 3D-printed terrain")
        self.action.toggled.connect(self.toggle)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToRasterMenu(MENU, self.action)

    def toggle(self, checked):
        if checked and self.dock is None:
            from .dock import TerrainTilePrepDock
            self.dock = TerrainTilePrepDock(self.iface, self.iface.mainWindow())
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
            self.dock.visibilityChanged.connect(self._dock_visibility)
        if self.dock is not None:
            self.dock.setVisible(checked)

    def _dock_visibility(self, visible):
        if self.action is not None and self.action.isChecked() != visible:
            self.action.blockSignals(True)
            self.action.setChecked(visible)
            self.action.blockSignals(False)

    def unload(self):
        if self.dock is not None:
            self.dock.cleanup()
            self.iface.removeDockWidget(self.dock)
            self.dock.deleteLater()
            self.dock = None
        if self.action is not None:
            self.iface.removePluginRasterMenu(MENU, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None
