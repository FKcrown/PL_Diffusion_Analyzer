"""Calculate MSD from exported spatial profiles with Origin NLFit."""

from __future__ import annotations

import csv
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np


MODELS = ("GaussAmp", "Gauss")


@dataclass(frozen=True)
class MsdSeries:
    path: Path
    time_ns: np.ndarray
    msd_um2: np.ndarray
    baseline_ns: float


def read_profile_csv(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        try:
            times = np.array(header[1:], dtype=float)
        except ValueError as exc:
            raise ValueError("需要一列空间坐标和数值型时间列，请使用 X/Y 或斜线平均剖面 CSV。") from exc
        if not len(times) or not np.isfinite(times).all() or len(np.unique(times)) != len(times):
            raise ValueError("剖面 CSV 需要有效且互不重复的时间列。")
        data = np.array([[float(cell) if cell.strip() else np.nan for cell in row]
                         for row in reader if row], dtype=float)
    if data.ndim != 2 or data.shape[1] != len(header) or not np.isfinite(data[:, 0]).all():
        raise ValueError("剖面 CSV 的行列或空间坐标无效。")
    order = np.argsort(times)
    return data[:, 0], times[order], data[:, 1:][:, order]


def _origin_width(origin, sheet, model_name: str, x: np.ndarray, y: np.ndarray) -> float:
    valid = np.isfinite(y)
    x, y = x[valid], y[valid]
    if len(np.unique(x)) < 5 or np.ptp(y) <= 0:
        return np.nan

    order = np.argsort(x)
    x, y = x[order], y[order]
    baseline = float(y.min())
    peak = int(y.argmax())
    height = float(y[peak] - baseline)
    above = np.flatnonzero(y >= baseline + height / 2)
    sigma = float(x[above[-1]] - x[above[0]]) / math.sqrt(8 * math.log(2))
    sigma = sigma or float(np.ptp(x)) / 10
    # Gauss is area-parameterized and uses twice the standard deviation as w.
    width_factor = 2 if model_name == "Gauss" else 1
    amplitude = height * sigma * math.sqrt(2 * math.pi) if model_name == "Gauss" else height

    try:
        sheet.clear()
    except Exception:
        pass
    sheet.from_list(0, x.tolist(), axis="X")
    sheet.from_list(1, y.tolist(), axis="Y")
    fit = origin.NLFit(model_name)
    fit.set_data(sheet, 0, 1)
    try:
        for name, value in (("y0", baseline), ("xc", float(x[peak])),
                            ("w", sigma * width_factor), ("A", amplitude)):
            fit.set_param(name, value)
        fit.set_lbound("w", ">", 0)
        fit.set_lbound("A", ">", 0)
        fit.fit()
    finally:
        result = fit.result()

    params = result.get("Parameters", result)
    width = next((value for name, value in params.items() if str(name).casefold() == "w"), None)
    if isinstance(width, dict):
        width = width.get("Value")
    if width is None:
        return np.nan
    width = float(width) / width_factor
    return width if np.isfinite(width) and width > 0 else np.nan


def fit_profiles(
    paths: list[Path],
    model_name: str,
    on_series: Callable[[MsdSeries], None],
    on_error: Callable[[Path, str], None],
    on_progress: Callable[[Path, int, int], None],
    *,
    is_paused: Callable[[], bool] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> None:
    if model_name not in MODELS:
        raise ValueError(f"未知拟合模型：{model_name}")
    try:
        import originpro as origin
    except ImportError as exc:
        raise RuntimeError("无法加载 originpro。请使用含 GUI 依赖的环境，并安装已激活的 Origin。") from exc

    def _wait_if_paused() -> bool:
        while is_paused is not None and is_paused():
            if is_cancelled is not None and is_cancelled():
                return True
            time.sleep(0.08)
        return bool(is_cancelled is not None and is_cancelled())

    try:
        sheet = origin.new_sheet(hidden=True)
        if sheet is None:
            raise RuntimeError("Origin 未能创建拟合工作表。")
        for path in paths:
            if _wait_if_paused():
                break
            try:
                x, times, profiles = read_profile_csv(path)
                widths = np.full(len(times), np.nan)
                on_progress(path, 0, len(times))
                cancelled_mid_file = False
                for index, y in enumerate(profiles.T):
                    if _wait_if_paused():
                        cancelled_mid_file = True
                        break
                    try:
                        widths[index] = _origin_width(origin, sheet, model_name, x, y)
                    except Exception as exc:
                        on_error(path, f"{times[index]:g} ns 拟合失败：{exc}")
                    on_progress(path, index + 1, len(times))
                if cancelled_mid_file:
                    break
                valid = np.flatnonzero(np.isfinite(widths))
                if len(valid) < 2:
                    raise ValueError("至少需要两个时刻成功拟合才能生成 MSD。")
                reference = valid[0]
                on_series(MsdSeries(path, times, widths**2 - widths[reference]**2, float(times[reference])))
            except Exception as exc:
                on_error(path, str(exc))
    finally:
        origin.exit()



@dataclass
class LinearFitInterval:
    """User-defined time interval (ns) for linear MSD regression."""

    name: str
    start_ns: float
    end_ns: float
    enabled: bool = True
    color: str = ""


@dataclass(frozen=True)
class LinearFitResult:
    """Ordinary least squares fit result in raw or transformed axis coordinates."""

    interval_name: str
    start_ns: float
    end_ns: float
    sample_name: str
    slope: float
    intercept: float
    r_squared: float
    valid_points: int
    x_scale: str = "linear"
    y_scale: str = "linear"

    @property
    def is_raw_linear(self) -> bool:
        return self.x_scale == "linear" and self.y_scale == "linear"

    @property
    def is_log_log(self) -> bool:
        return self.x_scale == "log" and self.y_scale == "log"

    @property
    def diffusivity_cm2_s(self) -> float:
        """1D diffusivity D = slope / 2 converted from um^2/ns to cm^2/s (x10); only defined in raw linear space."""
        if not self.is_raw_linear or not math.isfinite(self.slope):
            return math.nan
        return (self.slope * 10.0) / 2.0


ORIGIN_PALETTES: dict[str, tuple[str, tuple[str, ...]]] = {
    "origin_npg": (
        "Origin 期刊高对比 (Nature/NPG)",
        ("#e64b35", "#00a087", "#3c5488", "#f39b7f", "#4dbbd5", "#8491b4", "#dc0000", "#7e6148"),
    ),
    "origin_classic": (
        "Origin 经典 (黑/红/蓝/绿/品红)",
        ("#111827", "#dc2626", "#2563eb", "#15803d", "#c026d3", "#ca8a04", "#0f766e", "#7c2d12"),
    ),
    "origin_okabe": (
        "Origin 色觉无障碍 (Okabe-Ito)",
        ("#0072b2", "#d55e00", "#009e73", "#cc79a7", "#e69f00", "#56b4e9", "#334155", "#b45309"),
    ),
    "origin_warmcool": (
        "Origin 冷暖渐变",
        ("#1d4ed8", "#0284c7", "#0d9488", "#65a30d", "#d97706", "#ea580c", "#dc2626", "#9333ea"),
    ),
    "fluent": (
        "Fluent 主题配色",
        ("#2563eb", "#0d9488", "#ea580c", "#9333ea", "#db2777", "#059669", "#d97706", "#4f46e5"),
    ),
}

ORIGIN_SYMBOL_SETS: dict[str, tuple[str, tuple[tuple[str, bool], ...]]] = {
    "solid": (
        "实心几何 (■ ● ▲ ▼ ◆ ★)",
        (("s", False), ("o", False), ("^", False), ("v", False), ("D", False), ("*", False), ("p", False)),
    ),
    "hollow": (
        "空心几何 (□ ○ △ ▽ ◇ ☆)",
        (("s", True), ("o", True), ("^", True), ("v", True), ("D", True), ("*", True), ("p", True)),
    ),
    "mixed": (
        "实心与空心交替",
        (("s", False), ("o", True), ("^", False), ("D", True), ("v", False), ("p", True)),
    ),
    "cross": (
        "十字与星形 (+ × ∗ ★)",
        (("+", False), ("x", False), ("*", False), ("^", True), ("D", True), ("o", True)),
    ),
    "all_circle": ("全实心圆 (●)", (("o", False),)),
    "all_square": ("全实心方 (■)", (("s", False),)),
    "all_hollow_circle": ("全空心圆 (○)", (("o", True),)),
    "all_triangle": ("全实心三角 (▲)", (("^", False),)),
}

INTERVAL_STYLES: tuple[tuple[str, str, str], ...] = (
    ("#10b981", "-", "实线"),
    ("#3b82f6", "--", "虚线"),
    ("#f59e0b", "-.", "点划线"),
    ("#a855f7", ":", "短点线"),
)


def fit_linear_interval(
    time_ns: np.ndarray,
    msd_um2: np.ndarray,
    start_ns: float,
    end_ns: float,
    *,
    interval_name: str = "",
    sample_name: str = "",
    x_scale: str = "linear",
    y_scale: str = "linear",
    fit_in_axis_space: bool = False,
) -> LinearFitResult:
    """Perform OLS linear regression in raw or current (linear/log) axis coordinates."""

    lo = float(min(start_ns, end_ns))
    hi = float(max(start_ns, end_ns))
    eff_x = x_scale if (fit_in_axis_space and x_scale == "log") else "linear"
    eff_y = y_scale if (fit_in_axis_space and y_scale == "log") else "linear"

    t = np.asarray(time_ns, dtype=float)
    y = np.asarray(msd_um2, dtype=float)
    mask = np.isfinite(t) & np.isfinite(y) & (t >= lo - 1e-9) & (t <= hi + 1e-9)
    if eff_x == "log":
        mask &= t > 0
    if eff_y == "log":
        mask &= y > 0
    tv = np.log10(t[mask]) if eff_x == "log" else t[mask]
    yv = np.log10(y[mask]) if eff_y == "log" else y[mask]
    n = int(tv.size)
    if n < 2:
        return LinearFitResult(interval_name, lo, hi, sample_name, math.nan, math.nan, math.nan, n, eff_x, eff_y)

    mean_t = float(tv.mean())
    mean_y = float(yv.mean())
    dt = tv - mean_t
    dy = yv - mean_y
    sxx = float(np.dot(dt, dt))
    if sxx <= 1e-15:
        return LinearFitResult(interval_name, lo, hi, sample_name, math.nan, math.nan, math.nan, n, eff_x, eff_y)

    slope = float(np.dot(dt, dy) / sxx)
    intercept = mean_y - slope * mean_t
    y_hat = slope * tv + intercept
    ss_res = float(np.sum((yv - y_hat) ** 2))
    ss_tot = float(np.dot(dy, dy))
    r2 = 1.0 if ss_tot <= 1e-15 else max(0.0, 1.0 - ss_res / ss_tot)
    return LinearFitResult(interval_name, lo, hi, sample_name, slope, intercept, r2, n, eff_x, eff_y)


def sample_display_name(path: Path) -> str:
    """Extract clean sample name from an exported profile CSV path."""
    name = path.stem
    for suffix in ("_peak_y_profile", "_peak_x_profile", "_peak_line_profile", "_profile"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def style_for_series(
    index: int,
    palette_key: str = "origin_npg",
    symbol_set_key: str = "solid",
    override: tuple[str, str, bool] | None = None,
) -> tuple[str, str, bool]:
    """Return ``(color_hex, matplotlib_marker, is_hollow)`` for a series."""
    if override is not None:
        return override
    colors = ORIGIN_PALETTES.get(palette_key, ORIGIN_PALETTES["origin_npg"])[1]
    symbols = ORIGIN_SYMBOL_SETS.get(symbol_set_key, ORIGIN_SYMBOL_SETS["solid"])[1]
    marker, hollow = symbols[index % len(symbols)]
    return colors[index % len(colors)], marker, hollow


def render_msd_axes(
    axis,
    series_entries: list[tuple[MsdSeries, int, tuple[str, str, bool] | None]],
    intervals: list[LinearFitInterval],
    *,
    model_name: str = "GaussAmp",
    x_scale: str = "linear",
    y_scale: str = "linear",
    x_min: float | None = None,
    x_max: float | None = None,
    y_min: float | None = None,
    y_max: float | None = None,
    palette_key: str = "origin_npg",
    symbol_set_key: str = "solid",
    symbol_size: float = 5.0,
    point_skip: int = 1,
    title: str | None = None,
    annotate_fits: bool = False,
    fit_in_axis_space: bool = False,
    active_interval_index: int | None = None,
    chart_font: str = "Microsoft YaHei",
    foreground: str = "#202124",
    grid_color: str = "#cbd5e1",
    bg_color: str = "#ffffff",
) -> tuple[int, list[str]]:
    """Render multi-sample MSD scatter & raw-space linear fits onto ``axis``.

    Returns ``(hidden_non_positive_count, per_sample_hidden_notes)``.
    """

    is_log_x = x_scale == "log"
    is_log_y = y_scale == "log"
    skip = max(1, int(point_skip))

    hidden_total = 0
    hidden_notes: list[str] = []

    for series, global_idx, override in series_entries:
        color, marker, hollow = style_for_series(global_idx, palette_key, symbol_set_key, override)
        t = np.asarray(series.time_ns, dtype=float)
        y = np.asarray(series.msd_um2, dtype=float)
        finite = np.isfinite(t) & np.isfinite(y)
        non_pos = np.zeros_like(finite)
        if is_log_x:
            non_pos |= finite & (t <= 0)
        if is_log_y:
            non_pos |= finite & (y <= 0)
        n_hidden = int(non_pos.sum())
        if n_hidden > 0:
            hidden_total += n_hidden
            hidden_notes.append(f"{sample_display_name(series.path)}: {n_hidden} 点")

        vis_mask = finite & (~non_pos)
        tv = t[vis_mask][::skip]
        yv = y[vis_mask][::skip]
        if tv.size:
            is_line_marker = marker in ("+", "x")
            axis.plot(
                tv,
                yv,
                linestyle="none",
                marker=marker,
                markersize=symbol_size,
                color=color,
                markerfacecolor=("none" if hollow else color) if not is_line_marker else color,
                markeredgecolor=color if (hollow or is_line_marker) else bg_color,
                markeredgewidth=1.2 if hollow or is_line_marker else 0.5,
                label=sample_display_name(series.path),
                zorder=3,
            )

    axis.set_xscale("log" if is_log_x else "linear")
    axis.set_yscale("log" if is_log_y else "linear")

    # Apply display viewport bounds (strictly visual, does not alter OLS fits)
    cur_xmin, cur_xmax = axis.get_xlim()
    cur_ymin, cur_ymax = axis.get_ylim()
    lo_x = x_min if (x_min is not None and (not is_log_x or x_min > 0)) else cur_xmin
    hi_x = x_max if (x_max is not None and hi_gt(x_max, lo_x)) else cur_xmax
    if hi_x > lo_x:
        axis.set_xlim(lo_x, hi_x)
    lo_y = y_min if (y_min is not None and (not is_log_y or y_min > 0)) else cur_ymin
    hi_y = y_max if (y_max is not None and hi_gt(y_max, lo_y)) else cur_ymax
    if hi_y > lo_y:
        axis.set_ylim(lo_y, hi_y)

    # Interval bands & linear fit curves (raw-space or current axis-space)
    annot_lines: list[str] = []
    for idx, intv in enumerate(intervals):
        if not intv.enabled:
            continue
        default_band_color, ls, _ = INTERVAL_STYLES[idx % len(INTERVAL_STYLES)]
        band_color = intv.color.strip() if intv.color and intv.color.strip() else default_band_color
        lo = min(intv.start_ns, intv.end_ns)
        hi = max(intv.start_ns, intv.end_ns)
        if is_log_x and hi <= 0:
            continue
        draw_lo = max(1e-4, lo) if is_log_x else lo
        is_active = active_interval_index is not None and idx == active_interval_index
        band_alpha = 0.18 if is_active else 0.10
        edge_lw = 2.1 if is_active else 1.0
        edge_alpha = 0.95 if is_active else 0.65
        base_z = 2.2 if is_active else 1.0
        axis.axvspan(draw_lo, hi, color=band_color, alpha=band_alpha, zorder=base_z)
        axis.axvline(draw_lo, color=band_color, linewidth=edge_lw, alpha=edge_alpha, zorder=base_z + 0.5)
        axis.axvline(hi, color=band_color, linewidth=edge_lw, alpha=edge_alpha, zorder=base_z + 0.5)

        for series, global_idx, override in series_entries:
            color, _, _ = style_for_series(global_idx, palette_key, symbol_set_key, override)
            fit = fit_linear_interval(
                series.time_ns,
                series.msd_um2,
                lo,
                hi,
                interval_name=intv.name,
                sample_name=sample_display_name(series.path),
                x_scale=x_scale,
                y_scale=y_scale,
                fit_in_axis_space=fit_in_axis_space,
            )
            if not math.isfinite(fit.slope) or hi <= draw_lo:
                continue
            if is_log_x:
                tx = np.geomspace(draw_lo, hi, 80)
            elif is_log_y:
                tx = np.linspace(draw_lo, hi, 80)
            else:
                tx = np.array([draw_lo, hi], dtype=float)
            x_eval = np.log10(tx) if fit.x_scale == "log" else tx
            y_eval = fit.slope * x_eval + fit.intercept
            yh = np.power(10.0, y_eval) if fit.y_scale == "log" else y_eval
            if is_log_y:
                pos = np.isfinite(yh) & (yh > 0)
                tx, yh = tx[pos], yh[pos]
            if tx.size >= 2:
                axis.plot(tx, yh, color=color, linestyle=ls, linewidth=2.2 if is_active else 1.9, zorder=4.5 if is_active else 4.0)
            if annotate_fits:
                sym = "α" if fit.is_log_log else "k"
                annot_lines.append(
                    f"R{idx + 1} {fit.sample_name}: {sym}={fit.slope:.4f}, R²={fit.r_squared:.3f}"
                )

    if annotate_fits and annot_lines:
        axis.text(
            0.02,
            0.96,
            "\n".join(annot_lines[:14]),
            transform=axis.transAxes,
            va="top",
            ha="left",
            fontsize=8.5,
            fontfamily=chart_font,
            color=foreground,
            bbox={"boxstyle": "round,pad=0.35", "facecolor": bg_color, "edgecolor": grid_color, "alpha": 0.9},
            zorder=6,
        )

    axis.set_xlabel(f"时间 Time (ns){' [对数]' if is_log_x else ''}", fontfamily=chart_font, color=foreground)
    axis.set_ylabel(f"MSD (µm²){' [对数]' if is_log_y else ''} · {model_name}", fontfamily=chart_font, color=foreground)
    if title:
        axis.set_title(title, fontfamily=chart_font, color=foreground, fontweight="bold")
    axis.tick_params(colors=foreground)
    for spine in axis.spines.values():
        spine.set_color(foreground)
    axis.grid(True, which="major", color=grid_color, alpha=0.45, linestyle="-", linewidth=0.7)
    if series_entries:
        legend = axis.legend(frameon=True, fontsize=8.5, loc="best")
        if legend is not None:
            legend.get_frame().set_facecolor(bg_color)
            legend.get_frame().set_edgecolor(grid_color)
            for text in legend.get_texts():
                text.set_color(foreground)
                text.set_fontfamily(chart_font)

    return hidden_total, hidden_notes


def hi_gt(a: float | None, b: float) -> bool:
    return a is not None and math.isfinite(a) and a > b
