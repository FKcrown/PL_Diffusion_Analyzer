"""Theme-aware interactive spotlight guided tour overlay for PL Diffusion Analyzer v2.0."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QKeyEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, PrimaryPushButton, PushButton, StrongBodyLabel, qconfig

from .theme import current_palette, get_accent_hex, pill_badge_qss


@dataclass(frozen=True)
class TourStep:
    """One step in the cross-page spotlight guided tour."""

    tab_index: int
    target_getter: Callable[[], QWidget | list[QWidget] | None]
    title: str
    description: str


class SpotlightTourOverlay(QWidget):
    """Full-window dark cutout spotlight with a floating Fluent popover card."""

    SETTINGS_ORG = "OptoCode"
    SETTINGS_APP = "PLDiffusionAnalyzer"
    SETTINGS_KEY = "tour/completed_v2"

    def __init__(
        self,
        parent: QWidget,
        steps: list[TourStep],
        switch_tab: Callable[[int], None],
    ) -> None:
        super().__init__(parent)
        self._steps = steps
        self._switch_tab = switch_tab
        self._index = 0
        self._hole_rects: list[QRect] = []
        self._hole_rect = QRect()

        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setFocusPolicy(Qt.StrongFocus)
        self.hide()

        self._popover = QFrame(self)
        self._popover.setObjectName("tourPopover")
        self._popover.setFixedWidth(368)

        pop_layout = QVBoxLayout(self._popover)
        pop_layout.setContentsMargins(16, 14, 16, 14)
        pop_layout.setSpacing(9)

        top_row = QHBoxLayout()
        self._badge = CaptionLabel("步骤 1 / 6")
        self._skip_btn = PushButton("跳过引导")
        self._skip_btn.clicked.connect(self.finish)
        top_row.addWidget(self._badge)
        top_row.addStretch(1)
        top_row.addWidget(self._skip_btn)
        pop_layout.addLayout(top_row)

        self._title = StrongBodyLabel("")
        self._title.setWordWrap(True)
        pop_layout.addWidget(self._title)

        self._desc = BodyLabel("")
        self._desc.setWordWrap(True)
        pop_layout.addWidget(self._desc)

        nav_row = QHBoxLayout()
        nav_row.addStretch(1)
        self._prev_btn = PushButton("上一步")
        self._next_btn = PrimaryPushButton("下一步")
        self._prev_btn.clicked.connect(self.prev_step)
        self._next_btn.clicked.connect(self.next_step)
        nav_row.addWidget(self._prev_btn)
        nav_row.addWidget(self._next_btn)
        pop_layout.addLayout(nav_row)

        parent.installEventFilter(self)
        self.refresh_theme()

    @classmethod
    def should_auto_show(cls) -> bool:
        settings = QSettings(cls.SETTINGS_ORG, cls.SETTINGS_APP)
        return not bool(settings.value(cls.SETTINGS_KEY, False, type=bool))

    @classmethod
    def mark_completed(cls) -> None:
        settings = QSettings(cls.SETTINGS_ORG, cls.SETTINGS_APP)
        settings.setValue(cls.SETTINGS_KEY, True)

    def refresh_theme(self) -> None:
        pal = current_palette(qconfig.theme)
        accent = get_accent_hex()
        self._popover.setStyleSheet(
            "QFrame#tourPopover {"
            f"background-color: {pal.solid_card_bg};"
            f"border: 2px solid {accent};"
            "border-radius: 10px;"
            "}"
        )
        self._badge.setStyleSheet(pill_badge_qss(pal, kind="accent"))
        self._title.setStyleSheet(f"color: {pal.text}; font-size: 14px; font-weight: 700; background: transparent;")
        self._desc.setStyleSheet(f"color: {pal.text_secondary}; font-size: 12.5px; background: transparent;")

    def start(self, index: int = 0) -> None:
        if not self._steps:
            return
        self.refresh_theme()
        self._index = max(0, min(index, len(self._steps) - 1))
        self._sync_geometry()
        self.show()
        self.raise_()
        self.setFocus()
        self._apply_step()

    def finish(self) -> None:
        self.mark_completed()
        self.hide()

    def next_step(self) -> None:
        if self._index + 1 < len(self._steps):
            self._index += 1
            self._apply_step()
        else:
            self.finish()

    def prev_step(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._apply_step()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.finish()
            return
        if event.key() in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter):
            self.next_step()
            return
        if event.key() == Qt.Key_Left:
            self.prev_step()
            return
        super().keyPressEvent(event)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.parent() and event.type() == QEvent.Resize and self.isVisible():
            self._sync_geometry()
            self._position_current_step()
        return super().eventFilter(watched, event)

    def _sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def _apply_step(self) -> None:
        step = self._steps[self._index]
        self._switch_tab(step.tab_index)
        self._badge.setText(f"引导步骤 {self._index + 1} / {len(self._steps)}")
        self._title.setText(step.title)
        self._desc.setText(step.description)
        self._prev_btn.setEnabled(self._index > 0)
        self._next_btn.setText("完成引导" if self._index == len(self._steps) - 1 else "下一步")
        self._popover.adjustSize()
        QTimer.singleShot(240, lambda: self._position_current_step(move_cursor=True))

    def _position_current_step(self, *, move_cursor: bool = False) -> None:
        if not self.isVisible() or not self._steps:
            return
        self._sync_geometry()
        step = self._steps[self._index]
        raw_target = step.target_getter()
        targets: list[QWidget] = (
            [w for w in raw_target if w is not None and w.isVisible()]
            if isinstance(raw_target, (list, tuple))
            else ([raw_target] if raw_target is not None and raw_target.isVisible() else [])
        )
        bounds = self.rect().adjusted(6, 6, -6, -6)
        parent_win = self.parentWidget()
        rects: list[QRect] = []
        if targets and parent_win is not None:
            for w in targets:
                top_left = w.mapTo(parent_win, QPoint(0, 0))
                r = QRect(top_left, w.size()).adjusted(-4, -4, 4, 4).intersected(bounds)
                if r.width() > 8 and r.height() > 8:
                    rects.append(r)
        if not rects:
            rects = [QRect(self.width() // 2 - 140, 80, 280, 80)]
        self._hole_rects = rects
        union = QRect(rects[0])
        for r in rects[1:]:
            union = union.united(r)
        self._hole_rect = union

        pop_w = self._popover.width()
        pop_h = self._popover.sizeHint().height()
        self._popover.resize(pop_w, pop_h)

        # Smart popover placement: prefer non-overlapping corner/side
        if len(rects) > 1 or (union.width() > self.width() * 0.72 and union.height() > self.height() * 0.65):
            candidates = [
                QPoint(self.width() - pop_w - 28, self.height() - pop_h - 28),
                QPoint((self.width() - pop_w) // 2, self.height() - pop_h - 28),
                QPoint(28, self.height() - pop_h - 28),
                QPoint(self.width() - pop_w - 28, 28),
            ]
            best_pt = candidates[0]
            best_overlap = 1 << 30
            for pt in candidates:
                pr = QRect(pt, self._popover.size())
                ov = sum(pr.intersected(r).width() * pr.intersected(r).height() for r in rects if pr.intersects(r))
                if ov < best_overlap:
                    best_overlap = ov
                    best_pt = pt
            x, y = best_pt.x(), best_pt.y()
        else:
            x = self._hole_rect.right() + 16
            y = self._hole_rect.top()
            if x + pop_w > self.width() - 16:
                x = self._hole_rect.left() - pop_w - 16
            if x < 16:
                x = max(16, min(self.width() - pop_w - 16, self._hole_rect.left()))
                y = self._hole_rect.bottom() + 16
                if y + pop_h > self.height() - 16:
                    y = max(16, self._hole_rect.top() - pop_h - 16)
            y = max(16, min(self.height() - pop_h - 16, y))
        self._popover.move(x, y)
        self.update()
        if move_cursor:
            plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
            if plat not in ("offscreen", "minimal") and os.environ.get("PL_DIFFUSION_PACKAGE_SMOKE") != "1":
                QCursor.setPos(self._next_btn.mapToGlobal(self._next_btn.rect().center()))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        outer = QPainterPath()
        outer.addRect(QRectF(self.rect()))
        rects = self._hole_rects if self._hole_rects else ([self._hole_rect] if not self._hole_rect.isNull() else [])
        if rects:
            holes = QPainterPath()
            for r in rects:
                holes.addRoundedRect(QRectF(r), 10, 10)
            masked = outer.subtracted(holes)
            painter.fillPath(masked, QColor(10, 15, 24, 162))
            accent = QColor(get_accent_hex())
            glow = QColor(accent)
            glow.setAlpha(60)
            for r in rects:
                painter.setPen(QPen(glow, 6.0))
                painter.drawRoundedRect(QRectF(r), 10, 10)
                painter.setPen(QPen(accent, 2.2))
                painter.drawRoundedRect(QRectF(r), 10, 10)
        else:
            painter.fillPath(outer, QColor(10, 15, 24, 162))
        painter.end()
