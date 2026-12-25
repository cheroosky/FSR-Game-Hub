"""The hub's own look: black, thin borders, no decoration."""

from collections import deque
import re

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLabel, QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget

INK, MUTED, LINE, PAPER, RED = "#f2f2f2", "#a4a4a4", "#303030", "#0b0b0b", "#ff5a4f"

_STYLE = f"""
* {{ font-size: 10pt; color: {INK}; font-family: Inter, "Noto Sans", sans-serif; }}
QMainWindow, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget, QDialog, QMessageBox {{ background: {PAPER}; }}
QWidget#side {{ background: {PAPER}; border-right: 1px solid {LINE}; }}
QLabel {{ background: transparent; }}
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel[warn="true"] {{ color: #ff8a80; }}
QLabel#brand {{ font-size: 15pt; font-weight: 600; }}
QLabel#h1 {{ font-size: 19pt; font-weight: 600; }}
QLabel#h2 {{ font-size: 12pt; font-weight: 600; }}
QPushButton, QComboBox, QLineEdit {{ background: {PAPER}; border: 1px solid #444; padding: 9px 14px; }}
QPushButton:hover, QComboBox:hover {{ border-color: {INK}; }}
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QListWidget:focus {{ border-color: #fff; outline: none; }}
QPushButton:disabled, QComboBox:disabled {{ color: #666; border-color: #262626; }}
QPushButton[main="true"] {{ background: {INK}; color: #000; border-color: {INK}; font-weight: 600; }}
QPushButton[main="true"]:disabled {{ background: #333; color: #888; }}
QPushButton[nav="true"] {{ border: none; border-left: 2px solid transparent; text-align: left; padding: 11px 18px; color: {MUTED}; }}
QPushButton[nav="true"]:hover, QPushButton[nav="true"]:focus {{ color: {INK}; border-left-color: #555; }}
QPushButton[nav="true"]:checked {{ color: {INK}; border-left-color: {RED}; }}
QPushButton[preset="true"] {{ text-align: left; padding: 14px 16px; }}
QPushButton[preset="true"]:checked {{ border: 2px solid {INK}; padding: 13px 15px; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: #111; border: 1px solid #444; selection-background-color: #333; outline: none; }}
QFrame#row {{ border: none; border-bottom: 1px solid {LINE}; }}
QFrame#box {{ border: 1px solid {LINE}; }}
QFrame#notice {{ border: 1px solid #555; border-left: 3px solid {RED}; }}
QListWidget {{ background: {PAPER}; border: 1px solid transparent; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {PAPER}; width: 10px; }}
QScrollBar::handle:vertical {{ background: #3a3a3a; min-height: 40px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QSlider::groove:horizontal {{ height: 2px; background: #555; }}
QSlider::handle:horizontal {{ background: {INK}; width: 14px; height: 14px; margin: -6px 0; }}
QSlider:disabled {{ color: #555; }}
QSlider::handle:horizontal:disabled {{ background: #444; }}
QToolTip {{ background: #111; border: 1px solid #444; padding: 6px; }}
"""


def style(size: int) -> str:
    """The look, with every text size scaled from the chosen one (10 is normal)."""
    return re.sub(r"(\d+)pt", lambda m: f"{int(m[1]) * size / 10:.1f}pt", _STYLE)


def label(text="", name="", muted=False, wrap=True) -> QLabel:
    w = QLabel(text)
    w.setObjectName(name)
    w.setProperty("muted", muted)
    w.setWordWrap(wrap)
    w.setTextFormat(Qt.TextFormat.PlainText)
    return w


class Switch(QCheckBox):
    """An on/off switch. It is still a checkbox for the keyboard and screen readers."""

    def sizeHint(self):
        return QSize(46, 26)

    minimumSizeHint = sizeHint

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on, live = self.isChecked(), self.isEnabled()
        box = QRectF(1, 1, 44, 24)
        p.setPen(QPen(QColor("#fff" if self.hasFocus() else INK if on and live else "#555" if live else "#2a2a2a"), 2 if self.hasFocus() else 1))
        p.setBrush(QColor(INK if on and live else PAPER))
        p.drawRoundedRect(box, 12, 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#000" if on and live else "#888" if live else "#2a2a2a"))
        p.drawEllipse(QPointF(33 if on else 13, 13), 8, 8)


class Row(QFrame):
    """One setting: its name, what it does, and its control. When locked, it says why."""

    def __init__(self, title: str, text: str, control: QWidget) -> None:
        super().__init__()
        self.setObjectName("row")
        self.text, self.control = text, control
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 14, 4, 14)
        words = QVBoxLayout()
        words.setSpacing(3)
        self.title, self.note = label(title, "h2"), label(text, muted=True)
        words.addWidget(self.title)
        words.addWidget(self.note)
        box.addLayout(words, 1)
        box.addSpacing(20)
        box.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        control.setAccessibleName(title)
        control.setAccessibleDescription(text)

    def lock(self, why: str) -> None:
        self.control.setEnabled(not why)
        self.note.setText(why or self.text)
        self.title.setStyleSheet("color: #777;" if why else "")


