"""
Visual theme for the Isobar Logger viewer: graphite instrument surfaces with a brass accent
(after the brass bezel of an aneroid barometer), Barlow typography with tabular
figures, light and dark variants.

Trace colours were checked with a palette validator (lightness band, chroma, CVD
separation, contrast vs the plot surface): dark #C29236/#4E8FD8 on #1F252C,
light #8C6414/#2F6DAE on #FFFFFF.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Optional

import pyqtgraph as pg
from pyqtgraph.dockarea.Dock import Dock, DockLabel
from qtpy import QtCore, QtGui, QtWidgets

try:
    from qtpy import QtSvg
except ImportError:  # pragma: no cover
    QtSvg = None

FONT_DIR = Path(__file__).with_name("fonts")
UI_FONT = "Barlow Tab"
READOUT_FONT = "Barlow Semi Condensed Tab"

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "window": "#1A1F25",
        "panel": "#20262D",
        "surface": "#1F252C",  # plot background
        "raised": "#2A323B",
        "field": "#171C21",
        "border": "#36404B",
        "grid": "#36404B",
        "text": "#E3E8ED",
        "text2": "#93A0AD",
        "accent": "#C29236",
        "accent_hover": "#D1A24A",
        "on_accent": "#1A1F25",
        "accent_soft": "rgba(194, 146, 54, 0.20)",
        "good": "#4FB287",
        "bad": "#E0675C",
        "series1": "#C29236",
        "series2": "#4E8FD8",
    },
    "light": {
        "window": "#E8ECF0",
        "panel": "#F5F7F9",
        "surface": "#FFFFFF",
        "raised": "#FFFFFF",
        "field": "#FFFFFF",
        "border": "#C9D1D9",
        "grid": "#C9D1D9",
        "text": "#1C252E",
        "text2": "#5A6775",
        "accent": "#8C6414",
        "accent_hover": "#7A5710",
        "on_accent": "#FFFFFF",
        "accent_soft": "rgba(140, 100, 20, 0.14)",
        "good": "#2E8B5E",
        "bad": "#B83A30",
        "series1": "#8C6414",
        "series2": "#2F6DAE",
    },
}

current: dict[str, str] = THEMES["dark"]
current_name = "dark"

# ---------------------------------------------------------------- icons

# 24x24 stroke icons, drawn for this app.
_ICON_PATHS = {
    "refresh": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.2h-4.2"/>',
    "trash": '<path d="M4.5 7h15"/><path d="M9.5 7V4.5h5V7"/><path d="M6.5 7l.9 12.5h9.2L17.5 7"/>',
    "save": '<path d="M12 4v11"/><path d="M7.5 10.5 12 15l4.5-4.5"/><path d="M5 19.5h14"/>',
    "plot": '<path d="M4.5 4.5v15h15"/><path d="M7.5 15l3.5-4.5 3 2.5 4.5-6"/>',
    "multi": '<path d="M4.5 4.5v15h15"/><path d="M7.5 16l3.5-4 3 2 4.5-5.5"/><path d="M7.5 10.5l3.5 1.5 3-3 4.5 1" opacity=".55"/>',
    "close": '<path d="M7 7l10 10"/><path d="M17 7 7 17"/>',
    "sliders": '<path d="M4.5 7h9"/><path d="M17.5 7h2"/><circle cx="15.5" cy="7" r="2"/>'
    '<path d="M4.5 12h3"/><path d="M11.5 12h8"/><circle cx="9.5" cy="12" r="2"/>'
    '<path d="M4.5 17h11"/><path d="M19.5 17h0"/><circle cx="17.5" cy="17" r="2"/>',
    "theme": '<circle cx="12" cy="12" r="7.5"/><path d="M12 4.5a7.5 7.5 0 0 1 0 15z" fill="currentColor"/>',
    "flag": '<path d="M6.5 20.5v-16"/><path d="M6.5 5h11l-2.5 3.75L17.5 12.5h-11"/>',
    "note": '<path d="M5 19.5l1-4.2L15.8 5.5l3.2 3.2-9.8 9.8z"/><path d="M13.5 7.8l3.2 3.2"/>',
    "open": '<path d="M3.5 18.5v-12h6l2 2.5h9v9.5z"/>',
    "spectrum": '<path d="M4.5 4.5v15h15"/><path d="M7.5 7.5c1.5 0 1.5 8 3 8s1.5-4.5 3-4.5 1.5 3 3 3 1.5-1 2-1"/>',
    "chev_down": '<path d="M7 10l5 5 5-5"/>',
    "chev_up": '<path d="M7 14l5-5 5 5"/>',
    "check": '<path d="M6.5 12.5l3.5 3.5 7.5-8"/>',
}


def _svg(name: str, color: str, stroke: float = 1.75) -> bytes:
    body = _ICON_PATHS[name].replace("currentColor", color)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
        f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    ).encode()


def icon(name: str, color: Optional[str] = None, size: int = 20) -> QtGui.QIcon:
    color = color or current["text"]
    if QtSvg is None:
        return QtGui.QIcon()
    renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(_svg(name, color)))
    ico = QtGui.QIcon()
    for scale in (1, 2):
        pm = QtGui.QPixmap(size * scale, size * scale)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        renderer.render(p)
        p.end()
        pm.setDevicePixelRatio(scale)
        ico.addPixmap(pm)
    return ico


def dot_icon(color: str, size: int = 12) -> QtGui.QIcon:
    pm = QtGui.QPixmap(size * 2, size * 2)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawEllipse(QtCore.QRectF(size * 0.5, size * 0.5, size, size))
    p.end()
    pm.setDevicePixelRatio(2)
    return QtGui.QIcon(pm)


_icon_dir = Path(tempfile.mkdtemp(prefix="isobar_logger_icons_"))


def _icon_file(name: str, color: str) -> str:
    f = _icon_dir / f"{name}_{color.strip('#')}.svg"
    if not f.exists():
        f.write_bytes(_svg(name, color, stroke=2.2))
    return f.as_posix()


# ---------------------------------------------------------------- fonts


def load_fonts() -> None:
    for f in sorted(FONT_DIR.glob("*.ttf")):
        QtGui.QFontDatabase.addApplicationFont(str(f))


def ui_font(point_size: float = 10.5, weight: QtGui.QFont.Weight = QtGui.QFont.Weight.Normal) -> QtGui.QFont:
    f = QtGui.QFont(UI_FONT)
    f.setPointSizeF(point_size)
    f.setWeight(weight)
    return f


# ---------------------------------------------------------------- stylesheet

_QSS = """
* {{ font-family: "{ui_font}"; }}
QWidget {{ color: {text}; font-size: 10.5pt; }}
QMainWindow, QWidget#central, DockArea {{ background: {window}; }}
QWidget#settingsPage, QScrollArea#settingsScroll, QScrollArea#settingsScroll > QWidget > QWidget {{
    background: {panel};
}}
QScrollArea {{ border: none; }}

