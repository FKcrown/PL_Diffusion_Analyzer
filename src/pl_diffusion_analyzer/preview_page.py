"""Page 1: Chart-centered PL Preview, Oblique Peak Tracking & Batch CSV Export."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
import math
import os
from pathlib import Path
from typing import Any

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure
from mpl_toolkits.axes_grid1 import make_axes_locatable
from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QFont, QIcon, QIntValidator, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    IndeterminateProgressBar,
    LineEdit,
    MessageBoxBase,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    Slider,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TextEdit,
    TogglePushButton,
    ToolButton,
    ToolTipFilter,
    ToolTipPosition,
    qconfig,
)

from .batch import BatchConfig, BatchItemStatus, BatchResult, BatchService, PreviewFrame, _spatial_bin_image
from .data_source import load_pl_cube, scan_supported_files
from .line_profile import LineProfile
from .reader import find_peak_time_window, find_peak_time_window_from_cube
from .sdt_export import SdtOptions, convert_sdt
from .theme import (
    OBLIQUE_CORAL_HEX,
    apply_toggle_accent,
    card_qss,
    current_palette,
    get_accent_hex,
    install_safe_column_resize,
    pill_badge_qss,
    show_toast,
)

EMERALD_CMAP = LinearSegmentedColormap.from_list("emerald_pl", ["#000000", "#004d24", "#16c987", "#9effd6"])


def _estimate_gaussian_envelope(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, float] | None:
    """Fast moment/FWHM Gaussian envelope estimate for live 1D profile overlay."""
    finite = np.isfinite(x) & np.isfinite(y)
    if finite.sum() < 5:
        return None
    xv, yv = x[finite], y[finite]
    baseline = float(np.percentile(yv, 10))
    amp = float(np.max(yv) - baseline)
    if amp <= 1e-6:
        return None
    peak_i = int(np.argmax(yv))
    xc = float(xv[peak_i])
    above = np.flatnonzero(yv >= baseline + amp * 0.5)
    if above.size >= 2:
        fwhm = float(abs(xv[above[-1]] - xv[above[0]]))
        sigma = fwhm / 2.354820045
    else:
        sigma = float(np.ptp(xv)) / 12.0
    if sigma <= 1e-6:
        return None
    env = baseline + amp * np.exp(-((x - xc) ** 2) / (2.0 * sigma * sigma))
    return env, sigma


class BatchWorker(QObject):
    progress = Signal(object)
    log = Signal(str)
    finished = Signal()

    def __init__(self, files: list[Path], config: BatchConfig) -> None:
        super().__init__()
        self.files = files
        self.config = config
        self._cancel = False

    @Slot()
    def run(self) -> None:
        BatchService(self.config).process_files(
            self.files,
            on_progress=self.progress.emit,
            on_log=self.log.emit,
            should_cancel=lambda: self._cancel,
        )
        self.finished.emit()

    @Slot()
    def cancel(self) -> None:
        self._cancel = True
        self.log.emit("已请求停止，当前文件完成后将终止后续处理。")


class SdtConvertWorker(QObject):
    converted = Signal(object, object)
    log = Signal(str)
    finished = Signal()

    def __init__(self, files: list[Path], options: SdtOptions) -> None:
        super().__init__()
        self.files = files
        self.options = options

    @Slot()
    def run(self) -> None:
        for src in self.files:
            try:
                target = convert_sdt(src, self.options)
            except Exception as exc:
                self.log.emit(f"SDT 另存 ASC 失败 ({src.name})：{exc}")
            else:
                if target is None:
                    self.log.emit(f"已跳过 mapping 文件：{src.name}")
                else:
                    self.converted.emit(src, target)
        self.finished.emit()


class _PeakLoadWorker(QObject):
    """Background worker to load SDT/ASC cube, locate peak time, and compute peak frame."""

    loaded = Signal(int, object, float, object)  # gen, path, peak_time_ns, PreviewFrame
    failed = Signal(int, object, str)
    finished = Signal(int)

    def __init__(self, gen: int, path: Path, cfg: BatchConfig) -> None:
        super().__init__()
        self._gen = gen
        self._path = path
        self._cfg = cfg

    @Slot()
    def run(self) -> None:
        try:
            peak = find_peak_time_window(
                self._path,
                window_channels=1,
                metric="max_pixel",
                spatial_radius=max(0, self._cfg.bin_pix2 - 1),
                time_step_ns=self._cfg.step_ns,
                display_channel_offset=self._cfg.display_channel_offset,
            )
            peak_t = float(peak.display_time_ns)
            frame = BatchService(self._cfg).load_preview(self._path, peak_t)
            self.loaded.emit(self._gen, self._path, peak_t, frame)
        except Exception as exc:
            self.failed.emit(self._gen, self._path, str(exc))
        finally:
            self.finished.emit(self._gen)


class _PrefetchPeakWorker(QObject):
    """Silently prefetches peak time + 2D peak frame (~256 KB/file) for queued files without evicting active cube cache."""

    prefetched = Signal(object, float, object, object)  # path, peak_t, frame, cache_key
    finished = Signal()

    def __init__(self, paths: list[Path], cfg: BatchConfig) -> None:
        super().__init__()
        self._paths = list(paths)
        self._cfg = cfg
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @Slot()
    def run(self) -> None:
        try:
            radius = max(0, int(self._cfg.bin_pix2) - 1)
            for path in self._paths:
                if self._cancelled:
                    break
                try:
                    pl_cube = load_pl_cube(path, use_cache=False)
                    peak = find_peak_time_window_from_cube(
                        pl_cube.cube,
                        pl_cube.header,
                        window_channels=1,
                        metric="max_pixel",
                        spatial_radius=radius,
                        time_step_ns=self._cfg.step_ns,
                        display_channel_offset=self._cfg.display_channel_offset,
                    )
                    peak_t = float(peak.display_time_ns)
                    ch = min(max(int(peak.start_channel), 0), pl_cube.header.time_channels - 1)
                    img = _spatial_bin_image(pl_cube.cube[:, :, ch], radius)
                    py, px = np.unravel_index(int(np.argmax(img)), img.shape)
                    frame = PreviewFrame(
                        input_path=path,
                        image=img,
                        selected_time_ns=peak_t,
                        peak_x=int(px),
                        peak_y=int(py),
                        peak_value=int(img[py, px]),
                        width_pixels=int(pl_cube.header.pixels_per_line),
                        height_pixels=int(pl_cube.header.lines),
                        time_channels=int(pl_cube.header.time_channels),
                    )
                    del pl_cube
                    ck = (path, self._cfg.bin_pix2, round(self._cfg.step_ns, 6), self._cfg.display_channel_offset)
                    if not self._cancelled:
                        self.prefetched.emit(path, peak_t, frame, ck)
                except Exception:
                    continue
        finally:
            self.finished.emit()


class PlImageCanvas(FigureCanvas):
    """Interactive 2D PL heatmap canvas with crosshair, oblique ribbon & tracked peak marker."""

    cursor_moved = Signal(int, int, int)
    line_endpoints_changed = Signal(float, float, float, float)

    def __init__(self, chart_font: str = "Microsoft YaHei", parent: QWidget | None = None) -> None:
        self.figure = Figure(figsize=(6.0, 4.4), constrained_layout=False)
        self.figure.patch.set_alpha(0)
        super().__init__(self.figure)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(290)
        self.setStyleSheet("background: transparent;")
        self._chart_font = chart_font
        self._preview: PreviewFrame | None = None
        self._ax = None
        self._im = None
        self._cb = None
        self._vline = None
        self._hline = None
        self._title_obj = None
        self._fast_meta: tuple[tuple[int, int], str, str, bool] | None = None
        self._cmap_name = "emerald"
        self._cursor_x = 0
        self._cursor_y = 0
        self._line_overlay: tuple[np.ndarray, np.ndarray, tuple[int, int] | None] | None = None
        self._drag_mode: str | None = None  # 'cursor' | 'p1' | 'p2' | 'move'
        self._drag_origin: tuple[float, float] | None = None
        self._drag_orig_endpoints: np.ndarray | None = None

        self.mpl_connect("button_press_event", self._on_press)
        self.mpl_connect("motion_notify_event", self._on_motion)
        self.mpl_connect("button_release_event", self._on_release)
        self.clear_plot()

    def set_colormap(self, name: str) -> None:
        self._cmap_name = name
        self._render()

    def clear_plot(self, message: str = "请选择或导入 SDT / ASC 文件以预览二维光致发光强度") -> None:
        self._preview = None
        self._line_overlay = None
        self._im = None
        self._cb = None
        self._vline = None
        self._hline = None
        self._title_obj = None
        self._fast_meta = None
        pal = current_palette(qconfig.theme)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setStyleSheet(f"background-color: {pal.canvas_bg};")
        self.figure.clear()
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(pal.canvas_bg)
        ax.set_axis_off()
        ax.text(
            0.5, 0.5, message,
            transform=ax.transAxes, ha="center", va="center",
            fontfamily=self._chart_font, color=pal.caption, fontsize=11,
        )
        self._ax = None
        self.draw_idle()

    def set_frame(
        self,
        preview: PreviewFrame,
        *,
        cursor_xy: tuple[int, int] | None = None,
        line_overlay: tuple[np.ndarray, np.ndarray, tuple[int, int] | None] | None = None,
    ) -> None:
        self._preview = preview
        if cursor_xy is not None:
            self._cursor_x = min(max(int(cursor_xy[0]), 0), preview.width_pixels - 1)
            self._cursor_y = min(max(int(cursor_xy[1]), 0), preview.height_pixels - 1)
        else:
            self._cursor_x = preview.peak_x
            self._cursor_y = preview.peak_y
        self._line_overlay = line_overlay
        self._render()

    def update_overlay(
        self,
        cursor_xy: tuple[int, int],
        line_overlay: tuple[np.ndarray, np.ndarray, tuple[int, int] | None] | None = None,
    ) -> None:
        if self._preview is None:
            return
        self._cursor_x = min(max(int(cursor_xy[0]), 0), self._preview.width_pixels - 1)
        self._cursor_y = min(max(int(cursor_xy[1]), 0), self._preview.height_pixels - 1)
        self._line_overlay = line_overlay
        self._render()

    def refresh_theme(self) -> None:
        if self._preview is None:
            self.clear_plot()
        else:
            self._render()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fast_meta = None

    def _render(self) -> None:
        if self._preview is None:
            return
        pal = current_palette(qconfig.theme)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setStyleSheet(f"background-color: {pal.canvas_bg};")
        img = self._preview.image
        vmin = int(np.min(img)) if img.size else 0
        vmax = int(np.max(img)) if img.size else 0
        has_oblique = self._line_overlay is not None
        meta = (img.shape, self._cmap_name, pal.mode, has_oblique)

        # Fast in-place update during time scrubbing / cursor drag (~10 ms vs ~250 ms full rebuild)
        if (
            not has_oblique
            and self._im is not None
            and self._cb is not None
            and self._vline is not None
            and self._hline is not None
            and self._title_obj is not None
            and self._fast_meta == meta
        ):
            self._im.set_data(img)
            self._im.set_clim(vmin, max(vmax, vmin + 1))
            self._vline.set_xdata([self._cursor_x, self._cursor_x])
            self._hline.set_ydata([self._cursor_y, self._cursor_y])
            self._title_obj.set_text(f"二维荧光强度 · {self._preview.selected_time_ns:.2f} ns")
            self._cb.set_ticks([vmin, vmax] if vmax > vmin else [vmin])
            self._cb.set_ticklabels([f"Min {vmin}", f"Max {vmax}"] if vmax > vmin else [f"{vmin}"])
            self.draw_idle()
            return

        self.figure.clf()
        self.figure.patch.set_alpha(1.0)
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        self.figure.subplots_adjust(left=0.08, right=0.88, top=0.89, bottom=0.13)
        ax.set_facecolor("#000000")
        ax.set_anchor("C")
        self._ax = ax

        cmap = EMERALD_CMAP if self._cmap_name == "emerald" else self._cmap_name
        im = ax.imshow(img, cmap=cmap, origin="upper", interpolation="nearest", vmin=vmin, vmax=max(vmax, vmin + 1))
        ax.set_aspect("equal", adjustable="box")
        ax.set_autoscale_on(False)

        # Crosshair
        alpha_cross = 0.45 if has_oblique else 0.92
        vline = ax.axvline(self._cursor_x, color="#facc15", linewidth=1.1, alpha=alpha_cross)
        hline = ax.axhline(self._cursor_y, color="#facc15", linewidth=1.1, alpha=alpha_cross)

        # Oblique sampling ribbon + handles + tracked peak bullseye
        if self._line_overlay is not None:
            corners, center, tracked_peak = self._line_overlay
            ax.fill(corners[:, 0], corners[:, 1], color=OBLIQUE_CORAL_HEX, alpha=0.25, zorder=4)
            ax.plot(center[:, 0], center[:, 1], color=OBLIQUE_CORAL_HEX, linewidth=1.9, zorder=5)
            ax.plot(
                center[:, 0], center[:, 1],
                linestyle="none", marker="s", markersize=6.5,
                markerfacecolor=OBLIQUE_CORAL_HEX, markeredgecolor="#ffffff", markeredgewidth=1.2,
                zorder=6,
            )
            if tracked_peak is not None:
                ax.plot(
                    tracked_peak[0], tracked_peak[1],
                    linestyle="none", marker="o", markersize=11,
                    markerfacecolor="none", markeredgecolor=pal.track_color, markeredgewidth=1.6,
                    zorder=7,
                )

        title_obj = ax.set_title(
            f"二维荧光强度 · {self._preview.selected_time_ns:.2f} ns",
            fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=11, fontweight="bold",
        )
        ax.set_xlabel("X 像素", fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=9.5)
        ax.set_ylabel("Y 像素", fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=9.5)
        ax.tick_params(colors=pal.canvas_fg, labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color(pal.canvas_spine)

        divider = make_axes_locatable(ax)
        cax = divider.append_axes("right", size="4.8%", pad=0.10)
        cb = self.figure.colorbar(im, cax=cax)
        cb.set_ticks([vmin, vmax] if vmax > vmin else [vmin])
        cb.set_ticklabels([f"Min {vmin}", f"Max {vmax}"] if vmax > vmin else [f"{vmin}"])
        cb.ax.tick_params(colors=pal.canvas_fg, labelsize=8)
        for sp in cb.ax.spines.values():
            sp.set_color(pal.canvas_spine)

        self._im = im
        self._cb = cb
        self._vline = vline
        self._hline = hline
        self._title_obj = title_obj
        self._fast_meta = meta
        self.draw()

    def _on_press(self, event) -> None:
        if self._preview is None or self._ax is None or event.inaxes is not self._ax or event.button != 1:
            return
        if event.xdata is None or event.ydata is None:
            return

        if self._line_overlay is not None:
            _, center, _ = self._line_overlay
            disp_pts = self._ax.transData.transform(center)
            mouse = np.array([event.x, event.y])
            dists = np.linalg.norm(disp_pts - mouse, axis=1)
            if dists[0] <= 12:
                self._drag_mode = "p1"
                self._drag_orig_endpoints = center.copy()
                return
            if dists[1] <= 12:
                self._drag_mode = "p2"
                self._drag_orig_endpoints = center.copy()
                return
            vec = disp_pts[1] - disp_pts[0]
            l2 = float(vec @ vec)
            if l2 > 1.0:
                u = float((mouse - disp_pts[0]) @ vec / l2)
                if 0.05 < u < 0.95 and np.linalg.norm(mouse - (disp_pts[0] + u * vec)) <= 8:
                    self._drag_mode = "move"
                    self._drag_origin = (float(event.xdata), float(event.ydata))
                    self._drag_orig_endpoints = center.copy()
                    return

        self._drag_mode = "cursor"
        self._emit_cursor_at(event.xdata, event.ydata)

    def _on_motion(self, event) -> None:
        if self._drag_mode is None or self._preview is None or self._ax is None:
            return
        if event.inaxes is self._ax and event.xdata is not None and event.ydata is not None:
            x, y = float(event.xdata), float(event.ydata)
        else:
            x, y = map(float, self._ax.transData.inverted().transform((event.x, event.y)))
        x = min(max(x, 0.0), float(self._preview.width_pixels - 1))
        y = min(max(y, 0.0), float(self._preview.height_pixels - 1))

        if self._drag_mode == "cursor":
            self._emit_cursor_at(x, y)
        elif self._drag_orig_endpoints is not None:
            pts = self._drag_orig_endpoints.copy()
            if self._drag_mode == "p1":
                pts[0] = [x, y]
            elif self._drag_mode == "p2":
                pts[1] = [x, y]
            elif self._drag_mode == "move" and self._drag_origin is not None:
                dx, dy = x - self._drag_origin[0], y - self._drag_origin[1]
                pts[:, 0] = np.clip(pts[:, 0] + dx, 0, self._preview.width_pixels - 1)
                pts[:, 1] = np.clip(pts[:, 1] + dy, 0, self._preview.height_pixels - 1)
            self.line_endpoints_changed.emit(float(pts[0, 0]), float(pts[0, 1]), float(pts[1, 0]), float(pts[1, 1]))

    def _on_release(self, event) -> None:
        self._drag_mode = None
        self._drag_origin = None
        self._drag_orig_endpoints = None

    def _emit_cursor_at(self, x: float, y: float) -> None:
        if self._preview is None:
            return
        ix = min(max(int(round(x)), 0), self._preview.width_pixels - 1)
        iy = min(max(int(round(y)), 0), self._preview.height_pixels - 1)
        self._cursor_x, self._cursor_y = ix, iy
        z = int(self._preview.image[iy, ix])
        self.cursor_moved.emit(ix, iy, z)


class Profile1DCanvas(FigureCanvas):
    """1D spatial profile preview with optional t0 reference curve and Gaussian envelope."""

    def __init__(self, chart_font: str = "Microsoft YaHei", parent: QWidget | None = None) -> None:
        self.figure = Figure(figsize=(6.0, 2.2), constrained_layout=True)
        self.figure.patch.set_alpha(0)
        super().__init__(self.figure)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(165)
        self.setStyleSheet("background: transparent;")
        self._chart_font = chart_font
        self._last_args: dict[str, Any] | None = None
        self.clear_plot()

    def clear_plot(self, message: str = "空间剖面预览") -> None:
        self._last_args = None
        pal = current_palette(qconfig.theme)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setStyleSheet(f"background-color: {pal.canvas_bg};")
        self.figure.clear()
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(pal.canvas_bg)
        ax.set_axis_off()
        ax.text(
            0.5, 0.5, message,
            transform=ax.transAxes, ha="center", va="center",
            fontfamily=self._chart_font, color=pal.caption, fontsize=10,
        )
        self.draw_idle()

    def draw_profile(
        self,
        x_um: np.ndarray,
        y_vals: np.ndarray,
        *,
        title: str,
        xlabel: str = "空间坐标 (µm)",
        is_oblique: bool = False,
        ref_y: np.ndarray | None = None,
        show_envelope: bool = True,
        cursor_um: float | None = None,
    ) -> float | None:
        self._last_args = dict(
            x_um=x_um, y_vals=y_vals, title=title, xlabel=xlabel,
            is_oblique=is_oblique, ref_y=ref_y, show_envelope=show_envelope, cursor_um=cursor_um,
        )
        pal = current_palette(qconfig.theme)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setStyleSheet(f"background-color: {pal.canvas_bg};")
        self.figure.clear()
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(pal.canvas_bg)

        sigma_est: float | None = None
        if show_envelope and ref_y is not None and len(ref_y) == len(x_um):
            ax.plot(x_um, ref_y, color=pal.caption, linestyle="--", linewidth=1.1, alpha=0.55, label="峰值时刻参考")

        if show_envelope:
            env_res = _estimate_gaussian_envelope(x_um, y_vals)
            if env_res is not None:
                env_y, sigma_est = env_res
                ax.plot(x_um, env_y, color="#f59e0b", linestyle="--", linewidth=1.35, label="高斯包络")

        line_color = OBLIQUE_CORAL_HEX if is_oblique else "#16c987"
        ax.plot(x_um, y_vals, color=line_color, linewidth=1.9, label="当前剖面")

        if cursor_um is not None:
            ax.axvline(cursor_um, color="#eab308", linewidth=1.1, alpha=0.85)

        ax.set_title(title, fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=10, fontweight="bold")
        ax.set_xlabel(xlabel, fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=9)
        ax.set_ylabel("强度 (cts)", fontfamily=self._chart_font, color=pal.canvas_fg, fontsize=9)
        ax.tick_params(colors=pal.canvas_fg, labelsize=8.5)
        for sp in ax.spines.values():
            sp.set_color(pal.canvas_spine)
        ax.grid(True, color=pal.canvas_grid, alpha=0.55)
        if show_envelope:
            leg = ax.legend(fontsize=8, frameon=False, loc="upper right")
            for txt in leg.get_texts():
                txt.set_color(pal.canvas_fg)
                txt.set_fontfamily(self._chart_font)
        self.draw_idle()
        return sigma_est

    def refresh_theme(self) -> None:
        if self._last_args is None:
            self.clear_plot()
        else:
            self.draw_profile(**self._last_args)



class PreviewExportPage(QWidget):
    """Step 1: Chart-centered PL preview workstation, inline oblique controls & batch export."""

    queue_count_changed = Signal(int)
    batch_exported = Signal(list)
    goto_exports_requested = Signal()

    def __init__(self, chart_font: str = "Microsoft YaHei", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chart_font = chart_font
        self.files: list[Path] = []
        self.results: dict[Path, BatchResult] = {}
        self.csv_directory = Path.cwd() / "outputs"
        self.sdt_options = SdtOptions()
        self.save_converted_asc = False
        self.line_settings = LineProfile(endpoints=(68.0, 80.0, 178.0, 180.0), width=5, track_time_peak=True)
        self._line_mode = "segment"  # 'segment' | 'infinite'
        self._preview_dir = "y"  # 'x' | 'y' | 'line'
        self._active_path: Path | None = None
        self._active_peak_time_ns: float | None = None
        self._active_peak_frame: PreviewFrame | None = None
        self._current_frame: PreviewFrame | None = None
        self._cursor_x = 0
        self._cursor_y = 0
        self._worker_thread: QThread | None = None
        self._worker: BatchWorker | None = None
        self._sdt_worker: SdtConvertWorker | None = None
        self._peak_thread: QThread | None = None
        self._peak_worker: _PeakLoadWorker | None = None
        self._prefetch_thread: QThread | None = None
        self._prefetch_worker: _PrefetchPeakWorker | None = None
        self._load_gen: int = 0
        self._peak_cache: dict[tuple[Path, int, float, int], tuple[float, PreviewFrame]] = {}
        self._frame_cache: OrderedDict[tuple[Path, float, int, float], PreviewFrame] = OrderedDict()
        self._pending_scrub_is_peak: bool = False
        self._syncing_slider: bool = False
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.setInterval(35)
        self._scrub_timer.timeout.connect(self._flush_scrub_preview)
        self._batch_total: int = 0
        self._batch_done: int = 0
        self._cards: list[tuple[SimpleCardWidget, str | None]] = []
        self._seg_buttons: list[TogglePushButton] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 12)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(6)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter)

        # ==================== LEFT COLUMN: DATA ASSETS & COLLAPSIBLE LOG ====================
        left_col = QWidget()
        left_col.setObjectName("transparentHost")
        left_col.setMinimumWidth(290)
        left_layout = QVBoxLayout(left_col)
        left_layout.setContentsMargins(0, 0, 4, 0)
        left_layout.setSpacing(8)

        left_vsplit = QSplitter(Qt.Vertical)
        left_vsplit.setHandleWidth(6)
        left_vsplit.setChildrenCollapsible(False)
        self.import_card = self._build_import_card()
        self.import_card.setMinimumHeight(176)
        self.queue_card = self._build_queue_card()
        self.queue_card.setMinimumHeight(200)
        self.log_drawer = self._build_collapsible_log_drawer()
        left_vsplit.addWidget(self.import_card)
        left_vsplit.addWidget(self.queue_card)
        left_vsplit.setStretchFactor(0, 0)
        left_vsplit.setStretchFactor(1, 1)
        left_vsplit.setSizes([184, 476])
        left_layout.addWidget(left_vsplit, 1)
        left_layout.addWidget(self.log_drawer)
        splitter.addWidget(left_col)

        # ==================== CENTER STAGE (1fr): WIDE 2D HEATMAP + TIME SCRUBBER + 1D PROFILE ====================
        center_vsplit = QSplitter(Qt.Vertical)
        center_vsplit.setHandleWidth(6)
        center_vsplit.setChildrenCollapsible(False)
        center_vsplit.setMinimumWidth(420)
        self.heatmap_card = self._build_heatmap_card()
        self.heatmap_card.setMinimumHeight(260)
        self.profile_card = self._build_profile_card()
        self.profile_card.setMinimumHeight(190)
        center_vsplit.addWidget(self.heatmap_card)
        center_vsplit.addWidget(self.profile_card)
        center_vsplit.setStretchFactor(0, 3)
        center_vsplit.setStretchFactor(1, 2)
        center_vsplit.setSizes([470, 290])
        splitter.addWidget(center_vsplit)

        # ==================== RIGHT INSPECTOR: FULL-HEIGHT STACKED PREVIEW/OBLIQUE + EXPORT ====================
        right_col = QWidget()
        right_col.setObjectName("transparentHost")
        right_col.setMinimumWidth(340)
        right_col.setMaximumWidth(460)
        right_layout = QVBoxLayout(right_col)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(10)

        self.preview_ctrl_card = self._build_preview_ctrl_card()
        self.oblique_card = self._build_inline_oblique_card()
        self.right_top_stack = QStackedWidget()
        self.right_top_stack.setObjectName("transparentHost")
        self.right_top_stack.addWidget(self.preview_ctrl_card)
        self.right_top_stack.addWidget(self.oblique_card)
        self.right_top_stack.setCurrentIndex(0)
        self.export_param_card = self._build_export_param_card()
        right_layout.addWidget(self.right_top_stack, 0)
        right_layout.addWidget(self.export_param_card, 1)
        splitter.addWidget(right_col)

        splitter.setSizes([325, 650, 365])
        self.refresh_theme()
        self.log("就绪")

    # -------------------- Card Builders --------------------
    def _make_card(self, title: str, *, highlight_border: str | None = None) -> tuple[SimpleCardWidget, QVBoxLayout]:
        card = SimpleCardWidget()
        self._cards.append((card, highlight_border))
        layout = QVBoxLayout(card)
        layout.setContentsMargins(13, 11, 13, 12)
        layout.setSpacing(8)
        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        lbl = StrongBodyLabel(title)
        lbl.setStyleSheet("font-size: 14px; font-weight: 700;")
        header_row.addWidget(lbl)
        header_row.addStretch(1)
        layout.addLayout(header_row)
        card._header_row = header_row  # type: ignore[attr-defined]
        return card, layout

    def _build_import_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("数据导入")
        sub_tag = CaptionLabel("默认 .sdt 直通 · 兼容 .asc")
        card._header_row.addWidget(sub_tag)  # type: ignore[attr-defined]

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.import_files_btn = PrimaryPushButton("导入文件")
        self.import_files_btn.setIcon(FluentIcon.DOCUMENT)
        self.import_files_btn.setMinimumWidth(0)
        self.import_dir_btn = PushButton("导入目录")
        self.import_dir_btn.setIcon(FluentIcon.FOLDER_ADD)
        self.import_dir_btn.setMinimumWidth(0)
        btn_row.addWidget(self.import_files_btn, 1)
        btn_row.addWidget(self.import_dir_btn, 1)
        layout.addLayout(btn_row)

        policy_box = QFrame()
        policy_box.setObjectName("subPanel")
        p_layout = QVBoxLayout(policy_box)
        p_layout.setContentsMargins(9, 7, 9, 7)
        p_layout.setSpacing(5)
        p_top = QHBoxLayout()
        self.save_asc_chk = CheckBox("额外另存 ASC")
        self.save_asc_chk.setChecked(False)
        self.sdt_settings_btn = PushButton("SDT 设置")
        self.sdt_settings_btn.setIcon(FluentIcon.SETTING)
        p_top.addWidget(self.save_asc_chk, 1)
        p_top.addWidget(self.sdt_settings_btn)
        p_layout.addLayout(p_top)
        self.sdt_policy_label = CaptionLabel("当前策略：SDT 内存直通解析，免生成中间 ASC。")
        self.sdt_policy_label.setWordWrap(True)
        p_layout.addWidget(self.sdt_policy_label)
        layout.addWidget(policy_box)

        self.import_files_btn.clicked.connect(self._import_files)
        self.import_dir_btn.clicked.connect(self._import_folder)
        self.save_asc_chk.stateChanged.connect(self._on_save_asc_toggled)
        self.sdt_settings_btn.clicked.connect(self._open_sdt_settings_dialog)
        return card

    def _build_queue_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("批处理队列")
        self.queue_count_lbl = CaptionLabel("0 项")
        card._header_row.addWidget(self.queue_count_lbl)  # type: ignore[attr-defined]

        self.queue_table = TableWidget()
        self.queue_table.setColumnCount(4)
        self.queue_table.setHorizontalHeaderLabels(["", "文件", "来源", "状态"])
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.queue_table.verticalHeader().setVisible(False)
        hdr = self.queue_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.queue_table.setColumnWidth(0, 34)
        self.queue_table.setColumnWidth(1, 148)
        self.queue_table.setColumnWidth(2, 46)
        self.queue_table.setColumnWidth(3, 62)
        hdr.setStretchLastSection(True)
        install_safe_column_resize(self.queue_table, [34, 100, 44, 58])
        layout.addWidget(self.queue_table, 1)

        act_row = QHBoxLayout()
        self.remove_sel_btn = PushButton("移除选中")
        self.remove_sel_btn.setIcon(FluentIcon.DELETE)
        self.clear_queue_btn = PushButton("清空队列")
        self.clear_queue_btn.setIcon(FluentIcon.BROOM)
        act_row.addWidget(self.remove_sel_btn, 1)
        act_row.addWidget(self.clear_queue_btn, 1)
        layout.addLayout(act_row)

        self.queue_table.itemSelectionChanged.connect(self._on_queue_selection_changed)
        self.remove_sel_btn.clicked.connect(self._remove_selected_rows)
        self.clear_queue_btn.clicked.connect(self._clear_queue)
        return card

    def _build_collapsible_log_drawer(self) -> QFrame:
        drawer = QFrame()
        drawer.setObjectName("logDrawerBar")
        d_layout = QVBoxLayout(drawer)
        d_layout.setContentsMargins(10, 6, 10, 6)
        d_layout.setSpacing(6)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        self.log_summary_lbl = CaptionLabel("就绪")
        self.log_summary_lbl.setMinimumWidth(120)
        self.toggle_log_btn = PushButton("展开日志")
        bar.addWidget(self.log_summary_lbl, 1)
        bar.addWidget(self.toggle_log_btn)
        d_layout.addLayout(bar)

        self.log_edit = TextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFixedHeight(135)
        self.log_edit.setFont(QFont("Cascadia Mono", 9))
        self.log_edit.hide()
        d_layout.addWidget(self.log_edit)

        def toggle() -> None:
            show = not self.log_edit.isVisible()
            self.log_edit.setVisible(show)
            self.toggle_log_btn.setText("收起日志" if show else "展开日志")

        self.toggle_log_btn.clicked.connect(toggle)
        return drawer

    def _build_heatmap_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("二维强度预览")
        self.active_sample_pill = CaptionLabel("未选择样品")
        self.track_status_pill = CaptionLabel("逐帧追峰")
        self.track_status_pill.hide()
        self.cmap_combo = ComboBox()
        for cname, stops in (
            ("Emerald", ("#061411", "#0c6e54", "#25e69f", "#d8fff0")),
            ("Viridis", ("#440154", "#31688e", "#35b779", "#fde725")),
            ("Inferno", ("#000004", "#781c6d", "#ed6925", "#fcffa4")),
        ):
            pm = QPixmap(16, 12)
            pm.fill(Qt.transparent)
            pt = QPainter(pm)
            pt.setRenderHint(QPainter.Antialiasing)
            grad = QLinearGradient(0, 0, 16, 0)
            for idx_s, hx in enumerate(stops):
                grad.setColorAt(idx_s / (len(stops) - 1), QColor(hx))
            pt.setPen(Qt.NoPen)
            pt.setBrush(grad)
            pt.drawRoundedRect(0, 1, 16, 10, 3, 3)
            pt.end()
            self.cmap_combo.addItem(cname, icon=QIcon(pm))
        self.cmap_combo.setIconSize(QSize(16, 12))
        self.cmap_combo.setFixedWidth(122)
        self.peak_time_btn = PushButton("峰值时刻")
        self.peak_time_btn.setIcon(FluentIcon.HISTORY)
        self.peak_pos_btn = PushButton("峰值位置")
        self.peak_pos_btn.setIcon(FluentIcon.PIN)

        card._header_row.insertWidget(1, self.active_sample_pill)  # type: ignore[attr-defined]
        card._header_row.insertWidget(2, self.track_status_pill)  # type: ignore[attr-defined]
        card._header_row.addWidget(self.cmap_combo)  # type: ignore[attr-defined]
        card._header_row.addWidget(self.peak_time_btn)  # type: ignore[attr-defined]
        card._header_row.addWidget(self.peak_pos_btn)  # type: ignore[attr-defined]

        self.load_progress_wrap = QWidget()
        self.load_progress_wrap.setObjectName("transparentHost")
        lp_lay = QHBoxLayout(self.load_progress_wrap)
        lp_lay.setContentsMargins(0, 0, 0, 0)
        lp_lay.setSpacing(8)
        self.load_status_lbl = CaptionLabel("正在解析 SDT 数据并定位峰值...")
        self.load_progress_bar = IndeterminateProgressBar(self.load_progress_wrap)
        self.load_progress_bar.setFixedHeight(4)
        lp_lay.addWidget(self.load_status_lbl)
        lp_lay.addWidget(self.load_progress_bar, 1)
        self.load_progress_wrap.hide()
        layout.addWidget(self.load_progress_wrap)

        self.image_canvas = PlImageCanvas(chart_font=self._chart_font)
        layout.addWidget(self.image_canvas, 1)

        # Film-grade time scrubber bar
        scrub_box = QFrame()
        scrub_box.setObjectName("subPanel")
        s_layout = QHBoxLayout(scrub_box)
        s_layout.setContentsMargins(10, 5, 10, 5)
        s_layout.setSpacing(8)
        s_layout.addWidget(CaptionLabel("预览时刻"))
        self.time_prev_btn = ToolButton(FluentIcon.CARE_LEFT_SOLID)
        self.time_prev_btn.setFixedSize(26, 26)
        self.time_prev_btn.setIconSize(QSize(11, 11))
        self.time_prev_btn.setToolTip("上一帧")
        self.time_slider = Slider(Qt.Horizontal)
        self.time_slider.setRange(-6, 100)  # ticks in units of step_ns relative to peak
        self.time_slider.setValue(0)
        self.time_next_btn = ToolButton(FluentIcon.CARE_RIGHT_SOLID)
        self.time_next_btn.setFixedSize(26, 26)
        self.time_next_btn.setIconSize(QSize(11, 11))
        self.time_next_btn.setToolTip("下一帧")
        self.scrubber_readout = CaptionLabel("- ns (Δt = 0.00 ns)")
        self.scrubber_readout.setMinimumWidth(165)
        self.scrubber_readout.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        s_layout.addWidget(self.time_prev_btn)
        s_layout.addWidget(self.time_slider, 1)
        s_layout.addWidget(self.time_next_btn)
        s_layout.addWidget(self.scrubber_readout)
        layout.addWidget(scrub_box)

        self.matrix_spec_lbl = CaptionLabel("矩阵规格：-")
        layout.addWidget(self.matrix_spec_lbl)

        self.cmap_combo.currentIndexChanged.connect(self._on_cmap_changed)
        self.peak_time_btn.clicked.connect(self._snap_peak_time)
        self.peak_pos_btn.clicked.connect(self._snap_peak_position)
        self.time_slider.valueChanged.connect(self._on_slider_changed)
        self.time_prev_btn.clicked.connect(lambda: self.time_slider.setValue(self.time_slider.value() - 1))
        self.time_next_btn.clicked.connect(lambda: self.time_slider.setValue(self.time_slider.value() + 1))
        self.image_canvas.cursor_moved.connect(self._on_canvas_cursor_moved)
        self.image_canvas.line_endpoints_changed.connect(self._on_canvas_line_dragged)
        return card

    def _build_profile_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("剖面预览")

        self.pdir_group = QButtonGroup(self)
        self.pdir_group.setExclusive(True)
        self.pdir_buttons: dict[str, TogglePushButton] = {}
        pdir_tips = {
            "x": "查看沿 X 方向（水平）的一维空间荧光强度剖面",
            "y": "查看沿 Y 方向（竖直）的一维空间荧光强度剖面",
            "line": "查看沿自定义斜线方向的一维空间荧光强度剖面，可在二维热图上直接拖拽红色端点",
        }
        for key, text in (("x", "X 剖面"), ("y", "Y 剖面"), ("line", "斜向剖面")):
            btn = TogglePushButton(text)
            btn.setCheckable(True)
            btn.setToolTip(pdir_tips[key])
            btn.installEventFilter(ToolTipFilter(btn, showDelay=250, position=ToolTipPosition.TOP))
            self._seg_buttons.append(btn)
            self.pdir_group.addButton(btn)
            self.pdir_buttons[key] = btn
            card._header_row.insertWidget(card._header_row.count() - 1, btn)  # type: ignore[attr-defined]
        self.pdir_buttons["y"].setChecked(True)

        self.open_oblique_btn = TogglePushButton("斜线设置")
        self.open_oblique_btn.setIcon(FluentIcon.EDIT)
        self.open_oblique_btn.setToolTip("展开或收起右侧斜线剖面参数面板（支持线段/直线模式、采样线宽与导出方式）")
        self.open_oblique_btn.installEventFilter(ToolTipFilter(self.open_oblique_btn, showDelay=250, position=ToolTipPosition.TOP))
        self.open_oblique_btn.hide()
        self._seg_buttons.append(self.open_oblique_btn)
        self.profile_track_peak_chk = CheckBox("逐帧追峰")
        self.profile_track_peak_chk.setChecked(True)
        self.profile_track_peak_chk.setToolTip("开启后，X / Y / 斜向剖面在预览与导出时均自动追踪每帧最亮像素位置，抵消载流子漂移")
        self.profile_track_peak_chk.installEventFilter(ToolTipFilter(self.profile_track_peak_chk, showDelay=250, position=ToolTipPosition.TOP))
        self.show_env_chk = CheckBox("参考与包络")
        self.show_env_chk.setChecked(True)
        self.show_env_chk.setToolTip("在剖面图中叠加峰值时刻参考曲线与高斯包络线，便于直观对比扩散展宽")
        self.show_env_chk.installEventFilter(ToolTipFilter(self.show_env_chk, showDelay=250, position=ToolTipPosition.TOP))
        card._header_row.addWidget(self.open_oblique_btn)  # type: ignore[attr-defined]
        card._header_row.addWidget(self.profile_track_peak_chk)  # type: ignore[attr-defined]
        card._header_row.addWidget(self.show_env_chk)  # type: ignore[attr-defined]

        self.profile_canvas = Profile1DCanvas(chart_font=self._chart_font)
        layout.addWidget(self.profile_canvas, 1)

        self.profile_footer_lbl = CaptionLabel("光标 X = -，Y = - · 预览时刻 - ns · 强度 -")
        layout.addWidget(self.profile_footer_lbl)

        for key, btn in self.pdir_buttons.items():
            btn.clicked.connect(lambda _=False, k=key: self._set_profile_direction(k))
        self.open_oblique_btn.clicked.connect(self._open_oblique_panel)
        self.profile_track_peak_chk.stateChanged.connect(self._on_profile_track_toggled)
        self.show_env_chk.stateChanged.connect(lambda _: self._redraw_profile())
        return card

    def _build_inline_oblique_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("斜线剖面设置", highlight_border=OBLIQUE_CORAL_HEX)
        self.hide_oblique_btn = PushButton("返回预览")
        card._header_row.addWidget(self.hide_oblique_btn)  # type: ignore[attr-defined]

        # Segment vs Infinite Line Toggle
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self.lmode_group = QButtonGroup(self)
        self.lmode_group.setExclusive(True)
        self.btn_lmode_seg = TogglePushButton("线段模式")
        self.btn_lmode_inf = TogglePushButton("直线模式")
        for b in (self.btn_lmode_seg, self.btn_lmode_inf):
            b.setCheckable(True)
            self._seg_buttons.append(b)
            self.lmode_group.addButton(b)
            mode_row.addWidget(b, 1)
        self.btn_lmode_seg.setChecked(True)
        layout.addLayout(mode_row)

        # Segment endpoints panel
        self.seg_panel = QFrame()
        self.seg_panel.setObjectName("subPanel")
        sg = QGridLayout(self.seg_panel)
        sg.setContentsMargins(6, 6, 6, 6)
        sg.setSpacing(4)
        sg.addWidget(CaptionLabel("起点 P1"), 0, 1)
        sg.addWidget(CaptionLabel("终点 P2"), 0, 2)
        sg.addWidget(CaptionLabel("X"), 1, 0)
        sg.addWidget(CaptionLabel("Y"), 2, 0)
        self.lx1_spin = DoubleSpinBox()
        self.ly1_spin = DoubleSpinBox()
        self.lx2_spin = DoubleSpinBox()
        self.ly2_spin = DoubleSpinBox()
        for sp, val in ((self.lx1_spin, 68.0), (self.ly1_spin, 80.0), (self.lx2_spin, 178.0), (self.ly2_spin, 180.0)):
            sp.setMinimumWidth(0)
            sp.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            sp.setRange(0.0, 2048.0)
            sp.setDecimals(1)
            sp.setValue(val)
        sg.addWidget(self.lx1_spin, 1, 1)
        sg.addWidget(self.lx2_spin, 1, 2)
        sg.addWidget(self.ly1_spin, 2, 1)
        sg.addWidget(self.ly2_spin, 2, 2)
        sg.setColumnStretch(1, 1)
        sg.setColumnStretch(2, 1)
        self.extend_boundary_chk = CheckBox("延伸至图像边界")
        sg.addWidget(self.extend_boundary_chk, 3, 0, 1, 3)
        layout.addWidget(self.seg_panel)

        # Infinite line panel
        self.inf_panel = QFrame()
        self.inf_panel.setObjectName("subPanel")
        ig = QVBoxLayout(self.inf_panel)
        ig.setContentsMargins(6, 6, 6, 6)
        ig.setSpacing(5)
        iform = QFormLayout()
        self.slope_edit = LineEdit()
        self.slope_edit.setMinimumWidth(0)
        self.slope_edit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.slope_edit.setText("1")
        self.slope_edit.setPlaceholderText("数值或 ∞")
        self.intercept_spin = DoubleSpinBox()
        self.intercept_spin.setMinimumWidth(0)
        self.intercept_spin.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.intercept_spin.setRange(-10000.0, 10000.0)
        self.intercept_spin.setValue(0.0)
        iform.addRow("斜率 k", self.slope_edit)
        iform.addRow("截距 / X₀", self.intercept_spin)
        ig.addLayout(iform)

        ang_row = QHBoxLayout()
        ang_row.setSpacing(4)
        for lbl_txt, s_val in (("0°", "0"), ("45°", "1"), ("-45°", "-1"), ("90°", "∞")):
            ab = PushButton(lbl_txt)
            ab.setMinimumWidth(0)
            ab.setFixedHeight(24)
            ab.clicked.connect(lambda _=False, v=s_val: self._apply_slope_preset(v))
            ang_row.addWidget(ab)
        ig.addLayout(ang_row)

        self.through_peak_chk = CheckBox("经过峰值亮度位置")
        self.through_peak_chk.setChecked(True)
        ig.addWidget(self.through_peak_chk)

        len_row = QHBoxLayout()
        self.fixed_len_chk = CheckBox("固定长度 (µm)")
        self.fixed_len_spin = DoubleSpinBox()
        self.fixed_len_spin.setMinimumWidth(0)
        self.fixed_len_spin.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.fixed_len_spin.setRange(0.1, 100.0)
        self.fixed_len_spin.setValue(5.0)
        self.fixed_len_spin.setEnabled(False)
        len_row.addWidget(self.fixed_len_chk)
        len_row.addWidget(self.fixed_len_spin, 1)
        ig.addLayout(len_row)
        self.inf_panel.hide()
        layout.addWidget(self.inf_panel)

        # Width + export mode (peak tracking is unified in the Profile Preview header)
        w_form = QFormLayout()
        self.line_width_spin = SpinBox()
        self.line_width_spin.setMinimumWidth(0)
        self.line_width_spin.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.line_width_spin.setRange(1, 64)
        self.line_width_spin.setValue(5)
        self.line_export_mode_combo = ComboBox()
        self.line_export_mode_combo.setMinimumWidth(0)
        self.line_export_mode_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.line_export_mode_combo.addItems(["沿线平均值", "全量网格"])
        w_form.addRow("采样线宽 (px)", self.line_width_spin)
        w_form.addRow("导出方式", self.line_export_mode_combo)
        layout.addLayout(w_form)
        layout.addStretch(1)

        self.hide_oblique_btn.clicked.connect(lambda: self._set_oblique_panel_visible(False))
        self.btn_lmode_seg.clicked.connect(lambda: self._set_line_mode("segment"))
        self.btn_lmode_inf.clicked.connect(lambda: self._set_line_mode("infinite"))
        for sp in (self.lx1_spin, self.ly1_spin, self.lx2_spin, self.ly2_spin):
            sp.valueChanged.connect(lambda _: self._sync_line_from_inputs())
        self.extend_boundary_chk.stateChanged.connect(lambda _: self._sync_line_from_inputs())
        self.slope_edit.editingFinished.connect(self._sync_line_from_inputs)
        self.intercept_spin.valueChanged.connect(lambda _: self._sync_line_from_inputs())
        self.through_peak_chk.stateChanged.connect(lambda _: self._sync_line_from_inputs())
        self.fixed_len_chk.stateChanged.connect(self._on_fixed_len_toggled)
        self.fixed_len_spin.valueChanged.connect(lambda _: self._sync_line_from_inputs())
        self.line_width_spin.valueChanged.connect(lambda _: self._sync_line_from_inputs())
        self.line_export_mode_combo.currentIndexChanged.connect(lambda _: self._sync_line_from_inputs())
        return card

    def _build_preview_ctrl_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("二维预览设置")
        form = QFormLayout()
        form.setSpacing(5)
        self.bin_pix_spin = SpinBox()
        self.bin_pix_spin.setRange(1, 128)
        self.bin_pix_spin.setValue(10)

        t_row = QHBoxLayout()
        t_row.setSpacing(5)
        self.preview_time_edit = LineEdit()
        self.preview_time_edit.setPlaceholderText("ns")
        self.preview_apply_btn = PrimaryPushButton("预览")
        self.preview_apply_btn.setFixedWidth(64)
        t_row.addWidget(self.preview_time_edit, 1)
        t_row.addWidget(self.preview_apply_btn)

        self.cursor_x_edit = LineEdit()
        self.cursor_y_edit = LineEdit()
        self.cursor_z_edit = LineEdit()
        for ed in (self.cursor_x_edit, self.cursor_y_edit):
            ed.setValidator(QIntValidator(0, 100000, self))
        self.cursor_z_edit.setReadOnly(True)

        form.addRow("空间合并 (Bin)", self.bin_pix_spin)
        form.addRow("预览时刻 (ns)", t_row)
        form.addRow("光标 X (px)", self.cursor_x_edit)
        form.addRow("光标 Y (px)", self.cursor_y_edit)
        form.addRow("光标强度", self.cursor_z_edit)
        layout.addLayout(form)

        # Compact 2D intensity range export with start - end & optional step_ns
        exp2d_row = QHBoxLayout()
        exp2d_row.setSpacing(4)
        self.int_start_edit = LineEdit()
        self.int_start_edit.setMinimumWidth(0)
        self.int_start_edit.setPlaceholderText("起始 ns")
        self.int_end_edit = LineEdit()
        self.int_end_edit.setMinimumWidth(0)
        self.int_end_edit.setPlaceholderText("结束 ns")
        exp2d_row.addWidget(self.int_start_edit, 1)
        exp2d_row.addWidget(BodyLabel("-"))
        exp2d_row.addWidget(self.int_end_edit, 1)

        exp2d_row2 = QHBoxLayout()
        exp2d_row2.setSpacing(4)
        self.int_step_edit = LineEdit()
        self.int_step_edit.setMinimumWidth(0)
        self.int_step_edit.setPlaceholderText("步长 ns (默认分辨率)")
        self.export_2d_btn = PushButton("导出二维图")
        self.export_2d_btn.setIcon(FluentIcon.SAVE)
        exp2d_row2.addWidget(self.int_step_edit, 1)
        exp2d_row2.addWidget(self.export_2d_btn)
        layout.addWidget(CaptionLabel("二维强度窗口导出"))
        layout.addLayout(exp2d_row)
        layout.addLayout(exp2d_row2)

        self.bin_pix_spin.valueChanged.connect(lambda _: self._refresh_current_frame())
        self.preview_time_edit.returnPressed.connect(self._apply_manual_preview_time)
        self.preview_apply_btn.clicked.connect(self._apply_manual_preview_time)
        self.cursor_x_edit.editingFinished.connect(self._apply_manual_cursor)
        self.cursor_y_edit.editingFinished.connect(self._apply_manual_cursor)
        self.export_2d_btn.clicked.connect(self._export_2d_intensity)
        return card

    def _build_export_param_card(self) -> SimpleCardWidget:
        card, layout = self._make_card("批量导出参数")
        form = QFormLayout()
        form.setSpacing(5)
        self.pixel_um_spin = DoubleSpinBox()
        self.pixel_um_spin.setRange(0.0001, 100.0)
        self.pixel_um_spin.setDecimals(4)
        self.pixel_um_spin.setValue(0.037)

        self.step_ns_spin = DoubleSpinBox()
        self.step_ns_spin.setRange(0.001, 100.0)
        self.step_ns_spin.setDecimals(3)
        self.step_ns_spin.setValue(0.05)

        self.length_ns_spin = DoubleSpinBox()
        self.length_ns_spin.setRange(0.1, 1000.0)
        self.length_ns_spin.setDecimals(2)
        self.length_ns_spin.setValue(5.0)

        self.pre_peak_spin = SpinBox()
        self.pre_peak_spin.setRange(0, 500)
        self.pre_peak_spin.setValue(6)

        form.addRow("像素尺寸 (µm)", self.pixel_um_spin)
        form.addRow("时间步长 (ns)", self.step_ns_spin)
        form.addRow("峰后长度 (ns)", self.length_ns_spin)
        form.addRow("峰前采样点", self.pre_peak_spin)
        layout.addLayout(form)

        layout.addWidget(CaptionLabel("导出剖面方向"))
        edir_row = QHBoxLayout()
        edir_row.setSpacing(4)
        self.edir_group = QButtonGroup(self)
        self.edir_group.setExclusive(True)
        self.edir_buttons: dict[str, TogglePushButton] = {}
        for key, text in (("x", "X 剖面"), ("y", "Y 剖面"), ("line", "斜向剖面")):
            b = TogglePushButton(text)
            b.setCheckable(True)
            self._seg_buttons.append(b)
            self.edir_group.addButton(b)
            self.edir_buttons[key] = b
            edir_row.addWidget(b, 1)
            b.clicked.connect(lambda _=False, k=key: self._set_profile_direction(k))
        self.edir_buttons["y"].setChecked(True)
        layout.addLayout(edir_row)

        run_row = QHBoxLayout()
        run_row.setSpacing(6)
        self.start_batch_btn = PrimaryPushButton("开始批量导出")
        self.start_batch_btn.setIcon(FluentIcon.PLAY)
        self.start_batch_btn.setMinimumWidth(0)
        self.start_batch_btn.setMinimumHeight(38)
        self.stop_batch_btn = PushButton("停止")
        self.stop_batch_btn.setIcon(FluentIcon.PAUSE)
        self.stop_batch_btn.setMinimumWidth(0)
        self.stop_batch_btn.setMinimumHeight(38)
        self.stop_batch_btn.setEnabled(False)
        run_row.addWidget(self.start_batch_btn, 2)
        run_row.addWidget(self.stop_batch_btn, 1)
        layout.addLayout(run_row)

        # Inline batch export progress directly beneath the export button
        self.batch_banner = QFrame(card)
        self.batch_banner.setObjectName("batchBanner")
        bb_layout = QVBoxLayout(self.batch_banner)
        bb_layout.setContentsMargins(10, 8, 10, 8)
        bb_layout.setSpacing(5)
        self.batch_banner_title = CaptionLabel("准备导出...", self.batch_banner)
        self.batch_banner_title.setWordWrap(True)
        self.batch_progress_bar = ProgressBar(self.batch_banner)
        self.batch_progress_bar.setRange(0, 100)
        self.batch_progress_bar.setValue(0)
        bb_layout.addWidget(self.batch_banner_title)
        bb_layout.addWidget(self.batch_progress_bar)
        self.batch_banner.hide()
        layout.addWidget(self.batch_banner)

        # Inline completion result card right beneath export button
        self.toast_bar = QFrame(card)
        self.toast_bar.setObjectName("subPanel")
        toast_layout = QVBoxLayout(self.toast_bar)
        toast_layout.setContentsMargins(10, 8, 10, 8)
        toast_layout.setSpacing(6)
        self.toast_label = CaptionLabel("", self.toast_bar)
        self.toast_label.setWordWrap(True)
        self.toast_goto_btn = PrimaryPushButton("查看导出结果", self.toast_bar)
        self.toast_goto_btn.setIcon(FluentIcon.DOCUMENT)
        self.toast_goto_btn.clicked.connect(self.goto_exports_requested.emit)
        toast_layout.addWidget(self.toast_label)
        toast_layout.addWidget(self.toast_goto_btn)
        self.toast_bar.hide()
        layout.addWidget(self.toast_bar)
        layout.addStretch(1)

        self.pixel_um_spin.valueChanged.connect(lambda _: self._redraw_profile())
        self.start_batch_btn.clicked.connect(self._start_batch_export)
        self.stop_batch_btn.clicked.connect(self._stop_batch_export)
        return card

    # -------------------- Theme & Logging --------------------
    def refresh_theme(self) -> None:
        pal = current_palette(qconfig.theme)
        for card, border in self._cards:
            card.setStyleSheet(card_qss(pal, highlight_border=border))
        apply_toggle_accent(self._seg_buttons, pal)
        self.active_sample_pill.setStyleSheet(pill_badge_qss(pal, kind="accent"))
        self.track_status_pill.setStyleSheet(pill_badge_qss(pal, kind="info"))
        self.batch_banner.setStyleSheet(
            f"QFrame#batchBanner {{ background-color: {pal.subtle_bg}; border: 1px solid {get_accent_hex()}; border-radius: 7px; }}"
        )
        # Preserve Cascadia Mono across all Light/Dark/Auto theme switches
        mono_readout = QFont("Cascadia Mono", 9)
        mono_readout.setStyleHint(QFont.Monospace)
        mono_readout.setStyleStrategy(QFont.PreferAntialias)
        mono_small = QFont("Cascadia Mono", 8)
        mono_small.setStyleHint(QFont.Monospace)
        mono_small.setStyleStrategy(QFont.PreferAntialias)
        self.scrubber_readout.setFont(mono_readout)
        self.scrubber_readout.setStyleSheet(
            f"color: {pal.text_secondary}; font-family: 'Cascadia Mono', Consolas, monospace; font-size: 12px; background: transparent;"
        )
        for lbl in (self.matrix_spec_lbl, self.profile_footer_lbl):
            lbl.setFont(mono_small)
            lbl.setStyleSheet(
                f"color: {pal.caption}; font-family: 'Cascadia Mono', Consolas, monospace; font-size: 11px; background: transparent;"
            )
        self.image_canvas.refresh_theme()
        self.profile_canvas.refresh_theme()

    def log(self, message: str) -> None:
        self.log_edit.append(message)
        short = message if len(message) <= 44 else message[:43] + "…"
        self.log_summary_lbl.setText(short)

    # -------------------- Import & Queue Logic --------------------
    def add_paths(self, paths: list[Path]) -> None:
        existing = {p.resolve() for p in self.files}
        to_convert: list[Path] = []
        added = 0
        for raw in paths:
            p = Path(raw).resolve()
            if not p.is_file() or p in existing:
                continue
            self.files.append(p)
            existing.add(p)
            self._append_queue_row(p)
            added += 1
            if p.suffix.lower() == ".sdt" and self.save_converted_asc:
                to_convert.append(p)
        if added:
            self.log(f"已添加 {added} 份数据文件。")
            self.queue_count_lbl.setText(f"{len(self.files)} 项")
            self.queue_count_changed.emit(len(self.files))
            if self._active_path is None and self.files:
                self.queue_table.selectRow(0)
        if to_convert:
            self._run_optional_sdt_save_asc(to_convert)

    def _append_queue_row(self, path: Path) -> None:
        row = self.queue_table.rowCount()
        self.queue_table.insertRow(row)
        chk = QTableWidgetItem("")
        chk.setFlags(chk.flags() | Qt.ItemIsUserCheckable)
        chk.setCheckState(Qt.Checked)
        file_item = QTableWidgetItem(path.name)
        file_item.setData(Qt.UserRole, str(path))
        file_item.setToolTip(str(path))
        src_text = "SDT" if path.suffix.lower() == ".sdt" else "ASC"
        self.queue_table.setItem(row, 0, chk)
        self.queue_table.setItem(row, 1, file_item)
        self.queue_table.setItem(row, 2, QTableWidgetItem(src_text))
        self.queue_table.setItem(row, 3, QTableWidgetItem("就绪"))

    def _import_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "导入 SDT / ASC 文件", str(Path.cwd()),
            "PL 数据文件 (*.sdt *.asc);;SDT 文件 (*.sdt);;ASC 文件 (*.asc)",
        )
        if files:
            self.add_paths([Path(f) for f in files])

    def _import_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "导入目录", str(Path.cwd()))
        if folder:
            found = scan_supported_files(folder, include_mapping=self.sdt_options.include_mapping)
            if not found:
                self.log(f"目录中未发现匹配的 .sdt 或 .asc 文件：{folder}")
            else:
                self.add_paths(found)

    def _on_save_asc_toggled(self) -> None:
        self.save_converted_asc = self.save_asc_chk.isChecked()
        self.sdt_policy_label.setText(
            "当前策略：SDT 内存直通处理，并额外另存一份 ASC。"
            if self.save_converted_asc
            else "当前策略：SDT 内存直通解析，免生成中间 ASC。"
        )

    def _open_sdt_settings_dialog(self) -> None:
        dlg = MessageBoxBase(self.window())
        dlg.viewLayout.addWidget(SubtitleLabel("SDT 导入与 ASC 设置", dlg))
        form = QFormLayout()
        form.setSpacing(8)
        save_chk = CheckBox("导入 SDT 时额外另存 ASC 文件", dlg)
        save_chk.setChecked(self.save_converted_asc)
        form.addRow(save_chk)
        dir_edit = LineEdit(dlg)
        dir_edit.setText(str(self.sdt_options.output_dir or ""))
        dir_edit.setPlaceholderText("留空则保存在 SDT 同级目录")
        form.addRow("ASC 保存目录", dir_edit)
        bin_spin = SpinBox(dlg)
        bin_spin.setRange(0, 255)
        bin_spin.setValue(self.sdt_options.spatial_bin)
        form.addRow("空间合并窗口 (0 或奇数)", bin_spin)
        ov_chk = CheckBox("覆盖同名 ASC 文件", dlg)
        ov_chk.setChecked(self.sdt_options.overwrite)
        ph_chk = CheckBox("同时导出 photons ASC", dlg)
        ph_chk.setChecked(self.sdt_options.photons)
        mp_chk = CheckBox("包含 mapping 文件 (1024 ch)", dlg)
        mp_chk.setChecked(self.sdt_options.include_mapping)
        form.addRow(ov_chk)
        form.addRow(ph_chk)
        form.addRow(mp_chk)
        dlg.viewLayout.addLayout(form)
        dlg.yesButton.setText("保存设置")
        dlg.cancelButton.setText("取消")
        dlg.widget.setMinimumWidth(420)
        if dlg.exec():
            val = bin_spin.value()
            if val > 0 and val % 2 == 0:
                show_toast(self, "参数无效", "空间合并窗口须为 0 或正奇数。", level="warning")
                return
            self.save_converted_asc = save_chk.isChecked()
            self.save_asc_chk.setChecked(self.save_converted_asc)
            dtxt = dir_edit.text().strip()
            self.sdt_options = SdtOptions(
                output_dir=Path(dtxt) if dtxt else None,
                overwrite=ov_chk.isChecked(),
                spatial_bin=val,
                photons=ph_chk.isChecked(),
                include_mapping=mp_chk.isChecked(),
            )

    def _run_optional_sdt_save_asc(self, sdt_paths: list[Path]) -> None:
        thread = QThread(self)
        worker = SdtConvertWorker(sdt_paths, self.sdt_options)
        self._sdt_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.converted.connect(lambda src, dst: self.log(f"已另存 ASC：{src.name} -> {dst.name}"))
        worker.log.connect(self.log)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _choose_csv_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 CSV 输出目录", str(self.csv_directory))
        if folder:
            self.csv_directory = Path(folder)
            self.log(f"CSV 输出目录：{folder}")

    def _open_csv_dir(self) -> None:
        import webbrowser

        self.csv_directory.mkdir(parents=True, exist_ok=True)
        webbrowser.open(self.csv_directory.resolve().as_uri())

    def _remove_selected_rows(self) -> None:
        rows = sorted({idx.row() for idx in self.queue_table.selectionModel().selectedRows()}, reverse=True)
        for r in rows:
            item = self.queue_table.item(r, 1)
            if item is not None:
                p = Path(item.data(Qt.UserRole))
                self.files = [x for x in self.files if x != p]
                self.results.pop(p, None)
            self.queue_table.removeRow(r)
        self.queue_count_lbl.setText(f"{len(self.files)} 项")
        self.queue_count_changed.emit(len(self.files))
        if not self.files:
            self._active_path = None
            self.image_canvas.clear_plot()
            self.profile_canvas.clear_plot()

    def _clear_queue(self) -> None:
        self.files.clear()
        self.results.clear()
        self.queue_table.setRowCount(0)
        self._active_path = None
        self._current_frame = None
        self.queue_count_lbl.setText("0 项")
        self.queue_count_changed.emit(0)
        self.active_sample_pill.setText("未选择样品")
        self.image_canvas.clear_plot()
        self.profile_canvas.clear_plot()

    # -------------------- Preview & Interactive Scrubber --------------------
    def _config(self) -> BatchConfig:
        t_txt = self.preview_time_edit.text().strip()
        p_time = float(t_txt) if t_txt else self._active_peak_time_ns
        return BatchConfig(
            pixel_um=float(self.pixel_um_spin.value()),
            bin_pix2=int(self.bin_pix_spin.value()),
            step_ns=float(self.step_ns_spin.value()),
            length_ns=float(self.length_ns_spin.value()),
            preview_time_ns=p_time,
            output_dir=self.csv_directory,
            profile_axis="y" if self._preview_dir == "y" else "x",
            pre_peak_points=int(self.pre_peak_spin.value()),
            line=self.line_settings if self._preview_dir == "line" else None,
            track_time_peak=self.profile_track_peak_chk.isChecked(),
        )

    def _on_queue_selection_changed(self) -> None:
        rows = self.queue_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.queue_table.item(rows[0].row(), 1)
        if item is None:
            return
        path = Path(item.data(Qt.UserRole))
        if path == self._active_path:
            return
        self._active_path = path
        self.active_sample_pill.setText(path.stem.removesuffix(".sdt_binned_raw_data"))
        self._snap_peak_time()

    def _snap_peak_time(self) -> None:
        if self._active_path is None:
            return
        self._scrub_timer.stop()
        cfg = self._config()
        path = self._active_path
        cache_key = (path, cfg.bin_pix2, round(cfg.step_ns, 6), cfg.display_channel_offset)
        cached = self._peak_cache.get(cache_key)
        if cached is not None:
            self._load_gen += 1
            peak_t, peak_frame = cached
            self._apply_loaded_peak(path, peak_t, peak_frame, cfg)
            return

        plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
        if plat in ("offscreen", "minimal"):
            try:
                peak = find_peak_time_window(
                    path,
                    window_channels=1,
                    metric="max_pixel",
                    spatial_radius=max(0, cfg.bin_pix2 - 1),
                    time_step_ns=cfg.step_ns,
                    display_channel_offset=cfg.display_channel_offset,
                )
                peak_t = float(peak.display_time_ns)
                frame = BatchService(cfg).load_preview(path, peak_t)
                self._peak_cache[cache_key] = (peak_t, frame)
                self._apply_loaded_peak(path, peak_t, frame, cfg)
            except Exception as exc:
                self.log(f"峰值时刻检测失败 ({path.name})：{exc}")
            return

        self._load_gen += 1
        gen = self._load_gen
        self.load_status_lbl.setText(f"正在加载 {path.stem} 并定位峰值时刻...")
        self.load_progress_wrap.show()
        self.load_progress_bar.start()

        thread = QThread(self)
        worker = _PeakLoadWorker(gen, path, cfg)
        self._peak_thread = thread
        self._peak_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.loaded.connect(lambda g, p, pt, fr, ck=cache_key, c=cfg: self._on_peak_loaded(g, p, pt, fr, ck, c))
        worker.failed.connect(self._on_peak_failed)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_peak_loaded(
        self,
        gen: int,
        path: Path,
        peak_t: float,
        frame: PreviewFrame,
        cache_key: tuple[Path, int, float, int],
        cfg: BatchConfig,
    ) -> None:
        self._peak_cache[cache_key] = (peak_t, frame)
        if gen != self._load_gen or path != self._active_path:
            return
        self.load_progress_bar.stop()
        self.load_progress_wrap.hide()
        self._apply_loaded_peak(path, peak_t, frame, cfg)

    def _on_peak_failed(self, gen: int, path: Path, message: str) -> None:
        if gen == self._load_gen:
            self.load_progress_bar.stop()
            self.load_progress_wrap.hide()
        self.log(f"峰值时刻检测失败 ({path.name})：{message}")

    def _apply_loaded_peak(self, path: Path, peak_t: float, frame: PreviewFrame, cfg: BatchConfig) -> None:
        self._scrub_timer.stop()
        self.load_progress_bar.stop()
        self.load_progress_wrap.hide()
        self._active_peak_time_ns = peak_t
        self._syncing_slider = True
        try:
            min_tick = -int(self.pre_peak_spin.value())
            max_tick = max(20, int(round(self.length_ns_spin.value() / cfg.step_ns)))
            self.time_slider.setRange(min_tick, max_tick)
            self.time_slider.setValue(0)
        finally:
            self._syncing_slider = False
        self.time_slider.update()
        self.preview_time_edit.setText(f"{peak_t:.2f}")
        fkey = (path, round(peak_t, 4), cfg.bin_pix2, round(cfg.step_ns, 6))
        self._frame_cache[fkey] = frame
        self._apply_frame(frame, cfg, is_peak=True)
        self._schedule_background_prefetch(cfg)

    def _stop_prefetch(self) -> None:
        if self._prefetch_worker is not None:
            self._prefetch_worker.cancel()

    def _schedule_background_prefetch(self, cfg: BatchConfig) -> None:
        plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
        if plat in ("offscreen", "minimal"):
            return
        if self._prefetch_thread is not None or self._worker_thread is not None:
            return
        uncached = [
            p for p in self.files
            if p != self._active_path
            and (p, cfg.bin_pix2, round(cfg.step_ns, 6), cfg.display_channel_offset) not in self._peak_cache
        ]
        if not uncached:
            return
        thread = QThread(self)
        worker = _PrefetchPeakWorker(uncached, cfg)
        self._prefetch_thread = thread
        self._prefetch_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.prefetched.connect(self._on_prefetched_peak)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_prefetch_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_prefetched_peak(self, path: Path, peak_t: float, frame: PreviewFrame, cache_key: tuple) -> None:
        self._peak_cache[cache_key] = (peak_t, frame)
        fkey = (path, round(peak_t, 4), cache_key[1], cache_key[2])
        self._frame_cache[fkey] = frame
        while len(self._frame_cache) > 96:
            self._frame_cache.popitem(last=False)

    def _on_prefetch_finished(self) -> None:
        self._prefetch_thread = None
        self._prefetch_worker = None

    def _snap_peak_position(self) -> None:
        if self._current_frame is None:
            return
        self._cursor_x = self._current_frame.peak_x
        self._cursor_y = self._current_frame.peak_y
        self._update_cursor_readouts_and_draw()

    def _on_slider_changed(self, step_offset: int) -> None:
        if self._syncing_slider or self._active_path is None or self._active_peak_time_ns is None:
            return
        t_ns = self._active_peak_time_ns + step_offset * float(self.step_ns_spin.value())
        dt_rel = t_ns - self._active_peak_time_ns
        sign = "+" if dt_rel >= 0 else ""
        self.preview_time_edit.setText(f"{t_ns:.2f}")
        self.scrubber_readout.setText(f"{t_ns:.2f} ns ({sign}{dt_rel:.2f} ns)")
        self._pending_scrub_is_peak = (step_offset == 0)
        self._scrub_timer.start()

    def _flush_scrub_preview(self) -> None:
        self._refresh_current_frame(is_peak=self._pending_scrub_is_peak)

    def _apply_manual_preview_time(self) -> None:
        self._scrub_timer.stop()
        if self._active_peak_time_ns is not None:
            try:
                t_val = float(self.preview_time_edit.text().strip())
                step = max(1e-6, float(self.step_ns_spin.value()))
                offset = int(round((t_val - self._active_peak_time_ns) / step))
                clamped = min(max(offset, self.time_slider.minimum()), self.time_slider.maximum())
                self._syncing_slider = True
                try:
                    self.time_slider.setValue(clamped)
                finally:
                    self._syncing_slider = False
                self.time_slider.update()
            except ValueError:
                pass
        self._refresh_current_frame(is_peak=False)

    def _refresh_current_frame(self, *, is_peak: bool = False) -> None:
        if self._active_path is None:
            return
        cfg = self._config()
        t_key = round(float(cfg.preview_time_ns or 0.0), 4)
        fkey = (self._active_path, t_key, cfg.bin_pix2, round(cfg.step_ns, 6))
        frame = self._frame_cache.get(fkey)
        if frame is not None:
            self._frame_cache.move_to_end(fkey)
        else:
            try:
                frame = BatchService(cfg).load_preview(self._active_path, cfg.preview_time_ns)
            except Exception as exc:
                self.log(f"预览失败：{exc}")
                return
            self._frame_cache[fkey] = frame
            while len(self._frame_cache) > 96:
                self._frame_cache.popitem(last=False)
        self._apply_frame(frame, cfg, is_peak=is_peak)

    def _apply_frame(self, frame: PreviewFrame, cfg: BatchConfig, *, is_peak: bool = False) -> None:
        self._current_frame = frame
        if is_peak or self._active_peak_frame is None:
            self._active_peak_frame = frame
            self._cursor_x, self._cursor_y = frame.peak_x, frame.peak_y

        dt_rel = 0.0 if self._active_peak_time_ns is None else (frame.selected_time_ns - self._active_peak_time_ns)
        sign = "+" if dt_rel >= 0 else ""
        self.scrubber_readout.setText(f"{frame.selected_time_ns:.2f} ns ({sign}{dt_rel:.2f} ns)")
        self.matrix_spec_lbl.setText(
            f"矩阵：{frame.width_pixels} × {frame.height_pixels} × {frame.time_channels} 通道 · "
            f"空间合并 Bin {cfg.bin_pix2} px · 像素标定 {cfg.pixel_um} µm"
        )
        self._update_cursor_readouts_and_draw()

    def _on_cmap_changed(self, idx: int) -> None:
        self.image_canvas.set_colormap(["emerald", "viridis", "inferno"][max(0, idx)])

    def _on_canvas_cursor_moved(self, x: int, y: int, z: int) -> None:
        self._cursor_x, self._cursor_y = x, y
        self._update_cursor_readouts_and_draw()

    def _apply_manual_cursor(self) -> None:
        if self._current_frame is None:
            return
        try:
            self._cursor_x = min(max(int(self.cursor_x_edit.text()), 0), self._current_frame.width_pixels - 1)
            self._cursor_y = min(max(int(self.cursor_y_edit.text()), 0), self._current_frame.height_pixels - 1)
        except ValueError:
            return
        self._update_cursor_readouts_and_draw()

    def _set_profile_direction(self, direction: str) -> None:
        self._preview_dir = direction
        for k, b in self.pdir_buttons.items():
            b.setChecked(k == direction)
        for k, b in self.edir_buttons.items():
            b.setChecked(k == direction)
        apply_toggle_accent(self._seg_buttons)
        self.open_oblique_btn.setVisible(direction == "line")
        if direction != "line" and self.right_top_stack.currentIndex() == 1:
            self._set_oblique_panel_visible(False)
        self.track_status_pill.setVisible(self.profile_track_peak_chk.isChecked())
        self._update_cursor_readouts_and_draw()

    def _set_oblique_panel_visible(self, show: bool) -> None:
        self.right_top_stack.setCurrentIndex(1 if show else 0)
        self.open_oblique_btn.blockSignals(True)
        self.open_oblique_btn.setChecked(show)
        self.open_oblique_btn.blockSignals(False)
        apply_toggle_accent(self._seg_buttons)

    def _open_oblique_panel(self) -> None:
        show = self.right_top_stack.currentIndex() != 1
        if show and self._preview_dir != "line":
            self._set_profile_direction("line")
        self._set_oblique_panel_visible(show)

    def _set_line_mode(self, mode: str) -> None:
        self._line_mode = mode
        self.btn_lmode_seg.setChecked(mode == "segment")
        self.btn_lmode_inf.setChecked(mode == "infinite")
        self.seg_panel.setVisible(mode == "segment")
        self.inf_panel.setVisible(mode == "infinite")
        apply_toggle_accent(self._seg_buttons)
        self._sync_line_from_inputs()

    def _apply_slope_preset(self, slope_str: str) -> None:
        self.slope_edit.setText(slope_str)
        self._sync_line_from_inputs()

    def _on_fixed_len_toggled(self) -> None:
        self.fixed_len_spin.setEnabled(self.fixed_len_chk.isChecked())
        self._sync_line_from_inputs()

    def _on_canvas_line_dragged(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self._line_mode = "segment"
        self.btn_lmode_seg.setChecked(True)
        self.seg_panel.show()
        self.inf_panel.hide()
        for sp, val in ((self.lx1_spin, x1), (self.ly1_spin, y1), (self.lx2_spin, x2), (self.ly2_spin, y2)):
            sp.blockSignals(True)
            sp.setValue(val)
            sp.blockSignals(False)
        self.line_settings = replace(
            self.line_settings,
            endpoints=(x1, y1, x2, y2),
            through_peak=False,
            length_um=None,
            extend_to_boundary=self.extend_boundary_chk.isChecked(),
        )
        self._update_cursor_readouts_and_draw()

    def _on_profile_track_toggled(self) -> None:
        self._sync_line_from_inputs()

    def _sync_line_from_inputs(self) -> None:
        width_px = int(self.line_width_spin.value())
        full = self.line_export_mode_combo.currentIndex() == 1
        track = self.profile_track_peak_chk.isChecked()
        self.track_status_pill.setVisible(track)

        if self._line_mode == "segment":
            pts = (
                float(self.lx1_spin.value()),
                float(self.ly1_spin.value()),
                float(self.lx2_spin.value()),
                float(self.ly2_spin.value()),
            )
            if pts[:2] == pts[2:]:
                return
            self.line_settings = LineProfile(
                endpoints=pts,
                width=width_px,
                full=full,
                extend_to_boundary=self.extend_boundary_chk.isChecked(),
                track_time_peak=track,
            )
        else:
            raw_k = self.slope_edit.text().strip().lower()
            vertical = raw_k in ("∞", "inf", "+inf", "垂直", "竖直")
            try:
                slope_v = 0.0 if vertical else float(raw_k)
            except ValueError:
                return
            self.intercept_spin.setEnabled(not self.through_peak_chk.isChecked())
            self.line_settings = LineProfile(
                endpoints=None,
                slope=slope_v,
                intercept=float(self.intercept_spin.value()),
                through_peak=self.through_peak_chk.isChecked(),
                vertical=vertical,
                length_um=float(self.fixed_len_spin.value()) if self.fixed_len_chk.isChecked() else None,
                width=width_px,
                full=full,
                track_time_peak=track,
            )
        self._update_cursor_readouts_and_draw()

    def _update_cursor_readouts_and_draw(self) -> None:
        if self._current_frame is None:
            return
        frame = self._current_frame
        track = self.profile_track_peak_chk.isChecked()
        self.track_status_pill.setVisible(track)

        static_peak = (
            (self._active_peak_frame.peak_x, self._active_peak_frame.peak_y)
            if self._active_peak_frame is not None
            else (frame.peak_x, frame.peak_y)
        )
        draw_x = frame.peak_x if (track and self._preview_dir in ("x", "y")) else self._cursor_x
        draw_y = frame.peak_y if (track and self._preview_dir in ("x", "y")) else self._cursor_y
        z = int(frame.image[draw_y, draw_x])
        for ed, val in ((self.cursor_x_edit, str(draw_x)), (self.cursor_y_edit, str(draw_y)), (self.cursor_z_edit, str(z))):
            ed.blockSignals(True)
            ed.setText(val)
            ed.blockSignals(False)

        line_overlay = None
        if self._preview_dir == "line":
            try:
                _, _, xy = self.line_settings.grid_for_frame(
                    frame.image.shape, static_peak, (frame.peak_x, frame.peak_y), float(self.pixel_um_spin.value())
                )
                corners = xy[[0, 0, -1, -1], [0, -1, -1, 0]]
                center = xy[[0, -1]].mean(axis=1)
                tracked_pt = (frame.peak_x, frame.peak_y) if self.line_settings.track_time_peak else None
                line_overlay = (corners, center, tracked_pt)
            except ValueError:
                line_overlay = None

        self.image_canvas.set_frame(frame, cursor_xy=(draw_x, draw_y), line_overlay=line_overlay)
        self._redraw_profile()

    def _redraw_profile(self) -> None:
        if self._current_frame is None:
            return
        frame = self._current_frame
        px_um = float(self.pixel_um_spin.value())
        show_env = self.show_env_chk.isChecked()
        track = self.profile_track_peak_chk.isChecked()
        static_peak = (
            (self._active_peak_frame.peak_x, self._active_peak_frame.peak_y)
            if self._active_peak_frame is not None
            else (frame.peak_x, frame.peak_y)
        )

        if self._preview_dir == "line":
            try:
                dist, _, xy = self.line_settings.grid_for_frame(
                    frame.image.shape, static_peak, (frame.peak_x, frame.peak_y), px_um
                )
                vals = self.line_settings.average(self.line_settings.sample(frame.image, xy))
                ref_vals = None
                if self._active_peak_frame is not None and self._active_peak_frame is not frame:
                    _, _, base_xy = self.line_settings.grid(self._active_peak_frame.image.shape, static_peak, px_um)
                    ref_vals = self.line_settings.average(self.line_settings.sample(self._active_peak_frame.image, base_xy))
            except ValueError as exc:
                self.profile_canvas.clear_plot(str(exc))
                return
            sigma = self.profile_canvas.draw_profile(
                dist, vals,
                title=f"斜向剖面 · {frame.selected_time_ns:.2f} ns",
                xlabel="沿线距离 (µm)", is_oblique=True, ref_y=ref_vals, show_envelope=show_env,
            )
            eff_x, eff_y = (frame.peak_x, frame.peak_y) if track else (self._cursor_x, self._cursor_y)
        elif self._preview_dir == "x":
            eff_x = frame.peak_x if track else self._cursor_x
            eff_y = frame.peak_y if track else self._cursor_y
            ref_y_idx = static_peak[1] if track else self._cursor_y
            x_um = np.arange(frame.width_pixels, dtype=float) * px_um
            vals = np.asarray(frame.image[eff_y, :], dtype=float)
            ref_vals = (
                np.asarray(self._active_peak_frame.image[ref_y_idx, :], dtype=float)
                if self._active_peak_frame is not None and self._active_peak_frame is not frame else None
            )
            sigma = self.profile_canvas.draw_profile(
                x_um, vals, title=f"X 剖面 (Y={eff_y}) · {frame.selected_time_ns:.2f} ns",
                ref_y=ref_vals, show_envelope=show_env, cursor_um=eff_x * px_um,
            )
        else:
            eff_x = frame.peak_x if track else self._cursor_x
            eff_y = frame.peak_y if track else self._cursor_y
            ref_x_idx = static_peak[0] if track else self._cursor_x
            x_um = np.arange(frame.height_pixels, dtype=float) * px_um
            vals = np.asarray(frame.image[:, eff_x], dtype=float)
            ref_vals = (
                np.asarray(self._active_peak_frame.image[:, ref_x_idx], dtype=float)
                if self._active_peak_frame is not None and self._active_peak_frame is not frame else None
            )
            sigma = self.profile_canvas.draw_profile(
                x_um, vals, title=f"Y 剖面 (X={eff_x}) · {frame.selected_time_ns:.2f} ns",
                ref_y=ref_vals, show_envelope=show_env, cursor_um=eff_y * px_um,
            )

        z = int(frame.image[eff_y, eff_x])
        w_txt = f" · 估算高斯宽 w ≈ {sigma:.3f} µm (FWHM ≈ {sigma * 2.3548:.3f} µm)" if sigma else ""
        self.profile_footer_lbl.setText(
            f"光标 X = {eff_x}, Y = {eff_y} · 预览时刻 {frame.selected_time_ns:.2f} ns · 强度 {z}{w_txt}"
        )

    # -------------------- Batch & 2D Export --------------------
    def _export_2d_intensity(self) -> None:
        if self._active_path is None:
            return
        s_txt = self.int_start_edit.text().strip()
        if not s_txt:
            show_toast(self, "缺少时刻", "请输入二维强度导出的起始时刻 (ns)。", level="warning")
            return
        try:
            start_ns = float(s_txt)
            end_ns = float(self.int_end_edit.text().strip()) if self.int_end_edit.text().strip() else None
            step_ns = float(self.int_step_edit.text().strip()) if self.int_step_edit.text().strip() else None
            if step_ns is not None and step_ns <= 0:
                raise ValueError("步长必须大于 0")
        except ValueError:
            show_toast(self, "格式无效", "时刻与步长必须为有效数值。", level="warning")
            return
        out, _ = QFileDialog.getSaveFileName(
            self, "导出二维强度 CSV", str(self.csv_directory / f"{self._active_path.stem}_2d_intensity.csv"), "CSV 文件 (*.csv)"
        )
        if not out:
            return
        try:
            exported = BatchService(self._config()).export_intensity_range(
                self._active_path, Path(out), start_ns=start_ns, end_ns=end_ns, step_ns=step_ns
            )
            self.log(f"已导出 {len(exported)} 份二维强度矩阵 CSV。")
        except Exception as exc:
            self.log(f"二维强度导出失败：{exc}")

    def _checked_queue_files(self) -> list[Path]:
        chosen: list[Path] = []
        for r in range(self.queue_table.rowCount()):
            chk = self.queue_table.item(r, 0)
            fitem = self.queue_table.item(r, 1)
            if chk is not None and fitem is not None and chk.checkState() == Qt.Checked:
                chosen.append(Path(fitem.data(Qt.UserRole)))
        return chosen

    def _start_batch_export(self) -> None:
        targets = self._checked_queue_files()
        if not targets:
            show_toast(self, "无勾选文件", "请在批处理队列中勾选至少一份样品文件。", level="warning")
            return
        if self._worker_thread is not None:
            return
        self._stop_prefetch()
        self.results.clear()
        cfg = self._config()
        self.toast_bar.hide()
        self._batch_total = len(targets)
        self._batch_done = 0
        self.batch_banner_title.setText(f"批量导出已启动：共 {self._batch_total} 份样品 · 准备处理 {targets[0].name}")
        self.batch_progress_bar.setValue(0)
        self.batch_banner.show()
        self._set_running(True)
        thread = self._worker_thread = QThread(self)
        worker = self._worker = BatchWorker(targets, cfg)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_batch_progress)
        worker.log.connect(self.log)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_batch_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _stop_batch_export(self) -> None:
        if self._worker is not None:
            self._worker.cancel()

    def _set_running(self, running: bool) -> None:
        self.start_batch_btn.setEnabled(not running)
        self.stop_batch_btn.setEnabled(running)
        self.import_files_btn.setEnabled(not running)
        self.import_dir_btn.setEnabled(not running)

    def _on_batch_progress(self, res: BatchResult) -> None:
        self.results[res.input_path] = res
        if res.status == BatchItemStatus.RUNNING:
            self.batch_banner_title.setText(
                f"批量导出进行中 ({self._batch_done}/{self._batch_total})：正在处理 {res.input_path.name}..."
            )
        elif res.status in (BatchItemStatus.DONE, BatchItemStatus.ERROR, BatchItemStatus.CANCELLED):
            self._batch_done += 1
            pct = int(round(100.0 * self._batch_done / max(1, self._batch_total)))
            self.batch_progress_bar.setValue(min(100, pct))
            self.batch_banner_title.setText(
                f"批量导出进行中 ({self._batch_done}/{self._batch_total} · {pct}%)：已完成 {res.input_path.name}"
            )
        for r in range(self.queue_table.rowCount()):
            fitem = self.queue_table.item(r, 1)
            if fitem is not None and Path(fitem.data(Qt.UserRole)) == res.input_path:
                status_map = {
                    BatchItemStatus.RUNNING: "导出中",
                    BatchItemStatus.DONE: "已完成",
                    BatchItemStatus.ERROR: "失败",
                    BatchItemStatus.CANCELLED: "已取消",
                }
                self.queue_table.setItem(r, 3, QTableWidgetItem(status_map.get(res.status, "就绪")))
                break

    def _on_batch_finished(self) -> None:
        self._worker_thread = None
        self._worker = None
        self.batch_banner.hide()
        self._set_running(False)
        exported_csvs = [
            r.output_path for r in self.results.values()
            if r.status == BatchItemStatus.DONE and r.output_path is not None and r.output_path.is_file()
        ]
        if exported_csvs:
            self.toast_label.setText(f"批量导出完成：已生成 {len(exported_csvs)} 份剖面 CSV 文件。")
            self.toast_bar.show()
            self.batch_exported.emit(exported_csvs)
        self.log(f"批处理完成：成功导出 {len(exported_csvs)} 份剖面 CSV。")
