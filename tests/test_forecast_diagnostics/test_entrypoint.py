"""D16: thin configuration/CLI binding without running diagnostic models."""

from copy import deepcopy
import importlib.util
import logging
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest
import yaml

import entrypoint.forecast_diagnostics as entrypoint
import src.forecast_diagnostics as source
import src.utils.file_utils as file_utils
import src.utils.logging as logging_utils


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    """Exercise real argument preparation while replacing config/logging/execution boundaries."""
    config = {
        "model_runs_directory": "runs", "logging": {"directory": "logs", "level": "info"},
        "forecast_diagnostics": {
            "origins": {"first": "2025-06-01 00:00+10:00", "last": "2025-06-03 00:00+10:00"},
            "permutation": {"n_repeats": 10, "random_state": 42},
        },
    }
    logger = Mock()
    loader = Mock(return_value=config)
    execution = Mock(return_value={"marker": object()})
    wrapper = Mock(side_effect=lambda **kwargs: kwargs["main_logic"](logger))
    monkeypatch.setattr(entrypoint, "load_config", loader)
    monkeypatch.setattr(entrypoint, "run_forecast_diagnostics", execution)
    monkeypatch.setattr(entrypoint, "run_entrypoint_with_logging", wrapper)
    return SimpleNamespace(root=tmp_path, config=config, logger=logger, loader=loader,
                           execution=execution, wrapper=wrapper)


@pytest.mark.parametrize("root_kind", ["default", "relative", "absolute"])
def test_exact_root_date_range_and_source_binding(prepared, monkeypatch, root_kind):
    """One selected config supplies an inclusive UTC+10 tuple and unchanged source result."""
    # Arrange
    monkeypatch.chdir(prepared.root)
    root = None if root_kind == "default" else Path("alternate") if root_kind == "relative" else prepared.root / "absolute"
    expected = Path(entrypoint.__file__).resolve().parents[1] if root is None else root.resolve()
    if root_kind == "absolute":
        prepared.config["model_runs_directory"] = str(prepared.root / "external_runs")
        prepared.config["logging"]["directory"] = str(prepared.root / "external_logs")
    before = deepcopy(prepared.config)

    # Act
    result = entrypoint.main(trading_run_id="a" * 32, project_root=root)

    # Assert
    assert result is prepared.execution.return_value
    prepared.loader.assert_called_once_with(expected / "config.yml")
    args = prepared.execution.call_args.kwargs
    assert args == {
        "project_root": expected,
        "model_runs_directory": prepared.root / "external_runs" if root_kind == "absolute" else expected / "runs",
        "trading_run_id": "a" * 32,
        "origins": tuple(pd.date_range("2025-06-01 00:00+10:00", periods=3, freq="D")),
        "n_repeats": 10, "random_state": 42,
    }
    assert all(date.utcoffset() == pd.Timedelta(hours=10) for date in args["origins"])
    assert prepared.wrapper.call_args.kwargs["entrypoint_name"] == "forecast_diagnostics"
    assert prepared.wrapper.call_args.kwargs["log_dir"] == (prepared.root / "external_logs" if root_kind == "absolute" else expected / "logs")
    assert prepared.wrapper.call_args.kwargs["level"] == "INFO"
    prepared.logger.info.assert_called_once()
    assert prepared.config == before


@pytest.mark.parametrize("values", [("10", "42"), (True, False)])
def test_one_day_range_preserves_raw_permutation_values(prepared, values):
    """Do not coerce YAML strings or booleans; source validation receives the original values."""
    # Arrange
    stage = prepared.config["forecast_diagnostics"]
    stage["origins"]["last"] = stage["origins"]["first"]
    stage["permutation"] = {"n_repeats": values[0], "random_state": values[1]}

    # Act: the execution boundary is mocked; this does not declare these settings valid.
    entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    # Assert
    args = prepared.execution.call_args.kwargs
    assert args["origins"] == (pd.Timestamp("2025-06-01 00:00+10:00"),)
    assert args["n_repeats"] is values[0] and args["random_state"] is values[1]


