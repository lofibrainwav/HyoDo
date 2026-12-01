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


def _unglossed_korean_prompt() -> str:
    # A Korean prompt with no term the router's Korean glossary knows (task k12 of the
    # verifier's Korean set: summarize the meeting notes in three lines; read from the
    # fixture so this public file stays English). The catalog metadata is English, so
    # lexical relevance cannot be observed. Fixture task t29 itself used to play this
    # role; the glossary now compares it (see test_factory_routing_korean.py).
    path = FIXTURE_DIR / "routing_eval_korean_verifier.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    prompt = next(t["task"] for t in spec["tasks"] if t["id"] == "k12")
    assert not prompt.isascii()
    return prompt


@pytest.mark.parametrize(
    "prompt", [_unglossed_korean_prompt(), "do it", "please just do this for me"]
)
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
    prompt = f"{_unglossed_korean_prompt()} superpowers/test-driven-development"
    plan = factory.route_skills_for_task(workspace, prompt)
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == ["superpowers/test-driven-development"]


def test_route_cli_says_plainly_when_relevance_was_not_measured(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert factory.main(["--root", str(workspace), "route", _unglossed_korean_prompt()]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["selected_skills"] == []
    assert "relevance was not measured" in captured.err
    assert "no skill was selected" in captured.err


_KNOWN_PARAPHRASE_MISSES = {
    "r5": (
        "Known miss: 'verify the skills work' shares 'verify', 'skills' and 'work' "
        "with writing-skills' own description ('verifying skills work before "
        "deployment'), so lexical overlap selects it. Recorded, not tuned away. r1-r5 "
        "were visible while rounds 2-3 were tuned, so they are a regression set, not "
        "a held-out one. strict=True flags it if this starts passing."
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
        # Round 3: no over-stripping of short stems.
        (("comment", "comments", "commenting"), True),
        (("comment", "com"), False),
        (("close", "closing", "closed"), True),
        (("close", "clo"), False),
        (("page", "pages"), True),
        (("page", "pag"), False),
        (("figure", "fig"), False),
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


def test_contraction_fragments_are_not_task_terms() -> None:
    if str(FACTORY_DIR) not in sys.path:
        sys.path.insert(0, str(FACTORY_DIR))
    from factory.router import _relevance_terms

    assert _relevance_terms("we're done and they'll ship; we've merged") == (
        _relevance_terms("ship merged")
    )


def _seen_union() -> list[dict[str, Any]]:
    """Seen development tasks: the 20 design tasks plus the reviewer's fresh 10."""
    main = json.loads((FIXTURE_DIR / "routing_eval.json").read_text(encoding="utf-8"))
    fresh = json.loads((FIXTURE_DIR / "routing_eval_fresh_review.json").read_text(encoding="utf-8"))
    return [t for t in main["tasks"] if t["split"] == "design"] + fresh["tasks"]


def _seen_metrics(routing_eval: Any) -> dict[str, Any]:
    tasks = _seen_union()
    spec = {"catalog": {"path": "catalog/superpowers", "module_id": "superpowers"}}
    selections = routing_eval.route_all({**spec, "tasks": tasks}, FIXTURE_DIR)
    return routing_eval.compute_metrics(tasks, selections)


def test_seen_tasks_reach_recall_target_and_only_unreachable_tasks_are_empty(
    routing_eval: Any,
) -> None:
    """Round 3 (seen union: design 20 + fresh 10). Round 2 was P 0.821 / R 0.625 with 7
    non-negative tasks empty. Floors below are what round 3 achieved, not the target."""
    metrics = _seen_metrics(routing_eval)
    assert metrics["micro_recall"] >= 0.75
    assert metrics["micro_precision"] >= 0.70
    empty_with_expected = sorted(
        r["id"] for r in metrics["rows"] if not r["selected"] and r["expected"]
    )
    # Each of these shares no metadata word with its expected skill. t29 (Korean) left
    # this list when the Korean glossary began comparing it.
    assert empty_with_expected == ["f01", "f03", "t02"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Round 3 target not met: seen-union micro precision is 0.725, not >= 0.75. "
        "Remaining irrelevant picks come from words shared lexically but not "
        "semantically (e.g. 'agents' -> dispatching-parallel-agents, 'test' -> "
        "test-driven-development)."
    ),
)
def test_seen_tasks_meet_precision_target(routing_eval: Any) -> None:
    assert _seen_metrics(routing_eval)["micro_precision"] >= 0.75


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "we're done with the auth refactor and CI is green; wrap up the branch and open "
            "a pull request",
            {"finishing-a-development-branch"},
        ),
        (
            "the nightly job is flaky; diagnose it, add a regression test, and prove the fix "
            "works before closing the ticket",
            {"systematic-debugging", "verification-before-completion"},
        ),
        (
            "get a second pair of eyes on my changes before I merge them to main",
            {"requesting-code-review"},
        ),
    ],
)
def test_clear_tasks_round_2_left_empty_now_reach_their_skills(
    factory: Any, workspace: Path, prompt: str, expected: set[str]
) -> None:
    """Fresh f04, f09 and f10 returned nothing in round 2."""
    plan = factory.route_skills_for_task(workspace, prompt)
    assert expected <= set(_short(plan))


