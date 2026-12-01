"""Fluent Design semantic theme system for PL Diffusion Analyzer v2.0.

Defaults to Windows system theme (Theme.AUTO) with crisp, independent palettes
for both Light Studio and Dark Lab modes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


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


PALETTES: dict[str, ThemePalette] = {
    "light": ThemePalette(
        mode="light",
        mica_bg="#f3f5f9",
        topbar_bg="#ffffff",
        card_bg="#ffffff",
        subtle_bg="#f7f9fc",
        seg_bg="#eef1f6",
        card_border="rgba(15, 23, 42, 0.09)",
        strong_border="rgba(15, 23, 42, 0.20)",
        text="#1f2328",
        text_secondary="#475467",
        caption="#667085",
        accent_ink="#0a7b52",
        accent_soft="rgba(37, 230, 159, 0.16)",
        canvas_bg="#ffffff",
        canvas_fg="#1f2328",
        canvas_grid="#dde3ec",
        warn_bg="#fff8eb",
        warn_border="#f59e0b",
        warn_text="#92400e",
        log_bg="#f8fafc",
        track_color=TRACK_CYAN_HEX,
    ),
    "dark": ThemePalette(
        mode="dark",
        mica_bg="#14171a",
        topbar_bg="#1b1f24",
        card_bg="#1e2227",
        subtle_bg="#171a1e",
        seg_bg="#121518",
        card_border="rgba(255, 255, 255, 0.08)",
        strong_border="rgba(255, 255, 255, 0.20)",
        text="#f3f5f7",
        text_secondary="#cfd5dd",
        caption="#949da9",
        accent_ink="#3ee09b",
        accent_soft="rgba(37, 230, 159, 0.18)",
        canvas_bg="#181b1f",
        canvas_fg="#e5e9f0",
        canvas_grid="#343a42",
        warn_bg="rgba(245, 158, 11, 0.14)",
        warn_border="rgba(245, 158, 11, 0.48)",
        warn_text="#fcd34d",
        log_bg="#16191d",
        track_color=TRACK_CYAN_DARK_HEX,
    ),
}


def normalize_theme(theme: Any) -> str:
    value = getattr(theme, "value", theme)
    return "dark" if str(value).strip().lower() == "dark" else "light"


def current_palette(theme: Any) -> ThemePalette:
    return PALETTES[normalize_theme(theme)]


def root_qss(pal: ThemePalette) -> str:
    return f"""
    QWidget#micaRoot {{
        background-color: {pal.mica_bg};
        color: {pal.text};
        font-family: "Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI", sans-serif;
    }}
    QFrame#topHeaderBar {{
        background-color: {pal.topbar_bg};
        border-bottom: 1px solid {pal.card_border};
    }}
    QFrame#workflowNavPill {{
        background-color: {pal.seg_bg};
        border: 1px solid {pal.card_border};
        border-radius: 9px;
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
    """


def card_qss(pal: ThemePalette, *, highlight_border: str | None = None) -> str:
    border = highlight_border or pal.card_border
    return (
        "SimpleCardWidget {"
        f"background-color: {pal.card_bg};"
        f"border: 1px solid {border};"
        "border-radius: 9px;"
        "}"
    )


def segment_button_qss(pal: ThemePalette) -> str:
    return f"""
    TogglePushButton {{
        min-height: 28px;
        padding: 3px 10px;
        background-color: transparent;
        color: {pal.text_secondary};
        border: 1px solid transparent;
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
    """


def primary_accent_qss() -> str:
    return f"""
    PrimaryPushButton {{
        color: {ACCENT_TEXT_HEX};
        font-weight: 600;
    }}
    PrimaryPushButton:pressed {{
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
