"""Run a configured, artifact-saving trading backtest for a selected evaluation.

Usage: python -m entrypoint.trading [project_root] --evaluation-id ID
Imports perform no configuration reads, logging setup or pipeline execution.
The selected evaluation supplies model settings; YAML supplies the trading policy.
"""

import argparse
from collections.abc import Mapping
from dataclasses import fields
import logging
from pathlib import Path
from typing import Any

from src.trading import BatteryConfig, TradingPolicy, resolve_backtest_origins, run_final_backtest
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset({"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _require_section(
    settings: Mapping[str, object], name: str, config_path: Path, *, prefix: str = "",
) -> Mapping[str, Any]:
    """Require a mapping, identifying its complete configuration key on failure."""
    value = settings.get(name)
    if not isinstance(value, Mapping):
        key = f"{prefix}.{name}" if prefix else name
        raise ValueError(f"Configuration {config_path}: {key} must be a mapping.")
    return value


def _require_exact_keys(
    settings: Mapping[str, object], expected: frozenset[str], section: str, config_path: Path,
) -> None:
    """Reject missing/unknown stage keys without restricting unrelated pipelines."""
    if any(not isinstance(key, str) for key in settings):
        raise ValueError(f"Configuration {config_path}: {section} keys must be strings.")
    missing, unknown = expected - settings.keys(), settings.keys() - expected
    if missing:
        raise ValueError(f"Configuration {config_path}: missing {section} settings: {sorted(missing)}.")
    if unknown:
        raise ValueError(f"Configuration {config_path}: unknown {section} settings: {sorted(unknown)}.")


def _require_text(value: object, key: str, config_path: Path) -> str:
    """Require explicit nonblank directory/level text without silently defaulting."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Configuration {config_path}: {key} must be a nonblank string.")
    return value


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Bind relative configured directories to the selected project's root."""
    path = Path(value)
    return path if path.is_absolute() else (project_root / path).resolve()


def main(*, evaluation_id: str, project_root: Path | None = None) -> dict[str, object]:
    """Load one configuration, run under shared logging and return the source result.

    Configuration-read and shared-logging errors precede handler setup. Stage
    preparation and source failures occur inside the logging wrapper. The source
    validates domain settings, owns saved artifacts and reports workflow elapsed
    time; do not add another timer or duplicate the wrapper's fatal traceback.
    Normal zero-comparison coverage is a successful execution. Escaping errors
    and log finalization follow the shared wrapper's established semantics.
    """
    # 1. Read exactly the chosen root's configuration, without a CWD fallback.
    root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
    config_path = root / "config.yml"
    config = load_config(config_path)

    # 2. Reject invalid shared logging settings before creating a log artifact.
    logging_settings = _require_section(config, "logging", config_path)
    log_directory = _require_text(logging_settings.get("directory"), "logging.directory", config_path)
    level = _require_text(logging_settings.get("level"), "logging.level", config_path).upper()
    if level not in _STANDARD_LOG_LEVELS:
        raise ValueError(f"Configuration {config_path}: unsupported logging.level {level!r}; use {sorted(_STANDARD_LOG_LEVELS)}.")

    def _main_logic(logger: logging.Logger) -> dict[str, object]:
        """Adapt YAML to source arguments within the shared execution-log lifecycle."""
        # 3. Require the complete trading binding, including explicit policy values.
        settings = _require_section(config, "trading_backtest", config_path)
        _require_exact_keys(settings, frozenset({"validation_directory", "origins", "battery", "policy"}),
                            "trading_backtest", config_path)
        origins = _require_section(settings, "origins", config_path, prefix="trading_backtest")
        _require_exact_keys(origins, frozenset({"first", "last"}), "trading_backtest.origins", config_path)
        battery_values = _require_section(settings, "battery", config_path, prefix="trading_backtest")
        _require_exact_keys(battery_values, frozenset(field.name for field in fields(BatteryConfig)),
                            "trading_backtest.battery", config_path)
        policy_values = dict(_require_section(settings, "policy", config_path, prefix="trading_backtest"))
        _require_exact_keys(policy_values, frozenset(field.name for field in fields(TradingPolicy)),
                            "trading_backtest.policy", config_path)
        run_directory = _require_text(config.get("model_runs_directory"), "model_runs_directory", config_path)
        validation_directory = _require_text(settings["validation_directory"],
                                             "trading_backtest.validation_directory", config_path)

        # 4. Only adapt representation here. Source helpers own midnight/year and
        # physical checks; preserve numeric values instead of coercing strings/bools.
        if not isinstance(policy_values["charge_durations"], list):
            raise ValueError(f"Configuration {config_path}: trading_backtest.policy.charge_durations must be a list.")
        policy_values["charge_durations"] = tuple(policy_values["charge_durations"])
        dates = resolve_backtest_origins(origins["first"], origins["last"])
        battery = BatteryConfig(**battery_values)
        policy = TradingPolicy(**policy_values)

        # 5. Log the binding once. The workflow logs resolved battery/source/model
        # details. Artifact saving is mandatory for this execution entrypoint.
        logger.info(
            "Effective trading settings project_root=%s config=%s model_runs_directory=%s "
            "validation_directory=%s evaluation_id=%s first_origin=%s last_origin=%s "
            "save_artifacts=True logging.directory=%s logging.level=%s",
            root, "config.yml", run_directory, validation_directory, evaluation_id,
            dates[0], dates[-1], log_directory, level,
        )
        return run_final_backtest(
            project_root=root, evaluation_id=evaluation_id, origins=dates,
            validation_directory=_resolve_directory(validation_directory, root),
            model_runs_directory=_resolve_directory(run_directory, root),
            battery=battery, policy=policy, save_artifacts=True, verbose=True,
        )

    # 6. Shared logging owns console/file handlers, restoration and the single
    # fatal traceback. Preserve the source result and its escaping exceptions.
    return run_entrypoint_with_logging(
        entrypoint_name="trading", main_logic=_main_logic,
        log_dir=_resolve_directory(log_directory, root), level=level,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the configured trading backtest for a selected evaluation.")
    parser.add_argument("project_root", nargs="?", type=Path,
                        help="Project root containing config.yml; defaults to this module's repository root.")
    parser.add_argument("--evaluation-id", required=True,
                        help="Complete 2024 evaluation ID beneath model_runs_directory/evaluation_2024.")
    args = parser.parse_args()
    main(evaluation_id=args.evaluation_id, project_root=args.project_root)
