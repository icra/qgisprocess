"""Processing results and ownership of automatically generated files."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from .catalog import OutputSpec
from .transport import ProcessOutput


@dataclass(frozen=True)
class Result:
    algorithm: str
    inputs: Mapping[str, Any]
    outputs: Mapping[str, Any]
    output_specs: Mapping[str, OutputSpec]
    response: Mapping[str, Any]
    process: ProcessOutput
    _workspace: Path = field(repr=False, compare=False)
    _owner: TemporaryDirectory[str] = field(repr=False, compare=False)

    @property
    def returncode(self) -> int:
        return self.process.returncode

    @property
    def stdout(self) -> str:
        return self.process.stdout

    @property
    def stderr(self) -> str:
        return self.process.stderr

    @property
    def log(self) -> Any:
        return self.response.get("log")

    def output(self, name: str | None = None) -> Any:
        """Return a named output or select OUTPUT, output, or the first available value."""
        if name is not None:
            return self.outputs[name]
        for label in ("OUTPUT", "output"):
            if label in self.outputs:
                return self.outputs[label]
        if not self.outputs:
            raise KeyError("QGIS returned no outputs.")
        return next(iter(self.outputs.values()))

    def output_at(self, index: int) -> Any:
        return tuple(self.outputs.values())[index]

    def outputs_of_type(self, qgis_type: str) -> dict[str, Any]:
        return {
            name: value for name, value in self.outputs.items()
            if name in self.output_specs and self.output_specs[name].type == qgis_type
        }

    def cleanup(self) -> None:
        """Remove files written to the private workspace for this execution."""
        try:
            shutil.rmtree(self._workspace)
        except FileNotFoundError:
            if self._workspace.exists():
                raise

    def read_vector(self, name: str | None = None, **kwargs: Any) -> Any:
        """Read a file-based output as a GeoPandas GeoDataFrame."""
        import geopandas as gpd

        source = self.output(name)
        if isinstance(source, str) and "|layername=" in source:
            source, layer = source.rsplit("|layername=", 1)
            kwargs.setdefault("layer", layer)
        return gpd.read_file(source, **kwargs)

    def open_raster(self, name: str | None = None, **kwargs: Any) -> Any:
        """Open a raster output with Rasterio. The caller closes the dataset."""
        import rasterio

        return rasterio.open(self.output(name), **kwargs)
