"""Core backend and offscreen Fluent GUI tests for PL Diffusion Analyzer."""

from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from matplotlib.figure import Figure
from PySide6.QtWidgets import QApplication

from pl_diffusion_analyzer.batch import BatchConfig, BatchService
from pl_diffusion_analyzer.data_source import PlCube, SingleCubeCache, scan_supported_files
from pl_diffusion_analyzer.gui import APP_NAME, create_main_window
from pl_diffusion_analyzer.line_profile import LineProfile
from pl_diffusion_analyzer.msd import (
    LinearFitInterval,
    MsdSeries,
    fit_linear_interval,
    render_msd_axes,
)
from pl_diffusion_analyzer.reader import AscHeader, find_peak_time_window_from_cube


@pytest.fixture(scope="session")
def qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest"])
    return app


def _make_synthetic_asc(path: Path) -> Path:
    times = [0.0, 0.5, 1.0, 1.5, 2.0]
    lines = [
        "Number of pixels in line: 6",
        "Number of lines: 6",
        f"Number of time channels: {len(times)}",
        "Time per channel: 500 ps",
    ]
    for y in range(6):
        for x in range(6):
            vals = []
            for ti, t in enumerate(times):
                sigma = 1.0 + 0.35 * t
                amp = 200.0 if ti == 1 else (160.0 / (1.0 + 0.4 * ti))
                v = amp * math.exp(-((x - 2.5) ** 2 + (y - 2.5) ** 2) / (2.0 * sigma**2))
                vals.append(f"{int(round(v))}")
            lines.append(" ".join(vals))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_header(ny: int, nx: int, nt: int, dt_ps: float = 500.0) -> AscHeader:
    return AscHeader(
        pixels_per_line=nx,
        lines=ny,
        time_channels=nt,
        time_per_channel_ps=dt_ps,
        data_start_line=5,
        data_start_offset=0,
    )


def test_single_cube_cache_lru1(tmp_path: Path) -> None:
    cache = SingleCubeCache()
    a = _make_synthetic_asc(tmp_path / "a.sdt_binned_raw_data.asc")
    b = _make_synthetic_asc(tmp_path / "b.sdt_binned_raw_data.asc")
    c1 = cache.get(a)
    assert cache.get(a) is c1
    c2 = cache.get(b)
    assert c2 is not c1
    assert cache._entry is c2
    cache.clear()
    assert cache._entry is None


