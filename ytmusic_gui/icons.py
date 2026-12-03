"""ytmusic_gui/icons.py: make_icon(), the window's small icons, drawn in the theme's colours.

Overview: Beginner Guide, chapter "ytmusic_gui/icons.py".
"""

from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap


def make_icon(kind: str, color: QColor, disabled: QColor, size: int = 48,
              selected: QColor | None = None) -> QIcon:
    """An icon of `kind` (see KINDS, the names in _SHAPES): `color`; `disabled` when off; `selected` on a selected row.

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
    """One pixmap of make_icon().

    Called by: make_icon().
    """
    if kind not in _SHAPES:
        raise ValueError(f"unknown icon: {kind!r}")
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        _SHAPES[kind](_Canvas(painter, float(size), color))
    finally:
        painter.end()
    return pixmap


class _Canvas:
    """A painter plus the size and colour of one icon, with the few helpers every shape uses.

    Every position and length below is a fraction of the icon's side (0.5 is the middle),
    so one drawing serves every size. The painter starts with no outline and a fill of the
    icon's colour; outline() switches to lines.
    """

    def __init__(self, painter: QPainter, side: float, color: QColor) -> None:
        """Remember the painter, the icon's size in pixels and its colour for the drawing helpers.

        Called by: _draw().
        """
        self.painter = painter
        self.side = side
        self.color = color

    def point(self, x: float, y: float) -> QPointF:
        """The point at fractions (x, y) of the side.

        Called by: _Canvas.triangle(), _browse(), _convert(), _downloads(), _listen(), _logins().
        """
        return QPointF(self.side * x, self.side * y)

    def rect(self, x: float, y: float, width: float, height: float) -> QRectF:
        """The rectangle at fractions (x, y), width by height.

        Called by: _Canvas.round_rect(), _browse(), _help(), _listen(), _logins().
        """
        return QRectF(self.side * x, self.side * y, self.side * width, self.side * height)

    def round_rect(self, x: float, y: float, width: float, height: float, radius: float) -> None:
        """A filled rectangle with corners rounded by `radius` pixels.

        Called by: _next(), _pause(), _stop().
        """
        self.painter.drawRoundedRect(self.rect(x, y, width, height), radius, radius)

    def triangle(self, left: float, right: float) -> None:
        """A filled right-pointing triangle between x=left and x=right, centred vertically.

        Called by: _next(), _play().
        """
        path = QPainterPath(self.point(left, 0.22))
        path.lineTo(self.point(right, 0.5))
        path.lineTo(self.point(left, 0.78))
        path.closeSubpath()
        self.painter.drawPath(path)

    def outline(self, width: float) -> None:
        """Draw lines of this width (a fraction of the side), not filled shapes, from here on.

        Called by: _browse(), _convert(), _downloads(), _help(), _logins().
        """
        self.painter.setPen(QPen(self.color, self.side * width, Qt.PenStyle.SolidLine,
                                 Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        self.painter.setBrush(Qt.BrushStyle.NoBrush)


def _play(c: _Canvas) -> None:
    """Draw the play icon: a triangle.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.triangle(0.32, 0.78)


def _pause(c: _Canvas) -> None:
    """Draw the pause icon: two bars.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.round_rect(0.28, 0.22, 0.15, 0.56, 2)
    c.round_rect(0.57, 0.22, 0.15, 0.56, 2)


def _stop(c: _Canvas) -> None:
    """Draw the stop icon: a square.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.round_rect(0.27, 0.27, 0.46, 0.46, 3)


def _next(c: _Canvas) -> None:
    """Draw the next-track icon: a triangle and a bar.

    Called by: _previous(), and _draw through the _SHAPES table (by icon name).
    """
    c.triangle(0.22, 0.64)
    c.round_rect(0.66, 0.22, 0.11, 0.56, 2)


def _previous(c: _Canvas) -> None:
    """The next icon, mirrored left to right.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.painter.translate(c.side, 0)
    c.painter.scale(-1, 1)
    _next(c)


def _listen(c: _Canvas) -> None:
    """A music note: head, stem and flag.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.painter.drawEllipse(c.rect(0.18, 0.60, 0.30, 0.24))
    c.painter.drawRect(c.rect(0.40, 0.16, 0.08, 0.58))
    flag = QPainterPath(c.point(0.44, 0.16))
    flag.cubicTo(c.point(0.60, 0.20), c.point(0.80, 0.30), c.point(0.72, 0.50))
    flag.cubicTo(c.point(0.70, 0.38), c.point(0.58, 0.32), c.point(0.44, 0.32))
    flag.closeSubpath()
    c.painter.drawPath(flag)


def _downloads(c: _Canvas) -> None:
    """An arrow pointing down into a tray.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.outline(0.09)
    c.painter.drawLine(c.point(0.5, 0.16), c.point(0.5, 0.60))
    c.painter.drawPolyline([c.point(0.30, 0.42), c.point(0.5, 0.62), c.point(0.70, 0.42)])
    c.painter.drawPolyline([c.point(0.18, 0.66), c.point(0.18, 0.82),
                            c.point(0.82, 0.82), c.point(0.82, 0.66)])


def _logins(c: _Canvas) -> None:
    """A key.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.outline(0.09)
    c.painter.drawEllipse(c.rect(0.14, 0.30, 0.32, 0.32))
    c.painter.drawLine(c.point(0.46, 0.46), c.point(0.86, 0.46))
    c.painter.drawLine(c.point(0.74, 0.46), c.point(0.74, 0.62))
    c.painter.drawLine(c.point(0.86, 0.46), c.point(0.86, 0.60))


def _browse(c: _Canvas) -> None:
    """A magnifying glass.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.outline(0.09)
    c.painter.drawEllipse(c.rect(0.16, 0.16, 0.44, 0.44))
    c.painter.drawLine(c.point(0.54, 0.54), c.point(0.82, 0.82))


def _help(c: _Canvas) -> None:
    """A question mark in a circle.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.outline(0.08)
    c.painter.drawEllipse(c.rect(0.12, 0.12, 0.76, 0.76))
    font = QFont()
    font.setBold(True)
    font.setPixelSize(int(c.side * 0.5))
    c.painter.setFont(font)
    c.painter.drawText(QRectF(0, 0, c.side, c.side), int(Qt.AlignmentFlag.AlignCenter), "?")


def _convert(c: _Canvas) -> None:
    """Two arrows, one to the right above one to the left: a change from one thing to another.

    Called by: _draw, through the _SHAPES table (by icon name).
    """
    c.outline(0.09)
    c.painter.drawLine(c.point(0.18, 0.34), c.point(0.82, 0.34))
    c.painter.drawPolyline([c.point(0.64, 0.18), c.point(0.82, 0.34), c.point(0.64, 0.50)])
    c.painter.drawLine(c.point(0.82, 0.68), c.point(0.18, 0.68))
    c.painter.drawPolyline([c.point(0.36, 0.52), c.point(0.18, 0.68), c.point(0.36, 0.84)])


# Icon name -> the function that draws it. This table is the whole list of icons: KINDS is
# taken from it, and make_icon() refuses any name that is not a key. To add an icon, write
# one function above and add one line here (the order below is the order of KINDS).
_SHAPES: dict[str, Callable[[_Canvas], None]] = {
    "play": _play,
    "pause": _pause,
    "next": _next,
    "previous": _previous,
    "stop": _stop,
    "listen": _listen,
    "downloads": _downloads,
    "logins": _logins,
    "browse": _browse,
    "convert": _convert,
    "help": _help,
}
KINDS = tuple(_SHAPES)
