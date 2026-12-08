"""C05: observable module diagnostics without configuration or handler ownership."""

import logging
from pathlib import Path
import runpy
from unittest.mock import Mock

import numpy as np
import pytest

import src.trading as t
import src.utils.file_utils as files
from ..conftest import ORIGIN


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("outcome", ["complete", "no_coverage", "failure", "interrupt"])
def test_c05_one_semantic_outcome_and_elapsed_record(final_boundary, caplog, capsys, saved, outcome):
    """Success/no-coverage and escaping failures have distinct final log outcomes."""
    # Arrange
    caplog.set_level(logging.DEBUG, logger=t.__name__)
    handlers = tuple(logging.getLogger().handlers)
    failure = RuntimeError("engine") if outcome == "failure" else KeyboardInterrupt()
    if outcome == "no_coverage":
        data = final_boundary.inputs["observed_dataset"]
        data.loc[data["settlement_date"].gt(ORIGIN), "rrp"] = np.nan
    elif outcome in {"failure", "interrupt"}:
        final_boundary.engine.side_effect = failure
    # Act
    if outcome in {"failure", "interrupt"}:
        with pytest.raises(type(failure)) as caught:
            t.run_final_backtest(**final_boundary.kwargs, save_artifacts=saved)
        assert caught.value is failure
    else:
        result = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=saved)
        assert len(result["comparison"]) == (0 if outcome == "no_coverage" else 1)
    # Assert
    records = [record for record in caplog.records if record.name == t.__name__]
    final = [record for record in records if "total_elapsed_seconds=" in record.getMessage()]
    assert len(final) == 1
    assert final[0].levelno == (logging.ERROR if outcome in {"failure", "interrupt"} else logging.INFO)
    assert final[0].exc_info is None
    if outcome in {"failure", "interrupt"}: assert "forecasting" in final[0].getMessage()
    assert len([record for record in records if "selected source versions" in record.getMessage()]) == 1
    assert tuple(logging.getLogger().handlers) == handlers
    assert not capsys.readouterr().out


def test_c05_final_handler_failure_does_not_replace_business_outcome(final_boundary, monkeypatch):
    """A broken final diagnostic handler cannot hide a source exception or result."""
    # Arrange
    monkeypatch.setattr(t.logger, "log", Mock(side_effect=OSError("closed terminal")))
    # Act / Assert
    assert len(t.run_final_backtest(**final_boundary.kwargs)["daily_trades"]) == 3
    failure = RuntimeError("original source error")
    final_boundary.engine.side_effect = failure
    with pytest.raises(RuntimeError) as caught:
        t.run_final_backtest(**final_boundary.kwargs)
    assert caught.value is failure


@pytest.mark.parametrize("verbose", [False, True])
def test_c05_verbosity_controls_progress_without_hiding_outcome(final_boundary, caplog, verbose):
    """Detailed progress is optional; input selection and completion remain visible."""
    # Arrange
    caplog.set_level(logging.DEBUG, logger=t.__name__)

    # Act
    t.run_final_backtest(**{**final_boundary.kwargs, "verbose": verbose})

    # Assert: detailed stage messages follow the switch, while coverage does not.
    messages = [record.getMessage() for record in caplog.records if record.name == t.__name__]
    assert any("generating" in message and "forecasts" in message for message in messages) is verbose
    assert any("selecting schedules" in message for message in messages) is verbose
    assert any("inputs" in message and "evaluation_id=" in message for message in messages)
    assert any("eligible_days=" in message and "excluded_days=" in message for message in messages)
    assert sum("total_elapsed_seconds=" in message for message in messages) == 1
    assert final_boundary.engine.call_args.kwargs["verbose"] is verbose


def test_c05_import_never_installs_handlers_or_starts_work(monkeypatch):
    """Executing module definitions performs no metadata reads, writes or forecasting."""
    # Arrange
    handlers, level = tuple(logging.getLogger().handlers), logging.getLogger().level
    with monkeypatch.context() as guard:
        for module, name in ((t.modelling, "_read_evaluation_settings"), (t.modelling, "run_walk_forward"),
                             (files, "write_bytes_atomic"), (files, "write_json_atomic")):
            guard.setattr(module, name, Mock(side_effect=AssertionError("import-time work")))
        # Act
        runpy.run_path(str(Path(t.__file__)), run_name="trading_import_check")
    # Assert
    assert tuple(logging.getLogger().handlers) == handlers and logging.getLogger().level == level
