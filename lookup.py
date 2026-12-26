"""KP lookups in both directions, and cutting routes by KP range."""
import datetime
import math
import os

from qgis.core import (Qgis, QgsCoordinateTransform, QgsCsException, QgsFeature, QgsFeatureSink, QgsFields,
                       QgsGeometry, QgsPointXY, QgsProcessing, QgsProcessingAlgorithm, QgsProcessingException,
                       QgsProcessingOutputNumber, QgsProcessingParameterBoolean, QgsProcessingParameterDefinition,
                       QgsProcessingParameterEnum, QgsProcessingParameterFeatureSink, QgsProcessingParameterFeatureSource,
                       QgsProcessingParameterField, QgsProcessingParameterFolderDestination, QgsProcessingParameterNumber,
                       QgsProcessingParameterString, QgsWkbTypes)

from .compat import BOOL, DOUBLE, STRING, field, is_metric, is_null, plain, plugin_version
from .core.kp import format_kp, parse_kp, parse_kp_list, parse_ranges
from .core.naming import UniqueNames, safe_filename
from .i18n import make_tr, qgis_language, tr
from .report.html import write_html
from .report.model import ReportData, Table
from .report.pdf import write_pdf
from .report.xlsx import write_xlsx
from .routes import build_routes, read_lines
from .style import NodeStyler

RESERVED = ("fid", "geom", "geometry", "ogc_fid")
SHOWN_BAD = 5
PRINT_COLUMNS = 8


