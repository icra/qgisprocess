"""Discovery of standalone QGIS and OSGeo4W launchers."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import sys
from typing import Mapping


_RELEASE = re.compile(r"\d+(?:\.\d+){1,2}")
_WINDOWS_LAUNCHERS = (
    "qgis_process-qgis.bat",
    "qgis_process-qgis-ltr.bat",
    "qgis_process-qgis-dev.bat",
)


def _release_from_path(path: Path) -> tuple[int, ...]:
    for parent in path.parents:
        if parent.name.lower().startswith("qgis"):
            match = _RELEASE.search(parent.name)
            if match:
                return tuple(map(int, match.group().split(".")))
    return ()


def _glob(parent: Path, pattern: str) -> list[Path]:
    try:
        return list(parent.glob(pattern))
    except OSError:
        return []


def detect_executables(env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Return launcher candidates in preference order without starting QGIS."""
    env = os.environ if env is None else env
    found = shutil.which("qgis_process", path=env.get("PATH", ""))
    candidates = [Path(found)] if found else []
    if os.name == "nt":
        program_dirs = {
            env.get("ProgramFiles", r"C:\Program Files"),
            env.get("ProgramW6432", r"C:\Program Files"),
            env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        }
        roots = [root for directory in sorted(program_dirs) for root in _glob(Path(directory), "QGIS*")]
        drive = env.get("SystemDrive", "C:") + "\\"
        roots.extend(Path(drive) / name for name in ("OSGeo4W", "OSGeo4W64"))
        if env.get("OSGEO4W_ROOT"):
            roots.append(Path(env["OSGEO4W_ROOT"]))
        for launcher in _WINDOWS_LAUNCHERS:
            found = shutil.which(launcher, path=env.get("PATH", ""))
            if found:
                candidates.append(Path(found))
        windows = [root / "bin" / launcher for root in roots for launcher in _WINDOWS_LAUNCHERS]
        candidates.extend(sorted(windows, key=_release_from_path, reverse=True))
    elif sys.platform == "darwin":
        apps = _glob(Path("/Applications"), "QGIS*.app") + _glob(Path.home() / "Applications", "QGIS*.app")
        macos = [app / "Contents" / "MacOS" / "bin" / "qgis_process" for app in apps]
        candidates.extend(sorted(macos, key=_release_from_path, reverse=True))

    # Keep launcher symlinks intact since some wrappers use their own location.
    return tuple(dict.fromkeys(path.absolute() for path in candidates if path.is_file()))


def explicit_executable(value: str | os.PathLike[str], env: Mapping[str, str]) -> Path:
    path = Path(value).expanduser()
    if path.is_file():
        return path.absolute()
    if not path.is_absolute() and path.parent == Path("."):
        found = shutil.which(str(path), path=env.get("PATH", ""))
        if found:
            return Path(found).absolute()
    return path.absolute()
