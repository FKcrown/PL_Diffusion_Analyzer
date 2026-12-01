"""Unified in-memory cube loading for native SDT and legacy ASC files.

Maintains a strict single-file cache (LRU=1) so interactive preview and
single-pass batch processing avoid repeated 512 MB ASCII re-parsing while
keeping peak RAM bounded (~512 MiB for a 256 x 256 x 4096 uint16 cube).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Literal

import numpy as np

from .reader import AscHeader, PathLike, _iter_trace_rows, parse_header
from .sdt_export import get_time_axis_seconds, is_mapping_file, unify_to_yxnt

SourceKind = Literal["sdt", "asc"]


@dataclass(frozen=True)
class PlCube:
    """In-memory 3D PL intensity cube ``(lines, pixels_per_line, time_channels)``."""

    path: Path
    cube: np.ndarray
    header: AscHeader
    source_kind: SourceKind


def is_sdt_path(path: PathLike) -> bool:
    return Path(path).suffix.lower() == ".sdt"


def spatial_bin_cube(arr_yxnt: np.ndarray, radius: int) -> np.ndarray:
    """Apply SPCImage-compatible spatial binning to a 3D cube in memory.

    Uses 2D summed-area tables (integral images) and replicates the bottom row
    for missing downward neighbors to stay consistent with ``sdt_export.py``.
    """

    r = int(radius)
    if r <= 0:
        return arr_yxnt

    ny, nx, nt = arr_yxnt.shape
    # Replicate bottom row r times to match SPCImage bottom-edge behavior
    if r > 0:
        bottom = np.repeat(arr_yxnt[ny - 1 : ny, :, :], r, axis=0)
        ext = np.concatenate((arr_yxnt, bottom), axis=0)
    else:
        ext = arr_yxnt

    out_dtype = np.uint32
    padded = np.pad(ext.astype(out_dtype, copy=False), ((1, 0), (1, 0), (0, 0)), mode="constant", constant_values=0)
    integral = np.cumsum(np.cumsum(padded, axis=0, dtype=out_dtype), axis=1, dtype=out_dtype)

    y_idx = np.arange(ny)
    x_idx = np.arange(nx)
    y0 = np.maximum(y_idx - r, 0)
    y1 = y_idx + r + 1
    x0 = np.maximum(x_idx - r, 0)
    x1 = np.minimum(x_idx + r + 1, nx)

    result = (
        integral[y1[:, None], x1[None, :], :]
        - integral[y0[:, None], x1[None, :], :]
        - integral[y1[:, None], x0[None, :], :]
        + integral[y0[:, None], x0[None, :], :]
    )
    if result.max() <= np.iinfo(np.uint16).max:
        return result.astype(np.uint16, copy=False)
    return result


def load_sdt_cube(path: PathLike, *, spatial_bin: int = 0) -> PlCube:
    """Load a Becker & Hickl ``.sdt`` file directly into a memory cube."""

    import sdtfile

    source = Path(path)
    if spatial_bin < 0 or (spatial_bin > 0 and spatial_bin % 2 == 0):
        raise ValueError("空间合并窗口须为 0 或正奇数")

    with sdtfile.SdtFile(str(source)) as sf:
        data = np.asarray(sf.data)
        arr, ny, nx, nt, _ = unify_to_yxnt(data)
        t_axis_s = get_time_axis_seconds(sf, nt)
        time_per_channel_ps: float | None = None
        if t_axis_s is not None and t_axis_s.size >= 2:
            dt = float(np.mean(np.diff(t_axis_s)))
            if math.isfinite(dt) and dt > 0:
                time_per_channel_ps = dt * 1e12

    # Keep compact uint16 whenever values fit (512 MiB for 256x256x4096)
    if arr.dtype != np.uint16:
        if np.issubdtype(arr.dtype, np.integer) and arr.size and int(arr.min()) >= 0 and int(arr.max()) <= 65535:
            arr = arr.astype(np.uint16, copy=False)
        else:
            arr = np.asarray(arr, dtype=np.uint32)

    radius = (spatial_bin - 1) // 2 if spatial_bin > 0 else 0
    if radius > 0:
        arr = spatial_bin_cube(arr, radius)

    header = AscHeader(
        pixels_per_line=int(nx),
        lines=int(ny),
        time_channels=int(nt),
        time_per_channel_ps=time_per_channel_ps,
        data_start_line=1,
        data_start_offset=0,
    )
    return PlCube(path=source.resolve(), cube=arr, header=header, source_kind="sdt")


def load_asc_cube(path: PathLike) -> PlCube:
    """Load a legacy ``.asc`` file once into a preallocated compact NumPy cube."""

    source = Path(path)
    header = parse_header(source)
    # Preallocate uint32 buffer row-by-row to avoid np.loadtxt peak overhead
    cube = np.empty(header.shape, dtype=np.uint32)
    for y, row in _iter_trace_rows(source, header, dtype=np.uint32):
        cube[y, :, :] = row
    if cube.size and int(cube.max()) <= 65535:
        cube = cube.astype(np.uint16)
    return PlCube(path=source.resolve(), cube=cube, header=header, source_kind="asc")


class SingleCubeCache:
    """Strict single-entry (LRU=1) in-memory cube cache."""

    def __init__(self) -> None:
        self._key: tuple[Path, int, int, int] | None = None
        self._entry: PlCube | None = None

    def get(self, path: PathLike, *, spatial_bin: int = 0) -> PlCube:
        source = Path(path).resolve()
        stat = source.stat()
        key = (source, int(stat.st_size), int(stat.st_mtime_ns), int(spatial_bin))
        if self._key == key and self._entry is not None:
            return self._entry

        # Release previous cube before allocating the next one
        self._entry = None
        self._key = None

        if is_sdt_path(source):
            entry = load_sdt_cube(source, spatial_bin=spatial_bin)
        else:
            entry = load_asc_cube(source)

        self._key = key
        self._entry = entry
        return entry

    def clear(self) -> None:
        self._entry = None
        self._key = None


DEFAULT_CUBE_CACHE = SingleCubeCache()


def load_pl_cube(path: PathLike, *, spatial_bin: int = 0, use_cache: bool = True) -> PlCube:
    """Load either ``.sdt`` or ``.asc`` into a ``PlCube``."""

    if use_cache:
        return DEFAULT_CUBE_CACHE.get(path, spatial_bin=spatial_bin)
    if is_sdt_path(path):
        return load_sdt_cube(path, spatial_bin=spatial_bin)
    return load_asc_cube(path)


def scan_supported_files(folder: PathLike, *, include_mapping: bool = False) -> list[Path]:
    """Return sorted ``.sdt`` and ``*.sdt_binned_raw_data.asc`` files under ``folder``."""

    root = Path(folder)
    found: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        low = path.name.lower()
        if low.endswith(".sdt"):
            if include_mapping or not is_mapping_file(path):
                found.append(path)
        elif low.endswith(".sdt_binned_raw_data.asc"):
            found.append(path)
    return sorted(found, key=lambda p: (p.name.lower(), str(p).lower()))
