"""Run configured evaluation with an explicitly selected tuning run ID.

Usage: ``python -m entrypoint.evaluate_forecast [project_root] --tuning-run-id ID``.
Importing this module reads no configuration, configures no handlers and performs
no modelling. The selected tuning result supplies features and model settings.
"""

import argparse
from collections.abc import Mapping
import logging
from pathlib import Path
from time import perf_counter
from typing import Any

from src.model_development import run_evaluation
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset(
    {"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)


def _require_section(
    config: Mapping[str, object], name: str, config_path: Path, *, prefix: str = "",
) -> Mapping[str, Any]:
    """Require a settings mapping and include its full configuration key in errors."""
    section = config.get(name)
    if not isinstance(section, Mapping):
        key = f"{prefix}.{name}" if prefix else name
        raise ValueError(
            f"Configuration {config_path}: required section {key!r} must be a mapping."
        )
    return section


def _require_nonblank_string(value: object, key: str, config_path: Path) -> str:
    """Check directory/level structure without changing configured contents."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Configuration {config_path}: {key} must be provided as a nonblank string."
        )
    return value


def _require_exact_keys(
    settings: Mapping[str, object], keys: frozenset[str], section: str, config_path: Path,
) -> None:
    """Reject missing or unknown evaluation settings, including prohibited overrides."""
    if any(not isinstance(key, str) for key in settings):
        raise ValueError(f"Configuration {config_path}: {section} keys must be strings.")
    missing, unknown = keys - settings.keys(), settings.keys() - keys
    if missing:
        raise ValueError(
            f"Configuration {config_path}: missing required {section} settings: {sorted(missing)}."
        )
    if unknown:
        raise ValueError(
            f"Configuration {config_path}: unknown {section} settings: {sorted(unknown)}."
        )


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Resolve relative paths against the selected root, leaving absolute ones intact."""
    directory = Path(value)
    return directory if directory.is_absolute() else (project_root / directory).resolve()


def main(
    *, tuning_run_id: str, project_root: Path | None = None,
) -> dict[str, object]:
    """Load one config and evaluate its explicitly selected tuning result.

    Read/config/shared-logging failures precede logging setup. Pipeline checks
    and source execution happen inside the wrapper. Source validates the ID,
    origin range and inherited metadata, and owns all evaluation artifacts.
    Return the exact source result, including normal no_eligible_days outcomes;
    preserve exceptions and the wrapper's independent finalization semantics.
    Calling main performs real evaluation, never implicit latest-run selection.

    Print total main() elapsed seconds on success, failure or interruption,
    including configuration and logging finalization. Exclude imports, CLI
    parsing and the timing print itself. Terminal reporting is best-effort;
    artifact schemas, return values and escaping exceptions are unchanged.
    """
    # 0. Time the complete main() call, including config loading and the
    # logging wrapper's finalization. Imports and CLI parsing happen upstream.
    started = perf_counter()
    try:
        # 1. Select one root/config without depending on CWD for the default case.
        root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
        config_path = root / "config.yml"
        config = load_config(config_path)

        # 2. Shared logging validation must happen before creating any log artifact.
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

        def _main_logic(logger: logging.Logger) -> dict[str, object]:
            """Prepare evaluation arguments inside the shared logging lifecycle."""
            # 3. Evaluation config supplies only its source root and origin bounds.
            # Feature/model overrides would contradict the selected tuning result.
            settings = _require_section(config, "forecast_evaluation", config_path)
            _require_exact_keys(
                settings, frozenset({"validation_directory", "origins"}),
                "forecast_evaluation", config_path,
            )
            origins = _require_section(settings, "origins", config_path, prefix="forecast_evaluation")
            _require_exact_keys(
                origins, frozenset({"first", "last"}), "forecast_evaluation.origins", config_path
            )
            runs_directory = _require_nonblank_string(
                config.get("model_runs_directory"), "model_runs_directory", config_path
            )
            validation_directory = _require_nonblank_string(
                settings["validation_directory"], "forecast_evaluation.validation_directory", config_path
            )

            # 4. Log effective inputs once, retaining configured relative path text.
            # The source resolves the ID and expands dates, without CLI overrides.
            logger.info(
                "Effective evaluation settings project_root=%s config=%s "
                "model_runs_directory=%s validation_directory=%s tuning_run_id=%s "
                "first_origin=%s last_origin=%s logging.directory=%s logging.level=%s",
                root, "config.yml", runs_directory, validation_directory, tuning_run_id,
                origins["first"], origins["last"], logging_directory, logging_level,
            )
            return run_evaluation(
                project_root=root,
                validation_directory=_resolve_directory(validation_directory, root),
                model_runs_directory=_resolve_directory(runs_directory, root),
                tuning_run_id=tuning_run_id, first_origin=origins["first"], last_origin=origins["last"],
            )

        # 5. A returned comparison status is not an execution failure. Only escaping
        # exceptions affect the wrapper's outcome; do not duplicate its traceback.
        return run_entrypoint_with_logging(
            entrypoint_name="evaluate_forecast", main_logic=_main_logic,
            log_dir=_resolve_directory(logging_directory, root), level=logging_level,
        )
    finally:
        # 6. Report to the terminal after wrapper cleanup, even on failure or
        # interruption. This does not append to a finalized log or run metadata.
        elapsed = perf_counter() - started
        try:
            print(f"evaluate_forecast total elapsed: {elapsed:.2f} seconds")
        except (OSError, ValueError):
            # A closed/unavailable terminal must not replace the source result
            # or the exception already escaping from configuration/execution.
            pass


if __name__ == "__main__":
    # The explicit ID is the sole pipeline-setting CLI exception. Missing IDs
    # and unknown switches fail at argument parsing, before config/logging I/O.
    parser = argparse.ArgumentParser(
        description="Evaluate a selected tuning run using the chosen project's config.yml."
    )
    parser.add_argument(
        "project_root", nargs="?", type=Path,
        help="Project root containing config.yml; defaults to this module's repository root.",
    )
    parser.add_argument(
        "--tuning-run-id", required=True,
        help="Complete tuning run ID beneath the configured model_runs_directory/tuning directory.",
    )
    args = parser.parse_args()
    main(tuning_run_id=args.tuning_run_id, project_root=args.project_root)
