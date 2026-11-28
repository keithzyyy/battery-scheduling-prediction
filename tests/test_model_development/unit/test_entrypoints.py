"""W15-W17: configured argument binding, CLI boundaries and metadata-only presentation."""

from copy import deepcopy
import importlib.util
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

import entrypoint.tune_forecast as tune
import entrypoint.evaluate_forecast as evaluate
import entrypoint.list_model_runs as listing
import src.model_development as model
import src.utils.file_utils as file_utils
import src.utils.logging as logging_utils
from ..conftest import snapshot, assert_preserved


@pytest.fixture(params=[tune, evaluate], ids=["tuning", "evaluation"])
def prepared(request, monkeypatch, project_factory):
    """Keep real entrypoint preparation while replacing only external boundaries."""
    module = request.param
    project = project_factory()
    logger = Mock()
    loader = Mock(return_value=project.config)
    source = Mock(return_value={"marker": object()})
    wrapper = Mock(side_effect=lambda **kwargs: kwargs["main_logic"](logger))
    monkeypatch.setattr(module, "load_config", loader)
    monkeypatch.setattr(module, "run_entrypoint_with_logging", wrapper)
    monkeypatch.setattr(module, "run_tuning" if module is tune else "run_evaluation", source)
    def invoke(root=None):
        kwargs = {"project_root": root}
        if module is evaluate: kwargs["tuning_run_id"] = "a" * 32
        return module.main(**kwargs)
    return SimpleNamespace(module=module, project=project, logger=logger, loader=loader,
                           source=source, wrapper=wrapper, invoke=invoke)


@pytest.mark.parametrize("root_kind", ["default", "relative", "absolute"])
def test_w15_w16_choose_exact_root_and_preserve_arguments_result(prepared, tmp_path, monkeypatch, root_kind):
    """One selected config and path base supply the source arguments without copying its result."""
    # Arrange
    monkeypatch.chdir(tmp_path)
    root = None if root_kind == "default" else Path("alternate") if root_kind == "relative" else tmp_path / "absolute"
    expected = Path(prepared.module.__file__).resolve().parents[1] if root is None else root.resolve()
    before = deepcopy(prepared.project.config)
    # Act
    result = prepared.invoke(root)
    # Assert
    assert result is prepared.source.return_value
    prepared.loader.assert_called_once_with(expected / "config.yml")
    assert prepared.wrapper.call_args.kwargs["log_dir"] == expected / "logs"
    assert prepared.wrapper.call_args.kwargs["entrypoint_name"] == ("tune_forecast" if prepared.module is tune else "evaluate_forecast")
    args = prepared.source.call_args.kwargs
    assert args["project_root"] == expected
    assert args["validation_directory"] == expected / "validation"
    assert args["model_runs_directory"] == expected / "runs"
    if prepared.module is tune:
        assert isinstance(args["feature_config"], model.FeatureConfig)
        assert args["origins"] == before["forecast_tuning"]["origins"]
        assert args["candidates"] == before["forecast_tuning"]["candidates"]
    else:
        assert args["tuning_run_id"] == "a" * 32
        assert args["first_origin"] == before["forecast_evaluation"]["origins"]["first"]
        assert set(args) == {"project_root", "validation_directory", "model_runs_directory", "tuning_run_id", "first_origin", "last_origin"}
    prepared.logger.info.assert_called_once()
    assert "validation" in str(prepared.logger.info.call_args)
    assert prepared.project.config == before


@pytest.mark.parametrize("problem", ["missing", "level", "directory"])
def test_w15_w16_shared_logging_errors_precede_wrapper(prepared, problem):
    """Invalid shared logging cannot start the execution wrapper or source pipeline."""
    # Arrange
    if problem == "missing": del prepared.project.config["logging"]
    elif problem == "level": prepared.project.config["logging"]["level"] = "invalid"
    else: prepared.project.config["logging"]["directory"] = " "
    # Act / Assert
    with pytest.raises(ValueError): prepared.invoke(prepared.project.root)
    prepared.wrapper.assert_not_called()
    prepared.source.assert_not_called()


@pytest.mark.parametrize("problem", ["missing_stage", "unknown", "missing_required", "blank_directory", "bad_nested", "run_root"])
def test_w15_w16_pipeline_configuration_errors_occur_inside_wrapper(prepared, problem):
    """Stage errors are execution errors and unknown overrides never reach the source."""
    # Arrange
    config = prepared.project.config
    stage = "forecast_tuning" if prepared.module is tune else "forecast_evaluation"
    settings = config[stage]
    if problem == "missing_stage": del config[stage]
    elif problem == "unknown": settings["feature_override"] = []
    elif problem == "missing_required": del settings["validation_directory"]
    elif problem == "blank_directory": settings["validation_directory"] = " "
    elif problem == "run_root": config["model_runs_directory"] = None
    elif prepared.module is tune: settings["feature_config"] = {"price_lags": "1"}
    else: settings["origins"]["override"] = True
    # Act / Assert
    with pytest.raises((TypeError, ValueError)): prepared.invoke(prepared.project.root)
    prepared.wrapper.assert_called_once()
    prepared.source.assert_not_called()


