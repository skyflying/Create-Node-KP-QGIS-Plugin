"""Integration tests on a real QGIS (3.28+ or 4.x): python tests/test_qgis.py"""
import csv
import glob
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_tmp = tempfile.mkdtemp()
_pkg = os.path.join(_tmp, "line_node_processor")
shutil.copytree(ROOT, _pkg, ignore=shutil.ignore_patterns(".git", "tests", "dist", "__pycache__"))
sys.path.insert(0, _tmp)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["QGIS_CUSTOM_CONFIG_PATH"] = os.path.join(_tmp, "cfg")

import numpy as np  # noqa: E402
from osgeo import gdal, osr  # noqa: E402
from qgis.core import (NULL, Qgis, QgsApplication, QgsFeature, QgsGeometry, QgsProcessingContext, QgsProcessingFeedback,  # noqa: E402
                       QgsProject, QgsRasterLayer, QgsVectorLayer)

gdal.UseExceptions()
app = QgsApplication([], True)
if os.environ.get("QGIS_PREFIX_PATH"):
    app.setPrefixPath(os.environ["QGIS_PREFIX_PATH"], True)
app.initQgis()
from line_node_processor.algorithm import CreateNodesAlgorithm as Alg  # noqa: E402

X0, Y0 = 160000, 2620000


def lines(rows, crs="EPSG:3826", extra="&field=name:string&field=seq:integer&field=fid:integer&field=KP:string&field=d:date"):
    v = QgsVectorLayer(f"LineString?crs={crs}{extra}", "路由", "memory")
    fs = []
    for i, (name, seq, pts) in enumerate(rows):
        f = QgsFeature(v.fields())
        f.setGeometry(QgsGeometry.fromWkt(pts if isinstance(pts, str) else "LINESTRING(" + ",".join(f"{X0 + x} {Y0 + y}" for x, y in pts) + ")"))
        if extra:
            f.setAttributes([name, seq, 7, "old", None])
        fs.append(f)
    v.dataProvider().addFeatures(fs)
    v.updateExtents()
    QgsProject.instance().addMapLayer(v)
    return v


def dem(path, hole=False, epsg=3826):
    """Slope of 0.1 along X, value = -20 - 0.1 * (x - X0)."""
    ds = gdal.GetDriverByName("GTiff").Create(path, 400, 100, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((X0 - 100, 5, 0, Y0 + 250, 0, -5))
    s = osr.SpatialReference()
    s.ImportFromEPSG(epsg)
    ds.SetProjection(s.ExportToWkt())
    a = np.tile(-20 - 0.1 * (np.arange(400) * 5 + 2.5 - 100), (100, 1)).astype("float32")
    if hole:
        a[:, 60:80] = -9999
    ds.GetRasterBand(1).SetNoDataValue(-9999)
    ds.GetRasterBand(1).WriteArray(a)
    ds = None
    r = QgsRasterLayer(path, "DEM 2026")
    assert r.isValid()
    return r


class Feedback(QgsProcessingFeedback):
    def __init__(self):
        super().__init__(False)
        self.warnings, self.infos = [], []

    def pushWarning(self, w):
        self.warnings.append(w)

    def pushInfo(self, i):
        self.infos.append(i)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=_tmp)

    def run_alg(self, layer, **kw):
        p = {Alg.INPUT: layer, Alg.OUTPUT: "TEMPORARY_OUTPUT"}
        p.update({getattr(Alg, k): v for k, v in kw.items()})
        self.ctx, self.fb = QgsProcessingContext(), Feedback()
        self.ctx.setProject(QgsProject.instance())
        alg = Alg().create()
        ok, msg = alg.checkParameterValues(p, self.ctx)
        self.assertTrue(ok, msg)
        res, ok = alg.run(p, self.ctx, self.fb)
        return res, ok

    def out(self, res):
        self.layer = self.ctx.takeResultLayer(res[Alg.OUTPUT])
        return list(self.layer.getFeatures())


