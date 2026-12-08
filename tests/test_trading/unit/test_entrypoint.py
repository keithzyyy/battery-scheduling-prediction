"""E01-E04: selected-root configuration and CLI binding, without live execution."""

from copy import deepcopy
from dataclasses import asdict
import importlib
import io
from contextlib import redirect_stderr, redirect_stdout
import logging
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock

import pytest
import yaml

import entrypoint.trading as entry
import src.trading as trading
import src.utils.file_utils as files
import src.utils.logging as shared
from ..conftest import EVALUATION_ID, ORIGIN


@pytest.fixture
def binding(project_factory, monkeypatch):
    """Use real temporary YAML but control source and wrapper execution."""
    project = project_factory()
    result = {"sentinel": object()}
    source = Mock(return_value=result)
    def wrapper(**kwargs):
        """Observe binding without installing handlers or creating log files."""
        return kwargs["main_logic"](logging.getLogger("trading-binding-test"))
    wrapped = Mock(side_effect=wrapper)
    monkeypatch.setattr(entry, "run_final_backtest", source)
    monkeypatch.setattr(entry, "run_entrypoint_with_logging", wrapped)
    return project, result, source, wrapped


@pytest.mark.parametrize("kind", ["default", "relative", "absolute"])
def test_e01_select_one_root_and_configuration(binding, monkeypatch, kind):
    """Root selection is explicit and the source result is returned unchanged."""
    # Arrange
    project, expected, source, wrapper = binding
    monkeypatch.chdir(project.root.parent)
    monkeypatch.setattr(entry, "__file__", str(project.root / "entrypoint/trading.py"))
    loader = Mock(wraps=files.load_config)
    monkeypatch.setattr(entry, "load_config", loader)
    root = None if kind == "default" else Path(project.root.name) if kind == "relative" else project.root
    # Act
    result = entry.main(evaluation_id=EVALUATION_ID, project_root=root)
    # Assert
    assert result is expected
    loader.assert_called_once_with(project.path)
    assert source.call_args.kwargs["project_root"] == project.root
    assert source.call_args.kwargs["validation_directory"] == project.root / "validation"
    assert source.call_args.kwargs["model_runs_directory"] == project.root / "runs"
    assert wrapper.call_args.kwargs["log_dir"] == project.root / "logs"
    assert not (project.root / "logs").exists()


def test_e01_missing_selected_config_precedes_logging(binding, monkeypatch):
    """A missing selected configuration does not fall back to another project."""
    project, _, source, wrapper = binding
    project.path.unlink()
    with pytest.raises(OSError):
        entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    assert not wrapper.called and not source.called


def test_e02_adapt_explicit_records_and_absolute_paths(binding):
    """Only representation changes; saving and explicit evaluation selection are mandatory."""
    # Arrange
    project, _, source, _ = binding
    config = deepcopy(project.config)
    config["unrelated"] = {"untouched": True}
    config["model_runs_directory"] = str(project.root / "absolute_runs")
    config["trading_backtest"]["validation_directory"] = str(project.root / "absolute_validation")
    project.path.write_text(yaml.safe_dump(config), encoding="utf-8")
    # Act
    entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    # Assert
    kwargs = source.call_args.kwargs
    assert kwargs["evaluation_id"] == EVALUATION_ID and kwargs["origins"] == (ORIGIN,)
    assert kwargs["save_artifacts"] is True and kwargs["verbose"] is True
    assert asdict(kwargs["battery"]) == config["trading_backtest"]["battery"]
    assert kwargs["policy"].charge_durations == (1., 2., 3.)
    assert kwargs["model_runs_directory"] == project.root / "absolute_runs"
    assert kwargs["validation_directory"] == project.root / "absolute_validation"


@pytest.mark.parametrize("kind", [
    "stage", "unknown", "origins", "missing_battery", "missing_policy",
    "unknown_battery", "unknown_policy", "duration_list", "directory", "model_override",
])
def test_e02_invalid_stage_shape_fails_inside_wrapper(binding, kind):
    """Malformed stage settings cannot reach the source or inherit silent defaults."""
    # Arrange
    project, _, source, wrapper = binding
    config = deepcopy(project.config)
    stage = config["trading_backtest"]
    if kind == "stage": del config["trading_backtest"]
    elif kind == "unknown": stage["evaluation_id"] = EVALUATION_ID
    elif kind == "origins": stage["origins"] = []
    elif kind == "missing_battery": del stage["battery"]["capacity_mwh"]
    elif kind == "missing_policy": del stage["policy"]["discharge_duration"]
    elif kind == "unknown_battery": stage["battery"]["unknown"] = 1
    elif kind == "unknown_policy": stage["policy"]["unknown"] = 1
    elif kind == "duration_list": stage["policy"]["charge_durations"] = "1,2,3"
    elif kind == "directory": stage["validation_directory"] = ""
    else: stage["model_parameters"] = {"max_iter": 5}
    project.path.write_text(yaml.safe_dump(config), encoding="utf-8")
    # Act
    with pytest.raises(ValueError):
        entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    # Assert
    assert wrapper.called and not source.called


