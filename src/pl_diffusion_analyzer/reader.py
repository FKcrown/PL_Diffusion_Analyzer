"""Reader for exported ``*.sdt_binned_raw_data.asc`` files.

The ASC file contains a short text header followed by one whitespace-separated
decay trace per pixel. Data rows are interpreted in row-major order:
``cube[y, x, t]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections import deque
from pathlib import Path
import math
import re
from typing import Iterator, Literal

import numpy as np

PathLike = str | Path
ExtractMethod = Literal["auto", "stream", "loadtxt"]
PeakMetric = Literal["max_pixel", "sum"]


@dataclass(frozen=True)
class AscHeader:
    """Metadata parsed from a binned raw data ASC file."""

    pixels_per_line: int
    lines: int
    time_channels: int
    time_per_channel_ps: float | None
    data_start_line: int
    data_start_offset: int

    @property
    def shape(self) -> tuple[int, int, int]:
        return (self.lines, self.pixels_per_line, self.time_channels)

    @property
    def pixel_count(self) -> int:
        return self.lines * self.pixels_per_line

    @property
    def time_per_channel_ns(self) -> float | None:
        if self.time_per_channel_ps is None:
            return None
        return self.time_per_channel_ps / 1000.0


@dataclass(frozen=True)
class PeakWindow:
    """Peak PL time-window summary."""

    start_channel: int
    end_channel: int
    start_time_ns: float
    end_time_ns: float
    center_time_ns: float
    display_time_ns: float
    total_intensity: int

    @property
    def window_channels(self) -> int:
        return self.end_channel - self.start_channel + 1


_INT_HEADER_PATTERNS = {
    "pixels_per_line": re.compile(r"^Number of pixels in line:\s*(\d+)\s*$", re.I),
    "lines": re.compile(r"^Number of lines:\s*(\d+)\s*$", re.I),
    "time_channels": re.compile(r"^Number of time channels:\s*(\d+)\s*$", re.I),
}
_TIME_PATTERN = re.compile(r"^Time per channel:\s*([0-9.+\-eE]+)\s*ps\s*$", re.I)
_NUMERIC_ROW_PATTERN = re.compile(rb"^\s*[-+]?\d")


def parse_header(path: PathLike) -> AscHeader:
    """Parse ASC metadata and locate the first numeric trace row."""

    values: dict[str, int] = {}
    time_per_channel_ps: float | None = None
    path = Path(path)

    with path.open("rb") as fh:
        line_no = 0
        while True:
            offset = fh.tell()
            raw_line = fh.readline()
            if not raw_line:
                raise ValueError(f"No numeric data rows found in {path}")

            line_no += 1
            if _NUMERIC_ROW_PATTERN.match(raw_line):
                missing = sorted(set(_INT_HEADER_PATTERNS) - set(values))
                if missing:
                    raise ValueError(f"Missing ASC header fields: {', '.join(missing)}")
                return AscHeader(
                    pixels_per_line=values["pixels_per_line"],
                    lines=values["lines"],
                    time_channels=values["time_channels"],
                    time_per_channel_ps=time_per_channel_ps,
                    data_start_line=line_no,
                    data_start_offset=offset,
                )

            text = raw_line.decode("ascii", errors="ignore").strip()
            for key, pattern in _INT_HEADER_PATTERNS.items():
                match = pattern.match(text)
                if match:
                    values[key] = int(match.group(1))
                    break
            else:
                match = _TIME_PATTERN.match(text)
                if match:
                    time_per_channel_ps = float(match.group(1))


def channel_from_ns(header: AscHeader, time_ns: float) -> int:
    """Return the nearest zero-based channel index for a time in ns."""

    dt_ns = _require_dt_ns(header)
    channel = int(round(float(time_ns) / dt_ns))
    return min(max(channel, 0), header.time_channels - 1)


def channel_window_from_ns(header: AscHeader, start_ns: float, end_ns: float) -> tuple[int, int]:
    """Convert an inclusive ns window to zero-based inclusive channels."""

    if end_ns < start_ns:
        raise ValueError("end_ns must be greater than or equal to start_ns")

    dt_ns = _require_dt_ns(header)
    eps = 1e-9
    start = int(math.ceil(float(start_ns) / dt_ns - eps))
    end = int(math.floor(float(end_ns) / dt_ns + eps))
    return _clamp_channel_window(header, start, end)


def iter_traces(
    path: PathLike,
    header: AscHeader | None = None,
    *,
    dtype: np.dtype | type = np.uint32,
) -> Iterator[tuple[int, int, np.ndarray]]:
    """Yield ``(y, x, trace)`` for each pixel in row-major order."""

    path = Path(path)
    header = header or parse_header(path)

    with path.open("rb") as fh:
        fh.seek(header.data_start_offset)
        for pixel_index in range(header.pixel_count):
            line = fh.readline()
            if not line:
                raise ValueError(
                    f"Expected {header.pixel_count} data rows, found {pixel_index} in {path}"
                )
            trace = np.fromstring(line, sep=" ", dtype=dtype)
            if trace.size != header.time_channels:
                raise ValueError(
                    f"Data row {pixel_index + header.data_start_line} has {trace.size} "
                    f"values, expected {header.time_channels}"
                )
            y, x = divmod(pixel_index, header.pixels_per_line)
            yield y, x, trace


def extract_time_window(
    path: PathLike,
    *,
    start_channel: int | None = None,
    end_channel: int | None = None,
    start_ns: float | None = None,
    end_ns: float | None = None,
    method: ExtractMethod = "auto",
    dtype: np.dtype | type = np.uint32,
    output_dtype: np.dtype | type = np.uint64,
) -> np.ndarray:
    """Extract a 2D PL intensity image by summing an inclusive time window."""

    path = Path(path)
    header = parse_header(path)
    t1, t2 = _resolve_window(header, start_channel, end_channel, start_ns, end_ns)
    window_len = t2 - t1 + 1

    if method == "auto":
        method = "loadtxt" if window_len <= 128 else "stream"

    if method == "loadtxt":
        return _extract_time_window_loadtxt(path, header, t1, t2, dtype, output_dtype)
    if method == "stream":
        return _extract_time_window_stream(path, header, t1, t2, dtype, output_dtype)

    raise ValueError("method must be one of: auto, stream, loadtxt")


def extract_decay(
    path: PathLike,
    *,
    dtype: np.dtype | type = np.uint32,
    output_dtype: np.dtype | type = np.uint64,
) -> np.ndarray:
    """Return the total PL decay curve summed over all pixels."""

    path = Path(path)
    header = parse_header(path)
    decay = np.zeros(header.time_channels, dtype=output_dtype)
    for _, _, trace in iter_traces(path, header, dtype=dtype):
        decay += trace.astype(output_dtype, copy=False)
    return decay


def find_peak_time_window_from_cube(
    cube: np.ndarray,
    header: AscHeader,
    *,
    window_channels: int = 1,
    metric: PeakMetric = "max_pixel",
    spatial_radius: int = 0,
    time_step_ns: float | None = None,
    display_channel_offset: int = 0,
    output_dtype: np.dtype | type = np.uint64,
) -> PeakWindow:
    """Find peak time window directly from an in-memory ``(ny, nx, nt)`` cube."""

    dt_ns = _display_dt_ns(header, time_step_ns)
    window_channels = int(window_channels)
    if window_channels < 1 or window_channels > header.time_channels:
        raise ValueError("window_channels out of range")
    if metric not in ("max_pixel", "sum"):
        raise ValueError("metric must be one of: max_pixel, sum")
    spatial_radius = int(spatial_radius)
    if spatial_radius < 0:
        raise ValueError("spatial_radius must be non-negative")
    if spatial_radius > 0 and metric != "max_pixel":
        raise ValueError("spatial_radius is only supported with metric='max_pixel'")

    if metric == "sum":
        metric_values = cube.sum(axis=(0, 1), dtype=output_dtype)
        if window_channels > 1:
            metric_values = _rolling_window_sums(metric_values, window_channels, output_dtype)
    elif spatial_radius == 0:
        if window_channels == 1:
            metric_values = cube.max(axis=(0, 1)).astype(output_dtype, copy=False)
        else:
            metric_values = np.zeros(header.time_channels - window_channels + 1, dtype=output_dtype)
            for y in range(header.lines):
                for x in range(header.pixels_per_line):
                    candidate = _rolling_window_sums(cube[y, x, :], window_channels, output_dtype)
                    np.maximum(metric_values, candidate, out=metric_values)
    else:
        # Vectorized sliding-row spatial window max (identical to _spatial_binned_max_window_values)
        metric_values = np.zeros(header.time_channels - window_channels + 1, dtype=output_dtype)
        hsum_rows: deque[tuple[int, np.ndarray]] = deque()
        last_hsum: np.ndarray | None = None
        for y in range(header.lines):
            hsum = _horizontal_window_sums(cube[y, :, :], spatial_radius, output_dtype)
            last_hsum = hsum
            hsum_rows.append((y, hsum))
            center_y = y - spatial_radius
            if center_y >= 0:
                _update_spatial_metric_for_center(
                    hsum_rows, metric_values, center_y, spatial_radius, window_channels, output_dtype
                )
        if last_hsum is not None:
            for center_y in range(max(0, header.lines - spatial_radius), header.lines):
                _update_spatial_metric_for_center(
                    hsum_rows,
                    metric_values,
                    center_y,
                    spatial_radius,
                    window_channels,
                    output_dtype,
                    bottom_hsum=last_hsum,
                    bottom_index=header.lines - 1,
                )

    start = int(np.argmax(metric_values))
    total = int(metric_values[start])
    end = start + window_channels - 1
    display_channel_offset = int(display_channel_offset)
    start_time = (start - display_channel_offset) * dt_ns
    end_time = (end - display_channel_offset) * dt_ns
    center_time = (((start + end) / 2.0) - display_channel_offset) * dt_ns
    return PeakWindow(
        start_channel=start,
        end_channel=end,
        start_time_ns=start_time,
        end_time_ns=end_time,
        center_time_ns=center_time,
        display_time_ns=center_time,
        total_intensity=total,
    )


def find_peak_time_window(
    path: PathLike,
    *,
    window_channels: int = 1,
    metric: PeakMetric = "max_pixel",
    spatial_radius: int = 0,
    time_step_ns: float | None = None,
    display_channel_offset: int = 0,
    dtype: np.dtype | type = np.uint32,
    output_dtype: np.dtype | type = np.uint64,
) -> PeakWindow:
    """Find the time channel/window with the largest PL signal."""

    path = Path(path)
    if path.suffix.lower() == ".sdt":
        from .data_source import load_pl_cube

        pl = load_pl_cube(path)
        return find_peak_time_window_from_cube(
            pl.cube,
            pl.header,
            window_channels=window_channels,
            metric=metric,
            spatial_radius=spatial_radius,
            time_step_ns=time_step_ns,
            display_channel_offset=display_channel_offset,
            output_dtype=output_dtype,
        )

    header = parse_header(path)
    dt_ns = _display_dt_ns(header, time_step_ns)
    window_channels = int(window_channels)
    if window_channels < 1:
        raise ValueError("window_channels must be at least 1")
    if window_channels > header.time_channels:
        raise ValueError("window_channels cannot exceed the number of time channels")
    if metric not in ("max_pixel", "sum"):
        raise ValueError("metric must be one of: max_pixel, sum")
    spatial_radius = int(spatial_radius)
    if spatial_radius < 0:
        raise ValueError("spatial_radius must be non-negative")

    if spatial_radius > 0 and metric != "max_pixel":
        raise ValueError("spatial_radius is only supported with metric='max_pixel'")

    if spatial_radius > 0:
        metric_values = _spatial_binned_max_window_values(
            path,
            header,
            window_channels,
            spatial_radius,
            dtype,
            output_dtype,
        )
    elif metric == "sum":
        metric_values = extract_decay(path, dtype=dtype, output_dtype=output_dtype)
        if window_channels > 1:
            metric_values = _rolling_window_sums(metric_values, window_channels, output_dtype)
    else:
        metric_values = _max_pixel_window_values(
            path,
            header,
            window_channels,
            dtype,
            output_dtype,
        )

    start = int(np.argmax(metric_values))
    total = int(metric_values[start])

    end = start + window_channels - 1
    display_channel_offset = int(display_channel_offset)
    start_time = (start - display_channel_offset) * dt_ns
    end_time = (end - display_channel_offset) * dt_ns
    center_time = (((start + end) / 2.0) - display_channel_offset) * dt_ns
    return PeakWindow(
        start_channel=start,
        end_channel=end,
        start_time_ns=start_time,
        end_time_ns=end_time,
        center_time_ns=center_time,
        display_time_ns=center_time,
        total_intensity=total,
    )


def _rolling_window_sums(
    values: np.ndarray,
    window_channels: int,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    prefix = np.concatenate(
        (np.zeros(1, dtype=output_dtype), np.cumsum(values, dtype=output_dtype))
    )
    return prefix[window_channels:] - prefix[:-window_channels]


def _max_pixel_window_values(
    path: Path,
    header: AscHeader,
    window_channels: int,
    dtype: np.dtype | type,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    metric_values = np.zeros(header.time_channels - window_channels + 1, dtype=output_dtype)
    for _, _, trace in iter_traces(path, header, dtype=dtype):
        if window_channels == 1:
            candidate = trace.astype(output_dtype, copy=False)
        else:
            candidate = _rolling_window_sums(trace, window_channels, output_dtype)
        np.maximum(metric_values, candidate, out=metric_values)
    return metric_values


def _spatial_binned_max_window_values(
    path: Path,
    header: AscHeader,
    window_channels: int,
    radius: int,
    dtype: np.dtype | type,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    metric_values = np.zeros(header.time_channels - window_channels + 1, dtype=output_dtype)
    hsum_rows: deque[tuple[int, np.ndarray]] = deque()
    last_hsum: np.ndarray | None = None

    for y, row in _iter_trace_rows(path, header, dtype=dtype):
        hsum = _horizontal_window_sums(row, radius, output_dtype)
        last_hsum = hsum
        hsum_rows.append((y, hsum))

        center_y = y - radius
        if center_y >= 0:
            _update_spatial_metric_for_center(
                hsum_rows,
                metric_values,
                center_y,
                radius,
                window_channels,
                output_dtype,
            )

    if last_hsum is None:
        return metric_values

    for center_y in range(max(0, header.lines - radius), header.lines):
        _update_spatial_metric_for_center(
            hsum_rows,
            metric_values,
            center_y,
            radius,
            window_channels,
            output_dtype,
            bottom_hsum=last_hsum,
            bottom_index=header.lines - 1,
        )

    return metric_values


def _update_spatial_metric_for_center(
    hsum_rows: deque[tuple[int, np.ndarray]],
    metric_values: np.ndarray,
    center_y: int,
    radius: int,
    window_channels: int,
    output_dtype: np.dtype | type,
    *,
    bottom_hsum: np.ndarray | None = None,
    bottom_index: int | None = None,
) -> None:
    y0 = max(0, center_y - radius)
    y1 = center_y + radius
    while hsum_rows and hsum_rows[0][0] < y0:
        hsum_rows.popleft()

    rows = [row for idx, row in hsum_rows if y0 <= idx <= y1]
    if not rows:
        return

    spatial_frame = np.sum(rows, axis=0, dtype=output_dtype)
    if bottom_hsum is not None and bottom_index is not None:
        missing_rows = y1 - bottom_index
        if missing_rows > 0:
            spatial_frame = spatial_frame + missing_rows * bottom_hsum

    if window_channels == 1:
        candidate = np.max(spatial_frame, axis=0)
    else:
        candidate_windows = np.apply_along_axis(
            _rolling_window_sums,
            1,
            spatial_frame,
            window_channels,
            output_dtype,
        )
        candidate = np.max(candidate_windows, axis=0)
    np.maximum(metric_values, candidate, out=metric_values)


def _horizontal_window_sums(
    row: np.ndarray,
    radius: int,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    nx = row.shape[0]
    prefix = np.vstack(
        (
            np.zeros((1, row.shape[1]), dtype=output_dtype),
            np.cumsum(row, axis=0, dtype=output_dtype),
        )
    )
    starts = np.maximum(np.arange(nx) - radius, 0)
    ends = np.minimum(np.arange(nx) + radius + 1, nx)
    return prefix[ends] - prefix[starts]


def _iter_trace_rows(
    path: Path,
    header: AscHeader,
    *,
    dtype: np.dtype | type,
) -> Iterator[tuple[int, np.ndarray]]:
    with path.open("rb") as fh:
        fh.seek(header.data_start_offset)
        for y in range(header.lines):
            row = np.empty((header.pixels_per_line, header.time_channels), dtype=dtype)
            for x in range(header.pixels_per_line):
                line = fh.readline()
                if not line:
                    found = y * header.pixels_per_line + x
                    raise ValueError(
                        f"Expected {header.pixel_count} data rows, found {found} in {path}"
                    )
                trace = np.fromstring(line, sep=" ", dtype=dtype)
                if trace.size != header.time_channels:
                    row_no = header.data_start_line + y * header.pixels_per_line + x
                    raise ValueError(
                        f"Data row {row_no} has {trace.size} values, "
                        f"expected {header.time_channels}"
                    )
                row[x, :] = trace
            yield y, row


def load_cube(
    path: PathLike,
    *,
    dtype: np.dtype | type = np.uint32,
) -> tuple[np.ndarray, AscHeader]:
    """Load the full cube as ``(lines, pixels_per_line, time_channels)``.

    This is convenient for small files and cache conversion, but large
    256 x 256 x 4096 files can require about 1 GiB when loaded as uint32.
    """

    path = Path(path)
    header = parse_header(path)
    data = np.loadtxt(path, skiprows=header.data_start_line - 1, dtype=dtype)
    expected = (header.pixel_count, header.time_channels)
    if data.shape != expected:
        raise ValueError(f"Loaded data shape {data.shape}, expected {expected}")
    return data.reshape(header.shape), header


def _extract_time_window_stream(
    path: Path,
    header: AscHeader,
    t1: int,
    t2: int,
    dtype: np.dtype | type,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    image = np.zeros((header.lines, header.pixels_per_line), dtype=output_dtype)
    for y, x, trace in iter_traces(path, header, dtype=dtype):
        image[y, x] = np.sum(trace[t1 : t2 + 1], dtype=output_dtype)
    return image


def _extract_time_window_loadtxt(
    path: Path,
    header: AscHeader,
    t1: int,
    t2: int,
    dtype: np.dtype | type,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    usecols = tuple(range(t1, t2 + 1))
    data = np.loadtxt(
        path,
        skiprows=header.data_start_line - 1,
        usecols=usecols,
        dtype=dtype,
    )
    if data.ndim == 1:
        sums = data.astype(output_dtype, copy=False)
    else:
        sums = np.sum(data, axis=1, dtype=output_dtype)
    return sums.reshape((header.lines, header.pixels_per_line))


def _resolve_window(
    header: AscHeader,
    start_channel: int | None,
    end_channel: int | None,
    start_ns: float | None,
    end_ns: float | None,
) -> tuple[int, int]:
    channel_args = start_channel is not None or end_channel is not None
    ns_args = start_ns is not None or end_ns is not None
    if channel_args and ns_args:
        raise ValueError("Use either channel bounds or ns bounds, not both")

    if ns_args:
        if start_ns is None or end_ns is None:
            raise ValueError("Both start_ns and end_ns are required")
        return channel_window_from_ns(header, start_ns, end_ns)

    start = 0 if start_channel is None else int(start_channel)
    end = header.time_channels - 1 if end_channel is None else int(end_channel)
    return _clamp_channel_window(header, start, end)


def _clamp_channel_window(header: AscHeader, start: int, end: int) -> tuple[int, int]:
    if end < start:
        raise ValueError("Window does not include any time channels")
    start = min(max(start, 0), header.time_channels - 1)
    end = min(max(end, 0), header.time_channels - 1)
    if end < start:
        raise ValueError("Clamped window does not include any time channels")
    return start, end


def _require_dt_ns(header: AscHeader) -> float:
    dt_ns = header.time_per_channel_ns
    if dt_ns is None or not math.isfinite(dt_ns) or dt_ns <= 0:
        raise ValueError("Header does not contain a valid Time per channel value")
    return dt_ns


def _display_dt_ns(header: AscHeader, time_step_ns: float | None) -> float:
    if time_step_ns is None:
        return _require_dt_ns(header)
    dt_ns = float(time_step_ns)
    if not math.isfinite(dt_ns) or dt_ns <= 0:
        raise ValueError("time_step_ns must be positive")
    return dt_ns
