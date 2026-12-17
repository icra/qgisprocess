"""Errors raised by the QGIS client."""


class QgisError(RuntimeError):
    """Base error for discovery, execution, or interpretation of QGIS output."""


class QgisNotFoundError(QgisError):
    """No usable qgis_process launcher could be found."""


class QgisProtocolError(QgisError):
    """The executable returned data that the client could not interpret."""


class QgisCommandError(QgisError):
    """A QGIS process exited unsuccessfully or exceeded its time limit."""

    def __init__(
        self,
        command: tuple[str, ...],
        returncode: int | None,
        stdout: str,
        stderr: str,
        *,
        timeout: float | None = None,
    ) -> None:
        self.command = command
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timeout = timeout
        message = (
            f"QGIS exceeded the {timeout:g}s time limit"
            if timeout is not None
            else f"QGIS exited with code {returncode}"
        )
        details = (stderr.strip() or stdout.strip())[-1200:]
        super().__init__(f"{message}. {details}" if details else message)