def test_scan_supported_files_sdt_and_asc(tmp_path: Path) -> None:
    (tmp_path / "sample1.sdt").write_bytes(b"")
    (tmp_path / "sample2.sdt_binned_raw_data.asc").write_text("", encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("", encoding="utf-8")
    found = scan_supported_files(tmp_path)
    names = sorted(p.name for p in found)
    assert names == ["sample1.sdt", "sample2.sdt_binned_raw_data.asc"]


def test_peak_window_and_oblique_track_time_peak(tmp_path: Path) -> None:
    counts = np.zeros((5, 5, 4), dtype=np.uint16)
    counts[2, 2, 1] = 500
    counts[2, 3, 2] = 300
    hdr = _make_header(5, 5, 4, dt_ps=500.0)
    pw = find_peak_time_window_from_cube(counts, hdr)
    assert pw.start_channel == 1
    assert pw.center_time_ns == pytest.approx(0.5)

    lp = LineProfile(endpoints=(0.0, 2.0, 4.0, 2.0), width=1, track_time_peak=True)
    frames = np.transpose(counts.astype(np.float64), (2, 0, 1))
    coords, across, profs = lp.sample_frames(frames, static_peak=(2.0, 2.0), pixel_um=0.2)
    assert coords.ndim == 1
    assert profs.ndim == 3
    assert float(np.nanmax(profs)) >= 450.0


def test_msd_raw_space_ols_and_log_hidden_count(tmp_path: Path) -> None:
    t = np.array([-0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 3.0], dtype=np.float64)
    y = 0.4 * t + 0.1
    fit = fit_linear_interval(t, y, 0.0, 3.0, interval_name="R1", sample_name="S1")
    assert fit.valid_points == 6
    assert fit.slope == pytest.approx(0.4, rel=1e-6)
    assert fit.intercept == pytest.approx(0.1, rel=1e-6)
    assert fit.r_squared == pytest.approx(1.0, rel=1e-6)

    series = MsdSeries(path=tmp_path / "S1_peak_y_profile.csv", time_ns=t, msd_um2=y, baseline_ns=0.0)
    fig = Figure()
    ax = fig.add_subplot(111)
    hidden, notes = render_msd_axes(
        ax,
        [(series, 0, None)],
        [LinearFitInterval("R1", 0.0, 3.0, True)],
        x_scale="log",
        y_scale="log",
    )
    assert hidden == 2  # t=-0.5 and t=0.0 are non-positive on log X
    assert len(notes) == 1

    # Log-log axis-space power-law fitting: MSD = 0.2 * t^0.75 -> slope alpha == 0.75
    t_pow = np.array([0.2, 0.5, 1.0, 2.0, 4.0], dtype=np.float64)
    y_pow = 0.2 * np.power(t_pow, 0.75)
    log_fit = fit_linear_interval(
        t_pow, y_pow, 0.2, 4.0,
        interval_name="LogR1", sample_name="S1",
        x_scale="log", y_scale="log", fit_in_axis_space=True,
    )
    assert log_fit.is_log_log
    assert log_fit.slope == pytest.approx(0.75, rel=1e-5)
    assert log_fit.r_squared == pytest.approx(1.0, rel=1e-5)


def test_main_window_v2_offscreen_workflow(qt_app, tmp_path: Path) -> None:
    win = create_main_window()
    assert APP_NAME in win.windowTitle()
    assert win._theme_mode == "auto"
    assert win.stack.count() >= 3
    win.switch_page(3)
    win.switch_page(0)

    # Theme transitions
    win.set_theme_mode("light")
    win.set_theme_mode("dark")
    win.set_theme_mode("auto")

    # Page 1: load synthetic ASC & export profile CSV
    asc = _make_synthetic_asc(tmp_path / "sample_a.sdt_binned_raw_data.asc")
    win.preview_page.add_paths([asc])
    assert len(win.preview_page.files) == 1

    svc = BatchService(BatchConfig(output_dir=tmp_path / "out", pixel_um=0.2, bin_pix2=1, display_channel_offset=0, step_ns=0.5, length_ns=1.5, pre_peak_points=1))
    results = svc.process_files([asc])
    assert len(results) == 1
    res = results[0]
    assert res.output_path is not None and res.output_path.exists()

    # Page 2: load exported CSV & send to MSD
    win.export_results_page.add_csv_files([res.output_path])
    assert len(win.export_results_page.checked_files()) == 1
    win.switch_page(1)
    win.export_results_page._emit_selected()
    assert win.stack.currentIndex() == 2

    # Page 3: inject precomputed MSD series, verify fit queue list, raw-space OLS table & log warning banner
    t = np.array([-0.2, 0.0, 0.5, 1.0, 2.0, 3.0], dtype=np.float64)
    y = 0.25 * t + 0.05
    series = MsdSeries(path=res.output_path, time_ns=t, msd_um2=y, baseline_ns=0.0)
    win.msd_page.set_precomputed_series([series])
    assert win.msd_page.fit_queue_table.rowCount() == 1
    assert win.msd_page.fit_queue_table.item(0, 2).text() == "已完成"
    assert win.msd_page.fit_table.rowCount() >= 1
    assert win.msd_page._last_fit_rows[0][4] == pytest.approx(0.25, rel=1e-5)

    win.msd_page._preset_log_log()
    assert not win.msd_page.log_warn_banner.isHidden()

    # Axis-space fitting toggle on log-log axes
    win.msd_page._on_fit_space_changed(1)
    assert win.msd_page._fit_in_axis_space is True
    assert "扩散指数" in win.msd_page.fit_table.horizontalHeaderItem(4).text()
    win.msd_page._on_fit_space_changed(0)

    # Fast in-place redraw + frame cache + peak slider reset verification on Page 1
    win.switch_page(0)
    win.preview_page.time_slider.setValue(5)
    win.preview_page._snap_peak_time()
    assert win.preview_page.time_slider.value() == 0
    win.preview_page._refresh_current_frame(is_peak=False)
    assert len(win.preview_page._frame_cache) >= 1

    # Spotlight tour navigation
    win.tour_overlay.start(0)
    win.tour_overlay.next_step()
    win.tour_overlay.prev_step()
    win.tour_overlay.finish()

    win.close()
    qt_app.processEvents()


def test_msd_worker_emit_chinese_path_ascii_safe(capsys) -> None:
    import json
    from pl_diffusion_analyzer.msd_worker import _emit

    cn_path = Path("E:/实验数据/钙钛矿_样品1_剖面.csv")
    _emit({"type": "progress", "path": str(cn_path), "done": 3, "total": 10})
    captured = capsys.readouterr().out.strip()
    assert captured.isascii()
    decoded = json.loads(captured)
    assert Path(decoded["path"]) == cn_path


def test_updater_version_comparison() -> None:
    from pl_diffusion_analyzer.updater import is_newer_version, parse_version

    assert parse_version("v1.1.0") == (1, 1)
    assert is_newer_version("v1.2.0", "1.1.0") is True
    assert is_newer_version("v1.1", "1.1.0") is False
    assert is_newer_version("v1.0.9", "1.1.0") is False


def test_appearance_settings_persistence(qt_app) -> None:
    from pl_diffusion_analyzer.gui import _app_settings, _load_saved_appearance
    from pl_diffusion_analyzer.theme import ACCENT_PRESETS, get_accent_hex

    settings = _app_settings()
    orig_mode = settings.value("appearance/theme_mode")
    orig_accent = settings.value("appearance/accent_hex")
    orig_mat = settings.value("appearance/window_material")
    try:
        win = create_main_window()
        target_accent = ACCENT_PRESETS[2][1]
        win.set_theme_mode("dark")
        win.set_accent_color(target_accent)
        win.set_window_material(2)
        win.close()
        qt_app.processEvents()

        mode, accent, material = _load_saved_appearance()
        assert mode == "dark"
        assert accent.lower() == target_accent.lower()
        assert material == 2

        win2 = create_main_window()
        assert win2._theme_mode == "dark"
        assert get_accent_hex().lower() == target_accent.lower()
        assert win2._material_idx == 2
        win2.close()
        qt_app.processEvents()
    finally:
        for k, v in (
            ("appearance/theme_mode", orig_mode),
            ("appearance/accent_hex", orig_accent),
            ("appearance/window_material", orig_mat),
        ):
            if v is None:
                settings.remove(k)
            else:
                settings.setValue(k, v)

