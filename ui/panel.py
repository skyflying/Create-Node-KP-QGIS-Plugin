"""KP panel: live KP on the map, linked with an interactive elevation profile."""
import csv
import math

from qgis.core import (QgsCoordinateTransform, QgsCsException, QgsMapLayerProxyModel, QgsPointXY, QgsProcessingException,
                       QgsProject, QgsRasterLayer, QgsWkbTypes)
from qgis.gui import (QgsCheckableComboBox, QgsDockWidget, QgsDoubleSpinBox, QgsFieldComboBox, QgsMapLayerComboBox, QgsMapTool,
                      QgsRubberBand, QgsVertexMarker)
from qgis.PyQt.QtCore import QEvent, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QGuiApplication, QImage, QPainter
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton,
                                 QScrollArea, QSplitter, QToolTip, QVBoxLayout, QWidget)

from ..compat import is_metric
from ..core.kp import format_kp
from ..i18n import tr
from ..infra.raster import Raster
from ..routes import build_routes, read_lines
from .profile import ProfileWidget

MAX_SAMPLES = 5000
MAX_LINES = 20000


class KpMapTool(QgsMapTool):
    def __init__(self, canvas, panel):
        super().__init__(canvas)
        self.panel = panel
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasMoveEvent(self, e):
        text = self.panel.map_hover(e.mapPoint())
        if text:
            QToolTip.showText(self.canvas().mapToGlobal(e.pos()), text, self.canvas())
        else:
            QToolTip.hideText()

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.panel.map_click(e.mapPoint())

    def deactivate(self):
        self.panel.clear_marks()
        QToolTip.hideText()
        super().deactivate()


