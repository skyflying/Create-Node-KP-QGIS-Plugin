"""The one calculation used by the dialog, the Processing toolbox, models and qgis_process."""
import datetime
import math
import os

from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsFeature,
                       QgsFeatureSink, QgsFields, QgsGeometry, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm,
                       QgsProcessingException, QgsProcessingOutputNumber, QgsProcessingParameterBand,
                       QgsProcessingParameterBoolean, QgsProcessingParameterDefinition, QgsProcessingParameterEnum,
                       QgsProcessingParameterFeatureSink, QgsProcessingParameterFeatureSource,
                       QgsProcessingParameterField, QgsProcessingParameterFolderDestination,
                       QgsProcessingParameterMultipleLayers, QgsProcessingParameterNumber, QgsProcessingParameterRasterLayer,
                       QgsProcessingParameterString, QgsWkbTypes)

from .compat import DOUBLE, LONGLONG, STRING, field, is_metric, is_null, plain, plugin_version
from .core.chainage import measure
from .core.kp import format_kp
from .core.naming import UniqueNames, safe_filename
from .i18n import make_tr, qgis_language, tr
from .infra.raster import Raster
from .infra.writers import write_csv, write_shp
from .report.html import write_html
from .report.model import Compare, ReportData, RouteReport, analysis_tables
from .report.pdf import write_pdf
from .report.xlsx import write_xlsx
from .routes import build_routes, read_lines
from .style import NodeStyler

NODE_LIMIT = 5_000_000
CSV, SHP = 0, 1
HTML, PDF, XLSX = 0, 1, 2


