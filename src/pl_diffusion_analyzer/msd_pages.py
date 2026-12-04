"""Page 2 (Export Results) and Page 3 (Origin-Grade MSD Analysis) for PL Diffusion Analyzer."""

from __future__ import annotations

import csv
import json
import math
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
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
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ColorDialog,
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    LineEdit,
    MessageBoxBase,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TogglePushButton,
    ToolButton,
    TransparentToolButton,
    qconfig,
)

from .msd import (
    INTERVAL_STYLES,
    MODELS,
    ORIGIN_PALETTES,
    ORIGIN_SYMBOL_SETS,
    LinearFitInterval,
    MsdSeries,
    fit_linear_interval,
    fit_profiles,
    read_profile_csv,
    render_msd_axes,
    sample_display_name,
    style_for_series,
)
from .theme import PresetColorDialog, apply_toggle_accent, card_qss, current_palette, install_safe_column_resize, show_toast


def _symbol_glyph(marker: str, hollow: bool) -> str:
    table = {
        "s": "□" if hollow else "■",
        "o": "○" if hollow else "●",
        "^": "△" if hollow else "▲",
        "v": "▽" if hollow else "▼",
        "D": "◇" if hollow else "◆",
        "p": "⬠" if hollow else "⬟",
        "*": "☆" if hollow else "★",
        "+": "+",
        "x": "×",
    }
    return table.get(marker, "○" if hollow else "●")


class ExportResultsPage(QWidget):
    """Step 2: Inspect exported profile CSVs with presets + custom controls, then send to MSD."""

    send_to_msd = Signal(list)
    back_requested = Signal()
    export_count_changed = Signal(int)

    def __init__(self, chart_font: str = "Microsoft YaHei", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chart_font = chart_font
        self._csv_paths: list[Path] = []
        self._cache: dict[Path, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
        self._active_path: Path | None = None
        self._default_export_dir: Path | None = None
        self._cards: list[SimpleCardWidget] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 12)
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(6)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter)

        # Left card: CSV list
        left_card, l_lay = self._make_card("本次生成的剖面 CSV 清单")
        self.left_card = left_card
        top_bar = QHBoxLayout()
        self.import_csv_btn = PushButton("导入外部 CSV")
        self.import_csv_btn.setIcon(FluentIcon.FOLDER_ADD)
        self.open_dir_btn = PushButton("打开导出目录")
        self.open_dir_btn.setIcon(FluentIcon.FOLDER)
        self.back_btn = PushButton("返回预览与导出")
        self.back_btn.setIcon(FluentIcon.LEFT_ARROW)
        self.send_msd_btn = PrimaryPushButton("送入 MSD 分析 (0)")
        self.send_msd_btn.setIcon(FluentIcon.RIGHT_ARROW)
        self.send_msd_btn.setEnabled(False)
        top_bar.addWidget(self.import_csv_btn)
        top_bar.addWidget(self.open_dir_btn)
        top_bar.addStretch(1)
        top_bar.addWidget(self.back_btn)
        top_bar.addWidget(self.send_msd_btn)
        l_lay.addLayout(top_bar)

        self.table = TableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["选中", "样品名称", "CSV 文件", "时间列", "空间点数"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 48)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 260)
        self.table.setColumnWidth(3, 66)
        self.table.setColumnWidth(4, 74)
        hdr.setStretchLastSection(True)
        install_safe_column_resize(self.table, [44, 88, 140, 56, 64])
        l_lay.addWidget(self.table, 1)

        bot = QHBoxLayout()
        self.select_all_chk = CheckBox("全选")
        self.select_all_chk.setChecked(True)
        self.remove_btn = PushButton("移除选中")
        self.remove_btn.setIcon(FluentIcon.DELETE)
        self.summary_lbl = CaptionLabel("当前暂无导出 CSV。")
        bot.addWidget(self.select_all_chk)
        bot.addWidget(self.remove_btn)
        bot.addStretch(1)
        bot.addWidget(self.summary_lbl)
        l_lay.addLayout(bot)
        splitter.addWidget(left_card)

        # Right column: vertical splitter between Multi-Time Plot & CSV Matrix Preview
        right_vsplit = QSplitter(Qt.Vertical)
        right_vsplit.setHandleWidth(6)
        right_vsplit.setChildrenCollapsible(False)

        pv_card, pv_lay = self._make_card("多时刻剖面预览与自定义显示")
        self.pv_card = pv_card
        pv_card.setMinimumHeight(250)
        ctrl_frame = QFrame()
        ctrl_frame.setObjectName("subPanel")
        grid = QGridLayout(ctrl_frame)
        grid.setContentsMargins(9, 8, 9, 8)
        grid.setSpacing(6)

        self.preset_combo = ComboBox()
        self.preset_combo.addItems([
            "标准全程 (0, 0.5, 1.5, 3.0, 4.5 ns)",
            "早期快扩散 (0, 0.1, 0.25, 0.5, 1.0 ns)",
            "含峰前基线 (-0.2, 0, 0.5, 2.0, 4.0 ns)",
            "自定义时刻序列",
        ])
        self.ymode_combo = ComboBox()
        self.ymode_combo.addItems(["归一化峰高 (0–1)", "原始光子计数 (cts)", "对数强度 (Log10)"])
        self.times_edit = LineEdit()
        self.times_edit.setText("0, 0.5, 1.5, 3.0, 4.5")
        self.xmin_edit = LineEdit()
        self.xmin_edit.setPlaceholderText("起始 µm")
        self.xmin_edit.setFixedWidth(72)
        self.xmax_edit = LineEdit()
        self.xmax_edit.setPlaceholderText("结束 µm")
        self.xmax_edit.setFixedWidth(72)
        self.apply_btn = PrimaryPushButton("应用显示")

        grid.addWidget(CaptionLabel("时刻预设"), 0, 0)
        grid.addWidget(self.preset_combo, 0, 1)
        grid.addWidget(CaptionLabel("纵轴方式"), 0, 2)
        grid.addWidget(self.ymode_combo, 0, 3)
        grid.addWidget(CaptionLabel("显示时刻"), 1, 0)
        grid.addWidget(self.times_edit, 1, 1)
        rng_row = QHBoxLayout()
        rng_row.setContentsMargins(0, 0, 0, 0)
        rng_row.setSpacing(4)
        rng_row.addWidget(self.xmin_edit)
        rng_row.addWidget(self.xmax_edit)
        rng_row.addWidget(self.apply_btn)
        grid.addWidget(CaptionLabel("空间范围"), 1, 2)
        grid.addLayout(rng_row, 1, 3)
        pv_lay.addWidget(ctrl_frame)

        self.figure = Figure(figsize=(5.6, 3.0), constrained_layout=True)
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.canvas.setMinimumHeight(180)
        pv_lay.addWidget(self.canvas, 1)
        right_vsplit.addWidget(pv_card)

        mat_card, mat_lay = self._make_card("CSV 数值抽样预览")
        self.mat_card = mat_card
        mat_card.setMinimumHeight(165)
        mat_ctrl = QHBoxLayout()
        mat_ctrl.addWidget(CaptionLabel("起始行"))
        self.row_start_spin = SpinBox()
        self.row_start_spin.setRange(0, 2000)
        self.row_start_spin.setValue(0)
        mat_ctrl.addWidget(self.row_start_spin)
        mat_ctrl.addWidget(CaptionLabel("显示行数"))
        self.row_count_spin = SpinBox()
        self.row_count_spin.setRange(5, 100)
        self.row_count_spin.setValue(14)
        mat_ctrl.addWidget(self.row_count_spin)
        mat_ctrl.addStretch(1)
        mat_lay.addLayout(mat_ctrl)

        self.matrix_table = TableWidget()
        self.matrix_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.matrix_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.matrix_table.setMinimumHeight(90)
        mat_lay.addWidget(self.matrix_table, 1)
        right_vsplit.addWidget(mat_card)
        right_vsplit.setStretchFactor(0, 3)
        right_vsplit.setStretchFactor(1, 2)
        right_vsplit.setSizes([450, 270])

        splitter.addWidget(right_vsplit)
        splitter.setSizes([660, 620])

        self.import_csv_btn.clicked.connect(self._import_external)
        self.open_dir_btn.clicked.connect(self._open_export_dir)
        self.back_btn.clicked.connect(self.back_requested.emit)
        self.send_msd_btn.clicked.connect(self._emit_selected)
        self.select_all_chk.stateChanged.connect(self._toggle_all)
        self.remove_btn.clicked.connect(self._remove_selected)
        self.table.itemSelectionChanged.connect(self._on_sel_changed)
        self.table.itemChanged.connect(self._update_summary)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.ymode_combo.currentIndexChanged.connect(self._redraw)
        self.apply_btn.clicked.connect(self._redraw)
        self.row_start_spin.valueChanged.connect(lambda _: self._redraw())
        self.row_count_spin.valueChanged.connect(lambda _: self._redraw())

        self.refresh_theme()
        self._redraw()

    def _make_card(self, title: str) -> tuple[SimpleCardWidget, QVBoxLayout]:
        card = SimpleCardWidget()
        self._cards.append(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(13, 11, 13, 12)
        lay.setSpacing(8)
        lbl = StrongBodyLabel(title)
        lbl.setStyleSheet("font-size: 14px; font-weight: 700;")
        lay.addWidget(lbl)
        return card, lay

    def refresh_theme(self) -> None:
        pal = current_palette(qconfig.theme)
        for c in self._cards:
            c.setStyleSheet(card_qss(pal))
        self._redraw()

    def set_default_export_dir(self, folder: Path | None) -> None:
        self._default_export_dir = Path(folder) if folder is not None else None

    def _open_export_dir(self) -> None:
        target_dir: Path | None = None
        if self._active_path is not None and self._active_path.parent.exists():
            target_dir = self._active_path.parent
        elif self._csv_paths and self._csv_paths[0].parent.exists():
            target_dir = self._csv_paths[0].parent
        elif self._default_export_dir is not None and self._default_export_dir.exists():
            target_dir = self._default_export_dir
        if target_dir is None:
            show_toast(self, "暂无导出目录", "请先执行批量导出或导入 CSV 文件。", level="info")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_dir)))

    def set_exported_files(self, paths: list[Path], *, append: bool = False) -> None:
        if not append:
            self._csv_paths = []
            self._cache.clear()
        existing = {p.resolve() for p in self._csv_paths}
        for p in paths:
            rp = Path(p).resolve()
            if rp.is_file() and rp not in existing:
                self._csv_paths.append(rp)
                existing.add(rp)
        self._rebuild_table()

    def add_csv_files(self, paths: list[Path]) -> None:
        self.set_exported_files(paths, append=True)

    def checked_files(self) -> list[Path]:
        out: list[Path] = []
        for r in range(self.table.rowCount()):
            chk = self.table.item(r, 0)
            fitem = self.table.item(r, 2)
            if chk is not None and fitem is not None and chk.checkState() == Qt.Checked:
                out.append(Path(fitem.data(Qt.UserRole)))
        return out

    def _import_external(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "导入剖面 CSV", str(Path.cwd()), "CSV 文件 (*.csv);;所有文件 (*)"
        )
        if files:
            self.set_exported_files([Path(f) for f in files], append=True)

    def _load(self, p: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if p not in self._cache:
            self._cache[p] = read_profile_csv(p)
        return self._cache[p]

    def _rebuild_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for p in self._csv_paths:
            r = self.table.rowCount()
            self.table.insertRow(r)
            nt, nx = "-", "-"
            try:
                x, times, _ = self._load(p)
                nt, nx = str(len(times)), str(len(x))
            except Exception:
                pass
            chk = QTableWidgetItem("")
            chk.setFlags(chk.flags() | Qt.ItemIsUserCheckable)
            chk.setCheckState(Qt.Checked)
            fitem = QTableWidgetItem(p.name)
            fitem.setData(Qt.UserRole, str(p))
            fitem.setToolTip(str(p))
            self.table.setItem(r, 0, chk)
            self.table.setItem(r, 1, QTableWidgetItem(sample_display_name(p)))
            self.table.setItem(r, 2, fitem)
            self.table.setItem(r, 3, QTableWidgetItem(nt))
            self.table.setItem(r, 4, QTableWidgetItem(nx))
        self.table.blockSignals(False)
        if self._csv_paths:
            self.table.selectRow(0)
            self._active_path = self._csv_paths[0]
        else:
            self._active_path = None
        self.export_count_changed.emit(len(self._csv_paths))
        self._update_summary()
        self._redraw()

    def _toggle_all(self, st: int) -> None:
        val = Qt.Checked if st == Qt.Checked.value else Qt.Unchecked
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it is not None:
                it.setCheckState(val)
        self.table.blockSignals(False)
        self._update_summary()

    def _remove_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()}, reverse=True)
        for r in rows:
            it = self.table.item(r, 2)
            if it is not None:
                p = Path(it.data(Qt.UserRole))
                self._csv_paths = [x for x in self._csv_paths if x != p]
                self._cache.pop(p, None)
        self._rebuild_table()

    def _update_summary(self) -> None:
        chosen = self.checked_files()
        self.summary_lbl.setText(f"已选 {len(chosen)} / {len(self._csv_paths)} 份剖面 CSV")
        self.send_msd_btn.setText(f"送入 MSD 分析 ({len(chosen)})")
        self.send_msd_btn.setEnabled(len(chosen) > 0)

    def _emit_selected(self) -> None:
        chosen = self.checked_files()
        if chosen:
            self.send_to_msd.emit(chosen)

    def _on_sel_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        it = self.table.item(rows[0].row(), 2)
        if it is not None:
            self._active_path = Path(it.data(Qt.UserRole))
            self._redraw()

    def _on_preset_changed(self, idx: int) -> None:
        presets = [
            "0, 0.5, 1.5, 3.0, 4.5",
            "0, 0.1, 0.25, 0.5, 1.0",
            "-0.2, 0, 0.5, 2.0, 4.0",
        ]
        if 0 <= idx < len(presets):
            self.times_edit.setText(presets[idx])
            self._redraw()

    def _parse_times(self) -> list[float]:
        out: list[float] = []
        for tok in self.times_edit.text().replace("，", ",").split(","):
            s = tok.strip()
            if not s:
                continue
            try:
                v = float(s)
                if math.isfinite(v):
                    out.append(v)
            except ValueError:
                pass
        return out or [0.0, 0.5, 1.5, 3.0]

    def _redraw(self) -> None:
        pal = current_palette(qconfig.theme)
        self.canvas.setAttribute(Qt.WA_TranslucentBackground, False)
        self.canvas.setStyleSheet(f"background-color: {pal.canvas_bg};")
        self.figure.clear()
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(pal.canvas_bg)

        if self._active_path is None or not self._active_path.exists():
            ax.set_axis_off()
            ax.text(
                0.5, 0.5, "请选择或导入剖面 CSV 以核查多时刻演化",
                transform=ax.transAxes, ha="center", va="center",
                fontfamily=self._chart_font, color=pal.caption, fontsize=10.5,
            )
            self.canvas.draw_idle()
            self.matrix_table.setRowCount(0)
            return

        try:
            x, times, profiles = self._load(self._active_path)
        except Exception as exc:
            ax.set_title(f"CSV 解析失败：{exc}", fontfamily=self._chart_font, color=pal.canvas_fg)
            self.canvas.draw_idle()
            return

        req = self._parse_times()
        ymode = self.ymode_combo.currentIndex()
        colors = ORIGIN_PALETTES["origin_npg"][1]
        cols: list[int] = []
        for idx, tt in enumerate(req[:8]):
            ci = int(np.argmin(np.abs(times - tt)))
            if ci in cols:
                continue
            cols.append(ci)
            y = np.asarray(profiles[:, ci], dtype=float)
            if ymode == 0:
                pk = float(np.nanmax(y)) if np.isfinite(y).any() else 1.0
                yp = y / pk if pk > 0 else y
            elif ymode == 2:
                yp = np.log10(np.clip(y, 1.0, None))
            else:
                yp = y
            ax.plot(x, yp, color=colors[idx % len(colors)], linewidth=1.7, label=f"{times[ci]:g} ns")

        try:
            if self.xmin_edit.text().strip():
                ax.set_xlim(left=float(self.xmin_edit.text().strip()))
            if self.xmax_edit.text().strip():
                ax.set_xlim(right=float(self.xmax_edit.text().strip()))
        except ValueError:
            pass

        ylabel = ["归一化强度", "光子计数 (cts)", "Log10(cts)"][ymode]
        ax.set_title(f"{sample_display_name(self._active_path)} 多时刻剖面演化", fontfamily=self._chart_font, color=pal.canvas_fg, fontweight="bold")
        ax.set_xlabel("空间坐标 (µm)", fontfamily=self._chart_font, color=pal.canvas_fg)
        ax.set_ylabel(ylabel, fontfamily=self._chart_font, color=pal.canvas_fg)
        ax.tick_params(colors=pal.canvas_fg)
        for sp in ax.spines.values():
            sp.set_color(pal.canvas_spine)
        ax.grid(True, color=pal.canvas_grid, alpha=0.55)
        leg = ax.legend(fontsize=8, frameon=False)
        for txt in leg.get_texts():
            txt.set_color(pal.canvas_fg)
        self.canvas.draw_idle()

        show_cols = cols[:7] if cols else list(range(min(7, len(times))))
        self.matrix_table.setColumnCount(1 + len(show_cols))
        self.matrix_table.setHorizontalHeaderLabels(["坐标 (µm)", *[f"{times[c]:g} ns" for c in show_cols]])
        r0 = min(max(0, self.row_start_spin.value()), max(0, len(x) - 1))
        r1 = min(len(x), r0 + self.row_count_spin.value())
        self.matrix_table.setRowCount(r1 - r0)
        for ro, ri in enumerate(range(r0, r1)):
            self.matrix_table.setItem(ro, 0, QTableWidgetItem(f"{x[ri]:.4g}"))
            for co, ci in enumerate(show_cols):
                v = profiles[ri, ci]
                self.matrix_table.setItem(ro, co + 1, QTableWidgetItem("" if not np.isfinite(v) else f"{v:.4g}"))


