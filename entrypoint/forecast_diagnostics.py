"""Run offline diagnostics for one explicitly selected final trading run.

Usage: python -m entrypoint.forecast_diagnostics [project_root] --trading-run-id ID
Configuration supplies dates and shuffle settings; the recorded parent supplies
model/data settings. Importing this module performs no application execution.
"""

import argparse
from collections.abc import Mapping
import logging
from pathlib import Path
from time import perf_counter

import pandas as pd

from src import model_development as modelling
from src.forecast_diagnostics import run_forecast_diagnostics
from src.utils.file_utils import load_config
from src.utils.logging import run_entrypoint_with_logging


_STANDARD_LOG_LEVELS = frozenset({"NOTSET", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _require_section(
    config: Mapping[str, object], name: str, config_path: Path, *, prefix: str = "",
) -> Mapping[str, object]:
    """Require a settings mapping and identify its full configuration key on failure."""
    section = config.get(name)
    if not isinstance(section, Mapping):
        key = f"{prefix}.{name}" if prefix else name
        raise ValueError(f"Configuration {config_path}: required section {key!r} must be a mapping.")
    return section


def _require_text(value: object, key: str, config_path: Path) -> str:
    """Require explicit nonblank path/level text without altering configured values."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Configuration {config_path}: {key} must be a nonblank string.")
    return value


def _require_exact_keys(
    settings: Mapping[str, object], keys: frozenset[str], section: str, config_path: Path,
) -> None:
    """Reject missing fields and unsupported overrides instead of silently ignoring them."""
    if any(not isinstance(key, str) for key in settings):
        raise ValueError(f"Configuration {config_path}: {section} keys must be strings.")
    missing, unknown = keys - settings.keys(), settings.keys() - keys
    if missing:
        raise ValueError(f"Configuration {config_path}: missing required {section} settings: {sorted(missing)}.")
    if unknown:
        raise ValueError(f"Configuration {config_path}: unknown {section} settings: {sorted(unknown)}.")


def _resolve_directory(value: str, project_root: Path) -> Path:
    """Interpret relative directories against the selected root, not the working directory."""
    directory = Path(value)
    return directory if directory.is_absolute() else (project_root / directory).resolve()


def _expand_origins(settings: Mapping[str, object]) -> tuple[pd.Timestamp, ...]:
    """Expand inclusive midnight bounds in fixed UTC+10; source checks parent/year membership."""
    first = modelling._market_midnight(settings["first"], "forecast_diagnostics.origins.first").tz_convert(modelling.NEM_TIME)
    last = modelling._market_midnight(settings["last"], "forecast_diagnostics.origins.last").tz_convert(modelling.NEM_TIME)
    if last < first:
        raise ValueError("forecast_diagnostics.origins.last must not precede first.")
    return tuple(pd.date_range(first, last, freq="D"))


def main(
    *, trading_run_id: str, project_root: Path | None = None,
) -> dict[str, object]:
    """Load one config, establish shared logging and return the exact source result.

    Shared logging validation precedes wrapper setup; stage checks happen inside
    its lifecycle. Source owns inherited metadata, semantic shuffle validation,
    diagnostic calculations and artifacts. Preserve escaping exceptions unchanged.

    Report complete main-call duration on success, failure or interruption,
    including config loading and logging finalization, excluding imports/CLI
    parsing and the timing print. Terminal reporting is best-effort and does not
    alter artifact schemas or append to the finalized execution log.
    """
    started = perf_counter()
    try:
        # 1. Choose exactly one config independently of where the command starts.
        root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
        config_path = root / "config.yml"
        config = load_config(config_path)

        # 2. Invalid shared logging must fail before opening an execution log.
        logging_settings = _require_section(config, "logging", config_path)
        log_directory = _require_text(logging_settings.get("directory"), "logging.directory", config_path)
        level = _require_text(logging_settings.get("level"), "logging.level", config_path).upper()
        if level not in _STANDARD_LOG_LEVELS:
            raise ValueError(f"Configuration {config_path}: unsupported logging.level {level!r}; use {sorted(_STANDARD_LOG_LEVELS)}.")

        def _main_logic(logger: logging.Logger) -> dict[str, object]:
            """Bind configured dates/settings inside the shared execution-log lifecycle."""
            # 3. Only diagnostic controls belong here. Model/data overrides would
            # contradict the recorded experiment that this workflow explains.
            settings = _require_section(config, "forecast_diagnostics", config_path)
            _require_exact_keys(settings, frozenset({"origins", "permutation"}), "forecast_diagnostics", config_path)
            origins = _require_section(settings, "origins", config_path, prefix="forecast_diagnostics")
            _require_exact_keys(origins, frozenset({"first", "last"}), "forecast_diagnostics.origins", config_path)
            permutation = _require_section(settings, "permutation", config_path, prefix="forecast_diagnostics")
            _require_exact_keys(permutation, frozenset({"n_repeats", "random_state"}), "forecast_diagnostics.permutation", config_path)
            runs_directory = _require_text(config.get("model_runs_directory"), "model_runs_directory", config_path)

            # 4. Expand the range once. Preserve raw shuffle values so source
            # validation can reject numeric strings/bools instead of coercing them.
            dates = _expand_origins(origins)
            logger.info(
                "Effective forecast diagnostics settings project_root=%s config=%s "
                "model_runs_directory=%s trading_run_id=%s first_origin=%s last_origin=%s "
                "n_repeats=%s shuffle_seed=%s logging.directory=%s logging.level=%s",
                root, "config.yml", runs_directory, trading_run_id, dates[0], dates[-1],
                permutation["n_repeats"], permutation["random_state"], log_directory, level,
            )
            return run_forecast_diagnostics(
                project_root=root, model_runs_directory=_resolve_directory(runs_directory, root),
                trading_run_id=trading_run_id, origins=dates,
                n_repeats=permutation["n_repeats"], random_state=permutation["random_state"],
            )

        # 5. The shared wrapper owns the fatal traceback and handler cleanup.
        # Unavailable diagnostic scores can still be a normal completed run.
        return run_entrypoint_with_logging(
            entrypoint_name="forecast_diagnostics", main_logic=_main_logic,
            log_dir=_resolve_directory(log_directory, root), level=level,
        )
    finally:
        # 6. Time through logging finalization, even when config/source work fails.
        # A closed terminal must not replace a result or the original exception.
        elapsed = perf_counter() - started
        try:
            print(f"forecast_diagnostics total elapsed: {elapsed:.2f} seconds")
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    # Parsing errors occur before config/logging I/O; no implicit latest run.
    parser = argparse.ArgumentParser(description="Diagnose recorded forecasts from a selected final trading run.")
    parser.add_argument("project_root", nargs="?", type=Path,
                        help="Project root containing config.yml; defaults to this module's repository root.")
    parser.add_argument("--trading-run-id", required=True,
                        help="Complete final run ID beneath model_runs_directory/final_2025.")
    args = parser.parse_args()
    main(trading_run_id=args.trading_run_id, project_root=args.project_root)
