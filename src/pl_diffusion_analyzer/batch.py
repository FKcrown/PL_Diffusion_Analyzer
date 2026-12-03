"""GUI-independent batch processing service for ASC PL exports."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import math
from typing import Callable, Iterable

import numpy as np

from .line_profile import LineProfile

from .profiles import (
    IntensityExport, PeakXProfileExport, _load_selected_planes, _spatial_window_sums,
    _write_intensity_csv, export_peak_x_profile_csv,
)
from .reader import extract_time_window, parse_header

ASC_PATTERN = "*.sdt_binned_raw_data.asc"
LEGACY_DISPLAY_CHANNEL_OFFSET = 448
DEFAULT_PEAK_METRIC = "max_pixel"


class BatchItemStatus(str, Enum):
    """Processing status for one queued ASC file."""

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class BatchConfig:
    """User-facing processing parameters plus hidden compatibility defaults."""

    pixel_um: float = 0.037
    bin_pix2: int = 10
    step_ns: float = 0.05
    length_ns: float = 5.0
    preview_time_ns: float | None = None
    output_dir: Path | None = None
    display_channel_offset: int = LEGACY_DISPLAY_CHANNEL_OFFSET
    profile_axis: str = "y"
    pre_peak_points: int = 6
    line: LineProfile | None = None
    track_time_peak: bool = False


@dataclass(frozen=True)
class BatchResult:
    """Result for one processed queue item."""

    input_path: Path
    output_path: Path | None
    status: BatchItemStatus
    peak_time_ns: float | None = None
    peak_x: int | None = None
    peak_y: int | None = None
    peak_value: int | None = None
    profile: np.ndarray | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class PreviewFrame:
    """Single-frame preview data independent of Qt/Matplotlib."""

    input_path: Path
    image: np.ndarray
    selected_time_ns: float
    peak_x: int
    peak_y: int
    peak_value: int
    width_pixels: int
    height_pixels: int
    time_channels: int


ProgressCallback = Callable[[BatchResult], None]
LogCallback = Callable[[str], None]
CancelCallback = Callable[[], bool]


def scan_asc_files(folder: Path | str) -> list[Path]:
    """Return sorted ASC files below ``folder`` matching the processor pattern."""

    root = Path(folder)
    return sorted(
        (path for path in root.rglob(ASC_PATTERN) if path.is_file()),
        key=lambda path: (path.name.lower(), str(path).lower()),
    )


def build_output_path(source_path: Path | str, output_dir: Path | str, *, profile_axis: str = "y") -> Path:
    """Build the default peak profile CSV path for an SDT or ASC file."""

    source = Path(source_path)
    stem = source.name.removesuffix(".sdt_binned_raw_data.asc").removesuffix(".sdt")
    axis = _normalize_profile_axis(profile_axis)
    return Path(output_dir) / f"{stem}_peak_{axis}_profile.csv"


class BatchService:
    """Sequential batch service used by both tests and the GUI worker."""

    def __init__(self, config: BatchConfig | None = None) -> None:
        self.config = config or BatchConfig()

    def process_files(
        self,
        files: Iterable[Path | str],
        *,
        on_progress: ProgressCallback | None = None,
        on_log: LogCallback | None = None,
        should_cancel: CancelCallback | None = None,
    ) -> list[BatchResult]:
        results: list[BatchResult] = []
        used_outputs: set[Path] = set()
        for raw_path in files:
            path = Path(raw_path)
            base_output = output_path = self.output_path_for(path)
            index = 2
            while output_path.resolve() in used_outputs:
                output_path = base_output.with_stem(f"{base_output.stem} ({index})")
                index += 1
            used_outputs.add(output_path.resolve())

            if should_cancel is not None and should_cancel():
                result = BatchResult(path, output_path, BatchItemStatus.CANCELLED)
                results.append(result)
                _notify(on_progress, result)
                _log(on_log, f"Cancelled before {path.name}")
                continue

            running = BatchResult(path, output_path, BatchItemStatus.RUNNING)
            _notify(on_progress, running)
            _log(on_log, f"Processing {path.name}")

            try:
                if path.suffix.lower() != ".sdt":
                    parse_header(path)
                exported = self.export_file(path, output_path)
            except Exception as exc:  # noqa: BLE001 - queue errors must not stop the batch.
                result = BatchResult(
                    path,
                    output_path,
                    BatchItemStatus.ERROR,
                    error_message=str(exc),
                )
                _log(on_log, f"Error in {path.name}: {exc}")
            else:
                result = _result_from_export(path, exported)
                _log(on_log, f"Done {path.name} -> {result.output_path.name}")

            results.append(result)
            _notify(on_progress, result)

        return results

    def export_file(self, path: Path, output_path: Path) -> PeakXProfileExport:
        return export_peak_x_profile_csv(
            path,
            output_path,
            step_ns=self.config.step_ns,
            duration_ns=self.config.length_ns,
            pixel_size_um=self.config.pixel_um,
            bin_pix=self.config.bin_pix2,
            time_step_ns=self.config.step_ns,
            display_channel_offset=self.config.display_channel_offset,
            profile_axis=self.config.profile_axis,
            pre_peak_points=self.config.pre_peak_points,
            track_time_peak=self.config.track_time_peak,
            **({"line": self.config.line} if self.config.line is not None else {}),
        )

    def output_path_for(self, path: Path | str) -> Path:
        source = Path(path)
        output_dir = self.config.output_dir or source.parent / "outputs"
        return build_output_path(source, output_dir, profile_axis="line" if self.config.line else self.config.profile_axis)

    def export_intensity_range(
        self,
        path: Path | str,
        output_path: Path | str,
        *,
        start_ns: float,
        end_ns: float | None = None,
        step_ns: float | None = None,
    ) -> list[IntensityExport]:
        source = Path(path)
        output = Path(output_path)
        is_sdt = source.suffix.lower() == ".sdt"
        pl_cube = None
        if is_sdt:
            from .data_source import load_pl_cube

            pl_cube = load_pl_cube(source)
            header = pl_cube.header
        else:
            header = parse_header(source)
        start_channel = _display_channel_from_ns(
            float(start_ns),
            self.config.step_ns,
            self.config.display_channel_offset,
        )
        end_time = float(start_ns) if end_ns is None else float(end_ns)
        end_channel = _display_channel_from_ns(
            end_time,
            self.config.step_ns,
            self.config.display_channel_offset,
        )
        if end_channel < start_channel:
            raise ValueError("end_ns must be greater than or equal to start_ns")
        if start_channel < 0 or end_channel >= header.time_channels:
            raise ValueError(
                f"Requested intensity window maps to channels {start_channel}..{end_channel}, "
                f"but the file only has channels 0..{header.time_channels - 1}"
            )

        ch_step = 1
        if step_ns is not None and float(step_ns) > 0:
            native_dt = float(header.time_per_channel_ns or self.config.step_ns)
            ch_step = max(1, int(round(float(step_ns) / max(1e-9, native_dt))))

        channels = list(range(start_channel, end_channel + 1, ch_step))
        exports: list[IntensityExport] = []
        radius = max(0, self.config.bin_pix2 - 1)
        # Bound the working arrays for the summed-area calculation.
        group_size = max(1, min(32, 64 * 1024**2 // (header.pixel_count * 48)))
        output.parent.mkdir(parents=True, exist_ok=True)
        for g0 in range(0, len(channels), group_size):
            group = np.asarray(channels[g0 : g0 + group_size], dtype=int)
            if pl_cube is not None:
                planes = pl_cube.cube[:, :, group]
            else:
                planes = _load_selected_planes(source, header, group, dtype=np.uint32)
            images = _spatial_window_sums(planes, radius, output_dtype=np.uint64)
            for index, channel in enumerate(group):
                display_time = (int(channel) - self.config.display_channel_offset) * self.config.step_ns
                time_output = _intensity_timepoint_output_path(output, display_time) if len(channels) > 1 else output
                image = images[:, :, index]
                _write_intensity_csv(time_output, image)
                exports.append(
                    IntensityExport(time_output, int(channel), int(channel), display_time, display_time, image)
                )
        return exports

    def load_preview(self, path: Path | str, preview_time_ns: float | None = None) -> PreviewFrame:
        source = Path(path)
        from .data_source import load_pl_cube

        pl_cube = load_pl_cube(source)
        header = pl_cube.header
        selected_time = (
            float(preview_time_ns)
            if preview_time_ns is not None
            else self.config.preview_time_ns
        )
        if selected_time is None:
            selected_time = 0.0

        channel = int(round(selected_time / self.config.step_ns)) + int(
            self.config.display_channel_offset
        )
        if channel < 0 or channel >= header.time_channels:
            raise ValueError(
                f"Preview time {selected_time:g} ns maps to channel {channel}, "
                f"but the file only has channels 0..{header.time_channels - 1}"
            )

        image = pl_cube.cube[:, :, channel]
        image = _spatial_bin_image(image, max(0, int(self.config.bin_pix2) - 1))
        peak_y, peak_x = np.unravel_index(int(np.argmax(image)), image.shape)
        peak_value = int(image[peak_y, peak_x])
        return PreviewFrame(
            input_path=source,
            image=image,
            selected_time_ns=selected_time,
            peak_x=int(peak_x),
            peak_y=int(peak_y),
            peak_value=peak_value,
            width_pixels=int(header.pixels_per_line),
            height_pixels=int(header.lines),
            time_channels=int(header.time_channels),
        )


def _result_from_export(path: Path, exported: PeakXProfileExport) -> BatchResult:
    return BatchResult(
        input_path=path,
        output_path=exported.output_path,
        status=BatchItemStatus.DONE,
        peak_time_ns=float(exported.peak.display_time_ns),
        peak_x=int(exported.peak_x),
        peak_y=int(exported.peak_y),
        peak_value=int(exported.peak.total_intensity),
        profile=exported.profile,
    )


def _normalize_profile_axis(profile_axis: str) -> str:
    axis = str(profile_axis).strip().lower()
    if axis not in {"x", "y", "line"}:
        raise ValueError("profile_axis must be 'x' or 'y'")
    return axis


def _notify(callback: ProgressCallback | None, result: BatchResult) -> None:
    if callback is not None:
        callback(result)


def _log(callback: LogCallback | None, message: str) -> None:
    if callback is not None:
        callback(message)


def _spatial_bin_image(image: np.ndarray, radius: int) -> np.ndarray:
    values = image.astype(np.uint64, copy=False)
    if radius <= 0:
        return values

    ny, nx = values.shape
    padded = np.pad(values, ((1, 0), (1, 0)), mode="constant", constant_values=0)
    integral = np.cumsum(np.cumsum(padded, axis=0, dtype=np.uint64), axis=1, dtype=np.uint64)

    y0 = np.maximum(np.arange(ny) - radius, 0)
    y1 = np.minimum(np.arange(ny) + radius + 1, ny)
    x0 = np.maximum(np.arange(nx) - radius, 0)
    x1 = np.minimum(np.arange(nx) + radius + 1, nx)

    return (
        integral[y1[:, None], x1[None, :]]
        - integral[y0[:, None], x1[None, :]]
        - integral[y1[:, None], x0[None, :]]
        + integral[y0[:, None], x0[None, :]]
    )


def _display_channel_from_ns(time_ns: float, step_ns: float, display_channel_offset: int) -> int:
    step = float(step_ns)
    if not math.isfinite(step) or step <= 0:
        raise ValueError("step_ns must be positive")
    return int(round(float(time_ns) / step)) + int(display_channel_offset)


def _intensity_timepoint_output_path(output_path: Path, time_ns: float) -> Path:
    return output_path.with_name(
        f"{output_path.stem}_{_format_path_time_token(time_ns)}ns{output_path.suffix or '.csv'}"
    )


def _format_path_time_token(value: float) -> str:
    text = f"{float(value):.12g}"
    if text == "-0":
        text = "0"
    return text.replace("-", "m").replace(".", "p")
