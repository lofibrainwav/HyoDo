"""Factory `route` for Korean and mixed Korean+English tasks (#686).

The skill metadata in a catalog is usually English, so a Korean task used to share
no word with it and `route` selected nothing. A small, documented glossary of
general developer vocabulary (`factory.router._KO_GLOSSARY`) adds the English
words of the Korean terms it recognizes, and the task then goes through the same
measured relevance check (floors, evidence rules, cap) as an English task.

The Korean and mixed task sets in `tests/fixtures/factory_routing/` were written and
labeled by an independent verifier before any router change; their labels are the
yardstick. The glossary was extended and pruned while looking at them, so metrics on
them are in-sample. The everyday-Korean negatives come from an independent reviewer.
Korean text in this file is written as escapes so it stays English.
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
KOREAN_SET = FIXTURE_DIR / "routing_eval_korean_verifier.json"
MIXED_SET = FIXTURE_DIR / "routing_eval_mixed_verifier.json"

# test + object particle, fix + polite request ending
KO_FIX_THE_TEST = "\ud14c\uc2a4\ud2b8\ub97c \uace0\uccd0 \uc8fc\uc138\uc694"
# "program": contains the syllables of "log" in the middle of the word
KO_PROGRAM = "\ud504\ub85c\uadf8\ub7a8"
# Korean words used below, written as escapes so this file stays English.
KO_WORDS = {
    "MERGE_SOON": "\uba38\uc9c0\uc54a\uc544",
    "DONGJAK_GU": "\ub3d9\uc791\uad6c",
    "SPEC_RESUME": "\uc2a4\ud399",
    "QUARANTINE": "\uaca9\ub9ac",
    "LEAD_DRIVE": "\uc8fc\ub3c4",
    "SYSTEMATIC": "\uccb4\uacc4\uc801",
    "TIDY_UP": "\uc815\ub9ac",
    "MODIFY": "\uc218\uc815",
    "REVIEW_CONTRACT": "\uc774 \uacc4\uc57d\uc11c \uc870\ud56d\uc744 \uac80\ud1a0\ud574 \uc8fc\uc138\uc694",
}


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


@pytest.fixture(scope="module")
def router() -> Any:
    _load("hyodo_factory", FACTORY_DIR / "hyodo_factory.py")
    import factory.router as router_module

    return router_module


@pytest.fixture
def workspace(tmp_path: Path, factory: Any) -> Path:
    repo = tmp_path / "workspace"
    repo.mkdir()
    factory.add_module(repo, CATALOG, module_id="superpowers")
    return repo


def _task(path: Path, task_id: str) -> str:
    spec = json.loads(path.read_text(encoding="utf-8"))
    return next(t["task"] for t in spec["tasks"] if t["id"] == task_id)


def _write_skill(root: Path, name: str, frontmatter: str) -> None:
    sdir = root / "skills" / name
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n# {name}\n", encoding="utf-8")


# --- glossary -------------------------------------------------------------------------


def test_glossary_keeps_one_place_and_only_multi_syllable_keys(router: Any) -> None:
    glossary = router._KO_GLOSSARY
    assert 0 < len(glossary) <= 100, "keep the glossary small"
    for key, english in glossary.items():
        assert len(key) >= 2, key
        assert all("\uac00" <= ch <= "\ud7a3" for ch in key), key
        assert english.isascii()
        assert english == english.lower()


def test_glossary_ignores_particles_and_endings(router: Any) -> None:
    assert router._glossary_matches(KO_FIX_THE_TEST) == [
        ("\ud14c\uc2a4\ud2b8", "test"),
        ("\uace0\uccd0", "fix"),
    ]


def test_glossary_matches_only_at_the_start_of_a_word(router: Any) -> None:
    """A term inside an unrelated word ("program" contains "log") is not a match."""
    assert router._glossary_matches(KO_PROGRAM) == []


def test_glossary_adds_nothing_to_an_english_task(router: Any) -> None:
    assert router._glossary_matches("write a failing test first, then fix the bug") == []


def test_plan_reports_the_glossary_terms_it_used(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, _task(KOREAN_SET, "k01"))
    relevance = plan["relevance"]
    assert relevance["state"] == "OBSERVED"
    assert {"error", "fix", "cause"} <= set(relevance["glossary_terms"].values())


# --- measured on the verifier's sets -------------------------------------------------


def _metrics(routing_eval: Any, path: Path) -> dict[str, Any]:
    spec = json.loads(path.read_text(encoding="utf-8"))
    return routing_eval.evaluate(spec, FIXTURE_DIR)["all"]


def test_korean_tasks_select_specific_skills(routing_eval: Any) -> None:
    """At a13d4e6 every Korean task selected nothing (recall 0.000). The glossary
    reached P 0.650 / R 0.818 here. These numbers are in-sample: the glossary was
    extended and pruned while looking at this set. The floors guard against
    regression; they are not a target and say nothing about unseen Korean tasks."""
    metrics = _metrics(routing_eval, KOREAN_SET)
    assert metrics["micro_recall"] >= 0.80
    assert metrics["micro_precision"] >= 0.60
    # The two negative tasks (lunch menu, meeting summary) stay empty.
    assert metrics["negative_tasks_clean"] == metrics["negative_tasks"] == 2
    assert metrics["avg_selected_per_task"] <= 2.0


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Target not met: Korean-set micro precision is 0.650 (in-sample), not >= "
        "0.70. The irrelevant picks are the lexical-overlap misses the English sets "
        "show too (e.g. 'agent' -> dispatching-parallel-agents, as in English task "
        "t05); no glossary entry was added to hide them."
    ),
)
def test_korean_tasks_meet_precision_target(routing_eval: Any) -> None:
    assert _metrics(routing_eval, KOREAN_SET)["micro_precision"] >= 0.70


def test_mixed_tasks_select_specific_skills(routing_eval: Any) -> None:
    """At a13d4e6 six of ten mixed tasks selected nothing (recall 0.455). Now
    P 0.818 / R 0.727, in-sample."""
    metrics = _metrics(routing_eval, MIXED_SET)
    assert metrics["micro_recall"] >= 0.70
    assert metrics["micro_precision"] >= 0.70


def test_korean_task_goes_through_the_measured_path_with_its_cap(
    factory: Any, workspace: Path
) -> None:
    plan = factory.route_skills_for_task(workspace, _task(KOREAN_SET, "k04"))
    relevance = plan["relevance"]
    assert relevance["state"] == "OBSERVED"
    assert relevance["threshold"] is not None
    assert len(plan["selected_skills"]) <= relevance["max_selected"]


def test_korean_task_without_glossary_terms_stays_unobserved(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, _task(KOREAN_SET, "k12"))
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == []


# --- the stderr notice -----------------------------------------------------------------


def test_notice_explains_an_unobserved_korean_task(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert factory.main(["--root", str(workspace), "route", _task(KOREAN_SET, "k12")]) == 0
    err = capsys.readouterr().err
    assert "relevance was not measured" in err
    assert "no skill was selected" in err
    assert "English" in err
    assert "category:" in err
    assert "--profile" in err
    # The old notice claimed this about every such task, often falsely.
    assert "has no words comparable" not in err
    # Korean words are not filler: the reason is that they cannot be compared.
    assert "no content words" not in err
    assert "of 6 words" in err


def test_notice_is_printed_when_a_measured_route_selects_nothing(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An OBSERVED empty result used to print nothing at all."""
    # English negative task t19 of routing_eval.json.
    prompt = "translate the README into Spanish"
    assert factory.main(["--root", str(workspace), "route", prompt]) == 0
    captured = capsys.readouterr()
    plan = json.loads(captured.out)
    assert plan["relevance"]["state"] == "OBSERVED"
    assert plan["selected_skills"] == []
    assert "no skill was selected" in captured.err
    assert "relevance check" in captured.err
    assert "category:" in captured.err
    assert "--profile" in captured.err


