"""Factory `route` for Korean and mixed Korean+English tasks (#686).

The skill metadata in a catalog is usually English, so a Korean task used to share
no word with it and `route` selected nothing. A small, documented glossary of
general developer vocabulary (`factory.router._KO_GLOSSARY`) adds the English
words of the Korean terms it recognizes, and the task then goes through the same
measured relevance check (floors, evidence rules, cap) as an English task.

The Korean and mixed task sets in `tests/fixtures/factory_routing/` were written and
labeled by an independent verifier before any router change; their labels are the
yardstick. Korean text in this file is written as escapes so it stays English.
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
    reached P 0.619 / R 0.818; the floors below guard that, they are not a target."""
    metrics = _metrics(routing_eval, KOREAN_SET)
    assert metrics["micro_recall"] >= 0.80
    assert metrics["micro_precision"] >= 0.60
    # The two negative tasks (lunch menu, meeting summary) stay empty.
    assert metrics["negative_tasks_clean"] == metrics["negative_tasks"] == 2
    assert metrics["avg_selected_per_task"] <= 2.0


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Target not met: Korean-set micro precision is 0.619, not >= 0.70. The "
        "irrelevant picks are the lexical-overlap misses the English sets show too "
        "(e.g. 'agent' -> dispatching-parallel-agents, as in English task t05); the "
        "glossary is not tuned per task to hide them."
    ),
)
def test_korean_tasks_meet_precision_target(routing_eval: Any) -> None:
    assert _metrics(routing_eval, KOREAN_SET)["micro_precision"] >= 0.70


def test_mixed_tasks_select_specific_skills(routing_eval: Any) -> None:
    """At a13d4e6 six of ten mixed tasks selected nothing (recall 0.455)."""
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
