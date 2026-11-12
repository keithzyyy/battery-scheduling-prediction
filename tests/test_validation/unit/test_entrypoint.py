"""E01-E04: configuration binding and CLI boundaries, not generic logger internals."""

import importlib.util
import logging
import runpy
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

import entrypoint.validation as entry
import src.validation as source
import src.utils.file_utils as files
import src.utils.logging as execution_logging


@pytest.fixture
def binding(monkeypatch, project_factory):
    project = project_factory()
    state = SimpleNamespace(config=project.config, reads=[], wrappers=[], calls=[], messages=[],
                            result=[SimpleNamespace(status="skipped")], error=None, inside=False)

    def load(path):
        state.reads.append(Path(path))
        return state.config

    class Logger:
        def info(self, message, *args, **kwargs):
            state.messages.append(message % args if args else message)

    def wrapper(entrypoint_name, main_logic, log_dir="logs", *, level="INFO"):
        state.wrappers.append((entrypoint_name, Path(log_dir), level))
        state.inside = True
        try:
            return main_logic(Logger())
        finally:
            state.inside = False

    def validate(months, region, raw_data_directory, output_directory):
        state.calls.append((months, region, Path(raw_data_directory), Path(output_directory), state.inside))
        if state.error is not None:
            raise state.error
        return state.result

    monkeypatch.setattr(entry, "load_config", load)
    monkeypatch.setattr(entry, "run_entrypoint_with_logging", wrapper)
    monkeypatch.setattr(entry, "validate_months", validate)
    state.project, state.load, state.wrapper, state.validate = project, load, wrapper, validate
    return state


@pytest.mark.parametrize("choice", ["default", "absolute", "relative"])
def test_e01_exact_root_configuration_once(binding, monkeypatch, tmp_path, choice):
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    if choice == "default":
        # Rebase the module location so the default case cannot load repository config.
        monkeypatch.setattr(entry, "__file__", str(binding.project.root / "entrypoint/validation.py"))
        root_arg = None
    elif choice == "absolute":
        root_arg = binding.project.root
    else:
        root_arg = Path("..") / binding.project.root.name

    result = entry.main(project_root=root_arg)

    assert result is binding.result
    assert binding.reads == [binding.project.root.resolve() / "config.yml"]


def test_e01_missing_selected_config_propagates_without_fallback(binding, monkeypatch):
    error = FileNotFoundError("selected project lacks config.yml")

    def load(path):
        binding.reads.append(path)
        raise error

    monkeypatch.setattr(entry, "load_config", load)

    with pytest.raises(FileNotFoundError) as caught:
        entry.main(project_root=binding.project.root)

    assert caught.value is error and len(binding.reads) == 1
    assert not binding.wrappers and not binding.calls


@pytest.mark.parametrize("problem,key", [
    ("missing_section", "logging"), ("wrong_section", "logging"),
    ("missing_directory", "logging.directory"), ("blank_directory", "logging.directory"),
    ("wrong_directory", "logging.directory"), ("missing_level", "logging.level"),
    ("blank_level", "logging.level"), ("wrong_level", "logging.level"), ("unknown_level", "logging.level"),
])
def test_e02_invalid_logging_settings_precede_wrapper(binding, problem, key):
    if problem == "missing_section":
        binding.config.pop("logging")
    elif problem == "wrong_section":
        binding.config["logging"] = []
    elif problem.startswith("missing_"):
        binding.config["logging"].pop(problem.removeprefix("missing_"))
    else:
        field = "directory" if problem.endswith("directory") else "level"
        binding.config["logging"][field] = " " if problem.startswith("blank") else 3 if problem.startswith("wrong") else "VERBOSE"

    with pytest.raises(ValueError) as caught:
        entry.main(project_root=binding.project.root)

    assert key in str(caught.value) and "config.yml" in str(caught.value)
    assert not binding.wrappers and not binding.calls


@pytest.mark.parametrize("problem,key", [
    ("missing_section", "validation"), ("wrong_section", "validation"),
    ("missing_months", "validation.months"), ("missing_region", "validation.region"),
    ("missing_raw_data_directory", "validation.raw_data_directory"),
    ("missing_output_directory", "validation.output_directory"),
    ("blank_raw_data_directory", "validation.raw_data_directory"),
    ("wrong_output_directory", "validation.output_directory"),
])
def test_e02_validation_settings_are_checked_inside_wrapper(binding, problem, key):
    if problem == "missing_section":
        binding.config.pop("validation")
    elif problem == "wrong_section":
        binding.config["validation"] = "invalid"
    elif problem.startswith("missing_"):
        binding.config["validation"].pop(problem.removeprefix("missing_"))
    else:
        prefix, field = problem.split("_", 1)
        binding.config["validation"][field] = " " if prefix == "blank" else None

    with pytest.raises(ValueError) as caught:
        entry.main(project_root=binding.project.root)

    assert key in str(caught.value) and "config.yml" in str(caught.value)
    assert binding.wrappers and not binding.calls


