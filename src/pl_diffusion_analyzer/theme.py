"""Authentic WinUI 3 / Fluent Design 2 semantic theme system for PL Diffusion Analyzer v2.0.

Preserves qfluentwidgets native WinUI 3 button geometry (icons, padding, 5px radius,
checked TogglePushButton accent highlight) while supporting dynamic accent presets,
minimalist WinUI 3 scrollbars, and high-contrast transparent Matplotlib axes.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any, Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from qfluentwidgets import InfoBar, InfoBarPosition, isDarkTheme


ACCENT_HEX = "#25e69f"
ACCENT_TEXT_HEX = "#111827"
OBLIQUE_CORAL_HEX = "#ff5945"
TRACK_CYAN_HEX = "#0284c7"
TRACK_CYAN_DARK_HEX = "#38bdf8"

ACCENT_PRESETS: tuple[tuple[str, str], ...] = (
    ("翡翠绿（默认）", "#25e69f"),
    ("海湾青", "#009faa"),
    ("天际蓝", "#0078d4"),
    ("琥珀金", "#f59e0b"),
    ("珊瑚红", "#ff5945"),
    ("极光紫", "#8b5cf6"),
)

_CURRENT_ACCENT = ACCENT_HEX


def get_accent_hex() -> str:
    return _CURRENT_ACCENT


def set_accent_hex(color_hex: str) -> None:
    global _CURRENT_ACCENT, ACCENT_HEX
    if QColor(color_hex).isValid():
        _CURRENT_ACCENT = QColor(color_hex).name()
        ACCENT_HEX = _CURRENT_ACCENT


@dataclass(frozen=True)
class ThemePalette:
    mode: str
    mica_bg: str
    topbar_bg: str
    card_bg: str
    solid_card_bg: str
    subtle_bg: str
    seg_bg: str
    card_border: str
    strong_border: str
    text: str
    text_secondary: str
    caption: str
    accent_ink: str
    accent_soft: str
    canvas_bg: str
    canvas_fg: str
    canvas_spine: str
    canvas_grid: str
    warn_bg: str
    warn_border: str
    warn_text: str
    log_bg: str
    track_color: str
    scroll_thumb: str
    scroll_thumb_hover: str


def _make_palette(mode: str) -> ThemePalette:
    c = QColor(_CURRENT_ACCENT)
    r, g, b = c.red(), c.green(), c.blue()
    accent_soft = f"rgba({r}, {g}, {b}, 0.18)"
    if mode == "dark":
        return ThemePalette(
            mode="dark",
            mica_bg="#202020",
            topbar_bg="rgba(32, 32, 32, 0.65)",
            card_bg="rgba(255, 255, 255, 0.048)",
            solid_card_bg="#252930",
            subtle_bg="rgba(255, 255, 255, 0.032)",
            seg_bg="rgba(255, 255, 255, 0.05)",
            card_border="rgba(255, 255, 255, 0.08)",
            strong_border="rgba(255, 255, 255, 0.18)",
            text="#f3f5f7",
            text_secondary="#cfd5dd",
            caption="#9aa3af",
            accent_ink=_CURRENT_ACCENT,
            accent_soft=accent_soft,
            canvas_bg="#272b30",
            canvas_fg="#e8edf5",
            canvas_spine="#8f9bad",
            canvas_grid="#4f5868",
            warn_bg="rgba(245, 158, 11, 0.14)",
            warn_border="rgba(245, 158, 11, 0.45)",
            warn_text="#fcd34d",
            log_bg="#181b20",
            track_color=TRACK_CYAN_DARK_HEX,
            scroll_thumb="rgba(255, 255, 255, 0.22)",
            scroll_thumb_hover="rgba(255, 255, 255, 0.38)",
        )
    return ThemePalette(
        mode="light",
        mica_bg="#f3f4f6",
        topbar_bg="rgba(255, 255, 255, 0.72)",
        card_bg="rgba(255, 255, 255, 0.84)",
        solid_card_bg="#ffffff",
        subtle_bg="rgba(243, 246, 250, 0.86)",
        seg_bg="rgba(15, 23, 42, 0.055)",
        card_border="rgba(15, 23, 42, 0.085)",
        strong_border="rgba(15, 23, 42, 0.20)",
        text="#1f2328",
        text_secondary="#475467",
        caption="#667085",
        accent_ink=c.darker(140).name(),
        accent_soft=accent_soft,
        canvas_bg="#fbfcfe",
        canvas_fg="#1f2328",
        canvas_spine="#475467",
        canvas_grid="#cfd8e3",
        warn_bg="#fff8eb",
        warn_border="#f59e0b",
        warn_text="#92400e",
        log_bg="#f8fafc",
        track_color=TRACK_CYAN_HEX,
        scroll_thumb="rgba(15, 23, 42, 0.22)",
        scroll_thumb_hover="rgba(15, 23, 42, 0.38)",
    )


def normalize_theme(theme: Any = None) -> str:
    """Resolve effective theme ('dark' or 'light'), properly honoring Theme.AUTO via isDarkTheme()."""
    if theme is not None:
        raw = str(getattr(theme, "value", theme)).strip().lower()
        if raw == "dark":
            return "dark"
        if raw == "light":
            return "light"
    return "dark" if isDarkTheme() else "light"


def current_palette(theme: Any = None) -> ThemePalette:
    return _make_palette(normalize_theme(theme))


def root_qss(pal: ThemePalette) -> str:
    """Global WinUI 3 container and minimalist scrollbar styling.

    Intentionally does NOT override PushButton / PrimaryPushButton / TogglePushButton
    padding or radius so qfluentwidgets renders native WinUI 3 button chrome and icons.
    """
    return f"""
    QSplitter, QSplitter::handle {{
        background-color: transparent;
    }}
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
        background-color: transparent;
        border: none;
    }}
    QWidget#transparentHost {{
        background-color: transparent;
    }}
    QFrame#subPanel {{
        background-color: {pal.subtle_bg};
        border: 1px solid {pal.card_border};
        border-radius: 7px;
    }}
    QFrame#logDrawerBar {{
        background-color: {pal.card_bg};
        border: 1px solid {pal.card_border};
        border-radius: 8px;
    }}
    QLabel {{
        color: {pal.text};
        background-color: transparent;
    }}
    CaptionLabel {{
        color: {pal.caption};
        background-color: transparent;
    }}
    BodyLabel {{
        color: {pal.text};
        background-color: transparent;
    }}
    StrongBodyLabel {{
        color: {pal.text};
        background-color: transparent;
    }}
    TitleLabel, SubtitleLabel {{
        color: {pal.text};
        background-color: transparent;
    }}
    /* Minimalist WinUI 3 Scrollbars (Vertical & Horizontal) */
    QScrollBar:vertical {{
        background: transparent;
        width: 7px;
        margin: 2px 1px 2px 1px;
    }}
    QScrollBar::handle:vertical {{
        background: {pal.scroll_thumb};
        min-height: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {pal.scroll_thumb_hover};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
        height: 0px;
        border: none;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 7px;
        margin: 1px 2px 1px 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {pal.scroll_thumb};
        min-width: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {pal.scroll_thumb_hover};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: transparent;
        width: 0px;
        border: none;
    }}
    """


def card_qss(pal: ThemePalette, *, highlight_border: str | None = None) -> str:
    border = highlight_border or pal.card_border
    return (
        "SimpleCardWidget {"
        f"background-color: {pal.card_bg};"
        f"border: 1px solid {border};"
        "border-radius: 8px;"
        "}"
    )


def segment_button_qss(pal: ThemePalette) -> str:
    return ""


def apply_toggle_accent(buttons: Iterable[Any], pal: ThemePalette | None = None) -> None:
    """No-op: preserve qfluentwidgets native 7.7 KB WinUI 3 button stylesheet intact."""
    for btn in buttons:
        btn.update()


def show_toast(
    parent: Any,
    title: str,
    content: str,
    *,
    level: str = "info",
    duration: int = 3500,
) -> None:
    """Show a non-blocking WinUI 3 InfoBar toast at the top-right of the main window."""
    plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    if plat in ("offscreen", "minimal") or os.environ.get("PL_DIFFUSION_PACKAGE_SMOKE") == "1":
        return
    host = parent.window() if parent is not None and hasattr(parent, "window") else parent
    fn_map = {
        "success": InfoBar.success,
        "warning": InfoBar.warning,
        "error": InfoBar.error,
    }
    fn = fn_map.get(level, InfoBar.info)
    fn(
        title=title,
        content=content,
        orient=Qt.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP_RIGHT,
        duration=duration,
        parent=host,
    )


def primary_accent_qss() -> str:
    return ""


def pill_badge_qss(pal: ThemePalette, *, kind: str = "accent") -> str:
    if kind == "accent":
        return (
            f"background-color: {pal.accent_soft}; color: {pal.accent_ink};"
            "padding: 1px 7px; border-radius: 9px; font-weight: 700; font-size: 11px;"
        )
    if kind == "info":
        return (
            "background-color: rgba(56, 189, 248, 0.16); color: #0284c7;"
            "padding: 1px 7px; border-radius: 9px; font-weight: 700; font-size: 11px;"
        )
    return (
        f"background-color: {pal.seg_bg}; color: {pal.caption};"
        "padding: 1px 7px; border-radius: 9px; font-weight: 600; font-size: 11px;"
    )
