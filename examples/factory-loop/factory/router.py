"""Phase 2.4 — Natural Language Skill Router, Slot Deduplication & Progressive Disclosure.

Selects active skills from `.hyodo/factory/lock.json` based on natural-language
intent (Korean & English), host-configured Personal Taste rules, preflight
capability-gap / doctor health diagnostics, profile constraints (`minimal`,
`development`, `design`, `research`), and optional zero-authority evaluator
recommendations (e.g. `JEV`), without loading full `SKILL.md` bodies until
activation.
Enforces functional slot deduplication and task-scoped selective activation so
a large registry (the tests register 182 synthetic skills) never needs to be
enabled globally all at once. No count of real external repositories or skills
is verified by this code; any such number is UNOBSERVED here.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]
from typing import Any

from factory.contracts import (
    CAPABILITY_STATES,
    GAP_ROOT_CAUSES,
    HOST_TASTE_REL_PATH,
    ProfileSpec,
    SkillUnitSpec,
)
from factory.lifecycle import (
    EVIDENCE_AXIS_WARNING_PREFIXES,
    PROVENANCE_UNOBSERVED_PREFIXES,
    activate_selected_skills,
    collect_skill_source_digests,
    discover_skills,
    doctor,
)
from factory.registry import list_enabled_skills, load_registry_state
from hyodo.admission_observation import ADMISSION_OBSERVATIONS_RELATIVE_PATH
from hyodo.connector_contract import build_connector_contract
from hyodo.continuity import measure_continuity
from hyodo.host_promise_observation import load_host_promise_observation
from hyodo.orchestration_observation import read_orchestration_observations
from hyodo.policy_trust import SCOPE_POLICY_ASK, load_policy_trust

PROFILES_DIR = Path(__file__).resolve().parents[1] / "profiles"
TRUST_STATE_REL_PATH = Path(".hyodo") / "factory" / "trust_state.json"

_TASTE_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "over",
        "prefer",
        "avoid",
        "forbid",
        "only",
        "when",
        "rule",
        "explicit",
        "host",
        "from",
        "that",
        "this",
        "use",
    }
)

_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "orchestration": (
        "\uc624\ucf00\uc2a4\ud2b8\ub808\uc774\uc158",
        "\ub514\uc2a4\ud328\uce58",
        "\uc791\uc5c5\uc790",
        "\ubcd1\ub82c",
        "\uc870\uc728",
        "orchestrat",
        "dispatch",
        "multi-agent",
        "worker",
        "worktree",
        "task dag",
        "supervis",
        "fan out",
        "fan-out",
    ),
    "simplification": (
        "\uadfc\ubcf8 \uc6d0\uc778",
        "\ubd84\uc11d",
        "\uac10\uc0ac",
        "\ubcf5\uc7a1\uc131",
        "\ub9ac\ud329\ud130\ub9c1",
        "\ub2e8\uc21c\ud654",
        "root cause",
        "audit",
        "simplify",
        "yagni",
        "refactor",
        "improve",
        "ponytail",
    ),
    "engineering": (
        "\uad6c\ud604",
        "\uc218\uc815",
        "\ubc84\uadf8",
        "\uc124\uacc4",
        "\ud14c\uc2a4\ud2b8",
        "\uc694\uad6c\uc0ac\ud56d",
        "build",
        "fix",
        "tdd",
        "feature",
        "implement",
        "architect",
        "debug",
    ),
    "design": (
        "ui",
        "ux",
        "\ub514\uc790\uc778",
        "\ub808\uc774\uc544\uc6c3",
        "\ube0c\ub79c\ub4dc",
        "\ud1a0\ud070",
        "\ud314\ub808\ud2b8",
        "design",
        "taste",
        "layout",
        "brand",
        "typography",
        "unslop",
    ),
    "craft": (
        "\uc560\ub2c8\uba54\uc774\uc158",
        "\ubaa8\uc158",
        "\uc778\ud130\ub799\uc158",
        "\ucef4\ud3ec\ub10c\ud2b8",
        "\ud654\uba74",
        "animation",
        "motion",
        "interaction",
        "component",
        "frontend",
    ),
    "quality": (
        "\uac80\uc99d",
        "\ub9ac\ubdf0",
        "\ube0c\ub77c\uc6b0\uc800",
        "\ud488\uc9c8",
        "qa",
        "review",
        "verify",
        "browser",
        "impeccable",
        "gatekeep",
        "\uac1c\uc120",
    ),
    "security": (
        "\ubcf4\uc548",
        "\ucde8\uc57d\uc810",
        "\uad8c\ud55c",
        "\uac00\ub4dc",
        "security",
        "vulnerability",
        "guard",
        "audit",
    ),
    "knowledge": (
        "\uadf8\ub798\ud504",
        "\uad6c\uc870",
        "\uc774\ud574",
        "\uad00\uacc4",
        "graph",
        "graphify",
        "understand",
        "how",
        "why",
    ),
    "research": (
        "\ub9ac\uc11c\uce58",
        "\ud2b8\ub80c\ub4dc",
        "\ubc1c\uad74",
        "\ucc3e\uae30",
        "research",
        "find-skills",
        "discover",
        "trend",
        "last30days",
    ),
    "evaluation": (
        "\ud3c9\uac00",
        "\ubca4\uce58\ub9c8\ud06c",
        "\ube44\uad50",
        "eval",
        "jev",
        "interrogate",
        "benchmark",
    ),
}


# Korean developer vocabulary -> English (issue #686). Skill metadata is usually
# English, so a Korean task shared no word with it and `route` selected nothing.
# This glossary is the only place Korean is translated. It is not a translation
# service: a word it does not list stays invisible to the relevance check, and the
# plan reports which terms it used (`relevance.glossary_terms`).
#
# How it was built (be honest about it): a first list of general developer terms,
# then extended and pruned while looking at the Korean and mixed development sets
# in tests/fixtures/factory_routing/ (verifier sets) and at an independent
# reviewer's everyday-Korean negatives. Numbers measured on those sets are
# in-sample. Entries that served only a skill's name rather than the task's
# meaning were removed, as were words whose everyday meaning dominates or that
# start unrelated words (a district name, "soon", resume "specs", quarantine).
#
# Matching (`_glossary_matches`): a key must start a Korean word, or follow another
# key directly (compounds such as code + review). A key of fewer than three
# syllables must then be followed by the end of the word, another key, or a
# particle or ending (`_KO_CONTINUATIONS`: the object particle, "-hada" forms, ...),
# so "test" + object particle still reads as "test" but "craftsman exam" does not
# read as "feature" and "sheriff" does not read as "security". Verb stems
# (`_KO_VERB_STEMS`) are exempt because their endings vary. A key never matches
# inside an unrelated word ("program" contains the syllables of "log"), and
# `_KO_NOT_TERMS` lists the few words that still pass these rules but mean something
# else. Keys are at least two syllables; a verb whose stem changes when conjugated
# lists each stem form (fix: three forms). Keys are written as escapes because this
# public file stays English.
_KO_GLOSSARY: dict[str, str] = {
    "\ud14c\uc2a4\ud2b8": "test",
    "\ubc84\uadf8": "bug",
    "\uc624\ub958": "error",
    "\uc5d0\ub7ec": "error",
    "\uc608\uc678": "exception",
    "\uc2e4\ud328": "fail",
    "\ud1b5\uacfc": "pass",
    "\uace0\uce58": "fix",
    "\uace0\uccd0": "fix",
    "\uace0\ucce4": "fix",
    "\uc218\uc815": "modify",
    "\uc6d0\uc778": "cause",
    "\uadfc\ubcf8": "root",
    "\ub514\ubc84\uadf8": "debug",
    "\ub514\ubc84\uae45": "debug",
    "\ub9ac\ubdf0": "review",
    "\ub9ac\ubdf0\uc5b4": "reviewer",
    "\uac80\ud1a0": "review",
    "\ucf54\ub4dc": "code",
    "\uc694\uccad": "request",
    "\ud53c\ub4dc\ubc31": "feedback",
    "\ucf54\uba58\ud2b8": "comment",
    "\ub313\uae00": "comment",
    "\uc81c\uc548": "suggestion",
    "\ubc18\uc601": "apply",
    "\uacc4\ud68d": "plan",
    "\uae30\ud68d": "plan",
    "\uc2e4\ud589": "execute",
    "\uad6c\ud604": "implement",
    "\uae30\ub2a5": "feature",
    "\uc694\uad6c\uc0ac\ud56d": "requirements",
    "\uba85\uc138": "spec",
    "\uc124\uacc4": "design",
    "\ub514\uc790\uc778": "design",
    "\uc544\uc774\ub514\uc5b4": "idea",
    "\ube0c\ub808\uc778\uc2a4\ud1a0\ubc0d": "brainstorm",
    "\ube0c\ub79c\uce58": "branch",
    "\uba38\uc9c0": "merge",
    "\ubcd1\ud569": "merge",
    "\ucee4\ubc0b": "commit",
    "\ubc30\ud3ec": "deploy",
    "\uac80\uc99d": "verify",
    "\ud655\uc778": "check",
    "\uc644\ub8cc": "complete",
    "\ub05d\ub098": "finish",
    "\ub05d\ub0ac": "finish",
    "\ub05d\ub0b4": "finish",
    "\ub9c8\ubb34\ub9ac": "finish",
    "\ubcd1\ub82c": "parallel",
    "\ub3d9\uc2dc": "concurrent",
    "\ub3c5\ub9bd": "independent",
    "\ub3c5\ub9bd\uc801": "independent",
    "\uc5d0\uc774\uc804\ud2b8": "agent",
    "\ub514\uc2a4\ud328\uce58": "dispatch",
    "\uc624\ucf00\uc2a4\ud2b8\ub808\uc774\uc158": "orchestration",
    "\uc11c\ube0c\uc5d0\uc774\uc804\ud2b8": "subagent",
    "\uc2a4\ud0ac": "skill",
    "\uc791\uc5c5": "task",
    "\uc791\uc5c5\uc790": "worker",
    "\uc6cc\ud06c\ud2b8\ub9ac": "worktree",
    "\ubb38\uc11c": "document",
    "\uc791\uc131": "write",
    "\ub9ac\ud329\ud130\ub9c1": "refactor",
    "\ub9ac\ud329\ud1a0\ub9c1": "refactor",
    "\uc131\ub2a5": "performance",
    "\ubcf4\uc548": "security",
    "\uc758\uc874\uc131": "dependency",
    "\ud568\uc218": "function",
    "\ubaa8\ub4c8": "module",
    "\ud30c\uc77c": "file",
    "\uc800\uc7a5\uc18c": "repository",
    "\ube4c\ub4dc": "build",
    "\ub85c\uadf8": "log",
    "\ub85c\uadf8\uc778": "login",
    "\uac1c\ubc1c": "development",
    "\ubd84\uc11d": "analyze",
    "\uc870\uc0ac": "investigate",
    "\ucc3e\uc544": "find",
    "\ucc3e\uae30": "find",
    "\ub9cc\ub4e4": "create",
    "\uc0dd\uc131": "create",
    "\uc0ad\uc81c": "delete",
    "\ud310\ub2e8": "decide",
    "\uacb0\uc815": "decide",
    "\ud1b5\ud569": "integrate",
    "\uc138\uc158": "session",
    "\uc0ac\uc6a9\uc790": "user",
}
_KO_GLOSSARY_KEYS = tuple(sorted(_KO_GLOSSARY, key=lambda k: (-len(k), k)))
_HANGUL_WORD_RE = re.compile("[\uac00-\ud7a3]+")
# Words that pass the matching rules but are not the term: "soon" starts with the
# syllables of "merge"; "developing country" is "development" + the particle "also"
# + "country"; "roguelike" is "log" + the quotative ending.
_KO_NOT_TERMS: tuple[str, ...] = (
    "\ub85c\uadf8\ub77c\uc774",
    "\uba38\uc9c0\uc54a",
    "\uac1c\ubc1c\ub3c4\uc0c1\uad6d",
)
# Verb-stem keys whose endings vary too much to list (fix, finish, make, find).
_KO_VERB_STEMS = frozenset(
    {
        "\uace0\uce58",
        "\uace0\uccd0",
        "\uace0\ucce4",
        "\ub05d\ub098",
        "\ub05d\ub0ac",
        "\ub05d\ub0b4",
        "\ub9cc\ub4e4",
        "\ucc3e\uc544",
        "\ucc3e\uae30",
    }
)
# First syllables of particles and endings that may follow a short key: object,
# subject, topic, locative, genitive, "also", instrumental, "and", "only", "from",
# "until", "with", "like", "than", "or", quotative; "-hada"/"-doeda" verb forms; and
# the noun suffixes "-jung" (in progress), "-yong" (for), "-deul" (plural), "-beop"
# (method).
_KO_CONTINUATIONS = frozenset(
    "\uc744\ub97c\uc774\uac00\uc740\ub294\uc5d0\uc758\ub3c4\ub85c\uc73c\uc640\uacfc\ub9cc\ubd80\uae4c\ub791\uaed8\ucc98\ubcf4\ub098\ub77c\ub780\ud558\ud574\ud588\ud560\ud55c\ud568\ud569\ub410\ub418\ub41c\ub420\ub3fc\ub429\ub428\uc2dc\uc911\uc6a9\ub4e4\ubc95"
)
# English words of glossary terms that mark a task as software work. A mostly Korean
# task is measured only when the glossary recognizes one of them (or the task has an
# English word from the catalog's own metadata). Terms with a common everyday
# meaning are left out even though they are glossary terms: "plan", "check",
# "write", "analyze", "cause", "complete" (trips, contracts, diets), and "feature"
# (motor function), "exception" ("exceptionally"), "deploy" (flyer distribution),
# "session" (jazz), "security" (apartment security), "performance" (car),
# "dependency", "repository" (storage), "worker", "brainstorm" (interior ideas).
# "implement" stays: its everyday sense ("realize justice") is rare in requests.
_KO_DEVELOPER_TERMS = frozenset(
    {
        "test",
        "bug",
        "error",
        "debug",
        "review",
        "reviewer",
        "code",
        "comment",
        "feedback",
        "implement",
        "requirements",
        "spec",
        "branch",
        "merge",
        "commit",
        "verify",
        "agent",
        "subagent",
        "dispatch",
        "orchestration",
        "skill",
        "worktree",
        "refactor",
        "function",
        "module",
        "build",
        "log",
        "login",
        "development",
    }
)


def _glossary_matches(text: str) -> list[tuple[str, str]]:
    """``(Korean key, English)`` for each glossary term in *text*, in order (see above)."""
    found: list[tuple[str, str]] = []
    for word in _HANGUL_WORD_RE.findall(text):
        pos = 0
        while pos < len(word):
            if any(word.startswith(n, pos) for n in _KO_NOT_TERMS):
                break
            key = next((k for k in _KO_GLOSSARY_KEYS if word.startswith(k, pos)), None)
            if key is None:
                break
            end = pos + len(key)
            if not (
                len(key) >= 3
                or key in _KO_VERB_STEMS
                or end == len(word)
                or word[end] in _KO_CONTINUATIONS
                or any(word.startswith(k, end) for k in _KO_GLOSSARY_KEYS)
            ):
                break
            found.append((key, _KO_GLOSSARY[key]))
            pos = end
    return found


def _glossary_english(text: str) -> str:
    """The English words of every glossary term in *text*, space-separated."""
    return " ".join(english for _, english in _glossary_matches(text))


# Per-skill relevance (issue #686). Category inference alone selects every skill
# in a matched category, so `route` used to return skills whose own metadata has
# nothing to do with the task. The relevance check below is deterministic and
# metadata-only: it compares task terms with each skill's name, description and
# author-declared capabilities. It never reads a skill body, model, or network.
# v4: Korean glossary terms are compared through their English words (`_KO_GLOSSARY`).
RELEVANCE_METHOD = "metadata-term-overlap-v4"
# A name term is the most specific signal a skill declares about itself.
RELEVANCE_NAME_WEIGHT = 2.0
# Minimum score: one name term unique to a skill (2.0), or several description
# terms. A single incidental description word (at most 1.0) does not suffice.
RELEVANCE_THRESHOLD = 1.5
# Minimum pieces of evidence (distinct shared terms; a declared category named by the
# task counts as one). One ordinary shared word is too weak on its own ...
RELEVANCE_MIN_TERMS = 2
# Distinct Korean glossary terms that make a mostly Korean task measurable even when
# fewer than half of its words are comparable (see `_relevance_unobserved_reason`).
RELEVANCE_GLOSSARY_MIN_TERMS = 2
# ... unless it is distinctive: it occurs in at most this many skills of the catalog
# and sits in the skill's own name or its "Use when ..." trigger clause.
RELEVANCE_DISTINCT_DF = 2
# Absolute floor for the one-distinctive-word path (a word shared by two skills'
# trigger clauses scores 0.5).
RELEVANCE_DISTINCT_FLOOR = 0.5
# When a skill already meets RELEVANCE_THRESHOLD, a single-term distinctive
# hit must reach at least this share of the top score to avoid dominated noise.
RELEVANCE_DISTINCT_RELATIVE_RATIO = 0.20
# A category the skill's author declared, and the prompt names, is supporting
# evidence; it never suffices on its own. Adapter-guessed categories add nothing.
RELEVANCE_CATEGORY_WEIGHT = 1.0
# Upper bound on relevance-selected skills; pins and dependencies are not counted.
RELEVANCE_MAX_SELECTED = 5

_RELEVANCE_STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "then",
        "than",
        "so",
        "to",
        "of",
        "for",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "into",
        "onto",
        "over",
        "under",
        "about",
        "as",
        "is",
        "are",
        "be",
        "been",
        "being",
        "was",
        "were",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "there",
        "here",
        "i",
        "me",
        "my",
        "we",
        "our",
        "you",
        "your",
        "he",
        "she",
        "they",
        "them",
        "their",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "how",
        "why",
        "use",
        "used",
        "using",
        "when",
        "whenever",
        "before",
        "after",
        "any",
        "all",
        "each",
        "every",
        "some",
        "no",
        "not",
        "only",
        "also",
        "just",
        "very",
        "can",
        "could",
        "should",
        "would",
        "will",
        "shall",
        "may",
        "might",
        "must",
        "need",
        "needs",
        "do",
        "does",
        "did",
        "done",
        "make",
        "made",
        "get",
        "got",
        "let",
        "lets",
        "via",
        "per",
        "up",
        "out",
        "off",
        "one",
        "two",
        "three",
        "first",
        "please",
        # Generic task filler: verbs and adjectives that almost any request can contain
        # and that say nothing about which workflow applies.
        "new",
        "add",
        "work",
        "change",
        "set",
        "help",
        "want",
        "thing",
        "sure",
        "separate",
        "start",
        "begin",
        "time",
        "same",
        "different",
        # Contraction fragments: we're, they'll, we've, don't, isn't, ...
        "re",
        "ll",
        "ve",
        "don",
        "doesn",
        "didn",
        "isn",
        "aren",
        "won",
    ]
)
# Longest first, so e.g. ``features`` loses ``ures`` rather than ``es``.
_RELEVANCE_SUFFIXES = (
    "izations",
    "ization",
    "ations",
    "ation",
    "ments",
    "ment",
    "ings",
    "ing",
    "ness",
    "ions",
    "ion",
    "ures",
    "ure",
    "ies",
    "ers",
    "er",
    "ed",
    "es",
    "s",
    "ly",
)


# Derivational suffixes need a longer remainder (``comments`` must not become ``com``)
# and are the only ones stripped on the second pass (``implementation`` ->
# ``implement`` -> ``imple``), so ``closing`` -> ``clos`` is not cut again.
_DERIVATIONAL_SUFFIXES = frozenset(
    {
        "izations",
        "ization",
        "ations",
        "ation",
        "ments",
        "ment",
        "ness",
        "ions",
        "ion",
        "ures",
        "ure",
    }
)


def _strip_one_suffix(word: str, *, derivational_only: bool) -> str | None:
    for suffix in _RELEVANCE_SUFFIXES:
        if not word.endswith(suffix):
            continue
        derivational = suffix in _DERIVATIONAL_SUFFIXES
        if derivational_only and not derivational:
            continue
        rest = word[: -len(suffix)]
        if len(rest) < (4 if derivational else 3):
            continue
        # ``-es`` is a plural ending only after s, x, z, ch, sh (``fixes``, ``branches``);
        # otherwise ``pages`` / ``merges`` just lose the ``s``.
        if suffix == "es" and not rest.endswith(("s", "x", "z", "ch", "sh")):
            continue
        return rest
    return None


def _relevance_stem(word: str) -> str:
    """Deterministic light stemmer: one inflectional or derivational strip, then one more
    derivational strip, then normalize the ending.

    ``implement`` / ``implementation`` -> ``impl``; ``merge`` / ``merging`` -> ``merg``;
    ``verify`` / ``verification`` / ``verifier`` -> ``verif``; ``planning`` -> ``plan``;
    ``comment`` / ``comments`` -> ``comment``; ``close`` / ``closing`` -> ``clos``. No
    prefix truncation, so ``planet`` stays apart from ``plan``.
    """
    first = _strip_one_suffix(word, derivational_only=False)
    if first is not None:
        word = first
        second = _strip_one_suffix(word, derivational_only=True)
        if second is not None:
            word = second
    # verify / verifies / verification / verifier -> verif
    if word.endswith("ific"):
        word = word[:-2]
    elif word.endswith(("ify", "ifi")):
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
        word = word[:-1]
    return word


_RELEVANCE_STOP_STEMS = frozenset(_relevance_stem(w) for w in _RELEVANCE_STOP_WORDS)


def _relevance_terms(text: str) -> set[str]:
    """Stemmed content terms. Stop words are dropped in every inflection ("works",
    "working", "starts"), because the check runs on the stemmed form as well."""
    terms: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if len(tok) < 2 or tok in _RELEVANCE_STOP_WORDS:
            continue
        stem = _relevance_stem(tok)
        if stem not in _RELEVANCE_STOP_STEMS:
            terms.add(stem)
    return terms


def _comparable_word_counts(prompt: str) -> tuple[int, int]:
    """``(comparable words, words)``: a word is comparable with English metadata when it
    is ASCII or starts with a Korean glossary term (`_KO_GLOSSARY`)."""
    words = prompt.split()
    comparable = sum(1 for w in words if w.isascii() or _glossary_matches(w))
    return comparable, len(words)


_STANDALONE_ASCII_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z-]*[A-Za-z]$")


def _catalog_ascii_words(prompt: str, vocabulary: frozenset[str]) -> set[str]:
    """Stemmed standalone alphabetic ASCII words of *prompt* that occur in *vocabulary*
    (the stemmed terms of the catalog's skill names and metadata)."""
    words = [w.strip(".,:;!?()[]{}'\"`") for w in prompt.split()]
    standalone = " ".join(w for w in words if _STANDALONE_ASCII_WORD_RE.match(w))
    return _relevance_terms(standalone) & vocabulary


def _relevance_unobserved_reason(
    prompt: str, vocabulary: frozenset[str] = frozenset()
) -> str | None:
    """Why lexical relevance cannot be measured for *prompt*, or None when it can.

    - ``no_content_words``: nothing but filler ("do it").
    - A prompt whose words are at least half ASCII is measured when it has any
      comparable content word (an English word or a glossary term); for an
      all-English prompt this is the rule that existed before the glossary.
    - A mostly non-ASCII prompt is measured only when the Korean glossary recognizes a
      developer term (`_KO_DEVELOPER_TERMS`) or the prompt has a standalone English
      word from *vocabulary* (the catalog's own metadata terms; see
      `_catalog_ascii_words`), and either half of its words are
      comparable (see `_comparable_word_counts`) or the glossary recognizes at least
      ``RELEVANCE_GLOSSARY_MIN_TERMS`` distinct terms. Korean sentences carry many
      particles and function words no glossary should list, so the share of
      comparable words understates what can be compared; the developer-term rule
      keeps everyday Korean ("plan a trip", "review this contract") unmeasured.
      Otherwise the reason is ``no_developer_terms`` (the glossary matched only
      general words) or ``too_few_comparable_words``.
    """
    words = prompt.split()
    if not words:
        return "no_content_words"
    if not _relevance_terms(f"{prompt} {_glossary_english(prompt)}"):
        # Non-English words with no glossary term are not filler; they just cannot
        # be compared.
        return "no_content_words" if prompt.isascii() else "too_few_comparable_words"
    if sum(1 for w in words if w.isascii()) * 2 >= len(words):
        return None
    glossary_terms = {english for _, english in _glossary_matches(prompt)}
    if not glossary_terms:
        return "too_few_comparable_words"
    # An English word written into a Korean sentence counts like a developer term
    # only when it stands alone (not "2025" glued to a Korean suffix), is alphabetic,
    # and is a word of the catalog's own skill metadata ("skill"), so acronyms and
    # brands ("SNS", "KTX", "iPhone") do not open the gate.
    if not glossary_terms & _KO_DEVELOPER_TERMS and not _catalog_ascii_words(prompt, vocabulary):
        return "no_developer_terms"
    comparable, total = _comparable_word_counts(prompt)
    if comparable * 2 >= total or len(glossary_terms) >= RELEVANCE_GLOSSARY_MIN_TERMS:
        return None
    return "too_few_comparable_words"


def _relevance_observable(prompt: str, vocabulary: frozenset[str] = frozenset()) -> bool:
    """True when lexical relevance can be measured (see `_relevance_unobserved_reason`)."""
    return _relevance_unobserved_reason(prompt, vocabulary) is None


def _unit_relevance_fields(unit: SkillUnitSpec) -> tuple[set[str], set[str]]:
    """Return (name terms, description + declared-capability terms) for *unit*.

    Adapter-inferred capability labels (category, role hint) are excluded: they
    are routing guesses, not something the skill author declared.
    """
    name_terms = _relevance_terms(unit.name.replace("-", " ").replace("_", " "))
    inferred = {unit.category, unit.role_hint, unit.name, "hook_silent_zero_fallback"}
    declared_caps = " ".join(c for c in unit.capabilities if c not in inferred)
    body_terms = _relevance_terms(f"{unit.description} {declared_caps}") - name_terms
    return name_terms, body_terms


def _prompt_category_hits(prompt: str) -> set[str]:
    """Categories whose intent keyword starts a word in *prompt*.

    Stricter than `infer_intent_categories` (which also matches inside words, e.g.
    ``ui`` in ``build``, and adds default categories): only an explicit keyword
    counts as evidence that a skill of that category is relevant.
    """
    lowered = prompt.lower()
    return {
        category
        for category, keywords in _INTENT_KEYWORDS.items()
        if any(re.search(rf"(?<![a-z0-9]){re.escape(kw)}", lowered) for kw in keywords)
    }


_USE_WHEN_RE = re.compile(r"\buse\s+(?:this\s+)?when\b(.*?)(?:\s-\s|[.!?](?:\s|$)|$)", re.DOTALL)
_NEGATION_BEFORE_RE = re.compile(r"(?:\bnot|\bnever|n't)\s*$")


def _use_when_terms(description: str) -> set[str]:
    """Terms of the description's own trigger clause ("Use when ..."), if it has one.

    The clause ends at " - " or at the end of its sentence. A negated clause ("Do not
    use when ...") is not a trigger and is skipped.
    """
    text = description.lower()
    for match in _USE_WHEN_RE.finditer(text):
        if _NEGATION_BEFORE_RE.search(text[: match.start()]):
            continue
        return _relevance_terms(match.group(1))
    return set()


def relevance_evidence(
    prompt: str,
    units: list[SkillUnitSpec],
    caller_categories: frozenset[str] | set[str] = frozenset(),
) -> dict[str, tuple[float, int, bool]]:
    """Return ``(score, pieces of evidence, distinctive)`` per skill; shared terms count less.

    ``distinctive`` is True when a matched term occurs in at most
    ``RELEVANCE_DISTINCT_DF`` skills of the catalog and sits in the skill's own name or
    its "Use when ..." trigger clause: one such word is strong evidence on its own.

    A matched name term weighs ``RELEVANCE_NAME_WEIGHT / (skills whose name has it)``;
    a matched description term weighs ``1 / (skills whose metadata has it)``. A
    category the skill's author *declared*, when the prompt names it (or the caller
    names it through a profile's ``active_categories``), adds
    ``RELEVANCE_CATEGORY_WEIGHT`` and counts as one piece of evidence. A category
    the adapter guessed adds nothing.
    """
    prompt_terms = sorted(_relevance_terms(prompt))
    category_hits = _prompt_category_hits(prompt) | set(caller_categories)
    fields = {u.skill_id: _unit_relevance_fields(u) for u in units}
    name_df: dict[str, int] = {}
    any_df: dict[str, int] = {}
    for name_terms, body_terms in fields.values():
        for term in name_terms:
            name_df[term] = name_df.get(term, 0) + 1
        for term in name_terms | body_terms:
            any_df[term] = any_df.get(term, 0) + 1
    by_id = {u.skill_id: u for u in units}
    evidence: dict[str, tuple[float, int, bool]] = {}
    for sid, (name_terms, body_terms) in fields.items():
        unit = by_id[sid]
        trigger_terms = name_terms | _use_when_terms(unit.description)
        distinctive = False
        declared_hit = unit.category_declared is True and unit.category in category_hits
        score = RELEVANCE_CATEGORY_WEIGHT if declared_hit else 0.0
        # The author's own category, named by the task, is one piece of evidence.
        matched = 1 if declared_hit else 0
        for term in prompt_terms:
            if term in name_terms:
                score += RELEVANCE_NAME_WEIGHT / name_df[term]
                matched += 1
            elif term in body_terms:
                score += 1.0 / any_df[term]
                matched += 1
            else:
                continue
            if term in trigger_terms and any_df[term] <= RELEVANCE_DISTINCT_DF:
                distinctive = True
        evidence[sid] = (round(score, 3), matched, distinctive)
    return evidence


def score_skill_relevance(prompt: str, units: list[SkillUnitSpec]) -> dict[str, float]:
    """Relevance score per skill (see `relevance_evidence`)."""
    return {sid: ev[0] for sid, ev in relevance_evidence(prompt, units).items()}


def load_profile(profile_name: str, profiles_dir: Path | None = None) -> ProfileSpec:
    """Load a declarative TOML profile (`minimal`, `development`, `design`, `research`)."""
    base = profiles_dir or PROFILES_DIR
    path = base / f"{profile_name}.toml"
    if not path.is_file():
        raise FileNotFoundError(f"unknown profile: {profile_name}")
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return ProfileSpec(
        name=str(raw.get("name", profile_name)),
        description=str(raw.get("description", "")),
        active_categories=tuple(raw.get("active_categories", ())),
        preferred_skills=tuple(raw.get("preferred_skills", ())),
        excluded_skills=tuple(raw.get("excluded_skills", ())),
        single_orchestrator=bool(raw.get("single_orchestrator", True)),
        require_independent_verifier=bool(raw.get("require_independent_verifier", True)),
        personal_taste_rules=tuple(raw.get("personal_taste_rules", ())),
        inferred_taste_hypotheses=tuple(raw.get("inferred_taste_hypotheses", ())),
        domain_taste_focus=tuple(raw.get("domain_taste_focus", ())),
    )


def infer_intent_categories(prompt: str) -> list[str]:
    """Infer required Universal Skill Matrix categories from a natural-language request."""
    lowered = prompt.lower()
    matched: list[str] = []
    for category, keywords in _INTENT_KEYWORDS.items():
        if any(kw in lowered for kw in keywords):
            matched.append(category)
    if not matched:
        matched.append("engineering")
    if (
        "design" in matched or "craft" in matched or "engineering" in matched
    ) and "quality" not in matched:
        matched.append("quality")
    return matched


def load_host_taste_config(workspace_root: Path) -> dict[str, Any]:
    """Load optional host-owned Personal Taste state from `.hyodo/factory/host_taste.json`.

    Personal Taste lives exclusively on the host side and is never hardcoded in `hyodo/`.
    """
    path = workspace_root / HOST_TASTE_REL_PATH
    if not path.is_file() or path.is_symlink():
        return {
            "present": False,
            "rules": [],
            "prefer_skills": [],
            "avoid_skills": [],
            "prefer_terms": [],
        }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "present": False,
            "rules": [],
            "prefer_skills": [],
            "avoid_skills": [],
            "prefer_terms": [],
        }
    if not isinstance(raw, dict):
        return {
            "present": False,
            "rules": [],
            "prefer_skills": [],
            "avoid_skills": [],
            "prefer_terms": [],
        }
    return {
        "present": True,
        "rules": [str(r) for r in raw.get("rules", []) if str(r).strip()],
        "prefer_skills": [str(s) for s in raw.get("prefer_skills", []) if str(s).strip()],
        "avoid_skills": [str(s) for s in raw.get("avoid_skills", []) if str(s).strip()],
        "prefer_terms": [str(t) for t in raw.get("prefer_terms", []) if str(t).strip()],
    }


