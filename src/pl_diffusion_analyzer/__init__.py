"""PL Diffusion Analyzer — TRPL spatial profile & MSD diffusion analysis."""

from .data_source import PlCube, SingleCubeCache, load_pl_cube, scan_supported_files
from .line_profile import LineProfile
from .msd import LinearFitInterval, LinearFitResult, MsdSeries, fit_linear_interval

__version__ = "1.0.0"

__all__ = [
    "LinearFitInterval",
    "LinearFitResult",
    "LineProfile",
    "MsdSeries",
    "PlCube",
    "SingleCubeCache",
    "__version__",
    "fit_linear_interval",
    "load_pl_cube",
    "scan_supported_files",
]
