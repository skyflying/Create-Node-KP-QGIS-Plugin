import os

from qgis.core import QgsApplication
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMenu, QToolButton

from .compat import PLUGIN_DIR
from .i18n import tr
from .provider import LineNodeProvider


class LineNodeProcessorPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.dlg = self.panel = self.provider = self.menu = self.toolbar_action = None
        self.actions = []

    def initProcessing(self):
        """Also called on its own by qgis_process."""
        self.provider = LineNodeProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        window = self.iface.mainWindow()
        icon = QIcon(os.path.join(PLUGIN_DIR, "icons", "icon.ico"))

        def action(text, slot, with_icon=False):
            a = QAction(text, window)
            if with_icon:
                a.setIcon(icon)
            a.triggered.connect(slot)
            self.actions.append(a)
            self.iface.addPluginToMenu(tr("Line Node Processor"), a)
            return a
        main = action(tr("Create KP nodes and reports…"), self.run_dialog, True)
        action(tr("KP panel: map and profile"), self.show_panel)
        for name, text in (("kptopoints", "KP to points…"), ("pointstokp", "Points to KP and DCC…"), ("cutbykp", "Cut lines by KP range…")):
            action(tr(text), lambda _=False, n=name: self.run_tool(n))
        self.menu = QMenu(window)
        self.menu.addActions(self.actions)
        self.button = QToolButton()
        self.button.setDefaultAction(main)
        self.button.setMenu(self.menu)
        self.button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.toolbar_action = self.iface.addToolBarWidget(self.button)

    def unload(self):
        if self.dlg:
            self.dlg.shutdown()
            self.dlg.deleteLater()
            self.dlg = None
        if self.panel:
            self.panel.shutdown()
            self.iface.removeDockWidget(self.panel)
            self.panel.deleteLater()
            self.panel = None
        if self.toolbar_action:
            self.iface.removeToolBarIcon(self.toolbar_action)
            self.toolbar_action = None
            self.button.deleteLater()
            self.menu.deleteLater()
        for a in self.actions:
            self.iface.removePluginMenu(tr("Line Node Processor"), a)
            a.deleteLater()
        self.actions = []
        if self.provider:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

    def run_dialog(self, *_):
        if not self.dlg:
            from .ui.dialog import LineNodeProcessorDialog
            self.dlg = LineNodeProcessorDialog(self.iface.mainWindow(), self.iface.messageBar())
        self.dlg.show()
        self.dlg.raise_()
        self.dlg.activateWindow()

    def show_panel(self, *_):
        if not self.panel:
            from .ui.panel import KpPanel
            self.panel = KpPanel(self.iface.mapCanvas(), self.iface.messageBar(), self.iface.mainWindow())
            self.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.panel)
            self.iface.mainWindow().resizeDocks([self.panel], [260], Qt.Orientation.Vertical)
        self.panel.show()
        self.panel.raise_()

    @staticmethod
    def run_tool(name):
        import processing
        processing.execAlgorithmDialog(f"linenodeprocessor:{name}", {})
