"""oss-fuzz-manager: build, run, measure and compare OSS-Fuzz targets."""

from .config import Target
from .utils import OfmError

__version__ = "0.1.0"
__all__ = ["OfmError", "Target", "__version__"]