@pytest.mark.parametrize("problem", ["missing_logging", "invalid_level", "blank_directory"])
def test_shared_logging_errors_precede_wrapper_setup(prepared, problem):
    """Invalid shared logging prevents opening logs or invoking diagnostic execution."""
    # Arrange
    if problem == "missing_logging":
        del prepared.config["logging"]
    elif problem == "invalid_level":
        prepared.config["logging"]["level"] = "invalid"
    else:
        prepared.config["logging"]["directory"] = " "

    # Act
    with pytest.raises(ValueError, match="logging"):
        entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    # Assert
    prepared.wrapper.assert_not_called()
    prepared.execution.assert_not_called()


@pytest.mark.parametrize("problem", [
    "missing_stage", "unknown_stage_key", "bad_origins_mapping", "missing_origin_key",
    "bad_permutation_mapping", "missing_permutation_key", "unknown_permutation_key", "blank_run_directory",
])
def test_stage_configuration_errors_are_inside_logging_lifecycle(prepared, problem):
    """Missing diagnostic settings and unsupported overrides fail before source execution."""
    # Arrange
    stage = prepared.config["forecast_diagnostics"]
    if problem == "missing_stage":
        del prepared.config["forecast_diagnostics"]
    elif problem == "unknown_stage_key":
        stage["parameters"] = {"max_iter": 100}
    elif problem == "bad_origins_mapping":
        stage["origins"] = []
    elif problem == "missing_origin_key":
        del stage["origins"]["last"]
    elif problem == "bad_permutation_mapping":
        stage["permutation"] = None
    elif problem == "missing_permutation_key":
        del stage["permutation"]["random_state"]
    elif problem == "unknown_permutation_key":
        stage["permutation"]["parallel_jobs"] = 2
    else:
        prepared.config["model_runs_directory"] = " "

    # Act
    with pytest.raises(ValueError):
        entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    # Assert
    prepared.wrapper.assert_called_once()
    prepared.execution.assert_not_called()


@pytest.mark.parametrize("first,last", [
    ("2025-06-03 00:00+10:00", "2025-06-01 00:00+10:00"),
    ("2025-06-01", "2025-06-03 00:00+10:00"),
    ("2025-06-01 00:05+10:00", "2025-06-03 00:00+10:00"),
    ("2025-06-01 00:00+10:00", "2025-06-03 00:00+11:00"),
])
def test_invalid_boundaries_cannot_reach_source(prepared, first, last):
    """Date expansion rejects reversed, naive, non-midnight and wrong-offset bounds."""
    prepared.config["forecast_diagnostics"]["origins"] = {"first": first, "last": last}

    with pytest.raises(ValueError):
        entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    prepared.execution.assert_not_called()


@pytest.mark.parametrize("boundary", ["loader", "execution", "wrapper", "interrupt"])
def test_exception_identity_and_elapsed_report_are_preserved(prepared, capsys, boundary):
    """Configuration/source/wrapper failures and interruption escape without replacement or retry."""
    # Arrange
    error = KeyboardInterrupt() if boundary == "interrupt" else RuntimeError("injected boundary failure")
    target = prepared.execution if boundary == "interrupt" else getattr(prepared, boundary)
    target.side_effect = error

    # Act
    with pytest.raises(type(error)) as caught:
        entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    # Assert
    assert caught.value is error
    assert capsys.readouterr().out.count("forecast_diagnostics total elapsed:") == 1
    if boundary == "loader":
        prepared.wrapper.assert_not_called()


def test_timing_includes_wrapper_finalization(prepared, monkeypatch, capsys):
    """Read the final clock after wrapper cleanup and print one total main-call duration."""
    # Arrange
    events = []

    def wrapper(**kwargs):
        """Represent finalization independently of source execution."""
        result = kwargs["main_logic"](prepared.logger)
        events.append("finalized")
        return result

    def clock():
        """The ending clock must observe completed cleanup."""
        if clock.calls:
            assert events == ["finalized"]
        clock.calls += 1
        return 10. if clock.calls == 1 else 12.

    clock.calls = 0
    monkeypatch.setattr(entrypoint, "perf_counter", clock)
    prepared.wrapper.side_effect = wrapper

    # Act
    entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)

    # Assert
    assert capsys.readouterr().out == "forecast_diagnostics total elapsed: 2.00 seconds\n"


def test_closed_terminal_does_not_replace_source_exception(prepared, monkeypatch):
    """Best-effort timing output cannot hide the source failure already escaping."""
    error = RuntimeError("original diagnostic failure")
    prepared.execution.side_effect = error

    def closed_terminal(*args, **kwargs):
        """Simulate an unavailable terminal at the timing-report boundary."""
        raise OSError("terminal closed")

    monkeypatch.setattr(entrypoint, "print", closed_terminal, raising=False)
    with pytest.raises(RuntimeError) as caught:
        entrypoint.main(trading_run_id="a" * 32, project_root=prepared.root)
    assert caught.value is error