class CreateNodesAlgorithm(QgsProcessingAlgorithm):
    INPUT, GROUP, CONTINUOUS, ORDER = "INPUT", "GROUP_FIELD", "CONTINUOUS_KP", "ORDER_FIELD"
    STEP, VERTICES, KP_START, REVERSE, ALIGN = "INTERVAL", "KEEP_VERTICES", "KP_START", "REVERSE", "ALIGN_KP"
    DEM, BAND, ATTRS, DECIMALS = "ELEVATION", "BAND", "KEEP_ATTRIBUTES", "DECIMALS"
    OUTPUT, FOLDER, FILES, REPORTS = "OUTPUT", "OUTPUT_FOLDER", "FILES", "REPORTS"
    PREFIX, TITLE, AUTHOR, NOTES = "PREFIX", "REPORT_TITLE", "REPORT_AUTHOR", "REPORT_NOTES"
    LANG, NODE_TABLE = "REPORT_LANGUAGE", "REPORT_NODE_TABLE"
    EARLIER, ANALYSIS, WINDOW = "EARLIER_RASTERS", "ANALYSIS", "ANALYSIS_LENGTH"
    RESTART = "RESTART_PARTS"

    def createInstance(self):
        return CreateNodesAlgorithm()

    def name(self):
        return "createkpnodes"

    def displayName(self):
        return tr("Create KP nodes along lines")

    def group(self):
        return tr("KP and nodes")

    def groupId(self):
        return "kpnodes"

    def shortHelpString(self):
        return "\n\n".join(tr(t) for t in (
            "KP and 2D length are measured along the line in the plane of the coordinate system; no map scale factor correction is applied.",
            "3D length adds the elevation difference between consecutive nodes, so it depends on the interval. Where an elevation is missing, the 2D length is used.",
            "Elevation is the value of the raster cell under the node, in the vertical datum of the raster.",
            "Azimuth is the grid azimuth from the previous node to the current one (0° = grid north)."))

    def initAlgorithm(self, config=None):
        num, text = QgsProcessingParameterNumber, QgsProcessingParameterString

        def add(p, advanced=False):
            if advanced:
                p.setFlags(p.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
            self.addParameter(p)
        add(QgsProcessingParameterFeatureSource(self.INPUT, tr("Input line layer"), [QgsProcessing.TypeVectorLine]))
        add(QgsProcessingParameterField(self.GROUP, tr("Group field"), parentLayerParameterName=self.INPUT, optional=True))
        add(QgsProcessingParameterBoolean(self.CONTINUOUS, tr("KP runs continuously through each group"), False))
        add(QgsProcessingParameterField(self.ORDER, tr("Order field for joining lines in a group"), parentLayerParameterName=self.INPUT, optional=True), True)
        add(QgsProcessingParameterBoolean(self.RESTART, tr("Restart KP at every part of a multipart line"), False))
        add(num(self.STEP, tr("Interval (m), 0 = original vertices only"), num.Double, 10.0, minValue=0.0))
        add(QgsProcessingParameterBoolean(self.VERTICES, tr("Keep original vertices"), True))
        add(num(self.KP_START, tr("Start KP (m)"), num.Double, 0.0))
        add(QgsProcessingParameterBoolean(self.REVERSE, tr("Reverse KP direction"), False))
        add(QgsProcessingParameterBoolean(self.ALIGN, tr("Place interval nodes on round KP values"), True), True)
        add(QgsProcessingParameterRasterLayer(self.DEM, tr("Elevation raster"), optional=True))
        add(QgsProcessingParameterBand(self.BAND, tr("Elevation band"), 1, self.DEM, optional=True), True)
        add(QgsProcessingParameterMultipleLayers(self.EARLIER, tr("Earlier rasters to compare (difference = elevation raster − earlier raster, band 1)"), QgsProcessing.TypeRaster, optional=True), True)
        add(QgsProcessingParameterBoolean(self.ANALYSIS, tr("Add slope, turn angle and bend radius"), False))
        add(num(self.WINDOW, tr("Length on each side of a node for slope and bend radius (m)"), num.Double, 10.0, minValue=0.01), True)
        add(QgsProcessingParameterBoolean(self.ATTRS, tr("Keep original attributes"), True))
        add(num(self.DECIMALS, tr("Decimal places for lengths and coordinates"), num.Integer, 3, minValue=0, maxValue=6), True)
        add(QgsProcessingParameterFeatureSink(self.OUTPUT, tr("KP nodes"), QgsProcessing.TypeVectorPoint, optional=True, createByDefault=True))
        add(QgsProcessingParameterFolderDestination(self.FOLDER, tr("Output folder for files and reports"), optional=True, createByDefault=False))
        add(QgsProcessingParameterEnum(self.FILES, tr("Files per group"), [tr("CSV (one per group)"), tr("Shapefile (one per group)")], allowMultiple=True, optional=True, defaultValue=[]))
        add(QgsProcessingParameterEnum(self.REPORTS, tr("Reports"), [tr("HTML report"), tr("PDF report"), tr("Excel workbook")], allowMultiple=True, optional=True, defaultValue=[]))
        add(text(self.PREFIX, tr("File name prefix"), optional=True), True)
        add(text(self.TITLE, tr("Report title"), optional=True), True)
        add(text(self.AUTHOR, tr("Prepared by"), optional=True), True)
        add(text(self.NOTES, tr("Notes"), multiLine=True, optional=True), True)
        add(QgsProcessingParameterEnum(self.LANG, tr("Report language"), [tr("Same as QGIS"), "中文", "English"], defaultValue=0), True)
        add(QgsProcessingParameterBoolean(self.NODE_TABLE, tr("Print the node table in HTML and PDF reports"), False), True)
        self.addOutput(QgsProcessingOutputNumber("NODE_COUNT", tr("Nodes")))
        self.addOutput(QgsProcessingOutputNumber("WARNING_COUNT", tr("Checks")))

    def checkParameterValues(self, parameters, context):
        ok, msg = super().checkParameterValues(parameters, context)
        if not ok:
            return ok, msg
        if self.parameterAsString(parameters, self.GROUP, context) and self.parameterAsBool(parameters, self.CONTINUOUS, context) \
                and self.parameterAsBool(parameters, self.RESTART, context):
            return False, tr("KP cannot both run continuously through a group and restart at every part. Choose one.")
        if (self.parameterAsEnums(parameters, self.FILES, context) or self.parameterAsEnums(parameters, self.REPORTS, context)) \
                and not self.parameterAsString(parameters, self.FOLDER, context):
            return False, tr("Choose an output folder to write files or reports.")
        return True, ""

    def prepareAlgorithm(self, parameters, context, feedback):
        # Layers belong to the main thread: take an independent provider copy here.
        self._raster = None
        dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
        earlier = self.parameterAsLayerList(parameters, self.EARLIER, context)
        self._earlier = []
        if earlier and dem is None:
            raise QgsProcessingException(tr("Choose an elevation raster to compare the earlier rasters with."))
        if dem is not None:
            band = self.parameterAsInt(parameters, self.BAND, context) or 1
            if not 1 <= band <= dem.bandCount():
                raise QgsProcessingException(tr("The elevation raster has no band {band}.", band=band))
            for layer in [dem] + earlier:
                if not layer.crs().isValid():
                    raise QgsProcessingException(tr("The elevation raster has no coordinate system."))
            self._raster = Raster(dem, band)
            self._earlier = [Raster(r) for r in earlier]
            names = UniqueNames([dem.name()])
            for r in self._earlier:
                r.name = names.take(r.name)
        src = self.parameterDefinition(self.INPUT)
        layer = self.parameterAsVectorLayer(parameters, src.name(), context)
        self._layer_name = layer.name() if layer else ""
        return True

    # ------------------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):
        source = self.parameterAsSource(parameters, self.INPUT, context)
        if source is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, self.INPUT))
        crs = source.sourceCrs()
        if not crs.isValid():
            raise QgsProcessingException(tr("The line layer has no coordinate system."))
        if not is_metric(crs):
            raise QgsProcessingException(tr("The line layer must use a projected coordinate system in metres (for example EPSG:3826). Reproject it first."))

        group_field = self.parameterAsString(parameters, self.GROUP, context)
        order_field = self.parameterAsString(parameters, self.ORDER, context)
        continuous = bool(group_field) and self.parameterAsBool(parameters, self.CONTINUOUS, context)
        restart = self.parameterAsBool(parameters, self.RESTART, context)
        step = self.parameterAsDouble(parameters, self.STEP, context)
        keep = self.parameterAsBool(parameters, self.VERTICES, context) or step <= 0
        kp_start = self.parameterAsDouble(parameters, self.KP_START, context)
        reverse = self.parameterAsBool(parameters, self.REVERSE, context)
        align = self.parameterAsBool(parameters, self.ALIGN, context)
        keep_attrs = self.parameterAsBool(parameters, self.ATTRS, context)
        dec = self.parameterAsInt(parameters, self.DECIMALS, context)
        folder = self.parameterAsString(parameters, self.FOLDER, context)
        files = set(self.parameterAsEnums(parameters, self.FILES, context))
        reports = set(self.parameterAsEnums(parameters, self.REPORTS, context))
        node_table = self.parameterAsBool(parameters, self.NODE_TABLE, context)
        analysis = self.parameterAsBool(parameters, self.ANALYSIS, context)
        window = self.parameterAsDouble(parameters, self.WINDOW, context) if analysis else 0.0
        lang = self.parameterAsEnum(parameters, self.LANG, context)
        rtr = make_tr({1: "zh", 2: "en"}.get(lang, qgis_language()))
        source_name = self._layer_name or source.sourceName()

        lines, skipped = read_lines(source, group_field, order_field, keep_attrs, feedback.isCanceled)
        if skipped:
            feedback.pushWarning(tr("{n} feature(s) without usable geometry were skipped.", n=skipped))
        if not lines:
            raise QgsProcessingException(tr("No usable line was found in the input."))

        routes = build_routes(lines, group_field, continuous, order_field, kp_start, reverse, restart)
        expected = sum(r.estimate_nodes(step, keep) for _, _, r in routes)
        if expected > NODE_LIMIT:
            raise QgsProcessingException(tr("This would create about {n:,} nodes (limit {limit:,}). Use a larger interval.", n=expected, limit=NODE_LIMIT))

        fields, attr_index = self._fields(source.fields(), group_field, keep_attrs, analysis, bool(self._raster), [x.name for x in self._earlier], restart)
        columns = [f.name() for f in fields]
        sink, dest = self.parameterAsSink(parameters, self.OUTPUT, context, fields, QgsWkbTypes.Point, crs)
        if parameters.get(self.OUTPUT) is not None and sink is None:
            raise QgsProcessingException(self.invalidSinkError(parameters, self.OUTPUT))

        tc = context.transformContext()
        to_wgs = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), tc)
        for raster in ([self._raster] if self._raster else []) + self._earlier:
            raster.connect_to(crs, tc)

        if folder and (files or reports):
            os.makedirs(folder, exist_ok=True)
        label = "verts" if step <= 0 else f"{step:g}"
        want_rows = XLSX in reports or (node_table and reports)
        file_names = UniqueNames()
        by_group = {}
        for item in routes:
            by_group.setdefault(item[0], []).append(item)

        report_routes, warnings, report_warnings = [], [], []

        def warn(key, **kw):
            warnings.append(tr(key, **kw))
            report_warnings.append(rtr(key, **kw))
            feedback.pushWarning(warnings[-1])

        done = total_nodes = 0
        for gname, members in by_group.items():
            g_rows, g_feats = [], []
            for _, rname, route in members:
                if feedback.isCanceled():
                    raise QgsProcessingException(tr("Cancelled"))
                nodes = route.nodes(step, keep, align)
                if self._raster:
                    self._sample(route, nodes, window, feedback)
                stats = measure(route, nodes, bool(self._raster))
                if analysis:
                    route.analyse_bends(nodes, window)
                    stats.add_extremes(nodes)
                rows = []
                for i, n in enumerate(nodes):
                    if i % 2000 == 0:
                        if feedback.isCanceled():
                            raise QgsProcessingException(tr("Cancelled"))
                        feedback.setProgress(90.0 * (done + i) / max(expected, 1))
                    pt = QgsPointXY(n.x, n.y)
                    try:
                        ll = to_wgs.transform(pt)
                        lon, lat = round(ll.x(), 8), round(ll.y(), 8)
                    except QgsCsException:
                        lon = lat = None
                    line = n.source
                    gval = line.group if group_field else gname

                    def r(v):
                        return None if v is None else round(v, dec) + 0.0  # + 0.0 turns -0.0 into 0.0
                    base = [lon, lat, r(n.x), r(n.y), r(n.elev), r(n.distance), r(n.length3d),
                            None if n.azimuth is None else round(n.azimuth, 3) % 360.0, r(n.kp), r(n.total3d),
                            gval, format_kp(n.kp), n.kind, line.fid]
                    if restart:
                        base.append(route.part_no)
                    if analysis:
                        if self._raster:
                            base.append(None if n.slope is None else round(n.slope, 3) + 0.0)
                        base += [None if n.turn is None else round(n.turn, 3) + 0.0, r(n.radius)]
                    for z in n.compare:
                        base += [r(z), None if z is None or n.elev is None else r(n.elev - z)]
                    attrs = base + [line.attrs[k] for k in attr_index]
                    if sink is not None or SHP in files:
                        f = QgsFeature(fields)
                        f.setGeometry(QgsGeometry.fromPointXY(pt))
                        f.setAttributes([None if is_null(v) else v for v in attrs])
                        if sink is not None and not sink.addFeature(f, QgsFeatureSink.FastInsert):
                            raise QgsProcessingException(self.writeFeatureError(sink, parameters, self.OUTPUT))
                        if SHP in files:
                            g_feats.append(f)
                    if CSV in files or want_rows:
                        rows.append([plain(v) for v in attrs])
                done += len(nodes)
                total_nodes += len(nodes)

                for g in route.gaps:
                    key = ("{route}: gap of {size:.2f} m at {kp}, before part {part}; that part may be drawn in the opposite direction. The gap is not counted in KP."
                           if g.maybe_reversed else "{route}: gap of {size:.2f} m at {kp}, before part {part}; the gap is not counted in KP.")
                    warn(key, route=rname, size=g.size, kp=format_kp(kp_start + g.chain), part=g.part + 1)
                if stats.missing:
                    warn("{route}: {n} of {total} nodes have no elevation; {length:.1f} m of 3D length uses the 2D length instead.",
                         route=rname, n=stats.missing, total=stats.nodes, length=stats.fallback2d)
                for i, x in enumerate(self._earlier):
                    lost = sum(n.compare[i] is None for n in nodes)
                    if lost:
                        warn("{route}: {n} of {total} nodes have no value in {raster}, so they have no difference.", route=rname, n=lost, total=len(nodes), raster=x.name)
                if CSV in files:
                    g_rows += rows
                if reports:
                    def runs(value, route=route, nodes=nodes):
                        return self._runs(route, nodes, value)
                    rep = RouteReport(rname, gname, len({p[0].fid for p in route.parts}), stats, route.gaps, columns,
                                      rows if want_rows else [], runs(lambda n: n.elev), [c for _, c, _ in route.parts])
                    rep.compare = [Compare(x.name, nodes, i, runs) for i, x in enumerate(self._earlier)]
                    report_routes.append(rep)
            if files:
                stem = file_names.take(f"{safe_filename(gname)}_{label}_node")
                if CSV in files:
                    self._write(os.path.join(folder, stem + ".csv"), feedback, lambda p: write_csv(p, columns, g_rows))
                if SHP in files:
                    renamed, cut = self._write(os.path.join(folder, stem + ".shp"), feedback, lambda p: write_shp(p, fields, g_feats, crs, tc))
                    if renamed:
                        feedback.pushInfo(tr("Shapefile column names were shortened in {file}: {pairs}", file=stem + ".shp",
                                             pairs=", ".join(f"{a} → {b}" for a, b in renamed.items())))
                    if cut:
                        warn("{n} text value(s) were cut to fit the 254-byte Shapefile limit in {file}.", n=cut, file=stem + ".shp")

        if sink is not None:
            sink.finalize() if hasattr(sink, "finalize") else sink.flushBuffer()
        del sink

        if reports:
            title = self.parameterAsString(parameters, self.TITLE, context) or f'{source_name} {rtr("KP node report")}'.strip()

            def yn(v):
                return rtr("Yes" if v else "No")
            settings = [(rtr("Input layer"), source_name), (rtr("Coordinate system"), f"{crs.authid()} {crs.description()}".strip()),
                        (rtr("Interval (m)"), rtr("original vertices only") if step <= 0 else f"{step:g}"), (rtr("Keep original vertices"), yn(keep)),
                        (rtr("Group field"), group_field or rtr("None")), (rtr("KP runs continuously through each group"), yn(continuous)),
                        (rtr("Restart KP at every part of a multipart line"), yn(restart)),
                        (rtr("Start KP (m)"), f"{kp_start:g}" if abs(kp_start) < 1e5 else f"{kp_start:.3f}"), (rtr("Reverse KP direction"), yn(reverse)),
                        (rtr("Place interval nodes on round KP values"), yn(align)),
                        (rtr("Elevation raster"), f'{self._raster.name} ({self._raster.crs.authid()}, {rtr("Band")} {self._raster.band})' if self._raster else rtr("None"))]
            if self._earlier:
                settings.append((rtr("Earlier rasters"), ", ".join(x.name for x in self._earlier)))
            if analysis:
                settings.append((rtr("Length on each side of a node for slope and bend radius (m)"), f"{window:g}"))
            if continuous:
                settings.insert(7, (rtr("Order field for joining lines in a group"), order_field or rtr("None")))
            data = ReportData(title, self.parameterAsString(parameters, self.AUTHOR, context), self.parameterAsString(parameters, self.NOTES, context),
                              datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), f"Line Node Processor {plugin_version()} / QGIS {Qgis.QGIS_VERSION.split('-')[0]}",
                              settings, report_routes, report_warnings, bool(self._raster), dec, node_table)
            data.analysis, data.window = analysis, window
            data.tables = analysis_tables(data, rtr)
            prefix = safe_filename(self.parameterAsString(parameters, self.PREFIX, context) or source_name or "KP")
            stem = os.path.join(folder, f"{prefix}_{label}_report")
            jobs = [(HTML, ".html", lambda p: write_html(p, data, rtr)), (PDF, ".pdf", lambda p: write_pdf(p, data, rtr, feedback.isCanceled)),
                    (XLSX, ".xlsx", lambda p: write_xlsx(p, data, rtr, feedback.isCanceled))]
            jobs = [j for j in jobs if j[0] in reports]
            for i, (_, ext, fn) in enumerate(jobs):
                self._write(stem + ext, feedback, fn)
                if feedback.isCanceled():
                    os.path.exists(stem + ext) and os.remove(stem + ext)
                    raise QgsProcessingException(tr("Cancelled"))
                feedback.setProgress(90 + 10 * (i + 1) / len(jobs))

        if dest and context.willLoadLayerOnCompletion(dest):
            self._styler = NodeStyler()
            CreateNodesAlgorithm._keep = self._styler  # Python must own it until the layer is loaded
            context.layerToLoadOnCompletionDetails(dest).setPostProcessor(self._styler)
        out = {"NODE_COUNT": total_nodes, "WARNING_COUNT": len(warnings) + bool(skipped)}
        if dest:
            out[self.OUTPUT] = dest
        if folder:
            out[self.FOLDER] = folder
        return out

    # ------------------------------------------------------------------
    @staticmethod
    def _write(path, feedback, fn):
        try:
            result = fn(path)
        except OSError as e:
            raise QgsProcessingException(tr("Could not write {path}: {error}", path=path, error=e))
        feedback.pushInfo(tr("Written: {path}", path=path))
        return result

    @staticmethod
    def _fields(src, group_field, keep_attrs, analysis=False, has_raster=False, earlier=(), restart=False):
        names = UniqueNames(["fid", "geom", "geometry", "ogc_fid"])  # reserved by GeoPackage
        fields = QgsFields()
        for n in ("Longitude", "Latitude", "Easting", "Northing", "Elevation", "Distance", "Length_3D", "Azimuth", "KP", "Total_3D_Length"):
            fields.append(field(names.take(n), DOUBLE))
        later = [("KP_Text", STRING), ("Node_Type", STRING), ("Line_ID", LONGLONG)]
        if restart:
            later.append(("Part_No", LONGLONG))
        if analysis:
            later += ([("Slope_Deg", DOUBLE)] if has_raster else []) + [("Turn_Deg", DOUBLE), ("Bend_R", DOUBLE)]
        for n in earlier:
            later += [(f"Elev_{n}", DOUBLE), (f"dZ_{n}", DOUBLE)]
        taken = {n.casefold() for n, _ in later}
        if group_field:
            g = group_field if group_field.casefold() not in taken else f"attr_{group_field}"
            fields.append(field(names.take(g), src.at(src.lookupField(group_field)).type()))
        else:
            fields.append(field(names.take("Group"), STRING))
        for n, kind in later:
            fields.append(field(names.take(n), kind))
        index = []
        if keep_attrs:
            used = {f.name().casefold() for f in fields} | {"fid", "geom", "geometry", "ogc_fid"}
            for i in range(src.count()):
                f = src.at(i)
                if f.name() == group_field:
                    continue
                n = f.name() if f.name().casefold() not in used else f"attr_{f.name()}"
                fields.append(field(names.take(n), f.type()))
                index.append(i)
        return fields, index

    def _sample(self, route, nodes, window, feedback):
        main, earlier = self._raster, self._earlier
        for i, n in enumerate(nodes):
            if i % 2000 == 0 and feedback.isCanceled():
                raise QgsProcessingException(tr("Cancelled"))
            n.elev = main.value(n.x, n.y)
            if earlier:
                n.compare = [r.value(n.x, n.y) for r in earlier]
            if window > 0:
                (s0, x0, y0), (s1, x1, y1) = route.slope_points(n, window)
                z0, z1 = main.value(x0, y0), main.value(x1, y1)
                if z0 is not None and z1 is not None and s1 > s0:
                    n.slope = math.degrees(math.atan2(z1 - z0, s1 - s0))

    @staticmethod
    def _runs(route, nodes, value):
        """[[(kp, value), ...], ...] split wherever a value is missing or the route has a gap."""
        runs, run, prev = [], [], None
        for n in nodes:
            v = value(n)
            if run and (v is None or route.is_break(prev, n)):
                runs.append(run)
                run = []
            if v is not None:
                run.append((n.kp, v))
            prev = n
        return runs + ([run] if run else [])