class _KpAlgorithm(QgsProcessingAlgorithm):
    """Route settings, output and table report shared by the three tools."""
    ROUTES, GROUP, CONTINUOUS, ORDER = "ROUTES", "GROUP_FIELD", "CONTINUOUS_KP", "ORDER_FIELD"
    KP_START, REVERSE, OUTPUT = "KP_START", "REVERSE", "OUTPUT"
    FOLDER, REPORTS, TITLE, AUTHOR, NOTES, LANG = "OUTPUT_FOLDER", "REPORTS", "REPORT_TITLE", "REPORT_AUTHOR", "REPORT_NOTES", "REPORT_LANGUAGE"
    TABLE, KP_FIELD, ROUTE_FIELD, TEXT, UNIT = "TABLE", "KP_FIELD", "ROUTE_FIELD", "KP_TEXT", "KP_UNIT"
    RESTART = "RESTART_PARTS"
    LABELLED = True

    def createInstance(self):
        return type(self)()

    def name(self):
        return self.NAME

    def displayName(self):
        return tr(self.LABEL)

    def group(self):
        return tr("KP and nodes")

    def groupId(self):
        return "kpnodes"

    def shortHelpString(self):
        return "\n\n".join(tr(t) for t in self.HELP)

    def _add(self, p, advanced=False):
        if advanced:
            p.setFlags(p.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
        self.addParameter(p)

    def _route_parameters(self):
        num = QgsProcessingParameterNumber
        self._add(QgsProcessingParameterFeatureSource(self.ROUTES, tr("Route line layer"), [QgsProcessing.TypeVectorLine]))
        self._add(QgsProcessingParameterField(self.GROUP, tr("Route name field"), parentLayerParameterName=self.ROUTES, optional=True))
        self._add(QgsProcessingParameterBoolean(self.CONTINUOUS, tr("Lines with the same route name form one continuous KP"), False))
        self._add(QgsProcessingParameterField(self.ORDER, tr("Order field for joining lines in a group"), parentLayerParameterName=self.ROUTES, optional=True), True)
        self._add(QgsProcessingParameterBoolean(self.RESTART, tr("Restart KP at every part of a multipart line"), False))
        self._add(num(self.KP_START, tr("Start KP (m)"), num.Double, 0.0))
        self._add(QgsProcessingParameterBoolean(self.REVERSE, tr("Reverse KP direction"), False))

    def _output_parameters(self, label, kind):
        text = QgsProcessingParameterString
        self._add(QgsProcessingParameterFeatureSink(self.OUTPUT, tr(label), kind))
        self._add(QgsProcessingParameterEnum(self.REPORTS, tr("Reports"), [tr("HTML report"), tr("PDF report"), tr("Excel workbook")], allowMultiple=True, optional=True, defaultValue=[]))
        self._add(QgsProcessingParameterFolderDestination(self.FOLDER, tr("Report folder"), optional=True, createByDefault=False))
        self._add(text(self.TITLE, tr("Report title"), optional=True), True)
        self._add(text(self.AUTHOR, tr("Prepared by"), optional=True), True)
        self._add(text(self.NOTES, tr("Notes"), multiLine=True, optional=True), True)
        self._add(QgsProcessingParameterEnum(self.LANG, tr("Report language"), [tr("Same as QGIS"), "中文", "English"], defaultValue=0), True)
        self.addOutput(QgsProcessingOutputNumber("COUNT", tr("Results")))
        self.addOutput(QgsProcessingOutputNumber("WARNING_COUNT", tr("Checks")))

    def checkParameterValues(self, parameters, context):
        ok, msg = super().checkParameterValues(parameters, context)
        if ok and self.parameterAsString(parameters, self.GROUP, context) and self.parameterAsBool(parameters, self.CONTINUOUS, context) \
                and self.parameterAsBool(parameters, self.RESTART, context):
            return False, tr("KP cannot both run continuously through a group and restart at every part. Choose one.")
        if ok and self.parameterAsEnums(parameters, self.REPORTS, context) and not self.parameterAsString(parameters, self.FOLDER, context):
            return False, tr("Choose an output folder to write files or reports.")
        return ok, msg

    # ------------------------------------------------------------------
    def _begin(self, parameters, context, feedback):
        source = self.parameterAsSource(parameters, self.ROUTES, context)
        if source is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, self.ROUTES))
        self.crs = source.sourceCrs()
        if not self.crs.isValid():
            raise QgsProcessingException(tr("The line layer has no coordinate system."))
        if not is_metric(self.crs):
            raise QgsProcessingException(tr("The line layer must use a projected coordinate system in metres (for example EPSG:3826). Reproject it first."))
        lang = self.parameterAsEnum(parameters, self.LANG, context)
        self.rtr = make_tr({1: "zh", 2: "en"}.get(lang, qgis_language()))
        self.warnings, self.fb = [], feedback
        group = self.parameterAsString(parameters, self.GROUP, context)
        order = self.parameterAsString(parameters, self.ORDER, context)
        continuous = bool(group) and self.parameterAsBool(parameters, self.CONTINUOUS, context)
        restart = self.parameterAsBool(parameters, self.RESTART, context)
        start = self.parameterAsDouble(parameters, self.KP_START, context)
        reverse = self.parameterAsBool(parameters, self.REVERSE, context)
        lines, skipped = read_lines(source, group, order, False, feedback.isCanceled)
        if skipped:
            self._warn("{n} feature(s) without usable geometry were skipped.", n=skipped)
        if not lines:
            raise QgsProcessingException(tr("No usable line was found in the input."))
        self.routes = build_routes(lines, group, continuous, order, start, reverse, restart)
        for _, name, route in self.routes:
            for g in route.gaps:
                self._warn("{route}: gap of {size:.2f} m at {kp}, before part {part}; the gap is not counted in KP.",
                           route=name, size=g.size, kp=format_kp(start + g.chain), part=g.part + 1)
        rtr = self.rtr

        def yn(v):
            return rtr("Yes" if v else "No")
        self.settings = [(rtr("Route line layer"), source.sourceName()), (rtr("Coordinate system"), f"{self.crs.authid()} {self.crs.description()}".strip()),
                         (rtr("Route name field"), group or rtr("None")), (rtr("Lines with the same route name form one continuous KP"), yn(continuous)),
                         (rtr("Restart KP at every part of a multipart line"), yn(restart)),
                         (rtr("Start KP (m)"), format(start, "g") if abs(start) < 1e5 else format(start, ".3f")), (rtr("Reverse KP direction"), yn(reverse))]

    def _warn(self, key, /, **kw):
        self.fb.pushWarning(tr(key, **kw))
        self.warnings.append(self.rtr(key, **kw))

    def _unreadable(self, bad):
        if bad:
            self._warn("{n} KP value(s) could not be read: {items}", n=len(bad),
                       items=", ".join(str(b) for b in bad[:SHOWN_BAD]) + (" …" if len(bad) > SHOWN_BAD else ""))

    def _match(self, name):
        """Routes meant by a table row: by group or route name; all routes when no name is given."""
        if name is None:
            return self.routes
        n = str(name).strip()
        return [r for r in self.routes if n in (r[0].strip(), r[1].strip())]

    @staticmethod
    def _fields(own, src=None):
        """Output fields: calculated columns first, then the source attributes."""
        names, fields = UniqueNames(RESERVED), QgsFields()
        for n, kind in own:
            fields.append(field(names.take(n), kind))
        used = {n.casefold() for n, _ in own} | set(RESERVED)
        for f in (src or []):
            n = f.name() if f.name().casefold() not in used else f"attr_{f.name()}"
            fields.append(field(names.take(n), f.type()))
        return fields

    def _sink(self, parameters, context, fields, wkb):
        sink, dest = self.parameterAsSink(parameters, self.OUTPUT, context, fields, wkb, self.crs)
        if sink is None:
            raise QgsProcessingException(self.invalidSinkError(parameters, self.OUTPUT))
        self.sink, self.dest, self.fields, self.rows, self.count = sink, dest, fields, [], 0

    def _emit(self, parameters, geom, attrs):
        attrs = [None if is_null(a) else a for a in attrs]
        f = QgsFeature(self.fields)
        f.setGeometry(geom)
        f.setAttributes(attrs)
        if not self.sink.addFeature(f, QgsFeatureSink.FastInsert):
            raise QgsProcessingException(self.writeFeatureError(self.sink, parameters, self.OUTPUT))
        self.rows.append([plain(a) for a in attrs])
        self.count += 1

    def _finish(self, parameters, context, extra_settings, own_count):
        sink, self.sink = self.sink, None
        sink.finalize() if hasattr(sink, "finalize") else sink.flushBuffer()
        del sink
        if self.LABELLED and context.willLoadLayerOnCompletion(self.dest):
            _KpAlgorithm._keep = NodeStyler()  # Python must own it until the layer is loaded
            context.layerToLoadOnCompletionDetails(self.dest).setPostProcessor(_KpAlgorithm._keep)
        reports = self.parameterAsEnums(parameters, self.REPORTS, context)
        folder = self.parameterAsString(parameters, self.FOLDER, context)
        out = {self.OUTPUT: self.dest, "COUNT": self.count, "WARNING_COUNT": len(self.warnings)}
        if not reports:
            return out
        rtr = self.rtr
        title = self.parameterAsString(parameters, self.TITLE, context) or rtr(self.REPORT_TITLE_TEXT)
        data = ReportData(title, self.parameterAsString(parameters, self.AUTHOR, context), self.parameterAsString(parameters, self.NOTES, context),
                          datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), f"Line Node Processor {plugin_version()} / QGIS {Qgis.QGIS_VERSION.split('-')[0]}",
                          self.settings + extra_settings, [], self.warnings, False, 3, False)
        columns = [rtr(self.COLUMN_LABELS.get(f.name(), f.name())) if i < own_count else f.name() for i, f in enumerate(self.fields)]
        rows = [[rtr("Yes" if v else "No") if isinstance(v, bool) else v for v in r] for r in self.rows]
        data.tables = [Table(rtr("Results"), columns, rows, PRINT_COLUMNS)]
        data.methods = list(self.METHODS)
        os.makedirs(folder, exist_ok=True)
        stem = os.path.join(folder, safe_filename(f"{self.NAME}_{datetime.datetime.now():%Y%m%d-%H%M%S}"))
        for which, ext, fn in ((0, ".html", write_html), (1, ".pdf", write_pdf), (2, ".xlsx", write_xlsx)):
            if which not in reports:
                continue
            try:
                fn(stem + ext, data, rtr)
            except OSError as e:
                raise QgsProcessingException(tr("Could not write {path}: {error}", path=stem + ext, error=e))
            self.fb.pushInfo(tr("Written: {path}", path=stem + ext))
        out[self.FOLDER] = folder
        return out

    def _step(self, i, total):
        if self.fb.isCanceled():
            raise QgsProcessingException(tr("Cancelled"))
        if total > 0:
            self.fb.setProgress(100.0 * i / total)

    def _unit(self, parameters, context):
        return (1.0, 1000.0)[self.parameterAsEnum(parameters, self.UNIT, context)]

    COLUMN_LABELS = {"KP": "KP (m)", "KP_Text": "KP", "DCC": "DCC (m)", "Line_Azimuth": "Line azimuth (°)", "KP_From": "From KP (m)", "KP_To": "To KP (m)",
                     "From_Text": "From KP", "To_Text": "To KP", "Length": "2D length (m)", "Beyond_End": "Beyond route end", "Line_X": "Route easting",
                     "Line_Y": "Route northing", "Clipped": "Shortened to route"}