QToolBar {{
    background: {panel}; border: none; border-bottom: 1px solid {border};
    padding: 6px 10px; spacing: 2px;
}}
QToolBar::separator {{ background: {border}; width: 1px; margin: 6px 8px; }}
QToolBar QToolButton {{
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 5px 9px; color: {text};
}}
QToolBar QToolButton:hover {{ background: {raised}; border-color: {border}; }}
QToolBar QToolButton:pressed {{ background: {accent_soft}; }}
QToolBar QToolButton:checked {{ background: {raised}; border-color: {border}; }}
QToolBar QToolButton#connectButton {{ border-color: {border}; background: {raised}; padding: 5px 12px; }}
QToolBar QToolButton#connectButton:checked {{ border-color: {good}; }}

QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
    background: {field}; border: 1px solid {border}; border-radius: 5px;
    padding: 3px 8px; min-height: 22px;
    selection-background-color: {accent}; selection-color: {on_accent};
}}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ border-color: {text2}; }}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{ border-color: {accent}; }}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {text2}; background: {panel}; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url({chev_down}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {raised}; border: 1px solid {border}; outline: 0; padding: 4px;
    selection-background-color: {accent_soft}; selection-color: {text};
}}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ border: none; width: 16px; }}
QAbstractSpinBox::up-arrow {{ image: url({chev_up}); width: 10px; height: 10px; }}
QAbstractSpinBox::down-arrow {{ image: url({chev_down}); width: 10px; height: 10px; }}