def _collect_effective_taste(
    workspace_root: Path,
    profile: ProfileSpec | None,
    explicit_taste_feedback: list[str] | None,
) -> dict[str, Any]:
    host_cfg = load_host_taste_config(workspace_root)
    # (rule, source, authority). Only the host's own taste file and explicit
    # feedback are HOST_CONFIGURED; a repo-shipped profile's rules are defaults.
    tagged_rules: list[tuple[str, str, str]] = []
    if profile is not None:
        tagged_rules.extend(
            (r, f"profile_default:{profile.name}", "PROFILE_DEFAULT")
            for r in profile.personal_taste_rules
        )
    host_file_rules = [
        *host_cfg["rules"],
        *(f"prefer:{skill}" for skill in host_cfg["prefer_skills"]),
        *(f"avoid:{skill}" for skill in host_cfg["avoid_skills"]),
        *(f"prefer_term:{term}" for term in host_cfg["prefer_terms"]),
    ]
    tagged_rules.extend((r, "host_taste_file", "HOST_CONFIGURED") for r in host_file_rules)
    if explicit_taste_feedback:
        tagged_rules.extend(
            (str(r), "explicit_taste_feedback", "HOST_CONFIGURED")
            for r in explicit_taste_feedback
            if str(r).strip()
        )

    # Deduplicate while preserving deterministic order; a rule the host also
    # configured keeps the host label.
    seen_rules: list[str] = []
    rule_provenance: dict[str, dict[str, str]] = {}
    for r, source, authority in tagged_rules:
        if r not in seen_rules:
            seen_rules.append(r)
            rule_provenance[r] = {"source": source, "authority": authority}
        elif authority == "HOST_CONFIGURED":
            rule_provenance[r] = {"source": source, "authority": authority}

    prefer_tokens: list[str] = []
    avoid_tokens: list[str] = []
    boost_keywords: set[str] = set()
    for rule in seen_rules:
        low = rule.strip().lower()
        if low.startswith(("prefer:", "prefer_skill:", "explicit_prefer:")):
            tok = low.split(":", 1)[1].strip()
            if tok and tok not in prefer_tokens:
                prefer_tokens.append(tok)
        elif low.startswith(("prefer_term:",)):
            tok = low.split(":", 1)[1].strip()
            if tok:
                boost_keywords.add(tok)
        elif low.startswith(("avoid:", "avoid_skill:", "forbid:", "explicit_avoid:")):
            tok = low.split(":", 1)[1].strip()
            if tok and tok not in avoid_tokens:
                avoid_tokens.append(tok)
        else:
            _, has_colon, body = low.partition(":")
            phrase = body.strip() if has_colon else low
            if "prefer " in phrase and " over " in phrase:
                preferred_part = phrase.split(" over ", 1)[0].split("prefer ", 1)[1]
                for word in re.findall(r"[a-z0-9_/-]{3,}", preferred_part):
                    if word not in _TASTE_STOP_WORDS:
                        boost_keywords.add(word)
            else:
                for word in re.findall(r"[a-z0-9_/-]{3,}", phrase):
                    if word not in _TASTE_STOP_WORDS:
                        boost_keywords.add(word)

    return {
        "host_taste_file_present": host_cfg["present"],
        "rules": seen_rules,
        "rule_provenance": rule_provenance,
        "host_configured_rules": [
            r for r in seen_rules if rule_provenance[r]["authority"] == "HOST_CONFIGURED"
        ],
        "profile_default_rules": [
            r for r in seen_rules if rule_provenance[r]["authority"] == "PROFILE_DEFAULT"
        ],
        "prefer_tokens": prefer_tokens,
        "avoid_tokens": avoid_tokens,
        "boost_keywords": sorted(boost_keywords),
    }