ALONG = "KP and 2D length are measured along the line in the plane of the coordinate system; no map scale factor correction is applied."
DCC_NOTE = "DCC is the distance across the route; positive is to the right when looking towards higher KP."


class KpToPointsAlgorithm(_KpAlgorithm):
    NAME, LABEL = "kptopoints", "KP to points"
    REPORT_TITLE_TEXT = "KP position report"
    HELP = ("Places a point for every KP in a table or typed list. KP can be a number or text such as 12+345.6 or KP 12+345.6.",
            "Commas separate items, so type 1200 or 1+200, not 1,200.",
            "Without a route name in the table, each KP is placed on every route that reaches it.", DCC_NOTE)
    METHODS = (ALONG, DCC_NOTE)
    DCC_FIELD = "DCC_FIELD"

    def initAlgorithm(self, config=None):
        self._route_parameters()
        self._add(QgsProcessingParameterString(self.TEXT, tr("KP list (separate with commas or new lines)"), multiLine=True, optional=True))
        self._add(QgsProcessingParameterFeatureSource(self.TABLE, tr("Or a table with KP values"), [QgsProcessing.TypeVector], optional=True))
        self._add(QgsProcessingParameterField(self.KP_FIELD, tr("KP field"), parentLayerParameterName=self.TABLE, optional=True))
        self._add(QgsProcessingParameterField(self.ROUTE_FIELD, tr("Route name field in the table"), parentLayerParameterName=self.TABLE, optional=True))
        self._add(QgsProcessingParameterField(self.DCC_FIELD, tr("DCC field (m, right positive)"), parentLayerParameterName=self.TABLE, optional=True), True)
        self._add(QgsProcessingParameterEnum(self.UNIT, tr("Unit of plain KP numbers"), ["m", "km"], defaultValue=0))
        self._output_parameters("KP positions", QgsProcessing.TypeVectorPoint)

    def processAlgorithm(self, parameters, context, feedback):
        self._begin(parameters, context, feedback)
        unit = self._unit(parameters, context)
        items, bad = parse_kp_list(self.parameterAsString(parameters, self.TEXT, context), unit)
        items = [(v, None, 0.0, None) for v in items]
        table = self.parameterAsSource(parameters, self.TABLE, context)
        src_fields = None
        if table is not None:
            kp_field = self.parameterAsString(parameters, self.KP_FIELD, context)
            if not kp_field:
                raise QgsProcessingException(tr("Choose the KP field of the table."))
            route_field = self.parameterAsString(parameters, self.ROUTE_FIELD, context)
            dcc_field = self.parameterAsString(parameters, self.DCC_FIELD, context)
            src_fields = table.fields()
            for f in table.getFeatures():
                kp = parse_kp(plain(f[kp_field]), unit)
                try:
                    dcc = float(plain(f[dcc_field]) or 0) if dcc_field else 0.0
                except ValueError:
                    kp = None
                if kp is None:
                    bad.append(plain(f[kp_field]))
                    continue
                items.append((kp, (plain(f[route_field]) or "") if route_field else None, dcc, f.attributes()))
        self._unreadable(bad)
        if not items:
            raise QgsProcessingException(tr("No KP values to place."))
        own = [("Route", STRING), ("KP_Text", STRING), ("KP", DOUBLE), ("DCC", DOUBLE), ("Easting", DOUBLE), ("Northing", DOUBLE), ("Line_Azimuth", DOUBLE)]
        self._sink(parameters, context, self._fields(own, src_fields), QgsWkbTypes.Point)
        blank = [None] * (src_fields.count() if src_fields else 0)
        outside, unknown = [], []
        for i, (kp, name, dcc, attrs) in enumerate(items):
            self._step(i, len(items))
            matches = self._match(name)
            if not matches:
                unknown.append(name)
                continue
            placed = False
            for _, rname, route in matches:
                pos = route.point_at(kp - route.kp_start)
                if pos is None:
                    continue
                placed = True
                x, y, az, _ = pos
                if dcc:
                    a = math.radians(az + 90)
                    x, y = x + dcc * math.sin(a), y + dcc * math.cos(a)
                self._emit(parameters, QgsGeometry.fromPointXY(QgsPointXY(x, y)),
                           [rname, format_kp(kp), round(kp, 3), round(dcc, 3), round(x, 3), round(y, 3), round(az, 3) % 360.0] + (attrs or blank))
            if not placed:
                outside.append((f"{name} " if name else "") + format_kp(kp))
        self._report_missing(unknown, outside)
        return self._finish(parameters, context, [(self.rtr("Unit of plain KP numbers"), "m" if unit == 1 else "km")], len(own))

    def _report_missing(self, unknown, outside):
        def short(v):
            return ", ".join(str(x) or "–" for x in v[:SHOWN_BAD]) + (" …" if len(v) > SHOWN_BAD else "")
        if unknown:
            self._warn("{n} row(s) name a route that does not exist: {items}", n=len(unknown), items=short(list(dict.fromkeys(unknown))))
        if outside:
            self._warn("{n} KP value(s) lie outside the route: {items}", n=len(outside), items=short(outside))


