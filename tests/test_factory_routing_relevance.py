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
    # Wording is this test's own (not an evaluation-set task): it exercises the
    # slot rule, not the relevance thresholds. Both skills land in the coarse
    # `engineering:plan` slot but share no name term, so both must survive.
    plan = factory.route_skills_for_task(
        workspace,
        "write the plan for this multi-step task, then set up an isolated git worktree",
    )
    selected = set(_short(plan))
    assert {"writing-plans", "using-git-worktrees"} <= selected
    assert plan["slot_winners"]["engineering:plan"] in {
        "superpowers/writing-plans",
        "superpowers/using-git-worktrees",
    }


def test_broad_task_selection_is_capped(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(
        workspace,
        "implement a rate limiter feature end to end: plan it, build it test-first, "
        "get it reviewed, and finish the branch",
    )
    assert 0 < len(plan["selected_skills"]) <= plan["relevance"]["max_selected"]


def _t29_prompt() -> str:
    # Fixture task t29 is a Korean prompt (kept as JSON escapes so this public file
    # stays English). The catalog metadata is English, so lexical relevance cannot
    # be observed.
    spec = json.loads((FIXTURE_DIR / "routing_eval.json").read_text(encoding="utf-8"))
    prompt = next(t["task"] for t in spec["tasks"] if t["id"] == "t29")
    assert not prompt.isascii()
    return prompt


@pytest.mark.parametrize("prompt", [_t29_prompt(), "do it", "please just do this for me"])
def test_unobserved_relevance_selects_nothing_unscored(
    factory: Any, workspace: Path, prompt: str
) -> None:
    """Never present unscored skills as selected (review finding 3)."""
    plan = factory.route_skills_for_task(workspace, prompt)
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == []
    assert "not measured" in plan["relevance"]["note"]


def test_unobserved_relevance_still_honors_an_explicit_skill_id(
    factory: Any, workspace: Path
) -> None:
    prompt = f"{_t29_prompt()} superpowers/test-driven-development"
    plan = factory.route_skills_for_task(workspace, prompt)
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == ["superpowers/test-driven-development"]


def test_route_cli_says_plainly_when_relevance_was_not_measured(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert factory.main(["--root", str(workspace), "route", _t29_prompt()]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["selected_skills"] == []
    assert "relevance was not measured" in captured.err
    assert "no skill was selected" in captured.err


_KNOWN_PARAPHRASE_MISSES = {
    "r5": (
        "Known miss: 'verify the skills work' shares 'verify', 'skills' and 'work' "
        "with writing-skills' own description ('verifying skills work before "
        "deployment'), so lexical overlap selects it. Recorded, not tuned: r1-r5 are "
        "a held-out regression set. strict=True flags it if this starts passing."
    )
}


def _paraphrases() -> list[Any]:
    path = FIXTURE_DIR / "routing_regression_686_paraphrases.json"
    tasks = json.loads(path.read_text(encoding="utf-8"))["tasks"]
    return [
        pytest.param(
            t,
            id=t["id"],
            marks=[pytest.mark.xfail(strict=True, reason=_KNOWN_PARAPHRASE_MISSES[t["id"]])]
            if t["id"] in _KNOWN_PARAPHRASE_MISSES
            else [],
        )
        for t in tasks
    ]


@pytest.mark.parametrize("task", _paraphrases())
def test_issue_686_paraphrases_select_only_relevant_skills(
    factory: Any, workspace: Path, task: dict[str, Any]
) -> None:
    """Review finding 1: the #686 fix must survive rephrasing."""
    plan = factory.route_skills_for_task(workspace, task["task"])
    selected = set(_short(plan))
    assert set(task["expected"]) <= selected
    assert selected <= set(task["expected"]) | set(task["acceptable"])


def _write_skill(root: Path, name: str, frontmatter: str) -> None:
    sdir = root / "skills" / name
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n# {name}\n", encoding="utf-8")


def test_only_an_author_declared_category_counts_as_relevance_evidence(
    factory: Any, tmp_path: Path
) -> None:
    """Review finding 2: an adapter-guessed category is not evidence."""
    repo = tmp_path / "ws"
    repo.mkdir()
    mod = tmp_path / "mod"
    _write_skill(
        mod, "declared", "name: declared\ncategory: engineering\ndescription: Parser helper."
    )
    _write_skill(mod, "guessed", "name: guessed\ndescription: Parser helper.")
    factory.add_module(repo, mod, module_id="mod")
    units = factory.load_registry_state(repo)["mod"].skills
    assert units["mod/guessed"].category == "engineering"  # inferred by the adapter
    assert units["mod/declared"].category_declared is True
    assert units["mod/guessed"].category_declared is False
    scores = factory.route_skills_for_task(repo, "implement the parser")["relevance"]["scores"]
    assert scores["mod/declared"] > scores["mod/guessed"]
    assert scores["mod/declared"] - scores["mod/guessed"] == pytest.approx(1.0)


def test_only_an_exact_skill_id_or_full_hyphenated_name_pins_a_skill(
    factory: Any, tmp_path: Path
) -> None:
    """Review finding 4: ordinary words and shared name parts do not pin."""
    repo = tmp_path / "ws"
    repo.mkdir()
    factory.add_module(repo, CATALOG, module_id="superpowers")
    extra = tmp_path / "notes"
    _write_skill(extra, "review", "name: review\ndescription: Release notes for marketing.")
    factory.add_module(repo, extra, module_id="notes")

    def pinned(prompt: str) -> list[str]:
        return factory.route_skills_for_task(repo, prompt)["relevance"]["pinned"]

    assert pinned("review the login fix before merging") == []
    assert pinned("use superpowers for this bugfix") == []
    assert pinned("use test-driven-development for this bugfix") == [
        "superpowers/test-driven-development"
    ]
    assert pinned("run superpowers/using-superpowers first") == ["superpowers/using-superpowers"]


@pytest.mark.parametrize(
    ("words", "same"),
    [
        (("implement", "implementation", "implementing"), True),
        (("verify", "verification", "verifying", "verifier", "verifies"), True),
        (("merge", "merging"), True),
        (("plan", "plans", "planning"), True),
        (("test", "tests", "testing"), True),
        (("debug", "debugging"), True),
        (("fail", "fails", "failing", "failure"), True),
        (("plan", "planet"), False),
        (("test", "testament"), False),
        (("feature", "features"), True),
    ],
)
def test_relevance_stem_groups_inflections_without_prefix_collisions(
    words: tuple[str, ...], same: bool
) -> None:
    if str(FACTORY_DIR) not in sys.path:
        sys.path.insert(0, str(FACTORY_DIR))
    from factory.router import _relevance_stem

    stems = {_relevance_stem(w) for w in words}
    assert (len(stems) == 1) is same


def test_gaps_reports_why_a_category_matched_skill_was_not_routed(
    factory: Any, workspace: Path
) -> None:
    """Review finding 7: `gaps` must show relevance drops, not only category scope."""
    report = factory.analyze_capability_gaps(workspace, ISSUE_686_TASK)
    assert report["relevance"]["state"] == "OBSERVED"
    writing_skills = report["skill_assessments"]["superpowers/writing-skills"]
    assert writing_skills["selected_for_task"] is False
    assert writing_skills["route_reason"].startswith("relevance_")
    tdd = report["skill_assessments"]["superpowers/test-driven-development"]
    assert tdd["route_reason"] == "selected"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Known miss (review finding 5): on t26 'plan it, build it test-first, get it "
        "reviewed, and finish the branch' lexical overlap does not reach writing-plans "
        "and requesting-code-review. strict=True flags it if this starts passing."
    ),
)
def test_known_miss_t26_broad_task_reaches_every_expected_skill(
    factory: Any, workspace: Path
) -> None:
    plan = factory.route_skills_for_task(
        workspace,
        "implement a rate limiter feature end to end: plan it, build it test-first, "
        "get it reviewed, and finish the branch",
    )
    assert {"writing-plans", "requesting-code-review"} <= set(_short(plan))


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


def test_profile_categories_count_only_for_author_declared_categories(
    factory: Any, tmp_path: Path
) -> None:
    """Review finding 6: a profile's active_categories are caller intent, never a guess."""
    repo = tmp_path / "ws"
    repo.mkdir()
    mod = tmp_path / "mod"
    _write_skill(
        mod, "palette", "name: palette\ncategory: design\ndescription: Color palette tokens."
    )
    _write_skill(mod, "tokens", "name: tokens\ndescription: Design tokens and color palette.")
    factory.add_module(repo, mod, module_id="mod")
    units = factory.load_registry_state(repo)["mod"].skills
    assert units["mod/tokens"].category == "design"  # guessed from "design" in its description
    assert units["mod/tokens"].category_declared is False

    plain = factory.route_skills_for_task(repo, "update the color tokens")
    with_profile = factory.route_skills_for_task(
        repo, "update the color tokens", profile_name="design"
    )
    scores, profiled = plain["relevance"]["scores"], with_profile["relevance"]["scores"]
    assert profiled["mod/palette"] - scores["mod/palette"] == pytest.approx(1.0)
    assert profiled["mod/tokens"] == scores["mod/tokens"]
