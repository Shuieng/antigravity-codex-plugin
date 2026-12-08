from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check_repo.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_repo_mod", CHECK_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_check_repo_passes_on_live_repository() -> None:
    assert CHECK_SCRIPT.is_file()
    assert os.access(CHECK_SCRIPT, os.X_OK)
    res = subprocess.run(
        [sys.executable, str(CHECK_SCRIPT), "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"check_repo failed:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["violation_count"] == 0


def test_check_repo_catches_py39_syntax_and_third_party_imports(tmp_path: Path) -> None:
    checker = _load_checker()
    bad_script = tmp_path / "scripts" / "bad.py"
    bad_script.parent.mkdir(parents=True)
    bad_script.write_text(
        "#!/usr/bin/env python3\n"
        "import requests\n"
        "def f(x):\n"
        "    match x:\n"
        "        case 1: return 1\n",
        encoding="utf-8",
    )
    bad_script.chmod(0o755)
    violations = checker.check_python_scripts(tmp_path)
    rules = {v.rule for v in violations}
    assert "py39-syntax" in rules

    bad_import = tmp_path / "scripts" / "bad_imp.py"
    bad_import.write_text("#!/usr/bin/env python3\nimport tomllib\nimport requests\n", encoding="utf-8")
    bad_import.chmod(0o755)
    violations2 = checker.check_python_scripts(tmp_path)
    imp_msgs = [v.message for v in violations2 if v.rule == "py39-stdlib-only"]
    assert any("tomllib" in m for m in imp_msgs)
    assert any("requests" in m for m in imp_msgs)


def test_check_repo_allows_only_guarded_optional_py311_stdlib(tmp_path: Path) -> None:
    checker = _load_checker()
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True)

    good = scripts_dir / "good_optional.py"
    good.write_text(
        "#!/usr/bin/env python3\n"
        "try:\n"
        "    import tomllib\n"
        "except ImportError:\n"
        "    tomllib = None\n",
        encoding="utf-8",
    )
    good.chmod(0o755)
    assert checker.check_python_scripts(tmp_path) == []

    bad_third_party = scripts_dir / "bad_guarded_third_party.py"
    bad_third_party.write_text(
        "#!/usr/bin/env python3\n"
        "try:\n"
        "    import requests\n"
        "except ImportError:\n"
        "    requests = None\n",
        encoding="utf-8",
    )
    bad_third_party.chmod(0o755)

    bad_wrong_exc = scripts_dir / "bad_wrong_exc.py"
    bad_wrong_exc.write_text(
        "#!/usr/bin/env python3\n"
        "try:\n"
        "    import tomllib\n"
        "except ValueError:\n"
        "    tomllib = None\n",
        encoding="utf-8",
    )
    bad_wrong_exc.chmod(0o755)

    bad_nested_fn = scripts_dir / "bad_nested_fn.py"
    bad_nested_fn.write_text(
        "#!/usr/bin/env python3\n"
        "try:\n"
        "    def load():\n"
        "        import tomllib\n"
        "        return tomllib\n"
        "except ImportError:\n"
        "    pass\n",
        encoding="utf-8",
    )
    bad_nested_fn.chmod(0o755)

    violations = checker.check_python_scripts(tmp_path)
    violated_files = {v.path for v in violations if v.rule == "py39-stdlib-only"}
    assert "scripts/good_optional.py" not in violated_files
    assert "scripts/bad_guarded_third_party.py" in violated_files
    assert "scripts/bad_wrong_exc.py" in violated_files
    assert "scripts/bad_nested_fn.py" in violated_files


def test_check_repo_catches_all_banned_domain_synonyms_and_personal_paths(tmp_path: Path) -> None:
    checker = _load_checker()
    doc = tmp_path / "notes.md"
    doc.write_text(
        "Avoid calling it a Codex session or debate loop or scratchpad.\n"
        "Also do not leak /home/alice/project or /Users/bob/code.\n",
        encoding="utf-8",
    )
    syn_violations = checker.check_banned_domain_synonyms(tmp_path)
    assert len(syn_violations) == 3
    assert {v.rule for v in syn_violations} == {"domain-terminology"}

    path_violations = checker.check_no_personal_paths(tmp_path)
    assert len(path_violations) == 2
    assert {v.rule for v in path_violations} == {"personal-path"}


def test_check_repo_catches_rule_budget_broken_links_and_forbidden_flags(tmp_path: Path) -> None:
    checker = _load_checker()
    rules = tmp_path / "rules" / "AGENTS.md"
    rules.parent.mkdir(parents=True)
    rules.write_text("---\nfoo: bar\n---\nline1\nline2\nline3\nline4\n", encoding="utf-8")

    skill = tmp_path / "skills" / "demo-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: wrong-name\ndescription: demo\ndisable-model-invocation: true\n---\n\n"
        "See [missing](./scripts/nope.py) and pass --prompt foo --worktree.\n",
        encoding="utf-8",
    )

    violations = checker.check_rules_skills_and_links(tmp_path)
    rules_hit = {v.rule for v in violations}
    assert "rule-format" in rules_hit
    assert "rule-budget" in rules_hit
    assert "skill-frontmatter" in rules_hit
    assert "broken-link" in rules_hit
    assert "forbidden-flag-doc" in rules_hit


def test_check_repo_catches_shell_syntax_and_executable_bit(tmp_path: Path) -> None:
    checker = _load_checker()
    sh = tmp_path / "scripts" / "broken.sh"
    sh.parent.mkdir(parents=True)
    sh.write_text("#!/bin/sh\nif true; then\n", encoding="utf-8")
    sh.chmod(stat.S_IRUSR | stat.S_IWUSR)

    violations = checker.check_shell_scripts(tmp_path)
    rules_hit = {v.rule for v in violations}
    assert "shell-shebang" in rules_hit
    assert "shell-executable" in rules_hit
    assert "shell-syntax" in rules_hit


def test_check_repo_catches_ablation_failure_modes_synonyms_missing_help_and_root_budget(tmp_path: Path) -> None:
    checker = _load_checker()
    # 1. Newly banned synonyms discovered in Condition C ablation
    doc = tmp_path / "design.md"
    doc.write_text("Run a Peer Cross-Check or peer verification before merging.\n", encoding="utf-8")
    syn = checker.check_banned_domain_synonyms(tmp_path)
    assert len(syn) == 2
    assert all(v.rule == "domain-terminology" for v in syn)

    # 2. Root AGENTS.md budget & frontmatter guard
    root_agents = tmp_path / "AGENTS.md"
    root_agents.write_text("---\na: 1\n---\n1\n2\n3\n4\n5\n6\n", encoding="utf-8")
    r_v = checker.check_rules_skills_and_links(tmp_path)
    r_rules = {v.rule for v in r_v}
    assert "root-agents-format" in r_rules
    assert "root-agents-budget" in r_rules

    # 3. Missing CLI help= description guard
    bad_cli = tmp_path / "skills" / "codex-roundtable" / "scripts" / "roundtable_ctl.py"
    bad_cli.parent.mkdir(parents=True)
    bad_cli.write_text(
        "#!/usr/bin/env python3\n"
        "import argparse\n"
        "def build_parser():\n"
        "    p = argparse.ArgumentParser()\n"
        "    sp = p.add_subparsers(dest='s', required=True)\n"
        "    sub = sp.add_parser('demo', help='demo')\n"
        "    sub.add_argument('--undocumented')\n"
        "    return p\n",
        encoding="utf-8",
    )
    c_v = checker.check_cli_safety_and_parity(tmp_path)
    assert any(v.rule == "cli-help-required" and "--undocumented" in v.message for v in c_v)