class KpPanel(QgsDockWidget):
    def __init__(self, canvas, message_bar=None, parent=None):
        super().__init__(tr("KP panel"), parent)
        self.setObjectName("LineNodeProcessorKpPanel")
        self.canvas, self.bar = canvas, message_bar
        self.routes, self.crs, self.samples = [], None, []
        self.marker = self.link = None
        self.tool = KpMapTool(canvas, self)
        self._cache = {}
        self._sampler = QTimer(self)  # keeps the map fluid while the pointer crosses routes
        self._sampler.setSingleShot(True)
        self._sampler.setInterval(120)
        self._sampler.timeout.connect(self._sample_route)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.rebuild)

        form = QWidget()
        f = QFormLayout(form)
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.layer = QgsMapLayerComboBox()
        self.layer.setFilters(QgsMapLayerProxyModel.Filter.LineLayer)
        self.layer.setAllowEmptyLayer(True)
        self.group, self.order = QgsFieldComboBox(), QgsFieldComboBox()
        for c in (self.group, self.order):
            c.setAllowEmptyFieldName(True)
        self.continuous = QCheckBox(tr("Lines with the same route name form one continuous KP"))
        self.start = QgsDoubleSpinBox()
        self.start.setRange(-1e8, 1e8)
        self.start.setDecimals(3)
        self.start.setSuffix(" m")
        self.start.setClearValue(0.0)
        self.reverse = QCheckBox(tr("Reverse KP direction"))
        self.restart = QCheckBox(tr("Restart KP at every part of a multipart line"))
        self.dem = QgsMapLayerComboBox()
        self.dem.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        self.dem.setAllowEmptyLayer(True)
        self.dem.setCurrentIndex(0)
        self.earlier = QgsCheckableComboBox()
        self.earlier.setDefaultText(tr("(Not used)"))
        f.addRow(tr("Line layer"), self.layer)
        f.addRow(tr("Route name field"), self.group)
        f.addRow("", self.continuous)
        f.addRow(tr("Join order"), self.order)
        f.addRow(tr("Start KP"), self.start)
        f.addRow("", self.reverse)
        f.addRow("", self.restart)
        f.addRow(tr("Elevation raster"), self.dem)
        f.addRow(tr("Earlier rasters"), self.earlier)

        right = QWidget()
        v = QVBoxLayout(right)
        v.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.btn_map = QPushButton(tr("Read KP on map"))
        self.btn_map.setCheckable(True)
        self.btn_map.setToolTip(tr("Move over the map to see KP and DCC; click to copy them."))
        self.route = QComboBox()
        self.route.setMinimumContentsLength(14)
        self.follow = QCheckBox(tr("Follow nearest route"))
        self.follow.setChecked(True)
        self.btn_reload, self.btn_png, self.btn_csv = QPushButton(tr("Reload")), QPushButton("PNG"), QPushButton("CSV")
        self.btn_png.setToolTip(tr("Save the visible profile as an image"))
        self.btn_csv.setToolTip(tr("Save the visible profile values as CSV"))
        for w in (self.btn_map, self.route, self.follow):
            top.addWidget(w)
        top.addStretch(1)
        for w in (self.btn_reload, self.btn_png, self.btn_csv):
            top.addWidget(w)
        self.profile = ProfileWidget()
        self.info = QLabel(wordWrap=True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addLayout(top)
        v.addWidget(self.profile, 1)
        v.addWidget(self.info)
        split = QSplitter()
        scroll = QScrollArea()  # lets the panel stay low, leaving room for the map
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(form)
        scroll.setMinimumWidth(form.minimumSizeHint().width() + 20)
        split.addWidget(scroll)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([320, 900])
        self.setWidget(split)

        self.layer.layerChanged.connect(self._layer_changed)
        self.group.fieldChanged.connect(self._later)
        self.order.fieldChanged.connect(self._later)
        for c in (self.continuous, self.reverse, self.restart):
            c.toggled.connect(self._later)
        self.start.valueChanged.connect(self._later)
        self.dem.layerChanged.connect(lambda *_: self._sample_route())
        self.earlier.checkedItemsChanged.connect(lambda *_: self._sample_route())
        self.route.currentIndexChanged.connect(lambda *_: self._sample_route())
        self.btn_reload.clicked.connect(self.rebuild)
        self.btn_map.toggled.connect(self._toggle_tool)
        self.btn_png.clicked.connect(self._save_png)
        self.btn_csv.clicked.connect(self._save_csv)
        self.profile.kpHovered.connect(self._profile_hover)
        self.canvas.mapToolSet.connect(self._tool_changed)
        project = QgsProject.instance()
        project.layersAdded.connect(self._rasters_changed)
        project.layersRemoved.connect(self._rasters_changed)
        self._rasters_changed()
        self._layer_changed(self.layer.currentLayer())

    # ---- routes ------------------------------------------------------
    def _later(self, *_):
        self._timer.start()

    def _rasters_changed(self, *_):
        checked = set(self.earlier.checkedItemsData())
        self.earlier.blockSignals(True)
        self.earlier.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.providerType() == "gdal":
                self.earlier.addItemWithCheckState(lyr.name(), Qt.CheckState.Checked if lyr.id() in checked else Qt.CheckState.Unchecked, lyr.id())
        self.earlier.blockSignals(False)
        if checked - set(self.earlier.checkedItemsData()):
            self._sample_route()

    def _layer_changed(self, layer):
        for c in (self.group, self.order):
            c.blockSignals(True)
            c.setLayer(layer)
            c.setField("")
            c.blockSignals(False)
        self.rebuild()

    def rebuild(self, *_):
        self._timer.stop()
        self._cache = {}
        self.clear_marks()
        layer, problem = self.layer.currentLayer(), ""
        self.routes = []
        grouped = bool(self.group.currentField())
        self.continuous.setEnabled(grouped)
        self.order.setEnabled(grouped and self.continuous.isChecked())
        self.restart.setEnabled(not (grouped and self.continuous.isChecked()))
        if layer is None:
            problem = tr("Select a line layer.")
        elif not is_metric(layer.crs()):
            problem = tr("The line layer must use a projected coordinate system in metres (for example EPSG:3826). Reproject it first.")
        elif layer.featureCount() > MAX_LINES:
            problem = tr("This layer has more than {n:,} lines, which is too many for the panel.", n=MAX_LINES)
        else:
            try:
                order = self.order.currentField() if self.order.isEnabled() else ""
                lines, _ = read_lines(layer, self.group.currentField(), order, False)
                self.routes = build_routes(lines, self.group.currentField(), grouped and self.continuous.isChecked(), order, self.start.value(), self.reverse.isChecked(),
                                           self.restart.isEnabled() and self.restart.isChecked())
                self.crs = layer.crs()
                problem = "" if self.routes else tr("No usable line was found in the input.")
            except QgsProcessingException as e:
                problem = str(e)
        keep = self.route.currentText()
        self.route.blockSignals(True)
        self.route.clear()
        self.route.addItems([r[1] for r in self.routes])
        self.route.setCurrentIndex(max(0, self.route.findText(keep)) if self.routes else -1)
        self.route.blockSignals(False)
        self.btn_map.setEnabled(bool(self.routes))
        if not self.routes:
            self.btn_map.setChecked(False)
        self.info.setText(problem)
        self._sample_route()

    def current(self):
        i = self.route.currentIndex()
        return self.routes[i] if 0 <= i < len(self.routes) else None

    def _sample_route(self):
        """Sample the rasters along the current route, at most MAX_SAMPLES nodes."""
        self._sampler.stop()
        self.samples = []
        cur, dem = self.current(), self.dem.currentLayer()
        if cur is None or dem is None:
            self.profile.set_data([], "" if cur is None else tr("Choose an elevation raster to see the profile."))
            self._buttons()
            return
        route = cur[2]
        layers = [dem] + [lyr for lyr in (QgsProject.instance().mapLayer(i) for i in self.earlier.checkedItemsData()) if lyr is not None and lyr is not dem][:3]
        rasters = [Raster(lyr) for lyr in layers if lyr.crs().isValid()]
        key = (self.route.currentIndex(), tuple(lyr.id() for lyr in layers))
        if key in self._cache:
            self.samples, self.names, series = self._cache[key]
            self.profile.set_data(series, tr("The raster has no values along this route."))
            self._buttons()
            return
        for r in rasters:
            r.connect_to(self.crs, QgsProject.instance().transformContext())
        step = max(1.0, route.length / MAX_SAMPLES) if route.length > 100 else route.length / 100
        nodes = route.nodes(step, False)
        self.samples = [(n.kp, n.x, n.y, [r.value(n.x, n.y) for r in rasters]) for n in nodes]
        series = []
        for i, r in enumerate(rasters):
            runs, run, prev = [], [], None
            for n, s in zip(nodes, self.samples):
                if run and (s[3][i] is None or route.is_break(prev, n)):
                    runs.append(run)
                    run = []
                if s[3][i] is not None:
                    run.append((n.kp, s[3][i]))
                prev = n
            series.append((r.name, runs + ([run] if run else [])))
        self.names = [r.name for r in rasters]
        if len(self._cache) >= 50:
            self._cache.clear()
        self._cache[key] = (self.samples, self.names, series)
        self.profile.set_data(series, tr("The raster has no values along this route."))
        self._buttons()

    def _buttons(self):
        for b in (self.btn_png, self.btn_csv):
            b.setEnabled(self.profile.view is not None)

    # ---- map ---------------------------------------------------------
    def _toggle_tool(self, on):
        if on:
            self.canvas.setMapTool(self.tool)
        elif self.canvas.mapTool() is self.tool:
            self.canvas.unsetMapTool(self.tool)

    def _tool_changed(self, new, _old=None):
        self.btn_map.blockSignals(True)
        self.btn_map.setChecked(new is self.tool)
        self.btn_map.blockSignals(False)

    def _xform(self, to_map=False):
        a, b = self.crs, self.canvas.mapSettings().destinationCrs()
        return QgsCoordinateTransform(*((a, b) if to_map else (b, a)), QgsProject.instance())

    def find(self, map_point):
        """(route index, Location, x, y) for a map position, or None."""
        if not self.routes:
            return None
        try:
            p = self._xform().transform(QgsPointXY(map_point))
        except QgsCsException:
            return None
        if not (math.isfinite(p.x()) and math.isfinite(p.y())):
            return None
        i = self.route.currentIndex()
        among = range(len(self.routes)) if self.follow.isChecked() else [i]
        best = min(((abs(loc.offset), k, loc) for k, loc in ((k, self.routes[k][2].locate(p.x(), p.y())) for k in among)), key=lambda t: t[:2])
        return best[1], best[2], p.x(), p.y()

    def describe(self, hit):
        k, loc, x, y = hit
        side = tr("right") if loc.offset > 0 else tr("left")
        text = f"{self.routes[k][1]}  {format_kp(loc.kp)}  DCC {round(loc.offset, 2) + 0.0:+.2f} m" + (f" ({side})" if abs(loc.offset) >= 0.005 else "")
        return text + ("  " + tr("past route end") if loc.beyond_end else "")

    def map_hover(self, map_point):
        hit = self.find(map_point)
        if hit is None:
            return ""
        k, loc, _, _ = hit
        if k != self.route.currentIndex():
            self.route.blockSignals(True)
            self.route.setCurrentIndex(k)
            self.route.blockSignals(False)
            self.profile.set_data([], "")
            self._sampler.start()
        self._mark(loc.x, loc.y, map_point)
        self.profile.set_cursor(loc.kp)
        text = self.describe(hit)
        self.info.setText(text)
        return text

    def map_click(self, map_point):
        hit = self.find(map_point)
        if hit is None:
            return
        text = f"{self.describe(hit)}  E {hit[2]:.3f}  N {hit[3]:.3f}"
        QGuiApplication.clipboard().setText(text)
        self.info.setText(tr("Copied: {text}", text=text))

    def _mark(self, x, y, map_point=None):
        try:
            on_map = self._xform(True).transform(QgsPointXY(x, y))
        except QgsCsException:
            return
        if self.marker is None:
            self.marker = QgsVertexMarker(self.canvas)
            self.marker.setColor(QColor("#dc3c3d"))
            self.marker.setIconType(QgsVertexMarker.ICON_CIRCLE)
            self.marker.setIconSize(12)
            self.marker.setPenWidth(3)
            self.link = QgsRubberBand(self.canvas, QgsWkbTypes.LineGeometry)
            self.link.setColor(QColor("#dc3c3d"))
            self.link.setWidth(1)
        self.marker.setCenter(on_map)
        self.marker.show()
        self.link.reset(QgsWkbTypes.LineGeometry)
        if map_point is not None:
            self.link.addPoint(QgsPointXY(map_point), False)
            self.link.addPoint(on_map, True)

    def clear_marks(self):
        if self.marker is not None:
            self.marker.hide()
            self.link.reset(QgsWkbTypes.LineGeometry)
        self.profile.set_cursor(None)

    def _profile_hover(self, kp):
        cur = self.current()
        if kp is None or cur is None:
            self.clear_marks()
            return
        pos = cur[2].point_at(kp - cur[2].kp_start)
        if pos:
            self._mark(pos[0], pos[1])
            self.info.setText(f"{cur[1]}  {format_kp(kp)}  E {pos[0]:.3f}  N {pos[1]:.3f}")

    # ---- export ------------------------------------------------------
    def _ask(self, kind):
        name = f"{self.current()[1]}_profile.{kind}"
        path, _ = QFileDialog.getSaveFileName(self, tr("Save as"), name, f"{kind.upper()} (*.{kind})")
        return path if not path or path.lower().endswith("." + kind) else f"{path}.{kind}"

    def save_png(self, path):
        scale = 2
        img = QImage(self.profile.size() * scale, QImage.Format.Format_RGB32)
        img.setDevicePixelRatio(scale)
        self.profile.set_cursor(None)
        p = QPainter(img)
        self.profile.render(p)
        p.end()
        return img.save(path)

    def save_csv(self, path):
        a, b = self.profile.view
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["Route", "KP_Text", "KP", "Easting", "Northing"] + self.names)
            for kp, x, y, vals in self.samples:
                if a <= kp <= b:
                    w.writerow([self.current()[1], format_kp(kp), round(kp, 3), round(x, 3), round(y, 3)] + ["" if v is None else round(v, 3) for v in vals])

    def _save_png(self):
        path = self._ask("png")
        if path:
            self._done(path, None if self.save_png(path) else tr("cannot write the image"))

    def _save_csv(self):
        path = self._ask("csv")
        if path:
            try:
                self.save_csv(path)
                self._done(path, None)
            except OSError as e:
                self._done(path, e)

    def _done(self, path, error):
        self.info.setText(tr("Written: {path}", path=path) if error is None else tr("Could not write {path}: {error}", path=path, error=error))

    # ---- lifetime ----------------------------------------------------
    def changeEvent(self, e):
        if e.type() == QEvent.Type.PaletteChange:
            self.profile.update()
        super().changeEvent(e)

    def closeEvent(self, e):
        self.btn_map.setChecked(False)
        self.clear_marks()
        super().closeEvent(e)

    def shutdown(self):
        self._timer.stop()
        self._sampler.stop()
        self.canvas.unsetMapTool(self.tool)
        self.canvas.mapToolSet.disconnect(self._tool_changed)
        project = QgsProject.instance()
        project.layersAdded.disconnect(self._rasters_changed)
        project.layersRemoved.disconnect(self._rasters_changed)
        if self.marker is not None:
            for item in (self.marker, self.link):
                self.canvas.scene().removeItem(item)
            self.marker = self.link = None