@pytest.mark.parametrize("absolute", [False, True])
def test_e02_argument_preparation_preserves_source_owned_inputs(binding, tmp_path, absolute):
    # Deliberately invalid domain values must reach source validation unchanged.
    months = ["2026-1", "2026-11"]
    binding.config["validation"]["months"] = months
    binding.config["validation"]["region"] = "VIC"
    binding.config["logging"]["level"] = "info"
    if absolute:
        for field in ["raw_data_directory", "output_directory"]:
            binding.config["validation"][field] = str(tmp_path / field)
        binding.config["logging"]["directory"] = str(tmp_path / "separate_logs")
    before = deepcopy(binding.config)

    entry.main(project_root=binding.project.root)

    forwarded = binding.calls[0]
    assert forwarded[0] is months and forwarded[1] == "VIC" and forwarded[4]
    for actual, field in zip(forwarded[2:4], ["raw_data_directory", "output_directory"]):
        value = Path(binding.config["validation"][field])
        assert actual == (value if value.is_absolute() else binding.project.root / value)
    directory = Path(binding.config["logging"]["directory"])
    assert binding.wrappers == [("validation", directory if directory.is_absolute() else binding.project.root / directory, "INFO")]
    assert binding.config == before


@pytest.mark.parametrize("fail", [False, True])
def test_e03_result_exception_identity_and_one_effective_settings_record(binding, fail):
    binding.result = [SimpleNamespace(status=status) for status in ["unavailable", "skipped", "published"]]
    binding.error = RuntimeError("known source failure") if fail else None

    if fail:
        with pytest.raises(RuntimeError) as caught:
            entry.main(project_root=binding.project.root)
        assert caught.value is binding.error
    else:
        assert entry.main(project_root=binding.project.root) is binding.result

    effective = [text for text in binding.messages if "config.yml" in text]
    assert len(effective) == 1
    for value in [str(binding.project.root), "2026-10", "2026-11", "2026-12", "VIC1",
                  "data/raw", "data/validation", "logs", "INFO"]:
        assert value in effective[0]


@pytest.mark.parametrize("args,code", [([], None), (["ROOT"], None), (["a", "b"], 2),
                                      (["--unknown"], 2), (["--help"], 0), (["-h"], 0)])
def test_e04_cli_accepts_only_optional_root(binding, monkeypatch, args, code):
    monkeypatch.setattr(files, "load_config", binding.load)
    monkeypatch.setattr(execution_logging, "run_entrypoint_with_logging", binding.wrapper)
    monkeypatch.setattr(source, "validate_months", binding.validate)
    module_path = Path(entry.__file__).resolve()
    cli_args = [str(binding.project.root) if a == "ROOT" else a for a in args]
    monkeypatch.setattr(sys, "argv", [str(module_path), *cli_args])

    if code is None:
        runpy.run_path(str(module_path), run_name="__main__")
    else:
        with pytest.raises(SystemExit) as caught:
            runpy.run_path(str(module_path), run_name="__main__")
        assert caught.value.code == code

    if code is None:
        expected_root = binding.project.root if args else module_path.parents[1]
        assert binding.reads == [expected_root / "config.yml"]
        assert len(binding.calls) == 1
    else:
        assert not binding.reads and not binding.calls and not binding.wrappers


def test_e04_imports_have_no_execution_or_argument_parsing(binding, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Import must not execute configuration, logging or pipelines.")

    monkeypatch.setattr(files, "load_config", forbidden)
    monkeypatch.setattr(execution_logging, "run_entrypoint_with_logging", forbidden)
    monkeypatch.setattr(source, "validate_months", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(files, "write_bytes_atomic", forbidden)
    monkeypatch.setattr(files, "write_json_atomic", forbidden)
    monkeypatch.setattr(sys, "argv", ["import-probe", "--invalid-if-parsed"])
    root_handlers, root_level = list(logging.getLogger().handlers), logging.getLogger().level
    for index, path in enumerate([Path(source.__file__), Path(entry.__file__)]):
        name = f"validation_contract_import_{index}"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)

    assert logging.getLogger().handlers == root_handlers and logging.getLogger().level == root_level
    assert not binding.reads and not binding.calls


def test_e04_python_main_does_not_parse_process_arguments(binding, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["python-caller", "--unrelated"])

    result = entry.main(project_root=binding.project.root)

    assert result is binding.result
