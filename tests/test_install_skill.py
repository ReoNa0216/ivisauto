"""Regression tests for dual-skill installer scripts and public skill packaging."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DOCS = (
    REPO_ROOT / "skill" / "SKILL.md",
    REPO_ROOT / "skills" / "ivis-batch-sop" / "SKILL.md",
)
PUBLIC_DOCS = (
    *SKILL_DOCS,
    REPO_ROOT / "skill" / "references" / "visual_qa_checklist.md",
    REPO_ROOT / "skills" / "ivis-batch-sop" / "references" / "workflow_flowchart.md",
)
PRIVATE_PATTERNS = re.compile(
    r"[A-Za-z]:\\(?:Users|DATA|Codex|Antigravity)\\|/(?:Users|home)/[^/\s]+/|\.codex-home",
    re.IGNORECASE,
)


def _parse_frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, flags=re.DOTALL)
    assert match is not None, f"Missing YAML frontmatter in {path}"
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict)
    return data


def test_skill_frontmatter_and_references_are_valid() -> None:
    expected = {
        REPO_ROOT / "skill" / "SKILL.md": "live-image-analysis",
        REPO_ROOT / "skills" / "ivis-batch-sop" / "SKILL.md": "ivis-batch-sop",
    }
    for path, name in expected.items():
        fm = _parse_frontmatter(path)
        assert fm["name"] == name
        assert isinstance(fm["description"], str) and len(fm["description"].strip()) >= 40
        text = path.read_text(encoding="utf-8")
        for ref in re.findall(r"\]\((references/[^)]+)\)", text):
            rel_path = ref.split("#", 1)[0]
            assert (path.parent / rel_path).is_file(), f"Broken reference {ref} in {path}"


def test_public_skill_docs_contain_no_private_paths() -> None:
    for path in PUBLIC_DOCS:
        text = path.read_text(encoding="utf-8")
        assert not PRIVATE_PATTERNS.search(text), f"Private path/token leaked in {path}"


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell installer test runs on Windows")
def test_install_skill_ps1_installs_both_skills_to_target_dir(tmp_path: Path) -> None:
    target = tmp_path / "skills_root"
    script = REPO_ROOT / "scripts" / "install_skill.ps1"
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-NoPip",
            "-TargetDir",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert (target / "live-image-analysis" / "SKILL.md").is_file()
    assert (target / "live-image-analysis" / "references" / "visual_qa_checklist.md").is_file()
    assert (target / "ivis-batch-sop" / "SKILL.md").is_file()
    assert (target / "ivis-batch-sop" / "references" / "workflow_flowchart.md").is_file()
    assert "Installed live-image-analysis" in result.stdout
    assert "Installed ivis-batch-sop" in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell installer test runs on Windows")
def test_install_skill_ps1_detects_gemini_and_falls_back_cleanly(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    gemini_skills = fake_home / ".gemini" / "config" / "skills"
    gemini_skills.mkdir(parents=True)
    script = REPO_ROOT / "scripts" / "install_skill.ps1"
    env = dict(os.environ)
    env["USERPROFILE"] = str(fake_home)
    env["HOME"] = str(fake_home)
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            f"$HOME = '{fake_home}'; & '{script}' -NoPip",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert (gemini_skills / "live-image-analysis" / "SKILL.md").is_file()
    assert (gemini_skills / "ivis-batch-sop" / "SKILL.md").is_file()
