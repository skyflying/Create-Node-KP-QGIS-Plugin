"""Main window: collects settings and runs the Processing algorithm in the background."""
import datetime
import os

from qgis.core import (Qgis, QgsApplication, QgsProcessingAlgRunnerTask, QgsProcessingContext,
                       QgsProcessingFeatureSourceDefinition, QgsProcessingFeedback, QgsProject, QgsSettings,
                       QgsRasterLayer, QgsVectorLayer)
from qgis.gui import QgsCheckableComboBox, QgsDoubleSpinBox, QgsFieldComboBox, QgsFileWidget, QgsProcessingMapLayerComboBox, QgsRasterBandComboBox, QgsSpinBox
from qgis.PyQt.QtCore import Qt, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                                 QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QSizePolicy, QTabWidget, QVBoxLayout, QWidget)

from ..algorithm import CSV, HTML, PDF, SHP, XLSX, CreateNodesAlgorithm as Alg
from ..compat import is_line
from ..core.naming import safe_filename
from ..i18n import tr
from ..style import style_nodes

KEY = "line_node_processor/"


class _Feedback(QgsProcessingFeedback):
    """Forwards messages to the window; the signal crosses from the worker thread safely."""
    message = pyqtSignal(str, bool)

    def __init__(self):
        super().__init__(False)

    def pushInfo(self, info):
        super().pushInfo(info)
        self.message.emit(info, False)

    def pushWarning(self, warning):
        super().pushWarning(warning)
        self.message.emit("⚠ " + warning, False)

    def reportError(self, error, fatalError=False):
        super().reportError(error, fatalError)
        self.message.emit("✖ " + error, True)


