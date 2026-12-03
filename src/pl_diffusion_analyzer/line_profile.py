"""Geometry and shared sampling for line-profile previews and CSV exports."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class LineProfile:
    endpoints: tuple[float, float, float, float] | None = None
    slope: float = 1.0
    intercept: float = 0.0
    through_peak: bool = True
    vertical: bool = False
    length_um: float | None = None
    width: int = 1
    full: bool = False
    extend_to_boundary: bool = False
    track_time_peak: bool = False

    def grid(self, shape, peak, pixel_um):
        height, width = shape[:2]
        if self.endpoints is not None:
            x1, y1, x2, y2 = self.endpoints
            start = np.array([x1, y1], dtype=float)
            vector = np.array([x2 - x1, y2 - y1], dtype=float)
            length = np.linalg.norm(vector)
            if not np.isfinite(length) or length <= 0:
                raise ValueError("线段起点和终点必须是不同的有效坐标")
            direction = vector / length
            low, high = 0.0, length
        else:
            if self.vertical:
                direction = np.array([0.0, 1.0])
                start = np.array([self.intercept, 0.0])
            else:
                direction = np.array([1.0, self.slope]) / np.hypot(1, self.slope)
                start = np.array([0.0, self.intercept])
            if self.through_peak:
                start = np.asarray(peak, dtype=float)
        if self.endpoints is None or self.extend_to_boundary:
            low, high = -np.inf, np.inf
            for origin, step, limit in zip(start, direction, (width - 1, height - 1)):
                if step:
                    bounds = sorted((-origin / step, (limit - origin) / step))
                    low, high = max(low, bounds[0]), min(high, bounds[1])
                elif not 0 <= origin <= limit:
                    raise ValueError("直线没有穿过图像")
            if low > high:
                raise ValueError("直线没有穿过图像")
        if self.width < 1 or not np.isfinite(pixel_um) or pixel_um <= 0:
            raise ValueError("线宽和像素尺寸必须大于零")
        peak_centered = self.endpoints is None and self.through_peak
        if self.length_um is not None:
            if not np.isfinite(self.length_um) or self.length_um <= 0:
                raise ValueError("固定长度必须大于零")
            half = self.length_um / (2 * pixel_um)
            center = 0.0 if peak_centered else (low + high) / 2
            low, high = center - half, center + half
        if (high - low + 2) * self.width > 1_000_000:
            raise ValueError("采样点过多，请缩短线段或减小线宽")
        if peak_centered and low <= 0 <= high:
            before = np.linspace(low, 0, int(np.ceil(-low)) + 1)[:-1]
            after = np.linspace(0, high, int(np.ceil(high)) + 1)
            along = np.concatenate((before, after))
        else:
            along = np.linspace(low, high, int(np.ceil(high - low)) + 1)
        across = np.arange(self.width) - (self.width - 1) / 2
        normal = np.array([-direction[1], direction[0]])
        xy = start + along[:, None, None] * direction + across[None, :, None] * normal
        distance = along if peak_centered else along - low
        return distance * pixel_um, across * pixel_um, xy

    def sample(self, frames, xy):
        height, width = frames.shape[:2]
        x, y = np.moveaxis(xy, -1, 0)
        valid = (x >= -1e-9) & (x <= width - 1 + 1e-9) & (y >= -1e-9) & (y <= height - 1 + 1e-9)
        x, y = x.clip(0, width - 1), y.clip(0, height - 1)
        x0, y0 = x.astype(int), y.astype(int)
        x1, y1 = (x0 + 1).clip(max=width - 1), (y0 + 1).clip(max=height - 1)
        dx, dy = x - x0, y - y0
        if frames.ndim == 3:
            dx, dy, valid = dx[..., None], dy[..., None], valid[..., None]
        values = ((1 - dy) * ((1 - dx) * frames[y0, x0] + dx * frames[y0, x1])
                  + dy * ((1 - dx) * frames[y1, x0] + dx * frames[y1, x1]))
        return np.where(valid, values, np.nan)

    @staticmethod
    def average(values):
        count = np.isfinite(values).sum(axis=1)
        total = np.nansum(values, axis=1)
        return np.divide(total, count, out=np.full_like(total, np.nan), where=count > 0)

    def grid_for_frame(
        self,
        shape: tuple[int, ...],
        static_peak: tuple[float, float],
        frame_peak: tuple[float, float],
        pixel_um: float,
    ):
        """Return ``(distance, across, xy)`` for one frame, shifting both segment & line modes when tracking."""
        distance, across, base_xy = self.grid(shape, static_peak, pixel_um)
        if not self.track_time_peak:
            return distance, across, base_xy
        shift = np.array(
            [float(frame_peak[0]) - float(static_peak[0]), float(frame_peak[1]) - float(static_peak[1])],
            dtype=float,
        )
        return distance, across, base_xy + shift

    def sample_frames(self, frames: np.ndarray, static_peak: tuple[int, int], pixel_um: float):
        """Sample a 3D frame stack ``(H, W, T)``, optionally tracking each frame's peak."""
        distance, across, base_xy = self.grid(frames.shape, static_peak, pixel_um)
        if not self.track_time_peak or frames.ndim != 3:
            return distance, across, self.sample(frames, base_xy)

        ny, nx, nt = frames.shape
        out = np.empty((base_xy.shape[0], base_xy.shape[1], nt), dtype=float)
        sx, sy = float(static_peak[0]), float(static_peak[1])
        for t_idx in range(nt):
            plane = frames[:, :, t_idx]
            fy, fx = np.unravel_index(int(np.argmax(plane)), (ny, nx))
            shift = np.array([float(fx) - sx, float(fy) - sy], dtype=float)
            shifted_xy = base_xy + shift
            out[:, :, t_idx] = self.sample(plane, shifted_xy)
        return distance, across, out
