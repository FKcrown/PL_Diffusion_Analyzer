"""WinUI 3 MSFluentWindow shell and entry point for PL Diffusion Analyzer."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    IconWidget,
    InfoBadge,
    InfoBar,
    InfoBarPosition,
    MSFluentWindow,
    MessageBox,
    NavigationItemPosition,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    StrongBodyLabel,
    SystemThemeListener,
    Theme,
    TitleLabel,
    isDarkTheme,
    qconfig,
    setTheme,
    setThemeColor,
)

from .msd_pages import ExportResultsPage, MsdAnalysisPage
from .preview_page import PreviewExportPage
from .spotlight_tour import SpotlightTourOverlay, TourStep
from .theme import (
    ACCENT_PRESETS,
    card_qss,
    current_palette,
    get_accent_hex,
    root_qss,
    set_accent_hex,
)
from .updater import RELEASES_PAGE_URL, UPDATE_CHECK_ENABLED, UpdateCheckWorker

APP_NAME = "PL Diffusion Analyzer"
APP_VERSION = "1.1.0"
SETTINGS_ORG = "OptoCode"
SETTINGS_APP = "PLDiffusionAnalyzer"


def _app_settings() -> QSettings:
    return QSettings(SETTINGS_ORG, SETTINGS_APP)


def _load_saved_appearance() -> tuple[str, str, int]:
    settings = _app_settings()
    mode = str(settings.value("appearance/theme_mode", "auto") or "auto").strip().lower()
    if mode not in ("auto", "dark", "light"):
        mode = "auto"
    accent = str(settings.value("appearance/accent_hex", ACCENT_PRESETS[0][1]) or ACCENT_PRESETS[0][1]).strip()
    if not QColor(accent).isValid():
        accent = ACCENT_PRESETS[0][1]
    try:
        material = int(settings.value("appearance/window_material", 0))
    except (TypeError, ValueError):
        material = 0
    if not (0 <= material <= 3):
        material = 0
    return mode, QColor(accent).name(), material


def _asset_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "assets" / name


def _load_app_icon() -> QIcon:
    for fname in ("asc_pl_processor.ico", "asc_pl_processor_icon_256.png", "asc_pl_processor_icon_64.png"):
        p = _asset_path(fname)
        if p.exists():
            return QIcon(str(p))
    return QIcon()


def _color_dot_icon(color_hex: str) -> QIcon:
    pm = QPixmap(14, 14)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color_hex))
    p.drawEllipse(1, 1, 12, 12)
    p.end()
    return QIcon(pm)


class _SettingRowCard(SimpleCardWidget):
    """Compact WinUI 3 style setting card with left icon, title, subtitle, and right-aligned control."""

    def __init__(self, icon: FluentIcon, title: str, subtitle: str, control: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(68)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 10, 18, 10)
        lay.setSpacing(14)

        ico = IconWidget(icon, self)
        ico.setFixedSize(20, 20)
        lay.addWidget(ico)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        text_col.addWidget(StrongBodyLabel(title, self))
        text_col.addWidget(CaptionLabel(subtitle, self))
        lay.addLayout(text_col, 1)
        lay.addWidget(control)


class SettingsPage(ScrollArea):
    """Native WinUI 3 settings page for theme, accent color, window material, and guide."""

    def __init__(self, main_window: MainWindow) -> None:
        super().__init__(main_window)
        self.setObjectName("settingsPage")
        self._win = main_window
        self._syncing = False
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        host = QWidget(self)
        host.setObjectName("transparentHost")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(28, 22, 28, 28)
        lay.setSpacing(14)

        lay.addWidget(TitleLabel("设置", host))

        # Group 1: Appearance
        lay.addWidget(StrongBodyLabel("外观与个性化", host))
        self._cards: list[SimpleCardWidget] = []

        self.theme_combo = ComboBox(host)
        self.theme_combo.addItems(["自动", "深色", "浅色"])
        self.theme_combo.setFixedWidth(160)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        c_theme = _SettingRowCard(
            FluentIcon.BRUSH,
            "应用主题",
            "调整软件的明暗色彩风格，默认自动跟随 Windows 系统主题",
            self.theme_combo,
            host,
        )
        self._cards.append(c_theme)
        lay.addWidget(c_theme)

        self.accent_combo = ComboBox(host)
        for label, hex_val in ACCENT_PRESETS:
            self.accent_combo.addItem(label, icon=_color_dot_icon(hex_val))
        self.accent_combo.setFixedWidth(160)
        self.accent_combo.currentIndexChanged.connect(self._on_accent_changed)
        c_accent = _SettingRowCard(
            FluentIcon.PALETTE,
            "主题强调色",
            "自定义主按钮、选中状态、滑块及高光提示的强调色",
            self.accent_combo,
            host,
        )
        self._cards.append(c_accent)
        lay.addWidget(c_accent)

        self.material_combo = ComboBox(host)
        self.material_combo.addItems(["云母 (Mica)", "云母暗色 (Mica Alt)", "亚克力 (Acrylic)", "无材质 (纯色)"])
        self.material_combo.setFixedWidth(160)
        self.material_combo.currentIndexChanged.connect(self._on_material_changed)
        c_mica = _SettingRowCard(
            FluentIcon.TRANSPARENT,
            "窗口背景材质",
            "选择 Windows 11 半透明云母、亚克力或纯色背景材质",
            self.material_combo,
            host,
        )
        self._cards.append(c_mica)
        lay.addWidget(c_mica)

        # Group 2: Help & About
        lay.addWidget(StrongBodyLabel("帮助与关于", host))
        tour_btn = PushButton("启动引导", host)
        tour_btn.setIcon(FluentIcon.HELP)
        tour_btn.clicked.connect(lambda: self._win.tour_overlay.start(0))
        c_tour = _SettingRowCard(
            FluentIcon.HELP,
            "新手交互引导",
            "高亮演示 SDT 直通导入、二维斜线追踪、导出核查与 Origin MSD 拟合流程",
            tour_btn,
            host,
        )
        self._cards.append(c_tour)
        lay.addWidget(c_tour)

        self._update_worker: UpdateCheckWorker | None = None
        self.update_btn: PushButton | None = None
        if UPDATE_CHECK_ENABLED:
            self.update_btn = PushButton("检查更新", host)
            self.update_btn.setIcon(FluentIcon.SYNC)
            self.update_btn.clicked.connect(self._on_check_update)
            c_update = _SettingRowCard(
                FluentIcon.UPDATE,
                "软件更新",
                f"当前版本 v{APP_VERSION}，点击检查 GitHub Releases 最新版本",
                self.update_btn,
                host,
            )
            self._cards.append(c_update)
            lay.addWidget(c_update)

        ver_lbl = BodyLabel(APP_NAME, host)
        c_about = _SettingRowCard(
            FluentIcon.INFO,
            "关于软件",
            "PySide6 + WinUI 3 Fluent Design · 支持原生 .sdt 二进制内存直通与 OriginPro 独立进程拟合",
            ver_lbl,
            host,
        )
        self._cards.append(c_about)
        lay.addWidget(c_about)
        lay.addStretch(1)

        self.setWidget(host)
        self.enableTransparentBackground()

    def _on_theme_changed(self, idx: int) -> None:
        if self._syncing:
            return
        self._win.set_theme_mode(["auto", "dark", "light"][idx] if 0 <= idx <= 2 else "auto")

    def _on_accent_changed(self, idx: int) -> None:
        if self._syncing:
            return
        if 0 <= idx < len(ACCENT_PRESETS):
            self._win.set_accent_color(ACCENT_PRESETS[idx][1])

    def _on_material_changed(self, idx: int) -> None:
        if self._syncing:
            return
        self._win.set_window_material(idx)

    def _on_check_update(self) -> None:
        if not UPDATE_CHECK_ENABLED or self.update_btn is None:
            return
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        self.update_btn.setEnabled(False)
        self.update_btn.setText("检查中...")
        worker = UpdateCheckWorker(APP_VERSION, self)
        worker.check_finished.connect(self._on_update_checked)
        worker.check_failed.connect(self._on_update_failed)
        worker.finished.connect(self._cleanup_update_worker)
        self._update_worker = worker
        worker.start()

    def _cleanup_update_worker(self) -> None:
        if self.update_btn is not None:
            self.update_btn.setEnabled(True)
            self.update_btn.setText("检查更新")
        if self._update_worker is not None:
            self._update_worker.deleteLater()
            self._update_worker = None

    def _on_update_checked(self, info: dict) -> None:
        tag = str(info.get("tag_name") or "")
        url = str(info.get("html_url") or RELEASES_PAGE_URL)
        body = str(info.get("body") or "").strip()
        if info.get("has_update"):
            detail = f"发现新版本 {tag}（当前版本 v{APP_VERSION}）。"
            if body:
                snippet = body[:360] + ("..." if len(body) > 360 else "")
                detail += f"\n\n更新内容：\n{snippet}"
            box = MessageBox("发现新版本", detail, self._win)
            box.yesButton.setText("前往下载")
            box.cancelButton.setText("稍后再说")
            if box.exec():
                QDesktopServices.openUrl(QUrl(url))
        else:
            InfoBar.success(
                title="已是最新版本",
                content=f"当前版本 v{APP_VERSION} 已是最新（远程最新：{tag}）。",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self._win,
            )

    def _on_update_failed(self, message: str) -> None:
        InfoBar.warning(
            title="检查更新失败",
            content=message,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self._win,
        )

    def sync_appearance_controls(self, mode: str, accent_hex: str, material_idx: int) -> None:
        self._syncing = True
        try:
            mode_idx = {"auto": 0, "dark": 1, "light": 2}.get(mode, 0)
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(mode_idx)
            self.theme_combo.blockSignals(False)

            target_hex = QColor(accent_hex).name().lower()
            accent_idx = 0
            for idx, (_, preset_hex) in enumerate(ACCENT_PRESETS):
                if QColor(preset_hex).name().lower() == target_hex:
                    accent_idx = idx
                    break
            self.accent_combo.blockSignals(True)
            self.accent_combo.setCurrentIndex(accent_idx)
            self.accent_combo.blockSignals(False)

            self.material_combo.blockSignals(True)
            self.material_combo.setCurrentIndex(max(0, min(material_idx, 3)))
            self.material_combo.blockSignals(False)
        finally:
            self._syncing = False

    def refresh_theme(self) -> None:
        pal = current_palette(qconfig.theme)
        css = card_qss(pal)
        for c in self._cards:
            c.setStyleSheet(css)


class MainWindow(MSFluentWindow):
    """PL Diffusion Analyzer authentic WinUI 3 MSFluentWindow workstation."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(_load_app_icon())
        self.resize(1460, 890)
        self.setMinimumSize(1300, 760)
        self.setAcceptDrops(True)

        saved_mode, saved_accent, saved_material = _load_saved_appearance()
        self._theme_mode = saved_mode  # 'auto' | 'light' | 'dark'
        self._material_idx = saved_material  # 0=Mica, 1=Mica Alt, 2=Acrylic, 3=Solid
        set_accent_hex(saved_accent)
        self._counts = [0, 0, 0]
        self._nav_badges: dict[int, InfoBadge] = {}

        # Apply saved Windows 11 translucency material in interactive mode
        self.set_window_material(self._material_idx, persist=False)

        # ---- 3 Primary Pages + WinUI 3 Settings Page ----
        self.preview_page = PreviewExportPage(parent=self)
        self.preview_page.setObjectName("previewPage")
        self.export_results_page = ExportResultsPage(parent=self)
        self.export_results_page.setObjectName("exportResultsPage")
        self.msd_page = MsdAnalysisPage(parent=self)
        self.msd_page.setObjectName("msdPage")
        self.settings_page = SettingsPage(self)

        # Compatibility alias for stackedWidget
        self.stack = self.stackedWidget
        self._pages = [self.preview_page, self.export_results_page, self.msd_page, self.settings_page]

        self._nav_items = [
            self.addSubInterface(self.preview_page, FluentIcon.PHOTO, "预览", position=NavigationItemPosition.TOP),
            self.addSubInterface(self.export_results_page, FluentIcon.DOCUMENT, "结果", position=NavigationItemPosition.TOP),
            self.addSubInterface(self.msd_page, FluentIcon.SPEED_HIGH, "MSD", position=NavigationItemPosition.TOP),
        ]
        self.navigationInterface.addItem(
            routeKey="guidedTourAction",
            icon=FluentIcon.HELP,
            text="引导",
            onClick=lambda: self.tour_overlay.start(0),
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self.addSubInterface(self.settings_page, FluentIcon.SETTING, "设置", position=NavigationItemPosition.BOTTOM)

        # ---- Cross-Page Signal Wiring ----
        self.preview_page.queue_count_changed.connect(lambda n: self._update_nav_count(0, n))
        self.preview_page.batch_exported.connect(self._on_batch_exported)
        self.preview_page.goto_exports_requested.connect(lambda: self.switch_page(1))

        self.export_results_page.export_count_changed.connect(lambda n: self._update_nav_count(1, n))
        self.export_results_page.back_requested.connect(lambda: self.switch_page(0))
        self.export_results_page.send_to_msd.connect(self._on_send_to_msd)
        self.export_results_page.set_default_export_dir(self.preview_page.csv_directory)

        self.msd_page.sample_count_changed.connect(lambda n: self._update_nav_count(2, n))

        # ---- 9-Step Interactive Spotlight Tour ----
        self.tour_overlay = SpotlightTourOverlay(
            self,
            [
                TourStep(
                    0,
                    lambda: self.preview_page.import_card,
                    "1. 导入 .sdt / .asc 数据",
                    "直接导入或拖入 .sdt 原始二进制文件（同时支持 .asc），默认内存直通极速解析，也可勾选额外另存 ASC。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.queue_card,
                    "2. 批处理队列与静默预加载",
                    "在队列中勾选待导出样品，单击任意行实时预览；浏览当前样品时，后台会自动预加载其余文件的峰值热图。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.heatmap_card,
                    "3. 二维强度热图与时间轴",
                    "点击画布定位光标、切换色图，拖动下方时间轴或点击“峰值时刻 / 峰值位置”快速校准空间与时间原点。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.profile_card,
                    "4. 一维剖面预览与逐帧追峰",
                    "切换 X / Y / 斜向剖面，开启“逐帧追峰”自动抵消光斑漂移；点击“斜线设置”可在右侧切换斜向采样配置面板。",
                ),
                TourStep(
                    0,
                    lambda: self.preview_page.export_param_card,
                    "5. 批量导出空间剖面 CSV",
                    "设置像素标定、时间步长与导出方向后执行批量导出，完成后可一键跳转到“结果”页核查。",
                ),
                TourStep(
                    1,
                    lambda: [self.export_results_page.left_card, self.export_results_page.pv_card],
                    "6. 多时刻剖面核查与导出目录",
                    "在此对比多个延时时刻的归一化/原始剖面曲线，可一键“打开导出目录”，确认质量后送入 MSD 分析。",
                ),
                TourStep(
                    2,
                    lambda: self.msd_page.model_card,
                    "7. Origin 高斯拟合与队列管理",
                    "选择 GaussAmp / Gauss 模型并执行 OriginPro 高斯拟合（支持随时暂停或停止）；右下角可随时增删或清空样品队列。",
                ),
                TourStep(
                    2,
                    lambda: [self.msd_page.axis_card, self.msd_page.chart_card],
                    "8. 双对数坐标与交互式曲线",
                    "一键切换“双对数”与“当前坐标”拟合（如幂律扩散指数 α）；在画布拖拽区间平移或调边界，左键胶囊显隐、右键改色。",
                ),
                TourStep(
                    2,
                    lambda: [self.msd_page.right_card, self.msd_page.res_card],
                    "9. 区间管理与出版级导出",
                    "在右侧自由增删线性拟合区间，下方实时汇总斜率、R² 与扩散系数 D，支持复制表格或批量导出 300/600 DPI 图件与散点 CSV。",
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

        self.settings_page.sync_appearance_controls(self._theme_mode, get_accent_hex(), self._material_idx)
        self._apply_theme_to_tree()

        if not self._is_headless() and SpotlightTourOverlay.should_auto_show():
            QTimer.singleShot(450, lambda: self.tour_overlay.start(0))

    @staticmethod
    def _is_headless() -> bool:
        plat = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
        return plat in ("offscreen", "minimal") or os.environ.get("PL_DIFFUSION_PACKAGE_SMOKE") == "1"

    def switch_page(self, index: int) -> None:
        if 0 <= index < len(self._pages):
            self.switchTo(self._pages[index])

    def _update_nav_count(self, step_idx: int, count: int) -> None:
        self._counts[step_idx] = max(0, int(count))
        if not (0 <= step_idx < len(self._nav_items)):
            return
        nav_item = self._nav_items[step_idx]
        old = self._nav_badges.pop(step_idx, None)
        if old is not None:
            old.deleteLater()
        if self._counts[step_idx] > 0:
            badge = InfoBadge.attension(
                text=str(self._counts[step_idx]),
                parent=nav_item.parent(),
                target=nav_item,
            )
            self._nav_badges[step_idx] = badge

    def _on_batch_exported(self, csv_paths: list[Path]) -> None:
        self.export_results_page.set_default_export_dir(self.preview_page.csv_directory)
        self.export_results_page.add_csv_files(csv_paths)
        if not self._is_headless():
            InfoBar.success(
                title="批量导出完成",
                content=f"已生成 {len(csv_paths)} 份剖面 CSV，可前往左侧“结果”页核查。",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self,
            )

    def _on_send_to_msd(self, csv_paths: list[Path]) -> None:
        self.msd_page.load_profile_files(csv_paths, auto_fit=False)
        self.switch_page(2)
        if not self._is_headless():
            InfoBar.info(
                title="已送入 MSD 分析",
                content=f"共载入 {len(csv_paths)} 份剖面 CSV，点击“执行拟合”即可开始。",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self,
            )

    def set_theme_mode(self, mode: str, *, persist: bool = True) -> None:
        normalized = mode.strip().lower()
        if normalized == "dark":
            self._theme_mode = "dark"
            setTheme(Theme.DARK)
            combo_idx = 1
        elif normalized == "light":
            self._theme_mode = "light"
            setTheme(Theme.LIGHT)
            combo_idx = 2
        else:
            self._theme_mode = "auto"
            setTheme(Theme.AUTO)
            combo_idx = 0
        if persist:
            _app_settings().setValue("appearance/theme_mode", self._theme_mode)
        self.settings_page.theme_combo.blockSignals(True)
        self.settings_page.theme_combo.setCurrentIndex(combo_idx)
        self.settings_page.theme_combo.blockSignals(False)
        setThemeColor(get_accent_hex())
        self._apply_theme_to_tree()
        QTimer.singleShot(0, self._apply_theme_to_tree)

    def set_accent_color(self, color_hex: str, *, persist: bool = True) -> None:
        set_accent_hex(color_hex)
        if persist:
            _app_settings().setValue("appearance/accent_hex", get_accent_hex())
        setThemeColor(get_accent_hex())
        self._apply_theme_to_tree()
        QTimer.singleShot(0, self._apply_theme_to_tree)

    def set_window_material(self, mode_idx: int, *, persist: bool = True) -> None:
        self._material_idx = max(0, min(int(mode_idx), 3))
        if persist:
            _app_settings().setValue("appearance/window_material", self._material_idx)
        if self._is_headless() or sys.platform != "win32":
            return
        try:
            hwnd = self.winId()
            dark = isDarkTheme()
            self.windowEffect.removeBackgroundEffect(hwnd)
            if mode_idx == 0:  # Mica
                self._isMicaEnabled = True
                self.windowEffect.setMicaEffect(hwnd, isDarkMode=dark, isAlt=False)
                self.setBackgroundColor(QColor(0, 0, 0, 0))
            elif mode_idx == 1:  # Mica Alt
                self._isMicaEnabled = True
                self.windowEffect.setMicaEffect(hwnd, isDarkMode=dark, isAlt=True)
                self.setBackgroundColor(QColor(0, 0, 0, 0))
            elif mode_idx == 2:  # Acrylic
                self._isMicaEnabled = True
                tint = "202020B8" if dark else "F3F4F6B8"
                self.windowEffect.setAcrylicEffect(hwnd, gradientColor=tint)
                self.setBackgroundColor(QColor(0, 0, 0, 0))
            else:  # Solid
                self._isMicaEnabled = False
                self.setBackgroundColor(self._normalBackgroundColor())
            self.update()
        except Exception:
            pass

    def _apply_theme_to_tree(self) -> None:
        pal = current_palette()
        self.set_window_material(self._material_idx, persist=False)
        css = root_qss(pal)
        for page in self._pages:
            page.setStyleSheet(css)
        self.preview_page.refresh_theme()
        self.export_results_page.refresh_theme()
        self.msd_page.refresh_theme()
        self.settings_page.refresh_theme()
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
        try:
            qconfig.themeChanged.disconnect(self._apply_theme_to_tree)
        except Exception:
            pass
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
    saved_mode, saved_accent, _ = _load_saved_appearance()
    set_accent_hex(saved_accent)
    setThemeColor(get_accent_hex())
    theme_map = {"dark": Theme.DARK, "light": Theme.LIGHT, "auto": Theme.AUTO}
    setTheme(theme_map.get(saved_mode, Theme.AUTO))
    return MainWindow()


def main(argv: list[str] | None = None) -> int:
    _set_windows_app_id()
    app = QApplication.instance()
    owns_app = app is None
    if app is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication(argv if argv is not None else sys.argv)
    font = QFont("Microsoft YaHei UI", 9)
    font.setStyleStrategy(QFont.PreferAntialias)
    font.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(font)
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
