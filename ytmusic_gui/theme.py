"""ytmusic_gui/theme.py: the window's look: Fusion, light/dark, and an accent colour (14.2.0).

    install(app)                 once, before the window is made (app.main): Fusion,
                                 the default theme, and a live switch when the
                                 system's light/dark setting changes
    set_theme(app, mode, accent) the user's choice (View > Theme; kept in window.json)
    apply(app, dark, accent)     set one palette (set_theme and the tests use it)
    colors(widget)               the colours the custom-drawn lists use (ResultDelegate)

The choices:
    mode     "system" (default: light or dark like your desktop), "light", "dark"
    accent   "lavender" (default), "blue", "teal", "rose", "amber"

Why Fusion: it is part of Qt and looks the same on Linux and macOS, so one
palette and one small style sheet give the whole window its look. Native
styles (GTK, macOS) ignore parts of a palette.

Light or dark ("system"): Qt 6.5+ reports your desktop's colour scheme
(GNOME, KDE, macOS). When it cannot tell ("Unknown", e.g. a bare window
manager), the palette Qt started with decides: a dark window colour means dark.

Contrast (WCAG 2.1 AA needs 4.5:1). Every accent was checked in both modes:
text on the accent, the accent on the list backgrounds (the "In library"
mark), and the kind label's text on its tint. The lowest of all 10 pairs
is 4.52:1 (blue). Body text: #1C1A24 on #FFFFFF 17.2:1, #ECEAF4 on #26232F
12.9:1. Artist and album names use the full text colour, never a muted one.

Everything here is fixed text written by this program: nothing from
YouTube or from a file reaches the style sheet.
"""

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from ytmusic_cli.ui import get_ui

# ---- the palettes ------------------------------------------------------------
# The neutral colours of each mode; an accent (below) fills in the rest.
_LIGHT = {
    "window": "#F7F5FC", "window_text": "#1C1A24", "base": "#FFFFFF", "alternate_base": "#F1EEFA",
    "text": "#1C1A24", "button": "#EFECF7", "button_text": "#1C1A24", "tooltip_base": "#FFFFFF",
    "tooltip_text": "#1C1A24", "placeholder": "#5F5A70", "on_accent": "#FFFFFF",
    "disabled_text": "#8E8A99", "warning": "#B3261E", "border": "#D9D4E8",
}
_DARK = {
    "window": "#1E1C26", "window_text": "#ECEAF4", "base": "#26232F", "alternate_base": "#2C2937",
    "text": "#ECEAF4", "button": "#2F2C3A", "button_text": "#ECEAF4", "tooltip_base": "#2F2C3A",
    "tooltip_text": "#ECEAF4", "placeholder": "#A6A1B8", "on_accent": "#1B1830",
    "disabled_text": "#7D7990", "warning": "#F2B8B5", "border": "#3B3748",
}
# accent name -> (light mode, dark mode): the accent, its tint (chip) and the text on the tint.
_ACCENTS: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "lavender": ({"accent": "#6E56CF", "chip": "#ECE8FB", "chip_text": "#5B45B8"},
                 {"accent": "#B9A8F5", "chip": "#3A3354", "chip_text": "#D9CFFF"}),
    "blue": ({"accent": "#2563EB", "chip": "#E3ECFD", "chip_text": "#1E4FC0"},
             {"accent": "#93C5FD", "chip": "#1F3350", "chip_text": "#CFE3FF"}),
    "teal": ({"accent": "#0F766E", "chip": "#DDF3F0", "chip_text": "#0D5F59"},
             {"accent": "#5EEAD4", "chip": "#173A37", "chip_text": "#BFF5EC"}),
    "rose": ({"accent": "#BE185D", "chip": "#FBE4EE", "chip_text": "#9D174D"},
             {"accent": "#F9A8D4", "chip": "#4A2236", "chip_text": "#FFD3E8"}),
    "amber": ({"accent": "#A64B07", "chip": "#FBEBD7", "chip_text": "#92400E"},
              {"accent": "#FCD34D", "chip": "#43361A", "chip_text": "#FFE9A8"}),
}
# What View > Theme offers, in order: (value, menu text).
MODES = (("system", "Follow the system"), ("light", "Light"), ("dark", "Dark"))
ACCENTS = tuple((name, name.capitalize()) for name in _ACCENTS)
DEFAULT_MODE, DEFAULT_ACCENT = "system", "lavender"

