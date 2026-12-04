"""Isolated child-process entry point for OriginPro MSD fitting.

Running OriginPro COM automation in a separate OS process guarantees complete
isolation of Python's GIL and Windows STA COM message pumps so the PySide6 GUI
remains 100% responsive even during long multi-sample fitting runs.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from .msd import MsdSeries, fit_profiles


def _emit(payload: dict) -> None:
    # Always emit ASCII-escaped JSON so Windows ANSI/GBK stdout pipes never corrupt non-ASCII paths.
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def run_job_file(job_path: Path) -> int:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    paths = [Path(p) for p in job.get("paths", [])]
    model_name = str(job.get("model_name", "GaussAmp"))
    pause_flag = Path(job["pause_flag"])
    cancel_flag = Path(job["cancel_flag"])
    last_emit = [0.0]

    def on_series(series: MsdSeries) -> None:
        _emit({
            "type": "series",
            "path": str(series.path),
            "time_ns": series.time_ns.tolist(),
            "msd_um2": series.msd_um2.tolist(),
            "baseline_ns": float(series.baseline_ns),
        })

    def on_error(path: Path, message: str) -> None:
        _emit({"type": "error", "path": str(path), "message": str(message)})

    def on_progress(path: Path, done: int, total: int) -> None:
        now = time.monotonic()
        if done == 0 or done >= total or (now - last_emit[0]) >= 0.12:
            last_emit[0] = now
            _emit({"type": "progress", "path": str(path), "done": int(done), "total": int(total)})

    try:
        fit_profiles(
            paths,
            model_name,
            on_series=on_series,
            on_error=on_error,
            on_progress=on_progress,
            is_paused=pause_flag.exists,
            is_cancelled=cancel_flag.exists,
        )
    except Exception as exc:
        _emit({"type": "error", "path": str(paths[0]) if paths else "", "message": str(exc)})
    finally:
        _emit({"type": "done"})
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        sys.stderr.write("Usage: msd_worker <job.json>\n")
        return 2
    return run_job_file(Path(args[0]))


if __name__ == "__main__":
    raise SystemExit(main())
