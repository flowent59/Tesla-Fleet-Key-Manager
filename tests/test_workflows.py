"""GitHub Actions hygiene: PR builds never publish, release is least-privilege (#11)."""
from __future__ import annotations

import os
import re
import subprocess

import pytest
import yaml

from conftest import ADDON_DIR, REPO_ROOT

WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
CONFIG = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))


def _load(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # PyYAML parses the bare `on:` key as the boolean True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _steps(workflow):
    for job in workflow["jobs"].values():
        yield from job.get("steps", [])


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_actions_are_pinned_to_a_commit(path):
    for step in _steps(_load(path)):
        uses = step.get("uses")
        if uses and not uses.startswith("./"):
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", uses), uses


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_checkout_does_not_persist_credentials(path):
    for step in _steps(_load(path)):
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step.get("with", {}).get("persist-credentials") is False


def test_ci_workflow_never_publishes():
    ci = _load(REPO_ROOT / ".github" / "workflows" / "build.yml")
    assert ci["permissions"] == {"contents": "read"}
    for name, job in ci["jobs"].items():
        # Only the lookup of earlier runs has its own, read-only, permission.
        assert job.get("permissions") == ({"actions": "read"} if name == "changes" else None), name
        for step in job.get("steps", []):
            assert "login-action" not in str(step.get("uses", "")), name
            assert step.get("with", {}).get("push") in (None, False), name
            assert "docker push" not in str(step.get("run", "")), name


def test_only_files_already_tested_by_a_pull_request_skip_ci():
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "build.yml")["jobs"]
    # Pull requests, weekly and manual runs never look anything up: all jobs run.
    assert jobs["changes"]["steps"][0]["if"] == "github.event_name == 'push'"
    for name, job in jobs.items():
        if name == "changes":
            continue
        if job["needs"] == ["changes"]:
            assert job["if"] == "needs.changes.outputs.tested != 'true'", name
        else:
            # Skipped along with the jobs it needs.
            assert "if" not in job and set(job["needs"]) <= {"lint", "test"}, name


@pytest.mark.parametrize(
    ("gh", "expected"),
    [
        ("echo https://example.test/1; echo https://example.test/2", "tested=true\n"),
        ("true", ""),
        ("echo '{\"message\": \"Forbidden\"}'; exit 1", ""),
    ],
    ids=["found", "not-found", "api-error"],
)
def test_lookup_of_tested_files(tmp_path, gh, expected):
    jobs = _load(REPO_ROOT / ".github" / "workflows" / "build.yml")["jobs"]
    fake = tmp_path / "gh"
    fake.write_text(f"#!/bin/sh\n{gh}\n", encoding="utf-8")
    fake.chmod(0o755)
    output, summary = tmp_path / "output", tmp_path / "summary"
    output.touch()
    subprocess.run(
        ["bash", "-e", "-c", jobs["changes"]["steps"][0]["run"]],
        check=True,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REPO": "owner/repo",
            "TREE": "0" * 40,
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
    )
    assert output.read_text(encoding="utf-8") == expected


def test_compatibility_workflow_is_read_only_and_weekly():
    compat = _load(REPO_ROOT / ".github" / "workflows" / "compat.yml")
    assert compat["permissions"] == {"contents": "read"}
    assert compat["on"]["schedule"]
    assert not any("permissions" in job for job in compat["jobs"].values())


def test_release_permissions_are_minimal():
    release = _load(REPO_ROOT / ".github" / "workflows" / "release.yml")
    assert release["permissions"] == {}
    jobs = release["jobs"]
    assert jobs["prepare"]["permissions"] == {"contents": "read"}
    assert jobs["build"]["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"] == {"packages": "write"}
    # The job holding packages:write never checks out or builds code.
    uses = [str(step.get("uses", "")) for step in jobs["publish"]["steps"]]
    assert not any(u.startswith(("actions/checkout@", "docker/build-push-action@")) for u in uses)


def test_release_only_runs_on_release_or_manual_trigger():
    release = _load(REPO_ROOT / ".github" / "workflows" / "release.yml")
    assert set(release["on"]) == {"release", "workflow_dispatch"}
    assert release["on"]["release"]["types"] == ["published"]


def test_release_tests_the_image_before_publishing():
    release = _load(REPO_ROOT / ".github" / "workflows" / "release.yml")
    build_runs = " ".join(str(s.get("run", "")) for s in release["jobs"]["build"]["steps"])
    assert "tests/image/smoke.sh" in build_runs
    assert release["jobs"]["publish"]["needs"] == ["prepare", "build"]
    assert release["jobs"]["build"]["strategy"]["fail-fast"] is True


def test_release_checks_tag_matches_config_version():
    text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'if [ "$REF_NAME" != "v$version" ]' in text


def test_no_phantom_image_in_config():
    """Declaring `image:` makes the Supervisor pull it: only once it is published."""
    assert "image" not in CONFIG, (
        "config.yaml declares a registry image; make sure it is published and "
        "validated (RELEASING.md) and update this test"
    )


def test_release_image_name_matches_documentation():
    text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    releasing = (REPO_ROOT / "RELEASING.md").read_text(encoding="utf-8")
    config_text = (ADDON_DIR / "config.yaml").read_text(encoding="utf-8")
    assert 'image="ghcr.io/$owner/tesla-fleet-key-manager"' in text
    assert "ghcr.io/flowent59/tesla-fleet-key-manager:<version>" in releasing
    assert '# image: "ghcr.io/flowent59/tesla-fleet-key-manager"' in config_text


def test_release_publishes_a_multi_arch_manifest():
    release = _load(REPO_ROOT / ".github" / "workflows" / "release.yml")
    runs = " ".join(str(s.get("run", "")) for s in release["jobs"]["publish"]["steps"])
    archs = {e["arch"] for e in release["jobs"]["build"]["strategy"]["matrix"]["include"]}
    assert "docker buildx imagetools create" in runs
    for arch in archs:
        assert arch in runs, arch
