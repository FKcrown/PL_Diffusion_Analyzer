"""PyInstaller entry point and packaged smoke test for PL Diffusion Analyzer v2.0."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path


def _run_package_smoke() -> int:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    from pl_diffusion_analyzer.batch import BatchConfig, BatchService
    from pl_diffusion_analyzer.gui import APP_NAME, create_main_window

    app = QApplication.instance() or QApplication(["smoke"])
    win = create_main_window()
    assert APP_NAME in win.windowTitle(), f"Unexpected title: {win.windowTitle()}"
    assert win.stack.count() >= 3, f"Expected >=3 pages, got {win.stack.count()}"
    win.switch_page(1)
    win.switch_page(2)
    win.switch_page(3)
    win.switch_page(0)
    win.set_theme_mode("light")
    win.set_theme_mode("dark")
    win.set_theme_mode("auto")

    with tempfile.TemporaryDirectory() as tmp:
        asc = Path(tmp) / "smoke_sample.sdt_binned_raw_data.asc"
        asc.write_text(
            "Number of pixels in line: 2\n"
            "Number of lines: 2\n"
            "Number of time channels: 3\n"
            "Time per channel: 500 ps\n"
            "10 20 10\n"
            "30 80 30\n"
            "20 50 20\n"
            "40 120 40\n",
            encoding="utf-8",
        )
        svc = BatchService(BatchConfig(output_dir=Path(tmp) / "out", display_channel_offset=0, step_ns=0.5))
        frame = svc.load_preview(asc)
        assert frame.image.shape == (2, 2)
        out_csv = Path(tmp) / "smoke_2d.csv"
        exported = svc.export_intensity_range(asc, out_csv, start_ns=0.0, end_ns=0.5)
        assert exported and exported[0].output_path.exists()

    win.close()
    app.processEvents()
    print("PL_DIFFUSION_PACKAGE_SMOKE_OK")
    return 0


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--msd-fit-worker":
        from pl_diffusion_analyzer.msd_worker import run_job_file

        return run_job_file(Path(sys.argv[2]))
    if os.environ.get("PL_DIFFUSION_PACKAGE_SMOKE") == "1":
        return _run_package_smoke()
    from pl_diffusion_analyzer.gui import main as gui_main

    return gui_main(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
