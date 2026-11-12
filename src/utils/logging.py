"""Run a callable with an isolated console/file logging lifecycle.

The wrapper temporarily owns root handlers so source-module loggers participate
through normal propagation. Previous handlers and the root level are restored
afterward; only this execution's handlers are closed. Intended for sequential,
non-nested executions, not concurrent wrappers in the same process. Importing
this module performs no logging setup or filesystem operations.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from pathlib import Path
import time
from typing import Literal, TypeVar
from uuid import uuid4


T = TypeVar("T")
_LEVELS = {
    "NOTSET": logging.NOTSET,
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


@dataclass
class _LoggingSession:
    """Keep execution-owned resources and the caller's root configuration."""

    root: logging.Logger
    log_path: Path
    previous_handlers: tuple[logging.Handler, ...]
    previous_level: int
    handlers: list[logging.Handler] = field(default_factory=list)


def _validate_options(entrypoint_name: str, level: str) -> int:
    """Validate filename/level options before creating artifacts; return a level.

    Raise TypeError for non-string arguments or ValueError for invalid names or
    levels. Accept the standard level names case-insensitively. Reject filename
    separators and Windows-invalid characters for consistent local filenames.
    """
    if not isinstance(entrypoint_name, str):
        raise TypeError("entrypoint_name must be a string.")
    if (
        not entrypoint_name.strip()
        or entrypoint_name in {".", ".."}
        or entrypoint_name.endswith((" ", "."))
        or any(character in entrypoint_name for character in '\\/:*?"<>|')
        or any(ord(character) < 32 for character in entrypoint_name)
    ):
        raise ValueError("entrypoint_name must be a nonempty filename component.")
    if not isinstance(level, str):
        raise TypeError("level must be a standard logging level name.")
    try:
        return _LEVELS[level.upper()]
    except KeyError:
        raise ValueError(f"Unknown logging level {level!r}; use {list(_LEVELS)}.") from None


def _close_and_restore(session: _LoggingSession) -> None:
    """Attempt every owned flush/close and always restore caller root logging.

    Never close pre-existing handlers. Propagate the first ordinary cleanup
    failure, attaching any others as notes. This helper does not rename logs.
    """
    errors: list[Exception] = []
    try:
        for handler in session.handlers:
            # Flush and close independently so one failure cannot skip the rest.
            for operation in (handler.flush, handler.close):
                try:
                    operation()
                except Exception as error:
                    errors.append(error)
    finally:
        # Detach execution handlers without globally shutting down logging.
        for handler in tuple(session.root.handlers):
            session.root.removeHandler(handler)
        for handler in session.previous_handlers:
            session.root.addHandler(handler)
        session.root.setLevel(session.previous_level)

    if errors:
        primary = errors[0]
        for secondary in errors[1:]:
            primary.add_note(
                f"Additional logging cleanup failure: "
                f"{type(secondary).__name__}: {secondary}"
            )
        raise primary


def _setup_logging(
    entrypoint_name: str, log_dir: str | Path, level: int
) -> _LoggingSession:
    """Create execution handlers and temporarily replace root configuration.

    Use an exclusive UTF-8 running log with a UTC timestamp and UUID. Propagate
    setup failures after cleaning up any owned handlers and restoring the caller.
    A setup failure can leave an unfinished log file for inspection.
    """
    directory = Path(log_dir)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    log_path = directory / (
        f"{entrypoint_name}_{timestamp}_{uuid4().hex}.running.log"
    )
    root = logging.getLogger()
    session = _LoggingSession(
        root=root,
        log_path=log_path,
        previous_handlers=tuple(root.handlers),
        previous_level=root.level,
    )

    try:
        # 1. Create owned resources before replacing any existing handlers.
        directory.mkdir(parents=True, exist_ok=True)
        session.handlers.append(
            logging.FileHandler(log_path, mode="x", encoding="utf-8")
        )
        session.handlers.append(logging.StreamHandler())
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%SZ",
        )
        formatter.converter = time.gmtime
        for handler in session.handlers:
            handler.setFormatter(formatter)

        # 2. Suspend caller handlers without closing them; source loggers inherit
        # this temporary root configuration through their usual propagation.
        for handler in session.previous_handlers:
            root.removeHandler(handler)
        for handler in session.handlers:
            root.addHandler(handler)
        root.setLevel(level)
    except BaseException as error:
        try:
            _close_and_restore(session)
        except Exception as cleanup_error:
            error.add_note(
                f"Logging setup cleanup failed: "
                f"{type(cleanup_error).__name__}: {cleanup_error}"
            )
        raise
    return session


