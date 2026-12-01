#!/usr/bin/env python3
"""Measure Factory `route` skill-selection precision and recall on a fixed fixture.

The evaluation set lives in `tests/fixtures/factory_routing/routing_eval.json`
and its catalog in `tests/fixtures/factory_routing/catalog/`. Labels there were
recorded before the router's relevance check existed (issue #686) and are the
yardstick, not something to tune.

Usage:
    python examples/factory-loop/routing_eval.py            # table
    python examples/factory-loop/routing_eval.py --json     # machine-readable

No network and no external registry: the catalog is registered from the local
fixture into a temporary workspace. The numbers are a review signal about one
fixed catalog and task set; they do not certify routing on other catalogs.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from factory.lifecycle import add_module  # noqa: E402
from factory.router import route_skills_for_task  # noqa: E402

REPO_ROOT = _HERE.parents[1]
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "factory_routing"
EVAL_PATH = FIXTURE_DIR / "routing_eval.json"


def load_eval(path: Path = EVAL_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def route_all(spec: dict[str, Any], fixture_dir: Path = FIXTURE_DIR) -> dict[str, list[str]]:
    """Route every task against a fresh workspace holding only the fixture catalog."""
    catalog = spec["catalog"]
    module_id = catalog["module_id"]
    prefix = f"{module_id}/"
    with tempfile.TemporaryDirectory(prefix="hyodo-routing-eval-") as tmp:
        workspace = Path(tmp) / "workspace"
        workspace.mkdir()
        add_module(workspace, fixture_dir / catalog["path"], module_id=module_id)
        selections: dict[str, list[str]] = {}
        for task in spec["tasks"]:
            plan = route_skills_for_task(workspace, task["task"])
            selections[task["id"]] = [sid.removeprefix(prefix) for sid in plan["selected_skills"]]
    return selections


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def _mean(values: list[float]) -> float | None:
    return None if not values else sum(values) / len(values)


def compute_metrics(
    tasks: list[dict[str, Any]], selections: dict[str, list[str]]
) -> dict[str, Any]:
    """Return micro/macro precision and recall plus result-quality counts."""
    sel_total = correct_total = exp_total = hit_total = irrelevant_total = 0
    macro_p: list[float] = []
    macro_r: list[float] = []
    exact = over_selected = zero_correct = empty_selection = 0
    negatives = negatives_clean = 0
    rows: list[dict[str, Any]] = []
    for task in tasks:
        selected = set(selections[task["id"]])
        expected = set(task["expected"])
        allowed = expected | set(task.get("acceptable", []))
        correct = selected & allowed
        hits = selected & expected
        irrelevant = selected - allowed
        missed = expected - selected

        sel_total += len(selected)
        correct_total += len(correct)
        exp_total += len(expected)
        hit_total += len(hits)
        irrelevant_total += len(irrelevant)
        if selected:
            macro_p.append(len(correct) / len(selected))
        else:
            empty_selection += 1
        if expected:
            macro_r.append(len(hits) / len(expected))
            if not hits:
                zero_correct += 1
        else:
            negatives += 1
            if not irrelevant:
                negatives_clean += 1
        if irrelevant:
            over_selected += 1
        if not irrelevant and not missed:
            exact += 1
        rows.append(
            {
                "id": task["id"],
                "split": task["split"],
                "kind": task["kind"],
                "selected": selections[task["id"]],
                "expected": sorted(expected),
                "irrelevant": sorted(irrelevant),
                "missed": sorted(missed),
            }
        )
    n = len(tasks)
    return {
        "tasks": n,
        "selected_total": sel_total,
        "micro_precision": _ratio(correct_total, sel_total),
        "micro_recall": _ratio(hit_total, exp_total),
        "macro_precision": _mean(macro_p),
        "macro_recall": _mean(macro_r),
        "exact_set_match": exact,
        "exact_set_match_rate": _ratio(exact, n),
        "irrelevant_selected_total": irrelevant_total,
        "over_selection_rate": _ratio(over_selected, n),
        "tasks_with_zero_correct": zero_correct,
        "empty_selections": empty_selection,
        "negative_tasks": negatives,
        "negative_tasks_clean": negatives_clean,
        "avg_selected_per_task": _ratio(sel_total, n),
        "rows": rows,
    }


def evaluate(spec: dict[str, Any] | None = None, fixture_dir: Path = FIXTURE_DIR) -> dict[str, Any]:
    """Metrics for all tasks and for each split present (in first-seen order).

    The catalog path in *spec* resolves against *fixture_dir* (the task file's
    directory when run from the command line).
    """
    spec = spec or load_eval()
    selections = route_all(spec, fixture_dir)
    tasks = spec["tasks"]
    splits = list(dict.fromkeys(str(t.get("split", "all")) for t in tasks))
    result = {"all": compute_metrics(tasks, selections)}
    for split in splits:
        if split != "all":
            result[split] = compute_metrics(
                [t for t in tasks if str(t.get("split", "all")) == split], selections
            )
    return result


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure Factory route precision and recall on the fixed fixture."
    )
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument(
        "--tasks",
        type=Path,
        default=EVAL_PATH,
        help=(
            "task file in the routing_eval.json format; its catalog.path resolves "
            "against the file's directory unless --catalog-dir is given"
        ),
    )
    parser.add_argument(
        "--catalog-dir",
        type=Path,
        default=None,
        help="directory that catalog.path resolves against (default: the task file's directory)",
    )
    args = parser.parse_args(argv)
    task_path = args.tasks.resolve()
    spec = load_eval(task_path)
    result = evaluate(spec, (args.catalog_dir or task_path.parent).resolve())
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    for row in result["all"]["rows"]:
        print(
            f"{row['id']} [{row['split']:7}] selected={row['selected']} "
            f"irrelevant={row['irrelevant']} missed={row['missed']}"
        )
    keys = [k for k in result["all"] if k != "rows"]
    splits = list(result)
    print()
    print(f"{'metric':28} " + " ".join(f"{s:>10}" for s in splits))
    for key in keys:
        print(f"{key:28} " + " ".join(f"{_fmt(result[s][key]):>10}" for s in splits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
