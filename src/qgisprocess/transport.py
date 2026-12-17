"""Run qgis_process and preserve its two output streams."""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path
import signal
import subprocess
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .errors import QgisCommandError, QgisProtocolError


def decode_output(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


@dataclass(frozen=True)
class ProcessOutput:
    """Captured I/O and status from an invocation of QGIS."""

    command: tuple[str, ...]
    returncode: int
    stdout_bytes: bytes
    stderr_bytes: bytes

    @property
    def stdout(self) -> str:
        return decode_output(self.stdout_bytes)

    @property
    def stderr(self) -> str:
        return decode_output(self.stderr_bytes)

    def json(self) -> dict[str, Any]:
        try:
            data = json.loads(self.stdout_bytes)
        except (ValueError, UnicodeError) as error:
            message = self.stderr.strip() or self.stdout.strip() or "empty stdout"
            raise QgisProtocolError(f"Expected JSON from QGIS: {message[-1200:]}") from error
        if not isinstance(data, dict):
            raise QgisProtocolError("Expected a JSON object from QGIS.")
        return data


def _windows_batch_command(command: tuple[str, ...]) -> str:
    if any(any(char in arg for char in '%!"\r\n\0') for arg in command):
        raise ValueError(
            "Windows batch arguments cannot contain %, !, quotes, or line breaks. "
            "Pass processing parameters in JSON or select a configured qgis_process.exe."
        )
    interpreter = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
    prefix = subprocess.list2cmdline([interpreter, "/d", "/v:off", "/s", "/c"])
    quoted = " ".join(f'"{arg}"' for arg in command)
    return f'{prefix} "{quoted}"'


def _terminate_tree(process: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            subprocess.run(
                [taskkill, "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def invoke(
    executable: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str],
    timeout: float | None,
    stdin: bytes | None = None,
    check: bool = True,
) -> ProcessOutput:
    command = (os.fspath(executable), *args)
    launch: str | tuple[str, ...] = command
    if os.name == "nt" and executable.suffix.lower() in {".bat", ".cmd"}:
        launch = _windows_batch_command(command)
    with subprocess.Popen(
        launch,
        env=dict(env),
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ) as process:
        try:
            stdout, stderr = process.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            _terminate_tree(process)
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired as tail:
                stdout, stderr = tail.output or b"", tail.stderr or b""
            raise QgisCommandError(
                command,
                process.poll(),
                decode_output(stdout),
                decode_output(stderr),
                timeout=timeout,
            ) from error
        except BaseException:
            _terminate_tree(process)
            raise
    result = ProcessOutput(command, process.returncode, stdout, stderr)
    if check and result.returncode:
        raise QgisCommandError(command, result.returncode, result.stdout, result.stderr)
    return result
