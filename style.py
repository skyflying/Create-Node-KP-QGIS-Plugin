"""Default look of the node layer: small points labelled with KP."""
from qgis.core import (QgsMarkerSymbol, QgsPalLayerSettings, QgsProcessingLayerPostProcessorInterface,
                       QgsSingleSymbolRenderer, QgsTextBufferSettings, QgsTextFormat, QgsVectorLayer,
                       QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtGui import QColor


def style_nodes(layer):
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        return
    layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
        {"name": "circle", "size": "1.8", "color": "#257de0", "outline_color": "#ffffff", "outline_width": "0.2"})))
    s = QgsPalLayerSettings()
    s.fieldName = "KP_Text"
    s.placement = QgsPalLayerSettings.AroundPoint
    s.dist = 1.0
    fmt = QgsTextFormat()
    fmt.setSize(8)
    fmt.setColor(QColor("#191919"))
    buf = QgsTextBufferSettings()
    buf.setEnabled(True)
    buf.setSize(0.8)
    buf.setColor(QColor("#ffffff"))
    fmt.setBuffer(buf)
    s.setFormat(fmt)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(s))
    layer.setLabelsEnabled(True)
    layer.triggerRepaint()


class NodeStyler(QgsProcessingLayerPostProcessorInterface):
    def postProcessLayer(self, layer, context, feedback):
        style_nodes(layer)