class MsdFitWorker(QObject):
    """Background thread worker calling OriginPro NLFit with pause/cancel and throttled progress."""

    series_ready = Signal(object)
    progress = Signal(object, int, int)
    error = Signal(object, str)
    finished = Signal()

    def __init__(self, paths: list[Path], model_name: str) -> None:
        super().__init__()
        self._paths = paths
        self._model = model_name
        self._paused = threading.Event()
        self._cancelled = threading.Event()
        self._last_emit = 0.0

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def cancel(self) -> None:
        self._cancelled.set()
        self._paused.clear()

    def _emit_throttled_progress(self, path: Path, done: int, total: int) -> None:
        now = time.monotonic()
        if done == 0 or done >= total or (now - self._last_emit) >= 0.12:
            self._last_emit = now
            self.progress.emit(path, done, total)

    @Slot()
    def run(self) -> None:
        try:
            fit_profiles(
                self._paths,
                self._model,
                on_series=self.series_ready.emit,
                on_error=self.error.emit,
                on_progress=self._emit_throttled_progress,
                is_paused=self._paused.is_set,
                is_cancelled=self._cancelled.is_set,
            )
        except Exception as exc:
            self.error.emit(self._paths[0] if self._paths else Path("."), str(exc))
        finally:
            self.finished.emit()


class _CurveStyleDialog(MessageBoxBase):
    """WinUI 3 MessageBoxBase per-curve color, symbol, hollow, and visibility editor."""

    def __init__(
        self,
        paths: list[Path],
        visible_paths: set[Path],
        palette_key: str,
        symbol_key: str,
        overrides: dict[Path, tuple[str, str, bool]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._paths = paths
        self._visible = set(visible_paths)
        self._overrides = dict(overrides)
        self._palette_key = palette_key
        self._symbol_key = symbol_key
        self._markers = [("s", "■ 方形"), ("o", "● 圆形"), ("^", "▲ 上三角"), ("v", "▼ 下三角"), ("D", "◆ 菱形"), ("*", "★ 星形"), ("+", "+ 十字")]
        self._rows: list[tuple[Path, CheckBox, PushButton, ComboBox, CheckBox, list[str]]] = []

        head_row = QHBoxLayout()
        head_row.addWidget(SubtitleLabel("曲线颜色与样式管理", self))
        head_row.addStretch(1)
        reset_btn = PushButton("恢复默认配色", self)
        reset_btn.setIcon(FluentIcon.SYNC)
        reset_btn.clicked.connect(self._reset_all)
        head_row.addWidget(reset_btn)
        self.viewLayout.addLayout(head_row)
        self.viewLayout.addWidget(CaptionLabel("为任意样品独立设置颜色、几何符号、空心样式及显隐状态", self))

        pal = current_palette(qconfig.theme)
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMinimumWidth(480)
        scroll.setMaximumHeight(340)
        host = QWidget()
        host.setObjectName("transparentHost")
        host.setStyleSheet(
            f"QWidget#transparentHost {{ background: transparent; }}"
            f"QFrame#subPanel {{ background-color: {pal.subtle_bg}; border: 1px solid {pal.card_border}; border-radius: 7px; }}"
        )
        vlay = QVBoxLayout(host)
        vlay.setContentsMargins(0, 0, 4, 0)
        vlay.setSpacing(6)

        for idx, p in enumerate(paths):
            color, marker, hollow = style_for_series(idx, palette_key, symbol_key, overrides.get(p))
            row_w = QFrame(host)
            row_w.setObjectName("subPanel")
            rlay = QHBoxLayout(row_w)
            rlay.setContentsMargins(10, 6, 10, 6)
            rlay.setSpacing(8)

            vis_chk = CheckBox(row_w)
            vis_chk.setChecked(p in visible_paths)
            rlay.addWidget(vis_chk)

            name_lbl = BodyLabel(sample_display_name(p), row_w)
            rlay.addWidget(name_lbl, 1)

            color_holder = [color]
            cbtn = PushButton(color, row_w)
            cbtn.setFixedWidth(86)
            cbtn.setStyleSheet(f"PushButton {{ background-color: {color}; color: #ffffff; border: none; border-radius: 5px; font-weight: 600; }}")

            def _pick(_=False, holder=color_holder, btn=cbtn, name=sample_display_name(p)):
                cdlg = PresetColorDialog(QColor(holder[0]), f"选择 {name} 颜色", parent=self.window(), enableAlpha=False)
                if cdlg.exec():
                    cname = cdlg.color.name()
                    holder[0] = cname
                    btn.setText(cname)
                    btn.setStyleSheet(f"PushButton {{ background-color: {cname}; color: #ffffff; border: none; border-radius: 5px; font-weight: 600; }}")

            cbtn.clicked.connect(_pick)
            rlay.addWidget(cbtn)

            sym_cb = ComboBox(row_w)
            sym_cb.setFixedWidth(100)
            cur_m_idx = 0
            for mi, (mk, mlabel) in enumerate(self._markers):
                sym_cb.addItem(mlabel)
                if mk == marker:
                    cur_m_idx = mi
            sym_cb.setCurrentIndex(cur_m_idx)
            rlay.addWidget(sym_cb)

            hol_chk = CheckBox("空心", row_w)
            hol_chk.setChecked(hollow)
            rlay.addWidget(hol_chk)

            vlay.addWidget(row_w)
            self._rows.append((p, vis_chk, cbtn, sym_cb, hol_chk, color_holder))

        vlay.addStretch(1)
        scroll.setWidget(host)
        scroll.enableTransparentBackground()
        scroll.viewport().setStyleSheet("background: transparent;")
        self.viewLayout.addWidget(scroll)

        self.yesButton.setText("应用样式")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(520)

    def _reset_all(self) -> None:
        self._overrides.clear()
        for idx, (p, vis_chk, cbtn, sym_cb, hol_chk, holder) in enumerate(self._rows):
            color, marker, hollow = style_for_series(idx, self._palette_key, self._symbol_key, None)
            holder[0] = color
            cbtn.setText(color)
            cbtn.setStyleSheet(f"PushButton {{ background-color: {color}; color: #ffffff; border: none; border-radius: 5px; font-weight: 600; }}")
            for mi, (mk, _) in enumerate(self._markers):
                if mk == marker:
                    sym_cb.setCurrentIndex(mi)
                    break
            hol_chk.setChecked(hollow)
            vis_chk.setChecked(True)

    def result_styles(self) -> tuple[set[Path], dict[Path, tuple[str, str, bool]]]:
        vis: set[Path] = set()
        ov: dict[Path, tuple[str, str, bool]] = {}
        for p, vis_chk, _, sym_cb, hol_chk, holder in self._rows:
            if vis_chk.isChecked():
                vis.add(p)
            mk = self._markers[max(0, sym_cb.currentIndex())][0]
            ov[p] = (holder[0], mk, hol_chk.isChecked())
        return vis, ov



class _IntervalCard(QFrame):
    """Modern Fluent card representing one linear fit interval."""

    changed = Signal()
    delete_requested = Signal(object)

    def __init__(self, interval: LinearFitInterval, color_hex: str, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("subPanel")
        self._color_hex = color_hex
        self._index = index

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.enable_chk = CheckBox(self)
        self.enable_chk.setChecked(interval.enabled)
        self.enable_chk.stateChanged.connect(lambda *_: self.changed.emit())
        head.addWidget(self.enable_chk)

        self.color_btn = QToolButton(self)
        self.color_btn.setFixedSize(14, 14)
        self.color_btn.setCursor(Qt.PointingHandCursor)
        self.color_btn.setToolTip("点击修改此区间颜色")
        self._apply_color_btn()
        self.color_btn.clicked.connect(self._pick_color)
        head.addWidget(self.color_btn)

        self.name_edit = LineEdit(self)
        self.name_edit.setMinimumWidth(0)
        self.name_edit.setText(interval.name)
        self.name_edit.setPlaceholderText(f"区间 R{index + 1}")
        self.name_edit.editingFinished.connect(self.changed.emit)
        head.addWidget(self.name_edit, 1)

        self.del_btn = TransparentToolButton(FluentIcon.DELETE, self)
        self.del_btn.setFixedSize(28, 28)
        self.del_btn.setToolTip("移除此区间")
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self))
        head.addWidget(self.del_btn)
        root.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)
        self.start_spin = DoubleSpinBox(self)
        self.start_spin.setMinimumWidth(0)
        self.start_spin.setRange(-1000.0, 10000.0)
        self.start_spin.setDecimals(3)
        self.start_spin.setSingleStep(0.1)
        self.start_spin.setSuffix(" ns")
        self.start_spin.setValue(interval.start_ns)
        self.start_spin.valueChanged.connect(lambda *_: self.changed.emit())

        self.end_spin = DoubleSpinBox(self)
        self.end_spin.setMinimumWidth(0)
        self.end_spin.setRange(-1000.0, 10000.0)
        self.end_spin.setDecimals(3)
        self.end_spin.setSingleStep(0.1)
        self.end_spin.setSuffix(" ns")
        self.end_spin.setValue(interval.end_ns)
        self.end_spin.valueChanged.connect(lambda *_: self.changed.emit())

        grid.addWidget(CaptionLabel("起始时刻", self), 0, 0)
        grid.addWidget(self.start_spin, 0, 1)
        grid.addWidget(CaptionLabel("结束时刻", self), 1, 0)
        grid.addWidget(self.end_spin, 1, 1)
        grid.setColumnStretch(1, 1)
        root.addLayout(grid)

    def _apply_color_btn(self) -> None:
        self.color_btn.setStyleSheet(
            f"QToolButton {{ background-color: {self._color_hex}; border: none; border-radius: 7px; padding: 0px; }}"
            f"QToolButton:hover {{ border: 1.5px solid #ffffff; }}"
        )

    def _pick_color(self) -> None:
        cdlg = PresetColorDialog(QColor(self._color_hex), "选择区间颜色", parent=self.window(), enableAlpha=False)
        if cdlg.exec():
            self._color_hex = cdlg.color.name()
            self._apply_color_btn()
            self.changed.emit()

    def to_interval(self) -> LinearFitInterval:
        return LinearFitInterval(
            name=self.name_edit.text().strip() or f"区间 R{self._index + 1}",
            start_ns=float(self.start_spin.value()),
            end_ns=float(self.end_spin.value()),
            enabled=self.enable_chk.isChecked(),
            color=self._color_hex,
        )