class TestAlgorithm(Base):
    def test_values_and_types(self):
        v = lines([("東線", 1, [(0, 0), (1000, 0)])])
        res, ok = self.run_alg(v, STEP=10, DEM=dem(self.dir + "/d.tif"), GROUP="name")
        self.assertTrue(ok)
        f = self.out(res)
        self.assertEqual(len(f), 101)
        self.assertEqual([f[0]["KP"], f[50]["KP"], f[-1]["KP"]], [0, 500, 1000])
        self.assertEqual(f[-1]["KP_Text"], "KP 1+000.0")
        self.assertAlmostEqual(f[-1]["Total_3D_Length"], 1000 * (1 + 0.1 ** 2) ** 0.5, 1)
        self.assertTrue(120 < f[0]["Longitude"] < 121 and 23 < f[0]["Latitude"] < 24)
        self.assertEqual(f[0]["name"], "東線")
        self.assertEqual(f[0]["attr_fid"], 7)
        self.assertEqual(f[0]["attr_KP"], "old")
        for n in ("Distance", "Length_3D", "Azimuth"):
            self.assertIn(self.layer.fields().field(n).typeName().lower(), ("double", "real"))
            self.assertTrue(f[0][n] is None or f[0][n] == NULL)

    def test_chinese_groups_do_not_merge(self):
        v = lines([("東線", 1, [(0, 0), (50, 0)]), ("西線", 1, [(0, 9), (50, 9)])])
        res, ok = self.run_alg(v, STEP=10, GROUP="name", FOLDER=self.dir, FILES=[0, 1])
        self.assertTrue(ok)
        names = sorted(os.path.basename(p) for p in glob.glob(self.dir + "/*.csv"))
        self.assertEqual(names, sorted(["東線_10_node.csv", "西線_10_node.csv"]))
        with open(self.dir + "/東線_10_node.csv", "rb") as f:
            self.assertTrue(f.read().startswith(b"\xef\xbb\xbf"))
        with open(self.dir + "/東線_10_node.csv", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["Distance"], "")
        s = QgsVectorLayer(self.dir + "/西線_10_node.shp", "s", "ogr")
        self.assertEqual(s.featureCount(), 6)
        self.assertEqual(s.fields().field("Distance").typeName(), "Real")
        self.assertIn("Total_3D_L", s.fields().names())
        self.assertEqual(next(s.getFeatures())["name"], "西線")
        self.assertEqual(s.crs().authid(), "EPSG:3826")

    def test_gpkg_with_fid_attribute(self):
        v = lines([("A", 1, [(0, 0), (50, 0)])])
        path = self.dir + "/n.gpkg"
        res, ok = self.run_alg(v, STEP=10, OUTPUT=path)
        self.assertTrue(ok)
        self.assertEqual(QgsVectorLayer(path, "g", "ogr").featureCount(), 6)

    def test_continuous_group_with_order(self):
        v = lines([("A", 10, [(100, 0), (150, 0)]), ("A", 2, [(0, 0), (100, 0)])])
        res, ok = self.run_alg(v, STEP=25, VERTICES=False, GROUP="name", CONTINUOUS=True, ORDER="seq", KP_START=1000)
        f = self.out(res)
        self.assertEqual([x["KP"] for x in f], [1000, 1025, 1050, 1075, 1100, 1125, 1150])
        self.assertEqual(self.fb.warnings, [])
        res, ok = self.run_alg(v, STEP=25, GROUP="name", CONTINUOUS=True)
        self.assertEqual(len(self.fb.warnings), 1)  # wrong order leaves a gap

    def test_restart_at_every_part(self):
        v = QgsVectorLayer("MultiLineString?crs=EPSG:3826&field=name:string", "m", "memory")
        f = QgsFeature(v.fields())
        f.setAttributes(["M"])
        f.setGeometry(QgsGeometry.fromWkt(f"MultiLineString(({X0} {Y0},{X0 + 100} {Y0}),({X0 + 200} {Y0},{X0 + 280} {Y0}))"))
        v.dataProvider().addFeatures([f])
        QgsProject.instance().addMapLayer(v)
        res, ok = self.run_alg(v, STEP=50, GROUP="name", RESTART=True, KP_START=10, ALIGN=False, FOLDER=self.dir, FILES=[0], REPORTS=[0, 1, 2])
        out = self.out(res)
        self.assertEqual([(x["Part_No"], x["KP"]) for x in out], [(1, 10), (1, 60), (1, 110), (2, 10), (2, 60), (2, 90)])
        self.assertEqual(self.fb.warnings, [])
        self.assertEqual(len(glob.glob(self.dir + "/*.csv")), 1)
        res, ok = self.run_alg(v, STEP=50, GROUP="name")
        out = self.out(res)
        self.assertEqual(out[-1]["KP"], 180)
        self.assertNotIn("Part_No", out[0].fields().names())
        self.assertEqual(len(self.fb.warnings), 1)
        ok, _ = Alg().create().checkParameterValues({Alg.INPUT: v, Alg.OUTPUT: "TEMPORARY_OUTPUT", Alg.GROUP: "name", Alg.CONTINUOUS: True, Alg.RESTART: True}, self.ctx)
        self.assertFalse(ok)
        from line_node_processor.lookup import KpToPointsAlgorithm
        c = QgsProcessingContext()
        c.setProject(QgsProject.instance())
        res, ok = KpToPointsAlgorithm().create().run({"ROUTES": v, "GROUP_FIELD": "name", "RESTART_PARTS": True, "KP_TEXT": "0+030", "OUTPUT": "TEMPORARY_OUTPUT"}, c, Feedback())
        self.assertEqual([x["Route"] for x in c.takeResultLayer(res["OUTPUT"]).getFeatures()], ["M #1", "M #2"])

    def test_missing_elevation_and_geographic_dem(self):
        v = lines([("A", 1, [(0, 0), (1000, 0)])])
        res, ok = self.run_alg(v, STEP=10, DEM=dem(self.dir + "/h.tif", hole=True))
        self.assertEqual(len(self.fb.warnings), 1)
        gdal.Warp(self.dir + "/g.tif", self.dir + "/h.tif", dstSRS="EPSG:4326")
        res, ok = self.run_alg(v, STEP=10, DEM=QgsRasterLayer(self.dir + "/g.tif", "g"))
        self.assertTrue(ok)
        self.assertAlmostEqual(self.out(res)[0]["Elevation"], -20, 0)

    def test_errors(self):
        for crs in ("EPSG:4326", "EPSG:2263"):  # degrees, feet
            v = lines([("A", 1, "LINESTRING(120 23,121 24)")], crs)
            with self.assertRaises(Exception):
                self.run_alg(v)
                raise AssertionError
        v = lines([("A", 1, [(0, 0), (50, 0)])])
        ok, _ = Alg().create().checkParameterValues({Alg.INPUT: v, Alg.OUTPUT: None, Alg.REPORTS: [0]}, QgsProcessingContext())
        self.assertFalse(ok)

    def test_curves_and_multipart(self):
        v = QgsVectorLayer("MultiCurve?crs=EPSG:3826", "c", "memory")
        f = QgsFeature()
        f.setGeometry(QgsGeometry.fromWkt(f"MultiCurve(CircularString({X0} {Y0},{X0 + 100} {Y0 + 100},{X0 + 200} {Y0}))"))
        v.dataProvider().addFeatures([f])
        res, ok = self.run_alg(v, STEP=50, VERTICES=False)
        self.assertAlmostEqual(self.out(res)[-1]["KP"], 314.16, 0)

    def test_reports(self):
        v = lines([("東線", 1, [(0, 0), (300, 40), (1000, 0)]), ("東線", 2, [(1010, 0), (1400, 90)]), ("A/B:*", 1, [(0, 60), (900, 100)]), ("<b>&\"", 1, [(0, 90), (400, 90)])])
        res, ok = self.run_alg(v, STEP=5, GROUP="name", CONTINUOUS=True, DEM=dem(self.dir + "/h.tif", hole=True), FOLDER=self.dir,
                               REPORTS=[0, 1, 2], TITLE="測試報表 <x>", AUTHOR="Hsu", NOTES="第一行\n第二行", LANG=1, NODE_TABLE=True)
        self.assertTrue(ok)
        stem = self.dir + "/路由_5_report"
        with open(stem + ".html", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("測試報表 &lt;x&gt;", text)
        self.assertNotIn("<b>&\"", text)
        with open(stem + ".pdf", "rb") as fh:
            self.assertEqual(fh.read(4), b"%PDF")
        with zipfile.ZipFile(stem + ".xlsx") as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len([n for n in z.namelist() if "/sheet" in n and n.endswith(".xml")]), 5)
            self.assertEqual(len([n for n in z.namelist() if "/charts/" in n]), 3)
        if os.environ.get("KEEP_REPORTS"):
            for ext in (".html", ".pdf", ".xlsx"):
                shutil.copy(stem + ext, os.path.join(os.environ["KEEP_REPORTS"], "report" + ext))

    def test_translations_format(self):
        import string
        from line_node_processor.i18n import ZH
        for en, zh in ZH.items():
            keys = [sorted(k for _, k, _, _ in string.Formatter().parse(t) if k) for t in (en, zh)]
            self.assertEqual(*keys, msg=en)

    def test_every_text_is_translated(self):
        import ast
        from line_node_processor.i18n import ZH
        from line_node_processor import lookup
        missing = set()
        for path in glob.glob(_pkg + "/**/*.py", recursive=True):
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in ("tr", "rtr", "_warn", "warn") and n.args:
                    missing |= {c.value for c in ast.walk(n.args[0]) if isinstance(c, ast.Constant) and isinstance(c.value, str) and " " in c.value} - set(ZH)
        for cls in (lookup.KpToPointsAlgorithm, lookup.PointsToKpAlgorithm, lookup.CutByKpAlgorithm):
            missing |= {cls.LABEL, cls.REPORT_TITLE_TEXT, *cls.HELP, *cls.METHODS, *cls.COLUMN_LABELS.values()} - set(ZH)
        self.assertEqual({m for m in missing if not m.startswith(("Elev", "TEMP"))}, set())

    def test_analysis_and_comparison(self):
        v = lines([("東線", 1, [(0, 0), (300, 40), (1000, 0)]), ("西線", 1, [(0, 60), (900, 100)])])
        new, old = dem(self.dir + "/new.tif"), dem(self.dir + "/old.tif", hole=True)
        ds = gdal.Open(self.dir + "/old.tif", 1)
        a = ds.GetRasterBand(1).ReadAsArray()
        x = np.arange(400) * 5 + 2.5 - 100
        a = np.where(a == -9999, a, a + 1.5 * np.sin(x / 120)).astype("float32")
        ds.GetRasterBand(1).WriteArray(a)
        ds = None
        old = QgsRasterLayer(self.dir + "/old.tif", "2024 測深")
        res, ok = self.run_alg(v, STEP=5, GROUP="name", DEM=new, EARLIER=[old], ANALYSIS=True, WINDOW=50, FOLDER=self.dir, FILES=[0, 1], REPORTS=[0, 1, 2], LANG=1)
        self.assertTrue(ok)
        f = self.out(res)
        self.assertAlmostEqual(f[60]["Slope_Deg"], -5.71, 0)
        self.assertEqual(len(self.fb.warnings), 2)  # the hole in the earlier raster is reported per route
        turn = [x["Turn_Deg"] for x in f if x["Node_Type"] == "vertex"]
        self.assertAlmostEqual(turn[0], 10.86, 1)
        self.assertAlmostEqual(f[40]["dZ_2024 測深"], f[40]["Elevation"] - f[40]["Elev_2024 測深"], 3)
        self.assertTrue(any(x["Bend_R"] not in (None, NULL) for x in f))
        if os.environ.get("KEEP_REPORTS"):
            for ext in (".html", ".pdf", ".xlsx"):
                shutil.copy(self.dir + "/路由_5_report" + ext, os.path.join(os.environ["KEEP_REPORTS"], "analysis" + ext))
        with self.assertRaises(Exception):
            res, ok = self.run_alg(v, EARLIER=[old])
            assert not ok
            raise RuntimeError


