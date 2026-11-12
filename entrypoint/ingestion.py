"""Run configured ingestion with ``python -m entrypoint.ingestion``.

An optional positional project-root argument selects an alternative config and
path base; omitting it uses the repository root relative to this module. The
same override is available through main(). Importing this module does not read
configuration, establish logging, or execute ingestion.
"""

import argparse
from collections.abc import Mapping
import logging
from pathlib import Path
from typing import Any

from src.ingestion import RunManifest, ingest
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset(
    {"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)


def _require_section(
    config: Mapping[str, object], name: str, config_path: Path
) -> Mapping[str, Any]:
    """Require a settings mapping, raising ValueError with section/file context.

    Leave values unvalidated so source functions retain their domain rules.
    """
    section = config.get(name)
    if not isinstance(section, Mapping):
        raise ValueError(
            f"Configuration {config_path}: required section {name!r} must be a mapping."
        )
    return section


def _require_nonblank_string(value: object, key: str, config_path: Path) -> str:
    """Require a nonblank string without changing its contents or path meaning."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Configuration {config_path}: {key} must be provided as a nonblank string."
        )
    return value


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Resolve a relative directory against the selected root; keep absolute paths."""
    directory = Path(value)
    if directory.is_absolute():
        return directory
    return (project_root / directory).resolve()


def main(*, project_root: Path | None = None) -> RunManifest:
    """Read configured settings, execute ingestion under logging, and return its result.

    With no override, locate the repository root relative to this module. An
    explicit root is resolved and selects exactly its config.yml and relative
    path base. No config search, fallback, CLI parsing, or automatic retries occur.

    File/YAML errors and invalid shared logging settings propagate before logging
    setup. Ingestion-setting preparation and source validation occur inside the
    wrapped callable; its failures use the generic logging lifecycle. Return
    source manifests unchanged, including partial and failed summaries. Calling
    this function performs real ingestion; importing it has no execution effects.
    """
    # 1. Select one config and path base, independent of the caller's working
    # directory when using the default repository root. Never search/fall back.
    if project_root is None:
        root = Path(__file__).resolve().parents[1]
    else:
        root = Path(project_root).resolve()
    config_path = root / "config.yml"
    config = load_config(config_path)

    # 2. Check required shared settings before the wrapper can create log files.
    logging_settings = _require_section(config, "logging", config_path)
    logging_directory = _require_nonblank_string(
        logging_settings.get("directory"), "logging.directory", config_path
    )
    logging_level = _require_nonblank_string(
        logging_settings.get("level"), "logging.level", config_path
    ).upper()
    if logging_level not in _STANDARD_LOG_LEVELS:
        raise ValueError(
            f"Configuration {config_path}: unsupported logging.level {logging_level!r}; "
            f"use {sorted(_STANDARD_LOG_LEVELS)}."
        )
    log_directory = _resolve_directory(logging_directory, root)

    def _main_logic(logger: logging.Logger) -> RunManifest:
        """Prepare pipeline arguments inside the logging lifecycle and invoke source."""
        # 3. Missing pipeline settings belong to the wrapped execution so their
        # errors are logged. Do not repeat ingestion's month/region validation.
        ingestion_settings = _require_section(config, "ingestion", config_path)
        for key in ("months", "region", "raw_data_directory"):
            if key not in ingestion_settings:
                raise ValueError(
                    f"Configuration {config_path}: missing required setting ingestion.{key}."
                )
        months = ingestion_settings["months"]
        region = ingestion_settings["region"]
        raw_directory = _require_nonblank_string(
            ingestion_settings["raw_data_directory"],
            "ingestion.raw_data_directory",
            config_path,
        )
        raw_data_directory = _resolve_directory(raw_directory, root)

        # 4. Record effective inputs once. Relative paths are displayed as
        # configured against this root; source receives resolved directories.
        logger.info(
            "Effective ingestion settings project_root=%s config=%s months=%s region=%s "
            "raw_data_directory=%s logging.directory=%s logging.level=%s",
            root,
            "config.yml",
            months,
            region,
            raw_directory,
            logging_directory,
            logging_level,
        )
        return ingest(
            months=months,
            region=region,
            raw_data_directory=raw_data_directory,
        )

    # 5. The generic wrapper owns logging/finalization and fatal traceback
    # reporting. Preserve its result/exception without interpreting run status.
    return run_entrypoint_with_logging(
        entrypoint_name="ingestion",
        main_logic=_main_logic,
        log_dir=log_directory,
        level=logging_level,
    )


if __name__ == "__main__":
    # 1. Parse only the optional root selector; execution settings remain in YAML.
    parser = argparse.ArgumentParser(
        description="Run ingestion using config.yml from the selected project root."
    )
    parser.add_argument(
        "project_root",
        nargs="?",
        type=Path,
        help=(
            "Project root containing config.yml; relative paths use the current "
            "working directory. Defaults to the repository root of this module."
        ),
    )
    args = parser.parse_args()

    # 2. Let main resolve the root and apply the normal config/logging lifecycle.
    main(project_root=args.project_root)
