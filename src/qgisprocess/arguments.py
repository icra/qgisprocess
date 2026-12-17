"""Convert Python values to QGIS Processing inputs."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4
import warnings

from .catalog import ParameterSpec


@dataclass(frozen=True)
class Extent:
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    crs: str | None = None

    def as_qgis(self) -> str:
        suffix = f"[{self.crs}]" if self.crs else ""
        return f"{self.xmin},{self.xmax},{self.ymin},{self.ymax}{suffix}"


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    crs: str | None = None

    def as_qgis(self) -> str:
        suffix = f"[{self.crs}]" if self.crs else ""
        return f"{self.x},{self.y}{suffix}"


@dataclass(frozen=True)
class Color:
    red: int
    green: int
    blue: int
    alpha: float = 1.0

    def __post_init__(self) -> None:
        if not all(0 <= channel <= 255 for channel in (self.red, self.green, self.blue)):
            raise ValueError("RGB channels must be between 0 and 255.")
        if not 0 <= self.alpha <= 1:
            raise ValueError("The alpha channel must be between 0 and 1.")

    def as_qgis(self) -> str:
        return f"rgba({self.red}, {self.green}, {self.blue}, {self.alpha})"


_DESTINATIONS = {
    "sink": ".gpkg",
    "vectorDestination": ".gpkg",
    "rasterDestination": ".tif",
    "folderDestination": "",
    "fileDestination": "",
    "pointCloudDestination": ".laz",
    "vectorTileDestination": ".mbtiles",
}


def _write_raster(value: Any, path: Path) -> None:
    import rasterio

    profile = value.profile.copy()
    profile["driver"] = "GTiff"
    with rasterio.open(path, "w", **profile) as output:
        for band in value.indexes:
            for _, window in value.block_windows(band):
                output.write(value.read(band, window=window), band, window=window)
            output.update_tags(band, **value.tags(band))
            description = value.descriptions[band - 1]
            if description:
                output.set_band_description(band, description)
            try:
                colors = value.colormap(band)
            except ValueError:
                pass
            else:
                output.write_colormap(band, colors)
        output.update_tags(**value.tags())
        output.colorinterp = value.colorinterp
        output.scales = value.scales
        output.offsets = value.offsets
        if any(rasterio.enums.MaskFlags.per_dataset in flags for flags in value.mask_flag_enums):
            for _, window in value.block_windows(1):
                output.write_mask(value.dataset_mask(window=window), window=window)


def _adapt_spatial(value: Any, staging: Path) -> Any:
    modules = {kind.__module__.partition(".")[0] for kind in type(value).__mro__}
    if "geopandas" in modules:
        import geopandas as gpd

        if isinstance(value, (gpd.GeoDataFrame, gpd.GeoSeries)):
            if isinstance(value, gpd.GeoSeries):
                value = gpd.GeoDataFrame(geometry=value, crs=value.crs)
            staging.mkdir(exist_ok=True)
            path = staging / f"{uuid4().hex}.gpkg"
            value.to_file(path, layer="features", driver="GPKG", index=False)
            return str(path)
    if "rasterio" in modules and hasattr(value, "read") and hasattr(value, "profile"):
        staging.mkdir(exist_ok=True)
        path = staging / f"{uuid4().hex}.tif"
        _write_raster(value, path)
        return str(path)
    if "pyproj" in modules and callable(getattr(value, "to_wkt", None)):
        return value.to_wkt()
    raise TypeError(f"Unsupported QGIS input: {type(value).__name__}.")


def _encode_value(value: Any, staging: Path) -> Any:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, os.PathLike):
        return os.fsdecode(value)
    if isinstance(value, (Extent, Point, Color)):
        return value.as_qgis()
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("Keys in a QGIS input object must be strings.")
        return {key: _encode_value(item, staging) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_encode_value(item, staging) for item in value]
    return _adapt_spatial(value, staging)


def _enum(value: Any, spec: ParameterSpec) -> Any:
    if isinstance(value, (list, tuple)):
        return [_enum(item, spec) for item in value]
    raw_definition = spec.raw.get("raw_definition") or {}
    if not isinstance(value, str) or not spec.options or raw_definition.get("uses_static_strings"):
        return value
    if value in spec.options:
        return spec.options.index(value)
    if value.isascii() and value.isdecimal():
        return int(value)
    raise ValueError(f"Invalid option {value!r} for {spec.name}; expected one of {spec.options}.")


def _relief_colors(value: Any) -> Any:
    if isinstance(value, (tuple, list)):
        ranges = []
        for minimum, maximum, color in value:
            red, green, blue = (color.red, color.green, color.blue) if isinstance(color, Color) else color
            ranges.append(f"{minimum}, {maximum}, {red}, {green}, {blue}")
        return ";".join(ranges)
    return value


def build_payload(
    values: Mapping[str, Any],
    parameters: Mapping[str, ParameterSpec],
    workspace: Path,
    *,
    strict: bool,
    auto_outputs: bool,
    project_path: str | os.PathLike[str] | None,
    ellipsoid: str | None,
) -> dict[str, Any]:
    if not all(isinstance(key, str) for key in values):
        raise TypeError("Processing input names must be strings.")
    unknown = values.keys() - parameters.keys()
    if unknown:
        message = f"Unknown QGIS input(s): {', '.join(sorted(unknown))}."
        if strict:
            raise ValueError(message)
        warnings.warn(f"{message} Ignoring these inputs.", stacklevel=3)
    staging = workspace / "inputs"
    inputs: dict[str, Any] = {}
    for name, spec in parameters.items():
        if name not in values:
            if auto_outputs and spec.type in _DESTINATIONS:
                path = workspace / "outputs" / (uuid4().hex + _DESTINATIONS[spec.type])
                path.parent.mkdir(exist_ok=True)
                inputs[name] = str(path)
            continue
        value = values[name]
        if value is None:
            continue
        if spec.type == "enum":
            value = _enum(value, spec)
        elif spec.type == "matrix" and isinstance(value, (list, tuple)):
            if value and all(isinstance(row, (list, tuple)) for row in value):
                if len({len(row) for row in value}) != 1:
                    raise ValueError(f"Matrix input {name!r} must have equally sized rows.")
                value = [item for row in value for item in row]
        elif spec.type == "relief_colors":
            value = _relief_colors(value)
        inputs[name] = _encode_value(value, staging)
    payload: dict[str, Any] = {"inputs": inputs}
    if project_path is not None:
        payload["project_path"] = os.fsdecode(project_path)
    if ellipsoid is not None:
        payload["ellipsoid"] = ellipsoid
    return payload


def encode_payload(value: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(value), ensure_ascii=False, allow_nan=False).encode("utf-8")


def raw_payload(value: str | bytes | Mapping[str, Any]) -> tuple[bytes, dict[str, Any]]:
    data = value.encode("utf-8") if isinstance(value, str) else value
    if isinstance(data, Mapping):
        data = encode_payload(data)
    if not isinstance(data, bytes):
        raise TypeError("Raw QGIS input must be JSON text, bytes, or a mapping.")
    parsed = json.loads(data)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("inputs"), dict):
        raise ValueError("Raw QGIS JSON must contain an 'inputs' object.")
    return data, parsed
