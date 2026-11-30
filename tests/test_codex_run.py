from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "skills" / "codex-delegate" / "scripts" / "codex_run.py"


def write_executable(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def make_version_shim(path: Path, version_label: str) -> Path:
    return write_executable(
        path,
        f"#!{sys.executable}\nimport sys\nif '--version' in sys.argv:\n    print({version_label!r})\n    sys.exit(0)\nsys.exit(0)\n",
    )


def run_cli(args: list[str], *, env: dict[str, str], input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        env=env,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=15,
    )


def test_script_is_executable_and_free_of_hardcoded_personal_paths() -> None:
    assert SCRIPT_PATH.is_file(), f"Expected runner script at {SCRIPT_PATH}"
    assert os.access(SCRIPT_PATH, os.X_OK), "codex_run.py must be executable (chmod +x)"
    lines = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()
    assert lines and lines[0] == "#!/usr/bin/env python3"
    full_source = "\n".join(lines)
    assert "/home/" not in full_source, "codex_run.py must not contain hardcoded /home/ paths"
    assert "/Users/" not in full_source, "codex_run.py must not contain hardcoded /Users/ paths"


def test_status_resolves_launcher_priority_chain(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    cache_dir = tmp_path / "cache"
    sys_bin = tmp_path / "sys_bin"
    sys_bin.mkdir()
    base_env = {
        "HOME": str(home),
        "PATH": str(sys_bin),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    # 1. Nothing installed anywhere -> non-zero exit and ok=False
    res_missing = run_cli(["status"], env=base_env)
    assert res_missing.returncode != 0
    data_missing = json.loads(res_missing.stdout)
    assert data_missing["ok"] is False
    assert data_missing["resolution_source"] == "missing"

    # 2. Only system PATH has codex -> resolves system_path
    sys_codex = make_version_shim(sys_bin / "codex", "codex-cli 0.100.0-sys")
    res_sys = run_cli(["status"], env=base_env)
    assert res_sys.returncode == 0, res_sys.stderr
    data_sys = json.loads(res_sys.stdout)
    assert data_sys["ok"] is True
    assert data_sys["resolution_source"] == "system_path"
    assert data_sys["launcher_path"] == str(sys_codex)
    assert data_sys["version"] == "codex-cli 0.100.0-sys"

    # 3. Multiple NVM versions installed -> picks newest @openai/codex semver over system PATH
    nvm_old = home / ".nvm" / "versions" / "node" / "v20.11.0"
    make_version_shim(nvm_old / "bin" / "codex", "codex-cli 0.150.0-nvm-old")
    old_pkg = nvm_old / "lib" / "node_modules" / "@openai" / "codex" / "package.json"
    old_pkg.parent.mkdir(parents=True, exist_ok=True)
    old_pkg.write_text(json.dumps({"name": "@openai/codex", "version": "0.150.0"}), encoding="utf-8")

    nvm_new = home / ".nvm" / "versions" / "node" / "v22.2.0"
    nvm_new_bin = make_version_shim(nvm_new / "bin" / "codex", "codex-cli 0.172.0-nvm-new")
    new_pkg = nvm_new / "lib" / "node_modules" / "@openai" / "codex" / "package.json"
    new_pkg.parent.mkdir(parents=True, exist_ok=True)
    new_pkg.write_text(json.dumps({"name": "@openai/codex", "version": "0.172.0"}), encoding="utf-8")

    res_nvm = run_cli(["status"], env=base_env)
    assert res_nvm.returncode == 0, res_nvm.stderr
    data_nvm = json.loads(res_nvm.stdout)
    assert data_nvm["ok"] is True
    assert data_nvm["resolution_source"] == "nvm"
    assert data_nvm["launcher_path"] == str(nvm_new_bin)
    assert data_nvm["version"] == "codex-cli 0.172.0-nvm-new"

    # 4. ~/.local/bin/codex exists -> takes priority over NVM and delegates cleanly via PATH
    local_launcher = make_version_shim(home / ".local" / "bin" / "codex", "codex-cli 0.172.0-local")
    res_local = run_cli(["status"], env=base_env)
    assert res_local.returncode == 0, res_local.stderr
    data_local = json.loads(res_local.stdout)
    assert data_local["ok"] is True
    assert data_local["resolution_source"] == "local_launcher"
    assert data_local["launcher_path"] == str(local_launcher)
    assert data_local["version"] == "codex-cli 0.172.0-local"

    # 5. Explicit CODEX_BIN override -> highest priority over ~/.local/bin/codex
    override_bin = make_version_shim(tmp_path / "custom" / "my-codex", "codex-cli 0.999.0-override")
    override_env = {**base_env, "CODEX_BIN": str(override_bin)}
    res_override = run_cli(["status"], env=override_env)
    assert res_override.returncode == 0, res_override.stderr
    data_override = json.loads(res_override.stdout)
    assert data_override["ok"] is True
    assert data_override["resolution_source"] == "CODEX_BIN"
    assert data_override["launcher_path"] == str(override_bin)
    assert data_override["version"] == "codex-cli 0.999.0-override"


def test_status_reports_proxy_wrapper_underlying_binary_and_config_defaults(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    sys_bin = tmp_path / "sys_bin"
    sys_bin.mkdir()

    # Underlying NVM codex binary
    nvm_bin = make_version_shim(
        home / ".nvm" / "versions" / "node" / "v22.4.0" / "bin" / "codex",
        "codex-cli 0.172.0",
    )

    # Scoped proxy env file + ~/.local/bin/codex wrapper that delegates to underlying codex on PATH
    proxy_env_file = home / ".config" / "codex" / "clash-proxy.env"
    proxy_env_file.parent.mkdir(parents=True, exist_ok=True)
    proxy_env_file.write_text("export HTTPS_PROXY=http://127.0.0.1:7890\n", encoding="utf-8")

    local_wrapper = write_executable(
        home / ".local" / "bin" / "codex",
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "# Proxy wrapper forwarding to next codex in PATH\n"
        "self_stat = os.stat(sys.argv[0])\n"
        "for entry in os.environ.get('PATH', '').split(os.pathsep):\n"
        "    cand = os.path.join(entry, 'codex')\n"
        "    if os.path.isfile(cand) and os.access(cand, os.X_OK):\n"
        "        if not os.path.samestat(os.stat(cand), self_stat):\n"
        "            sys.exit(subprocess.call([cand, *sys.argv[1:]]))\n"
        "sys.exit(127)\n",
    )

    # Top-level config.toml defaults + nested table that should NOT overwrite top-level defaults
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        '# User Codex defaults\n'
        'model = "gpt-5.4"\n'
        'sandbox_mode = "danger-full-access" # inline comment\n'
        "model_reasoning_effort = 'xhigh'\n"
        'approval_policy = "never"\n'
        "\n"
        '[projects."/some/project"]\n'
        'model = "gpt-4.1-mini"\n'
        'sandbox_mode = "read-only"\n',
        encoding="utf-8",
    )

    explicit_cache = tmp_path / "cli_cache_override"
    env = {
        "HOME": str(home),
        "PATH": str(sys_bin),
        "XDG_CACHE_HOME": str(tmp_path / "xdg_cache"),
    }

    res = run_cli(["status", "--cache-dir", str(explicit_cache)], env=env)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)

    assert data["ok"] is True
    assert data["resolution_source"] == "local_launcher"
    assert data["launcher_path"] == str(local_wrapper)
    assert data["resolved_binary"] == str(nvm_bin)
    assert data["version"] == "codex-cli 0.172.0"
    assert data["cache_dir"] == str(explicit_cache)

    proxy = data["proxy_launcher"]
    assert proxy["detected"] is True
    assert proxy["local_launcher_exists"] is True
    assert proxy["proxy_env_exists"] is True
    assert proxy["proxy_env_path"] == str(proxy_env_file)

    cfg = data["config"]
    assert cfg["exists"] is True
    assert cfg["config_path"] == str(codex_cfg)
    assert cfg["model"] == "gpt-5.4"
    assert cfg["sandbox_mode"] == "danger-full-access"
    assert cfg["model_reasoning_effort"] == "xhigh"
    assert cfg["reasoning_effort"] == "xhigh"
    assert cfg["approval_policy"] == "never"


def make_fake_codex(bin_path: Path) -> Path:
    """Create a realistic fake codex CLI shim controlled via FAKE_CODEX_* env vars."""
    script = f"""#!{sys.executable}
import json
import os
import subprocess
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
if "--version" in argv:
    print("codex-cli 0.172.0-fake")
    sys.exit(0)

capture_path = os.environ.get("FAKE_CODEX_CAPTURE")
stdin_data = sys.stdin.read() if not sys.stdin.isatty() else ""

out_file = None
cwd_override = None
for idx, arg in enumerate(argv):
    if arg in ("-o", "--output-last-message") and idx + 1 < len(argv):
        out_file = argv[idx + 1]
    elif arg in ("-C", "--cd") and idx + 1 < len(argv):
        cwd_override = argv[idx + 1]

effective_dir = Path(cwd_override) if cwd_override else Path(os.getcwd())

if capture_path:
    Path(capture_path).write_text(
        json.dumps(
            {{
                "argv": argv,
                "cwd": os.getcwd(),
                "effective_dir": str(effective_dir),
                "stdin": stdin_data,
                "out_file": out_file,
            }},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

write_rel = os.environ.get("FAKE_CODEX_WRITE_RELPATH")
if write_rel:
    target_write = effective_dir / write_rel
    target_write.parent.mkdir(parents=True, exist_ok=True)
    target_write.write_text(os.environ.get("FAKE_CODEX_WRITE_CONTENT", "written\\n"), encoding="utf-8")

grandchild_pid_file = os.environ.get("FAKE_CODEX_SPAWN_SLEEP_PID_FILE")
if grandchild_pid_file:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    Path(grandchild_pid_file).write_text(str(child.pid), encoding="utf-8")

sleep_sec = float(os.environ.get("FAKE_CODEX_SLEEP_SECONDS", "0"))
if sleep_sec > 0:
    time.sleep(sleep_sec)

stderr_msg = os.environ.get("FAKE_CODEX_STDERR", "\\x1b[36mReading repository files...\\x1b[0m\\n")
if stderr_msg:
    sys.stderr.write(stderr_msg)
    sys.stderr.flush()

exit_code = int(os.environ.get("FAKE_CODEX_EXIT_CODE", "0"))
thread_id = os.environ.get("FAKE_CODEX_THREAD_ID", "0195f3a0-1111-7222-8333-444455556666")
reply_body = os.environ.get("FAKE_CODEX_RESPONSE", "Verified module seam cleanly.")
body_file = os.environ.get("FAKE_CODEX_RESPONSE_FILE")
if body_file:
    reply_body = Path(body_file).read_text(encoding="utf-8")

if exit_code != 0:
    err_text = os.environ.get("FAKE_CODEX_ERROR_EVENT", "Simulated upstream failure")
    print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
    print(json.dumps({{"type": "turn.failed", "error": {{"message": err_text}}}}), flush=True)
    sys.exit(exit_code)

if out_file and os.environ.get("FAKE_CODEX_SKIP_OUT_FILE") != "1":
    Path(out_file).write_text(reply_body, encoding="utf-8")

print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
print(
    json.dumps(
        {{
            "type": "item.completed",
            "item": {{"id": "item_1", "type": "agent_message", "text": reply_body}},
        }}
    ),
    flush=True,
)
print(
    json.dumps(
        {{
            "type": "turn.completed",
            "usage": {{"input_tokens": 1240, "cached_input_tokens": 800, "output_tokens": 95}},
        }}
    ),
    flush=True,
)
sys.exit(0)
"""
    return write_executable(bin_path, script)


def test_start_enforces_readonly_persists_cache_artifacts_and_inlines_small_output(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    # Even when user config defaults to danger-full-access, start MUST enforce read-only
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text('sandbox_mode = "danger-full-access"\n', encoding="utf-8")

    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "ext_cache"
    capture_file = tmp_path / "capture.json"

    repo_dir = tmp_path / "sample_repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    tricky_prompt = 'Audit `foo("bar")`\nCheck $HOME & math: \\sum_{i=1}^n x_i = \'ok\'\n'
    expected_reply = "## Findings\nNo regressions found in `sample_repo`."

    env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_RESPONSE": expected_reply,
    }

    res = run_cli(["start", "--cwd", str(repo_dir)], env=env, input_text=tricky_prompt)
    assert res.returncode == 0, res.stderr

    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    argv = captured["argv"]
    assert argv[0] == "exec"
    assert "--json" in argv
    assert "-s" in argv
    s_idx = argv.index("-s")
    assert argv[s_idx + 1] == "read-only"
    assert argv[-1] == "-"
    assert captured["stdin"] == tricky_prompt
    assert Path(captured["cwd"]).resolve() == repo_dir.resolve()

    # Check isolated external cache artifacts
    runs_dir = cache_dir / "runs"
    run_dirs = list(runs_dir.iterdir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]

    assert (run_dir / "prompt.txt").read_text(encoding="utf-8") == tricky_prompt
    assert (run_dir / "last_message.md").read_text(encoding="utf-8") == expected_reply
    events_lines = (run_dir / "events.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(events_lines) == 3
    stderr_log = (run_dir / "stderr.log").read_text(encoding="utf-8")
    assert "Reading repository files..." in stderr_log
    assert "\x1b[" not in stderr_log

    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["run_id"] == run_dir.name
    assert meta["subcommand"] == "start"
    assert meta["status"] == "succeeded"
    assert meta["sandbox_mode"] == "read-only"
    assert meta["thread_id"] == "0195f3a0-1111-7222-8333-444455556666"
    assert meta["exit_code"] == 0
    assert meta["token_usage"] == {
        "input_tokens": 1240,
        "cached_input_tokens": 800,
        "output_tokens": 95,
    }
    assert meta["paths"]["last_message"] == str(run_dir / "last_message.md")
    assert meta["paths"]["events"] == str(run_dir / "events.jsonl")
    assert meta["paths"]["prompt"] == str(run_dir / "prompt.txt")
    assert meta["paths"]["stderr"] == str(run_dir / "stderr.log")

    # Check stdout envelope
    lines = res.stdout.splitlines()
    header = lines[0]
    assert header.startswith("[codex-delegate | ")
    assert f"run_id={run_dir.name}" in header
    assert "thread_id=0195f3a0-1111-7222-8333-444455556666" in header
    assert "status=succeeded" in header
    assert "tokens(in=1240, cached=800, out=95)" in header
    assert f"output={run_dir / 'last_message.md'}" in header
    assert expected_reply in res.stdout

    # Repository Git status remains completely clean
    git_status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    assert git_status.stdout == ""


def test_reply_and_fork_enforce_readonly_config_and_track_thread_lineage(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text('sandbox_mode = "workspace-write"\n', encoding="utf-8")

    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"

    base_tid = "0195f3a0-aaaa-7bbb-8ccc-ddddeeeeffff"
    forked_tid = "0195f3a0-9999-7888-8777-666655554444"

    # 1. reply <thread_id> with --prompt-file
    prompt_file = tmp_path / "followup.md"
    prompt_file.write_text("Verify edge case on empty input.", encoding="utf-8")

    env_reply = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_THREAD_ID": base_tid,
        "FAKE_CODEX_RESPONSE": "Edge case confirmed safe.",
    }
    res_reply = run_cli(["reply", base_tid, "--prompt-file", str(prompt_file)], env=env_reply)
    assert res_reply.returncode == 0, res_reply.stderr

    cap_reply = json.loads(capture_file.read_text(encoding="utf-8"))
    argv_reply = cap_reply["argv"]
    assert "resume" in argv_reply
    assert "-s" not in argv_reply  # codex exec resume takes -c sandbox_mode="read-only", not -s
    assert 'sandbox_mode="read-only"' in argv_reply
    cfg_idx = argv_reply.index('sandbox_mode="read-only"')
    assert argv_reply[cfg_idx - 1] == "-c"
    assert argv_reply[-2:] == [base_tid, "-"]
    assert cap_reply["stdin"] == "Verify edge case on empty input."

    # Also support `reply last` -> `--last`
    res_last = run_cli(["reply", "last", "--prompt", "Continue latest"], env=env_reply)
    assert res_last.returncode == 0, res_last.stderr
    cap_last = json.loads(capture_file.read_text(encoding="utf-8"))
    assert cap_last["argv"][-2:] == ["--last", "-"]

    # 2. fork <thread_id> emits new forked thread_id while recording parent_thread_id
    env_fork = {
        **env_reply,
        "FAKE_CODEX_THREAD_ID": forked_tid,
        "FAKE_CODEX_RESPONSE": "Forked exploration complete.",
    }
    res_fork = run_cli(["fork", base_tid], env=env_fork, input_text="Explore alternative design B")
    assert res_fork.returncode == 0, res_fork.stderr

    cap_fork = json.loads(capture_file.read_text(encoding="utf-8"))
    argv_fork = cap_fork["argv"]
    assert "fork" in argv_fork
    assert 'sandbox_mode="read-only"' in argv_fork
    f_cfg_idx = argv_fork.index('sandbox_mode="read-only"')
    assert argv_fork[f_cfg_idx - 1] == "-c"
    assert argv_fork[-2:] == [base_tid, "-"]
    assert cap_fork["stdin"] == "Explore alternative design B"
    assert f"thread_id={forked_tid}" in res_fork.stdout.splitlines()[0]

    fork_runs = sorted((cache_dir / "runs").glob("*-fork-*"))
    assert len(fork_runs) == 1
    fork_meta = json.loads((fork_runs[0] / "meta.json").read_text(encoding="utf-8"))
    assert fork_meta["subcommand"] == "fork"
    assert fork_meta["parent_thread_id"] == base_tid
    assert fork_meta["thread_id"] == forked_tid
    assert fork_meta["sandbox_mode"] == "read-only"


def test_common_options_forwarding_and_sandbox_override_rejection(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    extra_dir_1 = tmp_path / "extra1"
    extra_dir_1.mkdir()
    extra_dir_2 = tmp_path / "extra2"
    extra_dir_2.mkdir()
    img_1 = tmp_path / "diag1.png"
    img_1.write_bytes(b"\x89PNG\r\n\x1a\n")
    img_2 = tmp_path / "diag2.png"
    img_2.write_bytes(b"\x89PNG\r\n\x1a\n")

    env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
    }

    res = run_cli(
        [
            "reply",
            "0195f3a0-aaaa-7bbb-8ccc-ddddeeeeffff",
            "--cwd",
            str(work_dir),
            "--add-dir",
            str(extra_dir_1),
            "--add-dir",
            str(extra_dir_2),
            "--model",
            "gpt-5.4",
            "--reasoning-effort",
            "xhigh",
            "--image",
            str(img_1),
            "--image",
            str(img_2),
            "--skip-git-repo-check",
            "-c",
            "shell_environment_policy.inherit=all",
            "-c",
            "features.fast_search=true",
            "--prompt",
            "Inspect diagrams and extra dirs",
        ],
        env=env,
    )
    assert res.returncode == 0, res.stderr

    argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    resume_idx = argv.index("resume")
    # -C and --add-dir belong on top-level `codex exec` BEFORE `resume` so clap accepts them
    pre_sub = argv[:resume_sub_idx] if (resume_sub_idx := resume_idx) else []
    assert "-C" in pre_sub and str(work_dir) in pre_sub
    assert pre_sub.count("--add-dir") == 2
    assert str(extra_dir_1) in pre_sub and str(extra_dir_2) in pre_sub

    post_sub = argv[resume_idx + 1 :]
    assert "-m" in post_sub and post_sub[post_sub.index("-m") + 1] == "gpt-5.4"
    assert 'model_reasoning_effort="xhigh"' in post_sub
    assert post_sub.count("-i") == 2
    assert str(img_1) in post_sub and str(img_2) in post_sub
    assert "--skip-git-repo-check" in post_sub
    assert "shell_environment_policy.inherit=all" in post_sub
    assert "features.fast_search=true" in post_sub
    assert 'sandbox_mode="read-only"' in post_sub

    # Attempting to subvert read-only sandboxing via -c sandbox_mode=... must fail fast
    bypass = run_cli(
        [
            "start",
            "-c",
            'sandbox_mode="danger-full-access"',
            "--prompt",
            "Attempt bypass",
        ],
        env=env,
    )
    assert bypass.returncode != 0
    assert "sandbox_mode" in bypass.stderr


def test_large_response_returns_structured_head_tail_preview_and_preserves_full_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"

    # Build a ~22 KB response with multi-byte UTF-8 characters so byte slicing hits 3-byte codepoints
    large_body = (
        "HEAD_ANCHOR_START: Architectural audit summary\n"
        + ("模块边界与流式缓存验证 — UTF-8 multi-byte boundary safety check line.\n" * 260)
        + "MIDDLE_ONLY_MARKER_SHOULD_BE_OMITTED\n"
        + ("继续验证尾部截断完整性 — ensuring tail slice starts on clean codepoint.\n" * 260)
        + "TAIL_ANCHOR_FINISH: End of audit report."
    )
    large_body_bytes = len(large_body.encode("utf-8"))
    assert large_body_bytes > 20000

    large_file = tmp_path / "large_reply.md"
    large_file.write_text(large_body, encoding="utf-8")

    env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_RESPONSE_FILE": str(large_file),
    }

    res = run_cli(["start", "--prompt", "Run repository-wide audit"], env=env)
    assert res.returncode == 0, res.stderr

    run_dirs = list((cache_dir / "runs").iterdir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    last_msg_path = run_dir / "last_message.md"

    # Full output is preserved untouched on disk
    assert last_msg_path.read_text(encoding="utf-8") == large_body

    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["output_bytes"] == large_body_bytes
    assert meta["truncated"] is True

    # Stdout contains metadata header + head/tail preview, omits middle, and has zero broken UTF-8
    assert res.stdout.splitlines()[0].startswith("[codex-delegate | ")
    assert str(last_msg_path) in res.stdout
    assert "HEAD_ANCHOR_START" in res.stdout
    assert "TAIL_ANCHOR_FINISH" in res.stdout
    assert "MIDDLE_ONLY_MARKER_SHOULD_BE_OMITTED" not in res.stdout
    assert "\ufffd" not in res.stdout
    assert len(res.stdout.encode("utf-8")) < 9500

    # Also verify a response just under 8192 bytes stays inline (truncated=False),
    # while --max-inline-bytes override triggers preview at custom budget.
    near_limit_body = "NEAR_LIMIT_START\n" + ("x" * 7900) + "\nNEAR_LIMIT_END"
    near_file = tmp_path / "near_reply.md"
    near_file.write_text(near_limit_body, encoding="utf-8")
    env_near = {**env, "FAKE_CODEX_RESPONSE_FILE": str(near_file)}

    res_inline = run_cli(["start", "--prompt", "Near limit inline check"], env=env_near)
    assert res_inline.returncode == 0, res_inline.stderr
    assert near_limit_body in res_inline.stdout

    res_custom_cap = run_cli(
        ["start", "--max-inline-bytes", "600", "--prompt", "Custom inline cap check"],
        env=env_near,
    )
    assert res_custom_cap.returncode == 0, res_custom_cap.stderr
    assert "NEAR_LIMIT_START" in res_custom_cap.stdout
    assert "NEAR_LIMIT_END" in res_custom_cap.stdout
    assert len(res_custom_cap.stdout.encode("utf-8")) < 1600


def pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Guard against zombie processes in fast local checks
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        try:
            fields = stat_file.read_text(encoding="utf-8").split()
            if len(fields) >= 3 and fields[2] == "Z":
                return False
        except OSError:
            pass
    return True


def test_timeout_kills_process_group_and_default_timeout_is_unbounded(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"

    base_env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    # Invalid non-positive --timeout values are rejected immediately
    bad_timeout = run_cli(["start", "--timeout", "0", "--prompt", "Invalid timeout"], env=base_env)
    assert bad_timeout.returncode == 2

    # Default run has timeout_seconds = None (unbounded)
    res_ok = run_cli(["start", "--prompt", "Default unbounded check"], env=base_env)
    assert res_ok.returncode == 0
    ok_runs = list((cache_dir / "runs").iterdir())
    assert len(ok_runs) == 1
    ok_meta = json.loads((ok_runs[0] / "meta.json").read_text(encoding="utf-8"))
    assert ok_meta["timeout_seconds"] is None
    assert ok_meta["timed_out"] is False

    # Explicit --timeout terminates both fake codex and its grandchild process
    grandchild_pid_file = tmp_path / "grandchild.pid"
    slow_cache = tmp_path / "slow_cache"
    slow_env = {
        **base_env,
        "CODEX_DELEGATE_CACHE_DIR": str(slow_cache),
        "FAKE_CODEX_SPAWN_SLEEP_PID_FILE": str(grandchild_pid_file),
        "FAKE_CODEX_SLEEP_SECONDS": "30",
    }
    res_to = run_cli(["start", "--timeout", "0.5", "--prompt", "Will time out"], env=slow_env)
    assert res_to.returncode != 0
    assert "status=timed_out" in res_to.stdout

    assert grandchild_pid_file.is_file(), "Fake codex should have spawned grandchild before timeout"
    grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
    assert not pid_is_alive(grandchild_pid), "Grandchild process should be killed with the process group"

    to_runs = list((slow_cache / "runs").iterdir())
    assert len(to_runs) == 1
    to_dir = to_runs[0]
    for expected_name in ("prompt.txt", "last_message.md", "events.jsonl", "stderr.log", "meta.json"):
        assert (to_dir / expected_name).is_file()
    to_meta = json.loads((to_dir / "meta.json").read_text(encoding="utf-8"))
    assert to_meta["status"] == "timed_out"
    assert to_meta["timed_out"] is True
    assert to_meta["timeout_seconds"] == 0.5


def test_nonzero_codex_exit_surfaces_error_and_persists_all_cache_files(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"

    env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_EXIT_CODE": "3",
        "FAKE_CODEX_ERROR_EVENT": "Model quota temporarily exhausted",
        "FAKE_CODEX_STDERR": "Upstream 429 error detail\n",
    }
    res = run_cli(["start", "--prompt", "Trigger failure"], env=env)
    assert res.returncode == 3
    assert "status=failed" in res.stdout
    combined = res.stdout + "\n" + res.stderr
    assert "Model quota temporarily exhausted" in combined

    run_dir = next((cache_dir / "runs").iterdir())
    for expected_name in ("prompt.txt", "last_message.md", "events.jsonl", "stderr.log", "meta.json"):
        assert (run_dir / expected_name).is_file()

    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "failed"
    assert meta["exit_code"] == 3
    assert "Model quota temporarily exhausted" in meta["errors"]


def seed_cached_run(
    runs_dir: Path,
    run_id: str,
    *,
    mtime: float,
    status: str = "succeeded",
    pid: int | None = None,
) -> Path:
    d = runs_dir / run_id
    d.mkdir(parents=True, exist_ok=True)
    meta_file = d / "meta.json"
    meta_file.write_text(
        json.dumps({"run_id": run_id, "status": status, "pid": pid}),
        encoding="utf-8",
    )
    (d / "last_message.md").write_text("cached", encoding="utf-8")
    os.utime(meta_file, (mtime, mtime))
    os.utime(d, (mtime, mtime))
    return d


def test_automatic_cache_pruning_removes_expired_and_excess_runs_safely(tmp_path: Path) -> None:
    import time

    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    runs_dir = cache_dir / "runs"
    now = time.time()

    # 1. Expired run (> 14 days old) should be pruned by age under default settings
    expired_dir = seed_cached_run(runs_dir, "20260101T000000Z-start-expired1", mtime=now - 20 * 86400)
    # 2. Active concurrent run (status="running" with live PID) must NEVER be pruned even if older
    active_dir = seed_cached_run(
        runs_dir,
        "20260102T000000Z-start-liverun1",
        mtime=now - 25 * 86400,
        status="running",
        pid=os.getpid(),
    )
    # 3. Seed 102 recent completed runs (within last 2 days) so default count cap (100) also triggers
    seeded_recent: list[Path] = []
    for idx in range(102):
        rdir = seed_cached_run(
            runs_dir,
            f"20261129T000000Z-start-{idx:08d}",
            mtime=now - 3600 + idx,
        )
        seeded_recent.append(rdir)

    env = {
        "HOME": str(home),
        "PATH": str(fake_codex.parent),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    res = run_cli(["start", "--prompt", "Trigger automatic cache pruning"], env=env)
    assert res.returncode == 0, res.stderr

    remaining_names = {p.name for p in runs_dir.iterdir()}
    # Expired run was pruned
    assert expired_dir.name not in remaining_names
    # Live concurrent run was preserved
    assert active_dir.name in remaining_names
    # Oldest excess recent runs were pruned while newest recent runs + new run remain within 100 cap
    assert len(remaining_names) <= 100
    assert seeded_recent[0].name not in remaining_names
    assert seeded_recent[-1].name in remaining_names


def test_default_xdg_cache_resolution_and_jsonl_message_fallback(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")

    # 1. Default ~/.cache/codex-delegate when neither --cache-dir, CODEX_DELEGATE_CACHE_DIR, nor XDG_CACHE_HOME is set
    # Also test fallback to events.jsonl agent_message when -o file is not written by codex
    env_default = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{Path(sys.executable).parent}",
        "FAKE_CODEX_SKIP_OUT_FILE": "1",
        "FAKE_CODEX_RESPONSE": "Recovered from events.jsonl stream.",
    }
    res = subprocess.run(
        [str(SCRIPT_PATH), "start", "-"],
        env=env_default,
        input="Check default cache path via shebang",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    assert "Recovered from events.jsonl stream." in res.stdout
    default_runs = list((home / ".cache" / "codex-delegate" / "runs").iterdir())
    assert len(default_runs) == 1
    assert (default_runs[0] / "last_message.md").read_text(encoding="utf-8") == "Recovered from events.jsonl stream."

    # 2. XDG_CACHE_HOME fallback -> $XDG_CACHE_HOME/codex-delegate
    xdg_dir = tmp_path / "custom_xdg"
    env_xdg = {**env_default, "XDG_CACHE_HOME": str(xdg_dir)}
    res_xdg = run_cli(["start", "--prompt", "Check XDG cache fallback"], env=env_xdg)
    assert res_xdg.returncode == 0, res_xdg.stderr
    assert len(list((xdg_dir / "codex-delegate" / "runs").iterdir())) == 1


def init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    pkg_dir = repo_dir / "pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo_dir, check=True, capture_output=True)
    return repo_dir


def extract_run_id(stdout: str) -> str:
    import re

    m = re.search(r"run_id=([^\s|\]]+)", stdout.splitlines()[0])
    assert m is not None, f"Missing run_id in header: {stdout.splitlines()[0]!r}"
    return m.group(1)


def test_write_mode_isolates_in_git_worktree_reuses_thread_worktree_and_guards_non_git(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    repo_dir = init_git_repo(tmp_path / "primary_repo")
    thread_id = "0195f3a0-2222-7333-8444-555566667777"

    base_env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_THREAD_ID": thread_id,
    }

    # 1. `start --write` inside a subdirectory of a Git repo isolates edits in <cache>/worktrees/<run_id>
    env_w1 = {
        **base_env,
        "FAKE_CODEX_WRITE_RELPATH": "helper.py",
        "FAKE_CODEX_WRITE_CONTENT": "def helper():\n    return 42\n",
    }
    res_w1 = run_cli(
        ["start", "--write", "--cwd", str(repo_dir / "pkg"), "--prompt", "Create helper.py"],
        env=env_w1,
    )
    assert res_w1.returncode == 0, res_w1.stderr

    start_runs = sorted((cache_dir / "runs").glob("*-start-*"))
    assert len(start_runs) == 1
    start_meta = json.loads((start_runs[0] / "meta.json").read_text(encoding="utf-8"))
    expected_wt = cache_dir / "worktrees" / start_meta["run_id"]

    assert start_meta["sandbox_mode"] == "workspace-write"
    assert start_meta["write_mode"] == "worktree"
    assert start_meta["worktree_path"] == str(expected_wt)
    assert start_meta["worktree_branch"] == f"codex-delegate/{start_meta['run_id']}"
    assert Path(start_meta["source_repo_root"]).resolve() == repo_dir.resolve()
    assert f"worktree={expected_wt}" in res_w1.stdout.splitlines()[0]

    cap_w1 = json.loads(capture_file.read_text(encoding="utf-8"))
    argv_w1 = cap_w1["argv"]
    assert argv_w1[argv_w1.index("-s") + 1] == "workspace-write"
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv_w1
    assert "danger-full-access" not in argv_w1
    assert Path(cap_w1["effective_dir"]).resolve() == (expected_wt / "pkg").resolve()

    # Worktree received the file while primary checkout stayed completely clean
    assert (expected_wt / "pkg" / "helper.py").read_text(encoding="utf-8") == "def helper():\n    return 42\n"
    assert not (repo_dir / "pkg" / "helper.py").exists()
    primary_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo_dir, check=True, capture_output=True, text=True
    )
    assert primary_status.stdout == ""

    # 2. `reply --write` on the same thread reuses the live worktree by default
    env_w2 = {
        **base_env,
        "FAKE_CODEX_WRITE_RELPATH": "second.py",
        "FAKE_CODEX_WRITE_CONTENT": "SECOND = True\n",
    }
    res_w2 = run_cli(
        ["reply", thread_id, "--write", "--prompt", "Add second.py in same worktree"],
        env=env_w2,
    )
    assert res_w2.returncode == 0, res_w2.stderr
    cap_w2 = json.loads(capture_file.read_text(encoding="utf-8"))
    assert 'sandbox_mode="workspace-write"' in cap_w2["argv"]
    assert Path(cap_w2["effective_dir"]).resolve() == (expected_wt / "pkg").resolve()
    assert (expected_wt / "pkg" / "helper.py").is_file()
    assert (expected_wt / "pkg" / "second.py").is_file()
    assert f"worktree={expected_wt}" in res_w2.stdout.splitlines()[0]

    # 3. `fork --write --new-worktree` allocates a fresh isolated worktree
    env_w3 = {
        **base_env,
        "FAKE_CODEX_THREAD_ID": "0195f3a0-fork-7333-8444-555566668888",
        "FAKE_CODEX_WRITE_RELPATH": "fork_only.py",
        "FAKE_CODEX_WRITE_CONTENT": "FORK = 1\n",
    }
    res_w3 = run_cli(
        ["fork", thread_id, "--write", "--new-worktree", "--cwd", str(repo_dir), "--prompt", "Fork into fresh wt"],
        env=env_w3,
    )
    assert res_w3.returncode == 0, res_w3.stderr
    fork_runs = sorted((cache_dir / "runs").glob("*-fork-*"))
    assert len(fork_runs) == 1
    fork_meta = json.loads((fork_runs[0] / "meta.json").read_text(encoding="utf-8"))
    fork_wt = Path(fork_meta["worktree_path"])
    assert fork_wt != expected_wt
    assert (fork_wt / "fork_only.py").is_file()
    assert not (expected_wt / "fork_only.py").exists()

    # 4. Non-Git directory rejects `--write` without `--in-place` before invoking codex
    non_git_dir = tmp_path / "plain_non_git"
    non_git_dir.mkdir()
    capture_file.unlink(missing_ok=True)
    res_nongit = run_cli(
        ["start", "--write", "--cwd", str(non_git_dir), "--prompt", "Should fail fast"],
        env={**base_env, "FAKE_CODEX_WRITE_RELPATH": "oops.txt"},
    )
    assert res_nongit.returncode != 0
    assert "--in-place" in res_nongit.stderr
    assert "worktree" in res_nongit.stderr.lower()
    assert not capture_file.exists(), "Codex must not be launched when non-Git --write check fails"
    assert not (non_git_dir / "oops.txt").exists()

    # `--in-place` without `--write` and `--dangerously-bypass-approvals-and-sandbox` are rejected
    res_inplace_only = run_cli(["start", "--in-place", "--cwd", str(non_git_dir), "--prompt", "No write flag"], env=base_env)
    assert res_inplace_only.returncode != 0
    res_bypass = run_cli(
        ["start", "--dangerously-bypass-approvals-and-sandbox", "--prompt", "Forbidden bypass"],
        env=base_env,
    )
    assert res_bypass.returncode != 0

    wt_count_before = len(list((cache_dir / "worktrees").iterdir()))
    res_bad_cfg = run_cli(
        ["start", "--write", "--cwd", str(repo_dir), "-c", 'sandbox_mode="danger-full-access"', "--prompt", "Bad cfg"],
        env=base_env,
    )
    assert res_bad_cfg.returncode != 0
    assert len(list((cache_dir / "worktrees").iterdir())) == wt_count_before, "Failed config validation must roll back worktree"

    # 5. Explicit `--write --in-place` runs directly in target directory
    res_inplace = run_cli(
        ["start", "--write", "--in-place", "--cwd", str(non_git_dir), "--prompt", "Authorized in-place write"],
        env={**base_env, "FAKE_CODEX_WRITE_RELPATH": "direct.txt", "FAKE_CODEX_WRITE_CONTENT": "in-place ok\n"},
    )
    assert res_inplace.returncode == 0, res_inplace.stderr
    assert (non_git_dir / "direct.txt").read_text(encoding="utf-8") == "in-place ok\n"
    inplace_run_id = extract_run_id(res_inplace.stdout)
    inplace_meta = json.loads((cache_dir / "runs" / inplace_run_id / "meta.json").read_text(encoding="utf-8"))
    assert inplace_meta["sandbox_mode"] == "workspace-write"
    assert inplace_meta["write_mode"] == "in-place"
    assert inplace_meta["worktree_path"] is None


def test_cleanup_removes_delegated_worktrees_prunes_branches_and_protects_active_runs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_WRITE_RELPATH": "pkg/dirty.py",
        "FAKE_CODEX_WRITE_CONTENT": "DIRTY = True\n",
    }

    run_ids_created: list[str] = []
    for idx in range(3):
        res = run_cli(
            ["start", "--write", "--cwd", str(repo_dir), "--prompt", f"Write run {idx}"],
            env={**env, "FAKE_CODEX_THREAD_ID": f"0195f3a0-000{idx}-7000-8000-00000000000{idx}"},
        )
        assert res.returncode == 0, res.stderr
        run_ids_created.append(extract_run_id(res.stdout))

    run_dirs = [cache_dir / "runs" / rid for rid in run_ids_created]
    assert len(run_dirs) == 3
    metas = [json.loads((d / "meta.json").read_text(encoding="utf-8")) for d in run_dirs]
    run_a, run_b, run_c = [m["run_id"] for m in metas]
    wt_a, wt_b, wt_c = [Path(m["worktree_path"]) for m in metas]
    br_a, br_b, br_c = [m["worktree_branch"] for m in metas]

    # Mark run_c as actively running with a live PID
    meta_c_path = run_dirs[2] / "meta.json"
    meta_c_data = json.loads(meta_c_path.read_text(encoding="utf-8"))
    meta_c_data["status"] = "running"
    meta_c_data["pid"] = os.getpid()
    meta_c_path.write_text(json.dumps(meta_c_data, indent=2), encoding="utf-8")

    # 1. `cleanup <run_a>` removes dirty worktree, prunes worktree metadata, deletes temp branch, updates meta.json
    res_clean_a = run_cli(["cleanup", run_a], env=env)
    assert res_clean_a.returncode == 0, res_clean_a.stderr
    payload_a = json.loads(res_clean_a.stdout)
    assert payload_a["ok"] is True
    assert run_a in payload_a["cleaned"]
    assert not wt_a.exists()
    assert wt_b.is_dir() and wt_c.is_dir()

    branches_after_a = subprocess.run(
        ["git", "branch", "--list"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout
    assert br_a not in branches_after_a
    assert br_b in branches_after_a

    updated_meta_a = json.loads((run_dirs[0] / "meta.json").read_text(encoding="utf-8"))
    assert updated_meta_a["worktree_cleaned"] is True

    # 2. Explicit `cleanup <run_c>` refuses while run_c has an active PID unless --force is passed
    res_refuse_c = run_cli(["cleanup", run_c], env=env)
    assert res_refuse_c.returncode != 0
    assert wt_c.is_dir()

    # 3. `cleanup --all` cleans inactive wt_b while safely skipping active wt_c
    res_all = run_cli(["cleanup", "--all"], env=env)
    assert res_all.returncode == 0, res_all.stderr
    payload_all = json.loads(res_all.stdout)
    assert run_b in payload_all["cleaned"]
    assert any(item["run_id"] == run_c for item in payload_all["skipped"])
    assert not wt_b.exists()
    assert wt_c.is_dir()

    # 4. `cleanup <run_c> --force` cleans wt_c even when marked running
    res_force_c = run_cli(["cleanup", run_c, "--force"], env=env)
    assert res_force_c.returncode == 0, res_force_c.stderr
    assert not wt_c.exists()
    updated_meta_c = json.loads(meta_c_path.read_text(encoding="utf-8"))
    assert updated_meta_c["worktree_cleaned"] is True

    branches_final = subprocess.run(
        ["git", "branch", "--list"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout
    assert br_b not in branches_final and br_c not in branches_final
    wt_list = subprocess.run(
        ["git", "worktree", "list", "--porcelain"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout
    assert str(wt_a) not in wt_list and str(wt_b) not in wt_list and str(wt_c) not in wt_list
    assert (repo_dir / "pkg" / "mod.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # Missing target or unknown run_id returns non-zero
    assert run_cli(["cleanup"], env=env).returncode != 0
    assert run_cli(["cleanup", "nonexistent-run-id"], env=env).returncode != 0


def wait_for_running_run(runs_dir: Path, grandchild_pid_file: Path, *, existing_ids: set[str]) -> tuple[Path, dict]:
    import time

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if grandchild_pid_file.is_file() and grandchild_pid_file.read_text(encoding="utf-8").strip():
            if runs_dir.is_dir():
                for d in runs_dir.iterdir():
                    if d.name in existing_ids or not (d / "meta.json").is_file():
                        continue
                    try:
                        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    if m.get("status") == "running" and isinstance(m.get("pid"), int):
                        return d, m
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for background codex_run.py to enter running state")


def test_cancel_subcommand_and_signals_kill_entire_process_group_and_update_meta(tmp_path: Path) -> None:
    import signal

    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    runs_dir = cache_dir / "runs"

    base_env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    # Seed one completed succeeded run to ensure cancel never clobbers completed runs
    ok_res = run_cli(["start", "--prompt", "Quick completed run"], env=base_env)
    assert ok_res.returncode == 0
    completed_dir = next(runs_dir.iterdir())
    completed_id = completed_dir.name

    # 1. Live background run cancelled via `codex_run.py cancel <run_id>`
    gc1_file = tmp_path / "gc1.pid"
    env_slow1 = {
        **base_env,
        "FAKE_CODEX_SPAWN_SLEEP_PID_FILE": str(gc1_file),
        "FAKE_CODEX_SLEEP_SECONDS": "60",
    }
    bg1 = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt", "Long background run 1"],
        env=env_slow1,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        run1_dir, meta1_running = wait_for_running_run(runs_dir, gc1_file, existing_ids={completed_id})
        run1_id = meta1_running["run_id"]
        codex1_pid = int(meta1_running["pid"])
        gc1_pid = int(gc1_file.read_text(encoding="utf-8").strip())
        assert pid_is_alive(codex1_pid) and pid_is_alive(gc1_pid)

        cancel_res = run_cli(["cancel", run1_id], env=base_env)
        assert cancel_res.returncode == 0, cancel_res.stderr
        cancel_payload = json.loads(cancel_res.stdout)
        assert cancel_payload["ok"] is True
        assert run1_id in cancel_payload["cancelled"]

        out1, _ = bg1.communicate(timeout=5)
        assert bg1.returncode != 0
        assert "status=cancelled" in out1
        assert not pid_is_alive(codex1_pid)
        assert not pid_is_alive(gc1_pid)

        meta1_final = json.loads((run1_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta1_final["status"] == "cancelled"
    finally:
        if bg1.poll() is None:
            bg1.kill()
            bg1.wait(timeout=2)

    # 2. Direct SIGTERM sent to a running `codex_run.py` wrapper kills child + grandchild and records cancelled
    gc2_file = tmp_path / "gc2.pid"
    env_slow2 = {
        **base_env,
        "FAKE_CODEX_SPAWN_SLEEP_PID_FILE": str(gc2_file),
        "FAKE_CODEX_SLEEP_SECONDS": "60",
    }
    bg2 = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt", "Long background run 2"],
        env=env_slow2,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        run2_dir, meta2_running = wait_for_running_run(
            runs_dir, gc2_file, existing_ids={completed_id, run1_id}
        )
        run2_id = meta2_running["run_id"]
        codex2_pid = int(meta2_running["pid"])
        gc2_pid = int(gc2_file.read_text(encoding="utf-8").strip())

        os.kill(bg2.pid, signal.SIGTERM)
        out2, _ = bg2.communicate(timeout=5)
        assert bg2.returncode != 0
        assert "status=cancelled" in out2
        assert not pid_is_alive(codex2_pid)
        assert not pid_is_alive(gc2_pid)

        meta2_final = json.loads((run2_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta2_final["status"] == "cancelled"
    finally:
        if bg2.poll() is None:
            bg2.kill()
            bg2.wait(timeout=2)

    # 3. `cancel --all` terminates active runs while leaving completed runs intact
    gc3_file = tmp_path / "gc3.pid"
    env_slow3 = {
        **base_env,
        "FAKE_CODEX_SPAWN_SLEEP_PID_FILE": str(gc3_file),
        "FAKE_CODEX_SLEEP_SECONDS": "60",
    }
    bg3 = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt", "Long background run 3"],
        env=env_slow3,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        run3_dir, meta3_running = wait_for_running_run(
            runs_dir, gc3_file, existing_ids={completed_id, run1_id, run2_id}
        )
        run3_id = meta3_running["run_id"]
        gc3_pid = int(gc3_file.read_text(encoding="utf-8").strip())

        cancel_all_res = run_cli(["cancel", "--all"], env=base_env)
        assert cancel_all_res.returncode == 0, cancel_all_res.stderr
        all_payload = json.loads(cancel_all_res.stdout)
        assert run3_id in all_payload["cancelled"]

        bg3.communicate(timeout=5)
        assert not pid_is_alive(gc3_pid)
        assert json.loads((run3_dir / "meta.json").read_text(encoding="utf-8"))["status"] == "cancelled"
    finally:
        if bg3.poll() is None:
            bg3.kill()
            bg3.wait(timeout=2)

    # Completed run remains status == "succeeded" even if explicitly passed to cancel
    res_done = run_cli(["cancel", completed_id], env=base_env)
    assert res_done.returncode == 0
    done_payload = json.loads(res_done.stdout)
    assert completed_id in done_payload["already_finished"]
    assert json.loads((completed_dir / "meta.json").read_text(encoding="utf-8"))["status"] == "succeeded"

    # Missing arguments or unknown run_id returns non-zero
    assert run_cli(["cancel"], env=base_env).returncode != 0
    assert run_cli(["cancel", "nonexistent-run-id"], env=base_env).returncode != 0


def test_review_supports_targets_defaults_to_uncommitted_and_enforces_mutual_exclusivity(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)
    codex_cfg.write_text('sandbox_mode = "workspace-write"\n', encoding="utf-8")

    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_RESPONSE": "No blocking defects found.",
    }

    # 1. Default `review` with no target or prompt defaults to `--uncommitted` in read-only mode
    res_def = run_cli(["review", "--cwd", str(repo_dir)], env=env)
    assert res_def.returncode == 0, res_def.stderr
    cap_def = json.loads(capture_file.read_text(encoding="utf-8"))
    argv_def = cap_def["argv"]
    rev_idx = argv_def.index("review")
    assert "-C" in argv_def[:rev_idx] and str(repo_dir) in argv_def[:rev_idx]
    post_rev = argv_def[rev_idx + 1 :]
    assert "--json" in post_rev
    assert "-o" in post_rev
    assert 'sandbox_mode="read-only"' in post_rev
    assert "--uncommitted" in post_rev
    assert "-" not in post_rev

    # 2. `--base` + `--title`
    res_base = run_cli(["review", "--cwd", str(repo_dir), "--base", "main", "--title", "Feat PR"], env=env)
    assert res_base.returncode == 0, res_base.stderr
    argv_base = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "--base" in argv_base and argv_base[argv_base.index("--base") + 1] == "main"
    assert "--title" in argv_base and argv_base[argv_base.index("--title") + 1] == "Feat PR"
    assert "--uncommitted" not in argv_base

    # 3. `--commit <sha>`
    res_commit = run_cli(["review", "--cwd", str(repo_dir), "--commit", "deadbeef"], env=env)
    assert res_commit.returncode == 0, res_commit.stderr
    argv_commit = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "--commit" in argv_commit and argv_commit[argv_commit.index("--commit") + 1] == "deadbeef"

    # 4. Custom review prompt (via stdin or --prompt) passes `-` without `--uncommitted`
    res_custom = run_cli(["review", "--cwd", str(repo_dir)], env=env, input_text="Audit error handling")
    assert res_custom.returncode == 0, res_custom.stderr
    cap_custom = json.loads(capture_file.read_text(encoding="utf-8"))
    assert "--uncommitted" not in cap_custom["argv"]
    assert cap_custom["argv"][-1] == "-"
    assert cap_custom["stdin"] == "Audit error handling"

    # 5. Mutual exclusivity: combining diff target flags or combining diff target + custom prompt fails fast
    capture_file.unlink(missing_ok=True)
    assert run_cli(["review", "--uncommitted", "--base", "main"], env=env).returncode != 0
    assert run_cli(["review", "--base", "main", "--commit", "deadbeef"], env=env).returncode != 0
    assert run_cli(["review", "--uncommitted", "--prompt", "Custom prompt"], env=env).returncode != 0
    assert run_cli(["review", "--base", "main"], env=env, input_text="Piped custom prompt").returncode != 0
    assert run_cli(["review", "--write"], env=env).returncode != 0
    assert not capture_file.exists()


def test_adversarial_review_enforces_fresh_readonly_thread_embeds_spec_and_xml_grounding_contract(
    tmp_path: Path,
) -> None:
    import xml.etree.ElementTree as ET

    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    repo_dir = init_git_repo(tmp_path / "repo")

    spec_file = tmp_path / "resolution_brief.md"
    spec_content = (
        "# Resolution Brief\n\n"
        "## Final Decisions\n"
        "- [Grounded: pkg/mod.py:1] Enforce strict atomic writes and process-group teardown.\n"
    )
    spec_file.write_text(spec_content, encoding="utf-8")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_RESPONSE": "[P1 / High] pkg/mod.py:1 — Missing fsync on fallback path.\n\nVerdict: CHANGES_REQUIRED",
    }

    # 1. Exact roundtable post-implementation invocation: `adversarial-review --fresh --spec <brief> --cwd <repo>`
    res_spec = run_cli(
        ["adversarial-review", "--fresh", "--spec", str(spec_file), "--cwd", str(repo_dir)],
        env=env,
    )
    assert res_spec.returncode == 0, res_spec.stderr

    cap = json.loads(capture_file.read_text(encoding="utf-8"))
    argv = cap["argv"]
    assert argv[0] == "exec"
    assert "resume" not in argv and "fork" not in argv and "review" not in argv
    assert argv[argv.index("-s") + 1] == "read-only"
    assert argv[-1] == "-"

    xml_prompt = cap["stdin"]
    # Wrap in root tag to verify well-formed XML structure even when spec has `<` or `&`
    wrapped_root = ET.fromstring(f"<adversarial_review_envelope>\n{xml_prompt}\n</adversarial_review_envelope>")
    child_tags = [elem.tag for elem in wrapped_root]
    for required_tag in (
        "task",
        "review_target",
        "specification",
        "anti_sycophancy_rules",
        "grounding_rules",
        "dig_deeper_nudge",
    ):
        assert required_tag in child_tags, f"Missing <{required_tag}> in adversarial-review XML prompt"

    spec_elem = wrapped_root.find("specification")
    assert spec_elem is not None
    assert spec_elem.attrib.get("path") == str(spec_file.resolve())
    assert "Enforce strict atomic writes" in (spec_elem.text or "")
    grounding_text = "".join(wrapped_root.find("grounding_rules").itertext())  # type: ignore[union-attr]
    assert "file:line" in grounding_text

    # 2. Combining `--base`, `--spec` (with tricky XML chars `& < >`), and custom `--prompt` focus works cleanly
    tricky_spec = tmp_path / "tricky_spec.md"
    tricky_spec.write_text("Require x < 10 && y > 0 in `pkg/mod.py:1`.\n", encoding="utf-8")
    res_combo = run_cli(
        [
            "adversarial-review",
            "--cwd",
            str(repo_dir),
            "--base",
            "main",
            "--spec",
            str(tricky_spec),
            "--reasoning-effort",
            "xhigh",
            "--prompt",
            "Focus on rollback hazards & signal races <SIGTERM>",
        ],
        env=env,
    )
    assert res_combo.returncode == 0, res_combo.stderr
    cap_combo = json.loads(capture_file.read_text(encoding="utf-8"))
    combo_root = ET.fromstring(f"<root>{cap_combo['stdin']}</root>")
    target_text = "".join(combo_root.find("review_target").itertext())  # type: ignore[union-attr]
    assert "main" in target_text
    assert "Focus on rollback hazards & signal races <SIGTERM>" in cap_combo["stdin"] or "&lt;SIGTERM&gt;" in cap_combo["stdin"]

    adv_runs = list((cache_dir / "runs").glob("*-adversarial-review-*"))
    assert len(adv_runs) == 2
    combo_run_id = extract_run_id(res_combo.stdout)
    adv_meta = json.loads((cache_dir / "runs" / combo_run_id / "meta.json").read_text(encoding="utf-8"))
    assert adv_meta["sandbox_mode"] == "read-only"
    assert adv_meta["fresh_thread"] is True
    assert adv_meta["spec_path"] == str(tricky_spec.resolve())

    # 3. Missing `--spec` file, conflicting diff selectors, `--thread-id`, or `--write` are rejected
    assert run_cli(["adversarial-review", "--spec", str(tmp_path / "missing.md")], env=env).returncode != 0
    assert run_cli(["adversarial-review", "--uncommitted", "--base", "main"], env=env).returncode != 0
    assert run_cli(["adversarial-review", "--thread-id", "0195f3a0-1111"], env=env).returncode != 0
    assert run_cli(["adversarial-review", "--write"], env=env).returncode != 0


def test_delegate_skill_md_and_runner_stdlib_contract() -> None:
    import ast
    import re

    # 1. Verify codex_run.py uses strictly Python stdlib modules and never exposes sandbox-bypass flags
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SCRIPT_PATH))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported_roots.add(node.module.split(".")[0])
    non_stdlib = imported_roots - sys.stdlib_module_names
    assert not non_stdlib, f"Third-party imports forbidden in codex_run.py: {non_stdlib}"
    assert "--dangerously-bypass-approvals-and-sandbox" not in source

    # 2. Verify skills/codex-delegate/SKILL.md structure, bilingual triggers, and protocol guidance
    skill_md = REPO_ROOT / "skills" / "codex-delegate" / "SKILL.md"
    assert skill_md.is_file(), "skills/codex-delegate/SKILL.md must exist"
    raw = skill_md.read_text(encoding="utf-8")
    assert "/home/" not in raw and "/Users/" not in raw

    fm_match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, flags=re.DOTALL)
    assert fm_match is not None, "SKILL.md must start with valid YAML frontmatter"
    frontmatter, body = fm_match.group(1), fm_match.group(2)

    assert re.search(r"^name:\s*codex-delegate\s*$", frontmatter, flags=re.MULTILINE)
    assert "disable-model-invocation: true" not in frontmatter
    assert "description:" in frontmatter
    assert "codex" in frontmatter.lower()
    assert re.search(r"[\u4e00-\u9fff]", frontmatter), (
        "SKILL.md description must include Chinese trigger phrases alongside English"
    )

    # Cross-references and glossary alignment
    assert "./scripts/codex_run.py" in body
    assert "../codex-roundtable/SKILL.md" in body
    for term in ("Conversation", "Codex Thread", "Resolution Brief"):
        assert term in body, f"SKILL.md must use canonical glossary term {term!r}"
    for banned in ("Codex session", "MCP session", "chat window", "host session"):
        assert banned.lower() not in body.lower(), f"Avoid non-canonical glossary synonym {banned!r}"

    # All 8 subcommands documented
    for subcmd in ("status", "start", "reply", "fork", "review", "adversarial-review", "cancel", "cleanup"):
        assert subcmd in body, f"SKILL.md must document `{subcmd}` subcommand"

    # Language rule, dynamic model/effort selection, async execution, and worktree diff-audit workflow
    assert "language" in body.lower()
    for effort_tier in ("medium", "high", "xhigh"):
        assert effort_tier in body
    assert "--model" in body and "--reasoning-effort" in body
    assert "WaitMsBeforeAsync" in body and "NotificationTimeoutSeconds" in body
    assert "--write" in body and "--in-place" in body
    assert "diff" in body and "worktree" in body.lower()
    assert "--spec" in body and "--fresh" in body
    assert "last_message.md" in body

    non_empty_lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(non_empty_lines) <= 135, (
        f"SKILL.md should stay concise and scannable (got {len(non_empty_lines)} non-empty lines)"
    )












