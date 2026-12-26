"""Differences between QGIS 3.28 … 4.x kept in one place."""
import configparser
import os

from qgis.core import NULL, Qgis, QgsField, QgsUnitTypes, QgsWkbTypes
from qgis.PyQt.QtCore import QMetaType, QVariant

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))

#: Set to False when the version in metadata.txt is raised for release.
DEV_BUILD = False

# QgsField takes QMetaType from 3.38 on; QVariant types are deprecated there.
if Qgis.QGIS_VERSION_INT >= 33800:
    _T = QMetaType.Type
    STRING, DOUBLE, INT, LONGLONG = _T.QString, _T.Double, _T.Int, _T.LongLong
    BOOL, DATE = _T.Bool, _T.QDate
else:
    STRING, DOUBLE, INT, LONGLONG = QVariant.String, QVariant.Double, QVariant.Int, QVariant.LongLong
    BOOL, DATE = QVariant.Bool, QVariant.Date


def field(name, kind):
    return QgsField(name, kind)


def is_null(v):
    if v is None:
        return True
    if isinstance(v, QVariant):
        return v.isNull()
    try:
        return bool(v == NULL) and not isinstance(v, (int, float, str))
    except Exception:
        return False


def plain(v):
    """Value for text files: None, bool, int, float or str."""
    if is_null(v):
        return None
    if isinstance(v, (bool, int, float, str)):
        return v
    for cls in ("toPyDateTime", "toPyDate", "toPyTime"):
        if hasattr(v, cls):
            return getattr(v, cls)().isoformat()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "; ".join(str(plain(x)) for x in v)
    return str(v)


def is_metric(crs):
    return crs.isValid() and not crs.isGeographic() and crs.mapUnits() == QgsUnitTypes.DistanceMeters


def is_line(geometry_type):
    return geometry_type == QgsWkbTypes.LineGeometry


def plugin_version():
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(os.path.join(PLUGIN_DIR, "metadata.txt"), encoding="utf-8")
    return cp.get("general", "version", fallback="?") + ("-dev" if DEV_BUILD else "")
