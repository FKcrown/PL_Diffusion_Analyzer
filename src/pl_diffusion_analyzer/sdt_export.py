"""Becker & Hickl SDT conversion adapted from BH_Batch_Export/export_sdt.py."""

from dataclasses import dataclass
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np


def is_mapping_file(path: Path) -> bool:
    """判断 SDT 是否为 mapping 文件。

    优先从文件头部的 SP_ADC_RE 读取时间通道数:
    - 1024 视为 mapping;
    - 4096 视为载流子扩散;
    读取失败时, 回退到按文件名是否包含 "mapping" 进行判断。
    """

    # 名称启发式: 兼容旧逻辑
    stem = path.stem.lower()
    name_hint = "mapping" in stem

    adc_re = None
    try:
        # 只读前几 KB 作为头信息, 解析其中的 ASCII 文本
        with open(path, "rb") as f:
            head = f.read(8192)
        text = head.decode("ascii", errors="ignore")
        # 形如: #SP [SP_ADC_RE,I,1024]
        m = re.search(r"SP_ADC_RE\s*,\s*I\s*,\s*(\d+)", text)
        if m:
            adc_re = int(m.group(1))
    except Exception:
        adc_re = None

    # 若能从头信息读出 ADC 分辨率, 以此为准
    if adc_re is not None:
        if adc_re == 1024:
            return True
        if adc_re == 4096:
            return False
        # 其它分辨率暂时无法确定, 回退到名称判断

    return name_hint


