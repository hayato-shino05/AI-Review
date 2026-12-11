import os

os.environ["AUTO_CAST_FOR_DYNACONF"] = "false"
import logging
import shutil
import sys
import threading
import time
from enum import StrEnum
from string import Formatter

from loguru import logger


class LoggingFormat(StrEnum):
    CONSOLE = "CONSOLE"
    JSON = "JSON"


def json_format(record: dict) -> str:
    return record["message"]


def analytics_filter(record: dict) -> bool:
    return record.get("extra", {}).get("analytics", False)


def inv_analytics_filter(record: dict) -> bool:
    return not record.get("extra", {}).get("analytics", False)


_BOTOCORE_CREDENTIAL_REFRESH_WARNING = "Refreshing temporary credentials failed during %s refresh period."


def _redact_botocore_credential_process_error(record: logging.LogRecord) -> bool:
    """Omit credential_process stderr from Botocore refresh warnings."""
    if record.name != "botocore.credentials" or record.msg != _BOTOCORE_CREDENTIAL_REFRESH_WARNING:
        return True

    if record.exc_info:
        from botocore.exceptions import CredentialRetrievalError

        error = record.exc_info[1]
        if isinstance(error, CredentialRetrievalError) and error.kwargs.get("provider") == "custom-process":
            record.exc_info = None
            record.exc_text = None
    return True


def _install_botocore_credential_filter():
    """Install the credential-process redaction filter once per process."""
    logging.getLogger("botocore.credentials").addFilter(_redact_botocore_credential_process_error)


_install_botocore_credential_filter()


# ---------------------------------------------------------------------------
# pr-agent.log size guard
#
# The service log is captured from the process's stdout/stderr by the
# launcher (systemd unit / deploy wrapper), not by a logging sink this module
# owns, so loguru cannot rotate it. A daemon thread instead performs
# copytruncate-style rotation: the active file keeps its path (the dashboard
# tail-reads and ``scripts/log_panel.py`` keep working) while rotated copies
# are kept as ``pr-agent.log.1`` .. ``.N``. This assumes the launcher appends
# (``>>`` / ``StandardOutput=append:``), the standard deployment mode; a
# non-append writer would leave a sparse hole, which tail-readers still read
# correctly.
# ---------------------------------------------------------------------------

_LOG_ROTATION_MAX_BYTES = int(os.environ.get("AI_REVIEW_LOG_MAX_BYTES", str(50 * 1024 * 1024)))
_LOG_ROTATION_BACKUPS = int(os.environ.get("AI_REVIEW_LOG_BACKUPS", "3"))
_LOG_ROTATION_INTERVAL_S = float(os.environ.get("AI_REVIEW_LOG_ROTATION_INTERVAL", "60"))
_log_rotation_started = False
_log_rotation_lock = threading.Lock()


def log_file_candidates() -> list[str]:
    """Paths the guard watches, mirroring the dashboard's resolution order."""
    env_path = os.environ.get("AI_REVIEW_LOG_PATH", "").strip()
    candidates = [env_path] if env_path else []
    candidates += [
        "/opt/AI-Review/pr-agent.log",
        "/opt/devbox/opt/AI-Review/pr-agent.log",
        os.path.abspath("pr-agent.log"),
    ]
    seen = set()
    return [p for p in candidates if p and not (p in seen or seen.add(p))]


def rotate_log_file(path, max_bytes: int = _LOG_ROTATION_MAX_BYTES,
                    backup_count: int = _LOG_ROTATION_BACKUPS) -> bool:
    """Rotate ``path`` when it exceeds ``max_bytes``; True when rotation ran.

    ``path.1`` holds the newest rotated copy, ``path.N`` the oldest. The
    active file is truncated in place so writers holding an append-mode
    descriptor keep logging to the same path.
    """
    if max_bytes <= 0 or backup_count < 1:
        return False
    try:
        if os.path.getsize(path) <= max_bytes:
            return False
    except OSError:
        return False
    try:
        # Shift backups up: .(N-1) -> .N ... .1 -> .2 (os.replace overwrites).
        for i in range(backup_count, 1, -1):
            src = f"{path}.{i - 1}"
            if os.path.exists(src):
                os.replace(src, f"{path}.{i}")
        shutil.copyfile(path, f"{path}.1")
        # copytruncate: writers append at the new EOF; a few lines emitted
        # between the copy and the truncate are dropped, same as logrotate.
        with open(path, "r+b") as fh:
            fh.truncate(0)
    except OSError as e:
        # Rotation is best-effort; a failed pass retries on the next tick.
        logging.getLogger(__name__).warning("Log rotation failed for %s: %s", path, e)
        return False
    return True


def rotate_logs_once(max_bytes: int | None = None,
                     backup_count: int | None = None,
                     paths: list[str] | None = None) -> int:
    """One rotation pass over the candidate log files; returns rotations done."""
    rotated = 0
    for candidate in (paths if paths is not None else log_file_candidates()):
        try:
            if rotate_log_file(
                candidate,
                max_bytes=_LOG_ROTATION_MAX_BYTES if max_bytes is None else max_bytes,
                backup_count=_LOG_ROTATION_BACKUPS if backup_count is None else backup_count,
            ):
                rotated += 1
        except Exception:
            pass  # one bad path must not stop the others
    return rotated


