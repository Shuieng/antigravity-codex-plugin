from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_local.sh"

EXPECTED_RUNTIME_ITEMS = {
    "plugin.json",
    "README.md",
    "assets",
    "rules",
    "skills",
}

FORBIDDEN_DEV_ITEMS = {
    ".git",
    ".scratch",
    "tests",
    "docs",
    ".pytest_cache",
    "GLOSSARY.md",
    "scripts",
}


def make_isolated_env(
    tmp_path: Path,
    *,
    set_explicit_dirs: bool = True,
    xdg_cache_home: Path | None = None,
) -> tuple[dict[str, str], Path, Path, Path]:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    gemini_dir = (tmp_path / "gemini_config") if set_explicit_dirs else (home_dir / ".gemini" / "config")
    if set_explicit_dirs:
        cache_dir = tmp_path / "codex_cache"
    elif xdg_cache_home is not None:
        cache_dir = xdg_cache_home / "codex-delegate"
    else:
        cache_dir = home_dir / ".cache" / "codex-delegate"

    env = {
        "HOME": str(home_dir),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }
    if set_explicit_dirs:
        env["GEMINI_CONFIG_DIR"] = str(gemini_dir)
        env["CODEX_DELEGATE_CACHE_DIR"] = str(cache_dir)
    elif xdg_cache_home is not None:
        env["XDG_CACHE_HOME"] = str(xdg_cache_home)

    return env, home_dir, gemini_dir, cache_dir


def run_installer(args: list[str], *, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(INSTALL_SCRIPT), *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
    )


def test_default_install_copies_clean_runtime_assets_without_symlinks_or_pycache(tmp_path: Path) -> None:
    assert INSTALL_SCRIPT.is_file(), f"Missing installer script at {INSTALL_SCRIPT}"
    assert os.access(INSTALL_SCRIPT, os.X_OK), "scripts/install_local.sh must be executable"

    env, _home, gemini_dir, _cache_dir = make_isolated_env(tmp_path)

    help_res = run_installer(["--help"], env=env)
    assert help_res.returncode == 0, help_res.stderr
    assert "install" in help_res.stdout
    assert "uninstall" in help_res.stdout
    assert "status" in help_res.stdout

    res = run_installer(["install"], env=env)
    assert res.returncode == 0, res.stderr

    plugin_dir = gemini_dir / "plugins" / "antigravity-codex-plugin"
    assert plugin_dir.is_dir()
    assert not plugin_dir.is_symlink(), "Plugin directory itself must be a real directory, not a whole-repo symlink"

    installed_names = {entry.name for entry in plugin_dir.iterdir()}
    assert installed_names == EXPECTED_RUNTIME_ITEMS
    assert installed_names.isdisjoint(FORBIDDEN_DEV_ITEMS)

    for name in EXPECTED_RUNTIME_ITEMS:
        installed_path = plugin_dir / name
        assert installed_path.exists(), f"Copied runtime asset {name} must exist"
        assert not installed_path.is_symlink(), f"Default install must copy {name}, not symlink it"
        if (REPO_ROOT / name).is_dir():
            assert installed_path.is_dir()
        else:
            assert installed_path.is_file()
            assert installed_path.read_bytes() == (REPO_ROOT / name).read_bytes()

    assert (plugin_dir / "skills" / "codex-delegate" / "scripts" / "codex_run.py").is_file()
    assert (plugin_dir / "skills" / "codex-roundtable" / "scripts" / "roundtable_ctl.py").is_file()
    assert list(plugin_dir.rglob("__pycache__")) == []
    assert list(plugin_dir.rglob("*.pyc")) == []


def test_reinstall_is_idempotent_replaces_whole_dir_symlink_and_purges_stale_entries(
    tmp_path: Path,
) -> None:
    env, _home, gemini_dir, _cache_dir = make_isolated_env(tmp_path)
    plugins_parent = gemini_dir / "plugins"
    plugins_parent.mkdir(parents=True, exist_ok=True)

    # Simulate an older manual whole-directory symlink pointing to an external dir
    legacy_target = tmp_path / "legacy_plugin_checkout"
    legacy_target.mkdir()
    (legacy_target / "marker.txt").write_text("keep-me", encoding="utf-8")
    plugin_dir = plugins_parent / "antigravity-codex-plugin"
    plugin_dir.symlink_to(legacy_target)

    # Default subcommand (no args) should replace the whole-dir symlink without mutating legacy_target
    res1 = run_installer([], env=env)
    assert res1.returncode == 0, res1.stderr
    assert plugin_dir.is_dir() and not plugin_dir.is_symlink()
    assert {p.name for p in legacy_target.iterdir()} == {"marker.txt"}

    # Add a stale file inside plugin_dir and re-run `install` twice
    (plugin_dir / "GLOSSARY.md").write_text("stale", encoding="utf-8")
    res2 = run_installer(["install"], env=env)
    assert res2.returncode == 0, res2.stderr
    res3 = run_installer(["install"], env=env)
    assert res3.returncode == 0, res3.stderr

    assert {p.name for p in plugin_dir.iterdir()} == EXPECTED_RUNTIME_ITEMS
    # Ensure directory symlinks never created nested self-links inside REPO_ROOT
    assert not (REPO_ROOT / "skills" / "skills").exists()
    assert not (REPO_ROOT / "assets" / "assets").exists()
    assert not (REPO_ROOT / "rules" / "rules").exists()