@pytest.mark.parametrize("boundary", ["loader", "source", "wrapper"])
def test_w15_w16_escaping_exception_identity_is_preserved(prepared, boundary):
    """No entrypoint catches, substitutes or retries an escaping boundary failure."""
    # Arrange
    error = RuntimeError("injected entrypoint failure")
    getattr(prepared, boundary).side_effect = error
    # Act / Assert
    with pytest.raises(RuntimeError) as caught: prepared.invoke(prepared.project.root)
    assert caught.value is error
    if boundary == "loader": prepared.wrapper.assert_not_called()


def test_w15_empty_origins_and_absolute_paths_remain_explicit(prepared, tmp_path):
    """Default-schedule expansion remains a source responsibility and absolute directories survive binding."""
    # Arrange
    stage = "forecast_tuning" if prepared.module is tune else "forecast_evaluation"
    prepared.project.config[stage]["validation_directory"] = str(tmp_path / "elsewhere")
    if prepared.module is tune: prepared.project.config[stage]["origins"] = []
    # Act
    prepared.invoke(tmp_path)
    # Assert
    assert prepared.source.call_args.kwargs["validation_directory"] == tmp_path / "elsewhere"
    if prepared.module is tune: assert prepared.source.call_args.kwargs["origins"] == []


@pytest.mark.parametrize("module", [tune, evaluate, listing])
def test_w17_imports_do_not_load_configuration_configure_logging_or_model(monkeypatch, module):
    """Executing module definitions has no application execution side effects."""
    # Arrange
    def forbidden(*args, **kwargs): pytest.fail("Import triggered application execution.")
    monkeypatch.setattr(file_utils, "load_config", forbidden)
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", forbidden)
    for name in ("run_tuning", "run_evaluation", "list_model_runs"):
        monkeypatch.setattr(model, name, forbidden)
    spec = importlib.util.spec_from_file_location("isolated_model_entrypoint", module.__file__)
    # Act / Assert
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


@pytest.mark.parametrize("module,args", [(tune, ["--learning-rate", "0.1"]),
    (evaluate, []), (evaluate, ["--tuning-run-id", "a" * 32, "--year", "2024"]),
    (listing, ["--export", "runs.csv"])])
def test_w17_cli_rejects_missing_or_unsupported_arguments_before_io(monkeypatch, module, args):
    """CLI parsing accepts no undocumented per-setting overrides or implicit tuning choice."""
    # Arrange
    loader = Mock(side_effect=AssertionError("unexpected config read"))
    monkeypatch.setattr(file_utils, "load_config", loader)
    monkeypatch.setattr(sys, "argv", [module.__name__, *args])
    monkeypatch.delitem(sys.modules, module.__name__)
    # Act / Assert
    with pytest.raises(SystemExit) as caught:
        runpy.run_module(module.__name__, run_name="__main__")
    assert caught.value.code == 2
    loader.assert_not_called()


@pytest.mark.parametrize("module", [tune, evaluate, listing])
def test_w17_cli_accepts_documented_root_and_explicit_evaluation_id(monkeypatch, project_factory, module):
    """Each CLI binds its documented optional root and evaluation's required named ID."""
    # Arrange
    project = project_factory()
    monkeypatch.setattr(file_utils, "load_config", Mock(return_value=project.config))
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", lambda **k: k["main_logic"](Mock()))
    source = Mock(return_value={"tuning": [], "evaluation_2024": []})
    name = "run_tuning" if module is tune else "run_evaluation" if module is evaluate else "list_model_runs"
    monkeypatch.setattr(model, name, source)
    args = [module.__name__, str(project.root)]
    if module is evaluate: args += ["--tuning-run-id", "a" * 32]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.delitem(sys.modules, module.__name__)
    # Act
    runpy.run_module(module.__name__, run_name="__main__")
    # Assert
    source.assert_called_once()
    assert source.call_args.kwargs["project_root"] == project.root
    if module is evaluate: assert source.call_args.kwargs["tuning_run_id"] == "a" * 32


def test_w17_listing_prints_full_linked_ids_with_only_run_root_config(metadata_factory, tmp_path, capsys):
    """Terminal listing requires no logging/stage config and does not alter metadata or create logs."""
    # Arrange
    tuning = metadata_factory()
    evaluation = metadata_factory(stage="evaluation_2024", run_id="b" * 32, scored=False)
    (tmp_path / "config.yml").write_text(yaml.safe_dump({"model_runs_directory": "runs"}), encoding="utf-8")
    before = snapshot(tmp_path)
    # Act
    result = listing.main(project_root=tmp_path)
    output = capsys.readouterr().out
    # Assert
    assert tuning.run_id in output and evaluation.run_id in output
    assert "selection available" in output and "no_eligible_days" in output
    assert result["tuning"][0]["evaluation_run_ids"] == [evaluation.run_id]
    assert not (tmp_path / "logs").exists()
    assert_preserved(before)
    assert set(snapshot(tmp_path)) == set(before)


def test_w17_listing_returns_source_result_unchanged(tmp_path, monkeypatch, metadata_factory):
    """Formatting terminal tables neither mutates nor replaces source records."""
    # Arrange
    metadata_factory()
    records = model.list_model_runs("runs", project_root=tmp_path)
    before = deepcopy(records)
    monkeypatch.setattr(listing, "load_config", lambda path: {"model_runs_directory": "runs"})
    monkeypatch.setattr(listing, "list_model_runs", lambda *a, **k: records)
    # Act / Assert
    assert listing.main(project_root=tmp_path) is records
    assert records == before