# The style sheet only touches widgets this program names (setObjectName),
# so every other widget keeps Fusion's look with the palette above. Colours
# come in through {names}, filled from the palette in use.
_STYLE = """
QListWidget#sidebar {{
    background: {window}; border: none; border-right: 1px solid {border}; outline: 0;
    padding: 8px 6px;
}}
QListWidget#sidebar::item {{ padding: 8px 10px; margin: 1px 0; border-radius: 8px; }}
QListWidget#sidebar::item:hover {{ background: {chip}; }}
QListWidget#sidebar::item:selected {{ background: {accent}; color: {on_accent}; }}
QWidget#playerBar {{ border-top: 1px solid {border}; }}
QToolButton#playButton {{
    background: {accent}; border: none; border-radius: 22px; padding: 6px;
}}
QToolButton#playButton:disabled {{ background: {border}; }}
QPushButton[primary="true"] {{
    background: {accent}; color: {on_accent}; border: 1px solid {accent};
    border-radius: 6px; padding: 5px 14px;
}}
QPushButton[primary="true"]:disabled {{ background: {border}; color: {disabled_text}; border-color: {border}; }}
QToolButton#logButton[problems="true"] {{ color: {warning}; font-weight: 600; }}
QLabel#noteState[error="true"] {{ color: {warning}; }}
QLabel#pageTitle {{ font-size: 15pt; font-weight: 600; }}
QLabel#nowPlaying {{ font-weight: 600; }}
"""


@dataclass(frozen=True)
class Colors:
    """The colours the custom-drawn search results use (see search_panel.ResultDelegate)."""
    chip: QColor          # the type label's background ("SONG", "ALBUM" ...)
    chip_text: QColor
    accent: QColor        # the "In library" mark
    warning: QColor       # the "Unavailable" mark


def _palette(spec: dict[str, str]) -> QPalette:
    """Build a QPalette from one of the two tables above.

    QPalette(button, window) first works out the bevel shades (light, mid,
    dark, shadow) that Fusion draws with; the roles are then set one by one.
    """
    pal = QPalette(QColor(spec["button"]), QColor(spec["window"]))
    role = QPalette.ColorRole
    for name, which in (("window", role.Window), ("window_text", role.WindowText),
                        ("base", role.Base), ("alternate_base", role.AlternateBase),
                        ("text", role.Text), ("button", role.Button),
                        ("button_text", role.ButtonText), ("tooltip_base", role.ToolTipBase),
                        ("tooltip_text", role.ToolTipText), ("placeholder", role.PlaceholderText),
                        ("accent", role.Highlight), ("on_accent", role.HighlightedText),
                        ("accent", role.Link), ("accent", role.LinkVisited)):
        pal.setColor(which, QColor(spec[name]))
    if hasattr(role, "Accent"):                     # Qt 6.6+: the system "accent" role
        pal.setColor(role.Accent, QColor(spec["accent"]))
    disabled = QPalette.ColorGroup.Disabled
    for which in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(disabled, which, QColor(spec["disabled_text"]))
    # A selection in a window that is not active stays visible (Fusion greys it otherwise).
    pal.setColor(QPalette.ColorGroup.Inactive, role.Highlight, QColor(spec["accent"]))
    pal.setColor(QPalette.ColorGroup.Inactive, role.HighlightedText, QColor(spec["on_accent"]))
    return pal