def test_install_backs_up_standalone_roundtable_skill_safely_across_reruns(
    tmp_path: Path,
) -> None:
    env, _home, gemini_dir, cache_dir = make_isolated_env(tmp_path)

    standalone_dir = gemini_dir / "skills" / "codex-roundtable"
    (standalone_dir / "notes").mkdir(parents=True)
    (standalone_dir / "SKILL.md").write_text("legacy-standalone-v0", encoding="utf-8")
    (standalone_dir / "notes" / "custom.txt").write_text("preserve-me", encoding="utf-8")

    sibling_skill = gemini_dir / "skills" / "other-skill"
    sibling_skill.mkdir(parents=True)
    (sibling_skill / "SKILL.md").write_text("keep-sibling", encoding="utf-8")

    res1 = run_installer(["install"], env=env)
    assert res1.returncode == 0, res1.stderr

    assert not standalone_dir.exists() and not standalone_dir.is_symlink()
    assert (sibling_skill / "SKILL.md").read_text(encoding="utf-8") == "keep-sibling"

    backup_dir = cache_dir / "backup" / "codex-roundtable"
    manifest_path = cache_dir / "backup" / "manifest.json"
    assert (backup_dir / "SKILL.md").read_text(encoding="utf-8") == "legacy-standalone-v0"
    assert (backup_dir / "notes" / "custom.txt").read_text(encoding="utf-8") == "preserve-me"
    assert manifest_path.is_file()
    manifest_1 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_1["original_path"] == str(standalone_dir)
    assert manifest_1["backup_path"] == str(backup_dir)
    assert isinstance(manifest_1.get("backed_up_at"), str) and manifest_1["backed_up_at"]

    # Re-running install when standalone is gone must never clobber the existing backup
    res2 = run_installer(["install"], env=env)
    assert res2.returncode == 0, res2.stderr
    assert (backup_dir / "SKILL.md").read_text(encoding="utf-8") == "legacy-standalone-v0"
    manifest_2 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_2["backed_up_at"] == manifest_1["backed_up_at"]

    # If standalone reappears while primary backup exists, preserve primary backup and archive extra copy
    standalone_dir.mkdir(parents=True)
    (standalone_dir / "SKILL.md").write_text("accidental-second-copy", encoding="utf-8")
    res3 = run_installer(["install"], env=env)
    assert res3.returncode == 0, res3.stderr
    assert not standalone_dir.exists()
    assert (backup_dir / "SKILL.md").read_text(encoding="utf-8") == "legacy-standalone-v0"
    archived_extras = list((cache_dir / "backup").glob("codex-roundtable.*"))
    assert len(archived_extras) == 1
    assert (archived_extras[0] / "SKILL.md").read_text(encoding="utf-8") == "accidental-second-copy"


def test_uninstall_removes_plugin_restores_backup_and_preserves_existing_standalone(
    tmp_path: Path,
) -> None:
    env, _home, gemini_dir, cache_dir = make_isolated_env(tmp_path)

    standalone_dir = gemini_dir / "skills" / "codex-roundtable"
    (standalone_dir / "refs").mkdir(parents=True)
    (standalone_dir / "SKILL.md").write_text("original-standalone-skill", encoding="utf-8")
    (standalone_dir / "refs" / "guide.md").write_text("guide-v1", encoding="utf-8")

    assert run_installer(["install"], env=env).returncode == 0
    plugin_dir = gemini_dir / "plugins" / "antigravity-codex-plugin"
    backup_dir = cache_dir / "backup" / "codex-roundtable"
    assert plugin_dir.is_dir()
    assert backup_dir.is_dir()
    assert not standalone_dir.exists()

    # Uninstall restores standalone skill and removes plugin_dir without touching REPO_ROOT
    un1 = run_installer(["uninstall"], env=env)
    assert un1.returncode == 0, un1.stderr
    assert not plugin_dir.exists() and not plugin_dir.is_symlink()
    assert (standalone_dir / "SKILL.md").read_text(encoding="utf-8") == "original-standalone-skill"
    assert (standalone_dir / "refs" / "guide.md").read_text(encoding="utf-8") == "guide-v1"
    assert not backup_dir.exists()
    assert (REPO_ROOT / "plugin.json").is_file()
    assert (REPO_ROOT / "skills" / "codex-roundtable" / "SKILL.md").is_file()

    # Idempotent second uninstall succeeds and keeps restored standalone skill untouched
    un2 = run_installer(["uninstall"], env=env)
    assert un2.returncode == 0, un2.stderr
    assert (standalone_dir / "SKILL.md").read_text(encoding="utf-8") == "original-standalone-skill"

    # Re-install backs up again; if user manually recreates standalone before uninstall, neither is lost
    assert run_installer(["install"], env=env).returncode == 0
    standalone_dir.mkdir(parents=True)
    (standalone_dir / "SKILL.md").write_text("manual-newer-standalone", encoding="utf-8")

    un3 = run_installer(["uninstall"], env=env)
    assert un3.returncode == 0, un3.stderr
    assert not plugin_dir.exists()
    assert (standalone_dir / "SKILL.md").read_text(encoding="utf-8") == "manual-newer-standalone"
    assert (backup_dir / "SKILL.md").read_text(encoding="utf-8") == "original-standalone-skill"


