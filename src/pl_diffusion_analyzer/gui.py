"""Main window and entry point for PL Diffusion Analyzer v2.0."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon,
    PushButton,
    StrongBodyLabel,
    SystemThemeListener,
    Theme,
    TogglePushButton,
    qconfig,
    setTheme,
    setThemeColor,
)

from .msd_pages import ExportResultsPage, MsdAnalysisPage
from .preview_page import PreviewExportPage
from .spotlight_tour import SpotlightTourOverlay, TourStep
from .theme import (
    ACCENT_HEX,
    current_palette,
    pill_badge_qss,
    root_qss,
    segment_button_qss,
)

APP_NAME = "PL Diffusion Analyzer"
APP_VERSION = "2.0"


def _asset_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "assets" / name


def _load_app_icon() -> QIcon:
    for fname in ("asc_pl_processor.ico", "asc_pl_processor_icon_256.png", "asc_pl_processor_icon_64.png"):
        p = _asset_path(fname)
        if p.exists():
            return QIcon(str(p))
    return QIcon()


class MainWindow(QMainWindow):
    """PL Diffusion Analyzer v2.0 primary Fluent workstation window."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.setWindowIcon(_load_app_icon())
        self.resize(1440, 880)
        self.setMinimumSize(1120, 700)
        self.setAcceptDrops(True)

        self._theme_mode = "auto"  # 'auto' | 'light' | 'dark'
        self._counts = [0, 0, 0]
        self._nav_buttons: list[TogglePushButton] = []

        # Root mica container
        self._root = QWidget(self)
        self._root.setObjectName("micaRoot")
        self.setCentralWidget(self._root)
        root_lay = QVBoxLayout(self._root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # ---- 48px Unified Topbar ----
        self.topbar = QFrame(self._root)
        self.topbar.setObjectName("topHeaderBar")
        self.topbar.setFixedHeight(50)
        tb_lay = QHBoxLayout(self.topbar)
        tb_lay.setContentsMargins(14, 0, 14, 0)
        tb_lay.setSpacing(12)

        # Brand mark
        brand_row = QHBoxLayout()
        brand_row.setSpacing(8)
        self._logo_lbl = QLabel(self.topbar)
        logo_p = _asset_path("asc_pl_processor_icon_64.png")
        if logo_p.exists():
            pm = QPixmap(str(logo_p)).scaled(26, 26, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self._logo_lbl.setPixmap(pm)
        self._logo_lbl.setFixedSize(28, 28)
        brand_row.addWidget(self._logo_lbl)

        title_col = QHBoxLayout()
        title_col.setSpacing(6)
        self._brand_title = StrongBodyLabel(APP_NAME, self.topbar)
        self._brand_title.setStyleSheet("font-size: 14.5px; font-weight: 700;")
        self._ver_badge = CaptionLabel(f"v{APP_VERSION}", self.topbar)
        title_col.addWidget(self._brand_title)
        title_col.addWidget(self._ver_badge)
        brand_row.addLayout(title_col)
        tb_lay.addLayout(brand_row)
        tb_lay.addStretch(1)

        # Center Capsule 3-Step Workflow Navigation
        self.nav_pill = QFrame(self.topbar)
        self.nav_pill.setObjectName("workflowNavPill")
        pill_lay = QHBoxLayout(self.nav_pill)
        pill_lay.setContentsMargins(4, 3, 4, 3)
        pill_lay.setSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        nav_labels = [
            "1  PL 预览与导出 (0)",
            "2  导出结果 (0)",
            "3  MSD 分析 (0)",
        ]
        for idx, text in enumerate(nav_labels):
            btn = TogglePushButton(text, self.nav_pill)
            btn.setFixedHeight(32)
            if idx == 0:
                btn.setChecked(True)
            self.nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            pill_lay.addWidget(btn)
        self.nav_group.idClicked.connect(self.switch_page)
        tb_lay.addWidget(self.nav_pill)
        tb_lay.addStretch(1)

        # Right Utilities: Guided Tour + Theme Switcher
        self.tour_btn = PushButton("使用引导", self.topbar)
        self.tour_btn.setIcon(FluentIcon.HELP)
        self.tour_btn.setFixedHeight(30)
        self.tour_btn.clicked.connect(lambda: self.tour_overlay.start(0))
        tb_lay.addWidget(self.tour_btn)

        self.theme_combo = ComboBox(self.topbar)
        self.theme_combo.addItems(["自动 (跟随系统)", "浅色工作室", "深色实验室"])
        self.theme_combo.setCurrentIndex(0)
        self.theme_combo.setFixedWidth(136)
        self.theme_combo.setFixedHeight(30)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)
        tb_lay.addWidget(self.theme_combo)

        root_lay.addWidget(self.topbar)

        # ---- 3-Page Stacked Workstation ----
        self.stack = QStackedWidget(self._root)
        self.preview_page = PreviewExportPage(parent=self.stack)
        self.export_results_page = ExportResultsPage(parent=self.stack)
        self.msd_page = MsdAnalysisPage(parent=self.stack)

        self.stack.addWidget(self.preview_page)
        self.stack.addWidget(self.export_results_page)
        self.stack.addWidget(self.msd_page)
        root_lay.addWidget(self.stack, 1)

        # ---- Cross-Page Signal Wiring ----
        self.preview_page.queue_count_changed.connect(lambda n: self._update_nav_count(0, n))
        self.preview_page.batch_exported.connect(self._on_batch_exported)
        self.preview_page.goto_exports_requested.connect(lambda: self.switch_page(1))

        self.export_results_page.export_count_changed.connect(lambda n: self._update_nav_count(1, n))
        self.export_results_page.send_to_msd.connect(self._on_send_to_msd)

        self.msd_page.sample_count_changed.connect(lambda n: self._update_nav_count(2, n))

        # ---- 6-Step Interactive Spotlight Tour ----
        self.tour_overlay = SpotlightTourOverlay(
            self,
            [
                TourStep(
                    0,
                    lambda: self.preview_page.import_card,
                    "1. 原生 SDT 内存直通导入",
                    "直接导入或拖入 .sdt 原始二进制文件（同时兼容历史 .asc），无需预先转换中间文件即可极速解析。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.queue_card,
                    "2. 样品队列与峰值定位",
                    "在队列中勾选需要批处理的样品，单击任意行即可在中央热图实时预览，并自动锁定全局时间峰值 t₀。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.heatmap_card,
                    "3. 二维空间热图与斜线追踪",
                    "在二维热图上直接拖拽红色斜线端点，配合右侧“斜线与峰值追踪”内嵌卡片实时校核一维空间扩散剖面。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.export_param_card,
                    "4. 一键批量导出剖面 CSV",
                    "设置空间标定与时间窗口后执行批量导出，生成的剖面 CSV 将自动流转至“导出结果”页。",
                ),
                TourStep(
                    1,
                    lambda: self.export_results_page,
                    "5. 多时刻剖面核查与送入",
                    "在此对比多个延时时刻的归一化/原始剖面曲线，确认质量后一键将勾选样品送入 MSD 扩散分析。",
                ),
                TourStep(
                    2,
                    lambda: self.msd_page,
                    "6. Origin 级 MSD 拟合与出版级导出",
                    "调用 OriginPro 执行 GaussAmp / Gauss 拟合，拖拽画布新建分段线性区间（原始空间 OLS），并导出 300/600 DPI 科研图件。",
                ),
            ],
            switch_tab=self.switch_page,
        )

        # ---- Theme Listener (Default: Theme.AUTO) ----
        self._theme_listener: SystemThemeListener | None = None
        if not self._is_headless():
            self._theme_listener = SystemThemeListener(self)
            self._theme_listener.start()
        qconfig.themeChanged.connect(self._apply_theme_to_tree)

        self._apply_theme_to_tree()

        if not self._is_headless() and SpotlightTourOverlay.should_auto_show():
            QTimer.singleShot(450, lambda: self.tour_overlay.start(0))

    @staticmethod
    def _is_headless() -> bool:
        plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
        return plat in ("offscreen", "minimal") or os.environ.get("PL_DIFFUSION_PACKAGE_SMOKE") == "1"

    def switch_page(self, index: int) -> None:
        if not (0 <= index < self.stack.count()):
            return
        self.stack.setCurrentIndex(index)
        if 0 <= index < len(self._nav_buttons):
            self._nav_buttons[index].setChecked(True)

    def _update_nav_count(self, step_idx: int, count: int) -> None:
        self._counts[step_idx] = max(0, int(count))
        titles = [
            f"1  PL 预览与导出 ({self._counts[0]})",
            f"2  导出结果 ({self._counts[1]})",
            f"3  MSD 分析 ({self._counts[2]})",
        ]
        if 0 <= step_idx < len(self._nav_buttons):
            self._nav_buttons[step_idx].setText(titles[step_idx])

    def _on_batch_exported(self, csv_paths: list[Path]) -> None:
        self.export_results_page.add_csv_files(csv_paths)

    def _on_send_to_msd(self, csv_paths: list[Path]) -> None:
        self.msd_page.load_profile_files(csv_paths, auto_fit=False)
        self.switch_page(2)

    def set_theme_mode(self, mode: str) -> None:
        normalized = mode.strip().lower()
        if normalized == "light":
            self._theme_mode = "light"
            setTheme(Theme.LIGHT)
        elif normalized == "dark":
            self._theme_mode = "dark"
            setTheme(Theme.DARK)
        else:
            self._theme_mode = "auto"
            setTheme(Theme.AUTO)
        setThemeColor(ACCENT_HEX)
        self._apply_theme_to_tree()

    def _on_theme_combo_changed(self, idx: int) -> None:
        self.set_theme_mode(["auto", "light", "dark"][idx] if 0 <= idx <= 2 else "auto")

    def _apply_theme_to_tree(self) -> None:
        pal = current_palette(qconfig.theme)
        # Sync Qt QPalette to prevent Windows OS dark-mode bleed-through in Light Studio mode
        app = QApplication.instance()
        if app is not None:
            qpal = QPalette()
            qpal.setColor(QPalette.Window, QColor(pal.mica_bg))
            qpal.setColor(QPalette.WindowText, QColor(pal.text))
            qpal.setColor(QPalette.Base, QColor(pal.card_bg))
            qpal.setColor(QPalette.AlternateBase, QColor(pal.subtle_bg))
            qpal.setColor(QPalette.Text, QColor(pal.text))
            qpal.setColor(QPalette.Button, QColor(pal.card_bg))
            qpal.setColor(QPalette.ButtonText, QColor(pal.text))
            qpal.setColor(QPalette.Highlight, QColor(ACCENT_HEX))
            qpal.setColor(QPalette.HighlightedText, QColor("#111827"))
            app.setPalette(qpal)

        css = root_qss(pal)
        self.setStyleSheet(css)
        self._root.setStyleSheet(css)
        self._ver_badge.setStyleSheet(pill_badge_qss(pal, kind="accent"))
        nav_qss = segment_button_qss(pal)
        for btn in self._nav_buttons:
            btn.setStyleSheet(nav_qss)
        self.preview_page.refresh_theme()
        self.export_results_page.refresh_theme()
        self.msd_page.refresh_theme()
        self.tour_overlay.refresh_theme()

    # ---- Drag & Drop Support ----

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        raw_paths = [Path(u.toLocalFile()) for u in urls if u.isLocalFile()]
        if not raw_paths:
            return
        csvs = [p for p in raw_paths if p.is_file() and p.suffix.lower() == ".csv"]
        others = [p for p in raw_paths if p not in csvs]
        if others:
            self.preview_page.add_paths(others)
            self.switch_page(0)
        if csvs:
            self.export_results_page.add_csv_files(csvs)
            if not others:
                self.switch_page(1)
        event.acceptProposedAction()

    def closeEvent(self, event) -> None:
        self.preview_page._stop_prefetch()
        self.msd_page.shutdown_worker()
        if self._theme_listener is not None:
            self._theme_listener.terminate()
            self._theme_listener.deleteLater()
            self._theme_listener = None
        super().closeEvent(event)


def _set_windows_app_id() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OptoCode.PLDiffusionAnalyzer.Fluent")
        except Exception:
            pass


def create_main_window() -> MainWindow:
    setThemeColor(ACCENT_HEX)
    setTheme(Theme.AUTO)
    return MainWindow()


def main(argv: list[str] | None = None) -> int:
    _set_windows_app_id()
    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("OptoCode")
    app.setWindowIcon(_load_app_icon())

    window = create_main_window()
    window.show()
    if owns_app:
        return app.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
