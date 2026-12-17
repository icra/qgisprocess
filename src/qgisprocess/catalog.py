"""Metadata published by the installed QGIS Processing registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import QgisProtocolError


@dataclass(frozen=True)
class Algorithm:
    id: str
    title: str
    provider_id: str
    group: str = ""
    description: str = ""
    deprecated: bool = False
    tags: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Provider:
    id: str
    title: str
    algorithms: tuple[Algorithm, ...]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def algorithm_count(self) -> int:
        return len(self.algorithms)


@dataclass(frozen=True)
class Plugin:
    name: str
    enabled: bool
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ParameterSpec:
    name: str
    type: str
    description: str
    default: Any
    optional: bool
    options: tuple[str, ...] = ()
    acceptable_values: tuple[str, ...] = ()
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class OutputSpec:
    name: str
    type: str
    description: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class AlgorithmSpec:
    id: str
    title: str
    description: str
    parameters: Mapping[str, ParameterSpec]
    outputs: Mapping[str, OutputSpec]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


def _object(value: Any, label: str, *, optional: bool = False) -> dict[str, Any]:
    if optional and value is None:
        return {}
    if not isinstance(value, dict):
        raise QgisProtocolError(f"Expected a JSON object for {label}.")
    return value


def parse_providers(data: dict[str, Any]) -> tuple[Provider, ...]:
    providers = []
    for provider_id, value in _object(data.get("providers"), "providers").items():
        provider = _object(value, provider_id)
        algorithms = []
        for algorithm_id, value in _object(provider.get("algorithms"), provider_id, optional=True).items():
            algorithm = _object(value, algorithm_id)
            algorithms.append(
                Algorithm(
                    id=algorithm_id,
                    title=algorithm.get("name") or algorithm_id,
                    provider_id=provider_id,
                    group=algorithm.get("group") or "",
                    description=algorithm.get("short_description") or "",
                    deprecated=bool(algorithm.get("deprecated")),
                    tags=tuple(algorithm.get("tags") or ()),
                    raw=algorithm,
                )
            )
        raw = {key: value for key, value in provider.items() if key != "algorithms"}
        providers.append(Provider(provider_id, provider.get("name") or provider_id, tuple(algorithms), raw))
    return tuple(providers)


def parse_plugins(data: dict[str, Any]) -> tuple[Plugin, ...]:
    plugins = _object(data.get("plugins"), "plugins")
    result = []
    for name, value in plugins.items():
        details = {"loaded": value} if isinstance(value, bool) else _object(value, name)
        enabled = details.get("loaded", details.get("enabled"))
        if not isinstance(enabled, bool):
            raise QgisProtocolError(f"Expected a boolean state for QGIS plugin {name!r}.")
        result.append(Plugin(name, enabled, details))
    return tuple(result)


def _type_id(value: Any) -> str:
    return str(value.get("id", "")) if isinstance(value, dict) else str(value or "")


def parse_help(algorithm: str, data: dict[str, Any]) -> AlgorithmSpec:
    details = _object(data.get("algorithm_details"), "algorithm_details")
    parameters = {}
    for name, item in _object(data.get("parameters"), "parameters", optional=True).items():
        value = _object(item, name)
        raw_definition = _object(value.get("raw_definition"), name, optional=True)
        value_type = value.get("type")
        acceptable = value_type.get("acceptable_values") if isinstance(value_type, dict) else None
        options = raw_definition.get("options")
        if options is None and isinstance(value.get("available_options"), list):
            options = value["available_options"]
        parameters[name] = ParameterSpec(
            name, _type_id(value_type), value.get("description") or "",
            value.get("default_value"), bool(value.get("optional")),
            tuple(options or ()), tuple(acceptable or ()), value,
        )
    outputs = {}
    for name, item in _object(data.get("outputs"), "outputs", optional=True).items():
        value = _object(item, name)
        outputs[name] = OutputSpec(name, _type_id(value.get("type")), value.get("description") or "", value)
    return AlgorithmSpec(
        algorithm, details.get("name") or algorithm,
        details.get("short_description") or details.get("description") or "", parameters, outputs, data,
    )