def test_import_has_no_application_execution(monkeypatch):
    """Module definitions do not read config, configure logging or run diagnostics."""
    def forbidden(*args, **kwargs):
        """Reject application execution during import."""
        pytest.fail("Entrypoint import triggered application execution.")

    monkeypatch.setattr(file_utils, "load_config", forbidden)
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", forbidden)
    monkeypatch.setattr(source, "run_forecast_diagnostics", forbidden)
    spec = importlib.util.spec_from_file_location("isolated_forecast_diagnostics_entrypoint", entrypoint.__file__)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


@pytest.mark.parametrize("args", [[], ["--trading-run-id", "a" * 32, "--n-repeats", "5"]])
def test_cli_rejects_missing_id_or_unsupported_override_before_io(monkeypatch, args):
    """Require the explicit parent ID and permit no undocumented CLI setting overrides."""
    loader = Mock(side_effect=AssertionError("CLI error must precede config loading"))
    monkeypatch.setattr(file_utils, "load_config", loader)
    monkeypatch.setattr(sys, "argv", ["forecast_diagnostics", *args])
    monkeypatch.delitem(sys.modules, "entrypoint.forecast_diagnostics", raising=False)

    with pytest.raises(SystemExit) as caught:
        runpy.run_module("entrypoint.forecast_diagnostics", run_name="__main__")

    assert caught.value.code == 2
    loader.assert_not_called()


def test_cli_binds_explicit_project_root_and_trading_id(prepared, monkeypatch):
    """The documented CLI reaches the source with the selected project and parent ID."""
    # Arrange: runpy reimports dependencies, so replace their defining-module boundaries.
    monkeypatch.setattr(file_utils, "load_config", prepared.loader)
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", prepared.wrapper)
    monkeypatch.setattr(source, "run_forecast_diagnostics", prepared.execution)
    monkeypatch.setattr(sys, "argv", ["forecast_diagnostics", str(prepared.root), "--trading-run-id", "b" * 32])
    monkeypatch.delitem(sys.modules, "entrypoint.forecast_diagnostics", raising=False)

    # Act
    runpy.run_module("entrypoint.forecast_diagnostics", run_name="__main__")

    # Assert
    prepared.loader.assert_called_once_with(prepared.root / "config.yml")
    assert prepared.execution.call_args.kwargs["project_root"] == prepared.root
    assert prepared.execution.call_args.kwargs["trading_run_id"] == "b" * 32


def test_real_config_and_logging_finalize_without_diagnostic_execution(tmp_path, monkeypatch):
    """Real YAML loading and shared logging compose while expensive diagnostics remain mocked."""
    # Arrange
    config = {
        "model_runs_directory": "runs", "logging": {"directory": "logs", "level": "INFO"},
        "forecast_diagnostics": {"origins": {"first": "2025-06-01 00:00+10:00", "last": "2025-06-01 00:00+10:00"},
                                 "permutation": {"n_repeats": 10, "random_state": 42}},
    }
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    before = path.read_bytes()
    result = {"summary": {"status": "completed", "n_days_with_metrics": 0}}
    root_logger = logging.getLogger()
    handlers, level = tuple(root_logger.handlers), root_logger.level

    def mocked_diagnostics(**kwargs):
        """Exercise source-log propagation without fitting or publishing artifacts."""
        logging.getLogger("src.forecast_diagnostics").info("Diagnostic execution boundary reached")
        return result

    execution = Mock(side_effect=mocked_diagnostics)
    monkeypatch.setattr(entrypoint, "run_forecast_diagnostics", execution)

    # Act
    returned = entrypoint.main(trading_run_id="a" * 32, project_root=tmp_path)

    # Assert
    assert returned is result
    execution.assert_called_once()
    logs = list((tmp_path / "logs").iterdir())
    assert len(logs) == 1 and logs[0].name.endswith(".success.log")
    assert "Diagnostic execution boundary reached" in logs[0].read_text(encoding="utf-8")
    assert not (tmp_path / "runs").exists() and path.read_bytes() == before
    assert tuple(root_logger.handlers) == handlers and root_logger.level == level
