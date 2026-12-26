import os

from qgis.core import QgsProcessingProvider
from qgis.PyQt.QtGui import QIcon

from .algorithm import CreateNodesAlgorithm
from .compat import PLUGIN_DIR
from .i18n import tr
from .lookup import CutByKpAlgorithm, KpToPointsAlgorithm, PointsToKpAlgorithm


class LineNodeProvider(QgsProcessingProvider):
    def id(self):
        return "linenodeprocessor"

    def name(self):
        return tr("Line Node Processor")

    def icon(self):
        return QIcon(os.path.join(PLUGIN_DIR, "icons", "icon.ico"))

    def loadAlgorithms(self):
        for alg in (CreateNodesAlgorithm, KpToPointsAlgorithm, PointsToKpAlgorithm, CutByKpAlgorithm):
            self.addAlgorithm(alg())