class Covers(QStyledItemDelegate):
    """A game in the library: its cover, name, and one short line of state."""
    SIZE = QSize(172, 306)

    def sizeHint(self, *_):
        return self.SIZE

    def paint(self, p, option, index):
        game, art, state = index.data(Qt.ItemDataRole.UserRole)
        r = option.rect.adjusted(8, 8, -8, -8)
        cover = QRect(r.x(), r.y(), r.width(), 234)
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if art and not art.isNull():
            p.drawPixmap(cover, art)
        else:
            p.fillRect(cover, QColor("#161616"))
            p.setPen(QColor(MUTED))
            p.drawText(cover.adjusted(12, 12, -12, -12), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, game.name)
        chosen = option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected)
        p.setPen(QPen(QColor(INK if chosen else LINE), 2 if chosen else 1))
        p.drawRect(cover)
        fm = QFontMetrics(option.font)
        p.setPen(QColor(INK))
        p.drawText(QRect(r.x(), cover.bottom() + 6, r.width(), 22), Qt.AlignmentFlag.AlignVCenter, fm.elidedText(game.name, Qt.TextElideMode.ElideRight, r.width()))
        p.setPen(QColor(MUTED))
        p.drawText(QRect(r.x(), cover.bottom() + 27, r.width(), 20), Qt.AlignmentFlag.AlignVCenter, fm.elidedText(state, Qt.TextElideMode.ElideRight, r.width()))
        p.restore()


class Hero(QWidget):
    """The wide picture at the top of a game's page."""

    def __init__(self) -> None:
        super().__init__()
        self.art, self.name = QPixmap(), ""
        self.setFixedHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def show_game(self, art: QPixmap, name: str) -> None:
        self.art, self.name = art, name
        self.setAccessibleName(name)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#161616"))
        if not self.art.isNull():
            wide = self.art.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(0, 0, wide, (wide.width() - self.width()) // 2, (wide.height() - self.height()) // 3, self.width(), self.height())
        shade = QLinearGradient(0, 40, 0, self.height())
        shade.setColorAt(0, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 225))
        p.fillRect(self.rect(), shade)
        font = self.font()
        font.setPixelSize(30)
        font.setWeight(font.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(INK))
        p.drawText(self.rect().adjusted(20, 0, -20, -16), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, self.name)


class Graph(QFrame):
    """One live reading and its last two minutes."""

    def __init__(self, title: str, unit: str, top: float) -> None:
        super().__init__()
        self.setObjectName("box")
        self.unit, self.top, self.points, self.extra = unit, top, deque(maxlen=120), ""
        self.setMinimumHeight(140)
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(0)
        self.title, self.name = label(title, muted=True), title
        box.addWidget(self.title)
        self.value = label("", "h1", wrap=False)
        self.value.setAccessibleName(title)
        box.addWidget(self.value)
        box.addStretch()

    def add(self, value, digits=0, extra="", also="") -> None:
        if value is None:
            self.value.setText("Not available")
            return
        self.points.append(value)
        self.value.setText(f"{value:.{digits}f}{extra} {self.unit}")
        self.title.setText(self.name + also)
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if len(self.points) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(1, self.height() - 60, self.width() - 2, 52)
        top = max(self.top, max(self.points))
        step = area.width() / (self.points.maxlen - 1)
        left = area.right() - step * (len(self.points) - 1)
        p.setPen(QPen(QColor("#8a8a8a"), 1.5))
        p.drawPolyline(QPolygonF([QPointF(left + i * step, area.bottom() - v / top * area.height()) for i, v in enumerate(self.points)]))