F09 = (
    "the nightly job is flaky; diagnose it, add a regression test, and prove the fix "
    "works before closing the ticket"
)


def test_known_regression_f09_misses_test_driven_development(factory: Any, workspace: Path) -> None:
    """Known regression since round 2 (dd33f73): round 1 (4df3f15) selected
    test-driven-development for fresh f09. Its only shared word, "test", also occurs in
    two other skills' metadata, so it is neither two pieces of evidence nor distinctive.
    This asserts the known condition; if it starts passing, update the test and laneC."""
    plan = factory.route_skills_for_task(workspace, F09)
    assert "superpowers/test-driven-development" not in plan["selected_skills"]
    assert any(
        entry.startswith("relevance_below_threshold:superpowers/test-driven-development(")
        or entry.startswith("relevance_too_few_terms:superpowers/test-driven-development(")
        for entry in plan["relevance"]["skipped"]
    )


def test_f09_selects_no_irrelevant_skill(factory: Any, workspace: Path) -> None:
    """f09 expects systematic-debugging, test-driven-development and
    verification-before-completion; round 3 also picked dispatching-parallel-agents via
    "works" (review item 1)."""
    selected = set(_short(factory.route_skills_for_task(workspace, F09)))
    assert selected <= {
        "systematic-debugging",
        "test-driven-development",
        "verification-before-completion",
    }


# --- Round 3 code review fixes ----------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    ["this works on my machine", "the tests are working now, start the release"],
)
def test_inflected_filler_words_select_nothing(factory: Any, workspace: Path, prompt: str) -> None:
    """Review item 1: stop words are filtered on the stemmed form, so "works" /
    "working" no longer reach dispatching-parallel-agents' "worked on" clause."""
    assert factory.route_skills_for_task(workspace, prompt)["selected_skills"] == []


def _drop_category_declared(repo: Path) -> None:
    lock = repo / ".hyodo" / "factory" / "lock.json"
    data = json.loads(lock.read_text(encoding="utf-8"))
    for mod in data["modules"].values():
        for unit in mod["skills"].values():
            unit.pop("category_declared", None)
    lock.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def test_lock_without_category_declared_is_reported_unknown_until_update(
    factory: Any, tmp_path: Path
) -> None:
    """Review item 2: an older lock file must not silently drop declared categories."""
    repo = tmp_path / "ws"
    repo.mkdir()
    mod = tmp_path / "lint"
    _write_skill(mod, "lint-guard", "name: lint-guard\ncategory: quality\ndescription: Lint guard.")
    factory.add_module(repo, mod, module_id="checks")
    _drop_category_declared(repo)

    unit = factory.load_registry_state(repo)["checks"].skills["checks/lint-guard"]
    assert unit.category_declared is None
    before = factory.route_skills_for_task(repo, "review the lint style")
    assert before["relevance"]["category_declaration_unknown"] == ["checks/lint-guard"]
    assert any(
        w.startswith("category_declaration_unobserved:checks/lint-guard")
        for w in factory.doctor(repo)["warnings"]
    )

    factory.update_module(repo, "checks")
    unit = factory.load_registry_state(repo)["checks"].skills["checks/lint-guard"]
    assert unit.category_declared is True
    after = factory.route_skills_for_task(repo, "review the lint style")
    assert after["relevance"]["category_declaration_unknown"] == []
    assert not any(
        w.startswith("category_declaration_unobserved:") for w in factory.doctor(repo)["warnings"]
    )
    # The declared category ("review" names quality) counts again after update.
    gain = (
        after["relevance"]["scores"]["checks/lint-guard"]
        - before["relevance"]["scores"]["checks/lint-guard"]
    )
    assert gain == pytest.approx(1.0)