class _ExportPlotDialog(MessageBoxBase):
    """WinUI 3 publication-grade MSD figure & Origin scatter CSV export dialog."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("导出 MSD 科研图件与 Origin 数据", self))
        form = QFormLayout()
        form.setSpacing(8)

        self.mode_combo = ComboBox(self)
        self.mode_combo.addItems(["仅导出多样品叠加图", "逐样品分别导出单图", "同时导出叠加图与各单图"])
        form.addRow("图片范围", self.mode_combo)

        self.dpi_combo = ComboBox(self)
        self.dpi_combo.addItems(["300 DPI（期刊常规）", "600 DPI（高精出版）"])
        form.addRow("分辨率", self.dpi_combo)

        self.white_bg_chk = CheckBox("强制白色出版背景", self)
        self.white_bg_chk.setChecked(True)
        form.addRow("画布背景", self.white_bg_chk)

        self.annot_chk = CheckBox("附带 Origin 风格斜率 / R² 标注框", self)
        self.annot_chk.setChecked(True)
        form.addRow("拟合标注", self.annot_chk)

        self.scatter_csv_chk = CheckBox("导出当前散点图原始数据CSV", self)
        self.scatter_csv_chk.setChecked(True)
        form.addRow("原始数据", self.scatter_csv_chk)
        self.viewLayout.addLayout(form)

        self.yesButton.setText("选择目录并导出")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(440)

    def options(self) -> tuple[int, int, bool, bool, bool]:
        mode_idx = self.mode_combo.currentIndex()
        dpi = 600 if self.dpi_combo.currentIndex() == 1 else 300
        return mode_idx, dpi, self.white_bg_chk.isChecked(), self.annot_chk.isChecked(), self.scatter_csv_chk.isChecked()


class MsdAnalysisPage(QWidget):
    """Page 3: Origin-Grade MSD Fitting, Multi-Interval Raw-Space OLS & Publication Export."""

    sample_count_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chart_font = "Microsoft YaHei"
        self._paths: list[Path] = []
        self._visible_paths: set[Path] = set()
        self._series_cache: dict[tuple[Path, str], MsdSeries] = {}
        self._fit_status_map: dict[tuple[Path, str], tuple[str, str]] = {}
        self._style_overrides: dict[Path, tuple[str, str, bool]] = {}
        self._model_name = "GaussAmp"
        self._x_scale = "linear"
        self._y_scale = "linear"
        self._fit_in_axis_space = False
        self._intervals: list[LinearFitInterval] = self._default_intervals()
        self._active_interval_idx: int | None = 0
        self._create_interval_mode = False
        self._interval_cards: list[_IntervalCard] = []
        self._legend_pills: list[tuple[Path, PushButton]] = []
        self._cards: list[SimpleCardWidget] = []
        self._seg_btns: list[TogglePushButton] = []
        self._fit_thread: QThread | None = None
        self._fit_worker: MsdFitWorker | None = None
        self._fit_proc: QProcess | None = None
        self._fit_job_dir: Path | None = None
        self._fit_pause_flag: Path | None = None
        self._fit_cancel_flag: Path | None = None
        self._fit_stdout_buf: bytearray = bytearray()
        self._fit_paused = False
        self._fit_total_files = 0
        self._fit_done_files = 0
        self._drag_mode: str | None = None  # 'create' | 'move' | 'resize_start' | 'resize_end'
        self._drag_interval_idx: int | None = None
        self._drag_orig_bounds: tuple[float, float] | None = None
        self._drag_start_x: float | None = None
        self._drag_span = None
        self._msd_ax = None
        self._log_warn_dismissed = False
        self._last_fit_rows: list[tuple[str, str, str, int, float, float, float, str]] = []

        self._build_ui()
        self._rebuild_interval_cards()
        self.refresh_theme()

    @staticmethod
    def _default_intervals() -> list[LinearFitInterval]:
        return [
            LinearFitInterval("早期扩散", 0.0, 1.5, True),
            LinearFitInterval("中后期扩散", 1.5, 4.5, True),
        ]

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 12)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setHandleWidth(6)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, 1)

        # ---- Left Column: Vertical Splitter (Model/Queue + Origin Styling + Axis Scale) ----
        left_vsplit = QSplitter(Qt.Vertical, self)
        left_vsplit.setHandleWidth(6)
        left_vsplit.setChildrenCollapsible(False)
        left_vsplit.setMinimumWidth(350)

        # Card 1: Origin Gaussian Model & Execution
        model_card = SimpleCardWidget(self)
        self.model_card = model_card
        model_card.setMinimumHeight(225)
        self._cards.append(model_card)
        m_lay = QVBoxLayout(model_card)
        m_lay.setContentsMargins(11, 9, 11, 9)
        m_lay.setSpacing(6)

        m_lay.addWidget(StrongBodyLabel("Origin 高斯模型", model_card))

        seg_row = QHBoxLayout()
        seg_row.setSpacing(4)
        self.model_group = QButtonGroup(self)
        self.model_group.setExclusive(True)
        self.btn_gaussamp = TogglePushButton("GaussAmp", model_card)
        self.btn_gauss = TogglePushButton("Gauss", model_card)
        self.btn_gaussamp.setChecked(True)
        for idx, btn in enumerate((self.btn_gaussamp, self.btn_gauss)):
            self.model_group.addButton(btn, idx)
            self._seg_btns.append(btn)
            seg_row.addWidget(btn, 1)
        self.model_group.idClicked.connect(self._on_model_changed)
        m_lay.addLayout(seg_row)

        self.formula_lbl = CaptionLabel("y = y₀ + A · exp(−(x − x_c)² / (2w²))", model_card)
        self.formula_lbl.setWordWrap(True)
        m_lay.addWidget(self.formula_lbl)

        fit_ctrl_row = QHBoxLayout()
        fit_ctrl_row.setSpacing(5)
        self.run_fit_btn = PrimaryPushButton("执行拟合")
        self.run_fit_btn.setIcon(FluentIcon.PLAY)
        self.run_fit_btn.setMinimumWidth(0)
        self.run_fit_btn.clicked.connect(self.run_origin_fit)
        self.pause_fit_btn = PushButton("暂停", model_card)
        self.pause_fit_btn.setIcon(FluentIcon.PAUSE)
        self.pause_fit_btn.setMinimumWidth(0)
        self.pause_fit_btn.setEnabled(False)
        self.pause_fit_btn.clicked.connect(self._toggle_pause_fit)
        self.stop_fit_btn = PushButton("停止", model_card)
        self.stop_fit_btn.setMinimumWidth(0)
        self.stop_fit_btn.setEnabled(False)
        self.stop_fit_btn.clicked.connect(self._stop_origin_fit)
        fit_ctrl_row.addWidget(self.run_fit_btn, 2)
        fit_ctrl_row.addWidget(self.pause_fit_btn, 1)
        fit_ctrl_row.addWidget(self.stop_fit_btn, 1)
        m_lay.addLayout(fit_ctrl_row)

        # Two-stage progress bar (Stage 1: Overall samples, Stage 2: Current sample timepoints)
        self.fit_progress_box = QFrame(model_card)
        self.fit_progress_box.setObjectName("subPanel")
        fp_lay = QVBoxLayout(self.fit_progress_box)
        fp_lay.setContentsMargins(8, 6, 8, 6)
        fp_lay.setSpacing(4)
        self.overall_fit_lbl = CaptionLabel("总进度：0 / 0 份样品", self.fit_progress_box)
        self.overall_fit_bar = ProgressBar(self.fit_progress_box)
        self.overall_fit_bar.setRange(0, 100)
        self.current_fit_lbl = CaptionLabel("当前样品：等待中", self.fit_progress_box)
        self.current_fit_bar = ProgressBar(self.fit_progress_box)
        self.current_fit_bar.setRange(0, 100)
        fp_lay.addWidget(self.overall_fit_lbl)
        fp_lay.addWidget(self.overall_fit_bar)
        fp_lay.addWidget(self.current_fit_lbl)
        fp_lay.addWidget(self.current_fit_bar)
        self.fit_progress_box.hide()
        m_lay.addWidget(self.fit_progress_box)

        self.fit_status_lbl = CaptionLabel("", model_card)
        self.fit_status_lbl.hide()

        self.fit_queue_table = TableWidget(model_card)
        self.fit_queue_table.setColumnCount(3)
        self.fit_queue_table.setHorizontalHeaderLabels(["#", "拟合顺序", "状态"])
        self.fit_queue_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.fit_queue_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.fit_queue_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.fit_queue_table.verticalHeader().setVisible(False)
        fq_hdr = self.fit_queue_table.horizontalHeader()
        fq_hdr.setSectionResizeMode(QHeaderView.Interactive)
        self.fit_queue_table.setColumnWidth(0, 34)
        self.fit_queue_table.setColumnWidth(1, 200)
        self.fit_queue_table.setColumnWidth(2, 68)
        fq_hdr.setStretchLastSection(True)
        install_safe_column_resize(self.fit_queue_table, [32, 120, 58])
        self.fit_queue_table.setMinimumHeight(80)
        m_lay.addWidget(self.fit_queue_table, 1)

        m_footer = QHBoxLayout()
        m_footer.setSpacing(4)
        m_footer.addStretch(1)
        add_csv_btn = ToolButton(FluentIcon.ADD, model_card)
        add_csv_btn.setFixedSize(28, 28)
        add_csv_btn.setToolTip("添加剖面 CSV 文件")
        add_csv_btn.clicked.connect(self._browse_csvs)
        rem_csv_btn = ToolButton(FluentIcon.REMOVE, model_card)
        rem_csv_btn.setFixedSize(28, 28)
        rem_csv_btn.setToolTip("移除选中的文件")
        rem_csv_btn.clicked.connect(self._remove_selected_samples)
        clear_btn = ToolButton(FluentIcon.BROOM, model_card)
        clear_btn.setFixedSize(28, 28)
        clear_btn.setToolTip("清空整个拟合队列")
        clear_btn.clicked.connect(self.clear_samples)
        m_footer.addWidget(add_csv_btn)
        m_footer.addWidget(rem_csv_btn)
        m_footer.addWidget(clear_btn)
        m_lay.addLayout(m_footer)
        left_vsplit.addWidget(model_card)

        # Card 2: Origin Plot Style Presets
        style_card = SimpleCardWidget(self)
        self.style_card = style_card
        style_card.setMinimumHeight(150)
        self._cards.append(style_card)
        s_lay = QVBoxLayout(style_card)
        s_lay.setContentsMargins(11, 9, 11, 9)
        s_lay.setSpacing(6)
        s_lay.addWidget(StrongBodyLabel("Origin 绘图样式预设", style_card))

        s_form = QFormLayout()
        s_form.setSpacing(5)
        self.palette_combo = ComboBox(style_card)
        self.palette_combo.setMinimumWidth(0)
        self.palette_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._palette_keys = list(ORIGIN_PALETTES.keys())
        for k in self._palette_keys:
            self.palette_combo.addItem(ORIGIN_PALETTES[k][0])
        self.palette_combo.currentIndexChanged.connect(lambda *_: self._refresh_all_views())
        s_form.addRow("配色方案", self.palette_combo)

        self.symbol_combo = ComboBox(style_card)
        self.symbol_combo.setMinimumWidth(0)
        self.symbol_combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self._symbol_keys = list(ORIGIN_SYMBOL_SETS.keys())
        for k in self._symbol_keys:
            self.symbol_combo.addItem(ORIGIN_SYMBOL_SETS[k][0])
        self.symbol_combo.currentIndexChanged.connect(lambda *_: self._refresh_all_views())
        s_form.addRow("符号序列", self.symbol_combo)
        s_lay.addLayout(s_form)

        dim_row = QHBoxLayout()
        dim_row.setSpacing(6)
        self.symbol_size_spin = DoubleSpinBox(style_card)
        self.symbol_size_spin.setMinimumWidth(0)
        self.symbol_size_spin.setRange(2.0, 14.0)
        self.symbol_size_spin.setDecimals(1)
        self.symbol_size_spin.setSingleStep(0.5)
        self.symbol_size_spin.setValue(5.5)
        self.symbol_size_spin.valueChanged.connect(lambda *_: self._redraw_chart())

        self.point_skip_spin = SpinBox(style_card)
        self.point_skip_spin.setMinimumWidth(0)
        self.point_skip_spin.setRange(1, 20)
        self.point_skip_spin.setValue(1)
        self.point_skip_spin.valueChanged.connect(lambda *_: self._redraw_chart())

        dim_row.addWidget(CaptionLabel("尺寸", style_card))
        dim_row.addWidget(self.symbol_size_spin, 1)
        dim_row.addWidget(CaptionLabel("步长", style_card))
        dim_row.addWidget(self.point_skip_spin, 1)
        s_lay.addLayout(dim_row)
        left_vsplit.addWidget(style_card)

        # Card 3: Axes & Viewport Range
        axis_card = SimpleCardWidget(self)
        self.axis_card = axis_card
        axis_card.setMinimumHeight(215)
        self._cards.append(axis_card)
        a_lay = QVBoxLayout(axis_card)
        a_lay.setContentsMargins(11, 9, 11, 9)
        a_lay.setSpacing(6)
        a_lay.addWidget(StrongBodyLabel("坐标与显示范围", axis_card))

        scale_row = QHBoxLayout()
        scale_row.setSpacing(4)
        self.btn_loglog = TogglePushButton("双对数", axis_card)
        self.btn_loglog.setMinimumWidth(0)
        self.btn_loglog.setToolTip("一键切换双对数 / 双线性坐标")
        self.btn_loglog.clicked.connect(self._preset_log_log)
        self.btn_x_scale = TogglePushButton("X: 线性", axis_card)
        self.btn_x_scale.setMinimumWidth(0)
        self.btn_x_scale.setToolTip("点击切换 X 轴线性 / 对数坐标")
        self.btn_x_scale.toggled.connect(self._on_scale_changed)
        self.btn_y_scale = TogglePushButton("Y: 线性", axis_card)
        self.btn_y_scale.setMinimumWidth(0)
        self.btn_y_scale.setToolTip("点击切换 Y 轴线性 / 对数坐标")
        self.btn_y_scale.toggled.connect(self._on_scale_changed)
        self._seg_btns.extend([self.btn_loglog, self.btn_x_scale, self.btn_y_scale])
        scale_row.addWidget(self.btn_loglog, 2)
        scale_row.addWidget(self.btn_x_scale, 1)
        scale_row.addWidget(self.btn_y_scale, 1)
        a_lay.addLayout(scale_row)

        range_hdr = QHBoxLayout()
        range_hdr.setSpacing(4)
        range_hdr.addWidget(CaptionLabel("坐标轴范围", axis_card))
        range_hdr.addStretch(1)
        btn_auto = PushButton("自动", axis_card)
        btn_auto.setMinimumWidth(0)
        btn_auto.clicked.connect(self._preset_auto_range)
        btn_post = PushButton("峰后", axis_card)
        btn_post.setMinimumWidth(0)
        btn_post.clicked.connect(self._preset_post_peak)
        range_hdr.addWidget(btn_auto)
        range_hdr.addWidget(btn_post)
        a_lay.addLayout(range_hdr)

        self.xmin_edit = LineEdit(axis_card)
        self.xmin_edit.setPlaceholderText("X Min")
        self.xmax_edit = LineEdit(axis_card)
        self.xmax_edit.setPlaceholderText("X Max")
        self.ymin_edit = LineEdit(axis_card)
        self.ymin_edit.setPlaceholderText("Y Min")
        self.ymax_edit = LineEdit(axis_card)
        self.ymax_edit.setPlaceholderText("Y Max")
        for ed in (self.xmin_edit, self.xmax_edit, self.ymin_edit, self.ymax_edit):
            ed.setMinimumWidth(0)
            ed.editingFinished.connect(self._redraw_chart)

        x_rng_row = QHBoxLayout()
        x_rng_row.setSpacing(4)
        x_rng_row.addWidget(CaptionLabel("X", axis_card))
        x_rng_row.addWidget(self.xmin_edit, 1)
        x_rng_row.addWidget(CaptionLabel("-", axis_card))
        x_rng_row.addWidget(self.xmax_edit, 1)
        a_lay.addLayout(x_rng_row)

        y_rng_row = QHBoxLayout()
        y_rng_row.setSpacing(4)
        y_rng_row.addWidget(CaptionLabel("Y", axis_card))
        y_rng_row.addWidget(self.ymin_edit, 1)
        y_rng_row.addWidget(CaptionLabel("-", axis_card))
        y_rng_row.addWidget(self.ymax_edit, 1)
        a_lay.addLayout(y_rng_row)

        fit_space_row = QHBoxLayout()
        fit_space_row.setSpacing(4)
        fit_space_row.addWidget(CaptionLabel("拟合空间", axis_card))
        self.fit_space_group = QButtonGroup(self)
        self.btn_fit_raw = TogglePushButton("原始空间", axis_card)
        self.btn_fit_axis = TogglePushButton("当前坐标", axis_card)
        self.btn_fit_raw.setChecked(True)
        hint_tip = "原始空间拟合 MSD=k·t+b；切换“当前坐标”可在对数坐标下直接做直线拟合（如双对数幂律 α）。"
        for idx, b in enumerate((self.btn_fit_raw, self.btn_fit_axis)):
            b.setMinimumWidth(0)
            b.setToolTip(hint_tip)
            self.fit_space_group.addButton(b, idx)
            self._seg_btns.append(b)
            fit_space_row.addWidget(b, 1)
        self.fit_space_group.idClicked.connect(self._on_fit_space_changed)
        a_lay.addLayout(fit_space_row)
        left_vsplit.addWidget(axis_card)
        left_vsplit.setStretchFactor(0, 2)
        left_vsplit.setStretchFactor(1, 0)
        left_vsplit.setStretchFactor(2, 0)
        left_vsplit.setSizes([340, 175, 240])

        # ---- Center Column: Vertical Splitter (MSD Chart + OLS Results Table) ----
        center_vsplit = QSplitter(Qt.Vertical, self)
        center_vsplit.setHandleWidth(6)
        center_vsplit.setChildrenCollapsible(False)
        center_vsplit.setMinimumWidth(420)

        chart_card = SimpleCardWidget(self)
        self.chart_card = chart_card
        chart_card.setMinimumHeight(260)
        self._cards.append(chart_card)
        ch_lay = QVBoxLayout(chart_card)
        ch_lay.setContentsMargins(12, 10, 12, 10)
        ch_lay.setSpacing(7)

        ch_head = QHBoxLayout()
        ch_head.setSpacing(6)
        ch_head.addWidget(StrongBodyLabel("MSD 扩散曲线与原始空间分段线性回归", chart_card))
        ch_head.addStretch(1)
        self.color_btn = PushButton("曲线样式", chart_card)
        self.color_btn.setIcon(FluentIcon.PALETTE)
        self.color_btn.clicked.connect(self._open_curve_style_dialog)
        self.export_scatter_btn = PushButton("导出散点 CSV", chart_card)
        self.export_scatter_btn.setIcon(FluentIcon.SAVE)
        self.export_scatter_btn.clicked.connect(self._export_scatter_csv)
        self.export_overlay_btn = PushButton("导出叠加图", chart_card)
        self.export_overlay_btn.setIcon(FluentIcon.PHOTO)
        self.export_overlay_btn.clicked.connect(self._quick_export_overlay)
        self.export_batch_btn = PrimaryPushButton("批量导出", chart_card)
        self.export_batch_btn.setIcon(FluentIcon.DOWNLOAD)
        self.export_batch_btn.clicked.connect(self._open_export_dialog)
        ch_head.addWidget(self.color_btn)
        ch_head.addWidget(self.export_scatter_btn)
        ch_head.addWidget(self.export_overlay_btn)
        ch_head.addWidget(self.export_batch_btn)
        ch_lay.addLayout(ch_head)

        # Clickable Colored Legend Pills Strip
        self.legend_scroll = ScrollArea(chart_card)
        self.legend_scroll.setWidgetResizable(True)
        self.legend_scroll.setFrameShape(QFrame.NoFrame)
        self.legend_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.legend_scroll.setFixedHeight(36)
        self.legend_host = QWidget()
        self.legend_host.setObjectName("transparentHost")
        self.legend_layout = QHBoxLayout(self.legend_host)
        self.legend_layout.setContentsMargins(0, 2, 0, 2)
        self.legend_layout.setSpacing(6)
        self.legend_layout.addStretch(1)
        self.legend_scroll.setWidget(self.legend_host)
        self.legend_scroll.enableTransparentBackground()
        ch_lay.addWidget(self.legend_scroll)

        # Dismissible Amber Log Non-Positive Points Hidden Banner
        self.log_warn_banner = QFrame(chart_card)
        self.log_warn_banner.setObjectName("logWarnBanner")
        self.log_warn_banner.setVisible(False)
        wb_lay = QHBoxLayout(self.log_warn_banner)
        wb_lay.setContentsMargins(10, 5, 6, 5)
        wb_lay.setSpacing(6)
        self.log_warn_lbl = BodyLabel("", self.log_warn_banner)
        self.log_warn_lbl.setWordWrap(True)
        self.log_warn_close_btn = TransparentToolButton(FluentIcon.CLOSE, self.log_warn_banner)
        self.log_warn_close_btn.setFixedSize(24, 24)
        self.log_warn_close_btn.setToolTip("关闭提示")
        self.log_warn_close_btn.clicked.connect(self._dismiss_log_warn)
        wb_lay.addWidget(self.log_warn_lbl, 1)
        wb_lay.addWidget(self.log_warn_close_btn)
        ch_lay.addWidget(self.log_warn_banner)

        # Interactive Matplotlib MSD Canvas (supports horizontal drag to create interval)
        self.figure = Figure(figsize=(6.8, 4.1), dpi=100)
        self.figure.subplots_adjust(left=0.11, right=0.97, top=0.90, bottom=0.14)
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.canvas.setMinimumHeight(280)
        self.canvas.mpl_connect("button_press_event", self._on_canvas_press)
        self.canvas.mpl_connect("motion_notify_event", self._on_canvas_move)
        self.canvas.mpl_connect("button_release_event", self._on_canvas_release)
        ch_lay.addWidget(self.canvas, 1)

        ch_lay.addWidget(CaptionLabel("交互提示：在区间内拖拽可整体平移，拖区间边界可调上下界；开启右侧“拖选新建”可在画布拉新区间；左键胶囊显隐，右键改色。", chart_card))
        center_vsplit.addWidget(chart_card)

        # Raw-Space OLS Results Table Card
        res_card = SimpleCardWidget(self)
        self.res_card = res_card
        res_card.setMinimumHeight(175)
        self._cards.append(res_card)
        r_lay = QVBoxLayout(res_card)
        r_lay.setContentsMargins(12, 10, 12, 10)
        r_lay.setSpacing(6)

        r_head = QHBoxLayout()
        r_head.addWidget(StrongBodyLabel("原始空间分段线性回归结果 (MSD = k·t + b)", res_card))
        r_head.addStretch(1)
        copy_btn = PushButton("复制结果表", res_card)
        copy_btn.setIcon(FluentIcon.COPY)
        copy_btn.clicked.connect(self._copy_fit_table)
        export_csv_btn = PushButton("导出拟合表 CSV", res_card)
        export_csv_btn.setIcon(FluentIcon.SAVE)
        export_csv_btn.clicked.connect(self._export_fit_csv)
        r_head.addWidget(copy_btn)
        r_head.addWidget(export_csv_btn)
        r_lay.addLayout(r_head)

        self.fit_table = TableWidget(res_card)
        self.fit_table.setColumnCount(8)
        self.fit_table.setHorizontalHeaderLabels(
            ["区间", "样品", "时间范围 (ns)", "有效 N", "斜率 k (µm²/ns)", "截距 b (µm²)", "R²", "D = k/2 (cm²/s)"]
        )
        self.fit_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.fit_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.fit_table.verticalHeader().setVisible(False)
        ft_hdr = self.fit_table.horizontalHeader()
        ft_hdr.setSectionResizeMode(QHeaderView.Interactive)
        for ci, cw in enumerate((80, 100, 92, 58, 106, 92, 68, 104)):
            self.fit_table.setColumnWidth(ci, cw)
        ft_hdr.setStretchLastSection(True)
        install_safe_column_resize(self.fit_table, [56, 70, 70, 46, 74, 68, 50, 74])
        self.fit_table.setMinimumHeight(110)
        r_lay.addWidget(self.fit_table, 1)
        center_vsplit.addWidget(res_card)
        center_vsplit.setStretchFactor(0, 3)
        center_vsplit.setStretchFactor(1, 2)
        center_vsplit.setSizes([470, 280])

        # ---- Right Column: Modern Card-Based Interval Manager ----
        right_card = SimpleCardWidget(self)
        self.right_card = right_card
        self._cards.append(right_card)
        right_card.setMinimumWidth(305)
        ri_lay = QVBoxLayout(right_card)
        ri_lay.setContentsMargins(12, 10, 12, 10)
        ri_lay.setSpacing(8)

        ri_head = QHBoxLayout()
        ri_head.addWidget(StrongBodyLabel("线性拟合区间管理", right_card))
        ri_head.addStretch(1)
        self.interval_count_lbl = CaptionLabel("2 个区间", right_card)
        ri_head.addWidget(self.interval_count_lbl)
        ri_lay.addLayout(ri_head)

        ri_btns = QHBoxLayout()
        ri_btns.setSpacing(5)
        add_intv_btn = PrimaryPushButton("新增", right_card)
        add_intv_btn.setIcon(FluentIcon.ADD)
        add_intv_btn.setMinimumWidth(0)
        add_intv_btn.clicked.connect(self._add_interval)
        self.drag_create_btn = TogglePushButton("拖选新建", right_card)
        self.drag_create_btn.setIcon(FluentIcon.EDIT)
        self.drag_create_btn.setMinimumWidth(0)
        self._seg_btns.append(self.drag_create_btn)
        self.drag_create_btn.toggled.connect(self._on_create_mode_toggled)
        reset_intv_btn = PushButton("默认", right_card)
        reset_intv_btn.setIcon(FluentIcon.SYNC)
        reset_intv_btn.setMinimumWidth(0)
        reset_intv_btn.clicked.connect(self._reset_intervals)
        ri_btns.addWidget(add_intv_btn)
        ri_btns.addWidget(self.drag_create_btn, 1)
        ri_btns.addWidget(reset_intv_btn)
        ri_lay.addLayout(ri_btns)

        self.interval_scroll = ScrollArea(right_card)
        self.interval_scroll.setWidgetResizable(True)
        self.interval_scroll.setFrameShape(QFrame.NoFrame)
        self.interval_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.interval_container = QWidget()
        self.interval_container.setObjectName("transparentHost")
        self.interval_layout = QVBoxLayout(self.interval_container)
        self.interval_layout.setContentsMargins(0, 0, 8, 0)
        self.interval_layout.setSpacing(8)
        self.interval_layout.addStretch(1)
        self.interval_scroll.setWidget(self.interval_container)
        self.interval_scroll.enableTransparentBackground()
        ri_lay.addWidget(self.interval_scroll, 1)

        ri_footer = QHBoxLayout()
        ri_footer.addStretch(1)
        clear_intv_btn = PushButton("清空区间", right_card)
        clear_intv_btn.setIcon(FluentIcon.BROOM)
        clear_intv_btn.clicked.connect(self._clear_intervals)
        ri_footer.addWidget(clear_intv_btn)
        ri_lay.addLayout(ri_footer)

        splitter.addWidget(left_vsplit)
        splitter.addWidget(center_vsplit)
        splitter.addWidget(right_card)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([370, 680, 315])

    # ---- Public API ----

    def load_profile_files(self, paths: list[Path], *, auto_fit: bool = False) -> None:
        existing = set(self._paths)
        added = 0
        for p in paths:
            rp = Path(p)
            if rp.suffix.lower() == ".csv" and rp.exists() and rp not in existing:
                self._paths.append(rp)
                self._visible_paths.add(rp)
                existing.add(rp)
                added += 1
        self.sample_count_changed.emit(len(self._paths))
        if added > 0:
            self.fit_status_lbl.setText(f"已加载 {len(self._paths)} 份剖面 CSV，点击“执行 Origin 拟合”计算 MSD")
        self._refresh_all_views()
        if auto_fit and self._paths:
            self.run_origin_fit()

    def _remove_selected_samples(self) -> None:
        sel = self.fit_queue_table.selectionModel()
        if sel is None:
            return
        rows = sorted({idx.row() for idx in sel.selectedRows()}, reverse=True)
        if not rows:
            show_toast(self, "未选中文件", "请先在拟合队列中点击选中要移除的样品。", level="info")
            return
        for r in rows:
            if 0 <= r < len(self._paths):
                p = self._paths.pop(r)
                self._visible_paths.discard(p)
                self._style_overrides.pop(p, None)
                for key in [k for k in self._series_cache if k[0] == p]:
                    self._series_cache.pop(key, None)
                for key in [k for k in self._fit_status_map if k[0] == p]:
                    self._fit_status_map.pop(key, None)
        self.sample_count_changed.emit(len(self._paths))
        self._refresh_all_views()

    def clear_samples(self) -> None:
        self._paths.clear()
        self._visible_paths.clear()
        self._series_cache.clear()
        self._fit_status_map.clear()
        self._style_overrides.clear()
        self.sample_count_changed.emit(0)
        self.fit_status_lbl.setText("已清空样品队列")
        self._refresh_all_views()

    def set_precomputed_series(self, series_list: list[MsdSeries], *, model_name: str | None = None) -> None:
        """Inject precomputed MsdSeries (useful for automated tests or external pipelines)."""
        model = model_name or self._model_name
        for s in series_list:
            if s.path not in self._paths:
                self._paths.append(s.path)
                self._visible_paths.add(s.path)
            self._series_cache[(s.path, model)] = s
        self.sample_count_changed.emit(len(self._paths))
        self.fit_status_lbl.setText(f"已载入 {len(series_list)} 条 {model} MSD 曲线")
        self._refresh_all_views()

    def refresh_theme(self) -> None:
        pal = current_palette(qconfig.theme)
        cqss = card_qss(pal)
        for card in self._cards:
            card.setStyleSheet(cqss)
        apply_toggle_accent(self._seg_btns, pal)
        self.log_warn_banner.setStyleSheet(
            f"QFrame#logWarnBanner {{ background-color: {pal.warn_bg}; border: 1px solid {pal.warn_border}; border-radius: 6px; }}"
        )
        self.log_warn_lbl.setStyleSheet(f"color: {pal.warn_text}; font-size: 12px; background: transparent; border: none;")
        self._rebuild_legend_pills()
        self._redraw_chart()

    # ---- Model & Origin Fitting ----

    def _on_model_changed(self, idx: int) -> None:
        self._model_name = MODELS[idx] if 0 <= idx < len(MODELS) else "GaussAmp"
        if self._model_name == "GaussAmp":
            self.formula_lbl.setText("y = y₀ + A · exp(−(x − x_c)² / (2w²))  [幅值参数化]")
        else:
            self.formula_lbl.setText("y = y₀ + (A / (w√(π/2))) · exp(−2(x − x_c)² / w²)  [面积参数化]")
        apply_toggle_accent(self._seg_btns)
        self._refresh_all_views()

    def run_origin_fit(self) -> None:
        if not self._paths:
            show_toast(self, "未导入剖面", "请先从“结果”页送入剖面 CSV，或点击“导入 CSV”。", level="warning")
            return
        if self._fit_proc is not None or self._fit_thread is not None:
            return
        pending = [p for p in self._paths if (p, self._model_name) not in self._series_cache]
        if not pending:
            self.fit_status_lbl.setText(f"当前 {len(self._paths)} 份样品的 {self._model_name} 拟合结果已全部缓存。")
            self._refresh_all_views()
            return

        self.run_fit_btn.setEnabled(False)
        self.pause_fit_btn.setEnabled(True)
        self.pause_fit_btn.setText("暂停")
        self.stop_fit_btn.setEnabled(True)
        self._fit_paused = False
        self._fit_total_files = len(pending)
        self._fit_done_files = 0
        self._fit_stdout_buf = bytearray()
        self.overall_fit_lbl.setText(f"总进度：0 / {self._fit_total_files} 份样品")
        self.overall_fit_bar.setValue(0)
        self.current_fit_lbl.setText(f"当前样品：{sample_display_name(pending[0])} (正在启动独立 Origin 进程...)")
        self.current_fit_bar.setValue(0)
        self.fit_progress_box.show()
        for p in pending:
            self._fit_status_map[(p, self._model_name)] = ("排队中", "")
        self._rebuild_fit_queue_table()
        self.fit_status_lbl.setText(f"已在独立后台进程执行 {self._model_name} 拟合 (0/{len(pending)})，界面全程可流畅操作")

        # Launch OriginPro in an isolated child process so COM/GIL never blocks the PySide6 UI
        job_dir = Path(tempfile.mkdtemp(prefix="pl_msd_fit_"))
        self._fit_job_dir = job_dir
        self._fit_pause_flag = job_dir / "pause.flag"
        self._fit_cancel_flag = job_dir / "cancel.flag"
        job_file = job_dir / "job.json"
        job_file.write_text(
            json.dumps(
                {
                    "paths": [str(p) for p in pending],
                    "model_name": self._model_name,
                    "pause_flag": str(self._fit_pause_flag),
                    "cancel_flag": str(self._fit_cancel_flag),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        proc = QProcess(self)
        self._fit_proc = proc
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUTF8", "1")
        src_dir = str(Path(__file__).resolve().parent.parent)
        existing_pp = env.value("PYTHONPATH", "")
        if src_dir not in existing_pp:
            env.insert("PYTHONPATH", f"{src_dir};{existing_pp}" if existing_pp else src_dir)
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(self._on_fit_proc_stdout)
        proc.finished.connect(lambda *_: self._on_fit_finished())

        if getattr(sys, "frozen", False):
            proc.start(sys.executable, ["--msd-fit-worker", str(job_file)])
        else:
            proc.start(sys.executable, ["-m", "pl_diffusion_analyzer.msd_worker", str(job_file)])

    def _on_fit_proc_stdout(self) -> None:
        if self._fit_proc is None:
            return
        raw = bytes(self._fit_proc.readAllStandardOutput())
        if not raw:
            return
        self._fit_stdout_buf.extend(raw)
        while b"\n" in self._fit_stdout_buf:
            raw_line, rest = self._fit_stdout_buf.split(b"\n", 1)
            self._fit_stdout_buf = bytearray(rest)
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "progress":
                self._on_fit_progress(Path(msg["path"]), int(msg["done"]), int(msg["total"]))
            elif mtype == "series":
                s = MsdSeries(
                    path=Path(msg["path"]),
                    time_ns=np.asarray(msg["time_ns"], dtype=float),
                    msd_um2=np.asarray(msg["msd_um2"], dtype=float),
                    baseline_ns=float(msg["baseline_ns"]),
                )
                self._on_series_ready(s)
            elif mtype == "error":
                self._on_fit_error(Path(msg.get("path") or "."), str(msg.get("message", "")))

    def shutdown_worker(self) -> None:
        if self._fit_cancel_flag is not None:
            try:
                self._fit_cancel_flag.write_text("1", encoding="utf-8")
            except Exception:
                pass
        if self._fit_proc is not None:
            self._fit_proc.terminate()
            self._fit_proc.waitForFinished(1200)
            if self._fit_proc.state() != QProcess.NotRunning:
                self._fit_proc.kill()
            self._fit_proc = None

    def _toggle_pause_fit(self) -> None:
        if self._fit_proc is None or self._fit_pause_flag is None:
            return
        self._fit_paused = not self._fit_paused
        if self._fit_paused:
            self._fit_pause_flag.write_text("1", encoding="utf-8")
            self.pause_fit_btn.setText("继续")
            self.fit_status_lbl.setText("拟合已暂停，点击“继续”恢复后台计算")
        else:
            self._fit_pause_flag.unlink(missing_ok=True)
            self.pause_fit_btn.setText("暂停")
            self.fit_status_lbl.setText("已恢复后台 Origin 拟合...")

    def _stop_origin_fit(self) -> None:
        if self._fit_cancel_flag is not None:
            self._fit_cancel_flag.write_text("1", encoding="utf-8")
        if self._fit_pause_flag is not None:
            self._fit_pause_flag.unlink(missing_ok=True)
        self.pause_fit_btn.setEnabled(False)
        self.stop_fit_btn.setEnabled(False)
        self.fit_status_lbl.setText("正在安全停止独立拟合进程...")

    def _update_queue_cell(self, path: Path, status_text: str, tip: str = "") -> None:
        try:
            r = self._paths.index(path)
        except ValueError:
            return
        if r < self.fit_queue_table.rowCount():
            it = self.fit_queue_table.item(r, 2)
            if it is None:
                it = QTableWidgetItem(status_text)
                self.fit_queue_table.setItem(r, 2, it)
            else:
                it.setText(status_text)
            if tip:
                it.setToolTip(tip)

    def _on_series_ready(self, series: MsdSeries) -> None:
        self._series_cache[(series.path, self._model_name)] = series
        self._fit_status_map[(series.path, self._model_name)] = ("已完成", "")
        self._fit_done_files += 1
        pct = int(round(100.0 * self._fit_done_files / max(1, self._fit_total_files)))
        self.overall_fit_bar.setValue(min(100, pct))
        self.overall_fit_lbl.setText(f"总进度：{self._fit_done_files} / {self._fit_total_files} 份样品 ({pct}%)")
        self._update_queue_cell(series.path, "已完成")
        self._rebuild_legend_pills()
        self._redraw_chart()
        self._rebuild_fit_table()

    def _on_fit_progress(self, path: Path, done: int, total: int) -> None:
        self._fit_status_map[(path, self._model_name)] = (f"{done}/{total}", "")
        pct = int(round(100.0 * done / max(1, total)))
        self.current_fit_bar.setValue(min(100, pct))
        self.current_fit_lbl.setText(f"当前样品：{sample_display_name(path)} ({done}/{total} · {pct}%)")
        self._update_queue_cell(path, f"{done}/{total}")

    def _on_fit_error(self, path: Path, message: str) -> None:
        self._fit_status_map[(path, self._model_name)] = ("失败", message)
        self.fit_status_lbl.setText(f"拟合提示 ({sample_display_name(path)})：{message}")
        self._update_queue_cell(path, "失败", message)

    def _rebuild_fit_queue_table(self) -> None:
        self.fit_queue_table.setRowCount(len(self._paths))
        for r, p in enumerate(self._paths):
            self.fit_queue_table.setItem(r, 0, QTableWidgetItem(str(r + 1)))
            name_it = QTableWidgetItem(sample_display_name(p))
            name_it.setToolTip(str(p))
            self.fit_queue_table.setItem(r, 1, name_it)
            if (p, self._model_name) in self._series_cache:
                status_text, tip = "已完成", ""
            else:
                status_text, tip = self._fit_status_map.get((p, self._model_name), ("待拟合", ""))
            st_it = QTableWidgetItem(status_text)
            if tip:
                st_it.setToolTip(tip)
            self.fit_queue_table.setItem(r, 2, st_it)

    def _on_fit_finished(self) -> None:
        if self._fit_proc is not None:
            self._on_fit_proc_stdout()
            self._fit_proc.deleteLater()
            self._fit_proc = None
        if self._fit_job_dir is not None:
            shutil.rmtree(self._fit_job_dir, ignore_errors=True)
            self._fit_job_dir = None
            self._fit_pause_flag = None
            self._fit_cancel_flag = None
        if self._fit_thread is not None:
            self._fit_thread.quit()
            self._fit_thread.wait(2000)
            self._fit_thread.deleteLater()
            self._fit_thread = None
        if self._fit_worker is not None:
            self._fit_worker.deleteLater()
            self._fit_worker = None
        self.run_fit_btn.setEnabled(True)
        self.pause_fit_btn.setEnabled(False)
        self.pause_fit_btn.setText("暂停")
        self.stop_fit_btn.setEnabled(False)
        self.fit_progress_box.hide()
        cached = sum(1 for p in self._paths if (p, self._model_name) in self._series_cache)
        if cached > 0:
            self.fit_status_lbl.setText(f"Origin {self._model_name} 拟合完成：{cached}/{len(self._paths)} 份样品就绪")
        self._refresh_all_views()

    def _browse_csvs(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "导入剖面 CSV", "", "CSV 文件 (*.csv)")
        if files:
            self.load_profile_files([Path(f) for f in files])

    # ---- Legend Pills & Sample Styling ----

    def _palette_key(self) -> str:
        idx = self.palette_combo.currentIndex()
        return self._palette_keys[idx] if 0 <= idx < len(self._palette_keys) else "origin_npg"

    def _symbol_key(self) -> str:
        idx = self.symbol_combo.currentIndex()
        return self._symbol_keys[idx] if 0 <= idx < len(self._symbol_keys) else "solid"

    def _rebuild_legend_pills(self) -> None:
        while self.legend_layout.count():
            item = self.legend_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._legend_pills.clear()

        pal = current_palette(qconfig.theme)
        if not self._paths:
            lbl = CaptionLabel("暂无样品图例", self.legend_host)
            self.legend_layout.addWidget(lbl)
            self.legend_layout.addStretch(1)
            return

        pk = self._palette_key()
        sk = self._symbol_key()
        for idx, p in enumerate(self._paths):
            color, marker, hollow = style_for_series(idx, pk, sk, self._style_overrides.get(p))
            visible = p in self._visible_paths
            fitted = (p, self._model_name) in self._series_cache
            glyph = _symbol_glyph(marker, hollow)
            suffix = "" if fitted else " (待拟合)"
            btn = PushButton(f"{glyph} {sample_display_name(p)}{suffix}", self.legend_host)
            btn.setFixedHeight(26)
            if visible:
                btn.setStyleSheet(
                    f"PushButton {{ background-color: {pal.subtle_bg}; color: {pal.text}; "
                    f"border: 1.5px solid {color}; border-radius: 13px; padding: 2px 10px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"PushButton {{ background-color: transparent; color: {pal.caption}; "
                    f"border: 1px dashed {pal.card_border}; border-radius: 13px; padding: 2px 10px; }}"
                )
            btn.clicked.connect(lambda _=False, path=p: self._toggle_sample_visible(path))
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            btn.customContextMenuRequested.connect(lambda _pos, path=p: self._pick_color_for_path(path))
            btn.setToolTip("左键：切换显隐；右键：修改此曲线颜色")
            self.legend_layout.addWidget(btn)
            self._legend_pills.append((p, btn))
        self.legend_layout.addStretch(1)

    def _toggle_sample_visible(self, path: Path) -> None:
        if path in self._visible_paths:
            self._visible_paths.remove(path)
        else:
            self._visible_paths.add(path)
        self._refresh_all_views()

    def _pick_color_for_path(self, target: Path) -> None:
        if target not in self._paths:
            return
        idx = self._paths.index(target)
        cur_color, marker, hollow = style_for_series(idx, self._palette_key(), self._symbol_key(), self._style_overrides.get(target))
        cdlg = PresetColorDialog(QColor(cur_color), f"选择 {sample_display_name(target)} 颜色", parent=self.window(), enableAlpha=False)
        if cdlg.exec():
            self._style_overrides[target] = (cdlg.color.name(), marker, hollow)
            self._refresh_all_views()

    def _open_curve_style_dialog(self) -> None:
        if not self._paths:
            show_toast(self, "暂无曲线", "请先导入剖面 CSV。", level="warning")
            return
        dlg = _CurveStyleDialog(
            self._paths,
            self._visible_paths,
            self._palette_key(),
            self._symbol_key(),
            self._style_overrides,
            parent=self.window(),
        )
        if dlg.exec():
            vis, ov = dlg.result_styles()
            self._visible_paths = vis
            self._style_overrides = ov
            self._refresh_all_views()

    # ---- Scale & Range Presets ----

    def _dismiss_log_warn(self) -> None:
        self._log_warn_dismissed = True
        self.log_warn_banner.setVisible(False)

    def _on_scale_changed(self, *_args) -> None:
        self._x_scale = "log" if self.btn_x_scale.isChecked() else "linear"
        self._y_scale = "log" if self.btn_y_scale.isChecked() else "linear"
        self.btn_x_scale.setText("X: 对数" if self._x_scale == "log" else "X: 线性")
        self.btn_y_scale.setText("Y: 对数" if self._y_scale == "log" else "Y: 线性")
        self.btn_loglog.blockSignals(True)
        self.btn_loglog.setChecked(self._x_scale == "log" and self._y_scale == "log")
        self.btn_loglog.blockSignals(False)
        self._log_warn_dismissed = False
        apply_toggle_accent(self._seg_btns)
        self._redraw_chart()
        self._rebuild_fit_table()

    def _on_fit_space_changed(self, idx: int) -> None:
        self._fit_in_axis_space = idx == 1
        apply_toggle_accent(self._seg_btns)
        self._redraw_chart()
        self._rebuild_fit_table()

    def _on_create_mode_toggled(self, checked: bool) -> None:
        self._create_interval_mode = bool(checked)
        apply_toggle_accent(self._seg_btns)
        self.canvas.setCursor(Qt.CrossCursor if checked else Qt.ArrowCursor)

    def _preset_auto_range(self) -> None:
        for ed in (self.xmin_edit, self.xmax_edit, self.ymin_edit, self.ymax_edit):
            ed.clear()
        self._redraw_chart()

    def _preset_post_peak(self) -> None:
        self.xmin_edit.setText("0")
        self.xmax_edit.clear()
        self.ymin_edit.setText("0")
        self.ymax_edit.clear()
        self._redraw_chart()

    def _preset_log_log(self) -> None:
        target = not (self.btn_x_scale.isChecked() and self.btn_y_scale.isChecked())
        self.btn_x_scale.blockSignals(True)
        self.btn_y_scale.blockSignals(True)
        self.btn_x_scale.setChecked(target)
        self.btn_y_scale.setChecked(target)
        self.btn_x_scale.blockSignals(False)
        self.btn_y_scale.blockSignals(False)
        self._on_scale_changed()

    @staticmethod
    def _parse_opt_float(edit: LineEdit) -> float | None:
        txt = edit.text().strip()
        if not txt:
            return None
        try:
            v = float(txt)
            return v if math.isfinite(v) else None
        except ValueError:
            return None

    # ---- Interval Cards ----

    def _rebuild_interval_cards(self) -> None:
        while self.interval_layout.count():
            item = self.interval_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._interval_cards.clear()

        for idx, intv in enumerate(self._intervals):
            color_hex = intv.color.strip() if intv.color and intv.color.strip() else INTERVAL_STYLES[idx % len(INTERVAL_STYLES)][0]
            card = _IntervalCard(intv, color_hex, idx, self.interval_container)
            card.changed.connect(self._sync_intervals_from_cards)
            card.delete_requested.connect(self._remove_interval_card)
            self.interval_layout.addWidget(card)
            self._interval_cards.append(card)
        self.interval_layout.addStretch(1)
        self.interval_count_lbl.setText(f"{len(self._intervals)} 个区间")

    def _sync_intervals_from_cards(self) -> None:
        self._intervals = [c.to_interval() for c in self._interval_cards]
        self._redraw_chart()
        self._rebuild_fit_table()

    def _remove_interval_card(self, card: _IntervalCard) -> None:
        if card in self._interval_cards:
            idx = self._interval_cards.index(card)
            self._intervals.pop(idx)
            self._rebuild_interval_cards()
            self._redraw_chart()
            self._rebuild_fit_table()

    def _add_interval(self) -> None:
        last_end = max((max(i.start_ns, i.end_ns) for i in self._intervals), default=0.0)
        self._intervals.append(LinearFitInterval(f"区间 R{len(self._intervals) + 1}", last_end, last_end + 2.0, True))
        self._rebuild_interval_cards()
        self._redraw_chart()
        self._rebuild_fit_table()

    def _reset_intervals(self) -> None:
        self._intervals = self._default_intervals()
        self._rebuild_interval_cards()
        self._redraw_chart()
        self._rebuild_fit_table()

    def _clear_intervals(self) -> None:
        self._intervals.clear()
        self._rebuild_interval_cards()
        self._redraw_chart()
        self._rebuild_fit_table()

    # ---- Smart Interval Drag / Edge Resize / Create on Canvas ----

    def _hit_test_interval(self, event) -> tuple[str | None, int | None]:
        """Return ``(action, interval_index)`` with smart overlap priority:
        active interval first, then narrower interval (so inner intervals are never buried), then later index.
        """
        if event.inaxes is None or event.x is None or not self._intervals:
            return None, None
        ax = event.inaxes
        is_log_x = self._x_scale == "log"
        edge_tol_px = 9.0

        edge_hits: list[tuple[tuple[int, float, int], str, int]] = []
        body_hits: list[tuple[tuple[int, float, int], str, int]] = []

        for idx, intv in enumerate(self._intervals):
            if not intv.enabled:
                continue
            lo = min(intv.start_ns, intv.end_ns)
            hi = max(intv.start_ns, intv.end_ns)
            if is_log_x and hi <= 0:
                continue
            draw_lo = max(1e-4, lo) if is_log_x else lo
            px_lo = float(ax.transData.transform((draw_lo, 0.0))[0])
            px_hi = float(ax.transData.transform((hi, 0.0))[0])
            width = max(1e-9, hi - draw_lo)
            prio = (0 if idx == self._active_interval_idx else 1, width, -idx)

            d_lo = abs(float(event.x) - px_lo)
            d_hi = abs(float(event.x) - px_hi)
            if d_lo <= edge_tol_px or d_hi <= edge_tol_px:
                act = "resize_start" if d_lo <= d_hi else "resize_end"
                edge_hits.append((prio, act, idx))
            elif px_lo < float(event.x) < px_hi:
                body_hits.append((prio, "move", idx))

        if edge_hits:
            edge_hits.sort(key=lambda item: item[0])
            return edge_hits[0][1], edge_hits[0][2]
        if body_hits:
            body_hits.sort(key=lambda item: item[0])
            return body_hits[0][1], body_hits[0][2]
        return None, None

    def _on_canvas_press(self, event) -> None:
        if event.inaxes is None or event.button != 1 or event.xdata is None:
            return
        if self._create_interval_mode:
            self._drag_mode = "create"
            self._drag_start_x = float(event.xdata)
            return

        act, idx = self._hit_test_interval(event)
        if act is not None and idx is not None:
            self._active_interval_idx = idx
            self._drag_mode = act
            self._drag_interval_idx = idx
            self._drag_start_x = float(event.xdata)
            intv = self._intervals[idx]
            self._drag_orig_bounds = (min(intv.start_ns, intv.end_ns), max(intv.start_ns, intv.end_ns))
            self.canvas.setCursor(Qt.SizeHorCursor if act != "move" else Qt.ClosedHandCursor)
            self._redraw_chart()

    def _on_canvas_move(self, event) -> None:
        if event.inaxes is None or event.xdata is None:
            return
        if self._drag_mode is None:
            if self._create_interval_mode:
                self.canvas.setCursor(Qt.CrossCursor)
                return
            act, _ = self._hit_test_interval(event)
            if act in ("resize_start", "resize_end"):
                self.canvas.setCursor(Qt.SizeHorCursor)
            elif act == "move":
                self.canvas.setCursor(Qt.OpenHandCursor)
            else:
                self.canvas.setCursor(Qt.ArrowCursor)
            return

        if self._drag_mode == "create" and self._drag_start_x is not None:
            if self._drag_span is not None:
                try:
                    self._drag_span.remove()
                except Exception:
                    pass
                self._drag_span = None
            lo = min(self._drag_start_x, float(event.xdata))
            hi = max(self._drag_start_x, float(event.xdata))
            self._drag_span = event.inaxes.axvspan(lo, hi, color="#25e69f", alpha=0.22, zorder=5)
            self.canvas.draw_idle()
            return

        if (
            self._drag_interval_idx is not None
            and self._drag_orig_bounds is not None
            and self._drag_start_x is not None
            and 0 <= self._drag_interval_idx < len(self._intervals)
        ):
            orig_lo, orig_hi = self._drag_orig_bounds
            cur_x = float(event.xdata)
            is_log_x = self._x_scale == "log"
            min_gap = 1e-3
            if self._drag_mode == "move":
                if is_log_x and self._drag_start_x > 0 and cur_x > 0 and orig_lo > 0:
                    ratio = cur_x / self._drag_start_x
                    new_lo, new_hi = max(1e-4, orig_lo * ratio), max(2e-4, orig_hi * ratio)
                else:
                    dx = cur_x - self._drag_start_x
                    new_lo, new_hi = orig_lo + dx, orig_hi + dx
                    if is_log_x and new_lo <= 1e-4:
                        shift = 1e-4 - new_lo
                        new_lo += shift
                        new_hi += shift
            elif self._drag_mode == "resize_start":
                new_lo = min(cur_x, orig_hi - min_gap)
                if is_log_x:
                    new_lo = max(1e-4, new_lo)
                new_hi = orig_hi
            else:
                new_lo = orig_lo
                new_hi = max(cur_x, orig_lo + min_gap)

            intv = self._intervals[self._drag_interval_idx]
            intv.start_ns = round(new_lo, 3)
            intv.end_ns = round(new_hi, 3)
            if 0 <= self._drag_interval_idx < len(self._interval_cards):
                card = self._interval_cards[self._drag_interval_idx]
                card.start_spin.blockSignals(True)
                card.end_spin.blockSignals(True)
                card.start_spin.setValue(intv.start_ns)
                card.end_spin.setValue(intv.end_ns)
                card.start_spin.blockSignals(False)
                card.end_spin.blockSignals(False)
            self._redraw_chart()

    def _on_canvas_release(self, event) -> None:
        if self._drag_mode is None:
            return
        mode = self._drag_mode
        start_x = self._drag_start_x
        self._drag_mode = None
        self._drag_start_x = None
        self._drag_interval_idx = None
        self._drag_orig_bounds = None

        if self._drag_span is not None:
            try:
                self._drag_span.remove()
            except Exception:
                pass
            self._drag_span = None

        if mode == "create":
            self.drag_create_btn.setChecked(False)
            self.canvas.setCursor(Qt.ArrowCursor)
            if event.inaxes is not None and event.xdata is not None and start_x is not None:
                end_x = float(event.xdata)
                if abs(end_x - start_x) >= 1e-3:
                    lo, hi = sorted((start_x, end_x))
                    self._intervals.append(LinearFitInterval(f"拖选区间 R{len(self._intervals) + 1}", round(lo, 3), round(hi, 3), True))
                    self._active_interval_idx = len(self._intervals) - 1
                    self._rebuild_interval_cards()
                    self._redraw_chart()
                    self._rebuild_fit_table()
                    return
            self.canvas.draw_idle()
            return

        # Finished moving or resizing an existing interval -> sync cards & OLS table
        self.canvas.setCursor(Qt.ArrowCursor)
        self._rebuild_interval_cards()
        self._redraw_chart()
        self._rebuild_fit_table()

    # ---- Rendering & Fit Table ----

    def _visible_series_entries(self) -> list[tuple[MsdSeries, int, tuple[str, str, bool] | None]]:
        entries: list[tuple[MsdSeries, int, tuple[str, str, bool] | None]] = []
        for idx, p in enumerate(self._paths):
            if p not in self._visible_paths:
                continue
            s = self._series_cache.get((p, self._model_name))
            if s is not None:
                entries.append((s, idx, self._style_overrides.get(p)))
        return entries

    def _refresh_all_views(self) -> None:
        self._rebuild_fit_queue_table()
        self._rebuild_legend_pills()
        self._redraw_chart()
        self._rebuild_fit_table()

    def _redraw_chart(self) -> None:
        pal = current_palette(qconfig.theme)
        self.canvas.setAttribute(Qt.WA_TranslucentBackground, False)
        self.canvas.setStyleSheet(f"background-color: {pal.canvas_bg};")
        self.figure.clear()
        self.figure.patch.set_facecolor(pal.canvas_bg)
        ax = self.figure.add_subplot(111)
        ax.set_facecolor(pal.canvas_bg)

        entries = self._visible_series_entries()
        if not entries:
            ax.set_axis_off()
            ax.text(
                0.5, 0.5, "请导入剖面 CSV 并执行 Origin 拟合以展示 MSD 扩散曲线",
                transform=ax.transAxes, ha="center", va="center",
                fontfamily=self._chart_font, color=pal.caption, fontsize=10.5,
            )
            self.log_warn_banner.setVisible(False)
            self.canvas.draw_idle()
            return

        hidden_total, hidden_notes = render_msd_axes(
            ax,
            entries,
            self._intervals,
            model_name=self._model_name,
            x_scale=self._x_scale,
            y_scale=self._y_scale,
            x_min=self._parse_opt_float(self.xmin_edit),
            x_max=self._parse_opt_float(self.xmax_edit),
            y_min=self._parse_opt_float(self.ymin_edit),
            y_max=self._parse_opt_float(self.ymax_edit),
            palette_key=self._palette_key(),
            symbol_set_key=self._symbol_key(),
            symbol_size=float(self.symbol_size_spin.value()),
            point_skip=int(self.point_skip_spin.value()),
            title=f"MSD 扩散演化 · {self._model_name}",
            annotate_fits=False,
            fit_in_axis_space=self._fit_in_axis_space,
            active_interval_index=self._active_interval_idx,
            chart_font=self._chart_font,
            foreground=pal.canvas_fg,
            grid_color=pal.canvas_grid,
            bg_color=pal.canvas_bg,
        )
        self._msd_ax = ax
        if hidden_total > 0 and not self._log_warn_dismissed:
            detail = "；".join(hidden_notes[:4])
            mode_note = "当前坐标空间拟合仅使用正值数据点。" if self._fit_in_axis_space else "原始空间线性回归与下方结果表不受影响。"
            self.log_warn_lbl.setText(f"对数坐标下已自动隐藏 {hidden_total} 个非正数据点（{detail}）。{mode_note}")
            self.log_warn_banner.setVisible(True)
        else:
            self.log_warn_banner.setVisible(False)
        self.canvas.draw_idle()

    def _rebuild_fit_table(self) -> None:
        entries = self._visible_series_entries()
        use_log_x = self._fit_in_axis_space and self._x_scale == "log"
        use_log_y = self._fit_in_axis_space and self._y_scale == "log"
        if use_log_x and use_log_y:
            self.fit_table.setHorizontalHeaderLabels(
                ["区间", "样品", "时间范围 (ns)", "有效 N", "扩散指数 α (log-log)", "截距 log₁₀(A)", "R²", "模型说明"]
            )
        elif use_log_x or use_log_y:
            self.fit_table.setHorizontalHeaderLabels(
                ["区间", "样品", "时间范围 (ns)", "有效 N", "斜率 k (对数空间)", "截距 b", "R²", "拟合空间"]
            )
        else:
            self.fit_table.setHorizontalHeaderLabels(
                ["区间", "样品", "时间范围 (ns)", "有效 N", "斜率 k (µm²/ns)", "截距 b (µm²)", "R²", "D = k/2 (cm²/s)"]
            )

        rows: list[tuple[str, str, str, int, float, float, float, str]] = []
        for intv in self._intervals:
            if not intv.enabled:
                continue
            lo = min(intv.start_ns, intv.end_ns)
            hi = max(intv.start_ns, intv.end_ns)
            for s, _, _ in entries:
                res = fit_linear_interval(
                    s.time_ns,
                    s.msd_um2,
                    lo,
                    hi,
                    interval_name=intv.name,
                    sample_name=sample_display_name(s.path),
                    x_scale=self._x_scale,
                    y_scale=self._y_scale,
                    fit_in_axis_space=self._fit_in_axis_space,
                )
                if res.is_raw_linear:
                    extra = f"{res.diffusivity_cm2_s:.4g}" if math.isfinite(res.diffusivity_cm2_s) else "--"
                elif res.is_log_log:
                    extra = f"幂律 α={res.slope:.3f}" if math.isfinite(res.slope) else "--"
                else:
                    extra = f"X:{res.x_scale}/Y:{res.y_scale}"
                rows.append((
                    res.interval_name,
                    res.sample_name,
                    f"{lo:.3g} ~ {hi:.3g}",
                    res.valid_points,
                    res.slope,
                    res.intercept,
                    res.r_squared,
                    extra,
                ))
        self._last_fit_rows = rows
        self.fit_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            vals = [
                row[0],
                row[1],
                row[2],
                str(row[3]),
                f"{row[4]:.5g}" if math.isfinite(row[4]) else "--",
                f"{row[5]:.5g}" if math.isfinite(row[5]) else "--",
                f"{row[6]:.4f}" if math.isfinite(row[6]) else "--",
                row[7],
            ]
            for c, txt in enumerate(vals):
                self.fit_table.setItem(r, c, QTableWidgetItem(txt))

    def _copy_fit_table(self) -> None:
        if not self._last_fit_rows:
            return
        headers = [self.fit_table.horizontalHeaderItem(c).text() for c in range(self.fit_table.columnCount())]
        lines = ["\t".join(headers)]
        for row in self._last_fit_rows:
            lines.append("\t".join([
                row[0], row[1], row[2], str(row[3]),
                f"{row[4]:.6g}" if math.isfinite(row[4]) else "",
                f"{row[5]:.6g}" if math.isfinite(row[5]) else "",
                f"{row[6]:.5f}" if math.isfinite(row[6]) else "",
                row[7],
            ]))
        QApplication.clipboard().setText("\n".join(lines))
        show_toast(self, "已复制结果表", "线性回归结果已复制到剪贴板，可直接粘贴至 Origin / Excel。", level="success")

    def _export_fit_csv(self) -> None:
        if not self._last_fit_rows:
            show_toast(self, "无可导出数据", "当前没有可导出的线性回归结果。", level="warning")
            return
        out_path, _ = QFileDialog.getSaveFileName(self, "导出拟合结果 CSV", "msd_linear_fits.csv", "CSV 文件 (*.csv)")
        if not out_path:
            return
        headers = [self.fit_table.horizontalHeaderItem(c).text() for c in range(self.fit_table.columnCount())]
        with Path(out_path).open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for row in self._last_fit_rows:
                writer.writerow(row)
        show_toast(self, "导出成功", f"已保存拟合结果表：{Path(out_path).name}", level="success")

    # ---- Publication Plot Export ----

    def _render_to_file(
        self,
        out_file: Path,
        entries: list[tuple[MsdSeries, int, tuple[str, str, bool] | None]],
        *,
        dpi: int,
        white_bg: bool,
        annotate: bool,
        title: str,
    ) -> None:
        pal = current_palette(qconfig.theme)
        bg = "#ffffff" if white_bg else pal.canvas_bg
        fg = "#111827" if white_bg else pal.canvas_fg
        grid = "#cbd5e1" if white_bg else pal.canvas_grid
        fig = Figure(figsize=(7.2, 5.0), dpi=dpi)
        fig.patch.set_facecolor(bg)
        ax = fig.add_subplot(111)
        ax.set_facecolor(bg)
        render_msd_axes(
            ax,
            entries,
            self._intervals,
            model_name=self._model_name,
            x_scale=self._x_scale,
            y_scale=self._y_scale,
            x_min=self._parse_opt_float(self.xmin_edit),
            x_max=self._parse_opt_float(self.xmax_edit),
            y_min=self._parse_opt_float(self.ymin_edit),
            y_max=self._parse_opt_float(self.ymax_edit),
            palette_key=self._palette_key(),
            symbol_set_key=self._symbol_key(),
            symbol_size=float(self.symbol_size_spin.value()),
            point_skip=int(self.point_skip_spin.value()),
            title=title,
            annotate_fits=annotate,
            fit_in_axis_space=self._fit_in_axis_space,
            chart_font=self._chart_font,
            foreground=fg,
            grid_color=grid,
            bg_color=bg,
        )
        fig.tight_layout()
        fig.savefig(out_file, dpi=dpi, facecolor=bg)

    def _quick_export_overlay(self) -> None:
        entries = self._visible_series_entries()
        if not entries:
            show_toast(self, "无可导出曲线", "请先执行 Origin 拟合并至少保持一个样品可见。", level="warning")
            return
        out_path, _ = QFileDialog.getSaveFileName(self, "导出 MSD 叠加图", f"MSD_Overlay_{self._model_name}.png", "PNG 图片 (*.png)")
        if not out_path:
            return
        self._render_to_file(
            Path(out_path),
            entries,
            dpi=300,
            white_bg=True,
            annotate=True,
            title=f"MSD 扩散演化叠加图 · {self._model_name}",
        )
        show_toast(self, "导出叠加图成功", f"已保存：{Path(out_path).name}", level="success")

    def _write_scatter_csv(self, out_file: Path, entries: list[tuple[MsdSeries, int, tuple[str, str, bool] | None]]) -> None:
        """Export current visible MSD scatter data as Origin-ready multi-column CSV."""
        max_len = max((len(e[0].time_ns) for e in entries), default=0)
        headers: list[str] = []
        for s, _, _ in entries:
            sname = sample_display_name(s.path)
            headers.extend([f"{sname}_Time_ns", f"{sname}_MSD_um2"])
        with out_file.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for i in range(max_len):
                row: list[str] = []
                for s, _, _ in entries:
                    if i < len(s.time_ns):
                        tv = s.time_ns[i]
                        yv = s.msd_um2[i]
                        row.append(f"{tv:.6g}" if np.isfinite(tv) else "")
                        row.append(f"{yv:.6g}" if np.isfinite(yv) else "")
                    else:
                        row.extend(["", ""])
                writer.writerow(row)

    def _export_scatter_csv(self) -> None:
        entries = self._visible_series_entries()
        if not entries:
            show_toast(self, "无可导出数据", "请先执行 Origin 拟合并至少保持一个样品可见。", level="warning")
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出 Origin 散点图原始数据 CSV", f"MSD_Scatter_{self._model_name}.csv", "CSV 文件 (*.csv)"
        )
        if not out_path:
            return
        self._write_scatter_csv(Path(out_path), entries)
        show_toast(self, "导出散点数据成功", f"已保存：{Path(out_path).name}", level="success")

    def _open_export_dialog(self) -> None:
        entries = self._visible_series_entries()
        if not entries:
            show_toast(self, "无可导出曲线", "请先执行 Origin 拟合并至少保持一个样品可见。", level="warning")
            return
        dlg = _ExportPlotDialog(self.window())
        if not dlg.exec():
            return
        mode_idx, dpi, white_bg, annotate, export_scatter = dlg.options()
        out_dir_str = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not out_dir_str:
            return
        out_dir = Path(out_dir_str)
        exported = 0
        if mode_idx in (0, 2):
            self._render_to_file(
                out_dir / f"MSD_Overlay_{self._model_name}_{dpi}dpi.png",
                entries,
                dpi=dpi,
                white_bg=white_bg,
                annotate=annotate,
                title=f"MSD 扩散演化叠加图 · {self._model_name}",
            )
            exported += 1
        if mode_idx in (1, 2):
            for entry in entries:
                sname = sample_display_name(entry[0].path)
                self._render_to_file(
                    out_dir / f"MSD_{sname}_{self._model_name}_{dpi}dpi.png",
                    [entry],
                    dpi=dpi,
                    white_bg=white_bg,
                    annotate=annotate,
                    title=f"{sname} · MSD ({self._model_name})",
                )
                exported += 1
        if export_scatter:
            self._write_scatter_csv(out_dir / f"MSD_Scatter_{self._model_name}.csv", entries)
            exported += 1
