"""Use the algorithms of an installed QGIS from Python."""

from .arguments import Color, Extent, Point
from .catalog import Algorithm, AlgorithmSpec, OutputSpec, ParameterSpec, Plugin, Provider
from .client import QgisProcess
from .discovery import detect_executables
from .errors import QgisCommandError, QgisError, QgisNotFoundError, QgisProtocolError
from .result import Result
from .transport import ProcessOutput

__all__ = [
    "Algorithm", "AlgorithmSpec", "Color", "Extent", "OutputSpec", "ParameterSpec",
    "Plugin", "Point", "ProcessOutput", "Provider", "QgisCommandError", "QgisError",
    "QgisNotFoundError", "QgisProcess", "QgisProtocolError", "Result", "detect_executables",
]