QPushButton {{
    background: {raised}; border: 1px solid {border}; border-radius: 6px;
    padding: 6px 14px; min-height: 20px;
}}
QPushButton:hover {{ border-color: {text2}; }}
QPushButton:pressed {{ background: {accent_soft}; }}
QPushButton#primary {{ background: {accent}; color: {on_accent}; border: none; font-weight: 600; }}
QPushButton#primary:hover {{ background: {accent_hover}; }}
QToolButton:focus, QPushButton:focus {{ outline: none; border-color: {accent}; }}

QToolButton[segment] {{
    background: {field}; border: 1px solid {border}; border-radius: 0; padding: 4px 6px;
    color: {text2}; min-height: 20px;
}}
QToolButton[segment="first"] {{ border-top-left-radius: 5px; border-bottom-left-radius: 5px; }}
QToolButton[segment="last"] {{ border-top-right-radius: 5px; border-bottom-right-radius: 5px; }}
QToolButton[segment="mid"], QToolButton[segment="last"] {{ border-left: none; }}
QToolButton[segment]:hover {{ color: {text}; }}
QToolButton[segment]:checked {{ background: {accent_soft}; color: {text}; font-weight: 600; }}

QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border: 1px solid {border}; border-radius: 4px; background: {field};
}}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; image: url({check}); }}

QLabel#sectionTitle {{ font-size: 11.5pt; font-weight: 600; padding-top: 4px; }}
QLabel#muted, QLabel#colHead {{ color: {text2}; }}
QLabel#note {{ color: {text2}; font-size: 9.5pt; }}
QFrame#rule {{ background: {border}; max-height: 1px; min-height: 1px; border: none; }}

QFrame#readout {{ background: {panel}; border-bottom: 1px solid {border}; }}
QFrame#bezel {{ background: {accent}; border: none; }}
QLabel#readoutBig {{ font-family: "{readout_font}"; font-size: 30pt; font-weight: 600; }}
QLabel#readoutUnit {{ color: {text2}; font-size: 13pt; padding-bottom: 6px; }}
QLabel#readoutValue {{ font-family: "{readout_font}"; font-size: 17pt; font-weight: 500; }}
QLabel#readoutLabel {{ color: {text2}; font-size: 9.5pt; }}
QLabel#readoutSensor {{ color: {text2}; }}

QDockWidget {{ titlebar-close-icon: none; }}
QDockWidget::title {{
    background: {panel}; padding: 9px 12px; border-bottom: 1px solid {border};
    text-align: left; font-weight: 600;
}}

QStatusBar {{ background: {panel}; border-top: 1px solid {border}; color: {text2}; }}
QStatusBar QLabel {{ color: {text2}; padding: 0 8px; }}
QStatusBar::item {{ border: none; }}

QMenu {{ background: {raised}; border: 1px solid {border}; padding: 4px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {accent_soft}; }}
QToolTip {{ background: {raised}; color: {text}; border: 1px solid {border}; padding: 4px 6px; }}

QTableView, QTreeView, QListView {{
    background: {field}; border: 1px solid {border}; gridline-color: {border};
    selection-background-color: {accent_soft}; selection-color: {text};
}}
QHeaderView::section {{ background: {panel}; color: {text2}; border: none; border-bottom: 1px solid {border}; padding: 3px 6px; }}