class PointsToKpAlgorithm(_KpAlgorithm):
    NAME, LABEL = "pointstokp", "Points to KP and DCC"
    REPORT_TITLE_TEXT = "Point KP report"
    HELP = ("Finds the nearest place on a route for every point, with its KP and signed distance (DCC). Use it for anomalies, anchor drops or inspection points.",
            DCC_NOTE, "Points past a route end get the KP of that end, and DCC is then the straight distance to it. They are marked in Beyond_End.")
    METHODS = (ALONG, DCC_NOTE, "Points past a route end get the KP of that end, and DCC is then the straight distance to it. They are marked in Beyond_End.")
    POINTS, MAX = "POINTS", "MAX_DISTANCE"

    def initAlgorithm(self, config=None):
        num = QgsProcessingParameterNumber
        self._route_parameters()
        self._add(QgsProcessingParameterFeatureSource(self.POINTS, tr("Point layer"), [QgsProcessing.TypeVectorPoint]))
        self._add(QgsProcessingParameterField(self.ROUTE_FIELD, tr("Route name field in the point layer (empty = nearest route)"), parentLayerParameterName=self.POINTS, optional=True))
        self._add(num(self.MAX, tr("Largest distance from the route (m, 0 = no limit)"), num.Double, 0.0, minValue=0.0))
        self._output_parameters("Points with KP", QgsProcessing.TypeVectorPoint)

    def processAlgorithm(self, parameters, context, feedback):
        self._begin(parameters, context, feedback)
        src = self.parameterAsSource(parameters, self.POINTS, context)
        if src is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, self.POINTS))
        if not src.sourceCrs().isValid():
            raise QgsProcessingException(tr("The point layer has no coordinate system."))
        route_field = self.parameterAsString(parameters, self.ROUTE_FIELD, context)
        limit = self.parameterAsDouble(parameters, self.MAX, context)
        xform = QgsCoordinateTransform(src.sourceCrs(), self.crs, context.transformContext())
        own = [("Route", STRING), ("KP_Text", STRING), ("KP", DOUBLE), ("DCC", DOUBLE), ("Beyond_End", BOOL), ("Easting", DOUBLE), ("Northing", DOUBLE),
               ("Line_X", DOUBLE), ("Line_Y", DOUBLE)]
        self._sink(parameters, context, self._fields(own, src.fields()), QgsWkbTypes.Point)
        far = beyond = unusable = unknown = 0
        total = src.featureCount()
        for i, f in enumerate(src.getFeatures()):
            self._step(i, total)
            g = f.geometry()
            if g.isNull() or g.isEmpty():
                unusable += 1
                continue
            matches = self._match((plain(f[route_field]) or "") if route_field else None)
            if not matches:
                unknown += 1
            for p in g.vertices():
                try:
                    q = xform.transform(QgsPointXY(p.x(), p.y()))
                except QgsCsException:
                    unusable += 1
                    continue
                best = None
                for _, rname, route in matches:
                    loc = route.locate(q.x(), q.y())
                    if best is None or abs(loc.offset) < abs(best[1].offset):
                        best = (rname, loc)
                if best and limit > 0 and abs(best[1].offset) > limit:
                    best, far = None, far + 1
                base = [None] * 5 + [round(q.x(), 3), round(q.y(), 3), None, None]
                if best:
                    n, loc = best
                    beyond += loc.beyond_end
                    base[:5] = [n, format_kp(loc.kp), round(loc.kp, 3), round(loc.offset, 3) + 0.0, loc.beyond_end]
                    base[7:] = [round(loc.x, 3), round(loc.y, 3)]
                self._emit(parameters, QgsGeometry.fromPointXY(q), base + f.attributes())
        for n, key in ((unusable, "{n} feature(s) without usable geometry were skipped."), (unknown, "{n} point(s) name a route that does not exist; their KP is empty."),
                       (far, "{n} point(s) are farther from the route than the limit; their KP is empty."), (beyond, "{n} point(s) lie past a route end.")):
            if n:
                self._warn(key, n=n)
        return self._finish(parameters, context, [(self.rtr("Point layer"), src.sourceName()), (self.rtr("Largest distance from the route (m, 0 = no limit)"), f"{limit:g}")], len(own))