def _unit_matches_taste_token(unit: SkillUnitSpec, token: str) -> bool:
    low = token.lower().strip()
    if not low:
        return False
    return low in (
        unit.skill_id.lower(),
        unit.name.lower(),
        unit.module_id.lower(),
        unit.category.lower(),
    ) or any(low == cap.lower() for cap in unit.capabilities)


def _extract_doctor_diagnostics(
    workspace_root: Path,
    doctor_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rep = doctor_report if doctor_report is not None else doctor(workspace_root)
    degraded_ids: set[str] = set()
    degraded_modules: set[str] = set()
    conflict_ids: set[str] = set()
    silent_zero_ids: set[str] = set()
    silent_zero_details: dict[str, str] = {}

    for prob in rep.get("problems", []):
        if prob.startswith(
            ("missing_module_source:", "module_tree_drift:", "module_origin_drift:")
        ):
            parts = prob.split(":")
            if len(parts) >= 2:
                degraded_modules.add(parts[1])
        elif prob.startswith("active_conflict:"):
            pair = prob.split(":", 1)[1]
            for sid in pair.split("<->"):
                if sid:
                    conflict_ids.add(sid)
        elif prob.startswith(
            (
                "incompatible_python_syntax:",
                "content_hash_drift:",
                "missing_or_symlink_skill_file:",
                "unmet_dependency:",
            )
        ):
            parts = prob.split(":")
            if len(parts) >= 2:
                sid = parts[1].split("->")[0]
                degraded_ids.add(sid)

    for warn in rep.get("warnings", []):
        if warn.startswith("unverified_hook_silent_zero:"):
            parts = warn.split(":")
            if len(parts) >= 2:
                sid = parts[1]
                silent_zero_ids.add(sid)
                if "script_present=" in warn:
                    silent_zero_details[sid] = "HOST_ENV_UNBOUND_SILENT_ZERO_FALLBACK"
                else:
                    silent_zero_details[sid] = "HOOK_SCRIPT_MISSING_SILENT_ZERO"

    # A degraded module degrades every skill in it, so routing skips them too.
    if degraded_modules:
        for mod_id, mod in load_registry_state(workspace_root).items():
            if mod_id in degraded_modules:
                degraded_ids.update(mod.skills)

    return {
        "doctor_report": rep,
        "degraded_ids": degraded_ids,
        "degraded_modules": degraded_modules,
        "conflict_ids": conflict_ids,
        "silent_zero_ids": silent_zero_ids,
        "silent_zero_details": silent_zero_details,
    }


def _functional_slot(unit: SkillUnitSpec) -> str:
    """Return the functional deduplication slot for *unit*."""
    if unit.category == "orchestration":
        return "orchestration"
    if unit.design_stage in ("architect", "craft", "gatekeep"):
        return f"design:{unit.design_stage}"
    if unit.category == "engineering":
        low = f"{unit.name} {unit.description}".lower()
        if any(k in low for k in ("debug", "root-cause", "troubleshoot")):
            return "engineering:debug"
        if any(k in low for k in ("tdd", "test-driven")):
            return "engineering:tdd"
        if any(k in low for k in ("plan", "architect", "prd", "spec", "adr")):
            return "engineering:plan"
        if any(k in low for k in ("brainstorm", "grill", "office-hours", "ideat")):
            return "engineering:ideation"
        return f"engineering:{unit.role_hint}"
    return f"category:{unit.category}:{unit.role_hint}"


def _trust_priority_rank(
    unit: SkillUnitSpec,
    trust_map: dict[str, dict[str, Any]],
) -> int:
    rec = trust_map.get(unit.skill_id)
    if not isinstance(rec, dict):
        return 9
    if rec.get("content_sha256") != unit.content_sha256:
        return 9
    if rec.get("verifier_status") != "PASS":
        return 9
    ranks = {"AUTO_RUN": 0, "TRUSTED": 1, "SHADOW": 2, "MANUAL": 3}
    return ranks.get(str(rec.get("trust_stage", "")), 9)


def _score_candidate(
    unit: SkillUnitSpec,
    prompt_lower: str,
    eval_recs: list[str],
    pref_set: set[str],
    trust_map: dict[str, dict[str, Any]] | None = None,
    taste_info: dict[str, Any] | None = None,
    silent_zero_ids: set[str] | None = None,
    relevance: float = 0.0,
    mention_pinned: frozenset[str] | set[str] = frozenset(),
) -> tuple[int, int, int, int, int, int, float, int, str]:
    """Return a deterministic sort key (smaller is higher priority) for candidate ranking."""
    eval_idx = eval_recs.index(unit.skill_id) if unit.skill_id in eval_recs else 999
    taste_prefers = (taste_info or {}).get("prefer_tokens", [])
    taste_prefer_rank = (
        0 if any(_unit_matches_taste_token(unit, tok) for tok in taste_prefers) else 1
    )
    is_pref = 0 if unit.skill_id in pref_set else 1
    # Same rule as pinning: an exact skill id or full multi-word name, never a
    # substring or a module name.
    explicit_mention = 0 if unit.skill_id in mention_pinned else 1
    pinned = (
        unit.skill_id in eval_recs
        or taste_prefer_rank == 0
        or unit.skill_id in pref_set
        or explicit_mention == 0
    )
    silent_zero_rank = 1 if (unit.skill_id in (silent_zero_ids or set()) and not pinned) else 0
    trust_rank = _trust_priority_rank(unit, trust_map or {})
    haystack = f"{unit.name} {unit.description} {' '.join(unit.capabilities)}".lower()
    prompt_words = [w for w in prompt_lower.replace("/", " ").split() if len(w) >= 2]
    kw_hits = sum(1 for w in prompt_words if w in haystack)
    boost_kws = (taste_info or {}).get("boost_keywords", [])
    taste_kw_hits = sum(2 for kw in boost_kws if kw in haystack)
    return (
        eval_idx,
        taste_prefer_rank,
        is_pref,
        explicit_mention,
        silent_zero_rank,
        trust_rank,
        -relevance,
        -(kw_hits + taste_kw_hits),
        unit.skill_id,
    )


def route_skills_for_task(
    workspace_root: Path,
    prompt: str,
    *,
    profile_name: str | None = None,
    evaluator_recommendations: list[str] | None = None,
    deduplicate_by_slot: bool = True,
    explicit_taste_feedback: list[str] | None = None,
    include_registered_inactive: bool = False,
    degraded_skill_ids: set[str] | None = None,
    silent_zero_skill_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Select active, non-conflicting skills for *prompt* without disclosing full bodies yet.

    Enforces:
    - Progressive Disclosure (`bodies_disclosed == 0` during routing).
    - Personal Taste causal routing (`taste_applied`: explicit rules/feedback boost or exclude).
    - Preflight `doctor()` health enforcement (`degraded_skipped`).
    - Single orchestrator guard (`orchestrator_collision_avoided`).
    - Functional slot deduplication (`deduplicated_skills`).
    """
    # Inferred categories are reported, not used to select: every non-pinned skill
    # must pass the per-skill relevance check (#686). A profile's
    # `active_categories` count like categories the prompt names, but only for
    # skills whose author declared that category; they no longer pull in skills
    # by an adapter-guessed category. `preferred_skills` / `excluded_skills` still
    # pin and exclude.
    inferred_cats = infer_intent_categories(prompt)
    profile = load_profile(profile_name) if profile_name else None

    modules = load_registry_state(workspace_root)
    enabled_units = list_enabled_skills(workspace_root)
    enabled_ids = {u.skill_id for u in enabled_units}
    all_units = [
        u
        for m in sorted(modules.values(), key=lambda x: x.module_id)
        for u in sorted(m.skills.values(), key=lambda s: s.skill_id)
    ]
    pool_units = all_units if include_registered_inactive else enabled_units

    trust_map = _load_trust_ledger_map(workspace_root)
    by_id = {u.skill_id: u for u in pool_units}

    if degraded_skill_ids is None or silent_zero_skill_ids is None:
        diag = _extract_doctor_diagnostics(workspace_root)
        eff_degraded = set(diag["degraded_ids"]) | {
            u.skill_id for u in pool_units if u.module_id in diag["degraded_modules"]
        }
        eff_silent_zero = set(diag["silent_zero_ids"])
    else:
        eff_degraded = set(degraded_skill_ids)
        eff_silent_zero = set(silent_zero_skill_ids)

    taste_info = _collect_effective_taste(workspace_root, profile, explicit_taste_feedback)
    eval_recs = list(evaluator_recommendations or [])
    pref_set = set(profile.preferred_skills) if profile else set()
    excl_set = set(profile.excluded_skills) if profile else set()
    prompt_lower = prompt.lower()

    def _mention_pattern(token: str) -> str:
        return rf"(?<![a-z0-9/_-]){re.escape(token.lower())}(?![a-z0-9/_-])"

    def _mentioned(token: str) -> bool:
        return re.search(_mention_pattern(token), prompt_lower) is not None

    def _mention_pinned(unit: SkillUnitSpec) -> bool:
        if _mentioned(unit.skill_id):
            return True
        return bool(re.search(r"[-_]", unit.name)) and _mentioned(unit.name)

    def _relevance_pinned(unit: SkillUnitSpec) -> bool:
        """Host or caller intent that selects a skill regardless of lexical relevance.

        A prompt pins a skill only by its exact skill id (``module/name``) or by a
        full multi-word name such as ``test-driven-development``. A one-word name
        (``review``) is an ordinary word, and a module name or a shared name part
        pins nothing.
        """
        if (
            unit.skill_id in eval_recs
            or unit.skill_id in pref_set
            or any(_unit_matches_taste_token(unit, tok) for tok in taste_info["prefer_tokens"])
        ):
            return True
        return _mention_pinned(unit)

    pinned_ids = sorted(u.skill_id for u in pool_units if _relevance_pinned(u))
    mention_pinned_ids = frozenset(u.skill_id for u in pool_units if _mention_pinned(u))

    # Text that pins a skill exactly, and module ids, name the catalog rather than
    # describe the task: they are not relevance evidence ("superpowers" in
    # "superpowers/writing-plans" must not select using-superpowers).
    relevance_text = prompt_lower
    for unit in pool_units:
        if unit.skill_id in mention_pinned_ids:
            relevance_text = re.sub(_mention_pattern(unit.skill_id), " ", relevance_text)
            relevance_text = re.sub(_mention_pattern(unit.name), " ", relevance_text)
    for module_id in sorted(modules):
        relevance_text = re.sub(_mention_pattern(module_id), " ", relevance_text)

    catalog_vocabulary = frozenset(
        term for u in pool_units for field in _unit_relevance_fields(u) for term in field
    )
    unobserved_reason = _relevance_unobserved_reason(relevance_text, catalog_vocabulary)
    relevance_observed = unobserved_reason is None
    comparable_words, total_words = _comparable_word_counts(relevance_text)
    # Korean terms the glossary knows are compared through their English words; the
    # Korean text stays, so Korean intent keywords still name declared categories.
    glossary_terms = dict(_glossary_matches(relevance_text))
    relevance_input = f"{relevance_text} {_glossary_english(relevance_text)}".strip()
    profile_cats = set(profile.active_categories) if profile is not None else set()
    relevance_ev = (
        relevance_evidence(relevance_input, pool_units, profile_cats) if relevance_observed else {}
    )
    relevance_scores = {sid: ev[0] for sid, ev in relevance_ev.items()}
    relevance_skipped: list[str] = []
    category_unknown = sorted(u.skill_id for u in pool_units if u.category_declared is None)

    selected: list[SkillUnitSpec] = []
    selected_ids: set[str] = set()
    orchestrator_chosen: str | None = None
    slot_winners: dict[str, str] = {}
    conflicts_skipped: list[str] = []
    deduplicated_skills: list[str] = []
    degraded_skipped: list[str] = []
    taste_excluded: list[str] = []
    taste_preferred_selected: list[str] = []

    def _try_add(unit: SkillUnitSpec, *, is_dependency: bool = False) -> None:
        nonlocal orchestrator_chosen
        if unit.skill_id in selected_ids or unit.skill_id in excl_set:
            return
        if unit.skill_id in eff_degraded:
            degraded_skipped.append(f"degraded_skipped:{unit.skill_id}")
            return
        matched_avoid = [
            tok for tok in taste_info["avoid_tokens"] if _unit_matches_taste_token(unit, tok)
        ]
        if matched_avoid and unit.skill_id not in eval_recs:
            taste_excluded.append(f"taste_excluded:{unit.skill_id}:avoid={matched_avoid[0]}")
            return
        if (
            not is_dependency
            and unit.disable_model_invocation
            and unit.skill_id not in eval_recs
            and unit.skill_id not in pref_set
            and unit.name.lower() not in prompt_lower
        ):
            deduplicated_skills.append(f"model_invocation_disabled:{unit.skill_id}")
            return
        if (profile is None or profile.single_orchestrator) and unit.category == "orchestration":
            if orchestrator_chosen is not None and orchestrator_chosen != unit.module_id:
                conflicts_skipped.append(f"orchestrator_collision_avoided:{unit.skill_id}")
                return
            orchestrator_chosen = unit.module_id
        for active_id in selected_ids:
            active_u = by_id.get(active_id)
            if active_u and (
                active_id in unit.conflicts_with or unit.skill_id in active_u.conflicts_with
            ):
                conflicts_skipped.append(f"conflict_avoided:{unit.skill_id}<->{active_id}")
                return

        slot = _functional_slot(unit)
        explicitly_pinned = (
            is_dependency
            or unit.skill_id in eval_recs
            or unit.skill_id in pref_set
            or unit.skill_id.lower() in prompt_lower
        )
        # With relevance observed, each skill already earned its place on its own
        # metadata. Two skills a coarse slot heuristic files together (e.g.
        # writing-plans and using-git-worktrees both land in `engineering:plan`)
        # are only presumed redundant when their names share a term
        # (tdd-primary / tdd-secondary, alpha-tdd/tdd / beta-tdd/tdd).
        distinct_by_name = (
            relevance_observed
            and slot in slot_winners
            and slot_winners[slot] in by_id
            and not (
                _unit_relevance_fields(unit)[0]
                & _unit_relevance_fields(by_id[slot_winners[slot]])[0]
            )
        )
        if (
            deduplicate_by_slot
            and not explicitly_pinned
            and slot in slot_winners
            and not distinct_by_name
        ):
            winner = slot_winners[slot]
            deduplicated_skills.append(
                f"redundant_slot_skipped:{unit.skill_id}(slot={slot},winner={winner})"
            )
            return

        for dep_id in unit.dependencies:
            dep_unit = by_id.get(dep_id)
            if dep_unit is not None and dep_id not in selected_ids:
                if dep_unit.skill_id in eff_degraded:
                    degraded_skipped.append(
                        f"degraded_dependency_blocked:{unit.skill_id}->{dep_unit.skill_id}"
                    )
                    return
                _try_add(dep_unit, is_dependency=True)

        selected.append(unit)
        selected_ids.add(unit.skill_id)
        if any(_unit_matches_taste_token(unit, tok) for tok in taste_info["prefer_tokens"]):
            taste_preferred_selected.append(unit.skill_id)
        if slot not in slot_winners:
            slot_winners[slot] = unit.skill_id

    relevance_cutoff = RELEVANCE_THRESHOLD
    candidates: list[SkillUnitSpec] = []
    declared_category_selected: list[str] = []
    if relevance_observed:
        # Each skill must be relevant on its own metadata; a category match alone
        # never selects it. Pinned skills bypass the check.
        pinned_set = set(pinned_ids)
        max_score = max((ev[0] for ev in relevance_ev.values()), default=0.0)
        distinct_floor = max(
            RELEVANCE_DISTINCT_FLOOR,
            max_score * RELEVANCE_DISTINCT_RELATIVE_RATIO if max_score >= relevance_cutoff else 0.0,
        )
        for u in pool_units:
            score, matched, distinctive = relevance_ev[u.skill_id]
            # Two pieces of evidence, or one distinctive trigger word (see
            # `relevance_evidence`), above both absolute and relative floors.
            passes = (score >= relevance_cutoff and matched >= RELEVANCE_MIN_TERMS) or (
                distinctive and score >= distinct_floor
            )
            if u.skill_id in pinned_set or passes:
                candidates.append(u)
            elif score > 0:
                reason = (
                    "relevance_below_threshold"
                    if score < RELEVANCE_THRESHOLD
                    else "relevance_too_few_terms"
                )
                relevance_skipped.append(f"{reason}:{u.skill_id}(score={score})")
    else:
        # Lexical relevance could not be measured: never present an unscored skill
        # as selected. Routed are explicit pins, plus skills whose *author-declared*
        # category the task names through an intent keyword (the keyword table
        # covers Korean). Adapter-guessed categories select nothing here.
        # Categories come from the task's own words: an English glossary word (e.g.
        # "review" for the Korean word) must not name a category here, or everyday
        # Korean ("review this contract") would pull in a declared quality skill.
        category_hits = _prompt_category_hits(relevance_text) | profile_cats
        for u in pool_units:
            if _relevance_pinned(u):
                candidates.append(u)
            elif u.category_declared is True and u.category in category_hits:
                candidates.append(u)
                declared_category_selected.append(f"{u.skill_id}(category={u.category})")
    candidates.sort(
        key=lambda u: _score_candidate(
            u,
            prompt_lower,
            eval_recs,
            pref_set,
            trust_map,
            taste_info=taste_info,
            silent_zero_ids=eff_silent_zero,
            relevance=relevance_scores.get(u.skill_id, 0.0),
            mention_pinned=mention_pinned_ids,
        )
    )

    relevance_selected = 0
    for unit in candidates:
        pinned = _relevance_pinned(unit)
        if relevance_observed and not pinned and relevance_selected >= RELEVANCE_MAX_SELECTED:
            if unit.skill_id not in selected_ids:
                relevance_skipped.append(
                    f"relevance_cap_reached:{unit.skill_id}"
                    f"(score={relevance_scores[unit.skill_id]})"
                )
            continue
        already = unit.skill_id in selected_ids
        _try_add(unit)
        if relevance_observed and not pinned and not already and unit.skill_id in selected_ids:
            relevance_selected += 1

    selected_ids_ordered = [u.skill_id for u in selected]
    needs_activation = [sid for sid in selected_ids_ordered if sid not in enabled_ids]
    builders = [u.skill_id for u in selected if u.role_hint in ("builder", "router")]
    verifiers = [u.skill_id for u in selected if u.role_hint == "verifier"]
    evaluators = [
        u.skill_id for u in selected if u.role_hint == "observer" or u.category == "evaluation"
    ]
    design_pipeline = {
        stage: [u.skill_id for u in selected if u.design_stage == stage]
        for stage in ("architect", "craft", "gatekeep")
    }

    return {
        "prompt": prompt,
        "profile": profile.name if profile else "auto",
        "inferred_categories": inferred_cats,
        "selected_skills": selected_ids_ordered,
        "needs_activation": needs_activation,
        "builders": builders,
        "verifiers": verifiers,
        "evaluators": evaluators,
        "design_pipeline": design_pipeline,
        "slot_winners": slot_winners,
        "conflicts_skipped": conflicts_skipped,
        "degraded_skipped": degraded_skipped,
        "deduplicated_skills": deduplicated_skills,
        "taste_applied": {
            "host_taste_file_present": taste_info["host_taste_file_present"],
            "explicit_rules_count": len(taste_info["rules"]),
            "host_configured_rules_count": len(taste_info["host_configured_rules"]),
            "profile_default_rules_count": len(taste_info["profile_default_rules"]),
            "prefer_tokens": taste_info["prefer_tokens"],
            "avoid_tokens": taste_info["avoid_tokens"],
            "boost_keywords": taste_info["boost_keywords"],
            "taste_preferred_selected": taste_preferred_selected,
            "taste_excluded": taste_excluded,
        },
        "relevance": {
            # OBSERVED: every non-pinned selection passed the metadata relevance
            # check. UNOBSERVED: too few of the task's words were comparable with the
            # (English) skill metadata, so only pinned skills and declared categories
            # the task names are routed.
            "state": "OBSERVED" if relevance_observed else "UNOBSERVED",
            "note": (
                "Each selected skill either passed the metadata relevance check or "
                "was pinned explicitly."
                if relevance_observed
                else "Relevance was not measured (see unobserved_reason): the task has no "
                "content words, or too few of its words can be compared with the skill "
                "metadata (English words, and Korean words that start with a term from "
                "the router's Korean glossary, of which at least one must be a developer "
                "term). Only explicitly pinned skills and skills whose "
                "author-declared category the task, or the --profile's "
                "active_categories, names were selected."
            ),
            # Only skills that survived every later check (conflicts, slots, ...).
            "declared_category_selected": [
                entry
                for entry in declared_category_selected
                if entry.split("(", 1)[0] in selected_ids
            ],
            # Lock entries written before `category_declared` existed: their
            # category is not used as evidence until `update <module>` records it.
            "category_declaration_unknown": category_unknown,
            "method": RELEVANCE_METHOD,
            # Korean glossary terms compared through their English words, and how
            # many words of the task could be compared with the metadata at all.
            "glossary_terms": glossary_terms,
            "comparable_words": comparable_words,
            "total_words": total_words,
            "unobserved_reason": unobserved_reason,
            # The thresholds apply only when relevance was measured.
            "threshold": RELEVANCE_THRESHOLD if relevance_observed else None,
            "min_terms": RELEVANCE_MIN_TERMS if relevance_observed else None,
            "distinct_df": RELEVANCE_DISTINCT_DF if relevance_observed else None,
            "distinct_floor": RELEVANCE_DISTINCT_FLOOR if relevance_observed else None,
            "cutoff": relevance_cutoff if relevance_observed else None,
            "max_selected": RELEVANCE_MAX_SELECTED,
            "pinned": pinned_ids,
            "scores": {sid: s for sid, s in sorted(relevance_scores.items()) if s > 0},
            "skipped": relevance_skipped,
        },
        "bodies_disclosed": 0,  # Progressive Disclosure: 0 bodies loaded during routing!
        "modules_available": len(modules),
        "total_registered_skills": len(all_units),
        "active_skills_count": len(enabled_units),
    }


def select_and_activate_for_task(
    workspace_root: Path,
    prompt: str,
    *,
    profile_name: str | None = None,
    evaluator_recommendations: list[str] | None = None,
    explicit_taste_feedback: list[str] | None = None,
    deduplicate_by_slot: bool = True,
    disable_others: bool = True,
    owner_run_id: str | None = None,
) -> dict[str, Any]:
    """Select only task-needed skills across all registered modules (even lazy/dormant ones) and activate them atomically."""
    modules = load_registry_state(workspace_root)
    degraded_ids: set[str] = set()
    # Pre-check disk hash integrity even on dormant modules so tampered dormant skills are never activated
    for mod in modules.values():
        mod_root = Path(mod.source_path)
        if not mod_root.is_dir():
            degraded_ids.update(mod.skills)
            continue
        for sid, unit in mod.skills.items():
            target = mod_root / unit.relative_path
            if target.is_symlink() or not target.is_file():
                degraded_ids.add(sid)
                continue
            try:
                if hashlib.sha256(target.read_bytes()).hexdigest() != unit.content_sha256:
                    degraded_ids.add(sid)
            except OSError:
                degraded_ids.add(sid)

    plan = route_skills_for_task(
        workspace_root,
        prompt,
        profile_name=profile_name,
        evaluator_recommendations=evaluator_recommendations,
        deduplicate_by_slot=deduplicate_by_slot,
        explicit_taste_feedback=explicit_taste_feedback,
        include_registered_inactive=True,
        degraded_skill_ids=degraded_ids,
    )
    activated = activate_selected_skills(
        workspace_root,
        plan["selected_skills"],
        disable_others=disable_others,
        owner_run_id=owner_run_id,
    )
    total_skills = sum(len(m.skills) for m in modules.values())
    return {
        "route_plan": plan,
        "activated_skills": activated,
        "active_skills_count": len(activated),
        "dormant_skills_count": max(0, total_skills - len(activated)),
        "total_registered_skills": total_skills,
    }


def _load_trust_ledger_map(workspace_root: Path) -> dict[str, dict[str, Any]]:
    path = workspace_root / TRUST_STATE_REL_PATH
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    skills = raw.get("skills", {})
    return skills if isinstance(skills, dict) else {}


def _skipped_skill_id(entry: str) -> str:
    """The skill an entry skipped: ``reason:<id>(...)``, ``reason:<id><->other``,
    ``reason:<id>->dependency`` -> ``<id>`` (exact, so mod/a never matches mod/ab)."""
    body = entry.split(":", 1)[-1]
    return re.split(r"\(|<->|->", body, maxsplit=1)[0]


def _route_reason(route_plan: dict[str, Any], skill_id: str) -> str:
    """One-line reason the route plan selected or skipped *skill_id*."""
    if skill_id in route_plan.get("selected_skills", []):
        return "selected"
    relevance = route_plan.get("relevance", {})
    entries = [
        *relevance.get("skipped", []),
        *route_plan.get("deduplicated_skills", []),
        *route_plan.get("conflicts_skipped", []),
        *route_plan.get("degraded_skipped", []),
    ]
    for entry in entries:
        if _skipped_skill_id(entry) == skill_id:
            return entry
    if relevance.get("state") == "UNOBSERVED":
        return "relevance_unobserved:not_pinned"
    return "relevance_no_overlap"


def analyze_capability_gaps(
    workspace_root: Path,
    prompt: str,
    *,
    profile_name: str | None = None,
    external_search_roots: list[Path] | None = None,
    explicit_taste_feedback: list[str] | None = None,
    inferred_taste_hypotheses: list[str] | None = None,
) -> dict[str, Any]:
    """Compare task requirements against verified capabilities (`知己 -> 知彼 -> 差異`).

    Classifies skills and required categories into the 6 canonical states
    (`VERIFIED`, `UNVERIFIED`, `MISSING`, `DEGRADED`, `REDUNDANT`, `UNKNOWN`)
    with explicit root-cause attribution (`NONE`, `CAPABILITY_MISSING`,
    `WIRING_DISCONNECTED`, `VERIFICATION_MISSING`,
    `ENVIRONMENT_OR_SYNTAX_DEGRADED`, `DUPLICATE_SLOT`), while separating
    task-scoped wiring gaps from intentionally dormant out-of-scope skills.
    """
    inferred_cats = infer_intent_categories(prompt)
    # No silent default: without a caller-chosen profile the analysis uses no
    # profile at all, exactly like `route_skills_for_task` does.
    profile = load_profile(profile_name) if profile_name else None
    modules = load_registry_state(workspace_root)
    doctor_report = doctor(workspace_root)
    diag = _extract_doctor_diagnostics(workspace_root, doctor_report=doctor_report)
    # Unobserved provenance makes doctor UNOBSERVED; it is not a skill defect.
    # Run-lock and registry-wide findings are not about one module's skills.
    workspace_level = (
        "stale_run_lock:",
        "orphaned_skill_processes:",
        "run_state_record_invalid:",
        "selective_activation_not_restored:",
    )
    doctor_issues = [
        p for p in doctor_report.get("problems", []) if not str(p).startswith(workspace_level)
    ] + [
        w
        for w in doctor_report.get("warnings", [])
        if not str(w).startswith(
            (
                *PROVENANCE_UNOBSERVED_PREFIXES,
                *EVIDENCE_AXIS_WARNING_PREFIXES,
                "no_modules_registered",
                # Routing metadata from an older lock file, not a skill defect.
                "category_declaration_unobserved:",
            )
        )
    ]
    route_plan = route_skills_for_task(
        workspace_root,
        prompt,
        profile_name=profile_name,
        explicit_taste_feedback=explicit_taste_feedback,
        degraded_skill_ids=diag["degraded_ids"],
        silent_zero_skill_ids=diag["silent_zero_ids"],
    )
    selective_preview = route_skills_for_task(
        workspace_root,
        prompt,
        profile_name=profile_name,
        explicit_taste_feedback=explicit_taste_feedback,
        include_registered_inactive=True,
        degraded_skill_ids=diag["degraded_ids"],
        silent_zero_skill_ids=diag["silent_zero_ids"],
    )
    trust_map = _load_trust_ledger_map(workspace_root)

    # Check if simple task fast-path applies (avoid unnecessary metacognitive overhead)
    word_count = len(prompt.strip().split())
    enabled_cats = {
        unit.category
        for mod in modules.values()
        if mod.enabled
        for unit in mod.skills.values()
        if unit.enabled
    }
    missing_cats_initial = [c for c in inferred_cats if c not in enabled_cats]
    is_simple_task = word_count <= 6 and len(inferred_cats) <= 2 and not missing_cats_initial
    metacognition_mode = "FAST_PATH_SIMPLE_TASK" if is_simple_task else "FULL_METACOGNITIVE_LOOP"

    dedup_entries = list(route_plan.get("deduplicated_skills", []))
    conflict_entries = list(route_plan.get("conflicts_skipped", []))
    task_scope_cats = set(inferred_cats)

    skill_assessments: dict[str, dict[str, Any]] = {}
    dormant_out_of_scope_count = 0
    for mod_id, mod in sorted(modules.items()):
        for skill_id, unit in sorted(mod.skills.items()):
            in_task_scope = (
                unit.category in task_scope_cats or skill_id in route_plan["selected_skills"]
            )
            has_doctor_issue = (
                any(
                    f":{skill_id}" in issue
                    or f":{mod_id}:" in issue
                    or issue.endswith(f":{mod_id}")
                    for issue in doctor_issues
                )
                or skill_id in diag["degraded_ids"]
                or mod_id in diag["degraded_modules"]
            )
            is_redundant_slot = any(
                f"redundant_slot_skipped:{skill_id}(" in entry for entry in dedup_entries
            ) or any(f":{skill_id}" in entry for entry in conflict_entries)
            t_rec = trust_map.get(skill_id)
            drift_detected = False
            if isinstance(t_rec, dict) and (
                t_rec.get("content_sha256") != unit.content_sha256
                or t_rec.get("version") != mod.version
                or t_rec.get("boundary") != unit.boundary.to_dict()
            ):
                drift_detected = True

            dormant_out_of_scope = False
            if has_doctor_issue:
                state = "DEGRADED"
                root_cause = "ENVIRONMENT_OR_SYNTAX_DEGRADED"
                trust_stage = "VERIFY"
            elif not mod.enabled or not unit.enabled:
                if in_task_scope:
                    state = "UNVERIFIED"
                    root_cause = "WIRING_DISCONNECTED"
                    trust_stage = "DISCOVER"
                else:
                    dormant_out_of_scope = True
                    dormant_out_of_scope_count += 1
                    state = "UNVERIFIED"
                    root_cause = "NONE"
                    trust_stage = "DISCOVER"
            elif is_redundant_slot:
                state = "REDUNDANT"
                root_cause = "DUPLICATE_SLOT"
                trust_stage = (
                    str(t_rec.get("trust_stage", "VERIFY"))
                    if isinstance(t_rec, dict) and not drift_detected
                    else "VERIFY"
                )
            elif isinstance(t_rec, dict) and not drift_detected:
                trust_stage = str(t_rec.get("trust_stage", "VERIFY"))
                v_status = str(t_rec.get("verifier_status", "UNOBSERVED"))
                e_verdict = str(t_rec.get("eval_verdict", "UNOBSERVED"))
                if v_status == "UNKNOWN" or e_verdict == "INCONCLUSIVE":
                    state = "UNKNOWN"
                    root_cause = "VERIFICATION_MISSING"
                elif v_status == "PASS" and trust_stage in (
                    "MANUAL",
                    "SHADOW",
                    "TRUSTED",
                    "AUTO_RUN",
                ):
                    state = "VERIFIED"
                    root_cause = "NONE"
                else:
                    state = "UNVERIFIED"
                    root_cause = "VERIFICATION_MISSING"
            else:
                state = "UNVERIFIED"
                root_cause = "VERIFICATION_MISSING"
                trust_stage = "VERIFY"

            # Real checks, not `assert`: they must survive `python -O`.
            if state not in CAPABILITY_STATES:
                raise ValueError(f"invalid capability state for {skill_id}: {state}")
            if root_cause not in GAP_ROOT_CAUSES:
                raise ValueError(f"invalid gap root cause for {skill_id}: {root_cause}")
            item: dict[str, Any] = {
                "skill_id": skill_id,
                "module_id": mod_id,
                "category": unit.category,
                "in_task_scope": in_task_scope,
                "dormant_out_of_scope": dormant_out_of_scope,
                "state": state,
                "root_cause": root_cause,
                "trust_stage": trust_stage,
                "drift_detected": drift_detected,
                "selected_for_task": skill_id in route_plan["selected_skills"],
                # Why the router did or did not pick this skill. Category scope
                # (`in_task_scope`) is not selection: a skill can be in scope and
                # still be dropped for low relevance.
                "route_reason": _route_reason(route_plan, skill_id),
                "content_sha256": unit.content_sha256,
            }
            if skill_id in diag["silent_zero_details"]:
                item["hook_root_cause"] = diag["silent_zero_details"][skill_id]
            skill_assessments[skill_id] = item

    # A related registered skill must not hide divergent same-name external input,
    # so this check runs whenever roots are given, for task-scoped categories only.
    # It is read-only, never ranks sources, and leaves the registered skill routed.
    source_conflicts: list[dict[str, Any]] = []
    if external_search_roots:
        external_sources = collect_skill_source_digests(
            discover_skills(external_search_roots, max_results=1_000_000)
        )
        for skill_id, info in skill_assessments.items():
            if info["category"] not in task_scope_cats or info["dormant_out_of_scope"]:
                continue
            reg_unit = modules[info["module_id"]].skills[skill_id]
            if not (modules[info["module_id"]].enabled and reg_unit.enabled):
                continue
            diverging = {
                path: digest
                for path, digest in external_sources.get(reg_unit.name, {}).items()
                if digest != reg_unit.content_sha256
            }
            if diverging:
                source_conflicts.append(
                    {
                        "skill_id": skill_id,
                        "name": reg_unit.name,
                        "category": info["category"],
                        "status": "DIVERGENT",
                        "resolution": "HOST_DECISION_REQUIRED",
                        "registered_sha256": reg_unit.content_sha256,
                        "sources": [
                            {"path": path, "sha256": diverging[path]} for path in sorted(diverging)
                        ],
                    }
                )
    conflicted_skill_ids = {c["skill_id"] for c in source_conflicts}

    category_assessments: dict[str, dict[str, Any]] = {}
    external_candidates: dict[str, list[dict[str, Any]]] = {}
    for cat in inferred_cats:
        cat_skills = [info for info in skill_assessments.values() if info["category"] == cat]
        if not cat_skills:
            c_state = "MISSING"
            c_cause = "CAPABILITY_MISSING"
            if external_search_roots and not is_simple_task:
                found = discover_skills(external_search_roots, query=cat)
                if not found:
                    cat_kws = _INTENT_KEYWORDS.get(cat, (cat,))
                    found = [
                        item
                        for item in discover_skills(external_search_roots)
                        if any(
                            kw
                            in f"{item.get('name', '')} {' '.join(item.get('sample_skills', []))}".lower()
                            for kw in cat_kws
                        )
                    ]
                external_candidates[cat] = found

        elif all(s["state"] == "DEGRADED" for s in cat_skills):
            c_state = "DEGRADED"
            c_cause = "ENVIRONMENT_OR_SYNTAX_DEGRADED"
        elif all(s["root_cause"] == "WIRING_DISCONNECTED" for s in cat_skills):
            c_state = "UNVERIFIED"
            c_cause = "WIRING_DISCONNECTED"
        elif any(s["state"] == "VERIFIED" for s in cat_skills):
            if any(s["skill_id"] in conflicted_skill_ids for s in cat_skills):
                # Verified bytes exist, but a divergent same-name source is unreviewed.
                c_state = "UNKNOWN"
                c_cause = "VERIFICATION_MISSING"
            else:
                c_state = "VERIFIED"
                c_cause = "NONE"
        elif any(s["state"] == "UNKNOWN" for s in cat_skills):
            c_state = "UNKNOWN"
            c_cause = "VERIFICATION_MISSING"
        else:
            c_state = "UNVERIFIED"
            c_cause = "VERIFICATION_MISSING"

        category_assessments[cat] = {
            "category": cat,
            "state": c_state,
            "root_cause": c_cause,
            "registered_skills": [s["skill_id"] for s in cat_skills],
            "external_candidates_count": len(external_candidates.get(cat, [])),
            "source_conflicts": [
                s["skill_id"] for s in cat_skills if s["skill_id"] in conflicted_skill_ids
            ],
        }

    # System Awareness (Bridge M5-B + Cross-host continuity + PolicyTrust + HostPromise + Sidecars)
    connector = build_connector_contract(workspace_root)
    continuity = measure_continuity(workspace_root)
    policy_trust_state, policy_trust_err = load_policy_trust(workspace_root, scope=SCOPE_POLICY_ASK)
    host_promise = load_host_promise_observation(workspace_root)
    orch_rows = read_orchestration_observations(workspace_root)
    adm_path = workspace_root / ADMISSION_OBSERVATIONS_RELATIVE_PATH
    adm_count = 0
    if adm_path.is_file():
        with adm_path.open("r", encoding="utf-8") as handle:
            adm_count = sum(1 for line in handle if line.strip())

    wiring_gaps: list[str] = []
    if len(orch_rows) == 0:
        wiring_gaps.append("orchestration_sidecar_unobserved")
    if adm_count == 0:
        wiring_gaps.append("admission_ledger_unobserved")
    for sid, info in skill_assessments.items():
        if info["root_cause"] == "WIRING_DISCONNECTED":
            wiring_gaps.append(f"skill_disabled:{sid}")

    # Taste x Metacognition synthesis
    taste_info = _collect_effective_taste(workspace_root, profile, explicit_taste_feedback)
    profile_hypotheses = list(profile.inferred_taste_hypotheses) if profile else []
    hypotheses = profile_hypotheses + list(inferred_taste_hypotheses or [])
    taste_synthesis = {
        "personal_taste": [
            {
                "rule": rule,
                "source": taste_info["rule_provenance"][rule]["source"],
                "hypothesis": False,
                "authority": taste_info["rule_provenance"][rule]["authority"],
            }
            for rule in taste_info["rules"]
        ],
        "host_taste_file_present": taste_info["host_taste_file_present"],
        "professional_taste": {
            "domain_focus": list(profile.domain_taste_focus) if profile else [],
            "active_taste_skills": [
                sid
                for sid in route_plan["selected_skills"]
                if skill_assessments.get(sid, {}).get("category")
                in ("design", "craft", "simplification", "engineering", "quality")
            ],
            "design_pipeline": route_plan["design_pipeline"],
            "source": "external_professional_skill",
            "hypothesis": False,
        },
        "inferred_hypotheses": [
            {
                "preference": hyp,
                "source": "ai_inferred_preference",
                "hypothesis": True,
                "authority": "UNOBSERVED",
                "must_yield_to_explicit_feedback": True,
                "overridden_by_explicit": any(
                    tok in hyp.lower()
                    for tok in (*taste_info["prefer_tokens"], *taste_info["avoid_tokens"])
                ),
            }
            for hyp in hypotheses
        ],
        "taste_applied_to_routing": route_plan["taste_applied"],
        "hardcoded_in_hyodo_core": False,
    }

    state_counts = {
        st: sum(1 for info in skill_assessments.values() if info["state"] == st)
        for st in CAPABILITY_STATES
    }
    task_scoped_state_counts = {
        st: sum(
            1
            for info in skill_assessments.values()
            if info["in_task_scope"] and not info["dormant_out_of_scope"] and info["state"] == st
        )
        for st in CAPABILITY_STATES
    }

    return {
        "schema": "hyodo.capability-gap-report/v1",
        "prompt": prompt,
        "profile": profile.name if profile else "auto",
        "metacognition_mode": metacognition_mode,
        "is_simple_task": is_simple_task,
        "inferred_categories": inferred_cats,
        "state_counts": state_counts,
        "task_scoped_state_counts": task_scoped_state_counts,
        "dormant_out_of_scope_count": dormant_out_of_scope_count,
        "active_skills_count": route_plan["active_skills_count"],
        "total_registered_skills": route_plan["total_registered_skills"],
        "category_assessments": category_assessments,
        "skill_assessments": skill_assessments,
        "hook_diagnostics": diag["silent_zero_details"],
        "external_candidates": external_candidates,
        "source_conflicts": source_conflicts,
        "taste_synthesis": taste_synthesis,
        "system_awareness": {
            "connector_overall_status": connector.get("overall_status", "UNOBSERVED"),
            "connector_summary": connector.get("summary", {}),
            "continuity_status": continuity.get("status", "UNOBSERVED"),
            "continuity_value": continuity.get("value"),
            "policy_trust_status": "GRANTED"
            if policy_trust_state is not None
            else (policy_trust_err or "UNOBSERVED"),
            "host_promise_status": (host_promise or {}).get("state", "NONE_SUPPLIED"),
            "orchestration_observations_count": len(orch_rows),
            "admission_observations_count": adm_count,
            "wiring_gaps": wiring_gaps,
        },
        "route_plan": route_plan,
        "relevance": route_plan.get("relevance", {}),
        "selective_route_preview": selective_preview["selected_skills"],
    }