QSplitter::handle {{ background: {window}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 3px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {border}; border-radius: 3px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
"""


def apply(app: QtWidgets.QApplication, name: str) -> None:
    """Apply a theme to the whole application (palette, stylesheet, pyqtgraph defaults)."""
    global current, current_name
    current_name = name if name in THEMES else "dark"
    current = THEMES[current_name]
    t = current
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    roles = QtGui.QPalette.ColorRole
    pal.setColor(roles.Window, QtGui.QColor(t["window"]))
    pal.setColor(roles.WindowText, QtGui.QColor(t["text"]))
    pal.setColor(roles.Base, QtGui.QColor(t["field"]))
    pal.setColor(roles.AlternateBase, QtGui.QColor(t["panel"]))
    pal.setColor(roles.Text, QtGui.QColor(t["text"]))
    pal.setColor(roles.Button, QtGui.QColor(t["raised"]))
    pal.setColor(roles.ButtonText, QtGui.QColor(t["text"]))
    pal.setColor(roles.Highlight, QtGui.QColor(t["accent"]))
    pal.setColor(roles.HighlightedText, QtGui.QColor(t["on_accent"]))
    pal.setColor(roles.ToolTipBase, QtGui.QColor(t["raised"]))
    pal.setColor(roles.ToolTipText, QtGui.QColor(t["text"]))
    pal.setColor(roles.PlaceholderText, QtGui.QColor(t["text2"]))
    pal.setColor(QtGui.QPalette.ColorGroup.Disabled, roles.Text, QtGui.QColor(t["text2"]))
    pal.setColor(QtGui.QPalette.ColorGroup.Disabled, roles.ButtonText, QtGui.QColor(t["text2"]))
    app.setPalette(pal)
    app.setFont(ui_font())
    app.setStyleSheet(
        _QSS.format(
            ui_font=UI_FONT,
            readout_font=READOUT_FONT,
            chev_down=_icon_file("chev_down", t["text2"]),
            chev_up=_icon_file("chev_up", t["text2"]),
            check=_icon_file("check", t["on_accent"]),
            **t,
        )
    )
    pg.setConfigOptions(background=t["surface"], foreground=t["text2"], antialias=False)


# ---------------------------------------------------------------- plots and docks


def style_plot(plot_widget: pg.PlotWidget, trace_items: tuple = ()) -> None:
    """Restyle a pyqtgraph PlotWidget (and the given single-series traces) for the current theme."""
    t = current
    plot_widget.setBackground(t["surface"])
    tick_font = ui_font(9.5)
    for item in plot_widget.scene().items():
        if isinstance(item, pg.AxisItem):
            item.setPen(pg.mkPen(t["border"]))
            item.setTextPen(pg.mkPen(t["text2"]))
            item.setTickFont(tick_font)
            item.label.setDefaultTextColor(QtGui.QColor(t["text2"]))
            item.label.setFont(ui_font(10))
            if item.grid is not False:
                item.setGrid(40 if current_name == "dark" else 55)
        elif isinstance(item, pg.LegendItem):
            item.setBrush(pg.mkBrush(t["raised"]))
            item.setPen(pg.mkPen(t["border"]))
            item.setLabelTextColor(t["text"])
    for tr in trace_items:
        tr.setPen(pg.mkPen(t["series1"], width=1))


class ThemedDockLabel(DockLabel):
    """Flat, theme-aware title bar for the plot docks."""

    def __init__(self, text: str, closable: bool = False) -> None:
        super().__init__(text, closable=closable, fontSize="10.5pt")
        self.setFont(ui_font(10.5, QtGui.QFont.Weight.DemiBold))
        self.setFixedHeight(28)
        if self.closeButton is not None:
            self.closeButton.setIcon(icon("close", current["text2"], 14))
            self.closeButton.setStyleSheet("QToolButton { border: none; background: transparent; }")
            self.closeButton.setToolTip("Close plot")

    def updateStyle(self) -> None:
        self.setStyleSheet("DockLabel { background: transparent; border: none; }")
        self.update()

    def paintEvent(self, ev) -> None:  # noqa: N802 - Qt override
        # pyqtgraph's VerticalLabel shrinks the label to the painted text height;
        # paint a fixed-height, left-aligned title instead.
        t = current
        p = QtGui.QPainter(self)
        r = self.rect()
        p.fillRect(r, QtGui.QColor(t["panel"]))
        p.setPen(QtGui.QColor(t["border"]))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.setPen(QtGui.QColor(t["text2"] if self.dim else t["text"]))
        p.setFont(self.font())
        p.drawText(r.adjusted(12, 0, -32, 0), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, self.text())
        p.end()

    def restyle(self) -> None:
        self.updateStyle()
        if self.closeButton is not None:
            self.closeButton.setIcon(icon("close", current["text2"], 14))


class ThemedDock(Dock):
    """pyqtgraph Dock with a flat horizontal title and theme-coloured frame."""

    def __init__(self, name: str, widget=None, closable: bool = True) -> None:
        super().__init__(
            name, widget=widget, autoOrientation=False, label=ThemedDockLabel(name, closable=closable)
        )
        self.setOrientation("horizontal", force=True)
        self.restyle()

    def restyle(self) -> None:
        t = current
        frame = (
            f"Dock > QWidget {{ border: 1px solid {t['border']}; border-top: none;"
            f" border-bottom-left-radius: 6px; border-bottom-right-radius: 6px;"
            f" background: {t['surface']}; }}"
        )
        self.hStyle = self.vStyle = self.nStyle = frame
        self.dragStyle = frame.replace(t["border"], t["accent"])
        self.updateStyle()
        self.label.restyle()  # type: ignore[attr-defined]
