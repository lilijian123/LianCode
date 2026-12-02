from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


THEMES = {
    "light": {
        "panel": "#f5f6fa", "surface": "#ffffff", "elevated": "#ffffff", "rail": "#eef0f6",
        "ink": "#202333", "muted": "#606679", "line": "#dfe3ec", "hover": "#edf0f7",
        "selected": "#e7e9fb", "accent": "#5247bc", "accent_hover": "#413798", "on_accent": "#ffffff",
        "approval": "#fff4df", "approval_line": "#edce94",
    },
    "dark": {
        "panel": "#1c1e2a", "surface": "#161824", "elevated": "#202333", "rail": "#232636",
        "ink": "#edeef7", "muted": "#a7acc1", "line": "#353a50", "hover": "#292d41",
        "selected": "#343757", "accent": "#b1a8ff", "accent_hover": "#cbc5ff", "on_accent": "#211e3b",
        "approval": "#352a1c", "approval_line": "#6c5031",
    },
}


def stylesheet(theme):
    c = THEMES[theme]
    return f"""
        QWidget {{ color: {c['ink']}; }}
        QMainWindow, QDialog, QMessageBox {{ background: {c['surface']}; }}
        QMenuBar, QMenu {{ background: {c['panel']}; padding: 3px; }}
        QMenuBar::item, QMenu::item {{ padding: 5px 13px; border-radius: 4px; }}
        QMenuBar::item:selected, QMenu::item:selected {{ background: {c['selected']}; }}
        QMenu::item:disabled {{ color: {c['muted']}; }}
        QMenu::separator {{ height: 1px; background: {c['line']}; margin: 3px 9px; }}
        QWidget#rail {{ background: {c['rail']}; border-right: 1px solid {c['line']}; }}
        QWidget#sidebar {{ background: {c['panel']}; }}
        QWidget#workspace {{ background: {c['surface']}; }}
        QWidget#composer {{ background: {c['elevated']}; border: 1px solid {c['line']}; border-radius: 13px; }}
        QWidget#approval {{ background: {c['approval']}; border: 1px solid {c['approval_line']}; border-radius: 9px; }}
        QLabel#brand {{ color: {c['accent']}; font-size: 25px; font-weight: 700; }}
        QLabel#taskTitle {{ font-size: 21px; font-weight: 650; }}
        QLabel#welcomeTitle {{ font-size: 29px; font-weight: 650; padding-bottom: 8px; }}
        QLabel#sectionTitle {{ color: {c['muted']}; font-size: 12px; font-weight: 700; }}
        QLabel[pathLabel="true"], QLabel[muted="true"] {{ color: {c['muted']}; }}
        QPushButton, QToolButton, QComboBox {{
            background: {c['elevated']}; border: 1px solid {c['line']};
            border-radius: 7px; padding: 5px 9px; min-height: 20px;
        }}
        QPushButton:hover, QToolButton:hover, QComboBox:hover {{ background: {c['hover']}; }}
        QPushButton:focus, QToolButton:focus, QComboBox:focus, QLineEdit:focus {{ border-color: {c['accent']}; }}
        QPushButton#providerCard {{ text-align: left; padding: 9px 15px; border-radius: 10px; }}
        QPushButton:disabled, QToolButton:disabled, QComboBox:disabled {{ color: {c['muted']}; }}
        QToolButton#railButton {{ border: 1px solid transparent; background: transparent; padding: 3px; }}
        QToolButton#railButton:hover, QToolButton#railButton:checked {{ background: {c['selected']}; }}
        QToolButton#railButton:focus {{ border-color: {c['accent']}; }}
        QPushButton[quiet="true"] {{ background: transparent; border-color: transparent; }}
        QPushButton[quiet="true"]:hover {{ background: {c['hover']}; }}
        QPushButton#newConversation {{ text-align: left; padding: 7px 9px; font-weight: 600; }}
        QPushButton#sendButton:enabled {{ background: {c['accent']}; color: {c['on_accent']}; border-color: {c['accent']}; font-weight: bold; padding: 5px 14px; }}
        QPushButton#sendButton:hover {{ background: {c['accent_hover']}; }}
        QPlainTextEdit, QLineEdit, QListWidget, QComboBox QAbstractItemView {{
            background: {c['elevated']}; border: 1px solid {c['line']}; border-radius: 7px;
            selection-background-color: {c['selected']}; selection-color: {c['ink']};
        }}
        QListWidget[navigation="true"] {{ background: transparent; border: 0; outline: none; }}
        QListWidget::item {{ padding: 6px 7px; margin: 1px 0; border-radius: 6px; }}
        QListWidget::item:hover {{ background: {c['hover']}; }}
        QListWidget::item:selected {{ background: {c['selected']}; color: {c['ink']}; }}
        QTreeWidget#projectTree {{ background: transparent; border: 0; outline: 0;
            selection-background-color: {c['selected']}; selection-color: {c['ink']}; }}
        QTreeWidget#projectTree::item {{ min-height: 28px; padding: 3px 4px; border-radius: 7px; }}
        QTreeWidget#projectTree::item:hover {{ background: {c['hover']}; }}
        QTreeWidget#projectTree::item:selected {{ background: {c['selected']}; color: {c['ink']}; }}
        QPlainTextEdit#chat, QPlainTextEdit#prompt, QPlainTextEdit#approvalText {{ background: transparent; border: 0; }}
        QPlainTextEdit#chat, QPlainTextEdit#prompt {{ font-size: 14px; }}
        QTabWidget::pane {{ border: 0; }}
        QTabBar::tab {{ padding: 8px 14px; color: {c['muted']}; border-bottom: 2px solid transparent; }}
        QTabBar::tab:selected {{ color: {c['accent']}; border-bottom-color: {c['accent']}; font-weight: bold; }}
        QTabBar::tab:hover {{ background: {c['hover']}; }}
        QSplitter::handle {{ background: {c['line']}; }}
        QScrollBar:vertical {{ width: 10px; background: transparent; }}
        QScrollBar::handle:vertical {{ min-height: 25px; background: {c['line']}; border-radius: 4px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
    """