def test_no_notice_when_a_measured_route_selects_skills(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert factory.main(["--root", str(workspace), "route", _task(KOREAN_SET, "k01")]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["selected_skills"]
    assert captured.err == ""


# --- invalid `category:` values --------------------------------------------------------


def test_add_warns_about_an_invalid_category_and_lists_valid_ones(
    factory: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mod = tmp_path / "mod"
    _write_skill(mod, "alpha", "name: alpha\ncategory: testing\ndescription: A.")
    _write_skill(mod, "beta", "name: beta\ncategory: quality\ndescription: B.")
    repo = tmp_path / "ws"
    repo.mkdir()
    assert factory.main(["--root", str(repo), "add", str(mod), "--id", "mod"]) == 0
    err = capsys.readouterr().err
    assert "mod/alpha" in err
    assert "'testing'" in err
    assert "quality" in err
    assert "engineering" in err
    assert "mod/beta" not in err


def test_readme_lists_the_valid_categories(router: Any) -> None:
    from factory.contracts import SKILL_CATEGORIES

    readme = (FACTORY_DIR / "README.md").read_text(encoding="utf-8")
    for category in SKILL_CATEGORIES:
        assert f"`{category}`" in readme, category


# --- review of a4d4c2b: everyday Korean, wrong meanings, gates -------------------------

EVERYDAY_SET = FIXTURE_DIR / "routing_eval_korean_everyday_negatives.json"


def test_everyday_korean_selects_nothing_its_english_equivalent_would_not(
    routing_eval: Any,
) -> None:
    """Sixteen non-developer prompts from an independent reviewer. At a4d4c2b ten of
    them selected skills (0 at a13d4e6). A task may select only what its English
    translation, recorded in the fixture, also selects."""
    spec = json.loads(EVERYDAY_SET.read_text(encoding="utf-8"))
    korean = routing_eval.route_all(spec, FIXTURE_DIR)
    english_spec = {**spec, "tasks": [{**t, "task": t["english"]} for t in spec["tasks"]]}
    english = routing_eval.route_all(english_spec, FIXTURE_DIR)
    extra = {tid: sorted(set(chosen) - set(english[tid])) for tid, chosen in korean.items()}
    assert {tid: picks for tid, picks in extra.items() if picks} == {}


@pytest.mark.parametrize(
    "word",
    [
        "MERGE_SOON",  # "soon": starts with the syllables of "merge"
        "DONGJAK_GU",  # a Seoul district: starts with "behavior"
        "SPEC_RESUME",  # "specs" as on a resume
        "QUARANTINE",  # "quarantine", not process isolation
        "LEAD_DRIVE",  # "lead/drive": only served a skill name (test-driven)
        "SYSTEMATIC",  # "systematic": only served a skill name
        "TIDY_UP",  # "tidy up/organize": the everyday meaning dominates
    ],
)
def test_glossary_has_no_misleading_or_skill_name_only_terms(router: Any, word: str) -> None:
    assert router._glossary_matches(KO_WORDS[word]) == []


def test_modify_is_not_translated_as_fix(router: Any) -> None:
    assert router._glossary_matches(KO_WORDS["MODIFY"]) == [(KO_WORDS["MODIFY"], "modify")]


def test_glossary_gate_has_its_own_constant(router: Any) -> None:
    assert router.RELEVANCE_GLOSSARY_MIN_TERMS == 2


def test_korean_task_with_only_general_terms_is_not_measured(factory: Any, workspace: Path) -> None:
    """Plan a weekend trip and carry it out: "plan" and "execute" are glossary terms,
    but not developer terms, so the task is not measured (and selects nothing)."""
    plan = factory.route_skills_for_task(workspace, _task(EVERYDAY_SET, "n01"))
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == []


def test_unmeasured_category_hits_come_from_the_task_text_only(
    factory: Any, tmp_path: Path
) -> None:
    """Review this contract clause: the glossary turns the Korean word for review into
    "review", which names the quality category. On the unmeasured path that English
    word must not name a category the Korean text itself does not."""
    mod = tmp_path / "mod"
    _write_skill(mod, "checker", "name: checker\ncategory: quality\ndescription: Q.")
    repo = tmp_path / "ws"
    repo.mkdir()
    factory.add_module(repo, mod, module_id="mod")
    plan = factory.route_skills_for_task(repo, KO_WORDS["REVIEW_CONTRACT"])
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == []


def test_notice_for_filler_says_there_are_no_content_words(
    factory: Any, workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert factory.main(["--root", str(workspace), "route", "do it"]) == 0
    err = capsys.readouterr().err
    assert "relevance was not measured" in err
    assert "no content words" in err
    assert "of 2 words" not in err
    # An English task is not told that the metadata is English.
    assert "usually English" not in err


@pytest.mark.parametrize(
    ("line", "shown"),
    [("category:", "is empty"), ("category: [quality]", "is a list (quality)")],
)
def test_category_warning_renders_empty_and_list_values_cleanly(
    factory: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    line: str,
    shown: str,
) -> None:
    mod = tmp_path / "mod"
    _write_skill(mod, "alpha", f"name: alpha\n{line}\ndescription: A.")
    repo = tmp_path / "ws"
    repo.mkdir()
    assert factory.main(["--root", str(repo), "add", str(mod), "--id", "mod"]) == 0
    err = capsys.readouterr().err
    assert f"mod/alpha: frontmatter category {shown}" in err
    assert "'[]'" not in err
    assert "\"['" not in err


# --- re-review of 6a78fde: collisions and ASCII evidence -------------------------

KO_BLOCKED = {
    "CRAFTSMAN_EXAM": "\uae30\ub2a5\uc0ac",
    "FUNCTIONAL_COSMETIC": "\uae30\ub2a5\uc131",
    "SHERIFF": "\ubcf4\uc548\uad00",
    "SAFETY_GOGGLES": "\ubcf4\uc548\uacbd",
    "BUILD_UP": "\ube4c\ub4dc\uc5c5",
    "ROGUELIKE": "\ub85c\uadf8\ub77c\uc774\ud06c",
    "DEVELOPMENT_RESTRICTED_ZONE": "\uac1c\ubc1c\uc81c\ud55c\uad6c\uc5ed",
    "CORDLESS": "\ucf54\ub4dc\ub9ac\uc2a4",
    "COMMITMENT": "\ucee4\ubc0b\uba3c\ud2b8",
    "STATEMENT": "\uba85\uc138\uc11c",
}
KO_KEPT = {
    "FEATURE_OBJ": ("\uae30\ub2a5\uc744", ["feature"]),
    "SECURITY_SUBJ": ("\ubcf4\uc548\uc774", ["security"]),
    "CODE_REVIEW": ("\ucf54\ub4dc\ub9ac\ubdf0", ["code", "review"]),
    "INDEPENDENT_ADJ": ("\ub3c5\ub9bd\uc801\uc778", ["independent"]),
    "FIX_AND": ("\uace0\uce58\uace0", ["fix"]),
    "BUILD_WITH": ("\ube4c\ub4dc\uc640", ["build"]),
    "TEST_PLURAL": ("\ud14c\uc2a4\ud2b8\ub4e4", ["test"]),
}
KO_PLAN_AND_RUN = (
    " \ud64d\ubcf4 \uacc4\ud68d\uc744 \uc138\uc6b0\uace0 \uc2e4\ud589\ud574 \uc8fc\uc138\uc694"
)
KO_CONFIRM = "\ud655\uc778"
KO_YEAR_SUFFIX = "\ub144"
KO_NEW_SKILL = "\uc0c8 skill \ub9cc\ub4e4\uc5b4\uc918: changelog \uc791\uc131\uc6a9"


@pytest.mark.parametrize("name", sorted(KO_BLOCKED))
def test_a_key_followed_by_more_word_syllables_is_not_a_match(router: Any, name: str) -> None:
    """Structural rule: a key of fewer than three syllables must be followed by a
    particle or ending, another key, or the end of the word; "craftsman exam" does
    not read as "feature", "sheriff" not as "security"."""
    assert [eng for _, eng in router._glossary_matches(KO_BLOCKED[name])] == []


@pytest.mark.parametrize("name", sorted(KO_KEPT))
def test_a_key_followed_by_a_particle_or_another_key_still_matches(router: Any, name: str) -> None:
    word, english = KO_KEPT[name]
    assert [eng for _, eng in router._glossary_matches(word)] == english


def test_confirm_word_reads_as_check(router: Any) -> None:
    assert [eng for _, eng in router._glossary_matches(KO_CONFIRM)] == ["check"]


@pytest.mark.parametrize("ascii_word", ["SNS", "KTX", "iPhone", "2025"])
def test_an_unrelated_ascii_word_does_not_make_everyday_korean_measurable(
    factory: Any, workspace: Path, ascii_word: str
) -> None:
    """An acronym, brand, or number is not software vocabulary of the catalog."""
    plan = factory.route_skills_for_task(workspace, ascii_word + KO_PLAN_AND_RUN)
    assert plan["relevance"]["state"] == "UNOBSERVED"
    assert plan["selected_skills"] == []


def test_digits_attached_to_korean_are_not_ascii_evidence(factory: Any, workspace: Path) -> None:
    plan = factory.route_skills_for_task(workspace, "2025" + KO_YEAR_SUFFIX + KO_PLAN_AND_RUN)
    assert plan["relevance"]["state"] == "UNOBSERVED"


def test_an_english_word_from_the_catalog_vocabulary_still_counts(
    factory: Any, workspace: Path
) -> None:
    """Mixed task m07 (new skill for writing changelogs): "skill" is a word of the
    catalog's own metadata, so the task is measured and selects writing-skills."""
    plan = factory.route_skills_for_task(workspace, KO_NEW_SKILL)
    assert plan["relevance"]["state"] == "OBSERVED"
    assert plan["selected_skills"] == ["superpowers/writing-skills"]