def _log_rotation_loop() -> None:
    while True:
        time.sleep(_LOG_ROTATION_INTERVAL_S)
        try:
            rotate_logs_once()
        except Exception:
            pass  # the guard must never take the service down


def _ensure_log_rotation_guard() -> None:
    global _log_rotation_started
    if os.environ.get("AI_REVIEW_LOG_ROTATION", "1") == "0":
        return
    with _log_rotation_lock:
        if _log_rotation_started:
            return
        _log_rotation_started = True
    thread = threading.Thread(
        target=_log_rotation_loop, name="pr-agent-log-rotation", daemon=True
    )
    thread.start()


def setup_logger(level: str = "INFO", fmt: LoggingFormat = LoggingFormat.CONSOLE):
    _install_botocore_credential_filter()
    level: int = logging.getLevelName(level.upper())
    if type(level) is not int:
        level = logging.INFO

    if fmt == LoggingFormat.JSON and os.getenv("LOG_SANE", "0").lower() == "0":  # better debugging github_app
        logger.remove(None)
        logger.add(
            sys.stdout,
            filter=inv_analytics_filter,
            level=level,
            format="{message}",
            colorize=False,
            serialize=True,
            diagnose=False,
            backtrace=False,
        )
    elif fmt == LoggingFormat.CONSOLE: # does not print the 'extra' fields
        logger.remove(None)
        logger.add(
            sys.stdout,
            level=level,
            colorize=True,
            filter=inv_analytics_filter,
            diagnose=False,
            backtrace=False,
        )

    # Imported lazily so `from pr_agent.log import get_logger` does not pull
    # in config_loader while this package is still initializing. config_loader
    # loads settings via custom_merge_loader, which itself imports get_logger.
    from pr_agent.config_loader import get_settings

    log_folder = get_settings().get("CONFIG.ANALYTICS_FOLDER", "")
    log_file = ""
    if log_folder:
        pid = os.getpid()
        log_file = os.path.join(log_folder, f"pr-agent.{pid}.log")
        logger.add(
            log_file,
            filter=analytics_filter,
            level=level,
            format="{message}",
            colorize=False,
            serialize=True,
            diagnose=False,
            backtrace=False,
        )

    # Dashboard/SSE log tail reads a single stable file, so when
    # AI_REVIEW_LOG_PATH is set the JSON sink writes there too (rotation is
    # already guarded by _ensure_log_rotation_guard over the same path).
    env_log_path = os.environ.get("AI_REVIEW_LOG_PATH", "").strip()
    if env_log_path and env_log_path != log_file:
        logger.add(
            env_log_path,
            level=level,
            format="{message}",
            colorize=False,
            serialize=True,
            diagnose=False,
            backtrace=False,
            enqueue=True,
        )

    _ensure_log_rotation_guard()
    return logger


def _is_template_for(message, payload: dict) -> bool:
    """Whether the message reads as a loguru template these keywords are meant to fill.

    An already-interpolated message carries braces from data, whose field names do not match
    the payload; a real template names every field it uses.
    """
    try:
        fields = [name for _, name, _, _ in Formatter().parse(str(message)) if name]
    except ValueError:
        return False  # unbalanced braces: never a template
    if not fields:
        return False
    return all(name.split(".")[0].split("[")[0] in payload for name in fields)


class StructuredLogger:
    """loguru proxy that attaches a keyword payload without re-formatting the message.

    loguru formats the message with `str.format(*args, **kwargs)` as soon as a keyword
    argument is passed. The codebase passes `artifact=` (and friends) to carry structured
    data, so a message that already interpolated an exception - every PyGithub error renders
    the provider's JSON - used to raise `KeyError` from inside the `except` block reporting
    it. Binding the payload instead puts it in `record["extra"]`, which is where the JSON
    sink already reads it from, and leaves the message untouched.

    Explicit templating keeps working: positional arguments are passed straight through, and
    a message whose fields are all named in the payload is still formatted.
    """

    def __init__(self, wrapped):
        self._logger = wrapped

    def __getattr__(self, name):
        return getattr(self._logger, name)

    def _emit(self, method: str, message, args: tuple, payload: dict):
        target = self._logger.opt(depth=2)  # report the caller, not this proxy
        if payload and not args and not _is_template_for(message, payload):
            return getattr(target.bind(**payload), method)(message)
        return getattr(target, method)(message, *args, **payload)

    def trace(self, message, *args, **kwargs):
        return self._emit("trace", message, args, kwargs)

    def debug(self, message, *args, **kwargs):
        return self._emit("debug", message, args, kwargs)

    def info(self, message, *args, **kwargs):
        return self._emit("info", message, args, kwargs)

    def success(self, message, *args, **kwargs):
        return self._emit("success", message, args, kwargs)

    def warning(self, message, *args, **kwargs):
        return self._emit("warning", message, args, kwargs)

    def error(self, message, *args, **kwargs):
        return self._emit("error", message, args, kwargs)

    def critical(self, message, *args, **kwargs):
        return self._emit("critical", message, args, kwargs)

    def exception(self, message, *args, **kwargs):
        return self._emit("exception", message, args, kwargs)

    def log(self, level, message, *args, **kwargs):
        target = self._logger.opt(depth=2)
        if kwargs and not args and not _is_template_for(message, kwargs):
            return target.bind(**kwargs).log(level, message)
        return target.log(level, message, *args, **kwargs)


_structured_logger = StructuredLogger(logger)


def get_logger(*args, **kwargs):
    return _structured_logger