def ensure_parent_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def next_copy_name(path: Path) -> Path:
    """Return a non-existing path by appending ' (n)' before suffix if needed."""
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    i = 1
    while True:
        candidate = path.with_name(f"{stem} ({i}){suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def detect_axes(data: np.ndarray):
    """
    Detect (ny, nx, nt) and axis indices. Heuristics:
    - Time axis = largest dimension (typically 256~4096) if ndim==3.
    - If ndim==2 and one dim >= 128, treat that as time and the other as pixels (ny=1, nx=pixels).
    - If ndim==1, treat as a single pixel with time trace (ny=1, nx=1, nt=len(data)).
    Returns: (ny, nx, nt, time_axis_index)
    """
    shape = data.shape
    ndim = data.ndim

    if ndim == 3:
        # time axis is the max dimension
        time_axis = int(np.argmax(shape))
        nt = int(shape[time_axis])
        other = [int(shape[i]) for i in range(3) if i != time_axis]
        if len(other) != 2:
            raise RuntimeError("Unexpected 3D shape")
        ny, nx = other  # assume (ny, nx)
        return ny, nx, nt, time_axis

    if ndim == 2:
        h, w = shape
        if max(h, w) >= 128:
            # assume time axis = the larger dim
            if h >= w:
                return 1, w, h, 0  # (ny, nx, nt, time_axis_index)
            else:
                return 1, h, w, 1
        else:
            # pure 2D image, no time info
            return h, w, 1, None

    if ndim == 1:
        return 1, 1, int(shape[0]), 0

    raise RuntimeError(f"Unsupported data ndim: {ndim}")


def unify_to_yxnt(data: np.ndarray):
    """Unify arbitrary dimensional data into (ny, nx, nt) by:
    - Detecting time axis as the largest dimension.
    - Moving time axis to the last.
    - Choosing the two largest remaining dimensions as spatial (ny, nx),
      summing over any other remaining dimensions.
    Returns: (arr_yxnt, ny, nx, nt, time_axis_index)
    """
    arr = np.asarray(data)
    shape = arr.shape
    ndim = arr.ndim
    if ndim == 0:
        raise RuntimeError("Unsupported data ndim: 0")

    time_axis = int(np.argmax(shape))
    nt = int(shape[time_axis])
    arr = np.moveaxis(arr, time_axis, -1)

    lead_dims = arr.shape[:-1]
    if len(lead_dims) == 0:
        arr = arr.reshape(1, 1, nt)
        return arr, 1, 1, nt, time_axis
    if len(lead_dims) == 1:
        nx = int(lead_dims[0])
        arr = arr.reshape(1, nx, nt)
        return arr, 1, nx, nt, time_axis
    if len(lead_dims) == 2:
        ny, nx = int(lead_dims[0]), int(lead_dims[1])
        return arr, ny, nx, nt, time_axis

    dims = list(map(int, lead_dims))
    idx_sorted = sorted(range(len(dims)), key=lambda i: dims[i], reverse=True)
    keep_i, keep_j = idx_sorted[0], idx_sorted[1]
    order = [keep_i, keep_j] + [k for k in range(len(dims)) if k not in (keep_i, keep_j)] + [len(dims)]
    arr = np.transpose(arr, axes=order)
    while arr.ndim > 3:
        arr = arr.sum(axis=2)
    ny, nx = int(arr.shape[0]), int(arr.shape[1])
    return arr, ny, nx, nt, time_axis


def spatial_bin_trace(arr_yxnt: np.ndarray, y: int, x: int, radius: int) -> np.ndarray:
    """返回像素 (y, x) 的时序, 同时做空间 bin。

    为了模拟 SPCImage 的导出, 在底部一行缺少向下邻居时, 需要复制最后一行的数据,
    使得 3×3 等窗口与软件一致。
    """

    ny, nx, nt = arr_yxnt.shape
    if radius <= 0:
        return np.asarray(arr_yxnt[y, x, :], dtype=np.int64)

    r = int(radius)
    # 先对合法范围做零越界求和
    y0, y1 = max(0, y - r), min(ny - 1, y + r)
    x0, x1 = max(0, x - r), min(nx - 1, x + r)
    patch = arr_yxnt[y0 : y1 + 1, x0 : x1 + 1, :]
    trace = patch.sum(axis=(0, 1), dtype=np.int64)

    # 底部边界: SPCImage 会用最后一行补齐缺失的正向邻居
    missing_rows = y + r - (ny - 1)
    if missing_rows > 0:
        # 缺失的行全部视作最后一行, 以保持 SPCImage 的导出行为
        # 例如 r=1 时, 最底行需要补 1 条“向下”邻居
        bottom_patch = arr_yxnt[ny - 1, x0 : x1 + 1, :].sum(axis=0, dtype=np.int64)
        trace += missing_rows * bottom_patch

    return trace


def get_time_axis_seconds(sf, nt: int):
    """Best-effort to obtain time axis in seconds.
    Returns np.ndarray shape (nt,) or None.
    """
    # Try common attributes
    for name in ("time", "times", "time_axis", "lifetime", "tcspc_times"):
        try:
            t = getattr(sf, name, None)
        except Exception:
            t = None
        if t is None:
            continue
        try:
            arr = np.asarray(t)
        except Exception:
            continue
        if arr.ndim == 1 and arr.size == nt:
            return arr.astype(np.float64)
        # Some versions might return list-of-arrays per page
        if isinstance(t, (list, tuple)) and len(t) > 0:
            try:
                arr0 = np.asarray(t[0])
                if arr0.ndim == 1 and arr0.size == nt:
                    return arr0.astype(np.float64)
            except Exception:
                pass

    # Fallback: Some sdtfile versions expose header info that can be used
    try:
        # This is heuristic: many BH files store a TAC range (seconds) and ADC resolution (bins)
        tac_range = None
        adc_re = None
        # Try nested attributes that sometimes exist
        for attr in ("meas_desc", "measurement_description", "info", "header"):
            meta = getattr(sf, attr, None)
            if meta is None:
                continue
            # try common key names if it's dict-like
            try:
                if tac_range is None:
                    tac_range = meta.get("tac_range")
                if adc_re is None:
                    adc_re = meta.get("adc_re") or meta.get("adc_resolution")
            except Exception:
                pass
        if tac_range is not None:
            if adc_re is None:
                adc_re = nt
            if adc_re:
                step = float(tac_range) / float(adc_re)
                return np.linspace(0.0, step * (nt - 1), nt, dtype=np.float64)
    except Exception:
        pass
    return None


def export_photons(sdt_path: Path, out_path: Path):
    import sdtfile

    with sdtfile.SdtFile(str(sdt_path)) as sf:
        data = np.asarray(sf.data)
        arr, ny, nx, nt, _ = unify_to_yxnt(data)
        img = arr.sum(axis=-1).astype(np.int64)
        if img.ndim == 1:
            img = img.reshape(1, -1)
        np.savetxt(out_path, img, fmt="%d", delimiter=" ")


def export_binned_raw_data(sdt_path: Path, out_path: Path, *, radius: int = 0):
    import sdtfile

    with sdtfile.SdtFile(str(sdt_path)) as sf:
        data = np.asarray(sf.data)
        arr, ny, nx, nt, _ = unify_to_yxnt(data)

        t_axis_s = get_time_axis_seconds(sf, nt)
        time_per_channel_ps = None
        if t_axis_s is not None and t_axis_s.size >= 2:
            dt = float(np.mean(np.diff(t_axis_s)))
            if math.isfinite(dt) and dt > 0:
                time_per_channel_ps = dt * 1e12

        ensure_parent_dir(out_path)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(f"Number of pixels in line: {nx}\n")
            f.write(f"Number of lines: {ny}\n")
            f.write(f"Number of time channels: {nt}\n")
            if time_per_channel_ps is not None:
                f.write(f"Time per channel: {time_per_channel_ps:.4f} ps\n")
            else:
                f.write("Time per channel: unknown\n")
            f.write(f"Pixel(x=1,y=1,t=1)...Pixel(x=1,y=1,t={nt})\n")
            f.write(f"Pixel(x=2,y=1,t=1)...Pixel(x=2,y=1,t={nt})\n")
            f.write("...\n")
            f.write(f"Pixel(x={nx},y=1,t=1)...Pixel(x={nx},y=1,t={nt})\n")
            f.write(f"Pixel(x=1,y=2,t=1)...Pixel(x=1,y=2,t={nt})\n")
            f.write("... ...\n")
            f.write(f"Pixel(x={nx},y={ny},t=1)...Pixel(x={nx},y={ny},t={nt})\n")

            for y in range(ny):
                for x in range(nx):
                    if radius > 0:
                        trace = spatial_bin_trace(arr, y, x, radius).astype(np.int64)
                    else:
                        trace = np.asarray(arr[y, x, :], dtype=np.int64)
                    f.write(" ".join(map(str, trace.tolist())) + "\n")


@dataclass(frozen=True)
class SdtOptions:
    output_dir: Path | None = None
    overwrite: bool = False
    spatial_bin: int = 0
    photons: bool = False
    include_mapping: bool = False


def convert_sdt(source: Path, options: SdtOptions) -> Path | None:
    if not options.include_mapping and is_mapping_file(source):
        return None
    size = options.spatial_bin
    if size < 0 or (size > 0 and size % 2 == 0):
        raise ValueError("转换空间合并窗口须为 0 或正奇数")
    folder = options.output_dir or source.parent
    folder.mkdir(parents=True, exist_ok=True)
    suffix = ".sdt_binned_raw_data.asc"
    target = folder / f"{source.stem}{suffix}"
    if not options.overwrite:
        index = 1
        while target.exists():
            target = folder / f"{source.stem} ({index}){suffix}"
            index += 1
    with TemporaryDirectory(dir=folder) as scratch:
        temporary = Path(scratch) / target.name
        export_binned_raw_data(source, temporary, radius=size // 2)
        if options.photons:
            photon_name = target.name.removesuffix(suffix) + ".sdt_photons.asc"
            photon_target = folder / photon_name
            if not options.overwrite:
                photon_target = next_copy_name(photon_target)
            photon_tmp = Path(scratch) / photon_name
            export_photons(source, photon_tmp)
            photon_tmp.replace(photon_target)
        temporary.replace(target)
    return target