@pytest.mark.parametrize("value", ["2", True])
def test_e02_numeric_values_are_not_silently_coerced(binding, value):
    """Domain validation receives the original YAML scalar value."""
    project, _, source, _ = binding
    project.config["trading_backtest"]["battery"]["capacity_mwh"] = value
    project.path.write_text(yaml.safe_dump(project.config), encoding="utf-8")
    entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    assert source.call_args.kwargs["battery"].capacity_mwh == value


@pytest.mark.parametrize("logging_settings", [None, {"directory": "", "level": "INFO"}, {"directory": "logs", "level": "invalid"}])
def test_e03_logging_errors_precede_setup(binding, logging_settings):
    """Invalid shared logging options cannot create an execution session."""
    project, _, source, wrapper = binding
    project.config["logging"] = logging_settings
    project.path.write_text(yaml.safe_dump(project.config), encoding="utf-8")
    with pytest.raises(ValueError):
        entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    assert not wrapper.called and not source.called


@pytest.mark.parametrize("boundary", ["load_config", "run_final_backtest", "run_entrypoint_with_logging"])
def test_e03_original_exception_identity_survives(binding, monkeypatch, boundary):
    """The entrypoint does not replace errors from its external collaborators."""
    project, _, _, _ = binding
    failure = RuntimeError(boundary)
    monkeypatch.setattr(entry, boundary, Mock(side_effect=failure))
    with pytest.raises(RuntimeError) as caught:
        entry.main(evaluation_id=EVALUATION_ID, project_root=project.root)
    assert caught.value is failure


def test_e03_no_eligible_result_is_returned_normally(binding):
    """Zero comparison coverage is a normal source result, not an entrypoint failure."""
    project, _, source, _ = binding
    result = {"summary": {"comparison_status": "no_eligible_days"}}
    source.return_value = result
    assert entry.main(evaluation_id=EVALUATION_ID, project_root=project.root) is result


def test_e04_import_is_safe(monkeypatch):
    """Reloading the entrypoint does not read settings, install handlers or execute."""
    # Arrange
    before = tuple(logging.getLogger().handlers)
    with monkeypatch.context() as guard:
        guard.setattr(files, "load_config", Mock(side_effect=AssertionError("config read")))
        guard.setattr(shared, "run_entrypoint_with_logging", Mock(side_effect=AssertionError("logging setup")))
        guard.setattr(trading, "run_final_backtest", Mock(side_effect=AssertionError("backtest")))
        # Act
        importlib.reload(entry)
    importlib.reload(entry)
    # Assert
    assert tuple(logging.getLogger().handlers) == before


@pytest.mark.parametrize("argv,exitcode", [(["--help"], 0), ([], 2),
    (["--evaluation-id", EVALUATION_ID, "--max-iter", "5"], 2)])
def test_e04_cli_rejects_missing_or_unknown_arguments_before_io(monkeypatch, argv, exitcode):
    """Help and parse errors occur before configuration/logging/pipeline calls."""
    # Arrange
    path = Path(entry.__file__)
    for module, name in ((files, "load_config"), (shared, "run_entrypoint_with_logging"), (trading, "run_final_backtest")):
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError("unexpected I/O")))
    monkeypatch.setattr(sys, "argv", [str(path), *argv])
    # Act / Assert
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as caught:
        runpy.run_path(str(path), run_name="__main__")
    assert caught.value.code == exitcode


def test_e04_cli_forwards_documented_root_and_id(project_factory, monkeypatch):
    """The required complete evaluation ID is passed without latest-run inference."""
    # Arrange
    project = project_factory()
    source = Mock(return_value={})
    monkeypatch.setattr(trading, "run_final_backtest", source)
    monkeypatch.setattr(shared, "run_entrypoint_with_logging", lambda **kw: kw["main_logic"](logging.getLogger("cli-test")))
    monkeypatch.setattr(sys, "argv", [entry.__file__, str(project.root), "--evaluation-id", EVALUATION_ID])
    # Act
    runpy.run_path(entry.__file__, run_name="__main__")
    # Assert
    assert source.call_args.kwargs["evaluation_id"] == EVALUATION_ID
    assert source.call_args.kwargs["project_root"] == project.root
