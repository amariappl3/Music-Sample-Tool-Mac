"""ytmusic_gui/icons.py: make_icon(), the window's small icons, drawn in the theme's colours (14.2.0).

    player   play, pause, next, previous, stop        (PlayerBar)
    pages    listen, downloads, logins, browse, help  (Sidebar)

Drawn with QPainter into transparent pixmaps: the same on Linux and macOS
(desktop icon themes differ, and macOS has none), sharp at any size, and
re-drawn in the new colours when the theme changes. Nothing is read from
a file.
"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

KINDS = ("play", "pause", "next", "previous", "stop", "listen", "downloads", "logins", "browse", "help")


def make_icon(kind: str, color: QColor, disabled: QColor, size: int = 48,
              selected: QColor | None = None) -> QIcon:
    """An icon of `kind` (see KINDS): `color`; `disabled` when off; `selected` on a selected row.

    The greyed version Qt would make on its own is nearly invisible for a
    white icon, hence `disabled`. Raises ValueError for an unknown kind (a bug).
    Called by: PlayerBar._paint_icons(), Sidebar._paint_icons().
    """
    icon = QIcon()
    icon.addPixmap(_draw(kind, color, size), QIcon.Mode.Normal)
    icon.addPixmap(_draw(kind, disabled, size), QIcon.Mode.Disabled)
    if selected is not None:
        icon.addPixmap(_draw(kind, selected, size), QIcon.Mode.Selected)
    return icon


def _draw(kind: str, color: QColor, size: int) -> QPixmap:
    """One pixmap of make_icon()."""
    if kind not in KINDS:
        raise ValueError(f"unknown icon: {kind!r}")
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        _shape(painter, kind, float(size), color)
    finally:
        painter.end()
    return pixmap


def _shape(painter: QPainter, kind: str, s: float, color: QColor) -> None:
    """Paint one shape on an s-by-s square (fill = `color`; outlines set their own pen)."""
    def triangle(left: float, right: float) -> None:
        """A right-pointing triangle between x=left and x=right, centred vertically."""
        path = QPainterPath(QPointF(left, s * 0.22))
        path.lineTo(right, s * 0.5)
        path.lineTo(left, s * 0.78)
        path.closeSubpath()
        painter.drawPath(path)

    def outline(width: float) -> None:
        """Draw lines, not filled shapes, from here on."""
        painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "play":
        triangle(s * 0.32, s * 0.78)
    elif kind == "pause":
        painter.drawRoundedRect(QRectF(s * 0.28, s * 0.22, s * 0.15, s * 0.56), 2, 2)
        painter.drawRoundedRect(QRectF(s * 0.57, s * 0.22, s * 0.15, s * 0.56), 2, 2)
    elif kind == "stop":
        painter.drawRoundedRect(QRectF(s * 0.27, s * 0.27, s * 0.46, s * 0.46), 3, 3)
    elif kind in ("next", "previous"):
        if kind == "previous":                       # draw "next", mirrored
            painter.translate(s, 0)
            painter.scale(-1, 1)
        triangle(s * 0.22, s * 0.64)
        painter.drawRoundedRect(QRectF(s * 0.66, s * 0.22, s * 0.11, s * 0.56), 2, 2)
    elif kind == "listen":                           # a music note
        painter.drawEllipse(QRectF(s * 0.18, s * 0.60, s * 0.30, s * 0.24))
        painter.drawRect(QRectF(s * 0.40, s * 0.16, s * 0.08, s * 0.58))
        flag = QPainterPath(QPointF(s * 0.44, s * 0.16))
        flag.cubicTo(s * 0.60, s * 0.20, s * 0.80, s * 0.30, s * 0.72, s * 0.50)
        flag.cubicTo(s * 0.70, s * 0.38, s * 0.58, s * 0.32, s * 0.44, s * 0.32)
        flag.closeSubpath()
        painter.drawPath(flag)
    elif kind == "downloads":                        # an arrow into a tray
        outline(s * 0.09)
        painter.drawLine(QPointF(s * 0.5, s * 0.16), QPointF(s * 0.5, s * 0.60))
        painter.drawPolyline([QPointF(s * 0.30, s * 0.42), QPointF(s * 0.5, s * 0.62),
                              QPointF(s * 0.70, s * 0.42)])
        painter.drawPolyline([QPointF(s * 0.18, s * 0.66), QPointF(s * 0.18, s * 0.82),
                              QPointF(s * 0.82, s * 0.82), QPointF(s * 0.82, s * 0.66)])
    elif kind == "logins":                           # a key
        outline(s * 0.09)
        painter.drawEllipse(QRectF(s * 0.14, s * 0.30, s * 0.32, s * 0.32))
        painter.drawLine(QPointF(s * 0.46, s * 0.46), QPointF(s * 0.86, s * 0.46))
        painter.drawLine(QPointF(s * 0.74, s * 0.46), QPointF(s * 0.74, s * 0.62))
        painter.drawLine(QPointF(s * 0.86, s * 0.46), QPointF(s * 0.86, s * 0.60))
    elif kind == "browse":                           # a magnifying glass
        outline(s * 0.09)
        painter.drawEllipse(QRectF(s * 0.16, s * 0.16, s * 0.44, s * 0.44))
        painter.drawLine(QPointF(s * 0.54, s * 0.54), QPointF(s * 0.82, s * 0.82))
    else:                                            # "help": a question mark in a circle
        outline(s * 0.08)
        painter.drawEllipse(QRectF(s * 0.12, s * 0.12, s * 0.76, s * 0.76))
        font = QFont()
        font.setBold(True)
        font.setPixelSize(int(s * 0.5))
        painter.setFont(font)
        painter.drawText(QRectF(0, 0, s, s), int(Qt.AlignmentFlag.AlignCenter), "?")