def icon(name, color):
    """Draw a small set of purpose-built, scalable line icons."""
    pixmap = QPixmap(36, 36)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

    def path(*points):
        for first, second in zip(points, points[1:]):
            painter.drawLine(QPointF(*first), QPointF(*second))

    lines = {
        "workspace": [((2, 7), (9, 2), (16, 7), (16, 16), (2, 16), (2, 7)), ((7, 16), (7, 11), (11, 11), (11, 16))],
        "folder": [((2, 5), (2, 15), (16, 15), (16, 6), (9, 6), (7, 4), (2, 4), (2, 5))],
        "add": [((9, 4), (9, 14)), ((4, 9), (14, 9))],
        "memory": [((4, 2), (13, 2), (13, 16), (4, 16), (4, 2)), ((7, 6), (10, 6)), ((7, 9), (10, 9)), ((7, 12), (10, 12))],
        "tools": [((2, 5), (6, 9), (2, 13)), ((9, 13), (16, 13))],
        "automation": [((3, 3), (6, 3), (6, 6), (3, 6), (3, 3)),
                       ((12, 3), (15, 3), (15, 6), (12, 6), (12, 3)),
                       ((7, 12), (11, 12), (11, 16), (7, 16), (7, 12)),
                       ((4.5, 6), (4.5, 9), (13.5, 9), (13.5, 6)), ((9, 9), (9, 12))],
        "extensions": [((9, 2), (16, 6), (16, 12), (9, 16), (2, 12), (2, 6), (9, 2)), ((2, 6), (9, 10), (16, 6)), ((9, 10), (9, 16))],
        "theme": [((9, 1), (9, 3)), ((9, 15), (9, 17)), ((1, 9), (3, 9)), ((15, 9), (17, 9)), ((3, 3), (4.5, 4.5)), ((13.5, 13.5), (15, 15)), ((3, 15), (4.5, 13.5)), ((13.5, 4.5), (15, 3))],
        "send": [((9, 15), (9, 3)), ((4, 8), (9, 3), (14, 8))],
        "stop": [((4, 4), (14, 4), (14, 14), (4, 14), (4, 4))],
        "chat": [((2, 3), (16, 3), (16, 13), (8, 13), (4, 16), (4, 13), (2, 13), (2, 3))],
    }
    for line in lines[name]:
        path(*line)
    if name == "theme":
        painter.drawEllipse(QPointF(9, 9), 4, 4)
    painter.end()
    return QIcon(pixmap)
