"""Run configured tuning with ``python -m entrypoint.tune_forecast [project_root]``.

The optional root selects one config.yml and relative-path base. Importing this
module reads no configuration, configures no handlers and performs no modelling.
"""

import argparse
from collections.abc import Mapping
import logging
from pathlib import Path
from time import perf_counter
from typing import Any

from src.model_development import feature_config_from_mapping, run_tuning
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset(
    {"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)
_REQUIRED_TUNING_KEYS = frozenset({
    "validation_directory", "region", "fitting_start", "origins",
    "feature_config", "model_parameters", "candidates", "selection_metric",
})


def _require_section(
    config: Mapping[str, object], name: str, config_path: Path,
) -> Mapping[str, Any]:
    """Require a settings mapping without coercing its values or adding defaults."""
    section = config.get(name)
    if not isinstance(section, Mapping):
        raise ValueError(
            f"Configuration {config_path}: required section {name!r} must be a mapping."
        )
    return section


def _require_nonblank_string(value: object, key: str, config_path: Path) -> str:
    """Check directory/level structure while retaining configured path spelling."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"Configuration {config_path}: {key} must be provided as a nonblank string."
        )
    return value


def _require_tuning_keys(settings: Mapping[str, object], config_path: Path) -> None:
    """Reject missing settings and misspelled stage keys before source execution."""
    if any(not isinstance(key, str) for key in settings):
        raise ValueError(f"Configuration {config_path}: forecast_tuning keys must be strings.")
    missing = _REQUIRED_TUNING_KEYS - settings.keys()
    unknown = settings.keys() - (_REQUIRED_TUNING_KEYS | {"label"})
    if missing:
        raise ValueError(
            f"Configuration {config_path}: missing required forecast_tuning settings: "
            f"{sorted(missing)}."
        )
    if unknown:
        raise ValueError(
            f"Configuration {config_path}: unknown forecast_tuning settings: {sorted(unknown)}."
        )


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Resolve relative paths against the selected root, independently of CWD."""
    directory = Path(value)
    return directory if directory.is_absolute() else (project_root / directory).resolve()


def main(*, project_root: Path | None = None) -> dict[str, object]:
    """Load one config, run tuning under logging and return its result unchanged.

    File/YAML errors and invalid shared logging settings precede log setup.
    Pipeline structure checks, feature adaptation and source validation happen
    inside the wrapper. Source owns origin expansion, parameter rules and all
    modelling artifacts; this entrypoint does not repeat those domain checks.
    Exceptions/finalization follow the shared wrapper without retries or a
    second fatal traceback. Calling main performs real tuning.

    Print total main() elapsed seconds on success, failure or interruption,
    including configuration and logging finalization. Exclude imports, CLI
    parsing and the timing print itself. Terminal reporting is best-effort;
    artifact schemas, return values and escaping exceptions are unchanged.
    """
    # 0. Time the complete main() call, including config loading and the
    # logging wrapper's finalization. Imports and CLI parsing happen upstream.
    started = perf_counter()
    try:
        # 1. Select exactly one configuration and path base. The default is tied to
        # this module; an explicit relative override is resolved against caller CWD.
        root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
        config_path = root / "config.yml"
        config = load_config(config_path)

        # 2. Reject shared logging errors before the wrapper creates log artifacts.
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
            """Adapt pipeline configuration within the execution logging lifecycle."""
            # 3. Treat stage preparation errors as execution failures. Only this
            # stage's keys are constrained; other pipeline sections remain unrelated.
            settings = _require_section(config, "forecast_tuning", config_path)
            _require_tuning_keys(settings, config_path)
            runs_directory = _require_nonblank_string(
                config.get("model_runs_directory"), "model_runs_directory", config_path
            )
            validation_directory = _require_nonblank_string(
                settings["validation_directory"], "forecast_tuning.validation_directory", config_path
            )

            # 4. The source adapter owns feature defaults, selection names and YAML
            # list-to-tuple conversion. Keep origins unchanged, including [] for the
            # source's default schedule; do not invent missing pipeline settings.
            feature_config = feature_config_from_mapping(settings["feature_config"])
            label = settings.get("label")
            logger.info(
                "Effective tuning settings project_root=%s config=%s "
                "model_runs_directory=%s validation_directory=%s region=%s label=%s "
                "fitting_start=%s origins=%s feature_config=%s model_parameters=%s "
                "candidates=%s selection_metric=%s logging.directory=%s logging.level=%s",
                root, "config.yml", runs_directory, validation_directory, settings["region"], label,
                settings["fitting_start"], settings["origins"], feature_config,
                settings["model_parameters"], settings["candidates"], settings["selection_metric"],
                logging_directory, logging_level,
            )
            return run_tuning(
                project_root=root,
                validation_directory=_resolve_directory(validation_directory, root),
                model_runs_directory=_resolve_directory(runs_directory, root),
                region=settings["region"], fitting_start=settings["fitting_start"],
                origins=settings["origins"], feature_config=feature_config,
                model_parameters=settings["model_parameters"], candidates=settings["candidates"],
                selection_metric=settings["selection_metric"], label=label,
            )

        # 5. The wrapper owns handler restoration, execution outcome and traceback
        # reporting. Return only after it completes its normal finalization.
        return run_entrypoint_with_logging(
            entrypoint_name="tune_forecast", main_logic=_main_logic,
            log_dir=_resolve_directory(logging_directory, root), level=logging_level,
        )
    finally:
        # 6. Report to the terminal after wrapper cleanup, even on failure or
        # interruption. This does not append to a finalized log or run metadata.
        elapsed = perf_counter() - started
        try:
            print(f"tune_forecast total elapsed: {elapsed:.2f} seconds")
        except (OSError, ValueError):
            # A closed/unavailable terminal must not replace the source result
            # or the exception already escaping from configuration/execution.
            pass


if __name__ == "__main__":
    # Parse only the optional project root; pipeline settings remain in YAML.
    parser = argparse.ArgumentParser(
        description="Tune forecasts using config.yml from the selected project root."
    )
    parser.add_argument(
        "project_root", nargs="?", type=Path,
        help="Project root containing config.yml; defaults to this module's repository root.",
    )
    args = parser.parse_args()
    main(project_root=args.project_root)