def test_status_and_default_home_xdg_resolution(tmp_path: Path) -> None:
    xdg_cache = tmp_path / "custom_xdg_cache"
    env, home_dir, expected_gemini_dir, expected_cache_dir = make_isolated_env(
        tmp_path,
        set_explicit_dirs=False,
        xdg_cache_home=xdg_cache,
    )

    standalone_dir = expected_gemini_dir / "skills" / "codex-roundtable"
    standalone_dir.mkdir(parents=True)
    (standalone_dir / "SKILL.md").write_text("xdg-standalone", encoding="utf-8")

    # 1. Status before install
    st_before = run_installer(["status", "--json"], env=env)
    assert st_before.returncode == 0, st_before.stderr
    data_before = json.loads(st_before.stdout)
    assert data_before["installed"] is False
    assert data_before["plugin_dir"] == str(home_dir / ".gemini" / "config" / "plugins" / "antigravity-codex-plugin")
    assert data_before["plugin_dir_exists"] is False
    assert data_before["standalone_skill_present"] is True
    assert data_before["backup_present"] is False

    # 2. Install using default $HOME/.gemini/config and $XDG_CACHE_HOME/codex-delegate
    assert run_installer(["install"], env=env).returncode == 0

    st_kv = run_installer(["status"], env=env)
    assert st_kv.returncode == 0, st_kv.stderr
    assert "installed: true" in st_kv.stdout
    assert "install_mode: copy" in st_kv.stdout
    assert f"plugin_dir: {expected_gemini_dir / 'plugins' / 'antigravity-codex-plugin'}" in st_kv.stdout
    assert "backup_present: true" in st_kv.stdout

    st_json = run_installer(["status", "--json"], env=env)
    assert st_json.returncode == 0, st_json.stderr
    data_after = json.loads(st_json.stdout)
    assert data_after["installed"] is True
    assert data_after["install_mode"] == "copy"
    assert data_after["plugin_dir_exists"] is True
    assert data_after["standalone_skill_present"] is False
    assert data_after["backup_present"] is True
    assert data_after["backup_path"] == str(expected_cache_dir / "backup" / "codex-roundtable")
    for item in EXPECTED_RUNTIME_ITEMS:
        assert data_after["symlinks"][item] is None
        assert data_after["runtime_items"][item] == {
            "present": True,
            "type": "copy",
            "target": None,
        }

    # 3. Status after uninstall
    assert run_installer(["uninstall"], env=env).returncode == 0
    st_un = run_installer(["status", "--json"], env=env)
    assert st_un.returncode == 0, st_un.stderr
    data_un = json.loads(st_un.stdout)
    assert data_un["installed"] is False
    assert data_un["plugin_dir_exists"] is False
    assert data_un["standalone_skill_present"] is True
    assert data_un["backup_present"] is False


def test_installer_and_bilingual_readmes_are_complete_and_free_of_personal_paths() -> None:
    readme_en = REPO_ROOT / "README.md"
    readme_zh = REPO_ROOT / "README.zh-CN.md"
    assert readme_en.is_file(), "README.md must exist"
    assert readme_zh.is_file(), "README.zh-CN.md must exist"

    for path in (INSTALL_SCRIPT, readme_en, readme_zh):
        text = path.read_text(encoding="utf-8")
        assert str(Path.home()) not in text, f"{path.name} must not contain hardcoded home directory path"
        assert "/home/" not in text, f"{path.name} must not contain hardcoded /home/ paths"
        assert "/Users/" not in text, f"{path.name} must not contain hardcoded /Users/ paths"

    en_text = readme_en.read_text(encoding="utf-8")
    zh_text = readme_zh.read_text(encoding="utf-8")

    # Cross-links at top
    assert "README.zh-CN.md" in en_text
    assert "README.md" in zh_text

    # Required English & Chinese technical references across both docs
    shared_required_tokens = [
        "antigravity-codex-plugin",
        "codex-delegate",
        "codex-roundtable",
        "agy plugin install https://github.com/yss-off/antigravity-codex-plugin",
        "install_local.sh",
        "--link",
        "customization://antigravity-codex-plugin",
        "status",
        "runs",
        "start",
        "reply",
        "fork",
        "review",
        "adversarial-review",
        "cancel",
        "cleanup",
        "roundtable_ctl.py",
        "GLOSSARY.md",
        "docs/adr/",
        "0003-pair-complementary-models-with-foreground-human-mediation.md",
        "python3 -m pytest -v",
        "LICENSE",
    ]
    for token in shared_required_tokens:
        assert token in en_text, f"Missing {token!r} in README.md"
        assert token in zh_text, f"Missing {token!r} in README.zh-CN.md"

    # ADR-0003 positioning alignment across READMEs, plugin.json, and dual-theme hero SVGs
    assert "plain-language" in en_text.lower() or "plain language" in en_text.lower()
    assert "complementary" in en_text.lower()
    assert "说人话" in zh_text and "互补" in zh_text
    manifest_text = (REPO_ROOT / "plugin.json").read_text(encoding="utf-8").lower()
    assert "plain-language" in manifest_text and "complementary" in manifest_text
    for svg_name in ("hero-light.svg", "hero-dark.svg"):
        svg_path = REPO_ROOT / ".github" / "assets" / svg_name
        assert svg_path.is_file()
        svg_raw = svg_path.read_text(encoding="utf-8")
        assert "complementary" in svg_raw.lower() and "plain" in svg_raw.lower()

    for doc_name, doc_text in (("README.md", en_text), ("README.zh-CN.md", zh_text)):
        assert not re.search(r"--prompt(?!-file)\b", doc_text), (
            f"{doc_name} must not reference removed inline --prompt option"
        )
        assert "--worktree" not in doc_text, f"{doc_name} must use --write instead of --worktree typo"


