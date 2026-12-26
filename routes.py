"""Turn line features into routes. Shared by every algorithm and by the KP panel."""
from qgis.core import QgsGeometry, QgsProcessingException

from .compat import plain
from .core.chainage import Route
from .i18n import tr


class Line:
    __slots__ = ("fid", "group", "order", "parts", "attrs")

    def __init__(self, fid, group, order, parts, attrs):
        self.fid, self.group, self.order, self.parts, self.attrs = fid, group, order, parts, attrs


def read_lines(source, group_field, order_field, keep_attrs, cancelled=lambda: False):
    lines, skipped = [], 0
    for feat in source.getFeatures():
        if cancelled():
            raise QgsProcessingException(tr("Cancelled"))
        parts = []
        geom = feat.geometry()
        if not geom.isNull() and not geom.isEmpty():
            g = geom.constGet()
            if g.hasCurvedSegments():
                geom = QgsGeometry(g.segmentize())
            for p in geom.constParts():
                pts = [(v.x(), v.y()) for v in p.vertices()]
                if any(a != b for a, b in zip(pts, pts[1:])):
                    parts.append(pts)
        if not parts:
            skipped += 1
            continue
        lines.append(Line(feat.id(), feat[group_field] if group_field else None,
                           plain(feat[order_field]) if order_field else None, parts,
                           feat.attributes() if keep_attrs else ()))
    return lines, skipped


def build_routes(lines, group_field, continuous, order_field, kp_start, reverse):
    """[(group name, route name, Route)] in order of first appearance."""
    def gname(ln):
        if not group_field:
            return f"feat_{ln.fid}"
        v = plain(ln.group)
        return "NULL" if v is None or v == "" else str(v)

    def route(members):
        return Route([(ln, p) for ln in members for p in ln.parts], kp_start, reverse)
    groups = {}
    for ln in lines:
        groups.setdefault(gname(ln), []).append(ln)
    out = []
    for name, members in groups.items():
        if order_field:
            # numbers first in numeric order, then text, then empty values
            members.sort(key=lambda m: (2, 0, "") if m.order is None else (0, m.order, "") if isinstance(m.order, (int, float)) else (1, 0, str(m.order)))
        if continuous:
            out.append((name, name, route(members)))
        else:
            for ln in members:
                out.append((name, name if len(members) == 1 else f"{name} (ID {ln.fid})", route([ln])))
    return out
