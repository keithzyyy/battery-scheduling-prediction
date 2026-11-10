"""Load generic YAML settings and publish complete files.

Raw payloads are create-only; JSON artifacts may replace an existing version.
Each operation publishes one file, not a transaction spanning multiple files.
Parent directories must already exist. Configure logging in the application.
"""

import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import yaml


logger = logging.getLogger(__name__)


def load_config(path: str | Path) -> dict[str, object]:
    """Read UTF-8 YAML and require a nonempty mapping with string root keys.

    Preserve parsed values without defaults, domain validation, or embedded-path
    resolution. Relative file paths are interpreted as supplied, against the
    caller's working directory. Selecting a project root is the entrypoint's
    responsibility. No files are written and logging is not configured here.

    Raise ValueError for an empty or invalid root structure. Propagate OSError,
    UnicodeError, and yaml.YAMLError with the supplied path in an exception note.
    """
    config_path = Path(path)

    # 1. Load one safe YAML document; retain the original exception and context.
    try:
        text = config_path.read_text(encoding="utf-8")
        config = yaml.safe_load(text)
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        error.add_note(f"While loading configuration from {config_path}.")
        raise

    # 2. Check only the shared structure. Pipelines validate their own settings.
    if not isinstance(config, dict) or not config:
        raise ValueError(
            f"Configuration {config_path} must contain a nonempty top-level mapping."
        )
    if any(not isinstance(key, str) for key in config):
        raise ValueError(
            f"Configuration {config_path} must have string top-level keys."
        )
    return config


def _publish_bytes(path: Path, payload: bytes, *, replace: bool) -> None:
    """Stage bytes beside their destination, close, publish, and clean up.

    Propagate write/publication errors. Cleanup is best effort: a cleanup error
    is logged without hiding the original failure or reversing publication.
    Ordinary failures while emitting that diagnostic are suppressed as well.
    Create-only publication requires filesystem support for hard links. This
    protects file visibility, not a full power-loss recovery guarantee.
    """
    path = Path(path)
    temporary_path: Path | None = None
    try:
        # 1. Stage on the same filesystem; never write into the final path.
        with NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())

        # 2. Close before publication, including on Windows. A new hard link
        # exposes the complete raw file and fails if its destination exists.
        if replace:
            os.replace(temporary_path, path)
        else:
            os.link(temporary_path, path)
    finally:
        # 3. Remove the staging name after success or failure. After replace it
        # is already gone; after link the published name retains the file.
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                try:
                    logger.warning(
                        "Could not remove temporary artifact path=%s",
                        temporary_path,
                        exc_info=True,
                    )
                except Exception:
                    # The cleanup diagnostic is best effort too. A broken
                    # handler must not replace the write's result/exception.
                    pass


def write_bytes_atomic(path: Path, payload: bytes) -> None:
    """Publish unchanged bytes at a new path without overwriting raw data.

    ``path.parent`` must exist. Stage and flush the bytes before publishing via
    a hard link, then remove the temporary name. Raise TypeError for a non-bytes
    payload, FileExistsError for an existing destination, or OSError for other
    filesystem failures, including unsupported hard links. An existing raw
    payload is never replaced. No CSV parsing or text conversion is performed.
    """
    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes; encode or serialize it before writing.")
    _publish_bytes(path, payload, replace=False)


def write_json_atomic(path: Path, data: dict[str, object]) -> None:
    """Publish UTF-8 JSON, replacing an existing artifact only after staging.

    ``path.parent`` must exist. Serialize before touching the filesystem so
    invalid data cannot change an existing manifest. Unsupported values raise
    TypeError; non-finite floats and circular references raise ValueError.
    Filesystem errors propagate, preserving the old destination if publication
    fails. Concurrent writers use last-publication-wins semantics; no lock or
    multi-file transaction is provided.
    """
    # Validate JSON compatibility first; do not stringify unsupported objects.
    serialized = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    payload = (serialized + "\n").encode("utf-8")
    _publish_bytes(path, payload, replace=True)

