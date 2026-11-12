"""Run configured validation with ``python -m entrypoint.validation [project_root]``.

The optional root selects exactly its config.yml and relative-path base. Settings
remain in YAML. Importing this module performs no config reads, logging setup or
validation; only main() or guarded module invocation executes the pipeline.
"""

import argparse
from collections.abc import Mapping
import logging
from pathlib import Path
from typing import Any

from src.validation import MonthValidationReport, validate_months
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset(
    {"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)


def _require_section(
    config: Mapping[str, object], name: str, config_path: Path
) -> Mapping[str, Any]:
    """Require a settings mapping with contextual ValueError diagnostics."""
    section = config.get(name)
    if not isinstance(section, Mapping):
        raise ValueError(
            f"Configuration {config_path}: required section {name!r} must be a mapping."
        )
    return section


def _require_nonblank_string(value: object, key: str, config_path: Path) -> str:
    """Check directory/level structure without altering configured contents."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Configuration {config_path}: {key} must be provided as a nonblank string."
        )
    return value


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Resolve configured relative paths against the root; keep absolute values."""
    directory = Path(value)
    return directory if directory.is_absolute() else (project_root / directory).resolve()


def main(*, project_root: Path | None = None) -> list[MonthValidationReport]:
    """Load one config, run validation under logging, and return the same results.

    Default to the repository root relative to this module. An explicit root is
    resolved and selects exactly root/config.yml, without search or fallback.
    Config-read/shared-logging errors precede log setup. Validation-setting
    preparation and source failures occur inside the wrapper. Do not reinterpret
    skipped/unavailable summaries or duplicate the wrapper's fatal traceback.

    Calling main performs validation with real filesystem operations. Importing
    the module does not execute it or parse the process command line.
    """
    # 1. Select one config/path base independently of CWD for the default root.
    root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
    config_path = root / "config.yml"
    config = load_config(config_path)

    # 2. Reject invalid shared logging settings before log artifacts are created.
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

    def _main_logic(logger: logging.Logger) -> list[MonthValidationReport]:
        """Prepare validation arguments inside the generic logging lifecycle."""
        # 3. Check config structure here; source owns month/region domain rules.
        validation_settings = _require_section(config, "validation", config_path)
        for key in ("months", "region", "raw_data_directory", "output_directory"):
            if key not in validation_settings:
                raise ValueError(
                    f"Configuration {config_path}: missing required setting validation.{key}."
                )
        months = validation_settings["months"]
        region = validation_settings["region"]
        raw_directory = _require_nonblank_string(
            validation_settings["raw_data_directory"], "validation.raw_data_directory", config_path
        )
        output_directory = _require_nonblank_string(
            validation_settings["output_directory"], "validation.output_directory", config_path
        )

        # 4. Log effective settings once, keeping configured relative paths readable.
        logger.info(
            "Effective validation settings project_root=%s config=%s months=%s region=%s "
            "raw_data_directory=%s output_directory=%s logging.directory=%s logging.level=%s",
            root, "config.yml", months, region, raw_directory, output_directory,
            logging_directory, logging_level,
        )
        return validate_months(
            months=months,
            region=region,
            raw_data_directory=_resolve_directory(raw_directory, root),
            output_directory=_resolve_directory(output_directory, root),
        )

    # 5. Preserve result/exception identity; the wrapper owns execution outcomes.
    return run_entrypoint_with_logging(
        entrypoint_name="validation", main_logic=_main_logic,
        log_dir=log_directory, level=logging_level,
    )


if __name__ == "__main__":
    # Parse only the root override, never per-setting pipeline overrides.
    parser = argparse.ArgumentParser(
        description="Run validation using config.yml from the selected project root."
    )
    parser.add_argument(
        "project_root", nargs="?", type=Path,
        help=(
            "Project root containing config.yml; relative paths use the current "
            "working directory. Defaults to the repository root of this module."
        ),
    )
    args = parser.parse_args()
    main(project_root=args.project_root)
