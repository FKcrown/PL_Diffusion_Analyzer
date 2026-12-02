"""Authentic WinUI 3 / Fluent Design 2 semantic theme system for PL Diffusion Analyzer v2.0.

Uses qfluentwidgets.isDarkTheme() so Theme.AUTO always resolves to the exact
active Windows theme, provides minimalist WinUI 3 scrollbars, and exposes
explicit segmented-button highlight helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from qfluentwidgets import isDarkTheme


ACCENT_HEX = "#25e69f"
ACCENT_HOVER_LIGHT = "#1bd490"
ACCENT_HOVER_DARK = "#3df0ae"
ACCENT_TEXT_HEX = "#111827"
OBLIQUE_CORAL_HEX = "#ff5945"
TRACK_CYAN_HEX = "#0284c7"
TRACK_CYAN_DARK_HEX = "#38bdf8"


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
    canvas_grid: str
    warn_bg: str
    warn_border: str
    warn_text: str
    log_bg: str
    track_color: str
    scroll_thumb: str
    scroll_thumb_hover: str


PALETTES: dict[str, ThemePalette] = {
    "light": ThemePalette(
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
        accent_ink="#0a7b52",
        accent_soft="rgba(37, 230, 159, 0.18)",
        canvas_bg="#ffffff",
        canvas_fg="#1f2328",
        canvas_grid="#d5dde8",
        warn_bg="#fff8eb",
        warn_border="#f59e0b",
        warn_text="#92400e",
        log_bg="#f8fafc",
        track_color=TRACK_CYAN_HEX,
        scroll_thumb="rgba(15, 23, 42, 0.22)",
        scroll_thumb_hover="rgba(15, 23, 42, 0.38)",
    ),
    "dark": ThemePalette(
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
        accent_ink="#3ee09b",
        accent_soft="rgba(37, 230, 159, 0.18)",
        canvas_bg="#1c1f24",
        canvas_fg="#e5e9f0",
        canvas_grid="#353c47",
        warn_bg="rgba(245, 158, 11, 0.14)",
        warn_border="rgba(245, 158, 11, 0.45)",
        warn_text="#fcd34d",
        log_bg="#181b20",
        track_color=TRACK_CYAN_DARK_HEX,
        scroll_thumb="rgba(255, 255, 255, 0.22)",
        scroll_thumb_hover="rgba(255, 255, 255, 0.38)",
    ),
}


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
    return PALETTES[normalize_theme(theme)]


def root_qss(pal: ThemePalette) -> str:
    hover_accent = ACCENT_HOVER_DARK if pal.mode == "dark" else ACCENT_HOVER_LIGHT
    btn_bg = "rgba(255, 255, 255, 0.06)" if pal.mode == "dark" else "rgba(255, 255, 255, 0.88)"
    btn_hover = "rgba(255, 255, 255, 0.11)" if pal.mode == "dark" else "rgba(241, 245, 249, 0.96)"
    btn_pressed = "rgba(255, 255, 255, 0.04)" if pal.mode == "dark" else "rgba(226, 232, 240, 0.96)"
    btn_border = "rgba(255, 255, 255, 0.11)" if pal.mode == "dark" else "rgba(15, 23, 42, 0.12)"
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
    TitleLabel {{
        color: {pal.text};
        background-color: transparent;
    }}
    PushButton {{
        background-color: {btn_bg};
        color: {pal.text};
        border: 1px solid {btn_border};
        border-radius: 6px;
        padding: 4px 10px;
    }}
    PushButton:hover {{
        background-color: {btn_hover};
    }}
    PushButton:pressed {{
        background-color: {btn_pressed};
    }}
    PushButton:disabled {{
        color: {pal.caption};
        background-color: {pal.subtle_bg};
    }}
    PrimaryPushButton {{
        background-color: {ACCENT_HEX};
        color: {ACCENT_TEXT_HEX};
        border: 1px solid {ACCENT_HEX};
        border-radius: 6px;
        padding: 4px 12px;
        font-weight: 600;
    }}
    PrimaryPushButton:hover {{
        background-color: {hover_accent};
        border: 1px solid {hover_accent};
        color: {ACCENT_TEXT_HEX};
    }}
    PrimaryPushButton:pressed {{
        background-color: {ACCENT_HOVER_LIGHT};
        color: {ACCENT_TEXT_HEX};
    }}
    PrimaryPushButton:disabled {{
        background-color: {pal.seg_bg};
        color: {pal.caption};
        border: 1px solid {pal.card_border};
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
    hover_accent = ACCENT_HOVER_DARK if pal.mode == "dark" else ACCENT_HOVER_LIGHT
    return f"""
    TogglePushButton {{
        min-height: 28px;
        padding: 3px 10px;
        background-color: {pal.seg_bg};
        color: {pal.text_secondary};
        border: 1px solid {pal.card_border};
        border-radius: 6px;
        font-weight: 600;
    }}
    TogglePushButton:hover {{
        color: {pal.text};
        background-color: {pal.subtle_bg};
    }}
    TogglePushButton:checked {{
        background-color: {ACCENT_HEX};
        color: {ACCENT_TEXT_HEX};
        border: 1px solid {ACCENT_HEX};
    }}
    TogglePushButton:checked:hover {{
        background-color: {hover_accent};
        color: {ACCENT_TEXT_HEX};
        border: 1px solid {hover_accent};
    }}
    """


def apply_toggle_accent(buttons: Iterable[Any], pal: ThemePalette | None = None) -> None:
    """Explicitly style checked vs unchecked TogglePushButtons so accent highlight is never lost."""
    p = pal or current_palette()
    hover_accent = ACCENT_HOVER_DARK if p.mode == "dark" else ACCENT_HOVER_LIGHT
    checked_css = (
        f"TogglePushButton {{ min-height: 28px; padding: 3px 10px; border-radius: 6px; font-weight: 700; "
        f"background-color: {ACCENT_HEX}; color: {ACCENT_TEXT_HEX}; border: 1px solid {ACCENT_HEX}; }}"
        f"TogglePushButton:hover {{ background-color: {hover_accent}; color: {ACCENT_TEXT_HEX}; }}"
    )
    unchecked_css = (
        f"TogglePushButton {{ min-height: 28px; padding: 3px 10px; border-radius: 6px; font-weight: 600; "
        f"background-color: {p.seg_bg}; color: {p.text_secondary}; border: 1px solid {p.card_border}; }}"
        f"TogglePushButton:hover {{ color: {p.text}; background-color: {p.subtle_bg}; }}"
    )
    for btn in buttons:
        btn.setStyleSheet(checked_css if btn.isChecked() else unchecked_css)


def primary_accent_qss() -> str:
    return f"""
    PrimaryPushButton {{
        background-color: {ACCENT_HEX};
        color: {ACCENT_TEXT_HEX};
        border: 1px solid {ACCENT_HEX};
        border-radius: 6px;
        font-weight: 600;
    }}
    PrimaryPushButton:hover {{
        background-color: {ACCENT_HOVER_LIGHT};
        color: {ACCENT_TEXT_HEX};
    }}
    PrimaryPushButton:pressed {{
        background-color: {ACCENT_HOVER_LIGHT};
        color: {ACCENT_TEXT_HEX};
    }}
    """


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