def _spec(dark: bool, accent: str) -> dict[str, str]:
    """The full colour table for a mode and an accent (an unknown accent: lavender)."""
    light_part, dark_part = _ACCENTS.get(accent, _ACCENTS[DEFAULT_ACCENT])
    return {**(_DARK if dark else _LIGHT), **(dark_part if dark else light_part)}


def apply(app: QApplication, dark: bool, accent: str = DEFAULT_ACCENT) -> None:
    """Use the dark or the light palette with `accent`, and the style sheet coloured to match.

    Setting the style sheet again makes Qt re-draw every widget with the new
    colours. Called by: set_theme(), and when the system's scheme changes.
    """
    spec = _spec(dark, accent)
    app.setPalette(_palette(spec))
    app.setStyleSheet(_STYLE.format(**spec))
    app.setProperty("ytmusicDark", dark)            # read by colors()
    app.setProperty("ytmusicAccent", accent if accent in _ACCENTS else DEFAULT_ACCENT)


def _system_dark(app: QApplication) -> bool:
    """True when the desktop asks for dark; when it does not say, how Qt started (install())."""
    scheme = QGuiApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return bool(app.property("ytmusicStartedDark"))


def installed(app: QApplication) -> bool:
    """True once install() ran (the tests make windows without it)."""
    return app.property("ytmusicStartedDark") is not None


def set_theme(app: QApplication, mode: str, accent: str) -> None:
    """Use `mode` ("system", "light", "dark") and `accent` (see ACCENTS).

    Raises ValueError for a value not offered (window.json is checked
    before it gets here, so that would be a bug). Called by: install(),
    MainWindow (the saved choice at start, and View > Theme).
    """
    if mode not in dict(MODES) or accent not in _ACCENTS:
        raise ValueError(f"unknown theme: {mode!r}, {accent!r}")
    app.setProperty("ytmusicMode", mode)
    dark = _system_dark(app) if mode == "system" else mode == "dark"
    apply(app, dark, accent)


def install(app: QApplication) -> None:
    """Fusion, the default theme (follow the system, lavender), and a live switch.

    The palette Qt chose at start is read BEFORE it is replaced: it is the
    only hint left when the desktop does not report a scheme.
    Called by: app.main(), before the window is made.
    """
    app.setProperty("ytmusicStartedDark", app.palette().color(QPalette.ColorRole.Window).lightness() < 128)
    # Fusion is built into Qt; if a stripped-down Qt lacked it, say so (the window still works).
    style = app.setStyle("Fusion")
    if style is None:
        get_ui().say("Warning: Qt's Fusion style is missing; the window keeps Qt's default look.",
                     error=True)
    app.setProperty("ytmusicStyle", style.name().lower() if style is not None else "")
    set_theme(app, DEFAULT_MODE, DEFAULT_ACCENT)
    # Follow a change made while the window is open (e.g. GNOME's dark switch),
    # but only while "Follow the system" is chosen.
    QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _scheme: _follow_system(app))


def _follow_system(app: QApplication) -> None:
    """The desktop switched light/dark: follow it if the mode is "system"."""
    if app.property("ytmusicMode") == "system":
        apply(app, _system_dark(app), str(app.property("ytmusicAccent") or DEFAULT_ACCENT))


def colors(widget: QWidget) -> Colors:
    """The accent colours for the palette in use (light ones if install() was not called).

    Called by: ResultDelegate.paint(), for every row drawn (a dict lookup; cheap).
    """
    app = QApplication.instance()
    themed = app.property("ytmusicDark") if app is not None else None
    if themed is None:
        # Not themed (the tests make a window without app.main): go by the widget's own palette.
        dark = widget.palette().color(QPalette.ColorRole.Base).lightness() < 128
    else:
        dark = bool(themed)
    spec = _spec(dark, str(app.property("ytmusicAccent") or DEFAULT_ACCENT) if app is not None
                 else DEFAULT_ACCENT)
    return Colors(QColor(spec["chip"]), QColor(spec["chip_text"]), QColor(spec["accent"]),
                  QColor(spec["warning"]))
