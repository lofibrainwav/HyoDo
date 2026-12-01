"""Factory `route` selects skills by per-skill relevance, measured on a fixed set (#686).

The evaluation set and its catalog live in `tests/fixtures/factory_routing/`.
They were committed before the router's relevance check existed, so the labels
are the yardstick. The catalog mirrors the obra/superpowers skill names and
descriptions (MIT); routing never touches the network or an external registry.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FACTORY_DIR = REPO_ROOT / "examples" / "factory-loop"
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "factory_routing"
CATALOG = FIXTURE_DIR / "catalog" / "superpowers"

ISSUE_686_TASK = (
    "write a failing test first, then implement the fix and verify before claiming done"
)


def _load(name: str, path: Path) -> Any:
    if str(FACTORY_DIR) not in sys.path:
        sys.path.insert(0, str(FACTORY_DIR))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def factory() -> Any:
    return _load("hyodo_factory", FACTORY_DIR / "hyodo_factory.py")


@pytest.fixture(scope="module")
def routing_eval() -> Any:
    return _load("routing_eval", FACTORY_DIR / "routing_eval.py")


@pytest.fixture
def workspace(tmp_path: Path, factory: Any) -> Path:
    repo = tmp_path / "workspace"
    repo.mkdir()
    factory.add_module(repo, CATALOG, module_id="superpowers")
    return repo


def _short(plan: dict[str, Any]) -> list[str]:
    return [sid.removeprefix("superpowers/") for sid in plan["selected_skills"]]


def test_issue_686_selects_only_skills_relevant_to_the_task(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, ISSUE_686_TASK)
    selected = set(_short(plan))
    assert {"test-driven-development", "verification-before-completion"} <= selected
    assert selected <= {
        "test-driven-development",
        "verification-before-completion",
        "systematic-debugging",
    }
    for unrelated in ("writing-skills", "receiving-code-review", "requesting-code-review"):
        assert unrelated not in selected


def test_unrelated_task_selects_no_skills(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, "translate the README into Spanish")
    assert plan["selected_skills"] == []
    assert plan["relevance"]["state"] == "OBSERVED"


def test_route_plan_explains_relevance_and_what_it_dropped(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, ISSUE_686_TASK)
    relevance = plan["relevance"]
    assert relevance["state"] == "OBSERVED"
    assert isinstance(relevance["threshold"], (int, float))
    assert isinstance(relevance["max_selected"], int)
    scores = relevance["scores"]
    for sid in plan["selected_skills"]:
        assert scores[sid] >= relevance["threshold"]
    dropped = [e for e in relevance["skipped"] if ":superpowers/writing-skills(score=" in e]
    assert len(dropped) == 1
    assert dropped[0].startswith(("relevance_below_threshold:", "relevance_below_best_ratio:"))
    assert scores["superpowers/writing-skills"] < relevance["cutoff"]
    # Relevance is metadata-only: routing still discloses no skill body.
    assert plan["bodies_disclosed"] == 0


def test_relevance_routing_is_deterministic(factory: Any, workspace: Path) -> None:
    first = factory.route_skills_for_task(workspace, ISSUE_686_TASK)
    second = factory.route_skills_for_task(workspace, ISSUE_686_TASK)
    assert first["selected_skills"] == second["selected_skills"]
    assert first["relevance"] == second["relevance"]


def test_distinct_skills_of_one_module_are_not_collapsed_into_one_slot(
    factory: Any, workspace: Path
) -> None:
    plan = factory.route_skills_for_task(
        workspace,
        "write a migration plan for moving the database from MySQL to Postgres, "
        "then implement it in a separate worktree",
    )
    selected = set(_short(plan))
    assert {"writing-plans", "using-git-worktrees"} <= selected


def test_broad_task_selection_is_capped(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(
        workspace,
        "implement a rate limiter feature end to end: plan it, build it test-first, "
        "get it reviewed, and finish the branch",
    )
    assert 0 < len(plan["selected_skills"]) <= plan["relevance"]["max_selected"]


def test_non_english_prompt_reports_relevance_unobserved_and_keeps_category_routing(
    factory: Any, workspace: Path
) -> None:
    # Fixture task t29 is a Korean prompt (kept as JSON escapes so this public file
    # stays English). The catalog metadata is English, so lexical relevance cannot
    # be observed; routing must say so rather than silently returning nothing.
    spec = json.loads((FIXTURE_DIR / "routing_eval.json").read_text(encoding="utf-8"))
    prompt = next(t["task"] for t in spec["tasks"] if t["id"] == "t29")
    assert not prompt.isascii()
    plan = factory.route_skills_for_task(workspace, prompt)
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert "superpowers/test-driven-development" in plan["selected_skills"]


def test_fixed_evaluation_set_meets_precision_without_losing_recall(
    routing_eval: Any,
) -> None:
    """Targets set before implementation: baseline was P=0.235, R=0.750 (micro)."""
    result = routing_eval.evaluate()
    overall = result["all"]
    assert overall["tasks"] == 30
    assert overall["micro_precision"] >= 0.60
    assert overall["micro_recall"] >= 0.75
    assert overall["negative_tasks_clean"] >= 5


def test_evaluation_fixture_labels_only_name_catalog_skills() -> None:
    spec = json.loads((FIXTURE_DIR / "routing_eval.json").read_text(encoding="utf-8"))
    names = {p.parent.name for p in CATALOG.glob("skills/*/SKILL.md")}
    assert len(names) == 14
    ids = [t["id"] for t in spec["tasks"]]
    assert len(ids) == len(set(ids)) == 30
    for task in spec["tasks"]:
        assert set(task["expected"]) <= names
        assert set(task["acceptable"]) <= names
        assert not set(task["expected"]) & set(task["acceptable"])
        assert task["split"] == ("holdout" if int(task["id"][1:]) % 3 == 0 else "design")