def _finalize_log_file(
    session: _LoggingSession, status: Literal["success", "error"]
) -> Path:
    """Close/restore logging, then rename the running log to its final outcome.

    Propagate close or rename failures; a failed finalization can leave the
    running log. Closing before renaming also releases Windows file handles.
    """
    _close_and_restore(session)
    final_name = session.log_path.name.removesuffix(".running.log")
    final_path = session.log_path.with_name(f"{final_name}.{status}.log")
    session.log_path.rename(final_path)
    return final_path


def run_entrypoint_with_logging(
    entrypoint_name: str,
    main_logic: Callable[[logging.Logger], T],
    log_dir: str | Path = "logs",
    *,
    level: str = "INFO",
) -> T:
    """Execute a callable with console/file logging and return its result.

    Args:
        entrypoint_name: Filename-safe execution label, independent of a pipeline.
        main_logic: Callable receiving the temporarily configured root logger.
        log_dir: Destination directory, used as supplied without resolving a
            project root. Relative paths remain relative in messages.
        level: Case-insensitive standard level name, defaulting to INFO.

    Normal completion finalizes a success log, regardless of returned summaries
    or handled/logged errors. An escaping Exception is logged once at CRITICAL
    with its traceback (visible at every supported level), finalizes an error
    log, and propagates unchanged. If finalization also fails, attach its details
    to the original exception instead of replacing it. A finalization failure
    after normal completion propagates on its own.

    KeyboardInterrupt/SystemExit propagate after cleanup and leave a running log.
    Setup errors propagate before invoking the callable. Previous root handlers
    and level are restored, including after failures; pre-existing handlers are
    never closed. Logically concurrent/nested wrappers are not supported.
    """
    # 1. Validate before creating directories or opening an execution log.
    numeric_level = _validate_options(entrypoint_name, level)
    if not callable(main_logic):
        raise TypeError("main_logic must be callable.")
    session = _setup_logging(entrypoint_name, log_dir, numeric_level)

    try:
        # 2. Run source logic with no interpretation of its return value or logs.
        session.root.info(
            "Starting entrypoint execution entrypoint=%s log_path=%s",
            entrypoint_name,
            session.log_path,
        )
        result = main_logic(session.root)
        session.root.info(
            "Finalizing entrypoint execution entrypoint=%s status=success",
            entrypoint_name,
        )
    except Exception as error:
        # 3. Preserve the source exception even if traceback logging/finalization
        # fails. Do not duplicate fatal traceback logging in lower-level code.
        try:
            session.root.critical(
                "Fatal error during entrypoint execution entrypoint=%s",
                entrypoint_name,
                exc_info=True,
            )
        except Exception as logging_error:
            error.add_note(
                f"Fatal traceback logging failed: "
                f"{type(logging_error).__name__}: {logging_error}"
            )
        try:
            _finalize_log_file(session, "error")
        except Exception as finalization_error:
            error.add_note(
                f"Log finalization failed for {session.log_path}: "
                f"{type(finalization_error).__name__}: {finalization_error}"
            )
        raise
    except BaseException as interruption:
        # 4. Interruptions are not ordinary execution outcomes. Release handlers
        # and restore the caller, leaving the unfinished filename unchanged.
        try:
            _close_and_restore(session)
        except Exception as cleanup_error:
            interruption.add_note(
                f"Logging cleanup failed: "
                f"{type(cleanup_error).__name__}: {cleanup_error}"
            )
        raise
    else:
        # 5. A finalization failure after normal completion must remain visible
        # to the caller; only return the source result after successful rename.
        _finalize_log_file(session, "success")
        return result