class TestLookup(Base):
    def run_tool(self, cls, params, copy=None):
        self.ctx, self.fb = QgsProcessingContext(), Feedback()
        self.ctx.setProject(QgsProject.instance())
        p = {"OUTPUT": "TEMPORARY_OUTPUT", "REPORTS": [0, 1, 2], "OUTPUT_FOLDER": self.dir, "REPORT_LANGUAGE": 1}
        p.update(params)
        alg = cls().create()
        ok, msg = alg.checkParameterValues(p, self.ctx)
        self.assertTrue(ok, msg)
        res, ok = alg.run(p, self.ctx, self.fb)
        self.assertTrue(ok)
        made = glob.glob(self.dir + f"/{cls.NAME}_*")
        self.assertEqual(len(made), 3)
        if os.environ.get("KEEP_REPORTS"):
            for m in made:
                shutil.copy(m, os.path.join(os.environ["KEEP_REPORTS"], cls.NAME + os.path.splitext(m)[1]))
        self.layer = self.ctx.takeResultLayer(res["OUTPUT"])
        return list(self.layer.getFeatures())

    def table(self, spec, rows):
        t = QgsVectorLayer("NoGeometry?" + spec, "t", "memory")
        fs = []
        for r in rows:
            f = QgsFeature(t.fields())
            f.setAttributes(r)
            fs.append(f)
        t.dataProvider().addFeatures(fs)
        QgsProject.instance().addMapLayer(t)
        return t

    def test_kp_to_points_and_back(self):
        from line_node_processor.lookup import KpToPointsAlgorithm, PointsToKpAlgorithm
        v = lines([("東線", 1, [(0, 0), (1000, 0)]), ("西線", 1, [(0, 500), (600, 500)])])
        t = self.table("field=kp:string&field=r:string&field=d:double&field=fid:integer", [["KP 0+100", "東線", 5, 1], ["0+700", "西線", 0, 2], ["x", "東線", 0, 3], ["50", "北線", 0, 4], ["0+600.0", "西線", None, 5]])
        f = self.run_tool(KpToPointsAlgorithm, {"ROUTES": v, "GROUP_FIELD": "name", "TABLE": t, "KP_FIELD": "kp", "ROUTE_FIELD": "r", "DCC_FIELD": "d", "KP_TEXT": "0+250"})
        self.assertEqual([(x["Route"], x["KP"]) for x in f], [("東線", 250), ("西線", 250), ("東線", 100), ("西線", 600)])
        self.assertAlmostEqual(f[2].geometry().asPoint().y(), Y0 - 5)
        self.assertEqual(f[2]["attr_fid"], 1)
        self.assertEqual(len(self.fb.warnings), 3)
        pts = self.layer
        QgsProject.instance().addMapLayer(pts)
        self.dir = tempfile.mkdtemp(dir=_tmp)
        g = self.run_tool(PointsToKpAlgorithm, {"ROUTES": v, "GROUP_FIELD": "name", "POINTS": pts})
        self.assertEqual([(x["Route"], x["KP"], x["DCC"]) for x in g], [("東線", 250, 0), ("西線", 250, 0), ("東線", 100, 5), ("西線", 600, 0)])
        self.assertEqual(g[0]["attr_KP"], 250)

    def test_points_in_other_crs_and_limit(self):
        from line_node_processor.lookup import PointsToKpAlgorithm
        v = lines([("東線", 1, [(0, 0), (1000, 0)])])
        p = QgsVectorLayer("Point?crs=EPSG:4326", "p", "memory")
        from qgis.core import QgsCoordinateReferenceSystem as C, QgsCoordinateTransform as T, QgsPointXY
        x = T(C("EPSG:3826"), C("EPSG:4326"), QgsProject.instance())
        fs = []
        for dx, dy in ((300, -20), (1200, 0), (300, 400)):
            f = QgsFeature()
            f.setGeometry(QgsGeometry.fromPointXY(x.transform(QgsPointXY(X0 + dx, Y0 + dy))))
            fs.append(f)
        p.dataProvider().addFeatures(fs)
        g = self.run_tool(PointsToKpAlgorithm, {"ROUTES": v, "POINTS": p, "MAX_DISTANCE": 300, "KP_START": 5000})
        self.assertAlmostEqual(g[0]["KP"], 5300, 2)
        self.assertAlmostEqual(g[0]["DCC"], 20, 2)
        self.assertTrue(g[1]["Beyond_End"])
        self.assertTrue(g[2]["KP"] in (None, NULL))
        self.assertEqual(len(self.fb.warnings), 2)

    def test_cut(self):
        from line_node_processor.lookup import CutByKpAlgorithm
        v = lines([("東線", 1, [(0, 0), (500, 0), (1000, 0)])])
        t = self.table("field=a:double&field=b:double&field=note:string", [[0.1, 0.6, "淺埋"], [0.9, 1.5, "拋石"], [2, 3, "x"]])
        f = self.run_tool(CutByKpAlgorithm, {"ROUTES": v, "GROUP_FIELD": "name", "TABLE": t, "KP_FIELD": "a", "KP_TO_FIELD": "b", "KP_UNIT": 1, "KP_TEXT": "0+000 - 0+050"})
        self.assertEqual([x["Length"] for x in f], [50, 500, 100])
        self.assertAlmostEqual(f[1].geometry().length(), 500)
        self.assertEqual([x["Clipped"] for x in f], [False, False, True])
        self.assertEqual(f[1]["note"], "淺埋")
        self.assertEqual(len(self.fb.warnings), 2)


