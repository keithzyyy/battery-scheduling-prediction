"""E01-E07: config binding and invocation boundaries, without live ingestion."""

from copy import deepcopy
import importlib.util
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import entrypoint.ingestion as entrypoint
import src.ingestion as source
import src.utils.file_utils as file_utils
import src.utils.logging as logging_utils


@pytest.fixture
def prepared_entrypoint(monkeypatch, default_config):
    """Keep real preparation while isolating config, wrapper and source boundaries."""
    logger = Mock()
    loader = Mock(return_value=default_config)
    ingest = Mock(return_value=object())
    wrapper = Mock(side_effect=lambda **kwargs: kwargs["main_logic"](logger))
    monkeypatch.setattr(entrypoint, "load_config", loader)
    monkeypatch.setattr(entrypoint, "ingest", ingest)
    monkeypatch.setattr(entrypoint, "run_entrypoint_with_logging", wrapper)
    return SimpleNamespace(config=default_config, logger=logger, loader=loader, source=ingest, wrapper=wrapper)


@pytest.mark.parametrize("root_kind", ["default", "relative", "absolute"])
def test_e01_select_one_root_and_read_config_once(prepared_entrypoint, monkeypatch, tmp_path, root_kind):
    repository_root = Path(entrypoint.__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    supplied = {"default": None, "relative": Path("alternative"), "absolute": tmp_path / "absolute"}[root_kind]
    expected = repository_root if supplied is None else supplied.resolve()

    entrypoint.main(project_root=supplied)

    prepared_entrypoint.loader.assert_called_once_with(expected / "config.yml")
    assert prepared_entrypoint.wrapper.call_args.kwargs["log_dir"] == expected / "logs"


def test_e01_missing_selected_config_does_not_fall_back(prepared_entrypoint, tmp_path):
    error = FileNotFoundError("selected config missing")
    prepared_entrypoint.loader.side_effect = error

    with pytest.raises(FileNotFoundError) as caught:
        entrypoint.main(project_root=tmp_path)

    assert caught.value is error
    prepared_entrypoint.loader.assert_called_once_with(tmp_path / "config.yml")
    prepared_entrypoint.wrapper.assert_not_called()
    prepared_entrypoint.source.assert_not_called()


@pytest.mark.parametrize("case,value,key", [
    ("section-missing", None, "logging"), ("section", [], "logging"),
    ("section", None, "logging"), ("directory-missing", None, "logging.directory"),
    ("directory", None, "logging.directory"), ("directory", 3, "logging.directory"),
    ("directory", " ", "logging.directory"), ("level-missing", None, "logging.level"),
    ("level", None, "logging.level"), ("level", 10, "logging.level"),
    ("level", "", "logging.level"), ("level", "unknown", "logging.level"),
])
def test_e02_invalid_logging_configuration_stops_before_wrapper(prepared_entrypoint, tmp_path, case, value, key):
    config = prepared_entrypoint.config
    if case == "section-missing":
        del config["logging"]
    elif case == "section":
        config["logging"] = value
    elif case.endswith("-missing"):
        del config["logging"][case.removesuffix("-missing")]
    else:
        config["logging"][case] = value
    original = deepcopy(config)

    with pytest.raises(ValueError) as caught:
        entrypoint.main(project_root=tmp_path)

    assert key in str(caught.value)
    assert str(tmp_path / "config.yml") in str(caught.value)
    assert config == original
    prepared_entrypoint.wrapper.assert_not_called()
    prepared_entrypoint.source.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("case,value,key", [
    ("section-missing", None, "ingestion"), ("section", [], "ingestion"),
    ("section", None, "ingestion"), ("months-missing", None, "ingestion.months"),
    ("region-missing", None, "ingestion.region"),
    ("raw_data_directory-missing", None, "ingestion.raw_data_directory"),
    ("raw_data_directory", None, "ingestion.raw_data_directory"),
    ("raw_data_directory", 3, "ingestion.raw_data_directory"),
    ("raw_data_directory", " ", "ingestion.raw_data_directory"),
])
def test_e03_pipeline_structure_is_checked_inside_wrapper(prepared_entrypoint, tmp_path, case, value, key):
    config = prepared_entrypoint.config
    if case == "section-missing":
        del config["ingestion"]
    elif case == "section":
        config["ingestion"] = value
    elif case.endswith("-missing"):
        del config["ingestion"][case.removesuffix("-missing")]
    else:
        config["ingestion"][case] = value

    with pytest.raises(ValueError) as caught:
        entrypoint.main(project_root=tmp_path)

    assert key in str(caught.value)
    assert str(tmp_path / "config.yml") in str(caught.value)
    prepared_entrypoint.wrapper.assert_called_once()
    prepared_entrypoint.source.assert_not_called()


@pytest.mark.parametrize("absolute", [False, True])
@pytest.mark.parametrize("statuses", [["saved", "failed"], ["failed", "failed"]])
def test_e04_forward_settings_without_mutation_or_outcome_interpretation(
    prepared_entrypoint, manifest_factory, tmp_path, absolute, statuses,
):
    config = prepared_entrypoint.config
    config["logging"]["level"] = "info"
    if absolute:
        config["logging"]["directory"] = str(tmp_path / "absolute-logs")
        config["ingestion"]["raw_data_directory"] = str(tmp_path / "absolute-raw")
    original = deepcopy(config)
    manifest = manifest_factory(statuses, complete=True)
    prepared_entrypoint.source.return_value = manifest

    result = entrypoint.main(project_root=tmp_path)

    assert result is manifest
    assert config == original
    arguments = prepared_entrypoint.source.call_args.kwargs
    assert arguments["months"] is config["ingestion"]["months"]
    assert arguments["region"] == "VIC1"
    expected_raw = tmp_path / ("absolute-raw" if absolute else "data/raw")
    assert arguments["raw_data_directory"] == expected_raw
    wrapper_arguments = prepared_entrypoint.wrapper.call_args.kwargs
    assert wrapper_arguments["entrypoint_name"] == "ingestion"
    assert wrapper_arguments["level"] == "INFO"
    assert wrapper_arguments["log_dir"] == tmp_path / ("absolute-logs" if absolute else "logs")


def test_e04_domain_values_reach_source_unchanged(prepared_entrypoint, tmp_path):
    settings = prepared_entrypoint.config["ingestion"]
    settings["months"] = ["source-must-validate-this"]
    settings["region"] = 123
    failure = TypeError("source domain validation")
    prepared_entrypoint.source.side_effect = failure

    with pytest.raises(TypeError) as caught:
        entrypoint.main(project_root=tmp_path)

    assert caught.value is failure
    arguments = prepared_entrypoint.source.call_args.kwargs
    assert arguments["months"] is settings["months"]
    assert arguments["region"] == 123


def test_e05_effective_settings_include_root_and_relative_representations(prepared_entrypoint, tmp_path):
    entrypoint.main(project_root=tmp_path)

    prepared_entrypoint.logger.info.assert_called_once()
    args = prepared_entrypoint.logger.info.call_args.args
    message = args[0] % args[1:]
    for expected in (
        f"project_root={tmp_path}", "config=config.yml", "2026-09", "2026-10", "region=VIC1",
        "raw_data_directory=data/raw", "logging.directory=logs", "logging.level=INFO",
    ):
        assert expected in message


@pytest.mark.parametrize("arguments,expected", [
    ([], "default"), (["alternative"], "relative"), (["one", "two"], "error"),
    (["--unknown"], "error"), (["-h"], "help"), (["--help"], "help"),
])
def test_e06_module_cli_selects_root_or_stops_without_pipeline(
    prepared_entrypoint, monkeypatch, tmp_path, capsys, arguments, expected,
):
    module_path = Path(entrypoint.__file__).resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["entrypoint.ingestion", *arguments])
    # A fresh module invocation imports these public boundaries anew.
    monkeypatch.setattr(file_utils, "load_config", prepared_entrypoint.loader)
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", prepared_entrypoint.wrapper)
    monkeypatch.setattr(source, "ingest", prepared_entrypoint.source)

    if expected in {"error", "help"}:
        with pytest.raises(SystemExit) as caught:
            runpy.run_path(str(module_path), run_name="__main__")
        assert (caught.value.code == 0) == (expected == "help")
        prepared_entrypoint.loader.assert_not_called()
        prepared_entrypoint.wrapper.assert_not_called()
        prepared_entrypoint.source.assert_not_called()
        output = capsys.readouterr()
        assert "usage:" in (output.out + output.err).lower()
    else:
        runpy.run_path(str(module_path), run_name="__main__")
        root = module_path.parents[1] if expected == "default" else tmp_path / "alternative"
        prepared_entrypoint.loader.assert_called_once_with(root / "config.yml")
        prepared_entrypoint.source.assert_called_once()


@pytest.mark.parametrize("module_path", [Path(source.__file__), Path(entrypoint.__file__)])
def test_e07_fresh_import_does_not_execute_pipeline(monkeypatch, tmp_path, module_path):
    forbidden = Mock(side_effect=AssertionError("Import performed an execution operation"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["import-probe", "--not-an-entrypoint-option"])
    monkeypatch.setattr(file_utils, "load_config", forbidden)
    monkeypatch.setattr(file_utils, "write_bytes_atomic", forbidden)
    monkeypatch.setattr(file_utils, "write_json_atomic", forbidden)
    monkeypatch.setattr(logging_utils, "run_entrypoint_with_logging", forbidden)
    monkeypatch.setattr(logging_utils, "_setup_logging", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    name = "_ingestion_contract_import_probe"
    spec = importlib.util.spec_from_file_location(name, module_path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)

    spec.loader.exec_module(module)

    forbidden.assert_not_called()
    assert list(tmp_path.iterdir()) == []
