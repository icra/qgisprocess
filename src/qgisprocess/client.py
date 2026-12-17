"""Client for the standalone QGIS Processing executor."""

from __future__ import annotations

from dataclasses import replace
import inspect
import keyword
import os
from pathlib import Path
import re
import shutil
import tempfile
from threading import RLock
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4
import warnings

from .arguments import build_payload, encode_payload, raw_payload
from .cache import Cache, default_cache_directory, fingerprint
from .catalog import (
    Algorithm, AlgorithmSpec, Plugin, Provider, parse_help, parse_plugins, parse_providers,
)
from .discovery import detect_executables, explicit_executable
from .errors import QgisError, QgisNotFoundError, QgisProtocolError
from .result import Result
from .transport import ProcessOutput, invoke


_QGIS_VERSION = re.compile(r"(?m)^\s*QGIS\s+((\d+)\.(\d+)\.\d+[^\r\n]*?)\s*(?:\r?$)")
_MIN_RELEASE = (3, 24)


class QgisProcess:
    """Discover, inspect and execute the algorithms of an installed QGIS."""

    def __init__(
        self,
        executable: str | os.PathLike[str] | None = None,
        *,
        profile_dir: str | os.PathLike[str] | None = None,
        env: Mapping[str, str] | None = None,
        cache_dir: str | os.PathLike[str] | None = None,
        cache: bool = True,
        timeout: float | None = 120,
    ) -> None:
        if timeout is not None and not 0 < timeout < float("inf"):
            raise ValueError("timeout must be a positive finite number or None.")
        self.timeout = timeout
        overrides = dict(env or {})
        self._env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", **overrides}
        if profile_dir is not None:
            self._env["QGIS_CUSTOM_CONFIG_PATH"] = str(Path(profile_dir).expanduser().absolute())
        self._requested = executable if executable is not None else self._env.get("QGISPROCESS_PATH")
        cache_path = Path(cache_dir).expanduser().absolute() if cache_dir is not None else default_cache_directory()
        self._cache = Cache(cache_path if cache else None)
        profile_variables = ("APPDATA", "HOME", "LOCALAPPDATA", "USERPROFILE", "XDG_DATA_HOME", "XDG_CONFIG_HOME")
        self._context = fingerprint({
            key: value for key, value in self._env.items()
            if key.startswith(("QGIS_", "QT_")) or key in profile_variables or key in overrides
        })
        self._path: Path | None = None
        self._version_report = ""
        self._release: tuple[int, int] = (0, 0)
        self._plugins: tuple[Plugin, ...] | None = None
        self._catalog: tuple[str, str, tuple[Provider, ...]] | None = None
        self._help: dict[tuple[Any, ...], AlgorithmSpec] = {}
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        self._active_runs = 0
        self._closed = False
        self._lock = RLock()

    @property
    def executable(self) -> Path:
        with self._lock:
            if self._closed:
                raise QgisError("This QGIS client is closed.")
            if self._path is None:
                self._discover()
            assert self._path is not None
            return self._path

    def _discover(self) -> None:
        candidates = (
            (explicit_executable(self._requested, self._env),)
            if self._requested is not None else detect_executables(self._env)
        )
        failures = []
        for path in candidates:
            try:
                report = invoke(path, ("--version",), env=self._env, timeout=self.timeout)
                version = _QGIS_VERSION.search(report.stdout)
                if version is None:
                    raise QgisProtocolError("The version response did not contain a QGIS release.")
                release = int(version[2]), int(version[3])
                if release < _MIN_RELEASE:
                    raise QgisProtocolError("QGIS 3.24 or later is required for JSON Processing input.")
            except (OSError, QgisError, ValueError) as error:
                failures.append(f"{path}: {error}")
                continue
            self._path = path
            self._version_report = report.stdout
            self._release = release
            return
        if failures:
            raise QgisNotFoundError("Unable to start a supported qgis_process launcher.\n" + "\n".join(failures))
        raise QgisNotFoundError("Install QGIS or set QGISPROCESS_PATH to its qgis_process launcher.")

    def version(self, *, full: bool = False) -> str:
        _ = self.executable
        if full:
            return self._version_report.strip()
        version = _QGIS_VERSION.search(self._version_report)
        assert version is not None
        return version[1].split(" '", 1)[0].split(" (", 1)[0]

    def available(self) -> bool:
        try:
            _ = self.executable
        except QgisNotFoundError:
            return False
        return True

    def call(self, *args: str, stdin: str | bytes | None = None, check: bool = True) -> ProcessOutput:
        """Call qgis_process directly and return its two output streams."""
        binary_input = stdin.encode("utf-8") if isinstance(stdin, str) else stdin
        executable = self.executable
        try:
            return invoke(executable, args, env=self._env, timeout=self.timeout, stdin=binary_input, check=check)
        except OSError as error:
            raise QgisError(f"Could not start {executable}: {error}") from error

    def plugins(self, *, state: str = "all", refresh: bool = False) -> tuple[Plugin, ...]:
        if state not in {"all", "enabled", "disabled"}:
            raise ValueError("state must be 'all', 'enabled', or 'disabled'.")
        _ = self.executable
        with self._lock:
            if self._plugins is None or refresh:
                args = ("--json", "--skip-loading-plugins", "plugins") if self._release >= (3, 36) else ("--json", "plugins")
                self._plugins = parse_plugins(self.call(*args).json())
            plugins = self._plugins
        if state == "all":
            return plugins
        return tuple(plugin for plugin in plugins if plugin.enabled == (state == "enabled"))

    def _scope(self) -> str:
        return fingerprint([
            str(self.executable), self._version_report, self._context,
            sorted((plugin.name, plugin.enabled) for plugin in self.plugins()),
        ])

    def _catalog_revision(self, scope: str) -> str:
        if self._catalog and self._catalog[0] == scope:
            return self._catalog[1]
        cached = self._cache.read("catalog", scope)
        revision = cached.get("revision") if cached is not None else None
        return revision if isinstance(revision, str) else "initial"

    def _providers(self, *, refresh: bool = False) -> tuple[Provider, ...]:
        with self._lock:
            if refresh:
                self.plugins(refresh=True)
            scope = self._scope()
            if not refresh and self._catalog and self._catalog[0] == scope:
                return self._catalog[2]
            cached = None if refresh else self._cache.read("catalog", scope)
            if cached is not None and isinstance(cached.get("revision"), str):
                try:
                    providers = parse_providers(cached["data"])
                except (KeyError, AttributeError, TypeError, QgisProtocolError):
                    pass
                else:
                    self._catalog = scope, cached["revision"], providers
                    return providers
            data = self.call("--json", "list").json()
            providers = parse_providers(data)
            revision = uuid4().hex if refresh else "initial"
            self._cache.write("catalog", scope, {"revision": revision, "data": data})
            if refresh:
                self._help.clear()
            self._catalog = scope, revision, providers
            return providers

    def configure(self, *, refresh: bool = False) -> QgisProcess:
        """Discover QGIS and populate the catalog and plugin state."""
        self._providers(refresh=refresh)
        return self

    def reset(self) -> None:
        """Forget in-memory discovery and metadata."""
        with self._lock:
            if self._active_runs:
                raise QgisError("Wait for active executions before resetting this client.")
            self._path = None
            self._plugins = None
            self._catalog = None
            self._help.clear()

    def providers(self, *, refresh: bool = False, include_deprecated: bool = True) -> tuple[Provider, ...]:
        providers = self._providers(refresh=refresh)
        if include_deprecated:
            return providers
        return tuple(replace(p, algorithms=tuple(a for a in p.algorithms if not a.deprecated)) for p in providers)

    def algorithms(self, *, refresh: bool = False, include_deprecated: bool = True) -> tuple[Algorithm, ...]:
        return tuple(
            algorithm
            for provider in self.providers(refresh=refresh, include_deprecated=include_deprecated)
            for algorithm in provider.algorithms
        )

    def search(
        self,
        algorithm: str | None = None,
        *,
        provider: str | None = None,
        group: str | None = None,
        include_deprecated: bool = False,
    ) -> tuple[Algorithm, ...]:
        """Filter catalog IDs and titles with case-insensitive regular expressions."""
        algorithm_pattern = re.compile(algorithm, re.IGNORECASE) if algorithm is not None else None
        provider_pattern = re.compile(provider, re.IGNORECASE) if provider is not None else None
        group_pattern = re.compile(group, re.IGNORECASE) if group is not None else None
        matched = []
        for entry in self.providers(include_deprecated=include_deprecated):
            if provider_pattern and not (provider_pattern.search(entry.id) or provider_pattern.search(entry.title)):
                continue
            for candidate in entry.algorithms:
                if algorithm_pattern and not (algorithm_pattern.search(candidate.id) or algorithm_pattern.search(candidate.title)):
                    continue
                if group_pattern and not group_pattern.search(candidate.group):
                    continue
                matched.append(candidate)
        return tuple(matched)

    def has_algorithm(self, algorithm: str) -> bool:
        return any(item.id == algorithm for item in self.algorithms())

    def has_provider(self, provider: str) -> bool:
        return any(item.id == provider for item in self.providers())

    def has_plugin(self, name: str) -> bool:
        return any(item.name == name for item in self.plugins())

    def _change_plugins(self, names: Iterable[str] | str, *, enable: bool) -> tuple[Plugin, ...]:
        requested = (names,) if isinstance(names, str) else tuple(dict.fromkeys(names))
        if not enable and "processing" in requested:
            raise ValueError("The QGIS Processing plugin is required by this client.")
        with self._lock:
            if self._active_runs:
                raise QgisError("Wait for active executions before changing plugins.")
            states = {plugin.name: plugin.enabled for plugin in self.plugins(refresh=True)}
            unknown = set(requested) - states.keys()
            if unknown:
                raise ValueError(f"Unknown QGIS plugin(s): {', '.join(sorted(unknown))}.")
            changes = [name for name in requested if states[name] != enable]
            if changes:
                try:
                    for name in changes:
                        self.call("plugins", "enable" if enable else "disable", name)
                finally:
                    self._plugins = None
                    self._catalog = None
                    self._help.clear()
                self.configure(refresh=True)
            return self.plugins()

    def enable_plugins(self, names: Iterable[str] | str) -> tuple[Plugin, ...]:
        """Enable installed plugins in the selected QGIS profile."""
        return self._change_plugins(names, enable=True)

    def disable_plugins(self, names: Iterable[str] | str) -> tuple[Plugin, ...]:
        """Disable installed plugins in the selected QGIS profile."""
        return self._change_plugins(names, enable=False)

    @staticmethod
    def _algorithm_ref(algorithm: str | os.PathLike[str]) -> str:
        if isinstance(algorithm, os.PathLike):
            return str(Path(algorithm).expanduser().absolute())
        if not algorithm or algorithm.startswith("-"):
            raise ValueError("Provide a QGIS algorithm ID or a model or script path.")
        is_identifier = re.fullmatch(r"[a-zA-Z0-9_]+:[^/\\]+", algorithm)
        if algorithm.lower().endswith((".model3", ".py")) and not is_identifier:
            return str(Path(algorithm).expanduser().absolute())
        return algorithm

    @staticmethod
    def _file_version(ref: str) -> tuple[int, int] | None:
        path = Path(ref)
        if path.is_absolute() and path.suffix.lower() in {".model3", ".py"}:
            stat = path.stat()
            return stat.st_mtime_ns, stat.st_size
        return None

    def help_text(self, algorithm: str | os.PathLike[str]) -> str:
        return self.call("help", self._algorithm_ref(algorithm)).stdout

    def describe(self, algorithm: str | os.PathLike[str], *, refresh: bool = False) -> AlgorithmSpec:
        """Return the input and output definitions published by QGIS."""
        ref = self._algorithm_ref(algorithm)
        with self._lock:
            scope = self._scope()
            key = scope, self._catalog_revision(scope), ref, self._file_version(ref)
            if not refresh:
                if key in self._help:
                    return self._help[key]
                cached = self._cache.read("help", key)
                if cached is not None:
                    try:
                        spec = parse_help(ref, cached)
                    except (AttributeError, TypeError, QgisProtocolError):
                        pass
                    else:
                        self._help[key] = spec
                        return spec
            data = self.call("--json", "help", ref).json()
            spec = parse_help(ref, data)
            self._cache.write("help", key, data)
            self._help[key] = spec
            return spec

    def run(
        self,
        algorithm: str | os.PathLike[str],
        *,
        inputs: Mapping[str, Any] | None = None,
        project_path: str | os.PathLike[str] | None = None,
        ellipsoid: str | None = None,
        raw_json: str | bytes | Mapping[str, Any] | None = None,
        strict: bool = True,
        auto_outputs: bool = True,
        **parameters: Any,
    ) -> Result:
        """Run an algorithm. Missing destinations get client-owned paths by default."""
        if raw_json is not None and (inputs is not None or parameters or project_path is not None or ellipsoid is not None):
            raise ValueError("raw_json cannot be combined with structured QGIS inputs or context.")
        values = dict(inputs or {})
        duplicate = values.keys() & parameters.keys()
        if duplicate:
            raise ValueError(f"Duplicate QGIS input(s): {', '.join(sorted(duplicate))}.")
        values.update(parameters)
        if raw_json is not None:
            payload_bytes, payload = raw_payload(raw_json)

        with self._lock:
            spec = self.describe(algorithm)
            details = spec.raw["algorithm_details"]
            if details.get("deprecated"):
                warnings.warn(f"QGIS algorithm {spec.id!r} is deprecated.", DeprecationWarning, stacklevel=2)
            if self._temp is None:
                self._temp = tempfile.TemporaryDirectory(prefix="qgisprocess-")
            owner = self._temp
            workspace = Path(tempfile.mkdtemp(prefix="run-", dir=owner.name))
            self._active_runs += 1

        succeeded = False
        try:
            if raw_json is None:
                payload = build_payload(
                    values, spec.parameters, workspace, strict=strict, auto_outputs=auto_outputs,
                    project_path=project_path, ellipsoid=ellipsoid,
                )
                payload_bytes = encode_payload(payload)
            process = self.call("--json", "run", spec.id, "-", stdin=payload_bytes)
            response = process.json()
            outputs = response.get("results")
            if not isinstance(outputs, dict):
                raise QgisProtocolError("The QGIS run response is missing its results object.")
            if (workspace / "inputs").exists():
                shutil.rmtree(workspace / "inputs")
            result = Result(spec.id, payload["inputs"], outputs, spec.outputs, response, process, workspace, owner)
            succeeded = True
            return result
        finally:
            if not succeeded:
                shutil.rmtree(workspace, ignore_errors=True)
            with self._lock:
                self._active_runs -= 1

    def function(self, algorithm: str | os.PathLike[str], **fixed: Any) -> Callable[..., Result]:
        """Build a keyword-argument wrapper for an algorithm's declared inputs."""
        spec = self.describe(algorithm)
        unknown = fixed.keys() - spec.parameters.keys()
        if unknown:
            raise ValueError(f"Unknown fixed QGIS input(s): {', '.join(sorted(unknown))}.")

        def execute(**parameters: Any) -> Result:
            duplicate = fixed.keys() & parameters.keys()
            if duplicate:
                raise ValueError(f"Cannot change fixed QGIS input(s): {', '.join(sorted(duplicate))}.")
            return self.run(spec.id, inputs={**fixed, **parameters})

        parameters = [
            inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=None)
            for name in spec.parameters
            if name not in fixed and name.isidentifier() and not keyword.iskeyword(name)
        ]
        if len(parameters) + len(fixed) != len(spec.parameters):
            wrapper_name = "qgis_inputs"
            while wrapper_name in spec.parameters:
                wrapper_name = "_" + wrapper_name
            parameters.append(inspect.Parameter(wrapper_name, inspect.Parameter.VAR_KEYWORD))
        setattr(execute, "__signature__", inspect.Signature(parameters))
        execute.__name__ = re.sub(r"\W+", "_", spec.id)
        execute.__doc__ = spec.description or spec.title
        return execute

    def run_from(
        self,
        previous: Result,
        algorithm: str | os.PathLike[str],
        *,
        input_name: str = "INPUT",
        output_name: str | None = None,
        clean: bool = False,
        inputs: Mapping[str, Any] | None = None,
        **options: Any,
    ) -> Result:
        """Use an output of a previous execution as one of this algorithm's inputs."""
        values = dict(inputs or {})
        if input_name in values or input_name in options:
            raise ValueError(f"Input {input_name!r} is supplied by the previous result.")
        values[input_name] = previous.output(output_name)
        result = self.run(algorithm, inputs=values, **options)
        if clean:
            previous.cleanup()
        return result

    def close(self) -> None:
        """Clean up temporary processing outputs and close the client."""
        with self._lock:
            if self._active_runs:
                raise QgisError("Wait for active executions before closing this client.")
            if self._temp is not None:
                self._temp.cleanup()
                self._temp = None
            self._closed = True

    def __enter__(self) -> QgisProcess:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
