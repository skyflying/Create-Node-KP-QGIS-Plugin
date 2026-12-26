"""Elevation lookup that is safe to use from a worker thread."""
from qgis.core import QgsCoordinateTransform, QgsCsException, QgsPointXY


class Raster:
    """Create on the main thread; takes its own copy of the data provider."""

    def __init__(self, layer, band=1):
        self.provider = layer.dataProvider().clone()
        self.band, self.crs, self.name = band, layer.crs(), layer.name()
        self._xform = None

    def connect_to(self, line_crs, transform_context):
        self._xform = QgsCoordinateTransform(line_crs, self.crs, transform_context) if self.crs != line_crs else None

    def value(self, x, y):
        pt = QgsPointXY(x, y)
        try:
            v, ok = self.provider.sample(self._xform.transform(pt) if self._xform else pt, self.band)
        except QgsCsException:
            return None
        return float(v) if ok and v == v and abs(v) != float("inf") else None