class LineNodeProcessorDialog(QDialog):
    def __init__(self, parent=None, message_bar=None):
        super().__init__(parent)
        self.bar = message_bar
        self.task = self.feedback = self.context = None
        self.folder = ""
        self._measured = None
        self.setWindowTitle(tr("Line Node Processor"))
        self.setMinimumWidth(620)
        self.alg = Alg()
        self.alg.initAlgorithm()

        self.tabs = QTabWidget()
        self.tabs.addTab(self._input_tab(), tr("Input"))
        self.tabs.addTab(self._kp_tab(), tr("KP settings"))
        self.tabs.addTab(self._output_tab(), tr("Outputs"))
        self.log = QPlainTextEdit(readOnly=True)
        self.tabs.addTab(self.log, tr("Log"))

        self.status = QLabel(wordWrap=True)
        self.progress = QProgressBar(textVisible=True)
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        buttons = QDialogButtonBox()
        role = QDialogButtonBox.ButtonRole
        self.btn_open = buttons.addButton(tr("Open folder"), role.HelpRole)
        self.btn_run = buttons.addButton(tr("Run"), role.ActionRole)
        self.btn_close = buttons.addButton(tr("Close"), role.RejectRole)
        self.btn_run.setDefault(True)
        self.btn_open.setVisible(False)
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder)))
        self.btn_run.clicked.connect(self._run_or_cancel)
        self.btn_close.clicked.connect(self.close)
        box = QVBoxLayout(self)
        box.addWidget(self.tabs, 1)
        box.addWidget(self.status)
        box.addWidget(self.progress)
        box.addWidget(buttons)

        self._restore()
        self._line_changed()
        self._dem_changed()
        self._sync()

    # ---- pages -------------------------------------------------------
    @staticmethod
    def _page():
        w = QWidget()
        f = QFormLayout(w)
        f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        f.setVerticalSpacing(10)
        return w, f

    def _input_tab(self):
        w, f = self._page()
        self.line = QgsProcessingMapLayerComboBox(self.alg.parameterDefinition(Alg.INPUT))
        self.line.valueChanged.connect(self._line_changed)
        self.group = QgsFieldComboBox()
        self.group.setAllowEmptyFieldName(True)
        self.group.fieldChanged.connect(lambda *_: self._sync())
        self.group.setToolTip(tr("(None, one route per line)"))
        self.continuous = QCheckBox(tr("KP runs continuously through each group"))
        self.continuous.toggled.connect(lambda *_: self._sync())
        self.order = QgsFieldComboBox()
        self.order.setAllowEmptyFieldName(True)
        self.order.setToolTip(tr("(Layer order)"))
        self.dem = QgsProcessingMapLayerComboBox(self.alg.parameterDefinition(Alg.DEM))
        self.dem.valueChanged.connect(self._dem_changed)
        self.band = QgsRasterBandComboBox()
        self.earlier = QgsCheckableComboBox()
        self.earlier.setDefaultText(tr("(Not used)"))
        self.earlier.setToolTip(tr("Difference = elevation raster − earlier raster, band 1"))
        self.attrs = QCheckBox(tr("Keep original attributes"))
        self.attrs.setChecked(True)
        f.addRow(tr("Line layer"), self.line)
        f.addRow(tr("Group by"), self.group)
        f.addRow("", self.continuous)
        f.addRow(tr("Join order"), self.order)
        f.addRow(tr("Elevation raster"), self.dem)
        f.addRow(tr("Elevation band"), self.band)
        f.addRow(tr("Earlier rasters"), self.earlier)
        f.addRow("", self.attrs)
        return w

    def _kp_tab(self):
        w, f = self._page()
        self.step = QgsDoubleSpinBox()
        self.step.setRange(0, 1e6)
        self.step.setDecimals(3)
        self.step.setSuffix(" m")
        self.step.setSpecialValueText(tr("Vertices only"))
        self.step.setClearValue(10.0)
        self.step.setValue(10.0)
        self.step.valueChanged.connect(lambda *_: self._sync())
        self.vertices = QCheckBox(tr("Keep original vertices"))
        self.vertices.setChecked(True)
        self.vertices.toggled.connect(lambda *_: self._sync())
        self.kp_start = QgsDoubleSpinBox()
        self.kp_start.setRange(-1e8, 1e8)
        self.kp_start.setDecimals(3)
        self.kp_start.setSuffix(" m")
        self.kp_start.setClearValue(0.0)
        self.reverse = QCheckBox(tr("Reverse KP direction"))
        self.restart = QCheckBox(tr("Restart KP at every part of a multipart line"))
        self.align = QCheckBox(tr("Place interval nodes on round KP values"))
        self.align.setChecked(True)
        self.analysis = QCheckBox(tr("Add slope, turn angle and bend radius"))
        self.window = QgsDoubleSpinBox()
        self.window.setRange(0.01, 1e5)
        self.window.setDecimals(2)
        self.window.setSuffix(" m")
        self.window.setClearValue(10.0)
        self.window.setValue(10.0)
        self.window.setToolTip(tr("Length on each side of a node for slope and bend radius (m)"))
        self.analysis.toggled.connect(lambda *_: self._sync())
        self.decimals = QgsSpinBox()
        self.decimals.setRange(0, 6)
        self.decimals.setClearValue(3)
        self.decimals.setValue(3)
        f.addRow(tr("Interval"), self.step)
        f.addRow("", self.vertices)
        f.addRow(tr("Start KP"), self.kp_start)
        f.addRow("", self.reverse)
        f.addRow("", self.restart)
        f.addRow("", self.align)
        f.addRow(tr("Decimal places"), self.decimals)
        f.addRow("", self.analysis)
        f.addRow(tr("Length each side"), self.window)
        return w

    def _output_tab(self):
        w, f = self._page()

        def row(*items):
            h = QHBoxLayout()
            for i in items:
                h.addWidget(i)
            h.addStretch(1)
            return h
        self.out = QgsFileWidget()
        self.out.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.out.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.load = QCheckBox(tr("Add nodes to the map with KP labels"))
        self.gpkg = QCheckBox(tr("GeoPackage (all groups)"))
        self.csv = QCheckBox(tr("CSV (one per group)"))
        self.shp = QCheckBox(tr("Shapefile (one per group)"))
        self.html, self.pdf, self.xlsx = QCheckBox("HTML"), QCheckBox("PDF"), QCheckBox("Excel")
        for c in (self.load, self.gpkg, self.csv, self.html, self.xlsx):
            c.setChecked(True)
        for c in (self.html, self.pdf, self.xlsx):
            c.toggled.connect(lambda *_: self._sync())
        self.title, self.author = QLineEdit(), QLineEdit()
        self.notes = QPlainTextEdit()
        self.notes.setMaximumHeight(64)
        self.notes.setTabChangesFocus(True)
        self.lang = QComboBox()
        self.lang.addItems([tr("Same as QGIS"), "中文", "English"])
        self.node_table = QCheckBox(tr("Print the node table in HTML and PDF reports"))
        f.addRow("", self.load)
        f.addRow(tr("Output folder"), self.out)
        f.addRow(tr("Data files"), self.gpkg)
        f.addRow("", row(self.csv, self.shp))
        f.addRow(tr("Report"), row(self.html, self.pdf, self.xlsx))
        f.addRow(tr("Report title"), self.title)
        f.addRow(tr("Prepared by"), self.author)
        f.addRow(tr("Notes"), self.notes)
        f.addRow(tr("Language"), self.lang)
        f.addRow("", self.node_table)
        return w

    # ---- state -------------------------------------------------------
    def _saved(self):
        return {"continuous": self.continuous, "attrs": self.attrs, "step": self.step, "vertices": self.vertices,
                "align": self.align, "decimals": self.decimals, "load": self.load, "gpkg": self.gpkg, "csv": self.csv,
                "shp": self.shp, "html": self.html, "pdf": self.pdf, "xlsx": self.xlsx, "author": self.author,
                "lang": self.lang, "analysis": self.analysis, "restart": self.restart, "window": self.window, "node_table": self.node_table, "out": self.out}
    # Start KP, direction, title and notes belong to one job, so they are not remembered.

    def _restore(self):
        s = QgsSettings()
        for key, w in self._saved().items():
            if not s.contains(KEY + key):
                continue
            if isinstance(w, QCheckBox):
                w.setChecked(s.value(KEY + key, type=bool))
            elif isinstance(w, QgsDoubleSpinBox):
                w.setValue(s.value(KEY + key, type=float))
            elif isinstance(w, QgsSpinBox):
                w.setValue(s.value(KEY + key, type=int))
            elif isinstance(w, QComboBox):
                w.setCurrentIndex(s.value(KEY + key, type=int))
            elif isinstance(w, QgsFileWidget):
                w.setFilePath(s.value(KEY + key, type=str))
            else:
                w.setText(s.value(KEY + key, type=str))

    def _save(self):
        s = QgsSettings()
        for key, w in self._saved().items():
            s.setValue(KEY + key, w.isChecked() if isinstance(w, QCheckBox) else w.value() if hasattr(w, "value")
                       else w.currentIndex() if isinstance(w, QComboBox) else w.filePath() if isinstance(w, QgsFileWidget) else w.text())

    def _line_layer(self):
        layer = self.line.currentLayer()
        value = self.line.value()
        if layer is None and isinstance(value, str) and value:
            layer = QgsVectorLayer(value, os.path.splitext(os.path.basename(value.split("|")[0]))[0], "ogr")
        ok = isinstance(layer, QgsVectorLayer) and layer.isValid() and is_line(layer.geometryType())
        return layer if ok else None

    def _line_changed(self, *_):
        layer = self._line_layer()
        self._layer = layer  # keeps an external file's layer alive for the field lists
        self.group.setLayer(layer)
        self.order.setLayer(layer)
        self._measured = None
        if layer is not None and 0 <= layer.featureCount() <= 20000:
            value = self.line.value()
            selected = isinstance(value, QgsProcessingFeatureSourceDefinition) and value.selectedFeaturesOnly
            n = length = verts = 0
            for f in (layer.getSelectedFeatures() if selected else layer.getFeatures()):
                g = f.geometry()
                if not g.isNull():
                    n, length, verts = n + 1, length + g.length(), verts + g.constGet().nCoordinates()
            self._measured = (n, length, verts)
        self._sync()

    def _dem_changed(self, *_):
        self.band.setLayer(self.dem.currentLayer())
        self.band.setEnabled(self.dem.currentLayer() is not None)
        self.earlier.setEnabled(bool(self.dem.value()))

    def showEvent(self, e):
        """The list of earlier rasters follows the project each time the window opens."""
        self.refresh_rasters()
        super().showEvent(e)

    def refresh_rasters(self):
        checked = set(self.earlier.checkedItemsData())
        self.earlier.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsRasterLayer) and lyr.providerType() == "gdal":
                self.earlier.addItemWithCheckState(lyr.name(), Qt.CheckState.Checked if lyr.id() in checked else Qt.CheckState.Unchecked, lyr.id())

    def _sync(self):
        if not hasattr(self, "btn_run"):
            return
        grouped = bool(self.group.currentField())
        self.continuous.setEnabled(grouped)
        self.order.setEnabled(grouped and self.continuous.isChecked())
        self.restart.setEnabled(not (grouped and self.continuous.isChecked()))
        self.vertices.setEnabled(self.step.value() > 0)
        self.align.setEnabled(self.step.value() > 0)
        self.window.setEnabled(self.analysis.isChecked())
        paged = self.html.isChecked() or self.pdf.isChecked()
        for w in (self.title, self.author, self.notes, self.lang):
            w.setEnabled(paged or self.xlsx.isChecked())
        self.node_table.setEnabled(paged)
        if self.task is not None:
            return
        if self._line_layer() is None:
            self.status.setText(tr("Select a line layer to see an estimate."))
        elif self._measured:
            n, length, verts = self._measured
            step = self.step.value()
            nodes = (length / step + n if step > 0 else 0) + (verts if step <= 0 or self.vertices.isChecked() else n)
            self.status.setText(tr("{lines:,} lines, {km:,.3f} km, about {nodes:,} nodes", lines=n, km=length / 1000, nodes=int(nodes)))
        else:
            self.status.setText("")

    # ---- run ---------------------------------------------------------
    def parameters(self):
        """Algorithm parameters, or an error text."""
        layer = self._line_layer()
        if layer is None:
            return tr("Select a line layer.")
        files = [i for i, c in ((CSV, self.csv), (SHP, self.shp)) if c.isChecked()]
        reports = [i for i, c in ((HTML, self.html), (PDF, self.pdf), (XLSX, self.xlsx)) if c.isChecked()]
        to_disk = bool(files or reports or self.gpkg.isChecked())
        if not to_disk and not self.load.isChecked():
            return tr("Select at least one output.")
        out = self.out.filePath().strip()
        if to_disk and not out:
            return tr("Select an output folder.")
        step = self.step.value()
        label = "verts" if step <= 0 else f"{step:g}m"
        name = safe_filename(layer.name())
        folder = None
        if to_disk:  # one new folder per run, so earlier results are never overwritten
            base = os.path.join(out, f"{name}_{label}_{datetime.datetime.now():%Y%m%d-%H%M%S}")
            folder, n = base, 2
            while os.path.exists(folder):
                folder, n = f"{base}_{n}", n + 1
        sink = os.path.join(folder, f"{name}_{label}_nodes.gpkg") if self.gpkg.isChecked() else "TEMPORARY_OUTPUT" if self.load.isChecked() else None
        grouped = self.group.currentField()
        return {Alg.INPUT: self.line.value(), Alg.GROUP: grouped or None, Alg.CONTINUOUS: bool(grouped) and self.continuous.isChecked(),
                Alg.ORDER: (self.order.currentField() or None) if grouped and self.continuous.isChecked() else None,
                Alg.STEP: step, Alg.VERTICES: self.vertices.isChecked(), Alg.KP_START: self.kp_start.value(),
                Alg.REVERSE: self.reverse.isChecked(),
                Alg.RESTART: self.restart.isEnabled() and self.restart.isChecked(), Alg.ALIGN: self.align.isChecked(), Alg.DEM: self.dem.value() or None,
                Alg.BAND: max(1, self.band.currentBand()), Alg.ATTRS: self.attrs.isChecked(), Alg.DECIMALS: self.decimals.value(),
                Alg.OUTPUT: sink, Alg.FOLDER: folder, Alg.FILES: files, Alg.REPORTS: reports, Alg.PREFIX: name,
                Alg.TITLE: self.title.text().strip(), Alg.AUTHOR: self.author.text().strip(), Alg.NOTES: self.notes.toPlainText().strip(),
                Alg.EARLIER: [i for i in self.earlier.checkedItemsData() if QgsProject.instance().mapLayer(i)] if self.dem.value() else [],
                Alg.ANALYSIS: self.analysis.isChecked(), Alg.WINDOW: self.window.value(), Alg.LANG: self.lang.currentIndex(), Alg.NODE_TABLE: self.node_table.isChecked()}

    def _run_or_cancel(self):
        if self.task is not None:
            self.feedback.cancel()
            self.btn_run.setEnabled(False)
            return
        params = self.parameters()
        if isinstance(params, str):
            QMessageBox.warning(self, self.windowTitle(), params)
            return
        self.start(params)

    def start(self, params):
        self._save()
        self.log.clear()
        self.folder = params[Alg.FOLDER] or ""
        self.context = QgsProcessingContext()
        self.context.setProject(QgsProject.instance())
        self.feedback = _Feedback()
        self.context.setFeedback(self.feedback)
        self.feedback.message.connect(lambda text, _: self.log.appendPlainText(text))
        self.feedback.progressChanged.connect(lambda v: self.progress.setValue(int(v)))
        alg = self.alg.create()
        ok, msg = alg.checkParameterValues(params, self.context)
        if not ok:
            self.feedback = None
            QMessageBox.warning(self, self.windowTitle(), msg)
            return
        if self.folder:
            try:
                os.makedirs(self.folder)
            except OSError as e:
                QMessageBox.critical(self, self.windowTitle(), tr("Could not write {path}: {error}", path=self.folder, error=e))
                return
        self._load = self.load.isChecked()
        self._name = f"{self._line_layer().name()} KP"
        self.btn_run.setText(tr("Cancel"))
        self.btn_open.setVisible(False)
        self.tabs.setEnabled(False)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.status.setText(tr("Running…"))
        self.task = QgsProcessingAlgRunnerTask(alg, params, self.context, self.feedback)
        self.task.executed.connect(self._finished)
        QgsApplication.taskManager().addTask(self.task)

    def _finished(self, ok, results):
        cancelled = self.feedback.isCanceled()
        self.task = None
        self.tabs.setEnabled(True)
        self.btn_run.setText(tr("Run"))
        self.btn_run.setEnabled(True)
        self.progress.setVisible(False)
        if not ok:
            if self.folder and os.path.isdir(self.folder) and not os.listdir(self.folder):
                os.rmdir(self.folder)
            text = tr("Cancelled") if cancelled else tr("The run failed. See the Log tab.")
            if self.folder and os.path.isdir(self.folder):
                text += "\n" + tr("Files written before it stopped are incomplete results: {folder}", folder=self.folder)
                self.btn_open.setVisible(True)
            self.status.setText(text)
            if not cancelled:
                self.tabs.setCurrentWidget(self.log)
                self._notify(text, Qgis.MessageLevel.Critical)
            return
        if self._load and results.get(Alg.OUTPUT):
            layer = self.context.takeResultLayer(results[Alg.OUTPUT]) or QgsVectorLayer(results[Alg.OUTPUT], self._name, "ogr")
            layer.setName(self._name)
            style_nodes(layer)
            QgsProject.instance().addMapLayer(layer)
        self.btn_open.setVisible(bool(self.folder))
        nodes, warned = results["NODE_COUNT"], results["WARNING_COUNT"]
        text = tr("Finished. {nodes:,} nodes in {folder}", nodes=nodes, folder=os.path.basename(self.folder)) if self.folder \
            else tr("Finished. {nodes:,} nodes added to the map.", nodes=nodes)
        if warned:
            text += "\n" + tr("Finished with {n} warning(s). See the Log tab.", n=warned)
        self.status.setText(text)
        self._notify(text.replace("\n", " "), Qgis.MessageLevel.Warning if warned else Qgis.MessageLevel.Success)

    def _notify(self, text, level):
        if self.bar is not None:
            self.bar.pushMessage(tr("Line Node Processor"), text, level, 8)

    def shutdown(self):
        """Called when the plugin is unloaded."""
        if self.task is not None:
            self.task.executed.disconnect(self._finished)
            self.feedback.cancel()
            self.task.waitForFinished(10000)
            self.task = None
