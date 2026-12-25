"""The hub's look: dark cards, a red accent, ring gauges, and tiles for presets."""

from collections import deque
import re

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

INK, MUTED, LINE, PAPER, CARD, HEAD, RED = "#f2f2f2", "#a6a6a6", "#1a1a1a", "#1f1f1f", "#282828", "#313131", "#e0142f"

_STYLE = f"""
* {{ font-size: 10pt; color: {INK}; font-family: Inter, "Noto Sans", sans-serif; }}
QMainWindow, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget#page, QDialog, QMessageBox {{ background: {PAPER}; }}
QWidget#top {{ background: #2b2b2b; }}
QWidget#sub {{ background: {PAPER}; border-bottom: 1px solid #333; }}
QLabel {{ background: transparent; }}
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel#logo {{ background: {RED}; color: #fff; font-size: 15pt; font-weight: 800; }}
QLabel#h1 {{ font-size: 17pt; font-weight: 600; }}
QLabel#h2 {{ font-weight: 600; }}
QLabel#small {{ font-size: 9pt; color: {MUTED}; }}
QPushButton, QComboBox, QLineEdit {{ background: {CARD}; border: 1px solid #4a4a4a; border-radius: 3px; padding: 7px 14px; }}
QPushButton:hover, QComboBox:hover {{ border-color: #8a8a8a; }}
QPushButton:focus, QComboBox:focus, QLineEdit:focus {{ border-color: #fff; outline: none; }}
QPushButton:disabled, QComboBox:disabled {{ color: #6e6e6e; border-color: #353535; }}
QPushButton[main="true"], QPushButton[pick="true"]:checked {{ background: {RED}; border-color: {RED}; color: #fff; font-weight: 600; }}
QPushButton[main="true"]:focus, QPushButton[pick="true"]:checked:focus {{ border-color: #fff; }}
QPushButton[main="true"]:disabled {{ background: #4a2026; border-color: #4a2026; color: #a98a8e; }}
QPushButton[tab="true"] {{ background: transparent; border: none; border-bottom: 3px solid transparent; border-radius: 0; padding: 13px 16px 10px; color: {MUTED}; }}
QPushButton[tab="true"]:hover, QPushButton[tab="true"]:focus {{ color: #fff; border-bottom-color: #666; }}
QPushButton[tab="true"]:checked {{ color: #fff; border-bottom-color: {RED}; }}
QPushButton[sub="true"] {{ padding: 9px 14px 7px; }}
QPushButton[icon="true"] {{ background: transparent; border: 1px solid transparent; padding: 6px 12px; font-size: 13pt; }}
QPushButton[icon="true"]:hover, QPushButton[icon="true"]:focus {{ border-color: #777; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: {CARD}; border: 1px solid #555; selection-background-color: {RED}; outline: none; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 3px; }}
QFrame#cell {{ background: {HEAD}; border-top-left-radius: 3px; border-bottom-left-radius: 3px; }}
QFrame#head {{ background: {HEAD}; border-top-left-radius: 3px; border-top-right-radius: 3px; }}
QFrame#notice {{ background: {CARD}; border: 1px solid #4a4a4a; border-left: 3px solid {RED}; }}
QListWidget {{ background: {PAPER}; border: none; outline: none; }}
QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: {PAPER}; width: 10px; }}
QScrollBar::handle:vertical {{ background: #4a4a4a; min-height: 40px; border-radius: 4px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QSlider::groove:horizontal {{ height: 4px; background: #555; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {RED}; border-radius: 2px; }}
QSlider::sub-page:horizontal:disabled {{ background: #444; }}
QSlider::handle:horizontal {{ background: {INK}; width: 12px; height: 18px; margin: -7px 0; border-radius: 2px; }}
QSlider::handle:horizontal:focus {{ border: 2px solid {RED}; }}
QSlider::handle:horizontal:disabled {{ background: #555; }}
QToolTip {{ background: #111; border: 1px solid #555; padding: 6px; }}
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
        return QSize(42, 24)

    minimumSizeHint = sizeHint

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on, live = self.isChecked(), self.isEnabled()
        p.setPen(QPen(QColor("#fff"), 1.5) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.setBrush(QColor((RED if on else "#5a5a5a") if live else "#383838"))
        p.drawRoundedRect(QRectF(3, 5, 36, 14), 7, 7)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#fff" if live else "#606060"))
        p.drawEllipse(QPointF(30 if on else 12, 12), 8, 8)


class Row(QFrame):
    """One setting: name and explanation on the left, its state and control on the right. When locked, it says why."""

    def __init__(self, title: str, text: str, control: QWidget) -> None:
        super().__init__()
        self.setObjectName("card")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.text, self.control = text, control
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        cell = QFrame()
        cell.setObjectName("cell")
        words = QVBoxLayout(cell)
        words.setContentsMargins(14, 10, 14, 10)
        words.setSpacing(2)
        self.title, self.note = label(title, "h2"), label(text, "small")
        words.addWidget(self.title)
        words.addWidget(self.note)
        words.addStretch()
        box.addWidget(cell, 3)
        right = QHBoxLayout()
        right.setContentsMargins(14, 8, 14, 8)
        self.state = label("", muted=True, wrap=False)
        if isinstance(control, Switch):
            right.addWidget(self.state, 1)
            right.addWidget(control)
            control.toggled.connect(self.show_state)
            self.show_state()
        elif isinstance(control, QComboBox):
            right.addWidget(control, 1)
        else:
            right.addWidget(control, 1)
        box.addLayout(right, 2)
        control.setAccessibleName(title)
        control.setAccessibleDescription(text)

    def show_state(self, *_) -> None:
        self.state.setText("Not available" if not self.control.isEnabled() else "Enabled" if self.control.isChecked() else "Disabled")

    def lock(self, why: str) -> None:
        self.control.setEnabled(not why)
        self.note.setText(why or self.text)
        self.title.setStyleSheet("color: #8c8c8c;" if why else "")
        if isinstance(self.control, Switch):
            self.show_state()


class Tile(QPushButton):
    """A preset: an icon and its name. The chosen one turns red."""

    def __init__(self, name: str, icon: str) -> None:
        super().__init__()
        self.name, self.icon_name = name, icon
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setMinimumSize(110, 104)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        p.fillRect(self.rect(), QColor(RED if on else HEAD if self.underMouse() else CARD))
        p.setPen(QPen(QColor("#fff" if self.hasFocus() else LINE), 2 if self.hasFocus() else 1))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))
        color = QColor("#fff" if on else MUTED)
        p.setPen(color)
        p.drawText(self.rect().adjusted(4, 0, -4, -12), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter, self.name)
        p.translate(self.width() / 2 - 16, self.height() / 2 - 30)
        p.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        path = QPainterPath()
        if self.icon_name == "bolt":
            path.addPolygon(QPolygonF([QPointF(x, y) for x, y in ((19, 1), (6, 18), (15, 18), (12, 31), (26, 13), (17, 13), (19, 1))]))
            p.fillPath(path, color)
        elif self.icon_name == "picture":
            path.addRect(2, 5, 28, 22)
            path.addPolygon(QPolygonF([QPointF(x, y) for x, y in ((3, 25), (11, 14), (17, 21), (21, 17), (29, 25))]))
            path.addEllipse(QPointF(22, 11), 2, 2)
        elif self.icon_name == "leaf":
            path.moveTo(5, 27)
            path.cubicTo(2, 8, 14, 3, 29, 4)
            path.cubicTo(30, 20, 20, 28, 9, 23)
            path.moveTo(5, 28)
            path.lineTo(20, 13)
        elif self.icon_name == "check":
            path.addEllipse(QRectF(3, 3, 26, 26))
            path.addPolygon(QPolygonF([QPointF(10, 17), QPointF(14, 21), QPointF(22, 12)]))
        else:
            for y, x in ((7, 21), (16, 10), (25, 24)):
                path.moveTo(3, y)
                path.lineTo(29, y)
                path.addEllipse(QPointF(x, y), 2.5, 2.5)
        p.drawPath(path)


class Covers(QStyledItemDelegate):
    """A game in the library: its cover, name, time played, and what is on."""

    def __init__(self, parent, size=QSize(172, 316)) -> None:
        super().__init__(parent)
        self.size = size

    def sizeHint(self, *_):
        return self.size

    def paint(self, p, option, index):
        game, art, state, time = index.data(Qt.ItemDataRole.UserRole)
        r = option.rect.adjusted(6, 6, -6, -6)
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        chosen = option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus | QStyle.StateFlag.State_Selected)
        p.fillRect(r, QColor(HEAD if chosen else CARD))
        cover = QRect(r.x(), r.y(), r.width(), r.height() - 66)
        if art and not art.isNull():
            fit = art.scaled(cover.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(cover.topLeft(), fit, QRect(0, (fit.height() - cover.height()) // 2, cover.width(), cover.height()))
        else:
            p.setPen(QColor(MUTED))
            p.drawText(cover.adjusted(12, 12, -12, -12), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, game.name)
        if chosen:
            p.fillRect(QRect(r.x(), r.bottom() - 2, r.width(), 3), QColor(RED))
        fm = QFontMetrics(option.font)
        for y, h, text, color in ((4, 20, game.name, INK), (24, 18, state, INK if state.startswith("FSR 4 on") else MUTED), (42, 18, time, MUTED)):
            p.setPen(QColor(color))
            p.drawText(QRect(r.x() + 8, cover.bottom() + y, r.width() - 16, h), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(text, Qt.TextElideMode.ElideRight, r.width() - 16))
        p.restore()


class Hero(QWidget):
    """The wide picture at the top of a game's page."""

    def __init__(self) -> None:
        super().__init__()
        self.art, self.name = QPixmap(), ""
        self.setFixedHeight(170)

    def show_game(self, art: QPixmap, name: str) -> None:
        self.art, self.name = art, name
        self.setAccessibleName(name)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(CARD))
        if not self.art.isNull():
            wide = self.art.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(0, 0, wide, (wide.width() - self.width()) // 2, (wide.height() - self.height()) // 3, self.width(), self.height())
        shade = QLinearGradient(0, 30, 0, self.height())
        shade.setColorAt(0, QColor(0, 0, 0, 0))
        shade.setColorAt(1, QColor(0, 0, 0, 225))
        p.fillRect(self.rect(), shade)
        font = self.font()
        font.setPointSizeF(font.pointSizeF() * 2.1)
        font.setWeight(font.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(INK))
        p.drawText(self.rect().adjusted(18, 0, -18, -14), Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, self.name)


class Gauge(QWidget):
    """A small ring that fills up, next to its value."""

    def __init__(self, title: str, unit: str, top: float, digits=0) -> None:
        super().__init__()
        self.title, self.unit, self.top, self.digits, self.value = title, unit, top, digits, None
        self.setMinimumSize(140, 66)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set(self, value, top=None) -> None:
        self.value, self.top = value, top or self.top
        self.setAccessibleName(f"{self.title}: {self.words()}")
        self.update()

    def words(self) -> str:
        return "Not available" if self.value is None else f"{self.value:.{self.digits}f} {self.unit}"

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm = p.fontMetrics()
        p.setPen(QColor(MUTED))
        p.drawText(QRect(14, 6, self.width() - 18, fm.height()), Qt.AlignmentFlag.AlignVCenter, fm.elidedText(self.title, Qt.TextElideMode.ElideRight, self.width() - 18))
        y = 6 + fm.height() + 4
        ring = QRectF(16, y + 2, 24, 24)
        p.setPen(QPen(QColor("#4a4a4a"), 3))
        p.drawArc(ring, -45 * 16, 270 * 16)
        if self.value is not None:
            part = min(1, max(0, self.value / self.top))
            p.setPen(QPen(QColor("#ffb300" if part < .6 else "#ff6d00" if part < .85 else RED), 3))
            p.drawArc(ring, 225 * 16, -int(270 * part * 16))
        font = self.font()
        if self.value is not None:
            font.setPointSizeF(font.pointSizeF() * 1.45)
        p.setFont(font)
        p.setPen(QColor(INK))
        p.drawText(QRect(50, y, self.width() - 52, 30), Qt.AlignmentFlag.AlignVCenter, self.words())


class Card(QFrame):
    """A titled card. The head can hold a control on its right."""

    def __init__(self, title: str, side: QWidget | None = None) -> None:
        super().__init__()
        self.setObjectName("card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 10)
        self.box.setSpacing(4)
        head = QFrame()
        head.setObjectName("head")
        line = QHBoxLayout(head)
        line.setContentsMargins(14, 9, 10, 9)
        self.title = label(title, "h2")
        line.addWidget(self.title, 1)
        if side:
            line.addWidget(side)
        self.box.addWidget(head)

    def add(self, widget: QWidget, margin=14) -> QWidget:
        line = QHBoxLayout()
        line.setContentsMargins(margin, 4, margin, 2)
        line.addWidget(widget)
        self.box.addLayout(line)
        return widget

    def gauges(self, *gauges: Gauge, columns=2) -> None:
        grid = QGridLayout()
        grid.setSpacing(0)
        for i, g in enumerate(gauges):
            grid.addWidget(g, i // columns, i % columns)
        self.box.addLayout(grid)


class Slide(QWidget):
    """A named slider with its value, as in the tuning cards."""
    moved = Signal()

    def __init__(self, title: str, words) -> None:
        super().__init__()
        self.words = words
        box = QGridLayout(self)
        box.setContentsMargins(0, 2, 0, 2)
        self.title, self.value = label(title), label("", wrap=False)
        self.bar = QSlider(Qt.Orientation.Horizontal)
        self.bar.setAccessibleName(title)
        self.bar.setMinimumHeight(24)
        self.bar.wheelEvent = lambda e: e.ignore()      # scrolling the page must never change tuning
        self.bar.valueChanged.connect(self.show_value)
        self.bar.valueChanged.connect(lambda _: self.moved.emit())
        box.addWidget(self.title, 0, 0)
        box.addWidget(self.value, 0, 1, Qt.AlignmentFlag.AlignRight)
        box.addWidget(self.bar, 1, 0, 1, 2)

    def setup(self, low, high, now) -> None:
        self.bar.setRange(int(low), int(high))
        self.bar.setValue(round(now))
        self.show_value()

    def show_value(self, *_) -> None:
        self.value.setText(self.words(self.bar.value()))


class Graph(QFrame):
    """One live reading and its last two minutes."""

    def __init__(self, title: str, unit: str, top: float) -> None:
        super().__init__()
        self.setObjectName("card")
        self.unit, self.top, self.points = unit, top, deque(maxlen=120)
        self.setMinimumHeight(132)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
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
        area = QRectF(1, self.height() - 54, self.width() - 2, 46)
        top = max(self.top, max(self.points))
        step = area.width() / (self.points.maxlen - 1)
        left = area.right() - step * (len(self.points) - 1)
        line = [QPointF(left + i * step, area.bottom() - v / top * area.height()) for i, v in enumerate(self.points)]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(224, 20, 47, 45))
        p.drawPolygon(QPolygonF([QPointF(left, area.bottom()), *line, area.bottomRight()]))
        p.setPen(QPen(QColor(RED), 1.8))
        p.drawPolyline(QPolygonF(line))


class Choice(QComboBox):
    """A list to pick from. Scrolling the page over it never changes it."""

    def wheelEvent(self, e):
        e.ignore()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(INK if self.isEnabled() else "#6e6e6e"), 1.6))
        x, y = self.width() - 18, self.height() / 2
        p.drawPolyline(QPolygonF([QPointF(x - 4, y - 2), QPointF(x, y + 2), QPointF(x + 4, y - 2)]))