def test_self_wipe_guard_refuses_install_and_uninstall_when_plugin_dir_overlaps_repo(
    tmp_path: Path,
) -> None:
    import shutil

    # Create a standalone checkout directly at $GEMINI_CONFIG_DIR/plugins/antigravity-codex-plugin
    real_gemini_dir = tmp_path / "real_gemini_config"
    direct_repo = real_gemini_dir / "plugins" / "antigravity-codex-plugin"
    direct_repo.mkdir(parents=True)
    for item in ("plugin.json", "README.md", "assets", "rules", "skills", "scripts"):
        src = REPO_ROOT / item
        dst = direct_repo / item
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    (direct_repo / ".git").mkdir()
    (direct_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (direct_repo / "tests").mkdir()
    (direct_repo / "tests" / "keep_test.py").write_text("KEEP = True\n", encoding="utf-8")

    # Access GEMINI_CONFIG_DIR through a symlinked path to verify canonical (`pwd -P`) path comparison
    symlink_gemini_dir = tmp_path / "symlink_gemini_config"
    symlink_gemini_dir.symlink_to(real_gemini_dir)

    direct_script = direct_repo / "scripts" / "install_local.sh"
    env_same = {
        "HOME": str(tmp_path / "home"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GEMINI_CONFIG_DIR": str(symlink_gemini_dir),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
    }
    (tmp_path / "home").mkdir()

    # 1. Both `install` and `uninstall` must fail non-zero and preserve .git, scripts, and tests
    res_inst = subprocess.run([str(direct_script), "install"], env=env_same, text=True, capture_output=True, timeout=15)
    assert res_inst.returncode != 0
    assert (direct_repo / ".git" / "HEAD").is_file(), "install must never wipe .git when PLUGIN_DIR == REPO_ROOT"
    assert (direct_repo / "scripts" / "install_local.sh").is_file()
    assert (direct_repo / "tests" / "keep_test.py").is_file()

    res_uninst = subprocess.run(
        [str(direct_script), "uninstall"], env=env_same, text=True, capture_output=True, timeout=15
    )
    assert res_uninst.returncode != 0
    assert (direct_repo / ".git" / "HEAD").is_file(), "uninstall must never wipe repo when PLUGIN_DIR == REPO_ROOT"
    assert (direct_repo / "scripts" / "install_local.sh").is_file()
    assert (direct_repo / "tests" / "keep_test.py").is_file()

    # 2. Also refuse when PLUGIN_DIR lies nested inside REPO_ROOT (even before subdirectories exist)
    nested_gemini_dir = direct_repo / "nested_cfg"
    env_nested = {
        **env_same,
        "GEMINI_CONFIG_DIR": str(nested_gemini_dir),
    }
    res_nested_inst = subprocess.run(
        [str(direct_script), "install"], env=env_nested, text=True, capture_output=True, timeout=15
    )
    assert res_nested_inst.returncode != 0
    assert not nested_gemini_dir.exists()

    res_nested_uninst = subprocess.run(
        [str(direct_script), "uninstall"], env=env_nested, text=True, capture_output=True, timeout=15
    )
    assert res_nested_uninst.returncode != 0


@pytest.fixture
def isolated_checkout(tmp_path: Path) -> Path:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for item in EXPECTED_RUNTIME_ITEMS | {"scripts"}:
        source = REPO_ROOT / item
        if source.is_dir():
            shutil.copytree(source, checkout / item)
        else:
            shutil.copy2(source, checkout / item)
    return checkout


@pytest.mark.parametrize("action", ["install", "uninstall"])
@pytest.mark.parametrize("route", ["cross-existing-parent", "dot", "symlink-and-nested-dotdot"])
def test_installer_refuses_overlap_through_missing_path_components(
    tmp_path: Path, isolated_checkout: Path, action: str, route: str,
) -> None:
    env, *_ = make_isolated_env(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(isolated_checkout, target_is_directory=True)
    env["GEMINI_CONFIG_DIR"] = {
        "cross-existing-parent": f"{tmp_path}/missing/../../{tmp_path.name}/checkout",
        "dot": f"{tmp_path}/missing/./.././checkout",
        "symlink-and-nested-dotdot": f"{tmp_path}/missing/../alias/one/two/../../.",
    }[route]
    result = subprocess.run(
        [str(isolated_checkout / "scripts" / "install_local.sh"), action],
        env=env, text=True, capture_output=True, timeout=15,
    )
    assert result.returncode != 0, result.stdout
    assert "overlaps repository root" in result.stderr
    assert not (tmp_path / "missing").exists()
    assert not (isolated_checkout / "plugins").exists()


def test_install_rechecks_overlap_after_creating_plugin_parent(
    tmp_path: Path, isolated_checkout: Path,
) -> None:
    env, _, config, _ = make_isolated_env(tmp_path)
    config.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mkdir = bin_dir / "mkdir"
    mkdir.write_text(
        '#!/usr/bin/env bash\n'
        'if [[ "${*: -1}" == "$PLUGIN_PARENT" ]]; then\n'
        '  ln -s "$CHECKOUT" "$PLUGIN_PARENT"\n'
        'else\n'
        '  exec "$REAL_MKDIR" "$@"\n'
        'fi\n',
        encoding="utf-8",
    )
    mkdir.chmod(0o755)
    env.update(
        PATH=f"{bin_dir}:{env['PATH']}", REAL_MKDIR=shutil.which("mkdir"),
        PLUGIN_PARENT=str(config / "plugins"), CHECKOUT=str(isolated_checkout),
    )
    result = subprocess.run(
        [str(isolated_checkout / "scripts" / "install_local.sh"), "install"],
        env=env, text=True, capture_output=True, timeout=15,
    )
    assert result.returncode != 0, result.stdout
    assert "overlaps repository root" in result.stderr
    assert not (isolated_checkout / "antigravity-codex-plugin").exists()


@pytest.mark.parametrize(
    ("failure", "existing_install"),
    [
        ("copy", True),
        ("incomplete-copy", True),
        ("link", True),
        ("standalone-move", True),
        ("manifest", True),
        ("publish", True),
        ("signal-after-publish", True),
        ("publish", False),
        ("signal-after-publish", False),
    ],
)
def test_failed_install_restores_plugin_standalone_skills_and_backup_manifest(
    tmp_path: Path, failure: str, existing_install: bool,
) -> None:
    env, _, config, cache = make_isolated_env(tmp_path)
    plugin = config / "plugins" / "antigravity-codex-plugin"
    roundtable = config / "skills" / "codex-roundtable"
    delegate = config / "skills" / "codex-delegate"
    if existing_install:
        roundtable.mkdir(parents=True)
        (roundtable / "SKILL.md").write_text("primary backup", encoding="utf-8")
        initial = run_installer(["install", "--link"], env=env)
        assert initial.returncode == 0, initial.stderr
        (plugin / "local-only").write_text("old installation", encoding="utf-8")
    roundtable.mkdir(parents=True)
    (roundtable / "SKILL.md").write_text("standalone duplicate", encoding="utf-8")
    delegate.symlink_to(tmp_path / "dangling-skill", target_is_directory=True)

    backup = cache / "backup"
    original_backup_entries = {path.relative_to(backup) for path in backup.rglob("*")}
    original_backup_files = {
        path: (backup / path).read_bytes()
        for path in original_backup_entries if (backup / path).is_file()
    }
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "fault-triggered"
    for command in ("cat", "cp", "ln", "mv"):
        wrapper = bin_dir / command
        wrapper.write_text(
            """#!/usr/bin/env bash
set -euo pipefail
command_name="${0##*/}"
last_arg="${*: -1}"
real_command="$(PATH="$ORIGINAL_PATH" command -v "$command_name")"
if [[ ! -f "$FAULT_MARKER" ]]; then
  case "$FAULT:$command_name" in
    copy:cp|incomplete-copy:cp) [[ "$last_arg" == */skills ]] || exec "$real_command" "$@" ;;
    link:ln) [[ "$last_arg" == */skills ]] || exec "$real_command" "$@" ;;
    standalone-move:mv) [[ "$last_arg" == "$BACKUP_DELEGATE" ]] || exec "$real_command" "$@" ;;
    manifest:cat) [[ "$last_arg" == */.meta.codex-delegate.json ]] || exec "$real_command" "$@" ;;
    publish:mv|signal-after-publish:mv)
      [[ "$last_arg" == "$PLUGIN_SLOT" ]] || exec "$real_command" "$@" ;;
    *) exec "$real_command" "$@" ;;
  esac
  touch "$FAULT_MARKER"
  if [[ "$FAULT" == incomplete-copy ]]; then
    mkdir "$last_arg"
    exit 0
  fi
  if [[ "$FAULT" == signal-after-publish ]]; then
    "$real_command" "$@"
    kill -TERM "$PPID"
    exit 0
  fi
  echo "injected $FAULT failure" >&2
  exit 42
fi
exec "$real_command" "$@"
""",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    env.update(
        ORIGINAL_PATH=env["PATH"], PATH=f"{bin_dir}:{env['PATH']}",
        FAULT=failure, FAULT_MARKER=str(marker), PLUGIN_SLOT=str(plugin),
        BACKUP_DELEGATE=str(backup / "codex-delegate"),
    )

    result = run_installer(["install", "--link" if failure == "link" else "--copy"], env=env)
    expected_code = {"signal-after-publish": 143, "incomplete-copy": 1}.get(failure, 42)
    assert result.returncode == expected_code, result
    assert marker.is_file()
    assert "[OK] Installed" not in result.stdout
    if existing_install:
        assert {path.name for path in plugin.iterdir()} == EXPECTED_RUNTIME_ITEMS | {"local-only"}
        assert (plugin / "local-only").read_text(encoding="utf-8") == "old installation"
        for name in EXPECTED_RUNTIME_ITEMS:
            assert (plugin / name).readlink() == REPO_ROOT / name
    else:
        assert not plugin.exists()
        assert not backup.exists()
    assert (roundtable / "SKILL.md").read_text(encoding="utf-8") == "standalone duplicate"
    assert delegate.readlink() == tmp_path / "dangling-skill"
    assert {path.relative_to(backup) for path in backup.rglob("*")} == original_backup_entries
    for path, content in original_backup_files.items():
        assert (backup / path).read_bytes() == content
    assert set((config / "skills").iterdir()) == {roundtable, delegate}
    assert list(plugin.parent.iterdir()) == ([plugin] if existing_install else [])

    retry = run_installer(["install", "--copy"], env=env)
    assert retry.returncode == 0, retry.stderr
    assert not (plugin / "local-only").exists()
    assert not (plugin / "skills").is_symlink()
    assert not roundtable.exists()
    assert not delegate.is_symlink()
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["skills"]) == {"codex-roundtable", "codex-delegate"}
    assert list(plugin.parent.iterdir()) == [plugin]


def test_install_and_uninstall_backup_and_restore_both_standalone_skills_and_escape_tabs_cr(
    tmp_path: Path,
) -> None:
    # Include \t and \r in cache dir name to exercise json_escape on \t and \r
    tricky_cache_dir = tmp_path / "cache\twith\rcars"
    gemini_dir = tmp_path / "gemini\tconfig"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = {
        "HOME": str(home_dir),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GEMINI_CONFIG_DIR": str(gemini_dir),
        "CODEX_DELEGATE_CACHE_DIR": str(tricky_cache_dir),
    }

    rt_skill = gemini_dir / "skills" / "codex-roundtable"
    del_skill = gemini_dir / "skills" / "codex-delegate"
    rt_skill.mkdir(parents=True)
    del_skill.mkdir(parents=True)
    (rt_skill / "SKILL.md").write_text("standalone-roundtable-v1", encoding="utf-8")
    (del_skill / "SKILL.md").write_text("standalone-delegate-v1", encoding="utf-8")

    # 1. Install backs up BOTH standalone codex-roundtable and codex-delegate
    res_inst = run_installer(["install"], env=env)
    assert res_inst.returncode == 0, res_inst.stderr
    assert not rt_skill.exists() and not rt_skill.is_symlink()
    assert not del_skill.exists() and not del_skill.is_symlink()

    rt_backup = tricky_cache_dir / "backup" / "codex-roundtable"
    del_backup = tricky_cache_dir / "backup" / "codex-delegate"
    assert (rt_backup / "SKILL.md").read_text(encoding="utf-8") == "standalone-roundtable-v1"
    assert (del_backup / "SKILL.md").read_text(encoding="utf-8") == "standalone-delegate-v1"

    # Verify manifest.json and status --json are valid JSON even with \t and \r in paths
    manifest = json.loads((tricky_cache_dir / "backup" / "manifest.json").read_text(encoding="utf-8"))
    assert "skills" in manifest
    assert manifest["skills"]["codex-roundtable"]["backup_path"] == str(rt_backup)
    assert manifest["skills"]["codex-delegate"]["backup_path"] == str(del_backup)

    st_res = run_installer(["status", "--json"], env=env)
    assert st_res.returncode == 0, st_res.stderr
    st_data = json.loads(st_res.stdout)
    assert st_data["installed"] is True
    assert st_data["gemini_config_dir"] == str(gemini_dir)
    assert st_data["backup_present"] is True
    assert st_data["standalone_skill_present"] is False

    # If standalone codex-delegate reappears before reinstall, primary backup stays intact and extra copy is archived
    del_skill.mkdir(parents=True)
    (del_skill / "SKILL.md").write_text("duplicate-delegate-v2", encoding="utf-8")
    res_reinst = run_installer(["install"], env=env)
    assert res_reinst.returncode == 0, res_reinst.stderr
    assert not del_skill.exists()
    assert (del_backup / "SKILL.md").read_text(encoding="utf-8") == "standalone-delegate-v1"
    del_extras = list((tricky_cache_dir / "backup").glob("codex-delegate.*"))
    assert len(del_extras) == 1
    assert (del_extras[0] / "SKILL.md").read_text(encoding="utf-8") == "duplicate-delegate-v2"

    # 2. Uninstall restores BOTH standalone skills cleanly
    res_uninst = run_installer(["uninstall"], env=env)
    assert res_uninst.returncode == 0, res_uninst.stderr
    assert (rt_skill / "SKILL.md").read_text(encoding="utf-8") == "standalone-roundtable-v1"
    assert (del_skill / "SKILL.md").read_text(encoding="utf-8") == "standalone-delegate-v1"
    assert not rt_backup.exists()
    assert not del_backup.exists()


def test_link_mode_switching_broken_copy_detection_and_flag_validation(tmp_path: Path) -> None:
    env, _home, gemini_dir, _cache_dir = make_isolated_env(tmp_path)
    plugin_dir = gemini_dir / "plugins" / "antigravity-codex-plugin"

    # 1. Invalid option combinations fail with exit code 2
    assert run_installer(["status", "--link"], env=env).returncode == 2
    assert run_installer(["uninstall", "--link"], env=env).returncode == 2
    assert run_installer(["install", "--copy", "--link"], env=env).returncode == 2
    assert run_installer(["--json"], env=env).returncode == 2

    # 2. `--link` (with or without explicit `install`) creates dev-mode symlinks
    res_link = run_installer(["--link"], env=env)
    assert res_link.returncode == 0, res_link.stderr
    for name in EXPECTED_RUNTIME_ITEMS:
        link_path = plugin_dir / name
        assert link_path.is_symlink()
        assert link_path.resolve() == (REPO_ROOT / name).resolve()

    st_link = json.loads(run_installer(["status", "--json"], env=env).stdout)
    assert st_link["installed"] is True
    assert st_link["install_mode"] == "link"
    for name in EXPECTED_RUNTIME_ITEMS:
        assert Path(st_link["symlinks"][name]).resolve() == (REPO_ROOT / name).resolve()
        assert st_link["runtime_items"][name]["type"] == "symlink"
        assert st_link["runtime_items"][name]["present"] is True

    # 3. Switching from `--link` to default `copy` replaces symlinks with independent copies
    #    without mutating REPO_ROOT or creating nested skills/skills directories
    res_copy = run_installer(["install"], env=env)
    assert res_copy.returncode == 0, res_copy.stderr
    for name in EXPECTED_RUNTIME_ITEMS:
        item_path = plugin_dir / name
        assert item_path.exists() and not item_path.is_symlink()
    assert not (REPO_ROOT / "skills" / "skills").exists()
    assert not (REPO_ROOT / "rules" / "rules").exists()
    assert not (REPO_ROOT / "assets" / "assets").exists()

    # Mutating copied file does not mutate REPO_ROOT
    copied_readme = plugin_dir / "README.md"
    original_repo_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    copied_readme.write_text("local-copy-edit", encoding="utf-8")
    assert (REPO_ROOT / "README.md").read_text(encoding="utf-8") == original_repo_readme

    # Deleting an essential inner runtime script marks the copy installation broken
    (plugin_dir / "skills" / "codex-delegate" / "scripts" / "codex_run.py").unlink()
    st_broken_kv = run_installer(["status"], env=env)
    assert "install_mode: broken" in st_broken_kv.stdout
    assert "item_skills: broken" in st_broken_kv.stdout
    st_broken = json.loads(run_installer(["status", "--json"], env=env).stdout)
    assert st_broken["installed"] is False
    assert st_broken["install_mode"] == "broken"

    # 4. Switching back to `install --link` repairs cleanly back to symlink mode
    res_relink = run_installer(["install", "--link"], env=env)
    assert res_relink.returncode == 0, res_relink.stderr
    st_relink = json.loads(run_installer(["status", "--json"], env=env).stdout)
    assert st_relink["installed"] is True
    assert st_relink["install_mode"] == "link"
    assert (REPO_ROOT / "skills" / "codex-delegate" / "scripts" / "codex_run.py").is_file()


def test_guard_refuses_overlap_through_symlink_with_trailing_newline(tmp_path: Path) -> None:
    # 1. Symlink to config dir ending with newline + nested repo
    real_root = tmp_path / "cfg-nl\n"
    nested_repo = real_root / "plugins" / "antigravity-codex-plugin" / "nested-repo"
    nested_repo.mkdir(parents=True)
    for item in ("plugin.json", "README.md", "assets", "rules", "skills", "scripts"):
        src = REPO_ROOT / item
        dst = nested_repo / item
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    (nested_repo / ".git").mkdir()
    (nested_repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    cfg_link = tmp_path / "config-link"
    cfg_link.symlink_to(real_root)
    env = {
        "HOME": str(tmp_path / "home"),
        "GEMINI_CONFIG_DIR": str(cfg_link),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
        "PATH": os.environ.get("PATH", ""),
    }
    nested_installer = nested_repo / "scripts" / "install_local.sh"
    for subcmd in ("install", "uninstall"):
        res = subprocess.run(
            [str(nested_installer), subcmd],
            cwd=str(nested_repo),
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert res.returncode != 0, f"{subcmd} must refuse trailing-newline symlink overlap"
        assert "overlaps repository root" in res.stderr
        assert (nested_repo / "plugin.json").is_file()

    # 2. Checkout directory name itself ending in trailing newline preserves REPO_ROOT accurately
    nl_repo = tmp_path / "checkout-nl\n"
    nl_repo.mkdir()
    for item in ("plugin.json", "README.md", "assets", "rules", "skills", "scripts"):
        src = REPO_ROOT / item
        dst = nl_repo / item
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    nl_env = {
        "HOME": str(tmp_path / "home2"),
        "GEMINI_CONFIG_DIR": str(tmp_path / "cfg2"),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache2"),
        "PATH": os.environ.get("PATH", ""),
    }
    res_nl = subprocess.run(
        [str(nl_repo / "scripts" / "install_local.sh"), "install"],
        cwd=str(nl_repo),
        env=nl_env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert res_nl.returncode == 0, res_nl.stderr
    assert (tmp_path / "cfg2" / "plugins" / "antigravity-codex-plugin" / "plugin.json").is_file()


def test_uninstall_respects_active_install_lock(tmp_path: Path) -> None:
    import fcntl

    env, _, config, cache = make_isolated_env(tmp_path)
    standalone = config / "skills" / "codex-roundtable"
    standalone.mkdir(parents=True)
    (standalone / "SKILL.md").write_text("my standalone", encoding="utf-8")
    assert run_installer(["install"], env=env).returncode == 0

    plugin_parent = config / "plugins"
    lock_dir = plugin_parent / ".antigravity-codex-plugin.install.lock"
    lock_dir.mkdir()
    (lock_dir / "owner.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    with (lock_dir / "flock").open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Also test invoking from a symlink alias
        cfg_alias = tmp_path / "cfg-alias"
        cfg_alias.symlink_to(config)
        alias_env = dict(env, GEMINI_CONFIG_DIR=str(cfg_alias))
        res = run_installer(["uninstall"], env=alias_env)
        assert res.returncode != 0
        assert "Could not acquire installation lock" in res.stderr
        assert (plugin_parent / "antigravity-codex-plugin" / "plugin.json").is_file()
        assert not standalone.exists()
        assert (cache / "backup" / "codex-roundtable" / "SKILL.md").is_file()

    # Refuses a symlink placed at the lock path without truncating its target!
    shutil.rmtree(lock_dir)
    innocent = tmp_path / "innocent.txt"
    innocent.write_text("do not truncate me", encoding="utf-8")
    lock_dir.symlink_to(innocent)
    res_sym = run_installer(["uninstall"], env=env)
    assert res_sym.returncode != 0
    assert innocent.read_text(encoding="utf-8") == "do not truncate me"
    lock_dir.unlink()

    # Real concurrent install holds .install.lock AFTER recovery scan and blocks a second installer/uninstaller!
    bin_dir = tmp_path / "hold-bin"
    bin_dir.mkdir()
    started_flag = tmp_path / "install1-in-critical-section"
    release_flag = tmp_path / "install1-release"
    cp_wrap = bin_dir / "cp"
    cp_wrap.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
real_cp="$(PATH="$ORIGINAL_PATH" command -v cp)"
if [[ "${*: -1}" == */skills && ! -f "$HOLD_STARTED" ]]; then
  : > "$HOLD_STARTED"
  for _ in $(seq 1 100); do
    [[ -f "$HOLD_RELEASE" ]] && break
    sleep 0.05
  done
fi
exec "$real_cp" "$@"
""",
        encoding="utf-8",
    )
    cp_wrap.chmod(0o755)
    hold_env = dict(
        env,
        ORIGINAL_PATH=env["PATH"],
        PATH=f"{bin_dir}:{env['PATH']}",
        HOLD_STARTED=str(started_flag),
        HOLD_RELEASE=str(release_flag),
    )
    proc = subprocess.Popen(
        [str(INSTALL_SCRIPT), "install"],
        cwd=str(REPO_ROOT),
        env=hold_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        for _ in range(100):
            if started_flag.is_file():
                break
            import time
            time.sleep(0.05)
        assert started_flag.is_file(), "install 1 did not reach staging critical section"
        assert lock_dir.is_dir(), ".install.lock must survive recover_abandoned_transactions!"
        res_race = run_installer(["install"], env=env)
        assert res_race.returncode != 0
        assert "Could not acquire installation lock" in res_race.stderr
    finally:
        release_flag.write_text("go\n", encoding="utf-8")
        out1, err1 = proc.communicate(timeout=30)
    assert proc.returncode == 0, err1

    # Shared cache between two different config roots: Config B uninstall does NOT steal Config A's backup,
    # and if .backup.lock is held, Config B uninstall fails BEFORE removing Config B's plugin!
    config_b = tmp_path / "config-b"
    env_b = dict(env, GEMINI_CONFIG_DIR=str(config_b))
    assert run_installer(["install"], env=env_b).returncode == 0
    backup_lock = cache / "backup" / ".antigravity-codex-plugin.backup.lock"
    backup_lock.mkdir()
    (backup_lock / "owner.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    with (backup_lock / "flock").open("a+", encoding="utf-8") as blf:
        fcntl.flock(blf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        res_b_busy = run_installer(["uninstall"], env=env_b)
        assert res_b_busy.returncode != 0
        assert (config_b / "plugins" / "antigravity-codex-plugin" / "plugin.json").is_file()
    shutil.rmtree(backup_lock)

    res_b_un = run_installer(["uninstall"], env=env_b)
    assert res_b_un.returncode == 0, res_b_un.stderr
    assert not (config_b / "skills" / "codex-roundtable").exists()
    assert (cache / "backup" / "codex-roundtable" / "SKILL.md").read_text(encoding="utf-8") == "my standalone"


def test_install_and_uninstall_recover_from_sigkill_abandoned_lock(tmp_path: Path) -> None:
    env, _, config, cache = make_isolated_env(tmp_path)
    plugin_dir = config / "plugins" / "antigravity-codex-plugin"
    standalone = config / "skills" / "codex-roundtable"
    standalone.mkdir(parents=True)
    (standalone / "SKILL.md").write_text("original standalone", encoding="utf-8")
    assert run_installer(["install"], env=env).returncode == 0
    (plugin_dir / "marker.txt").write_text("prior install", encoding="utf-8")

    # Simulate a SIGKILL crash right after moving PLUGIN_DIR -> previous and before publish,
    # INCLUDING an abandoned standalone skill backup + retry with a DIFFERENT cache dir!
    plugin_parent = config / "plugins"
    backup_root = cache / "backup"
    stale_dir = plugin_parent / ".antigravity-codex-plugin.tx.DEAD01"
    stale_dir.mkdir()
    (stale_dir / "owner.pid").write_text("999999\n", encoding="utf-8")
    staged_dir = stale_dir / "staged"
    staged_dir.mkdir()
    (staged_dir / "incomplete").write_text("partial", encoding="utf-8")
    shutil.move(str(plugin_dir), str(stale_dir / "previous"))

    # Simulate an abandoned cross-fs rollback that already restored held but left orphan backup copy!
    orphan_backup_stage = backup_root / ".antigravity-codex-plugin.backup.DEAD01"
    orphan_backup_stage.mkdir(parents=True)
    orphan_hold = (config / "skills") / ".antigravity-codex-plugin.hold.DEAD01"
    orphan_hold.mkdir(parents=True)
    (orphan_backup_stage / "mode.codex-delegate").write_text("cross_fs\n", encoding="utf-8")
    (orphan_backup_stage / "destination.codex-delegate").write_text("codex-delegate\n", encoding="utf-8")
    (backup_root / "codex-delegate").mkdir(parents=True)
    (backup_root / "codex-delegate" / "SKILL.md").write_text("orphan copy", encoding="utf-8")

    (stale_dir / "state.nul").write_bytes(
        f"{backup_root.resolve()}\0{(config / 'skills').resolve()}\0{orphan_backup_stage.name}\0{orphan_hold.name}\0false\0false\0".encode("utf-8")
    )
    assert not plugin_dir.exists()

    # Retry uninstall using a DIFFERENT cache dir — must recover previous plugin (with marker!) and remove
    # the orphan backup from the ORIGINAL backup_root without touching the new cache dir!
    other_cache = tmp_path / "other-cache"
    res_un = run_installer(["uninstall"], env=dict(env, CODEX_DELEGATE_CACHE_DIR=str(other_cache)))
    assert res_un.returncode == 0, res_un.stderr
    assert not stale_dir.exists()
    assert not orphan_backup_stage.exists()
    assert not orphan_hold.exists()
    assert not (backup_root / "codex-delegate").exists()
    assert not other_cache.exists()
    assert (backup_root / "codex-roundtable" / "SKILL.md").is_file()

    # Also test recovering previous plugin cleanly on subsequent install (preserving original state before swap)
    assert run_installer(["install"], env=env).returncode == 0
    assert (plugin_dir / "plugin.json").is_file()

    # Cross-fs recovery when backup volume is missing/unmounted MUST restore held original and NEVER delete it!
    stale_unmounted = plugin_parent / ".antigravity-codex-plugin.tx.UNMNT1"
    stale_unmounted.mkdir()
    held_dir = (config / "skills") / ".antigravity-codex-plugin.hold.UNMNT1"
    held_skill = held_dir / "codex-delegate"
    held_skill.mkdir(parents=True)
    (held_skill / "SKILL.md").write_text("only original copy", encoding="utf-8")
    missing_backup_root = tmp_path / "unmounted-drive" / "backup"
    (stale_unmounted / "state.nul").write_bytes(
        f"{missing_backup_root}\0{(config / 'skills').resolve()}\0.antigravity-codex-plugin.backup.UNMNT1\0{held_dir.name}\0false\0false\0".encode("utf-8")
    )
    res_unmnt = run_installer(["install"], env=env)
    assert res_unmnt.returncode != 0
    assert (config / "skills" / "codex-delegate" / "SKILL.md").read_text(encoding="utf-8") == "only original copy"
    assert stale_unmounted.exists()


def test_same_fs_backup_preserves_hardlinks_and_cross_fs_fallback_restores_on_copy_failure(
    tmp_path: Path,
) -> None:
    env, _, config, cache = make_isolated_env(tmp_path)
    standalone = config / "skills" / "codex-roundtable"
    standalone.mkdir(parents=True)
    file_a = standalone / "a.txt"
    file_b = standalone / "b.txt"
    file_a.write_text("shared inode data", encoding="utf-8")
    os.link(file_a, file_b)
    orig_ino = file_a.stat().st_ino
    assert file_b.stat().st_ino == orig_ino

    assert run_installer(["install"], env=env).returncode == 0
    assert run_installer(["uninstall"], env=env).returncode == 0
    assert file_a.stat().st_ino == orig_ino
    assert file_b.stat().st_ino == orig_ino

    # Simulate cross-filesystem backup (ln probe fails) + cp failure mid-backup -> restores original intact
    bin_dir = tmp_path / "cross-bin"
    bin_dir.mkdir()
    ln_wrap = bin_dir / "ln"
    ln_wrap.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
real_ln="$(PATH="$ORIGINAL_PATH" command -v ln)"
if [[ "${*: -1}" == */.fsprobe ]]; then
  exit 1
fi
exec "$real_ln" "$@"
""",
        encoding="utf-8",
    )
    ln_wrap.chmod(0o755)
    cp_wrap = bin_dir / "cp"
    cp_wrap.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
real_cp="$(PATH="$ORIGINAL_PATH" command -v cp)"
if [[ "${*: -1}" == */copy.codex-roundtable ]]; then
  echo "simulated EXDEV copy failure" >&2
  exit 43
fi
exec "$real_cp" "$@"
""",
        encoding="utf-8",
    )
    cp_wrap.chmod(0o755)
    cross_env = dict(env, ORIGINAL_PATH=env["PATH"], PATH=f"{bin_dir}:{env['PATH']}")
    res = run_installer(["install"], env=cross_env)
    assert res.returncode == 43
    assert file_a.is_file() and file_a.stat().st_ino == orig_ino
    assert file_b.is_file() and file_b.stat().st_ino == orig_ino
    assert not (cache / "backup").exists()







