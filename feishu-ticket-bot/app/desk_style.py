"""Local vector icons and two palettes for the observation desk."""
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon, QPainter, QPixmap
from PyQt5.QtSvg import QSvgRenderer


PATHS = {
    "desk": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "task": "M8 5H5v16h14V5h-3 M9 3h6v4H9z M8 14l3 3 5-6",
    "reply": "M5 4h14q2 0 2 2v10q0 2-2 2h-9l-6 4v-4H3V6q0-2 2-2z M8 9h8 M8 13h5",
    "alert": "M12 3L2 21h20z M12 10v4 M12 17v.2",
    "book": "M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14",
    "folder": "M2 19V5h7l2 3h10v3 M2 19l3-8h17l-3 8z",
    "play": "M6 4l13 8-13 8z",
    "copy": "M9 9h11v12H9z M15 5V3H4v12h1",
    "moon": "M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12z",
    "refresh": "M20 10a8 8 0 1 0-1 7 M20 4v6h-6",
    "shield": "M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8 11l3 3 5-5",
}


def icon(name, color="#4778FF", tile=None):
    bg = f'<rect width="32" height="32" rx="8" fill="{tile}"/>' if tile else ""
    transform = "translate(4 4)" if tile else "scale(1.333)"
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">{bg}
        <path transform="{transform}" stroke="{color}" stroke-width="1.9" fill="none"
        stroke-linejoin="round" stroke-linecap="round" d="{PATHS[name]}"/></svg>"""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def stylesheet(dark):
    if dark:
        bg, panel, line, ink, muted, tint, blue = (
            "#151a23", "#202732", "#353f50", "#edf2ff", "#aebbd0", "#253b60", "#91b7ff")
    else:
        bg, panel, line, ink, muted, tint, blue = (
            "#f4f6fa", "#ffffff", "#e4e8f0", "#192639", "#627189", "#eaf1ff", "#245bdb")
    return f"""
    QWidget {{font: 14px "Microsoft YaHei UI"; color: {ink};}}
    #desk {{background: {bg};}}
    #rail, #panel {{background: {panel}; border: 1px solid {line}; border-radius: 12px;}}
    #rail {{border-radius: 0; border-width: 0 1px 0 0;}}
    #brand, #section {{font-size: 16px; font-weight: bold;}}
    #title, #count {{font-size: 23px; font-weight: bold;}}
    #minor, QCheckBox {{font-size: 13px; color: {muted};}}
    #tag, #message {{color: {blue}; background: {tint}; border-radius: 7px; padding: 5px 9px;}}
    #message {{padding: 14px; color: {ink};}}
    QPushButton, QLineEdit {{border: 1px solid {line}; background: {panel};
        padding: 7px 11px; border-radius: 7px;}}
    QPushButton#nav {{text-align: left; border: none; padding: 11px 12px;}}
    QPushButton:hover, QPushButton:checked {{color: {blue}; background: {tint};}}
    QPushButton:focus, QLineEdit:focus {{border: 1px solid {blue};}}
    QPushButton#primary {{background: #3068f5; color: white; border-color: #3068f5;}}
    QPushButton#primary:hover {{background: #2156d6;}}
    QPushButton:disabled, QPushButton#primary:disabled {{color: {muted}; background: {bg}; border-color: {line};}}
    QTableWidget, QScrollArea {{background: {panel}; border: none; outline: none;}}
    QHeaderView::section {{color: {muted}; font-size: 12px; background: {bg}; border: none; padding: 7px 0;}}
    QTableWidget::item {{border-bottom: 1px solid {line}; padding-left: 4px;}}
    QTableWidget::item:hover, QTableWidget::item:selected {{color: {blue}; background: {tint};}}
    QScrollBar:vertical {{background: {panel}; width: 8px;}}
    QScrollBar::handle:vertical {{background: {line}; border-radius: 4px; min-height: 20px;}}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height: 0;}}
    """
