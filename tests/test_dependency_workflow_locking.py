"""Keep CI dependency installation and vulnerability scans bound to locks."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 retains the public package's supported floor.
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_python_ci_workflows_sync_locked_dependencies() -> None:
    workflows = (
        "ci.yml",
        "discoverability-smoke.yml",
        "mutation.yml",
        "publish.yml",
        "release-evidence.yml",
        "security.yml",
        "smoke.yml",
    )
    for name in workflows:
        content = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "uv sync --locked" in content, f"{name} does not consume uv.lock"


def test_setup_uv_version_comes_from_the_project_ssot() -> None:
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.uv]" in project
    assert 'required-version = "==0.12.13"' in project
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job in workflow.get("jobs", {}).values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                    assert "version" not in step.get("with", {}), (
                        f"{path.name} duplicates the uv version outside pyproject.toml"
                    )


def test_security_workflow_audits_every_lock_profile() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    )
    content = (ROOT / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert workflow["jobs"]["dependencies"]["name"] == "Runtime dependency audit"
    assert "uv sync --locked --all-extras --all-groups --no-editable" in content
    assert "inputs: ci/mcp-v1/requirements.txt" in content
    assert "require-hashes: true" in content
    assert "python -m pip install -r requirements.runtime.txt" not in content


def test_site_workflow_audits_the_locked_npm_tree() -> None:
    content = (ROOT / ".github" / "workflows" / "site.yml").read_text(encoding="utf-8")
    assert "run: npm ci" in content
    assert "run: npm audit --audit-level=low" in content


def test_wheel_smoke_install_is_constrained_by_the_runtime_lock() -> None:
    content = (ROOT / ".github" / "workflows" / "smoke.yml").read_text(encoding="utf-8")
    assert 'core_venv="$RUNNER_TEMP/hyodo-core-venv"' in content
    assert 'uv pip install --python "$core_venv/bin/python"' in content
    assert "--constraint requirements.runtime.txt dist/*.whl" in content
    assert '>> "$GITHUB_PATH"' in content


def test_mcp_v1_lane_uses_an_audited_hash_lock() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    test_requirements = (ROOT / "ci" / "mcp-v1" / "test-requirements.in").read_text(
        encoding="utf-8"
    )
    requirements = (ROOT / "ci" / "mcp-v1" / "requirements.txt").read_text(encoding="utf-8")
    assert "--require-hashes -r ci/mcp-v1/requirements.txt" in workflow
    assert "hypothesis>=6.0" in test_requirements
    assert re.search(r"^hypothesis==", requirements, re.MULTILINE)
    assert "--hash=sha256:" in requirements
    assert re.search(r"^mcp==1\.", requirements, re.MULTILINE)


def test_ci_precommit_is_private_dependency_group() -> None:
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "discoverability-smoke.yml").read_text(
        encoding="utf-8"
    )
    dependency_groups = project.split("[dependency-groups]", 1)[1].split("\n[", 1)[0]
    ci_group = re.search(r"(?ms)^ci\s*=\s*\[(?P<dependencies>.*?)^\]", dependency_groups)
    assert ci_group is not None
    assert re.search(r'"pre-commit==[^\"]+"', ci_group.group("dependencies"))
    assert "uv sync --locked --group ci --no-default-groups" in workflow


def test_ci_tooling_python_floor_preserves_product_compatibility() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["requires-python"] == ">=3.10"
    ci_settings = project.get("tool", {}).get("uv", {}).get("dependency-groups", {}).get("ci", {})
    assert ci_settings.get("requires-python") == ">=3.11"


def test_dependabot_keeps_mcp_v1_lock_on_compatible_major() -> None:
    config = yaml.load(
        (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    entries = [
        entry
        for entry in config["updates"]
        if entry.get("package-ecosystem") == "pip" and entry.get("directory") == "/ci/mcp-v1"
    ]
    assert len(entries) == 1
    assert entries[0]["ignore"][0]["dependency-name"] == "mcp"
    assert ">=2" in entries[0]["ignore"][0]["versions"]
    assert entries[0]["versioning-strategy"] == "lockfile-only"


def test_dependabot_groups_pydantic_runtime_dependencies_together() -> None:
    config = yaml.load(
        (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    entries = [
        entry
        for entry in config["updates"]
        if entry.get("package-ecosystem") == "pip" and entry.get("directory") == "/"
    ]
    assert len(entries) == 1
    patterns = entries[0].get("groups", {}).get("pydantic-runtime", {}).get("patterns", [])
    assert set(patterns) == {"pydantic", "pydantic-core", "typing-inspection"}


def test_dependabot_groups_codeql_workflow_actions_together() -> None:
    config = yaml.load(
        (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    entries = [
        entry
        for entry in config["updates"]
        if entry.get("package-ecosystem") == "github-actions" and entry.get("directory") == "/"
    ]
    assert len(entries) == 1
    patterns = entries[0].get("groups", {}).get("codeql-workflow", {}).get("patterns", [])
    assert set(patterns) == {
        "github/codeql-action/init",
        "github/codeql-action/analyze",
    }


def test_workflow_checkouts_do_not_persist_github_credentials() -> None:
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in workflow.get("jobs", {}).items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False, (
                        f"{path.name}:{job_name}:{step.get('name', '<unnamed>')}"
                    )


def test_verify_public_bootstraps_a_pipless_uv_venv() -> None:
    script = (ROOT / "scripts" / "verify-public.sh").read_text(encoding="utf-8")
    assert '"$PYTHON" -m pip --version' in script
    assert 'uv pip install --python "$PYTHON" -e ".[dev]"' in script
    assert "has no pip and uv is unavailable" in script