def test_declared_category_selected_lists_only_skills_actually_selected(
    factory: Any, tmp_path: Path
) -> None:
    """Review item 3: a candidate dropped later (here by a conflict) is not reported."""
    repo = tmp_path / "ws"
    repo.mkdir()
    mod = tmp_path / "mod"
    _write_skill(mod, "alpha", "name: alpha\ncategory: security\ndescription: A.")
    _write_skill(
        mod,
        "beta",
        "name: beta\ncategory: security\nconflicts_with: [mod/alpha]\ndescription: B.",
    )
    factory.add_module(repo, mod, module_id="mod")
    plan = factory.route_skills_for_task(repo, _unglossed_korean_prompt() + " \ubcf4\uc548")
    assert plan["relevance"]["state"] == "UNOBSERVED"
    selected = set(plan["selected_skills"])
    reported = {e.split("(", 1)[0] for e in plan["relevance"]["declared_category_selected"]}
    assert reported == selected
    assert len(selected) == 1


def test_use_when_clause_ends_at_the_sentence_and_ignores_negation() -> None:
    """Review item 5."""
    if str(FACTORY_DIR) not in sys.path:
        sys.path.insert(0, str(FACTORY_DIR))
    from factory.router import _relevance_terms, _use_when_terms

    terms = _use_when_terms(
        "Do not use when writing docs. Use when debugging flaky builds. Deploys are out of scope."
    )
    assert terms == _relevance_terms("debugging flaky builds")


def test_module_name_mention_does_not_outrank_by_substring(factory: Any, tmp_path: Path) -> None:
    """Review item 6: ranking uses the exact-pin rule, not substring mentions."""
    repo = tmp_path / "ws"
    repo.mkdir()
    for module in ("alpha", "beta"):
        _write_skill(
            tmp_path / module,
            "tdd",
            "name: tdd\ndescription: Test-driven development workflow.",
        )
        factory.add_module(repo, tmp_path / module, module_id=module)
    plan = factory.route_skills_for_task(repo, "beta test-driven workflow")
    assert plan["slot_winners"]["engineering:tdd"] == "alpha/tdd"


def test_route_reason_matches_exact_skill_ids() -> None:
    """Review item 7: mod/a must not borrow mod/ab's reason."""
    if str(FACTORY_DIR) not in sys.path:
        sys.path.insert(0, str(FACTORY_DIR))
    from factory.router import _route_reason

    plan = {
        "selected_skills": [],
        "relevance": {
            "state": "OBSERVED",
            "skipped": ["relevance_too_few_terms:mod/ab(score=2.0)"],
        },
        "deduplicated_skills": ["redundant_slot_skipped:mod/abc(slot=x,winner=mod/z)"],
        "conflicts_skipped": ["conflict_avoided:mod/ab<->mod/z"],
    }
    assert _route_reason(plan, "mod/a") == "relevance_no_overlap"
    assert _route_reason(plan, "mod/ab").startswith("relevance_too_few_terms:mod/ab(")
    assert _route_reason(plan, "mod/abc").startswith("redundant_slot_skipped:mod/abc(")
    # mod/z won the slot and the conflict: it was not skipped by either entry.
    assert _route_reason(plan, "mod/z") == "relevance_no_overlap"


def test_text_of_an_exact_pin_is_not_relevance_evidence(factory: Any, workspace: Path) -> None:
    """Review item 8: "superpowers" in a pinned id must not select using-superpowers."""
    plan = factory.route_skills_for_task(
        workspace, "use superpowers/writing-plans for the search feature"
    )
    assert "superpowers/writing-plans" in plan["selected_skills"]
    assert "superpowers/using-superpowers" not in plan["selected_skills"]
    assert "superpowers/using-superpowers" not in plan["relevance"]["scores"]


def test_unobserved_plan_does_not_report_unapplied_thresholds(
    factory: Any, workspace: Path
) -> None:
    """Review item 9."""
    relevance = factory.route_skills_for_task(workspace, "do it")["relevance"]
    assert relevance["state"] == "UNOBSERVED"
    assert relevance["threshold"] is None
    assert relevance["cutoff"] is None
    assert relevance["min_terms"] is None
    assert "best_ratio" not in relevance
    assert "--profile" in relevance["note"]