class TestPanel(Base):
    def test_panel(self):
        from qgis.gui import QgsMapCanvas
        from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY
        from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, Qt
        from qgis.PyQt.QtGui import QGuiApplication, QMouseEvent
        from line_node_processor.ui.panel import KpPanel
        QgsProject.instance().clear()
        v = lines([("東線", 1, [(0, 0), (500, 40), (1500, 0)]), ("西線", 1, [(0, 150), (900, 160)])])
        a, b = dem(self.dir + "/a.tif"), dem(self.dir + "/b.tif", hole=True)
        a.setName("2026 測深")
        b.setName("2024 測深")
        QgsProject.instance().addMapLayers([a, b])
        canvas = QgsMapCanvas()
        canvas.resize(600, 400)
        web = QgsCoordinateReferenceSystem("EPSG:3857")
        canvas.setDestinationCrs(web)
        canvas.setExtent(QgsCoordinateTransform(v.crs(), web, QgsProject.instance()).transformBoundingBox(v.extent()))
        p = KpPanel(canvas)
        p.show()
        p.layer.setLayer(v)
        self.assertIsNone(p.dem.currentLayer())
        p.group.setField("name")
        p.rebuild()
        self.assertEqual([r[1] for r in p.routes], ["東線", "西線"])
        p.dem.setLayer(a)
        for i in range(p.earlier.count()):
            if p.earlier.itemText(i) == "2024 測深":
                p.earlier.toggleItemCheckState(i)
        self.assertEqual(len(p.profile.series), 2)
        to_web = QgsCoordinateTransform(v.crs(), web, QgsProject.instance())
        p.btn_map.setChecked(True)
        self.assertIs(canvas.mapTool(), p.tool)
        text = p.map_hover(to_web.transform(QgsPointXY(X0 + 300, Y0 + 140)))
        self.assertIn("西線  KP 0+299.", text)
        self.assertEqual(p.route.currentText(), "西線")
        p._sample_route()
        self.assertEqual(p.profile.full, (0, p.routes[1][2].length))
        p.map_click(to_web.transform(QgsPointXY(X0 + 700, Y0 + 32)))
        self.assertIn("東線  KP 0+70", QGuiApplication.clipboard().text())
        # a real mouse move through the canvas
        move = QMouseEvent(QEvent.Type.MouseMove, QPointF(300, 200), QPointF(canvas.viewport().mapToGlobal(QPoint(300, 200))), Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(canvas.viewport(), move)
        app.processEvents()
        p.follow.setChecked(False)
        p.route.setCurrentIndex(0)
        p.resize(1150, 330)
        app.processEvents()
        p.profile.zoom(0.5, 700)
        self.assertAlmostEqual(p.profile.view[1] - p.profile.view[0], p.routes[0][2].length / 2)
        p.save_csv(self.dir + "/p.csv")
        self.assertTrue(p.save_png(self.dir + "/p.png"))
        with open(self.dir + "/p.csv", encoding="utf-8-sig") as fh:
            self.assertIn("2024 測深", fh.readline())
        p.profile.reset_view()
        p._profile_hover(700.0)
        p.profile.set_cursor(700.0)
        if os.environ.get("KEEP_REPORTS"):
            p.grab().save(os.path.join(os.environ["KEEP_REPORTS"], "panel.png"))
        QgsProject.instance().removeMapLayer(v.id())
        app.processEvents()
        p.rebuild()
        self.assertNotIn("東線", [r[1] for r in p.routes])
        p.shutdown()


class TestDialog(Base):
    def wait(self, dlg):
        end = time.time() + 60
        while dlg.task is not None and time.time() < end:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        self.assertIsNone(dlg.task)

    def make(self, npts=2):
        from line_node_processor.ui.dialog import LineNodeProcessorDialog
        QgsProject.instance().clear()
        v = lines([("東線", 1, [(i * 1000 / (npts - 1), 0) for i in range(npts)])])
        r = dem(self.dir + "/d.tif")
        QgsProject.instance().addMapLayer(r)
        d = LineNodeProcessorDialog()
        d.line.setLayer(v)
        return d, v, r

    def test_run(self):
        d, v, r = self.make()
        self.assertIsNone(d.dem.currentLayer())  # a raster in the project is not picked up by itself
        self.assertIn("1.000 km", d.status.text())
        d.step.setValue(10)
        d.dem.setLayer(r)
        d.group.setField("name")
        d.out.setFilePath(self.dir)
        for c in (d.pdf, d.shp, d.csv, d.gpkg, d.html, d.xlsx, d.load):
            c.setChecked(True)
        p = d.parameters()
        self.assertIsInstance(p, dict, p)
        d.start(p)
        self.wait(d)
        self.assertEqual(len(os.listdir(d.folder)) >= 8, True, d.log.toPlainText())
        nodes = [x for x in QgsProject.instance().mapLayers().values() if x.name().endswith(" KP")]
        self.assertEqual(nodes[0].featureCount(), 101)
        self.assertTrue(nodes[0].labelsEnabled())
        if os.environ.get("KEEP_REPORTS"):
            d.resize(640, 520)
            for i in range(4):
                d.tabs.setCurrentIndex(i)
                app.processEvents()
                d.grab().save(os.path.join(os.environ["KEEP_REPORTS"], f"dlg{i}.png"))
        d.shutdown()

    def test_cancel(self):
        d, v, r = self.make()
        d.out.setFilePath(self.dir)
        d.step.setValue(0.002)
        d.start(d.parameters())
        d._run_or_cancel()
        self.wait(d)
        self.assertIn(d.status.text(), ("Cancelled", "已取消"))
        self.assertEqual(os.listdir(self.dir), ["d.tif"])  # nothing half-written stays behind
        self.assertTrue(d.btn_run.isEnabled())

    def test_plugin_load_unload(self):
        from unittest.mock import MagicMock
        from line_node_processor import classFactory
        iface = MagicMock()
        iface.mainWindow.return_value = None
        p = classFactory(iface)
        p.initGui()
        reg = QgsApplication.processingRegistry()
        self.assertIsNotNone(reg.algorithmById("linenodeprocessor:createkpnodes"))
        p.unload()
        self.assertIsNone(reg.algorithmById("linenodeprocessor:createkpnodes"))


if __name__ == "__main__":
    print("QGIS", Qgis.QGIS_VERSION)
    code = not unittest.main(exit=False, verbosity=1).result.wasSuccessful()
    sys.stdout.flush()
    sys.stderr.flush()
    shutil.rmtree(_tmp, ignore_errors=True)
    os._exit(code)
