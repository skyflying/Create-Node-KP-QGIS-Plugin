"""CSV and Shapefile writers. Every failure raises, so nothing is lost silently."""
import csv

from qgis.core import QgsFeature, QgsFields, QgsVectorFileWriter, QgsWkbTypes

from ..compat import BOOL, DATE, DOUBLE, INT, LONGLONG, STRING, field, is_null, plain
from ..core.naming import UniqueNames, truncate_utf8


def write_csv(path, columns, rows):
    # utf-8-sig: Excel only recognises Chinese text in a CSV when the BOM is present
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(columns)
        w.writerows(["" if v is None else v for v in r] for r in rows)


def write_shp(path, fields, features, crs, transform_context):
    """Returns (renamed {old: new}, number of shortened text values)."""
    names = UniqueNames()
    out, renamed, as_text = QgsFields(), {}, []
    for f in fields:
        name = names.take(f.name(), max_bytes=10)
        if name != f.name():
            renamed[f.name()] = name
        native = f.type() in (STRING, DOUBLE, INT, LONGLONG, BOOL, DATE)
        kind = f.type() if native else STRING
        as_text.append(kind == STRING)
        nf = field(name, kind)
        if kind == STRING:
            nf.setLength(254)
        out.append(nf)
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "ESRI Shapefile"
    opts.fileEncoding = "UTF-8"
    writer = QgsVectorFileWriter.create(path, out, QgsWkbTypes.Point, crs, transform_context, opts)
    if writer.hasError() != QgsVectorFileWriter.NoError:
        raise OSError(writer.errorMessage())
    cut = 0
    for src in features:
        feat = QgsFeature(out)
        feat.setGeometry(src.geometry())
        attrs = []
        for v, text in zip(src.attributes(), as_text):
            if is_null(v):
                v = None
            elif text:
                v = str(plain(v))
                short = truncate_utf8(v, 254)
                cut += short != v
                v = short
            attrs.append(v)
        feat.setAttributes(attrs)
        if not writer.addFeature(feat):
            raise OSError(writer.errorMessage())
    del writer
    return renamed, cut
