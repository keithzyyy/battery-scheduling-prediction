"""Print run metadata with ``python -m entrypoint.list_model_runs [project_root]``.

This read-only entrypoint requires no logging settings and creates no logs or
model artifacts. Importing it performs no configuration reads or run discovery.
"""

import argparse
from pathlib import Path

from src.model_development import list_model_runs
from src.utils.file_utils import load_config


def _text(value: object) -> str:
    """Keep full IDs/labels while escaping control characters in metadata text."""
    if value is None:
        return "-"
    return str(value).replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def _score(value: object) -> str:
    """Round only the terminal presentation, never the returned numeric value."""
    return "-" if value is None else f"{value:.3f}"


def _counts(scored: object, expected: object) -> str:
    """Distinguish unavailable counts from real zero coverage."""
    return f"{_text(scored)}/{_text(expected)}"


def _print_table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    """Render complete cells with continuation lines, without truncating IDs.

    Multiple linked IDs occupy separate physical lines in the same logical row.
    All other untrusted text has already had line breaks escaped by _text.
    """
    split_rows = [[cell.split("\n") for cell in row] for row in rows]
    widths = [max(len(header), *(len(line) for row in split_rows for line in row[i]))
              for i, header in enumerate(headers)]
    print(" | ".join(header.ljust(width) for header, width in zip(headers, widths)))
    print("-+-".join("-" * width for width in widths))
    for row in split_rows:
        for line in range(max(len(cell) for cell in row)):
            print(" | ".join((cell[line] if line < len(cell) else "").ljust(width)
                             for cell, width in zip(row, widths)))


def _print_runs(result: dict[str, list[dict[str, object]]]) -> None:
    """Display tuning choices, linked comparisons and per-run error diagnostics."""
    # 1. Keep selection status visible beside the exact copyable tuning ID.
    print("Tuning runs")
    tuning = result["tuning"]
    if tuning:
        rows = [(
            _text(row["run_id"]), _text(row["created_at"]), _text(row["label"]),
            _text(row["selected_candidate_id"]), _score(row["mae"]), _score(row["rmse"]),
            _counts(row["n_scored"], row["n_predictions"]),
            "\n".join(_text(run_id) for run_id in row["evaluation_run_ids"]) or "-",
            {"selection_available": "selection available", "invalid": "unreadable/invalid"}.get(row["status"], row["status"]),
        ) for row in tuning]
        _print_table(("Tuning ID", "Created (UTC)", "Label", "Candidate", "MAE", "RMSE",
                      "Scored/expected", "2024 evaluation IDs", "Status"), rows)
    else:
        print("No tuning runs found.")

    # 2. Show paired scores on the same complete-day population. A normal
    # no_eligible_days result has unavailable scores, not fabricated zero errors.
    print("\n2024 evaluations")
    evaluations = result["evaluation_2024"]
    if evaluations:
        rows = [(
            _text(row["run_id"]), _text(row["created_at"]), _text(row["label"]),
            _text(row["tuning_run_id"]), _text(row["candidate_id"]),
            "unreadable/invalid" if row["status"] == "invalid" else row["status"],
            _score(row["model_mae"]), _score(row["model_rmse"]),
            _score(row["baseline_mae"]), _score(row["baseline_rmse"]),
            _counts(row["n_scored"], row["n_predictions"]),
            _counts(row["n_origins_eligible"], row["n_origins_requested"]),
        ) for row in evaluations]
        _print_table(("Evaluation ID", "Created (UTC)", "Label", "Tuning ID", "Candidate", "Status",
                      "Model MAE", "Model RMSE", "Baseline MAE", "Baseline RMSE",
                      "Scored/expected", "Eligible/requested days"), rows)
    else:
        print("No 2024 evaluation runs found.")

    # 3. Keep long diagnostics outside table cells. Bad records remain visible
    # without hiding valid runs or implying that listing itself ran a model.
    errors = [(stage, row) for stage, rows in result.items() for row in rows if row["error"]]
    if errors:
        print("\nRun diagnostics")
        for stage, row in errors:
            print(f"{stage}/{_text(row['run_id'])}: {_text(row['error'])}")


def main(*, project_root: Path | None = None) -> dict[str, list[dict[str, object]]]:
    """Load the run-root setting once, print two tables and return source records.

    Resolve one module-relative root or explicit override without fallback.
    Only model_runs_directory is required; logging/pipeline settings are ignored.
    Propagate config/discovery failures without configuring a logging wrapper.
    """
    # 1. Select one configuration/path base, with no search and no logging setup.
    root = Path(__file__).resolve().parents[1] if project_root is None else Path(project_root).resolve()
    config_path = root / "config.yml"
    config = load_config(config_path)
    directory = config.get("model_runs_directory")
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError(
            f"Configuration {config_path}: model_runs_directory must be a nonblank string."
        )

    # 2. Source resolves relative directories against this root and reads only
    # small metadata. Formatting stays here, with the exact source result intact.
    result = list_model_runs(directory, project_root=root)
    _print_runs(result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="List tuning and 2024 evaluation run metadata.")
    parser.add_argument(
        "project_root", nargs="?", type=Path,
        help="Project root containing config.yml; defaults to this module's repository root.",
    )
    args = parser.parse_args()
    main(project_root=args.project_root)
