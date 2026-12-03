"""Profile exports built on top of ASC PL readers."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
import math

import numpy as np

from .line_profile import LineProfile

from .reader import (
    AscHeader,
    PathLike,
    PeakWindow,
    _display_dt_ns,
    extract_time_window,
    find_peak_time_window,
    parse_header,
)


@dataclass(frozen=True)
class PeakXProfileExport:
    """Summary for an exported X-axis profile CSV."""

    output_path: Path
    profile_axis: str
    peak: PeakWindow
    peak_x: int
    peak_y: int
    time_offsets_ns: tuple[float, ...]
    display_times_ns: tuple[float, ...]
    profile: np.ndarray


@dataclass(frozen=True)
class IntensityExport:
    """Summary for an exported 2D intensity CSV."""

    output_path: Path
    start_channel: int
    end_channel: int
    start_time_ns: float
    end_time_ns: float
    image: np.ndarray


def export_peak_x_profile_csv(
    path: PathLike,
    output_path: PathLike,
    *,
    step_ns: float = 0.05,
    duration_ns: float = 5.0,
    pixel_size_um: float = 0.037,
    window_channels: int = 1,
    spatial_radius: int = 0,
    bin_pix: int | None = None,
    time_step_ns: float | None = None,
    display_channel_offset: int = 0,
    dtype: np.dtype | type = np.uint32,
    output_dtype: np.dtype | type = np.uint64,
    profile_axis: str = "x",
    pre_peak_points: int = 6,
    line: LineProfile | None = None,
    track_time_peak: bool = False,
) -> PeakXProfileExport:
    """Export X-axis spatially binned profiles after the brightest PL frame.

    The CSV matches the existing summary workbook convention: first column is
    ``X坐标`` and time columns are relative offsets ``0, 0.05, ...`` from the
    detected peak time. ``duration_ns`` includes the endpoint, so
    ``duration_ns=5`` and ``step_ns=0.05`` produce 101 time columns
    (``0`` through ``5``).
    """

    path = Path(path)
    output_path = Path(output_path)
    is_sdt = path.suffix.lower() == ".sdt"
    pl_cube = None
    if is_sdt:
        from .data_source import load_pl_cube

        pl_cube = load_pl_cube(path)
        header = pl_cube.header
    else:
        header = parse_header(path)
    display_dt_ns = _display_dt_ns(header, time_step_ns)
    channel_stride = _channel_stride(step_ns, display_dt_ns)
    sample_count = _sample_count(duration_ns, step_ns)
    pre_peak_points = _pre_peak_points(pre_peak_points)

    if bin_pix is not None:
        spatial_radius = max(0, int(bin_pix) - 1)
    spatial_radius = int(spatial_radius)
    if spatial_radius < 0:
        raise ValueError("spatial_radius must be non-negative")

    profile_axis = "line" if line is not None else _normalize_profile_axis(profile_axis)

    if pl_cube is not None:
        from .reader import find_peak_time_window_from_cube

        peak = find_peak_time_window_from_cube(
            pl_cube.cube,
            header,
            window_channels=window_channels,
            metric="max_pixel",
            spatial_radius=spatial_radius,
            time_step_ns=time_step_ns,
            display_channel_offset=display_channel_offset,
            output_dtype=output_dtype,
        )
    else:
        peak = find_peak_time_window(
            path,
            window_channels=window_channels,
            metric="max_pixel",
            spatial_radius=spatial_radius,
            time_step_ns=time_step_ns,
            display_channel_offset=display_channel_offset,
            dtype=dtype,
            output_dtype=output_dtype,
        )

    offsets_index = np.arange(sample_count + pre_peak_points, dtype=np.int64) - pre_peak_points
    channels = peak.start_channel + offsets_index * channel_stride
    if int(channels[0]) < 0:
        raise ValueError(
            f"Requested profile starts at channel {int(channels[0])}, "
            f"but the ASC file only has channels 0..{header.time_channels - 1}"
        )
    if int(channels[-1]) >= header.time_channels:
        raise ValueError(
            f"Requested profile ends at channel {int(channels[-1])}, "
            f"but the ASC file only has channels 0..{header.time_channels - 1}"
        )

    if pl_cube is not None:
        planes = pl_cube.cube[:, :, channels]
    else:
        planes = _load_selected_planes(path, header, channels, dtype=dtype)
    spatial_planes = _spatial_window_sums(planes, spatial_radius, output_dtype=output_dtype)
    peak_index = pre_peak_points if pre_peak_points < spatial_planes.shape[2] else 0
    peak_y, peak_x = np.unravel_index(int(np.argmax(spatial_planes[:, :, peak_index])), header.shape[:2])
    if line is not None:
        distance, across, values = line.sample_frames(spatial_planes, (peak_x, peak_y), pixel_size_um)
        profile = values.reshape(-1, len(channels)) if line.full else line.average(values)
    elif profile_axis == "y":
        if track_time_peak:
            ny, _, nt = spatial_planes.shape
            tracked = np.empty((ny, nt), dtype=spatial_planes.dtype)
            for ti in range(nt):
                _, fx = np.unravel_index(int(np.argmax(spatial_planes[:, :, ti])), header.shape[:2])
                tracked[:, ti] = spatial_planes[:, fx, ti]
            profile = _drop_axis_endpoints(tracked)
        else:
            profile = _drop_axis_endpoints(spatial_planes[:, peak_x, :])
    else:
        if track_time_peak:
            _, nx, nt = spatial_planes.shape
            tracked = np.empty((nx, nt), dtype=spatial_planes.dtype)
            for ti in range(nt):
                fy, _ = np.unravel_index(int(np.argmax(spatial_planes[:, :, ti])), header.shape[:2])
                tracked[:, ti] = spatial_planes[fy, :, ti]
            profile = _drop_axis_endpoints(tracked)
        else:
            profile = _drop_axis_endpoints(spatial_planes[peak_y, :, :])

    offsets = tuple(float(int(index) * step_ns) for index in offsets_index)
    display_times = tuple(
        float((int(channel) - int(display_channel_offset)) * display_dt_ns) for channel in channels
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if line is None:
        _write_profile_csv(output_path, profile, offsets, float(pixel_size_um), profile_axis)
    else:
        with output_path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            headings = ["沿线距离 (µm)", "横向偏移 (µm)"] if line.full else ["沿线距离 (µm)"]
            writer.writerow([*headings, *map(_format_number, offsets)])
            coordinates = ((d, a) for d in distance for a in across) if line.full else ((d,) for d in distance)
            for coordinate, row in zip(coordinates, profile):
                writer.writerow([*map(_format_number, coordinate), *(
                    _format_number(value) if np.isfinite(value) else "" for value in row
                )])

    return PeakXProfileExport(
        output_path=output_path,
        profile_axis=profile_axis,
        peak=peak,
        peak_x=int(peak_x),
        peak_y=int(peak_y),
        time_offsets_ns=offsets,
        display_times_ns=display_times,
        profile=profile,
    )


def export_intensity_csv(
    path: PathLike,
    output_path: PathLike,
    *,
    start_ns: float,
    end_ns: float | None = None,
    pixel_size_um: float = 0.037,
    spatial_radius: int = 0,
    bin_pix: int | None = None,
    time_step_ns: float | None = None,
    display_channel_offset: int = 0,
    dtype: np.dtype | type = np.uint32,
    output_dtype: np.dtype | type = np.uint64,
) -> IntensityExport:
    """Export a raw 2D intensity matrix for one display time."""

    path = Path(path)
    output_path = Path(output_path)
    header = parse_header(path)
    display_dt_ns = _display_dt_ns(header, time_step_ns)

    start_time = float(start_ns)
    end_time = start_time
    if end_ns is not None and not math.isclose(float(end_ns), start_time, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("export_intensity_csv exports one time point; expand ranges before calling it")

    start_channel = _display_channel_from_ns(start_time, display_dt_ns, display_channel_offset)
    end_channel = start_channel
    if start_channel < 0 or end_channel >= header.time_channels:
        raise ValueError(
            f"Requested intensity window maps to channels {start_channel}..{end_channel}, "
            f"but the ASC file only has channels 0..{header.time_channels - 1}"
        )

    if bin_pix is not None:
        spatial_radius = max(0, int(bin_pix) - 1)
    spatial_radius = int(spatial_radius)
    if spatial_radius < 0:
        raise ValueError("spatial_radius must be non-negative")

    image = extract_time_window(
        path,
        start_channel=start_channel,
        end_channel=end_channel,
        dtype=dtype,
        method="loadtxt",
        output_dtype=output_dtype,
    )
    if spatial_radius > 0:
        image = _spatial_window_sums(
            image[:, :, np.newaxis],
            spatial_radius,
            output_dtype=output_dtype,
        )[:, :, 0]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    _write_intensity_csv(output_path, image)

    return IntensityExport(
        output_path=output_path,
        start_channel=int(start_channel),
        end_channel=int(end_channel),
        start_time_ns=start_time,
        end_time_ns=end_time,
        image=image,
    )


def _channel_stride(step_ns: float, display_dt_ns: float) -> int:
    step_ns = float(step_ns)
    if not math.isfinite(step_ns) or step_ns <= 0:
        raise ValueError("step_ns must be positive")
    stride = int(round(step_ns / display_dt_ns))
    if stride < 1 or not math.isclose(stride * display_dt_ns, step_ns, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError("step_ns must be an integer number of displayed channels")
    return stride


def _sample_count(duration_ns: float, step_ns: float) -> int:
    duration_ns = float(duration_ns)
    if not math.isfinite(duration_ns) or duration_ns <= 0:
        raise ValueError("duration_ns must be positive")
    interval_count = int(round(duration_ns / float(step_ns)))
    if (
        interval_count < 1
        or not math.isclose(interval_count * float(step_ns), duration_ns, rel_tol=1e-9, abs_tol=1e-12)
    ):
        raise ValueError("duration_ns must be an integer multiple of step_ns")
    return interval_count + 1


def _pre_peak_points(pre_peak_points: int) -> int:
    points = int(pre_peak_points)
    if points < 0:
        raise ValueError("pre_peak_points must be non-negative")
    return points


def _display_channel_from_ns(time_ns: float, display_dt_ns: float, display_channel_offset: int) -> int:
    return int(round(float(time_ns) / display_dt_ns)) + int(display_channel_offset)


def _normalize_profile_axis(profile_axis: str) -> str:
    axis = str(profile_axis).strip().lower()
    if axis not in {"x", "y"}:
        raise ValueError("profile_axis must be 'x' or 'y'")
    return axis


def _load_selected_planes(
    path: Path,
    header: AscHeader,
    channels: np.ndarray,
    *,
    dtype: np.dtype | type,
) -> np.ndarray:
    data = np.loadtxt(
        path,
        skiprows=header.data_start_line - 1,
        usecols=tuple(int(channel) for channel in channels),
        dtype=dtype,
        ndmin=2,
    )
    expected = (header.pixel_count, len(channels))
    if data.shape != expected:
        raise ValueError(f"Loaded data shape {data.shape}, expected {expected}")
    return data.reshape((header.lines, header.pixels_per_line, len(channels)))


def _spatial_window_sums(
    planes: np.ndarray,
    radius: int,
    *,
    output_dtype: np.dtype | type,
) -> np.ndarray:
    values = planes.astype(output_dtype, copy=False)
    if radius == 0:
        return values

    ny, nx, _ = values.shape
    padded = np.pad(values, ((1, 0), (1, 0), (0, 0)), mode="constant", constant_values=0)
    integral = np.cumsum(np.cumsum(padded, axis=0, dtype=output_dtype), axis=1, dtype=output_dtype)

    y0 = np.maximum(np.arange(ny) - radius, 0)
    y1 = np.minimum(np.arange(ny) + radius + 1, ny)
    x0 = np.maximum(np.arange(nx) - radius, 0)
    x1 = np.minimum(np.arange(nx) + radius + 1, nx)

    return (
        integral[y1[:, None], x1[None, :], :]
        - integral[y0[:, None], x1[None, :], :]
        - integral[y1[:, None], x0[None, :], :]
        + integral[y0[:, None], x0[None, :], :]
    )


def _write_profile_csv(
    output_path: Path,
    profile: np.ndarray,
    offsets_ns: tuple[float, ...],
    pixel_size_um: float,
    profile_axis: str = "x",
) -> None:
    with output_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        axis_label = "Y\u5750\u6807" if profile_axis == "y" else "X\u5750\u6807"
        writer.writerow([axis_label, *(_format_number(offset) for offset in offsets_ns)])
        for x_index, values in enumerate(profile):
            x_um = pixel_size_um * (x_index + 1)
            writer.writerow([_format_number(x_um), *(str(int(value)) for value in values)])


def _write_intensity_csv(output_path: Path, image: np.ndarray) -> None:
    with output_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        for values in image:
            writer.writerow([str(int(value)) for value in values])


def _format_number(value: float) -> str:
    text = f"{value:.12g}"
    return "0" if text == "-0" else text


def _drop_axis_endpoints(profile: np.ndarray) -> np.ndarray:
    if profile.shape[0] < 2:
        raise ValueError("profile needs at least two X samples to drop the terminal endpoint")
    return profile[:-1, :]