class CutByKpAlgorithm(KpToPointsAlgorithm):
    NAME, LABEL = "cutbykp", "Cut lines by KP range"
    REPORT_TITLE_TEXT = "KP range report"
    HELP = ("Cuts the part of a route between two KPs, for example shallow burial or rock placement sections. Original vertices are kept.",
            "Type ranges such as 0+500 - 1+200, or use a table with a from and a to field.",
            "Without a route name in the table, each range is cut from every route that it touches.")
    METHODS = (ALONG, "A range that runs past a route end is shortened to the route and marked in Clipped.")
    TO_FIELD = "KP_TO_FIELD"
    LABELLED = False

    def initAlgorithm(self, config=None):
        self._route_parameters()
        self._add(QgsProcessingParameterString(self.TEXT, tr("KP ranges (such as 0+500 - 1+200, one per line)"), multiLine=True, optional=True))
        self._add(QgsProcessingParameterFeatureSource(self.TABLE, tr("Or a table with KP ranges"), [QgsProcessing.TypeVector], optional=True))
        self._add(QgsProcessingParameterField(self.KP_FIELD, tr("From KP field"), parentLayerParameterName=self.TABLE, optional=True))
        self._add(QgsProcessingParameterField(self.TO_FIELD, tr("To KP field"), parentLayerParameterName=self.TABLE, optional=True))
        self._add(QgsProcessingParameterField(self.ROUTE_FIELD, tr("Route name field in the table"), parentLayerParameterName=self.TABLE, optional=True))
        self._add(QgsProcessingParameterEnum(self.UNIT, tr("Unit of plain KP numbers"), ["m", "km"], defaultValue=0))
        self._output_parameters("KP sections", QgsProcessing.TypeVectorLine)

    def processAlgorithm(self, parameters, context, feedback):
        self._begin(parameters, context, feedback)
        unit = self._unit(parameters, context)
        items, bad = parse_ranges(self.parameterAsString(parameters, self.TEXT, context), unit)
        items = [(a, b, None, None) for a, b in items]
        table = self.parameterAsSource(parameters, self.TABLE, context)
        src_fields = None
        if table is not None:
            f0, f1 = self.parameterAsString(parameters, self.KP_FIELD, context), self.parameterAsString(parameters, self.TO_FIELD, context)
            if not f0 or not f1:
                raise QgsProcessingException(tr("Choose the from and to KP fields of the table."))
            route_field = self.parameterAsString(parameters, self.ROUTE_FIELD, context)
            src_fields = table.fields()
            for f in table.getFeatures():
                a, b = parse_kp(plain(f[f0]), unit), parse_kp(plain(f[f1]), unit)
                if a is None or b is None:
                    bad.append(f"{plain(f[f0])} – {plain(f[f1])}")
                    continue
                items.append((a, b, (plain(f[route_field]) or "") if route_field else None, f.attributes()))
        self._unreadable(bad)
        if not items:
            raise QgsProcessingException(tr("No KP ranges to cut."))
        own = [("Route", STRING), ("From_Text", STRING), ("To_Text", STRING), ("Length", DOUBLE), ("KP_From", DOUBLE), ("KP_To", DOUBLE), ("Clipped", BOOL)]
        self._sink(parameters, context, self._fields(own, src_fields), QgsWkbTypes.MultiLineString)
        blank = [None] * (src_fields.count() if src_fields else 0)
        outside, unknown, clipped, total = [], [], 0, 0.0
        for i, (a, b, name, attrs) in enumerate(items):
            self._step(i, len(items))
            a, b = min(a, b), max(a, b)
            matches = self._match(name)
            if not matches:
                unknown.append(name)
                continue
            placed = False
            for _, rname, route in matches:
                lo, hi = max(a, route.kp_start), min(b, route.kp_start + route.length)
                parts = route.cut(lo - route.kp_start, hi - route.kp_start) if hi > lo else []
                if not parts:
                    continue
                placed = True
                short = lo > a + 1e-3 or hi < b - 1e-3
                clipped += short
                total += hi - lo
                self._emit(parameters, QgsGeometry.fromMultiPolylineXY([[QgsPointXY(*p) for p in part] for part in parts]),
                           [rname, format_kp(lo), format_kp(hi), round(hi - lo, 3), round(lo, 3), round(hi, 3), short] + (attrs or blank))
            if not placed:
                outside.append((f"{name} " if name else "") + f"{format_kp(a)} – {format_kp(b)}")
        self._report_missing(unknown, outside)
        if clipped:
            self._warn("{n} range(s) ran past a route end and were shortened.", n=clipped)
        return self._finish(parameters, context, [(self.rtr("Total length (m)"), f"{total:,.3f}"), (self.rtr("Unit of plain KP numbers"), "m" if unit == 1 else "km")], len(own))
