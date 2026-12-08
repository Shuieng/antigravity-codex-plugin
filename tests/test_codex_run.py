from __future__ import annotations

import ast
import errno
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "skills" / "codex-delegate" / "scripts" / "codex_run.py"


@pytest.fixture
def fake_runner_env(tmp_path):
    fake = make_fake_codex(tmp_path / "bin" / "codex")
    return {
        "HOME": str(tmp_path / "home"),
        "PATH": str(fake.parent),
        "CODEX_BIN": str(fake),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
        "FAKE_CODEX_CAPTURE": str(tmp_path / "argv.json"),
    }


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


_FAKE_CODEX_ARGS = """
def parse_exec(argv):
    # Validate the subset of the upstream CLI used by the delegation runner.
    def invalid(message):
        sys.exit("invalid fake Codex invocation: " + message)

    if not argv or argv[0] != "exec":
        invalid("expected exec")
    aliases = {
        "-C": "--cd", "-s": "--sandbox", "-m": "--model", "-i": "--image",
        "-c": "--config", "-o": "--output-last-message", "--experimental-json": "--json",
    }
    common = {"--config", "--model", "--output-last-message"}
    switch = {"--json", "--skip-git-repo-check"}
    values_by_scope = {
        "exec": {"--cd", "--sandbox", "--color", "--add-dir", "--image"},
        "resume": {"--image"},
        "fork": {"--image"},
        "review": {"--base", "--commit", "--title"},
    }
    switches_by_scope = {
        "exec": set(), "resume": {"--last", "--all"}, "fork": set(), "review": {"--uncommitted"},
    }
    choices = {"--color": {"auto", "always", "never"}, "--sandbox": {"read-only", "workspace-write"}}
    repeated = {"--config", "--add-dir", "--image"}

    scope = "exec"
    positionals = []
    seen = {}
    args = iter(argv[1:])
    for arg in args:
        if scope == "exec" and not positionals and arg in ("resume", "fork", "review"):
            scope = arg
            continue
        if arg == "-" or not arg.startswith("-"):
            positionals.append(arg)
            continue
        option = aliases.get(arg, arg)
        if option in seen and option not in repeated:
            invalid("duplicate option " + arg)
        if option in common or option in values_by_scope[scope]:
            value = next(args, "")
            if not value or value.startswith("-"):
                invalid("missing value for " + arg)
            if option in choices and value not in choices[option]:
                invalid("invalid value for " + arg)
            if option == "--config" and "=" not in value:
                invalid("expected key=value after " + arg)
            seen[option] = value
        elif option in switch or option in switches_by_scope[scope]:
            seen[option] = True
        else:
            invalid(arg + " is invalid for " + scope)

    if scope == "review":
        targets = sum(option in seen for option in ("--uncommitted", "--base", "--commit"))
        if (positionals not in ([], ["-"])) or targets + bool(positionals) != 1:
            invalid("review requires exactly one target or stdin prompt")
        if "--title" in seen and "--commit" not in seen:
            invalid("--title requires --commit")
    elif scope == "exec" or "--last" in seen:
        if positionals != ["-"]:
            invalid("expected a stdin prompt")
    elif len(positionals) != 2 or positionals[0] == "-" or positionals[1] != "-":
        invalid("expected a thread id and stdin prompt")

    if "--json" not in seen or "--output-last-message" not in seen:
        invalid("expected JSON events and a last-message file")
    return seen["--output-last-message"], seen.get("--cd")
"""


def make_fake_codex(bin_path: Path, *, before_response: str = "") -> Path:
    """Create a realistic fake codex CLI shim controlled via FAKE_CODEX_* env vars."""
    script = f"""#!{sys.executable}
import json
import os
import subprocess
import sys
import time
from pathlib import Path

{_FAKE_CODEX_ARGS}
argv = sys.argv[1:]
if argv == ["--version"]:
    print("codex-cli 0.172.0-fake")
    sys.exit(0)

out_file, cwd_override = parse_exec(argv)
capture_path = os.environ.get("FAKE_CODEX_CAPTURE")
stdin_data = sys.stdin.read() if not sys.stdin.isatty() else ""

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
                "out_file_mode": Path(out_file).stat().st_mode & 0o777 if Path(out_file).is_file() else None,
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

{before_response}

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
    mid_msg = os.environ.get("FAKE_CODEX_EVENTS_MESSAGE", "")
    print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
    if mid_msg:
        print(
            json.dumps(
                {{
                    "type": "item.completed",
                    "item": {{"id": "item_mid", "type": "agent_message", "text": mid_msg}},
                }}
            ),
            flush=True,
        )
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
if os.environ.get("FAKE_CODEX_SKIP_TURN_COMPLETED") != "1":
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

    # Also support `reply last`: resolves cached thread_id atomically when cache is populated,
    # and falls back to `--last` when the cache has no prior runs.
    res_last = run_cli(["reply", "last"], env=env_reply, input_text="Continue latest")
    assert res_last.returncode == 0, res_last.stderr
    cap_last = json.loads(capture_file.read_text(encoding="utf-8"))
    assert cap_last["argv"][-2:] == [base_tid, "-"]

    empty_cache_env = {**env_reply, "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "empty-cache")}
    res_last_empty = run_cli(["reply", "last"], env=empty_cache_env, input_text="Continue uncached latest")
    assert res_last_empty.returncode == 0, res_last_empty.stderr
    cap_last_empty = json.loads(capture_file.read_text(encoding="utf-8"))
    assert cap_last_empty["argv"][-2:] == ["--last", "-"]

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
        ],
        env=env,
        input_text="Inspect diagrams in read-only mode",
    )
    assert res.returncode == 0, res.stderr

    argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    resume_idx = argv.index("resume")
    pre_sub = argv[:resume_idx]
    assert "-C" in pre_sub and str(work_dir) in pre_sub

    post_sub = argv[resume_idx + 1 :]
    assert "-m" in post_sub and post_sub[post_sub.index("-m") + 1] == "gpt-5.4"
    assert 'model_reasoning_effort="xhigh"' in post_sub
    assert post_sub.count("-i") == 2
    assert str(img_1) in post_sub and str(img_2) in post_sub
    assert "--skip-git-repo-check" in post_sub
    assert "shell_environment_policy.inherit=all" in post_sub
    assert "features.fast_search=true" in post_sub
    assert 'sandbox_mode="read-only"' in post_sub

    # --add-dir is rejected on read-only runs, and allowed when --write is passed
    capture_file.unlink(missing_ok=True)
    ro_add_dir = run_cli(
        ["start", "--cwd", str(work_dir), "--add-dir", str(extra_dir_1), "--skip-git-repo-check"],
        env=env,
        input_text="Attempt read-only --add-dir",
    )
    assert ro_add_dir.returncode != 0
    assert "--add-dir" in ro_add_dir.stderr and "--write" in ro_add_dir.stderr
    assert not capture_file.exists(), "Codex must not launch when read-only --add-dir is rejected"

    rw_add_dir = run_cli(
        [
            "reply",
            "0195f3a0-aaaa-7bbb-8ccc-ddddeeeeffff",
            "--write",
            "--in-place",
            "--cwd",
            str(work_dir),
            "--add-dir",
            str(extra_dir_1),
            "--add-dir",
            str(extra_dir_2),
        ],
        env=env,
        input_text="Authorized write with extra dirs",
    )
    assert rw_add_dir.returncode == 0, rw_add_dir.stderr
    rw_argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    rw_pre = rw_argv[: rw_argv.index("resume")]
    assert rw_pre.count("--add-dir") == 2
    assert str(extra_dir_1) in rw_pre and str(extra_dir_2) in rw_pre

    # Attempting to subvert sandboxing or approval policy via any dotted/quoted/nested -c form must fail fast
    forbidden_overrides = [
        'sandbox_mode="danger-full-access"',
        '"sandbox_mode" = "workspace-write"',
        "'sandbox_mode'='danger-full-access'",
        'projects."/tmp/my.repo".sandbox_mode="danger-full-access"',
        'projects."/tmp/repo"."sandbox_permissions"=["disk-full-write-access"]',
        'sandbox_permissions=["disk-full-write-access"]',
        'approval_policy="never"',
        'profiles.default.approval_policy = "never"',
        'dangerously_bypass_approvals_and_sandbox=true',
        'features.dangerously_bypass_hook_trust=true',
        'projects."/tmp/repo" = { sandbox_mode = "danger-full-access" }',
    ]
    for bad_cfg in forbidden_overrides:
        capture_file.unlink(missing_ok=True)
        bypass = run_cli(
            ["start", "--skip-git-repo-check", "-c", bad_cfg],
            env=env,
            input_text="Attempt bypass",
        )
        assert bypass.returncode != 0, f"Expected forbidden -c override {bad_cfg!r} to be rejected"
        assert not capture_file.exists(), f"Codex must not launch for forbidden -c override {bad_cfg!r}"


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

    res = run_cli(["start"], env=env, input_text="Run repository-wide audit")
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

    res_inline = run_cli(["start"], env=env_near, input_text="Near limit inline check")
    assert res_inline.returncode == 0, res_inline.stderr
    assert near_limit_body in res_inline.stdout

    res_custom_cap = run_cli(
        ["start", "--max-inline-bytes", "600"],
        env=env_near,
        input_text="Custom inline cap check",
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
    bad_timeout = run_cli(["start", "--timeout", "0"], env=base_env, input_text="Invalid timeout")
    assert bad_timeout.returncode == 2

    # Default run has timeout_seconds = None (unbounded)
    res_ok = run_cli(["start"], env=base_env, input_text="Default unbounded check")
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
    res_to = run_cli(["start", "--timeout", "0.5"], env=slow_env, input_text="Will time out")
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
    res = run_cli(["start"], env=env, input_text="Trigger failure")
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

    res = run_cli(["start"], env=env, input_text="Trigger automatic cache pruning")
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
    path_entries = [str(fake_codex.parent), str(Path(sys.executable).parent)]
    python3_bin = shutil.which("python3")
    if python3_bin:
        py3_dir = str(Path(python3_bin).parent)
        if py3_dir not in path_entries:
            path_entries.append(py3_dir)
    env_default = {
        "HOME": str(home),
        "PATH": os.pathsep.join(path_entries),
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
    res_xdg = run_cli(["start"], env=env_xdg, input_text="Check XDG cache fallback")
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
        ["start", "--write", "--cwd", str(repo_dir / "pkg")],
        env=env_w1,
        input_text="Create helper.py",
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
        ["reply", thread_id, "--write"],
        env=env_w2,
        input_text="Add second.py in same worktree",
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
        ["fork", thread_id, "--write", "--new-worktree", "--cwd", str(repo_dir)],
        env=env_w3,
        input_text="Fork into fresh wt",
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
        ["start", "--write", "--cwd", str(non_git_dir)],
        env={**base_env, "FAKE_CODEX_WRITE_RELPATH": "oops.txt"},
        input_text="Should fail fast",
    )
    assert res_nongit.returncode != 0
    assert "--in-place" in res_nongit.stderr
    assert "worktree" in res_nongit.stderr.lower()
    assert not capture_file.exists(), "Codex must not be launched when non-Git --write check fails"
    assert not (non_git_dir / "oops.txt").exists()

    # `--in-place` without `--write` and `--dangerously-bypass-approvals-and-sandbox` are rejected
    res_inplace_only = run_cli(
        ["start", "--in-place", "--cwd", str(non_git_dir)],
        env=base_env,
        input_text="No write flag",
    )
    assert res_inplace_only.returncode != 0
    res_bypass = run_cli(
        ["start", "--dangerously-bypass-approvals-and-sandbox"],
        env=base_env,
        input_text="Forbidden bypass",
    )
    assert res_bypass.returncode != 0

    wt_count_before = len(list((cache_dir / "worktrees").iterdir()))
    res_bad_cfg = run_cli(
        ["start", "--write", "--cwd", str(repo_dir), "-c", 'sandbox_mode="danger-full-access"'],
        env=base_env,
        input_text="Bad cfg",
    )
    assert res_bad_cfg.returncode != 0
    assert len(list((cache_dir / "worktrees").iterdir())) == wt_count_before, "Failed config validation must roll back worktree"

    # 5. Explicit `--write --in-place` runs directly in target directory
    res_inplace = run_cli(
        ["start", "--write", "--in-place", "--cwd", str(non_git_dir)],
        env={**base_env, "FAKE_CODEX_WRITE_RELPATH": "direct.txt", "FAKE_CODEX_WRITE_CONTENT": "in-place ok\n"},
        input_text="Authorized in-place write",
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
            ["start", "--write", "--cwd", str(repo_dir)],
            env={**env, "FAKE_CODEX_THREAD_ID": f"0195f3a0-000{idx}-7000-8000-00000000000{idx}"},
            input_text=f"Write run {idx}",
        )
        assert res.returncode == 0, res.stderr
        run_ids_created.append(extract_run_id(res.stdout))

    run_dirs = [cache_dir / "runs" / rid for rid in run_ids_created]
    assert len(run_dirs) == 3
    metas = [json.loads((d / "meta.json").read_text(encoding="utf-8")) for d in run_dirs]
    run_a, run_b, run_c = [m["run_id"] for m in metas]
    wt_a, wt_b, wt_c = [Path(m["worktree_path"]) for m in metas]
    br_a, br_b, br_c = [m["worktree_branch"] for m in metas]

    # Mark run_c as actively running with a live PID (drop stale child pid_start_id so identity check matches)
    meta_c_path = run_dirs[2] / "meta.json"
    meta_c_data = json.loads(meta_c_path.read_text(encoding="utf-8"))
    meta_c_data["status"] = "running"
    meta_c_data["pid"] = os.getpid()
    meta_c_data.pop("pid_start_id", None)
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
    bg_prompt_file = tmp_path / "bg_prompt.txt"
    bg_prompt_file.write_text("Long background run\n", encoding="utf-8")
    ok_res = run_cli(["start"], env=base_env, input_text="Quick completed run")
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
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt-file", str(bg_prompt_file)],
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
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt-file", str(bg_prompt_file)],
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
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt-file", str(bg_prompt_file)],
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

    # 2. `--base`
    res_base = run_cli(["review", "--cwd", str(repo_dir), "--base", "main"], env=env)
    assert res_base.returncode == 0, res_base.stderr
    argv_base = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "--base" in argv_base and argv_base[argv_base.index("--base") + 1] == "main"
    assert "--uncommitted" not in argv_base

    # 3. `--commit <sha>` + `--title`
    res_commit = run_cli(["review", "--cwd", str(repo_dir), "--commit", "deadbeef", "--title", "Feat PR"], env=env)
    assert res_commit.returncode == 0, res_commit.stderr
    argv_commit = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "--commit" in argv_commit and argv_commit[argv_commit.index("--commit") + 1] == "deadbeef"

    assert "--title" in argv_commit and argv_commit[argv_commit.index("--title") + 1] == "Feat PR"

    # 4. Custom review prompt (via stdin or --prompt-file) passes `-` without `--uncommitted`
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
    custom_rev_file = tmp_path / "custom_review_prompt.txt"
    custom_rev_file.write_text("Custom prompt\n", encoding="utf-8")
    assert run_cli(["review", "--uncommitted", "--prompt-file", str(custom_rev_file)], env=env).returncode != 0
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

    # 2. Combining `--base`, `--spec` (with tricky XML chars `& < >`), and custom stdin focus works cleanly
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
        ],
        env=env,
        input_text="Focus on rollback hazards & signal races <SIGTERM>",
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


_PY39_STDLIB_FALLBACK = frozenset(
    {
        "__future__",
        "argparse",
        "ast",
        "codecs",
        "contextlib",
        "datetime",
        "errno",
        "fcntl",
        "functools",
        "hashlib",
        "http",
        "io",
        "itertools",
        "json",
        "logging",
        "math",
        "os",
        "pathlib",
        "re",
        "select",
        "shlex",
        "shutil",
        "signal",
        "socket",
        "stat",
        "subprocess",
        "sys",
        "tempfile",
        "textwrap",
        "threading",
        "time",
        "traceback",
        "typing",
        "urllib",
        "uuid",
        "xml",
    }
)


_OPTIONAL_PY311_STDLIB = frozenset({"tomllib"})


def _stdlib_module_names() -> frozenset[str]:
    if sys.version_info >= (3, 10) and hasattr(sys, "stdlib_module_names"):
        return frozenset(sys.stdlib_module_names)
    return _PY39_STDLIB_FALLBACK


def _iter_try_body_imports(stmts: list[ast.stmt]) -> list[ast.AST]:
    found: list[ast.AST] = []
    for stmt in stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            found.append(stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        else:
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, ast.stmt):
                    found.extend(_iter_try_body_imports([child]))
    return found


def test_delegate_skill_md_and_runner_stdlib_contract() -> None:
    import re

    # 1. Verify codex_run.py uses strictly Python 3.9+ stdlib modules and never exposes sandbox-bypass flags
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SCRIPT_PATH), feature_version=(3, 9))

    guarded_import_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            catches_import_error = any(
                h.type is None
                or (isinstance(h.type, ast.Name) and h.type.id in {"ImportError", "ModuleNotFoundError"})
                or (
                    isinstance(h.type, ast.Tuple)
                    and any(
                        isinstance(elt, ast.Name) and elt.id in {"ImportError", "ModuleNotFoundError"}
                        for elt in h.type.elts
                    )
                )
                for h in node.handlers
            )
            if catches_import_error:
                for imp in _iter_try_body_imports(node.body):
                    guarded_import_ids.add(id(imp))

    stdlib_names = _stdlib_module_names()
    disallowed_non_stdlib: set[str] = set()
    disallowed_py39: set[str] = set()
    for node in ast.walk(tree):
        is_guarded = id(node) in guarded_import_ids
        if isinstance(node, ast.Import):
            roots = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots = [node.module.split(".")[0]]
        else:
            continue
        for root in roots:
            if is_guarded and root in _OPTIONAL_PY311_STDLIB:
                continue
            if root not in stdlib_names:
                disallowed_non_stdlib.add(root)
            if root not in _PY39_STDLIB_FALLBACK:
                disallowed_py39.add(root)

    assert not disallowed_non_stdlib, f"Third-party imports forbidden in codex_run.py: {disallowed_non_stdlib}"
    assert not disallowed_py39, (
        f"Imports must also exist in Python 3.9 fallback set: {disallowed_py39}"
    )
    assert "--dangerously-bypass-approvals-and-sandbox" not in source

    # 2. Verify skills/codex-delegate/SKILL.md structure, bilingual triggers, and protocol guidance
    skill_md = REPO_ROOT / "skills" / "codex-delegate" / "SKILL.md"
    assert skill_md.is_file(), "skills/codex-delegate/SKILL.md must exist"
    raw = skill_md.read_text(encoding="utf-8")
    assert "/home/" not in raw and "/Users/" not in raw
    assert not re.search(r"--prompt(?!-file)\b", raw), "SKILL.md must not reference removed inline --prompt flag"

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
    assert len(frontmatter) <= 520, f"Frontmatter description should avoid synonym stuffing (got {len(frontmatter)} chars)"

    # Cross-references and glossary alignment
    assert "./scripts/codex_run.py" in body
    assert "../codex-roundtable/SKILL.md" in body
    for term in ("Conversation", "Codex Thread", "Resolution Brief"):
        assert term in body, f"SKILL.md must use canonical glossary term {term!r}"
    for banned in ("Codex session", "MCP session", "chat window", "host session"):
        assert banned.lower() not in body.lower(), f"Avoid non-canonical glossary synonym {banned!r}"

    # All 9 subcommands documented (including live `runs` progress probe)
    for subcmd in ("status", "runs", "start", "reply", "fork", "review", "adversarial-review", "cancel", "cleanup"):
        assert subcmd in body, f"SKILL.md must document `{subcmd}` subcommand"

    # ADR-0003 foreground mediation contract: downward context enrichment, partial-output guard,
    # source verification/noise filtering, and plain-language causal synthesis
    assert "partial=true" in body or "partial_output" in body, (
        "codex-delegate SKILL.md must guard against treating partial/unfinished outputs as final verdicts"
    )
    assert "second-opinion" in raw.lower() or "stubborn" in raw.lower(), (
        "codex-delegate SKILL.md must support lightweight second-opinion delegation without full roundtable ceremony"
    )
    assert "acceptance criteria" in body.lower() or "guardrail" in body.lower() or "boundaries" in body.lower(), (
        "codex-delegate SKILL.md must require foreground context enrichment before launching Codex"
    )
    assert "false positive" in body.lower() or "filter" in body.lower(), (
        "codex-delegate SKILL.md must instruct foreground verification and noise filtering before replying to the user"
    )

    # Language rule, dynamic model/effort selection, async execution, and worktree diff-audit workflow
    assert "language" in body.lower()
    for effort_tier in ("medium", "high", "xhigh"):
        assert effort_tier in body
    assert "--model" in body and "--reasoning-effort" in body
    assert "WaitMsBeforeAsync" in body and "NotificationTimeoutSeconds" in body
    assert "--write" in body and "--in-place" in body
    assert "diff" in body and "worktree" in body.lower()
    assert "--spec" in body and "--fresh" in body
    assert re.search(r"adversarial-review\s+--fresh\s+--spec\s+\S+\s+--base\b", body), (
        "SKILL.md post-implementation review command must align `adversarial-review --fresh --spec <brief> --base <branch>`"
    )
    assert "last_message.md" in body

    non_empty_lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(non_empty_lines) <= 135, (
        f"SKILL.md should stay concise and scannable (got {len(non_empty_lines)} non-empty lines)"
    )


def test_unsafe_and_dead_flags_rejected_and_cleanup_enforces_cache_worktree_boundary(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    # 1. Inline --prompt is removed across all execution subcommands (must use stdin or --prompt-file)
    for sub_args in (
        ["start", "--prompt", "inline"],
        ["reply", "0195f3a0-1111", "--prompt", "inline"],
        ["fork", "0195f3a0-1111", "--prompt", "inline"],
        ["review", "--prompt", "inline"],
        ["adversarial-review", "--prompt", "inline"],
    ):
        assert run_cli(sub_args, env=env).returncode != 0, f"Expected --prompt to be rejected in {sub_args}"

    # 2. Unsafe --worktree-path, dead --json on cancel/cleanup, and meaningless review --fresh are rejected
    ext_wt = tmp_path / "user_owned_worktree"
    subprocess.run(
        ["git", "worktree", "add", "-b", "user-feature", str(ext_wt), "HEAD"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    (ext_wt / "uncommitted_user_work.txt").write_text("DO NOT DELETE\n", encoding="utf-8")

    for bad_args in (
        ["start", "--write", "--worktree-path", str(ext_wt)],
        ["reply", "0195f3a0-1111", "--write", "--worktree-path", str(ext_wt)],
        ["fork", "0195f3a0-1111", "--write", "--worktree-path", str(ext_wt)],
        ["cancel", "--all", "--json"],
        ["cleanup", "--all", "--json"],
        ["review", "--cwd", str(repo_dir), "--fresh"],
    ):
        assert run_cli(bad_args, env=env).returncode != 0, f"Expected {bad_args} to be rejected"

    # 3. `fresh` metadata field is recorded accurately (`start --fresh` & `adversarial-review` -> True; plain `start` -> False)
    r_plain = run_cli(["start", "--cwd", str(repo_dir)], env=env, input_text="Plain start")
    assert r_plain.returncode == 0, r_plain.stderr
    meta_plain = json.loads((cache_dir / "runs" / extract_run_id(r_plain.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert meta_plain["fresh"] is False

    r_fresh = run_cli(["start", "--fresh", "--cwd", str(repo_dir)], env=env, input_text="Explicit fresh start")
    assert r_fresh.returncode == 0, r_fresh.stderr
    meta_fresh = json.loads((cache_dir / "runs" / extract_run_id(r_fresh.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert meta_fresh["fresh"] is True

    r_adv = run_cli(["adversarial-review", "--cwd", str(repo_dir), "--commit", "HEAD"], env=env)
    assert r_adv.returncode == 0, r_adv.stderr
    meta_adv = json.loads((cache_dir / "runs" / extract_run_id(r_adv.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert meta_adv["fresh"] is True

    # 4. `cleanup` MUST verify worktree_path is strictly inside <cache_root>/worktrees/ BEFORE `git worktree remove --force`
    rogue_id = "20261130T000000Z-start-roguewt1"
    rogue_dir = cache_dir / "runs" / rogue_id
    rogue_dir.mkdir(parents=True, exist_ok=True)
    (rogue_dir / "meta.json").write_text(
        json.dumps(
            {
                "run_id": rogue_id,
                "status": "succeeded",
                "source_repo_root": str(repo_dir),
                "worktree_path": str(ext_wt),
                "worktree_branch": "codex-delegate/rogue",
                "worktree_cleaned": False,
            }
        ),
        encoding="utf-8",
    )

    res_rogue_clean = run_cli(["cleanup", rogue_id], env=env)
    assert res_rogue_clean.returncode != 0
    assert ext_wt.is_dir(), "External user worktree outside <cache>/worktrees/ must NEVER be removed by cleanup!"
    assert (ext_wt / "uncommitted_user_work.txt").read_text(encoding="utf-8") == "DO NOT DELETE\n"


def test_fork_write_creates_fresh_worktree_and_readonly_reply_resolves_prior_worktree(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    repo_dir = init_git_repo(tmp_path / "repo")
    tid_a = "0195f3a0-aaaa-7111-8222-333344445555"

    base_env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
        "FAKE_CODEX_THREAD_ID": tid_a,
    }

    # 1. Initial `start --write` inside `pkg/` creates isolated worktree wt_a and edits `pkg/draft.py`
    r_start = run_cli(
        ["start", "--write", "--cwd", str(repo_dir / "pkg")],
        env={
            **base_env,
            "FAKE_CODEX_WRITE_RELPATH": "draft.py",
            "FAKE_CODEX_WRITE_CONTENT": "DRAFT = 1\n",
        },
        input_text="Write draft.py",
    )
    assert r_start.returncode == 0, r_start.stderr
    wt_a = cache_dir / "worktrees" / extract_run_id(r_start.stdout)
    assert (wt_a / "pkg" / "draft.py").is_file()

    # 2. Read-only `reply <tid>` runs inside wt_a/pkg (seeing draft.py) while strictly enforcing read-only sandbox
    r_ro_tid = run_cli(
        ["reply", tid_a],
        env={**base_env, "CODEX_DELEGATE_MAX_SANDBOX": "read-only"},
        input_text="Inspect draft.py in read-only mode",
    )
    assert r_ro_tid.returncode == 0, r_ro_tid.stderr
    cap_ro_tid = json.loads(capture_file.read_text(encoding="utf-8"))
    assert 'sandbox_mode="read-only"' in cap_ro_tid["argv"]
    assert Path(cap_ro_tid["effective_dir"]).resolve() == (wt_a / "pkg").resolve()

    # 3. Read-only `reply last` (with explicit --cwd mapped from source repo subdir) atomically resolves tid_a + wt_a/pkg
    r_ro_last = run_cli(
        ["reply", "last", "--cwd", str(repo_dir / "pkg")],
        env=base_env,
        input_text="Inspect via reply last",
    )
    assert r_ro_last.returncode == 0, r_ro_last.stderr
    cap_ro_last = json.loads(capture_file.read_text(encoding="utf-8"))
    assert 'sandbox_mode="read-only"' in cap_ro_last["argv"]
    assert Path(cap_ro_last["effective_dir"]).resolve() == (wt_a / "pkg").resolve()
    assert cap_ro_last["argv"][-2:] == [tid_a, "-"]

    # 4. `fork <tid> --write` WITHOUT `--new-worktree` creates its own fresh isolated worktree by default
    r_fork_w = run_cli(
        ["fork", tid_a, "--write", "--cwd", str(repo_dir / "pkg")],
        env={
            **base_env,
            "FAKE_CODEX_THREAD_ID": "0195f3a0-bbbb-7111-8222-333344446666",
            "FAKE_CODEX_WRITE_RELPATH": "fork_branch.py",
            "FAKE_CODEX_WRITE_CONTENT": "FORK_DEFAULT = True\n",
        },
        input_text="Fork into default isolated worktree",
    )
    assert r_fork_w.returncode == 0, r_fork_w.stderr
    fork_run_id = extract_run_id(r_fork_w.stdout)
    fork_meta = json.loads((cache_dir / "runs" / fork_run_id / "meta.json").read_text(encoding="utf-8"))
    wt_fork = Path(fork_meta["worktree_path"])
    assert wt_fork.resolve() != wt_a.resolve(), "fork --write must create a new isolated worktree by default"
    assert fork_meta["worktree_reused"] is False
    assert (wt_fork / "pkg" / "fork_branch.py").is_file()
    assert not (wt_a / "pkg" / "fork_branch.py").exists()


def test_signal_cancellation_with_sigterm_ignoring_child_and_zombie_reaping_without_procfs(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import importlib.util
    import signal
    import time

    # 1. Stubborn child that traps SIGTERM: sending SIGTERM to codex_run.py while blocked in unbounded wait
    # must NOT re-entrantly deadlock _waitpid_lock inside the signal handler and must escalate to SIGKILL cleanly.
    home = tmp_path / "home"
    home.mkdir()
    cache_dir = tmp_path / "cache"
    runs_dir = cache_dir / "runs"
    ready_file = tmp_path / "stubborn_ready.pid"
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Stubborn child test\n", encoding="utf-8")

    write_executable(
        home / ".local" / "bin" / "codex",
        f"#!{sys.executable}\n"
        "import os, signal, time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"Path({str(ready_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
        "time.sleep(60)\n",
    )

    env = {
        "HOME": str(home),
        "PATH": f"{home / '.local' / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    bg = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--prompt-file", str(prompt_file)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        run_dir, meta_running = wait_for_running_run(runs_dir, ready_file, existing_ids=set())
        stubborn_pid = int(ready_file.read_text(encoding="utf-8").strip())
        # Give main thread 50ms to enter unbounded wait so SIGTERM hits while waiting
        time.sleep(0.05)

        os.kill(bg.pid, signal.SIGTERM)
        out, _ = bg.communicate(timeout=4.5)
        assert bg.returncode == 128 + signal.SIGTERM
        assert "status=cancelled" in out
        assert not pid_is_alive(stubborn_pid)
        meta_final = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
        assert meta_final["status"] == "cancelled"
    finally:
        if bg.poll() is None:
            bg.kill()
            bg.wait(timeout=2)
        if ready_file.is_file():
            try:
                os.kill(int(ready_file.read_text(encoding="utf-8").strip()), signal.SIGKILL)
            except OSError:
                pass

    # 2. On systems without /proc (e.g. macOS), terminate_process_group must reap proc via proc.poll()
    # BEFORE probing os.killpg(pgid, 0) so a zombie group leader does not stall for 2.5s.
    spec = importlib.util.spec_from_file_location("codex_run_mod", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    orig_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path,
        "is_dir",
        lambda self: False if str(self) == "/proc" else orig_is_dir(self),
    )

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    t0 = time.monotonic()
    mod.terminate_process_group(child)
    elapsed = time.monotonic() - t0
    assert child.poll() is not None
    assert elapsed < 0.8, f"Expected fast zombie reaping without /proc, stalled for {elapsed:.2f}s"


def test_relative_codex_bin_live_proxy_status_and_adversarial_multicommit_diff(
    tmp_path: Path,
) -> None:
    import socket

    home = tmp_path / "home"
    home.mkdir()
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"

    # 1. Relative CODEX_BIN="./rel_bin/codex" resolves to abspath before Popen(..., cwd=effective_cwd)
    caller_dir = tmp_path / "caller_cwd"
    caller_dir.mkdir()
    make_fake_codex(caller_dir / "rel_bin" / "codex")
    other_work_dir = tmp_path / "other_cwd"
    other_work_dir.mkdir()

    rel_env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "CODEX_BIN": "./rel_bin/codex",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
    }
    res_rel = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "start",
            "--cwd",
            str(other_work_dir),
            "--skip-git-repo-check",
        ],
        cwd=caller_dir,
        env=rel_env,
        input="Run with relative CODEX_BIN",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res_rel.returncode == 0, res_rel.stderr

    # 2. Live proxy TCP reachability in `status` (None when absent, True when listening, False when closed)
    nvm_bin = make_version_shim(
        home / ".nvm" / "versions" / "node" / "v22.4.0" / "bin" / "codex",
        "codex-cli 0.172.0",
    )
    write_executable(
        home / ".local" / "bin" / "codex",
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        f"sys.exit(subprocess.call([{str(nvm_bin)!r}, *sys.argv[1:]]))\n",
    )
    status_env_none = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }
    st_none = json.loads(run_cli(["status"], env=status_env_none).stdout)
    assert st_none["proxy_url"] is None
    assert st_none["proxy_reachable"] is None

    proxy_env_file = home / ".config" / "codex" / "clash-proxy.env"
    proxy_env_file.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        live_port = listener.getsockname()[1]
        proxy_env_file.write_text(f'export HTTPS_PROXY="http://127.0.0.1:{live_port}"\n', encoding="utf-8")
        st_live = json.loads(run_cli(["status"], env=status_env_none).stdout)
        assert st_live["proxy_url"] == f"http://127.0.0.1:{live_port}"
        assert st_live["proxy_reachable"] is True

    # Once the listener socket is closed, TCP check reports proxy_reachable == False
    st_closed = json.loads(run_cli(["status"], env=status_env_none).stdout)
    assert st_closed["proxy_url"] == f"http://127.0.0.1:{live_port}"
    assert st_closed["proxy_reachable"] is False

    # Env HTTPS_PROXY override also works directly
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_closed:
        s_closed.bind(("127.0.0.1", 0))
        dead_port = s_closed.getsockname()[1]
    st_env_proxy = json.loads(
        run_cli(["status"], env={**status_env_none, "HTTPS_PROXY": f"http://127.0.0.1:{dead_port}"}).stdout
    )
    assert st_env_proxy["proxy_url"] == f"http://127.0.0.1:{dead_port}"
    assert st_env_proxy["proxy_reachable"] is False

    # 3. `adversarial-review` auto-detects <merge_base>..HEAD on clean multi-commit feature branch ahead of main
    repo_dir = tmp_path / "branch_repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    (repo_dir / "a.py").write_text("A = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base on main"], cwd=repo_dir, check=True, capture_output=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_dir, check=True, capture_output=True, text=True
    ).stdout.strip()

    subprocess.run(["git", "checkout", "-b", "feat/multi-commit"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "a.py").write_text("A = 1\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "feat commit 1"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "b.py").write_text("B = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.py"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat commit 2"], cwd=repo_dir, check=True, capture_output=True)

    fake_codex = make_fake_codex(tmp_path / "fake_bin" / "codex")
    adv_env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_BIN": str(fake_codex),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
    }
    res_adv_branch = run_cli(["adversarial-review", "--cwd", str(repo_dir)], env=adv_env)
    assert res_adv_branch.returncode == 0, res_adv_branch.stderr
    adv_stdin = json.loads(capture_file.read_text(encoding="utf-8"))["stdin"]
    assert f"{base_sha}..HEAD" in adv_stdin, (
        f"Expected multi-commit branch range {base_sha}..HEAD in diff_scope, got:\n{adv_stdin}"
    )

    # On `main` itself (HEAD == main, clean working tree), falls back to inspecting HEAD
    subprocess.run(["git", "checkout", "main"], cwd=repo_dir, check=True, capture_output=True)
    res_adv_main = run_cli(["adversarial-review", "--cwd", str(repo_dir)], env=adv_env)
    assert res_adv_main.returncode == 0, res_adv_main.stderr
    adv_main_stdin = json.loads(capture_file.read_text(encoding="utf-8"))["stdin"]
    assert "..HEAD" not in adv_main_stdin
    assert "git show HEAD" in adv_main_stdin


def test_cancel_skips_recycled_pids_and_cleanup_respects_git_worktree_lock(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
    }

    # 1. Start an unrelated live bystander process, then forge a stale running meta.json
    # pointing at bystander.pid with a mismatched start_id -> `cancel` must NOT kill bystander!
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        stale_run_id = "20261130T000000Z-start-deadbeef"
        stale_dir = cache_dir / "runs" / stale_run_id
        stale_dir.mkdir(parents=True)
        (stale_dir / "meta.json").write_text(
            json.dumps(
                {
                    "run_id": stale_run_id,
                    "subcommand": "start",
                    "status": "running",
                    "runner_pid": bystander.pid,
                    "runner_start_id": "proc_starttime:0",
                    "pid": bystander.pid,
                    "pid_start_id": "proc_starttime:0",
                    "pgid": bystander.pid,
                    "errors": [],
                }
            ),
            encoding="utf-8",
        )
        res_cancel = run_cli(["cancel", stale_run_id], env=env)
        assert res_cancel.returncode == 0, res_cancel.stderr
        assert bystander.poll() is None, "cancel signaled an unrelated recycled PID!"
        updated_meta = json.loads((stale_dir / "meta.json").read_text(encoding="utf-8"))
        assert updated_meta["status"] == "cancelled"
    finally:
        bystander.terminate()
        bystander.wait(timeout=3)

    # 2. Create a real delegated worktree, lock it with `git worktree lock`, and confirm
    # `cleanup` surfaces Git's refusal rather than deleting the locked worktree directory!
    res_wt = run_cli(["start", "--write", "--cwd", str(repo_dir)], env=env, input_text="No-op")
    assert res_wt.returncode == 0, res_wt.stderr
    wt_run_id = extract_run_id(res_wt.stdout)
    wt_path = cache_dir / "worktrees" / wt_run_id
    assert wt_path.is_dir()

    subprocess.run(["git", "worktree", "lock", str(wt_path)], cwd=repo_dir, check=True, capture_output=True)
    res_clean_locked = run_cli(["cleanup", wt_run_id], env=env)
    assert res_clean_locked.returncode != 0
    assert wt_path.is_dir(), "cleanup deleted a git-locked worktree!"

    subprocess.run(["git", "worktree", "unlock", str(wt_path)], cwd=repo_dir, check=True, capture_output=True)
    res_clean_unlocked = run_cli(["cleanup", wt_run_id], env=env)
    assert res_clean_unlocked.returncode == 0, res_clean_unlocked.stderr
    assert not wt_path.exists()


def test_telemetry_warnings_live_meta_and_rollout_context_usage(tmp_path: Path) -> None:
    import time

    home = tmp_path / "home"
    home.mkdir()
    cache_dir = tmp_path / "cache"
    cfg_path = home / ".codex" / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text('model = "gpt-6.2-sol"\nmodel_reasoning_effort = "high"\n', encoding="utf-8")

    # Create a matching rollout file with realistic 10-step cache hits vs final context occupancy
    tid = "01a22ffe-46c7-7f30-a2f1-2e0e7f82a0a2"
    rollout_dir = home / ".codex" / "sessions" / "2026" / "12" / "01"
    rollout_dir.mkdir(parents=True, exist_ok=True)
    rollout_file = rollout_dir / f"rollout-2026-12-01T13-05-25-{tid}.jsonl"
    rollout_file.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "payload": {"id": tid}}),
                json.dumps({"type": "turn_context", "payload": {"model": "gpt-6.2-sol"}}),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 909717,
                                    "cached_input_tokens": 765824,
                                    "output_tokens": 12544,
                                    "reasoning_output_tokens": 2543,
                                },
                                "last_token_usage": {
                                    "input_tokens": 154786,
                                    "cached_input_tokens": 149888,
                                    "output_tokens": 6865,
                                },
                                "model_context_window": 828400,
                            },
                        },
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Custom fake codex that emits thread.started + item.error + progress message, sleeps briefly
    # so we can verify live meta.json updates, then emits final agent_message + turn.completed
    slow_codex = write_executable(
        home / ".local" / "bin" / "codex",
        f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path
argv = sys.argv[1:]
if "--version" in argv:
    print("codex-cli 0.172.0")
    sys.exit(0)
_ = sys.stdin.read()
exit_code = int(os.environ.get("TEST_EXIT_CODE", "0"))
print(json.dumps({{"type": "thread.started", "thread_id": {tid!r}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "item_0", "type": "error", "message": "Configured service tier ultrafast is not supported"}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "item_1", "type": "agent_message", "text": "Intermediate progress chatter"}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "item_2", "type": "command_execution", "command": "ls", "exit_code": 0}}}}), flush=True)
delay = float(os.environ.get("TEST_DELAY", "0"))
if delay > 0:
    time.sleep(delay)
if exit_code != 0:
    sys.exit(exit_code)
print(json.dumps({{"type": "item.completed", "item": {{"id": "item_3", "type": "agent_message", "text": "Final concise answer"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 909717, "cached_input_tokens": 765824, "cache_write_input_tokens": 0, "output_tokens": 12544, "reasoning_output_tokens": 2543}}}}), flush=True)
sys.exit(0)
""",
    )

    env = {
        "HOME": str(home),
        "PATH": f"{slow_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "TEST_DELAY": "1.2",
    }

    # 1. Start async and verify live meta.json gets thread_id + progress + effective model WHILE RUNNING
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "-"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None
    proc.stdin.write("Inspect telemetry")
    proc.stdin.close()

    live_tid_seen = None
    live_model_seen = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and proc.poll() is None:
        metas = list((cache_dir / "runs").glob("*/meta.json")) if (cache_dir / "runs").is_dir() else []
        if metas:
            try:
                m = json.loads(metas[0].read_text(encoding="utf-8"))
                if m.get("status") == "running" and m.get("thread_id") == tid:
                    live_tid_seen = m["thread_id"]
                    live_model_seen = m.get("model")
                    break
            except (OSError, json.JSONDecodeError):
                pass
        time.sleep(0.05)

    assert proc.stdout is not None and proc.stderr is not None
    proc.wait(timeout=15)
    stdout = proc.stdout.read()
    stderr = proc.stderr.read()
    assert proc.returncode == 0, stderr
    assert live_tid_seen == tid, "meta.json must populate thread_id live before process exits"
    assert live_model_seen == "gpt-6.2-sol", "meta.json must resolve effective model from config.toml"

    run_id = extract_run_id(stdout)
    header = stdout.splitlines()[0]
    assert "tokens(in=909717, cached=765824, out=12544)" in header
    assert "net_in=143893" in header
    assert "ctx=154786/828400" in header
    assert "warnings=1" in header

    meta = json.loads((cache_dir / "runs" / run_id / "meta.json").read_text(encoding="utf-8"))
    assert meta["model"] == "gpt-6.2-sol"
    assert meta["errors"] == []
    assert meta["warnings"] == ["Configured service tier ultrafast is not supported"]
    assert meta["net_new_input_tokens"] == 143893
    assert meta["token_usage"]["reasoning_output_tokens"] == 2543
    assert meta["context_usage"]["context_tokens"] == 154786
    assert meta["context_usage"]["context_window"] == 828400
    assert meta["progress"]["completed_commands"] == 1

    # -o fallback must keep only the final agent_message, not intermediate progress chatter
    last_msg = (cache_dir / "runs" / run_id / "last_message.md").read_text(encoding="utf-8")
    assert last_msg == "Final concise answer"

    # 2. On nonzero exit where error only appeared as item.completed(type="error"), surface it in meta["errors"]
    res_fail = run_cli(["start"], env={**env, "TEST_DELAY": "0", "TEST_EXIT_CODE": "1"}, input_text="Fail check")
    assert res_fail.returncode == 1
    fail_run_id = extract_run_id(res_fail.stdout)
    fail_meta = json.loads((cache_dir / "runs" / fail_run_id / "meta.json").read_text(encoding="utf-8"))
    assert "Configured service tier ultrafast is not supported" in fail_meta["errors"]


def test_fresh_memory_isolation_untracked_adversarial_review_and_security_hardening(tmp_path: Path) -> None:
    import socket
    import xml.etree.ElementTree as ET

    home = tmp_path / "home"
    home.mkdir()
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
    }

    # 1. `start --fresh` disables Codex persistent memories by default; `--with-memories` opts back in;
    # plain `start` does not inject memory-disable overrides.
    r_plain = run_cli(["start", "--cwd", str(repo_dir)], env=env, input_text="Plain start")
    assert r_plain.returncode == 0, r_plain.stderr
    plain_argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "features.memories=false" not in plain_argv
    plain_meta = json.loads((cache_dir / "runs" / extract_run_id(r_plain.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert plain_meta["memories_disabled"] is False

    r_fresh = run_cli(["start", "--fresh", "--cwd", str(repo_dir)], env=env, input_text="Fresh blind start")
    assert r_fresh.returncode == 0, r_fresh.stderr
    fresh_argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "features.memories=false" in fresh_argv
    assert "memories.use_memories=false" in fresh_argv
    assert "memories.generate_memories=false" in fresh_argv
    fresh_meta = json.loads((cache_dir / "runs" / extract_run_id(r_fresh.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert fresh_meta["memories_disabled"] is True

    r_optin = run_cli(
        ["start", "--fresh", "--with-memories", "--cwd", str(repo_dir)],
        env=env,
        input_text="Fresh with opt-in memories",
    )
    assert r_optin.returncode == 0, r_optin.stderr
    optin_argv = json.loads(capture_file.read_text(encoding="utf-8"))["argv"]
    assert "features.memories=false" not in optin_argv
    optin_meta = json.loads((cache_dir / "runs" / extract_run_id(r_optin.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert optin_meta["memories_disabled"] is False

    # 2. `adversarial-review --files` disables memories and detects untracked (`??`) target files cleanly
    untracked_doc = repo_dir / "docs" / "draft_plan.md"
    untracked_doc.parent.mkdir(parents=True, exist_ok=True)
    untracked_doc.write_text("# Draft Plan\n", encoding="utf-8")
    spec_file = tmp_path / "brief.md"
    spec_file.write_text("# Resolution Brief\n- Keep Section 3.1 flat\n", encoding="utf-8")

    r_adv = run_cli(
        [
            "adversarial-review",
            "--fresh",
            "--spec",
            str(spec_file),
            "--files",
            "docs/draft_plan.md",
            "--cwd",
            str(repo_dir),
        ],
        env=env,
    )
    assert r_adv.returncode == 0, r_adv.stderr
    adv_captured = json.loads(capture_file.read_text(encoding="utf-8"))
    assert "features.memories=false" in adv_captured["argv"]
    adv_xml = ET.fromstring(f"<root>\n{adv_captured['stdin']}\n</root>")
    diff_scope_el = adv_xml.find("./review_target/diff_scope")
    target_files_el = adv_xml.find("./review_target/target_files")
    assert diff_scope_el is not None and diff_scope_el.text is not None
    assert target_files_el is not None and target_files_el.text is not None
    assert "docs/draft_plan.md" in target_files_el.text
    assert "untracked" in diff_scope_el.text.lower()
    adv_meta = json.loads((cache_dir / "runs" / extract_run_id(r_adv.stdout) / "meta.json").read_text(encoding="utf-8"))
    assert adv_meta["memories_disabled"] is True
    assert adv_meta["untracked_targets"] == ["docs/draft_plan.md"]

    # 3. Hardened FORBIDDEN_CONFIG_KEYS rejects sandbox_workspace_write & profile overrides,
    # and --fresh rejects -c overrides trying to silently re-enable memories
    for bad_cfg in (
        'sandbox_workspace_write.writable_roots=["/"]',
        "sandbox_workspace_write.network_access=true",
        'profile="unsafe_admin"',
        'sandbox_custom="bypass"',
    ):
        r_bad = run_cli(["start", "-c", bad_cfg, "--cwd", str(repo_dir)], env=env, input_text="Blocked")
        assert r_bad.returncode == 2, f"Expected config override {bad_cfg!r} to be rejected"

    r_mem_bypass = run_cli(
        ["start", "--fresh", "-c", "memories.use_memories=true", "--cwd", str(repo_dir)],
        env=env,
        input_text="Memory bypass attempt",
    )
    assert r_mem_bypass.returncode == 2, "Expected --fresh -c memories override to be rejected"

    # 4. Proxy env parser expands $VAR / ${VAR} references safely
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        proxy_env_file = home / ".config" / "codex" / "clash-proxy.env"
        proxy_env_file.parent.mkdir(parents=True, exist_ok=True)
        proxy_env_file.write_text(
            f'export BASE_PROXY="http://127.0.0.1:{port}"\nexport HTTPS_PROXY="$BASE_PROXY"\n',
            encoding="utf-8",
        )
        res_st = run_cli(["status"], env={**env, "CODEX_BIN": ""})
        assert res_st.returncode == 0, res_st.stderr
        st_data = json.loads(res_st.stdout)
        assert st_data["proxy_url"] == f"http://127.0.0.1:{port}"
        assert st_data["proxy_reachable"] is True
    finally:
        srv.close()

    # 5. Cleanup does NOT treat a stale worktree with a recycled PID (mismatched pid_start_id) as active
    r_wt = run_cli(["start", "--write", "--cwd", str(repo_dir)], env=env, input_text="Make worktree")
    assert r_wt.returncode == 0, r_wt.stderr
    wt_rid = extract_run_id(r_wt.stdout)
    wt_meta_path = cache_dir / "runs" / wt_rid / "meta.json"
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        wt_meta = json.loads(wt_meta_path.read_text(encoding="utf-8"))
        wt_meta["status"] = "running"
        wt_meta["pid"] = bystander.pid
        wt_meta["pid_start_id"] = "proc_starttime:0"
        wt_meta["runner_pid"] = bystander.pid
        wt_meta["runner_start_id"] = "proc_starttime:0"
        wt_meta_path.write_text(json.dumps(wt_meta, indent=2), encoding="utf-8")

        r_clean = run_cli(["cleanup", wt_rid], env=env)
        assert r_clean.returncode == 0, f"Recycled PID should not block cleanup: {r_clean.stderr}"
        assert not (cache_dir / "worktrees" / wt_rid).exists()
    finally:
        bystander.terminate()
        bystander.wait(timeout=3)

    # 6. `cancel` TOCTOU guard: if the runner finishes with `status="succeeded"` while cancel waits,
    # cancel MUST NOT overwrite the terminal `succeeded` status with `cancelled`.
    race_rid = "20261201T000000Z-start-race0001"
    race_dir = cache_dir / "runs" / race_rid
    race_dir.mkdir(parents=True)
    race_meta_path = race_dir / "meta.json"
    finisher = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import json, signal, time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "time.sleep(0.2); "
                f"p = {str(race_meta_path)!r}; "
                "d = json.loads(open(p).read()); "
                "d['status'] = 'succeeded'; d['exit_code'] = 0; "
                "open(p, 'w').write(json.dumps(d))"
            ),
        ]
    )
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("codex_run_mod", str(SCRIPT_PATH))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fin_start_id = mod.get_process_start_id(finisher.pid)
        race_meta_path.write_text(
            json.dumps(
                {
                    "run_id": race_rid,
                    "subcommand": "start",
                    "status": "running",
                    "runner_pid": finisher.pid,
                    "runner_start_id": fin_start_id,
                    "pid": None,
                    "pid_start_id": None,
                    "pgid": None,
                    "errors": [],
                }
            ),
            encoding="utf-8",
        )
        r_race = run_cli(["cancel", race_rid], env=env)
        assert r_race.returncode == 0, r_race.stderr
        race_out = json.loads(r_race.stdout)
        assert race_rid in race_out["already_finished"]
        assert race_rid not in race_out["cancelled"]
        final_race_meta = json.loads(race_meta_path.read_text(encoding="utf-8"))
        assert final_race_meta["status"] == "succeeded"
    finally:
        finisher.wait(timeout=5)


def test_runs_progress_probe_partial_output_markers_and_adversarial_review_language_contract(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    fake_codex = make_fake_codex(home / ".local" / "bin" / "codex")
    cache_dir = tmp_path / "cache"
    capture_file = tmp_path / "capture.json"
    repo_dir = init_git_repo(tmp_path / "repo")

    env = {
        "HOME": str(home),
        "PATH": f"{fake_codex.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_CAPTURE": str(capture_file),
    }

    # 1. Normal succeeded run: stderr emits immediate startup locator; meta records output_source & partial_output=False
    r_ok = run_cli(["start", "--cwd", str(repo_dir)], env=env, input_text="Inspect cleanly.")
    assert r_ok.returncode == 0, r_ok.stderr
    ok_rid = extract_run_id(r_ok.stdout)
    assert f"run_id={ok_rid}" in r_ok.stderr and "meta=" in r_ok.stderr
    assert "partial=true" not in r_ok.stdout
    ok_meta = json.loads((cache_dir / "runs" / ok_rid / "meta.json").read_text(encoding="utf-8"))
    assert ok_meta["output_source"] == "final_file"
    assert ok_meta["partial_output"] is False

    # 2. Failed run with intermediate agent message but no final -o file:
    #    must set output_source='events_fallback', partial_output=True, and flag PARTIAL in envelope
    env_fail = {
        **env,
        "FAKE_CODEX_SKIP_OUTPUT_FILE": "1",
        "FAKE_CODEX_EXIT_CODE": "1",
        "FAKE_CODEX_EVENTS_MESSAGE": "Still scanning src/app.py before crash...",
    }
    r_fail = run_cli(["start", "--cwd", str(repo_dir)], env=env_fail, input_text="Will crash mid-run.")
    assert r_fail.returncode == 1
    fail_rid = extract_run_id(r_fail.stdout)
    assert "partial=true" in r_fail.stdout
    assert "PARTIAL / UNFINISHED OUTPUT" in r_fail.stdout
    assert "Still scanning src/app.py before crash..." in r_fail.stdout
    fail_meta = json.loads((cache_dir / "runs" / fail_rid / "meta.json").read_text(encoding="utf-8"))
    assert fail_meta["output_source"] == "events_fallback"
    assert fail_meta["partial_output"] is True

    # 3. `runs` subcommand lists recent runs, inspects a specific run_id, and flags live vs stale running state
    #    Create a fake stale running entry with a dead PID to verify is_active=False
    stale_rid = "20261130T000001Z-start-stale001"
    stale_dir = cache_dir / "runs" / stale_rid
    stale_dir.mkdir(parents=True, exist_ok=True)
    (stale_dir / "meta.json").write_text(
        json.dumps(
            {
                "run_id": stale_rid,
                "subcommand": "start",
                "status": "running",
                "started_at": "2026-11-30T00:00:01Z",
                "pid": 99999999,
                "pid_start_id": "proc_starttime:0",
                "runner_pid": 99999998,
                "runner_start_id": "proc_starttime:0",
                "progress": {"completed_commands": 3, "agent_messages": 1, "last_event_at": "2026-11-30T00:00:10Z"},
            }
        ),
        encoding="utf-8",
    )

    r_list = run_cli(["runs", "--json"], env=env)
    assert r_list.returncode == 0, r_list.stderr
    runs_payload = json.loads(r_list.stdout)
    by_id = {item["run_id"]: item for item in runs_payload["runs"]}
    assert ok_rid in by_id and fail_rid in by_id and stale_rid in by_id
    assert by_id[ok_rid]["partial_output"] is False
    assert by_id[fail_rid]["partial_output"] is True
    assert by_id[stale_rid]["is_active"] is False

    r_active = run_cli(["runs", "--active", "--json"], env=env)
    assert r_active.returncode == 0, r_active.stderr
    assert json.loads(r_active.stdout)["runs"] == []

    r_single = run_cli(["runs", ok_rid, "--json"], env=env)
    assert r_single.returncode == 0, r_single.stderr
    single_data = json.loads(r_single.stdout)
    assert single_data["run"]["run_id"] == ok_rid

    # 4. `adversarial-review` embeds <execution_rules> with auto-detected Chinese language, anti-recursion, and gap disclosure
    zh_spec = tmp_path / "resolution_zh.md"
    zh_spec.write_text("# 决议简报\n\n- D1: 保持零依赖架构\n", encoding="utf-8")
    r_adv_zh = run_cli(
        ["adversarial-review", "--cwd", str(repo_dir), "--spec", str(zh_spec), "--commit", "HEAD"],
        env=env,
    )
    assert r_adv_zh.returncode == 0, r_adv_zh.stderr
    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    stdin_xml = captured["stdin"]
    assert "<execution_rules>" in stdin_xml
    assert "Chinese" in stdin_xml
    assert "`agy`" in stdin_xml
    assert "gap" in stdin_xml.lower()

    # Explicit --lang en overrides even if spec has CJK
    r_adv_en = run_cli(
        ["adversarial-review", "--cwd", str(repo_dir), "--spec", str(zh_spec), "--lang", "en", "--commit", "HEAD"],
        env=env,
    )
    assert r_adv_en.returncode == 0, r_adv_en.stderr
    captured_en = json.loads(capture_file.read_text(encoding="utf-8"))
    assert "Write the entire review in English" in captured_en["stdin"]

    # 5. Closed/broken stderr pipe during startup locator must NOT crash or leak the spawned Codex process
    r_fd, w_fd = os.pipe()
    os.close(r_fd)  # Immediately break the pipe so writing to w_fd raises BrokenPipeError
    try:
        proc_broken_err = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "start", "--cwd", str(repo_dir)],
            input="Verify broken stderr resilience.",
            stdout=subprocess.PIPE,
            stderr=w_fd,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
    finally:
        os.close(w_fd)
    assert proc_broken_err.returncode == 0
    broken_rid = extract_run_id(proc_broken_err.stdout)
    broken_meta = json.loads((cache_dir / "runs" / broken_rid / "meta.json").read_text(encoding="utf-8"))
    assert broken_meta["status"] == "succeeded"

    # 6. Exit code 0 with events_fallback but NO turn.completed and NO -o file must be conservatively flagged partial_output=True
    env_incomplete_zero = {
        **env,
        "FAKE_CODEX_SKIP_OUT_FILE": "1",
        "FAKE_CODEX_SKIP_TURN_COMPLETED": "1",
        "FAKE_CODEX_RESPONSE": "Still checking caller sites...",
    }
    r_inc0 = run_cli(["start", "--cwd", str(repo_dir)], env=env_incomplete_zero, input_text="Exit 0 without completion.")
    assert r_inc0.returncode == 0, r_inc0.stderr
    inc0_rid = extract_run_id(r_inc0.stdout)
    assert "partial=true" in r_inc0.stdout
    assert "PARTIAL / UNFINISHED OUTPUT" in r_inc0.stdout
    inc0_meta = json.loads((cache_dir / "runs" / inc0_rid / "meta.json").read_text(encoding="utf-8"))
    assert inc0_meta["output_source"] == "events_fallback"
    assert inc0_meta["partial_output"] is True

    # 7. Finalizing runner (child pid already exited, identity-verified runner_pid still alive) stays is_active=True in `runs`
    import importlib.util

    spec_mod = importlib.util.spec_from_file_location("codex_run_active_mod", str(SCRIPT_PATH))
    assert spec_mod and spec_mod.loader
    mod = importlib.util.module_from_spec(spec_mod)
    spec_mod.loader.exec_module(mod)

    fin_rid = "20261201T120000Z-start-finaliz1"
    fin_dir = cache_dir / "runs" / fin_rid
    fin_dir.mkdir(parents=True, exist_ok=True)
    (fin_dir / "meta.json").write_text(
        json.dumps(
            {
                "run_id": fin_rid,
                "subcommand": "start",
                "status": "running",
                "started_at": "2026-12-01T12:00:00Z",
                "pid": 99999999,
                "pid_start_id": "proc_starttime:0",
                "runner_pid": os.getpid(),
                "runner_start_id": mod.get_process_start_id(os.getpid()),
                "progress": {"completed_commands": 5, "agent_messages": 1, "last_event_at": "2026-12-01T12:00:10Z"},
            }
        ),
        encoding="utf-8",
    )
    r_fin_active = run_cli(["runs", "--active", "--json"], env=env)
    assert r_fin_active.returncode == 0, r_fin_active.stderr
    fin_active_ids = [item["run_id"] for item in json.loads(r_fin_active.stdout)["runs"]]
    assert fin_rid in fin_active_ids
    fin_item = next(item for item in json.loads(r_fin_active.stdout)["runs"] if item["run_id"] == fin_rid)
    assert fin_item["status"] == "running" and fin_item["is_active"] is True and fin_item["elapsed_seconds"] is not None






def load_runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("delegate_runner", SCRIPT_PATH)
    assert spec and spec.loader
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    return runner


def test_cleanup_holds_exclusive_lock_through_removal_and_keeps_inode(
    tmp_path: Path, monkeypatch,
) -> None:
    import fcntl

    runner = load_runner()
    cache = tmp_path / "cache"
    worktrees = cache / "worktrees"
    worktree = worktrees / "orphan"
    worktree.mkdir(parents=True)
    with runner.hold_worktree_shared_lock(str(worktree), worktrees):
        assert runner.main(["cleanup", "orphan", "--cache-dir", str(cache)]) == 1
    lock = cache / "locks" / "orphan.lock"
    inode = lock.stat().st_ino
    remove = runner.remove_managed_worktree

    def remove_while_contended(**kwargs):
        with lock.open("r") as contender:
            try:
                fcntl.flock(contender, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError("a runner could get a shared lock during deletion")
        return remove(**kwargs)

    monkeypatch.setattr(runner, "remove_managed_worktree", remove_while_contended)
    assert runner.main(["cleanup", "orphan", "--cache-dir", str(cache)]) == 0
    assert not worktree.exists()
    assert lock.stat().st_ino == inode


def test_cleanup_rechecks_new_shared_run_after_taking_exclusive_lock(tmp_path: Path, monkeypatch, capsys) -> None:
    import contextlib

    runner = load_runner()
    cache = tmp_path / "cache"
    worktree = cache / "worktrees" / "origin"
    worktree.mkdir(parents=True)
    pid = os.getpid()
    start_id = runner.get_process_start_id(pid)
    assert start_id is not None
    acquire = runner.try_acquire_worktree_exclusive_lock

    @contextlib.contextmanager
    def register_new_holder(wt_raw, worktrees_root):
        with acquire(wt_raw, worktrees_root) as acquired:
            assert acquired
            run_dir = cache / "runs" / "new-reply"
            run_dir.mkdir(parents=True)
            (run_dir / "meta.json").write_text(json.dumps({
                "status": "running", "worktree_path": str(worktree), "pid": pid, "pid_start_id": start_id,
            }))
            yield acquired

    monkeypatch.setattr(runner, "try_acquire_worktree_exclusive_lock", register_new_holder)
    assert runner.main(["cleanup", "origin", "--cache-dir", str(cache)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["skipped"][0]["active_runs"] == ["new-reply"]
    assert worktree.is_dir()


def test_reply_revalidates_reused_worktree_under_shared_lock(tmp_path: Path, monkeypatch, capsys) -> None:
    import shutil

    runner = load_runner()
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    cache = tmp_path / "cache"
    repo = init_git_repo(tmp_path / "repo")
    env = {
        "HOME": str(home),
        "PATH": f"{fake.parent}:{os.environ['PATH']}",
        "CODEX_DELEGATE_CACHE_DIR": str(cache),
    }
    start = run_cli(["start", "--write", "--cwd", str(repo)], env=env, input_text="start")
    assert start.returncode == 0, start.stderr
    run_id = extract_run_id(start.stdout)
    thread_id = json.loads((cache / "runs" / run_id / "meta.json").read_text())["thread_id"]
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    prepare = runner.prepare_workspace_and_sandbox

    def prepare_then_clean(*args, **kwargs):
        workspace = prepare(*args, **kwargs)
        assert workspace["worktree_reused"]
        shutil.rmtree(workspace["worktree_path"])
        return workspace

    monkeypatch.setattr(runner, "prepare_workspace_and_sandbox", prepare_then_clean)
    prompt = tmp_path / "reply.txt"
    prompt.write_text("reply")
    assert runner.main(["reply", thread_id, "--cwd", str(repo), "--prompt-file", str(prompt)]) == 2
    assert "reused worktree was removed" in capsys.readouterr().err.lower()
    assert sorted(path.name for path in (cache / "runs").iterdir()) == [run_id]


def test_cleanup_merges_terminal_status_written_during_removal(tmp_path: Path, monkeypatch) -> None:
    runner = load_runner()
    cache = tmp_path / "cache"
    worktree = cache / "worktrees" / "shared"
    worktree.mkdir(parents=True)
    run_dir = cache / "runs" / "shared"
    run_dir.mkdir(parents=True)
    meta_path = run_dir / "meta.json"
    running = {"status": "running", "worktree_path": str(worktree)}
    meta_path.write_text(json.dumps(running))
    remove = runner.remove_managed_worktree

    def finish_before_removal(**kwargs):
        runner.write_json_atomic(meta_path, {
            **running, "status": "succeeded", "exit_code": 0, "thread_id": "completed-thread",
        })
        return remove(**kwargs)

    monkeypatch.setattr(runner, "remove_managed_worktree", finish_before_removal)
    assert runner.main(["cleanup", "shared", "--cache-dir", str(cache)]) == 0
    meta = json.loads(meta_path.read_text())
    assert meta["status"] == "succeeded"
    assert meta["exit_code"] == 0
    assert meta["thread_id"] == "completed-thread"
    assert meta["worktree_cleaned"] is True


def test_terminal_write_preserves_concurrent_forced_cleanup(tmp_path: Path, monkeypatch) -> None:
    runner = load_runner()
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    cache = tmp_path / "cache"
    repo = init_git_repo(tmp_path / "repo")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    def clean_before_terminal_write(home, thread_id):
        assert runner.main(["cleanup", "--all", "--force"]) == 0
        return None

    monkeypatch.setattr(runner, "read_rollout_context_usage", clean_before_terminal_write)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("start")
    assert runner.main(["start", "--write", "--cwd", str(repo), "--prompt-file", str(prompt)]) == 0
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text())
    assert meta["status"] == "succeeded"
    assert meta["worktree_cleaned"] is True
    assert meta["worktree_cleaned_at"]
    assert not Path(meta["worktree_path"]).exists()


def run_with_orphaned_log_writer(tmp_path: Path, *, detached: bool) -> tuple[str, dict]:
    import signal

    home = tmp_path / "home"
    cache = tmp_path / "cache"
    pid_path = tmp_path / "child.pid"
    fake = write_executable(
        home / ".local" / "bin" / "codex",
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        f"start_new_session={detached!r})\n"
        f"Path({str(pid_path)!r}).write_text(str(child.pid))\n"
        'Path(sys.argv[sys.argv.index("-o") + 1]).write_text("Final response.")\n'
        'print(\'{"type":"turn.completed"}\', flush=True)\n',
    )
    env = {"HOME": str(home), "PATH": str(fake.parent), "CODEX_DELEGATE_CACHE_DIR": str(cache)}
    try:
        result = run_cli(["start"], env=env, input_text="start")
        assert result.returncode == 0, result.stderr
        meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text())
        if not detached:
            assert not pid_is_alive(int(pid_path.read_text())), "the leader exited but its subprocess survived"
        return result.stdout, meta
    finally:
        if pid_path.is_file():
            try:
                os.kill(int(pid_path.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_normal_leader_exit_terminates_remaining_group_and_drains_logs(tmp_path: Path) -> None:
    _, meta = run_with_orphaned_log_writer(tmp_path, detached=False)
    assert meta["status"] == "succeeded"
    assert meta["partial_output"] is False


def test_log_drain_timeout_warns_and_marks_output_partial(tmp_path: Path) -> None:
    stdout, meta = run_with_orphaned_log_writer(tmp_path, detached=True)
    assert meta["partial_output"] is True
    assert "PARTIAL / UNFINISHED OUTPUT" in stdout
    assert any("stdout" in warning and "stderr" in warning for warning in meta["warnings"])


def test_config_decodes_forbidden_toml_keys_before_launch(tmp_path: Path) -> None:
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    capture = tmp_path / "capture.json"
    env = {
        "HOME": str(home), "PATH": str(fake.parent), "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
        "FAKE_CODEX_CAPTURE": str(capture),
    }
    for override in (
        r'features={"\u006demories"=true}',
        r'features."\u006demories"=true',
        r'"\U00000061pproval_policy"="never"',
        r'profiles={nested = {"\u0073andbox_workspace_write"={}}}',
        r'profiles=[{nested=[{"\u0077ritable_roots"=["/tmp"]}]}]',
        r'''projects = { "a\"b\\c".'sandbox_mode' = "workspace-write" }''',
        r'profiles={nested."\u0061pproval_policy"="never"}',
    ):
        result = run_cli(["start", "--fresh", "-c", override], env=env, input_text="check")
        assert result.returncode == 2, (override, result.stdout, result.stderr)
        assert "forbidden" in result.stderr or "memory isolation" in result.stderr
        assert not capture.exists()


def test_config_fails_closed_on_ambiguous_structure_and_accepts_safe_values() -> None:
    import pytest

    validate = load_runner().validate_config_override
    for override in (
        r'features={"\u006d"=true',
        r'features={"\u00"=true}',
        r'features={"\uD800"=true}',
        r'features={"\U00110000"=true}',
        r'features={"\q"=true}',
        r'features=[{test=true}]]',
        r'features={test="unterminated}',
        'features={test="incomplete' + chr(92),
        r'features={"test"suffix=true}',
        r'features={test=true} trailing',
        r'features={a=true b=false}',
        r'features=[{a=true}, ,{b=false}]',
        r'"""multiline_key"""=true',
        r'features={test="""unterminated}',
        r'features={test="""bad\qescape"""}',
        "features=" + "[" * 100 + "true" + "]" * 100,
    ):
        with pytest.raises(ValueError, match="Invalid -c/--config"):
            validate(override, memories_disabled=True)

    with pytest.raises(ValueError, match="conflicts with --fresh"):
        validate('features=[\n  # comment before table\n  {"\\u006demories"=true}\n]', memories_disabled=True)

    for override in (
        'shell_environment_policy.inherit=all',
        'model_reasoning_effort="high"',
        'features.fast_search=true',
        r'''projects . "/tmp/a.b=\"quoted\"\\path" = { 'safe.key' = ["a", { label = "line\nnext", note = "approval_policy" }] }''',
        r"""features.'\u006demories'=true""",
        r'other={"\u0053afe"=1, "\U00000041"=-1}',
        'features={test="""\nline 1\\\n  line 2 with "quote" """}',
        "features={test='''literal\nmultiline 'quote' '''}",
        'items=[\n  # leading comment\n  "alpha", # inline comment\n  "beta"\n]',
        'features.memories=true',
    ):
        validate(override, memories_disabled=override != 'features.memories=true')


def test_cache_directories_and_sensitive_files_are_private_under_umask_022(tmp_path: Path) -> None:
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    repo = init_git_repo(tmp_path / "repo")

    # 1. Fresh cache root: created with 0700 alongside all plugin-managed subdirs & 0600 files
    fresh_cache = tmp_path / "fresh-cache"
    capture_fresh = tmp_path / "capture-fresh.json"
    env_fresh = {
        "HOME": str(home), "PATH": f"{fake.parent}:{os.environ['PATH']}",
        "CODEX_DELEGATE_CACHE_DIR": str(fresh_cache), "FAKE_CODEX_CAPTURE": str(capture_fresh),
    }
    previous_umask = os.umask(0o022)
    try:
        result_fresh = run_cli(["start", "--write", "--cwd", str(repo)], env=env_fresh, input_text="private")
    finally:
        os.umask(previous_umask)
    assert result_fresh.returncode == 0, result_fresh.stderr
    assert json.loads(capture_fresh.read_text())["out_file_mode"] == 0o600
    fresh_run_dir = fresh_cache / "runs" / extract_run_id(result_fresh.stdout)
    for directory in (fresh_cache, fresh_cache / "runs", fresh_run_dir, fresh_cache / "locks", fresh_cache / "worktrees"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700, directory
    for filename in ("prompt.txt", "events.jsonl", "stderr.log", "last_message.md", "meta.json", ".meta.lock"):
        assert stat.S_IMODE((fresh_run_dir / filename).stat().st_mode) == 0o600, filename

    # 2. Pre-existing user-specified shared cache root: preserve root permissions, tighten owned subdirs & files
    shared_cache = tmp_path / "shared-cache"
    shared_runs = shared_cache / "runs"
    shared_runs.mkdir(parents=True)
    shared_cache.chmod(0o755)
    shared_runs.chmod(0o755)
    capture_shared = tmp_path / "capture-shared.json"
    env_shared = {
        "HOME": str(home), "PATH": f"{fake.parent}:{os.environ['PATH']}",
        "CODEX_DELEGATE_CACHE_DIR": str(shared_cache), "FAKE_CODEX_CAPTURE": str(capture_shared),
    }
    previous_umask = os.umask(0o022)
    try:
        result_shared = run_cli(["start", "--write", "--cwd", str(repo)], env=env_shared, input_text="private")
    finally:
        os.umask(previous_umask)
    assert result_shared.returncode == 0, result_shared.stderr
    assert stat.S_IMODE(shared_cache.stat().st_mode) == 0o755
    shared_run_dir = shared_runs / extract_run_id(result_shared.stdout)
    for directory in (shared_runs, shared_run_dir, shared_cache / "locks", shared_cache / "worktrees"):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700, directory
    for filename in ("prompt.txt", "events.jsonl", "stderr.log", "last_message.md", "meta.json", ".meta.lock"):
        assert stat.S_IMODE((shared_run_dir / filename).stat().st_mode) == 0o600, filename


def test_atomic_meta_replacement_never_creates_public_temporary_file(tmp_path: Path, monkeypatch) -> None:
    runner = load_runner()
    path = tmp_path / "meta.json"
    path.write_text('{"status":"running"}')
    path.chmod(0o644)
    replace = os.replace

    def replace_private_file(source, target):
        assert stat.S_IMODE(source.stat().st_mode) == 0o600
        replace(source, target)

    monkeypatch.setattr(runner.os, "replace", replace_private_file)
    previous_umask = os.umask(0o022)
    try:
        runner.update_run_meta_atomic(tmp_path, path, lambda latest: {"worktree_cleaned": True})
    finally:
        os.umask(previous_umask)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"status": "running", "worktree_cleaned": True}


def test_event_accumulator_matches_compatibility_parser_and_counts_progress() -> None:
    runner = load_runner()
    lines = [
        "non-JSON diagnostic",
        '{"type":"thread.started","session_id":"thread-1"}',
        '{"type":"item.completed","item":{"type":"command_execution","aggregated_output":"log"}}',
        '{"type":"item.completed","item":{"type":"agent_message","content":[{"text":"first"},"second"]}}',
        '{"type":"item.completed","item":{"type":"error","message":" retry "}}',
        '{"type":"item.completed","item":{"type":"assistant_message","text":"final"}}',
        '{"type":"turn.completed","usage":{"input_tokens":10,"cached_input_tokens":7,"output_tokens":true}}',
        '{"type":"turn.completed","usage":{"input_tokens":5,"output_tokens":2}}',
        '{"type":"turn.failed","error":{"message":"failure"}}',
    ]
    raw = "\n".join(lines) + "\n"
    expected = {
        "thread_id": "thread-1",
        "agent_messages": ["first\nsecond", "final"],
        "token_usage": {"input_tokens": 15, "cached_input_tokens": 7, "output_tokens": 2},
        "net_new_input_tokens": 8,
        "turn_completed": True,
        "errors": ["failure"],
        "warnings": ["retry"],
        "plain_text": "non-JSON diagnostic",
    }
    accumulator = runner.EventStreamAccumulator()
    for line in lines:
        accumulator.feed_line(line + "\n")
    assert accumulator.result() == runner.parse_events_jsonl(raw) == expected
    assert accumulator.progress["completed_commands"] == 1
    assert accumulator.progress["agent_messages"] == 2
    assert accumulator.progress["last_message_preview"] == "final"


def test_large_streams_keep_full_logs_on_disk_with_bounded_runner_memory(tmp_path: Path, monkeypatch) -> None:
    import tracemalloc

    runner = load_runner()
    home = tmp_path / "home"
    cache = tmp_path / "cache"
    count = 3072
    command = json.dumps({
        "type": "item.completed",
        "item": {"type": "command_execution", "aggregated_output": "x" * 4096},
    })
    summary = '{"type":"turn.completed","usage":{"input_tokens":13,"cached_input_tokens":5}}'
    final = '{"type":"item.completed","item":{"type":"agent_message","text":"final result"}}'
    ansi_prefix = "s" * 8191
    fake = write_executable(
        home / ".local" / "bin" / "codex",
        f"#!{sys.executable}\n"
        "import sys\n"
        f"for _ in range({count}): print({command!r})\n"
        f"print({summary!r})\n"
        f"print({final!r})\n"
        f"sys.stderr.write({ansi_prefix!r} + '\\x1b[31m' + 's' + '\\x1b[0m')\n"
        f"for _ in range({count}): sys.stderr.write('s' * 4096)\n"
        "sys.stderr.write('ENDING\\n')\n",
    )
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("start")

    tracemalloc.start()
    try:
        assert runner.main(["start", "--prompt-file", str(prompt)]) == 0
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024, f"runner allocated {peak:,} bytes for large streams"

    run_dir = next((cache / "runs").iterdir())
    events = (run_dir / "events.jsonl").read_text()
    assert events == (command + "\n") * count + summary + "\n" + final + "\n"
    assert (run_dir / "stderr.log").read_text() == "s" * (8192 + count * 4096) + "ENDING\n"
    meta = json.loads((run_dir / "meta.json").read_text())
    parsed = runner.parse_events_jsonl(events)
    assert meta["token_usage"] == parsed["token_usage"] == {"input_tokens": 13, "cached_input_tokens": 5}
    assert meta["net_new_input_tokens"] == parsed["net_new_input_tokens"] == 8
    assert meta["progress"]["completed_commands"] == count
    assert meta["output_source"] == "events_fallback"
    assert meta["partial_output"] is False
    assert (run_dir / "last_message.md").read_text() == "final result"
    assert any("stderr" in warning and "64 KiB" in warning for warning in meta["warnings"])


def test_fake_codex_rejects_bad_command_structure_and_option_combinations(tmp_path: Path) -> None:
    fake = make_fake_codex(tmp_path / "codex")
    capture = tmp_path / "capture.json"
    output = tmp_path / "last.md"
    env = {"FAKE_CODEX_CAPTURE": str(capture)}
    common = ["--json", "-o", str(output)]
    for argv in (
        ["resume", *common, "--last", "-"],
        ["--json", "exec", "-"],
        ["exec", *common, "unknown-subcommand", "-"],
        ["exec", *common, "--unknown-flag", "-"],
        ["exec", "resume", *common, "-C", str(tmp_path), "--last", "-"],
        ["exec", "resume", *common, "--last", "thread", "-"],
        ["exec", "resume", *common, "review", "--uncommitted"],
        ["exec", "fork", *common, "--last", "-"],
        ["exec", "review", *common, "-i", "image.png", "--uncommitted"],
        ["exec", "review", *common, "--base", "main", "--title", "title"],
        ["exec", "review", *common, "--uncommitted", "--commit", "deadbeef"],
        ["exec", "review", *common, "--uncommitted", "-"],
        ["exec", *common, "-m", "--skip-git-repo-check", "-"],
        ["exec", *common, "-c"],
        ["exec", *common, "-o", str(output), "-"],
    ):
        result = subprocess.run([str(fake), *argv], env=env, input="prompt", text=True, capture_output=True, timeout=3)
        assert result.returncode != 0, argv
        assert "invalid fake Codex invocation" in result.stderr, (argv, result.stderr)
        assert not capture.exists()
        assert not output.exists()


def test_review_rejects_title_without_commit_before_launch(tmp_path: Path) -> None:
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    capture = tmp_path / "capture.json"
    env = {
        "HOME": str(home), "PATH": str(fake.parent), "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
        "FAKE_CODEX_CAPTURE": str(capture),
    }
    result = run_cli(["review", "--base", "main", "--title", "title"], env=env)
    assert result.returncode == 2, result.stderr
    assert "--title requires --commit" in result.stderr
    assert not capture.exists()


def test_proc_stat_non_utf8_name_does_not_crash_pgid_or_pid_checks(tmp_path: Path, monkeypatch) -> None:
    runner = load_runner()
    fake_proc = tmp_path / "proc"
    bad_pid_dir = fake_proc / "12345"
    bad_pid_dir.mkdir(parents=True)
    # Non-UTF-8 comm name inside /proc/<pid>/stat
    (bad_pid_dir / "stat").write_bytes(
        b"12345 (bad\xffcomm) S 1 77777 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 987654\n"
    )

    real_path = runner.Path

    def patched_path(arg):
        if arg == "/proc":
            return fake_proc
        if isinstance(arg, str) and arg.startswith("/proc/"):
            return fake_proc / arg[len("/proc/"):]
        return real_path(arg)

    monkeypatch.setattr(runner, "Path", patched_path)
    monkeypatch.setattr(runner.os, "kill", lambda pid, sig: None)
    assert runner.is_pgid_alive(77777) is True
    assert runner.is_pgid_alive(88888) is False
    assert runner.is_pid_alive(12345) is True
    assert runner.get_process_start_id(12345) == "proc_starttime:987654"


def test_new_worktree_holds_shared_lock_before_git_worktree_add(tmp_path: Path, monkeypatch) -> None:
    import argparse

    runner = load_runner()
    home = tmp_path / "home"
    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    repo = init_git_repo(tmp_path / "repo")
    real_cache = tmp_path / "real-cache"
    real_cache.mkdir()
    cache = tmp_path / "cache-link"
    cache.symlink_to(real_cache)

    cleanup_ran = {"called": False, "payload": None}
    real_run_git = runner.run_git

    def run_git_and_race_cleanup(git_args, *a, **kw):
        res = real_run_git(git_args, *a, **kw)
        if git_args[:2] == ["worktree", "add"] and res.returncode == 0 and not cleanup_ran["called"]:
            cleanup_ran["called"] = True
            # Race `cleanup --all` via the PHYSICAL cache path while start used the SYMLINK cache path!
            env = {
                "HOME": str(home),
                "PATH": f"{fake.parent}:{os.environ['PATH']}",
                "CODEX_DELEGATE_CACHE_DIR": str(real_cache),
            }
            c_res = run_cli(["cleanup", "--all"], env=env)
            cleanup_ran["payload"] = json.loads(c_res.stdout)
        return res

    monkeypatch.setattr(runner, "run_git", run_git_and_race_cleanup)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")

    ns = argparse.Namespace(
        subcommand="start",
        cache_dir=str(cache),
        max_inline_bytes=8192,
        prompt_file=None,
        stdin_marker="-",
        cwd=str(repo),
        add_dirs=[],
        model=None,
        reasoning_effort=None,
        images=[],
        skip_git_repo_check=False,
        config_overrides=[],
        timeout=None,
        write=True,
        in_place=False,
        new_worktree=False,
        fresh=True,
        with_memories=False,
    )
    monkeypatch.setattr(runner, "read_prompt_input", lambda _args, _home: "create worktree safely")
    rc = runner.execute_codex_run(ns)
    assert rc == 0
    assert cleanup_ran["called"] is True
    assert cleanup_ran["payload"]["cleaned_worktrees"] == []
    assert any(item["reason"] == "active_run" for item in cleanup_ran["payload"]["skipped"])


def test_parse_events_jsonl_matches_streaming_with_unicode_line_separators() -> None:
    runner = load_runner()
    line = '{"type":"item.completed","item":{"type":"agent_message","text":"lineA\u2028lineB\u2029lineC"}}\n'
    acc = runner.EventStreamAccumulator()
    acc.feed_line(line)
    offline = runner.parse_events_jsonl(line)
    assert offline == acc.result()
    assert offline["agent_messages"] == ["lineA\u2028lineB\u2029lineC"]


def test_cleanup_refuses_symlinked_worktrees_subdir_pointing_outside_cache(tmp_path: Path) -> None:
    home = tmp_path / "home"
    outside = tmp_path / "outside-precious"
    victim = outside / "keep-me"
    victim.mkdir(parents=True)
    (victim / "data.txt").write_text("precious", encoding="utf-8")

    cache = tmp_path / "cache"
    cache.mkdir()
    outside.chmod(0o755)
    (cache / "worktrees").symlink_to(outside)

    runner = load_runner()
    assert runner.is_managed_worktree_path(str(cache / "worktrees" / "keep-me"), cache / "worktrees") is False

    fake = make_fake_codex(home / ".local" / "bin" / "codex")
    repo = init_git_repo(tmp_path / "repo")
    env = {"HOME": str(home), "PATH": f"{fake.parent}:{os.environ['PATH']}", "CODEX_DELEGATE_CACHE_DIR": str(cache)}
    res = run_cli(["cleanup", "--all"], env=env)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["cleaned_worktrees"] == []
    assert (victim / "data.txt").read_text(encoding="utf-8") == "precious"

    # `start --write` must also refuse the symlinked worktrees directory without chmodding or writing outside cache
    res_start = run_cli(["start", "--write", "--cwd", str(repo)], env=env, input_text="refuse symlinked worktrees")
    assert res_start.returncode == 2
    assert "symlinked" in res_start.stderr.lower()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
    assert list(outside.iterdir()) == [victim]


@pytest.mark.parametrize("subcommand", ["start", "reply", "fork", "review", "adversarial-review"])
def test_invalid_sandbox_ceiling_fails_before_prompt_or_workspace(subcommand, monkeypatch, capsys):
    runner = load_runner()
    monkeypatch.setenv("CODEX_DELEGATE_MAX_SANDBOX", "danger-full-access")

    def unexpected(*args, **kwargs):
        pytest.fail("invalid sandbox ceiling reached prompt or workspace handling")

    for name in ("read_prompt_input", "read_optional_prompt_input", "prepare_workspace_and_sandbox"):
        monkeypatch.setattr(runner, name, unexpected)
    assert runner.main([subcommand]) == 2
    assert "CODEX_DELEGATE_MAX_SANDBOX" in capsys.readouterr().err


@pytest.mark.parametrize("raw", ["", "  ", "danger-full-access", "READ-ONLY", "invalid"])
def test_sandbox_ceiling_status_and_maintenance_still_work(raw, fake_runner_env):
    env = {**fake_runner_env, "CODEX_DELEGATE_MAX_SANDBOX": raw}
    status = run_cli(["status"], env=env)
    assert status.returncode == 0
    assert json.loads(status.stdout)["max_sandbox_ceiling"]["valid"] is False
    assert run_cli(["runs", "--json"], env=env).returncode == 0
    for subcommand in ["cancel", "cleanup"]:
        result = run_cli([subcommand, "--all"], env=env)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("request_flags", [["--write"], ["--in-place"], ["--add-dir", "."]])
def test_read_only_ceiling_rejects_explicit_write_requests(request_flags, fake_runner_env, tmp_path):
    env = {**fake_runner_env, "CODEX_DELEGATE_MAX_SANDBOX": " read-only "}
    result = run_cli(["start", *request_flags], env=env)
    assert result.returncode == 2
    assert request_flags[0] in result.stderr and "CODEX_DELEGATE_MAX_SANDBOX" in result.stderr
    assert not (tmp_path / "cache").exists()


def test_sandbox_ceiling_parser_and_command_defense(tmp_path):
    runner = load_runner()
    assert runner.parse_max_sandbox_ceiling({}) is None
    assert runner.parse_max_sandbox_ceiling({"CODEX_DELEGATE_MAX_SANDBOX": " workspace-write "}) == "workspace-write"
    args = runner.build_parser().parse_args(["start"])
    with pytest.raises(ValueError, match="CODEX_DELEGATE_MAX_SANDBOX"):
        runner.build_exec_command(
            "codex", args, home=tmp_path, pass_cd=False, effective_cwd=str(tmp_path),
            last_msg_path=tmp_path / "out", target_thread=None, sandbox_mode="workspace-write",
            max_sandbox_ceiling="read-only",
        )


@pytest.mark.parametrize("override", [
    'windows.sandbox="elevated"',
    'windows={sandbox="elevated"}',
    r'"WiNdOwS" = {"sand\u0062ox".extra=true}',
    'windows.sandbox.extra=true',
])
def test_windows_sandbox_override_is_rejected_before_workspace(override, fake_runner_env, tmp_path):
    prompt = tmp_path / "prompt"
    prompt.write_text("check")
    result = run_cli(["start", "--write", "-c", override, "--prompt-file", str(prompt)], env=fake_runner_env)
    assert result.returncode == 2
    assert "windows.sandbox" in result.stderr
    assert not (tmp_path / "cache").exists()


def test_config_scanner_decodes_full_paths_and_allows_mcp_server_sandbox():
    runner = load_runner()
    scan = runner.ConfigOverrideScanner(r'"w\u0069ndows"={sandbox={extra=true}}').scan()
    assert ("windows", "sandbox", "extra") in scan
    for item in ['mcp_servers.sandbox.command="echo"', 'mcp_servers."sandbox".args=["a"]',
                 '"windows.sandbox"="literal key"', 'custom.windows.sandbox=true']:
        runner.validate_config_override(item)


@pytest.mark.parametrize("subcommand, effort", [
    ("start", "none"), ("reply", "minimal"), ("fork", "max"),
    ("review", "ultra"), ("adversarial-review", "xhigh"),
])
def test_execution_forwards_requested_service_tier_and_effort(subcommand, effort, fake_runner_env, tmp_path):
    repo = init_git_repo(tmp_path / "repo")
    args = [subcommand, "--cwd", str(repo), "--service-tier", " Fast_1 ", "--reasoning-effort", effort,
            "-c", 'custom.service_tier="separate"']
    if subcommand in ("reply", "fork"):
        args.extend(["--thread-id", "parent"])
    if subcommand in ("start", "reply", "fork"):
        args.extend(["--prompt-file", "-"])
    result = run_cli(args, env=fake_runner_env, input_text="check")
    assert result.returncode == 0, result.stderr + result.stdout
    sent = json.loads((tmp_path / "argv.json").read_text())["argv"]
    assert f'model_reasoning_effort="{effort}"' in sent
    assert 'service_tier="Fast_1"' in sent
    assert 'custom.service_tier="separate"' in sent
    meta = json.loads(next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text())
    assert meta["service_tier"] == "Fast_1" and meta["reasoning_effort"] == effort
    summary = run_cli(["runs", "--last", "--json"], env=fake_runner_env)
    assert json.loads(summary.stdout)["run"]["service_tier"] == "Fast_1"


@pytest.mark.parametrize("extra", [
    ["--service-tier="], ["--service-tier", " "], ["--service-tier", "abc\n"],
    ["--service-tier", "fast tier"], ["--service-tier", "x" * 33],
    ["--service-tier", "fast", "-c", 'service_tier="flex"'],
    ["--service-tier", "fast", "-c", r'"SERVICE\u005ftier"="flex"'],
])
def test_invalid_or_conflicting_service_tier_rejected_before_worktree(extra, fake_runner_env, tmp_path):
    result = run_cli(["start", "--write", "--prompt-file", "-", *extra], env=fake_runner_env, input_text="check")
    assert result.returncode == 2
    expected = "conflicts with a top-level service_tier" if "-c" in extra else "must contain 1"
    assert "--service-tier" in result.stderr and expected in result.stderr
    assert not (tmp_path / "cache").exists()


def test_status_projects_local_model_catalog_and_config_defaults(fake_runner_env, tmp_path):
    config_home = tmp_path / "custom-config"
    config_home.mkdir()
    (config_home / "config.toml").write_text('model="LocalModel"\nservice_tier="flex"\n[other]\nservice_tier="x"')
    expected_model = {
        "slug": "LocalModel", "display_name": "Local model", "visibility": "list",
        "default_reasoning_level": "medium",
        "supported_reasoning_levels": [{"effort": "medium", "description": "Balanced"}],
        "service_tiers": [{"id": "fast", "name": "Fast"}], "additional_speed_tiers": ["fast"],
        "context_window": 12345,
    }
    (config_home / "models_cache.json").write_text(json.dumps({
        "fetched_at": "2026-10-01T00:00:00Z", "client_version": "0.172.0",
        "models": [
            {**expected_model, "instructions": "excluded"},
            {"model": "localmodel"}, {"id": "Third"},
            {"slug": "hide-one", "visibility": "hide"}, {"slug": "hide-two", "visibility": "hidden"},
            {"slug": "hide-three", "hidden": True},
        ],
    }))
    result = run_cli(["status"], env={**fake_runner_env, "CODEX_HOME": str(config_home)})
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["config"]["service_tier"] == payload["config"]["top_level"]["service_tier"] == "flex"
    assert payload["model_catalog"] == {
        "source": "models_cache", "fetched_at": "2026-10-01T00:00:00Z", "client_version": "0.172.0",
        "models": [expected_model, {"slug": "localmodel"}, {"slug": "Third"}],
    }


@pytest.mark.parametrize("kind", [
    "missing", "denied", "symlink", "fifo", "directory", "too-large", "bad-json",
    "bad-shape", "bad-metadata", "bad-model-field", "surrogate", "non-json-number", "deep-field",
])
def test_unusable_model_cache_only_degrades_catalog(kind, fake_runner_env, tmp_path, monkeypatch, capsys):
    runner = load_runner()
    for key, value in fake_runner_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(runner, "_probe_proxy_tcp_reachability", lambda url: None)
    codex_home = Path(fake_runner_env["HOME"]) / ".codex"
    codex_home.mkdir(parents=True)
    cache = codex_home / "models_cache.json"
    if kind == "symlink":
        source = codex_home / "other.json"
        source.write_text('{"models":[{"slug":"unexpected"}]}')
        cache.symlink_to(source)
    elif kind == "fifo":
        os.mkfifo(cache)
    elif kind == "directory":
        cache.mkdir()
    elif kind == "too-large":
        cache.write_bytes(b'{"models":[]}' + b' ' * (4 * 1024 * 1024))
    elif kind == "bad-json":
        cache.write_bytes(b"\xff")
    elif kind == "bad-shape":
        cache.write_text('{"models":[{"display_name":"no identifier"}]}')
    elif kind == "bad-metadata":
        cache.write_text('{"models":[],"fetched_at":{"unexpected":"object"}}')
    elif kind == "bad-model-field":
        cache.write_text('{"models":[{"slug":"Example","context_window":false}]}')
    elif kind == "surrogate":
        cache.write_text(r'{"models":[{"slug":"\ud800"}]}')
    elif kind == "non-json-number":
        cache.write_text('{"models":[],"unused_field":NaN}')
    elif kind == "deep-field":
        cache.write_text('{"models":[{"slug":"Example","service_tiers":' + '[' * 600 + ']' * 600 + ' }]}')
    elif kind == "denied":
        actual_open = os.open

        def deny_model_read(path, flags, *args, **kwargs):
            if path == cache:
                raise PermissionError(path)
            return actual_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(runner.os, "open", deny_model_read)

    assert runner.main(["status"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["ok"] is True and first["version"].endswith("-fake")
    assert first["model_catalog"]["source"] == "unavailable"
    assert first["model_catalog"]["degraded_reason"]
    (codex_home / "config.toml").write_text('model="Fallback"')
    assert runner.main(["status"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["model_catalog"]["source"] == "config_toml"
    assert second["model_catalog"]["models"] == [{"slug": "Fallback"}]


def test_model_catalog_accepts_exactly_four_mib_without_a_network_probe(tmp_path, monkeypatch):
    runner = load_runner()
    monkeypatch.delenv("CODEX_HOME", raising=False)
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    blob = b'{"models":[{"slug":"AtLimit"}]}'
    (codex_home / "models_cache.json").write_bytes(blob.ljust(4 * 1024 * 1024))

    def unexpected(*args, **kwargs):
        pytest.fail("offline catalog invoked a network or process helper")

    monkeypatch.setattr(runner.socket, "create_connection", unexpected)
    monkeypatch.setattr(runner.subprocess, "run", unexpected)
    assert runner.read_codex_models_catalog(tmp_path)["models"] == [{"slug": "AtLimit"}]


def test_child_environment_drops_inherited_thread_ids_and_preserves_other_settings(monkeypatch, tmp_path):
    runner = load_runner()
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    variables = {
        "CODEX_THREAD_ID": "foreground-thread", "CODEX_SESSION_ID": "foreground-session",
        "NO_COLOR": "0", "CODEX_HOME": "custom-config", "HTTP_PROXY": "http://proxy:80",
        "OPENAI_API_KEY": "test-only", "PATH": os.pathsep.join(["/system/bin", str(local_bin)]),
    }
    for key, value in variables.items():
        monkeypatch.setenv(key, value)
    env = runner.build_codex_env(tmp_path, [{"bin_dir": "/nvm/bin"}])
    assert "CODEX_THREAD_ID" not in env and "CODEX_SESSION_ID" not in env
    assert env["NO_COLOR"] == "1"
    assert env["PATH"].split(os.pathsep) == [str(local_bin), "/nvm/bin", "/system/bin"]
    for key in ("CODEX_HOME", "HTTP_PROXY", "OPENAI_API_KEY"):
        assert env[key] == variables[key]
    assert all(os.environ[key] == value for key, value in variables.items())


def test_macos_app_launcher_is_last_resort_and_prefers_system_app(monkeypatch, tmp_path):
    runner = load_runner()
    monkeypatch.delenv("CODEX_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    relative_app = Path("Applications/Codex.app/Contents/Resources/codex")
    system_app = Path("/") / relative_app
    personal_app = make_fake_codex(tmp_path / relative_app)
    real_is_file = Path.is_file
    real_access = os.access
    monkeypatch.setattr(Path, "is_file", lambda path: (path == system_app and installed) or
                        (path != system_app and real_is_file(path)))
    monkeypatch.setattr(os, "access", lambda path, mode: path == system_app or real_access(path, mode))
    installed = False
    monkeypatch.setattr(runner.sys, "platform", "linux")
    assert runner.resolve_codex_launcher(tmp_path, []) == (None, "missing")
    monkeypatch.setattr(runner.sys, "platform", "darwin")
    assert runner.resolve_codex_launcher(tmp_path, []) == (str(personal_app), "macos_app")
    installed = True
    assert runner.resolve_codex_launcher(tmp_path, []) == (str(system_app), "macos_app")
    path_codex = make_fake_codex(tmp_path / "empty-path" / "codex")
    assert runner.resolve_codex_launcher(tmp_path, []) == (str(path_codex), "system_path")


def test_underlying_codex_only_looks_on_path_for_a_local_wrapper(monkeypatch, tmp_path, fake_runner_env):
    runner = load_runner()
    path = tmp_path / "bin" / "codex"
    native = tmp_path / "native"
    native.write_bytes(b"\x7fELF\x00")
    native.chmod(0o755)
    env = {"PATH": str(path.parent)}
    assert runner.resolve_underlying_codex(str(native), env) == str(native)
    for source in ("CODEX_BIN", "nvm", "macos_app", "system_path", "local_launcher"):
        assert runner.resolve_underlying_codex(str(native), env, source) == str(native)
    wrapper = make_fake_codex(tmp_path / "wrapper")
    assert runner.resolve_underlying_codex(str(wrapper), env) == str(path)
    assert runner.resolve_underlying_codex(str(wrapper), env, "local_launcher") == str(path)
    assert runner.resolve_underlying_codex(str(wrapper), env, "CODEX_BIN") == str(wrapper)
    result = run_cli(["status"], env={**fake_runner_env, "CODEX_BIN": str(wrapper)})
    assert json.loads(result.stdout)["resolved_binary"] == str(wrapper)


@pytest.mark.parametrize("invalid", ["0", "-1", "inf", "-inf", "nan"])
def test_idle_timeout_must_be_finite_and_positive_before_workspace(invalid, fake_runner_env, tmp_path):
    result = run_cli(["start", "--write", "--prompt-file", "-", f"--idle-timeout={invalid}"],
                     env=fake_runner_env, input_text="check")
    assert result.returncode == 2
    assert "--idle-timeout must be a positive" in result.stderr
    assert not (tmp_path / "cache").exists()


def test_idle_timeout_terminates_silent_process_and_appears_in_runs(fake_runner_env, tmp_path):
    env = {**fake_runner_env, "FAKE_CODEX_SLEEP_SECONDS": "5"}
    result = run_cli(["start", "--idle-timeout", "0.4"], env=env, input_text="check")
    assert result.returncode == 124, result.stderr
    assert "idle" in result.stdout.lower()
    meta = json.loads(next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text())
    assert (meta["status"], meta["timed_out"], meta["exit_code"], meta["timeout_reason"]) == (
        "timed_out", True, 124, "idle",
    )
    assert meta["idle_timeout_seconds"] == 0.4
    summary = run_cli(["runs", "--last", "--json"], env=env)
    assert json.loads(summary.stdout)["run"]["timeout_reason"] == "idle"


@pytest.mark.parametrize("fd", [1, 2], ids=["stdout", "stderr"])
def test_idle_watchdog_uses_bytes_before_newline_and_preserves_split_utf8(fd, fake_runner_env, tmp_path):
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response=f"""
for chunk in [b'{{"type":"item.completed","item":{{"type":"agent_message","text":"', b'\\xe4', b'\\xb8', b'\\xad', b'"}}}}\\r\\n']:
    os.write({fd}, chunk)
    time.sleep(0.23)
""")
    result = run_cli(["start", "--idle-timeout", "0.75"], env=fake_runner_env, input_text="check")
    assert result.returncode == 0, result.stderr + result.stdout
    run_dir = next((tmp_path / "cache" / "runs").iterdir())
    line = '{"type":"item.completed","item":{"type":"agent_message","text":"中"}}'
    if fd == 1:
        assert (run_dir / "events.jsonl").read_bytes().startswith((line + "\r\n").encode())
    else:
        assert (run_dir / "stderr.log").read_text().startswith(line + "\n")


def test_rollout_context_uses_only_exact_safe_thread_filenames(tmp_path, monkeypatch):
    runner = load_runner()
    monkeypatch.delenv("CODEX_HOME", raising=False)
    sessions = tmp_path / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    for name, model in [
        ("rollout-2026-12-02-thread-a.jsonl", "exact"),
        ("thread-a.jsonl", "bare-wrong"),
        ("mismatchthread-a.jsonl", "wrong"),
    ]:
        path = sessions / name
        path.write_text(json.dumps({"type": "turn_context", "payload": {"model": model}}))
    # Even if bare filename has a newer mtime, it must not preempt -<thread_id>.jsonl.
    os.utime(sessions / "thread-a.jsonl", (time.time() + 10, time.time() + 10))
    (sessions / "rollout-link-thread-a.jsonl").symlink_to(sessions / "mismatchthread-a.jsonl")
    assert runner.read_rollout_context_usage(tmp_path, "thread-a")["model"] == "exact"
    (sessions / "rollout-2026-12-02-thread-a.jsonl").unlink()
    assert runner.read_rollout_context_usage(tmp_path, "thread-a") is None
    for unsafe_id in ("*", "thread-?", "thread-[a]", "../thread-a", r"elsewhere\thread-a"):
        assert runner.read_rollout_context_usage(tmp_path, unsafe_id) is None


@pytest.mark.parametrize("kind", ["reply-growth", "new-growth", "fork-growth", "last-growth", "no-watchdog",
                                   "reply-mtime", "reply-replacement", "reply-truncate", "fork-parent", "reply-substring"])
def test_idle_watchdog_tracks_only_growth_of_the_bound_rollout(kind, fake_runner_env):
    sessions = Path(fake_runner_env["HOME"]) / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    initial_tid = "notparent" if kind == "reply-substring" else "parent"
    old = sessions / f"rollout-{initial_tid}.jsonl"
    old.write_bytes(b"x" * 128)
    new = sessions / "rollout-child.jsonl"
    new.write_bytes(b"existing history")
    activity_file = new if kind in ("new-growth", "fork-growth", "last-growth") else old
    action = {
        "reply-mtime": "os.utime(rollout, None)",
        "reply-replacement": "temp = rollout.with_suffix('.tmp'); temp.write_bytes(b'z' * (200 + index)); temp.replace(rollout)",
        "reply-truncate": "os.truncate(rollout, 120 - index)",
    }.get(kind, "with rollout.open('ab') as stream: stream.write(b'z')")
    announced_thread = "parent" if kind == "fork-parent" else "child" if activity_file == new else None
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response=f"""
rollout = Path({str(activity_file)!r})
if {announced_thread!r}:
    print(json.dumps({{"type": "thread.started", "thread_id": {announced_thread!r}}}), flush=True)
for index in range(9):
    time.sleep(0.23)
    {action}
""")
    if kind.startswith("reply"):
        args = ["reply", "--thread-id", "parent"]
    elif kind.startswith("fork"):
        args = ["fork", "--thread-id", "parent"]
    elif kind.startswith("last"):
        args = ["reply", "--last"]
    else:
        args = ["start"]
    if kind != "no-watchdog":
        args.extend(["--idle-timeout", "1.1"])
    result = run_cli(args, env={**fake_runner_env, "FAKE_CODEX_THREAD_ID": "child"}, input_text="check")
    expected = 0 if kind.endswith("growth") or kind == "no-watchdog" else 124
    assert result.returncode == expected, result.stderr + result.stdout


@pytest.mark.parametrize("cancel", ["none", "marker", "signal"])
def test_coincident_timeout_and_cancellation_have_consistent_terminal_state(
    cancel, fake_runner_env, tmp_path, monkeypatch,
):
    import signal

    runner = load_runner()
    for key, value in fake_runner_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("FAKE_CODEX_SLEEP_SECONDS", "5")
    original_terminate = runner.terminate_process_group

    def terminate(proc):
        if cancel == "marker":
            meta = next((tmp_path / "cache" / "runs").glob("*/meta.json"))
            (meta.parent / "cancel.requested").touch()
        elif cancel == "signal":
            signal.raise_signal(signal.SIGINT)
        original_terminate(proc)

    monkeypatch.setattr(runner, "terminate_process_group", terminate)
    prompt = tmp_path / "prompt"
    prompt.write_text("check")
    rc = runner.main(["start", "--prompt-file", str(prompt), "--timeout", "0.4", "--idle-timeout", "0.4"])
    meta = json.loads(next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text())
    expected = {"none": (124, "timed_out", True, "wall"),
                "marker": (143, "cancelled", False, None), "signal": (130, "cancelled", False, None)}[cancel]
    assert (rc, meta["status"], meta["timed_out"], meta["timeout_reason"]) == expected
    assert meta["exit_code"] == rc


def test_proxy_redactor_handles_known_variants_and_unknown_url_authorities():
    runner = load_runner()
    known = 'proxy-user:p"äss\\word@proxy.test:80'
    escaped = json.dumps(known, ensure_ascii=True)[1:-1]
    plain = "user@example.com git@github.com:org/repo.git"
    text = f"{known} {escaped} SOCKS5H://p%40ss:s%40fe@[::1]:99999/path {plain}"
    redacted = runner.redact_proxy_credentials(text, [known])
    assert "proxy-user" not in redacted and "***@proxy.test:80" in redacted
    assert "SOCKS5H://***@[::1]:99999/path" in redacted and plain in redacted
    for port in ("abc", "99999"):
        invalid = runner.redact_proxy_url(f"http://private:password@[::1]:{port}")
        assert "private" not in invalid and "password" not in invalid
    for scheme in ("http", "HTTPS", "socks4", "socks4a", "socks5", "SOCKS5H"):
        assert runner.redact_proxy_credentials(f"{scheme}://user:pw@host/path") == f"{scheme}://***@host/path"


@pytest.mark.parametrize("output_source", ["final_file", "events_fallback", "failure"])
def test_transferable_artifacts_redact_proxy_credentials_before_truncation(
    output_source, fake_runner_env, tmp_path,
):
    known = "wrapper-user:wrapper-secret@wrapper.test:123"
    envfile = Path(fake_runner_env["HOME"]) / ".config" / "codex" / "clash-proxy.env"
    envfile.parent.mkdir(parents=True)
    envfile.write_text(f"export HTTPS_PROXY='{known}'\n")
    credential = "p" * 200
    long_url = f"https://private:{credential}@proxy.test:123"
    escaped_known = 'another-user:another"secret@proxy.test:321'
    escaped = json.dumps(escaped_known)[1:-1]
    cmd_value = f'custom.proxy="{known}"'
    body = f"first {long_url} then {known} and {escaped}"
    stderr_prefix = "s" * 8190
    unknown = "socks5h://stderr-user:stderr-secret@[::1]:abc"
    huge_userinfo = "https://" + "u" * 70000 + ":last-secret@oversized.test"
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response=f"""
os.write(2, {stderr_prefix.encode()!r} + b'so')
time.sleep(0.06)
os.write(2, b'cks5h://stderr-user:std\\x1b[31merr-secret@[::1]:abc\\x1b[0m\\n')
sys.stderr.write({huge_userinfo!r} + '\\n' + {escaped!r} + '\\n')
sys.stderr.flush()
print(json.dumps({{"type": "item.completed", "item": {{"type": "error", "message": {known!r}}}}}), flush=True)
""")
    env = {**fake_runner_env, "FAKE_CODEX_RESPONSE": body, "ALL_PROXY": escaped_known,
           "FAKE_CODEX_STDERR": "", "FAKE_CODEX_SKIP_OUT_FILE": str(int(output_source != "final_file"))}
    if output_source == "failure":
        env.update(FAKE_CODEX_EXIT_CODE="7", FAKE_CODEX_ERROR_EVENT=long_url, FAKE_CODEX_EVENTS_MESSAGE=body)
    result = run_cli(["start", "-c", cmd_value], env=env, input_text="check")
    assert result.returncode == (7 if output_source == "failure" else 0)
    run_dir = next((tmp_path / "cache" / "runs").iterdir())
    sent = json.loads((tmp_path / "argv.json").read_text())["argv"]
    assert cmd_value in sent
    assert long_url in (run_dir / "events.jsonl").read_text()
    assert known in (run_dir / "events.jsonl").read_text()
    meta = json.loads((run_dir / "meta.json").read_text())
    assert meta["progress"]["last_message_preview"].startswith("first https://***@proxy.test:123")
    assert meta["output_source"] == ("events_fallback" if output_source == "failure" else output_source)
    assert "***@wrapper.test:123" in " ".join(meta["command"])
    assert stat.S_IMODE((run_dir / "last_message.md").stat().st_mode) == 0o600
    safe_log = (run_dir / "stderr.log").read_text()
    assert safe_log.startswith(stderr_prefix + "socks5h://***@[::1]:abc\n")
    assert "***@proxy.test:321" in safe_log and unknown not in safe_log
    for output in (result.stdout, result.stderr, safe_log, (run_dir / "last_message.md").read_text(),
                   (run_dir / "meta.json").read_text()):
        assert all(secret not in output for secret in (
            credential[:100], "wrapper-secret", "stderr-secret", "another", "last-secret", "u" * 100,
        ))


def test_proxy_credentials_are_redacted_in_parser_status_and_maintenance(fake_runner_env, tmp_path):
    secret = "https://private:example-secret@proxy.test:not-a-port"
    no_scheme = "private:other-secret@proxy.test:invalid"
    env = {**fake_runner_env, "HTTP_PROXY": no_scheme}
    config = Path(env["HOME"]) / ".codex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'proxy="{no_scheme}"\n')
    fake = make_fake_codex(Path(env["CODEX_BIN"]))
    shim = fake.read_text().replace(
        'print("codex-cli 0.172.0-fake")', f'print({secret!r}); sys.stderr.write({no_scheme!r})',
    )
    fake.write_text(shim)
    status = run_cli(["status"], env=env)
    assert status.returncode == 0 and json.loads(status.stdout)["ok"] is True
    assert "example-secret" not in status.stdout and "other-secret" not in status.stdout

    commands = [
        ["start", f"--unexpected={no_scheme}"],
        ["start", "--image", secret],
        ["start", "--write", "--cwd", secret],
        ["runs", secret, "--json"],
        ["cancel", no_scheme],
        ["cleanup", no_scheme],
    ]
    for args in commands:
        result = run_cli(args, env=env, input_text="check")
        assert result.returncode != 0
        assert "example-secret" not in result.stderr + result.stdout
        assert "other-secret" not in result.stderr + result.stdout


def test_unhandled_traceback_redacts_proxy_credentials(monkeypatch, capsys):
    runner = load_runner()
    monkeypatch.setenv("HTTPS_PROXY", "user:trace-secret@host:80")

    def fail(args):
        raise RuntimeError(os.environ["HTTPS_PROXY"])

    monkeypatch.setattr(runner, "handle_status", fail)
    assert runner.main(["status"]) == 1
    stderr = capsys.readouterr().err
    assert "Traceback" in stderr and "***@host:80" in stderr
    assert "trace-secret" not in stderr


def test_idle_expiry_rechecks_bound_rollout_before_terminating(fake_runner_env):
    sessions = Path(fake_runner_env["HOME"]) / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / "rollout-thread-id.jsonl"
    rollout.write_bytes(b"old")
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response=f"""
time.sleep(0.16)
with Path({str(rollout)!r}).open("ab") as stream:
    stream.write(b"new")
time.sleep(0.23)
""")
    result = run_cli(["reply", "thread-id", "--idle-timeout", "0.34"], env=fake_runner_env, input_text="check")
    assert result.returncode == 0, result.stderr + result.stdout


def test_rollout_watchdog_uses_rate_limits_and_resets_the_growth_baseline(tmp_path, monkeypatch):
    runner = load_runner()
    sampled_at = 0
    monkeypatch.setattr(runner.time, "monotonic", lambda: sampled_at)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    sessions = tmp_path / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / "rollout-thread-id.jsonl"
    watchdog = runner.RolloutActivity(tmp_path)
    try:
        assert not watchdog.check("thread-id")
        rollout.write_bytes(b"old")
        sampled_at = 1.9
        assert not watchdog.check("thread-id")
        rollout.write_bytes(b"existing content")
        sampled_at = 2.0
        assert not watchdog.check("thread-id")
        with rollout.open("ab") as stream:
            stream.write(b"new content")
        sampled_at = 2.4
        assert not watchdog.check("thread-id")
        sampled_at = 2.5
        assert watchdog.check("thread-id")
        rollout.write_bytes(b"")
        sampled_at = 3.0
        assert not watchdog.check("thread-id")
        rollout.write_bytes(b"small new append after truncation")
        sampled_at = 3.5
        assert watchdog.check("thread-id")
    finally:
        watchdog.close()


def test_wall_limit_still_applies_during_continuous_byte_activity(fake_runner_env, tmp_path):
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response="""
for _ in range(50):
    os.write(1, b"x")
    time.sleep(0.07)
""")
    result = run_cli(["start", "--idle-timeout", "0.3", "--timeout", "0.7"],
                     env=fake_runner_env, input_text="check")
    assert result.returncode == 124
    meta = json.loads(next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text())
    assert meta["timeout_reason"] == "wall" and "total runtime" in result.stdout


def test_raw_events_preserve_invalid_utf8_and_final_line_without_newline(fake_runner_env, tmp_path):
    raw_line = b'{"type":"item.completed","item":{"type":"agent_message","text":"invalid \xff"}}'
    make_fake_codex(Path(fake_runner_env["CODEX_BIN"]), before_response=f"""
os.write(1, {raw_line!r})
sys.exit(0)
""")
    result = run_cli(["start"], env=fake_runner_env, input_text="check")
    assert result.returncode == 0
    run_dir = next((tmp_path / "cache" / "runs").iterdir())
    assert (run_dir / "events.jsonl").read_bytes() == raw_line
    assert (run_dir / "last_message.md").read_text() == "invalid \ufffd"
    assert json.loads((run_dir / "meta.json").read_text())["idle_timeout_seconds"] is None


def test_sandbox_ceiling_is_parsed_once_and_reports_effective_configuration(fake_runner_env, tmp_path, monkeypatch):
    runner = load_runner()
    repo = init_git_repo(tmp_path / "repo")
    for key, value in fake_runner_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CODEX_DELEGATE_MAX_SANDBOX", " workspace-write ")
    original_parse = runner.parse_max_sandbox_ceiling
    parsed = []

    def parse(env=None):
        value = original_parse(env)
        parsed.append(value)
        return value

    monkeypatch.setattr(runner, "parse_max_sandbox_ceiling", parse)
    prompt = tmp_path / "prompt"
    prompt.write_text("check")
    assert runner.main(["start", "--write", "--cwd", str(repo), "--prompt-file", str(prompt)]) == 0
    assert parsed == ["workspace-write"]
    status = run_cli(["status"], env={**fake_runner_env, "CODEX_DELEGATE_MAX_SANDBOX": " read-only "})
    assert json.loads(status.stdout)["max_sandbox_ceiling"] == {"value": "read-only", "valid": True}


def test_git_failure_diagnostic_redacts_credentials_before_returning(tmp_path, monkeypatch, capsys):
    runner = load_runner()
    repo = init_git_repo(tmp_path / "repo")
    fake = make_fake_codex(tmp_path / "bin" / "codex")
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(tmp_path / "cache"))
    original_git = runner.run_git

    def fail_worktree_add(args, *, cwd=None):
        if args[:2] == ["worktree", "add"]:
            return subprocess.CompletedProcess(args, 1, "", "unable to fetch https://user:git-secret@proxy.test")
        return original_git(args, cwd=cwd)

    monkeypatch.setattr(runner, "run_git", fail_worktree_add)
    prompt = tmp_path / "prompt"
    prompt.write_text("check")
    assert runner.main(["start", "--write", "--cwd", str(repo), "--prompt-file", str(prompt)]) == 2
    diagnostic = capsys.readouterr().err
    assert "https://***@proxy.test" in diagnostic and "git-secret" not in diagnostic


def test_last_message_never_exposes_raw_credentials_midrun_or_on_publish_enospc(tmp_path, monkeypatch):
    runner = load_runner()
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response="""
if out_file:
    Path(out_file).write_text("midrun https://u:raw-secret@proxy.test/x", encoding="utf-8")
time.sleep(0.35)
""",
    )
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    env = {
        "HOME": str(home),
        "PATH": str(fake.parent),
        "CODEX_BIN": str(fake),
        "CODEX_DELEGATE_CACHE_DIR": str(cache),
        "FAKE_CODEX_RESPONSE": "final https://u:raw-secret@proxy.test/y",
    }

    # 1. Mid-run: last_message.md must stay empty (never raw) while Codex writes staged -o file.
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--skip-git-repo-check"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin is not None
    proc.stdin.write("check")
    proc.stdin.close()
    proc.stdin = None
    seen_raw_written = False
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and proc.poll() is None:
        runs_dir = cache / "runs"
        if runs_dir.is_dir():
            for run_dir in runs_dir.iterdir():
                raw_file = run_dir / ".last_message.raw.md"
                last_file = run_dir / "last_message.md"
                if raw_file.is_file() and last_file.is_file():
                    if "raw-secret" in raw_file.read_text(encoding="utf-8"):
                        seen_raw_written = True
                        assert last_file.read_text(encoding="utf-8") == ""
        if seen_raw_written:
            break
        time.sleep(0.02)
    out, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err + out
    assert seen_raw_written
    run_dir = next((cache / "runs").iterdir())
    assert "raw-secret" not in (run_dir / "last_message.md").read_text(encoding="utf-8")
    assert "https://***@proxy.test/y" in (run_dir / "last_message.md").read_text(encoding="utf-8")
    assert not (run_dir / ".last_message.raw.md").exists()

    # 2. Publish failure (ENOSPC): last_message.md remains empty (no raw secret), header emits output=none.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(tmp_path / "cache_enospc"))
    monkeypatch.setenv("FAKE_CODEX_RESPONSE", "enospc https://u:raw-secret@proxy.test/z " + ("X" * 400))
    orig_write_atomic = runner.write_private_text_atomic

    def fail_last_message_publish(path, content):
        if Path(path).name == "last_message.md":
            raise OSError(errno.ENOSPC, "No space left on device")
        return orig_write_atomic(path, content)

    monkeypatch.setattr(runner, "write_private_text_atomic", fail_last_message_publish)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    stdout_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout_buf)
    rc = runner.main(["start", "--skip-git-repo-check", "--max-inline-bytes", "200", "--prompt-file", str(prompt)])
    assert rc == 1
    out_text = stdout_buf.getvalue()
    assert "raw-secret" not in out_text
    assert "| output=none]" in out_text
    assert "Full output saved to:" not in out_text
    assert "could NOT be saved" in out_text
    enospc_run = next((tmp_path / "cache_enospc" / "runs").iterdir())
    assert (enospc_run / "last_message.md").read_text(encoding="utf-8") == ""
    assert not (enospc_run / ".last_message.raw.md").exists()
    enospc_meta = json.loads((enospc_run / "meta.json").read_text(encoding="utf-8"))
    assert enospc_meta["status"] == "failed"
    assert enospc_meta["partial_output"] is True
    assert any("Failed to publish last_message.md" in e for e in enospc_meta["errors"])


def test_generic_redactor_masks_single_quoted_passwords_without_eating_adjacent_emails():
    runner = load_runner()
    redactor = runner.ProxyRedactor(("https://u:legacy-secret@proxy.local:8080",))
    sample = (
        "bare=http://u:pa'ss@proxy.local:8080 "
        "comma=http://u:p',x@proxy.local:8080 "
        "semi=https://u:p';x@proxy.local:8080 "
        "paren=http://u:p')x@proxy.local:8080 "
        "quoted='https://u:p'w@proxy.local:8443' "
        "quoted_comma='http://u:p','x@proxy.local:8080' "
        "adj=http://example.com,http://u:adj-secret@proxy.local:8080 "
        "pair='http://example.com','alice@example.com' "
        "ssh=git@github.com:org/repo.git"
    )
    redacted = redactor(sample)
    for leaked in ("pa'ss", "p',x", "p';x", "p')x", "p'w", "adj-secret"):
        assert leaked not in redacted
    assert "bare=http://***@proxy.local:8080" in redacted
    assert "comma=http://***@proxy.local:8080" in redacted
    assert "semi=https://***@proxy.local:8080" in redacted
    assert "paren=http://***@proxy.local:8080" in redacted
    assert "quoted='https://***@proxy.local:8443'" in redacted
    assert "quoted_comma='http://***@proxy.local:8080'" in redacted
    assert "adj=http://example.com,http://***@proxy.local:8080" in redacted
    assert "pair='http://example.com','alice@example.com'" in redacted
    assert "ssh=git@github.com:org/repo.git" in redacted
    # Legacy 160-char preview truncated before '@' must also be redacted via known proxy tail prefix.
    legacy_preview = ("A" * 140) + " https://u:legacy-sec"
    redacted_legacy = redactor(legacy_preview)
    assert "legacy-sec" not in redacted_legacy
    assert redacted_legacy.endswith(" https://***")

    # Streaming stderr redactor split across quote/comma + EOF-truncated known proxy password.
    stream = runner.StderrProxyRedactor(redactor)
    chunks = [
        "err http://u:p'",
        ",x@proxy.local:8080 and http://example.com,http://u:adj-secret@proxy.local:8080 ",
        "and 'http://example.com','alice@example.com' tail=https://u:legacy-sec",
    ]
    out = "".join(stream.feed(c) for c in chunks) + stream.feed("", final=True)
    assert "p',x" not in out and "adj-secret" not in out and "legacy-sec" not in out
    assert "err http://***@proxy.local:8080" in out
    assert "http://example.com,http://***@proxy.local:8080" in out
    assert "'http://example.com','alice@example.com'" in out
    assert out.endswith("tail=https://***")


def test_slow_rollout_scan_cannot_turn_wall_timeout_into_success(tmp_path, monkeypatch):
    runner = load_runner()
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response="""
print(json.dumps({"type": "thread.started", "thread_id": "slow-scan-tid"}), flush=True)
time.sleep(0.32)
""",
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(runner, "find_thread_rollout", lambda home, tid: (time.sleep(0.40), None)[1])

    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    rc = runner.main([
        "start", "--skip-git-repo-check", "--timeout", "0.18", "--idle-timeout", "1.0", "--prompt-file", str(prompt)
    ])
    assert rc == 124
    meta = json.loads(next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "timed_out"
    assert meta["timeout_reason"] == "wall"


def test_short_idle_timeout_discovers_rollout_created_after_thread_started(fake_runner_env):
    sessions = Path(fake_runner_env["HOME"]) / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / "rollout-2026-12-02-late-tid.jsonl"
    make_fake_codex(
        Path(fake_runner_env["CODEX_BIN"]),
        before_response=f"""
print(json.dumps({{"type": "thread.started", "thread_id": "late-tid"}}), flush=True)
time.sleep(0.22)
rollout = Path({str(rollout)!r})
rollout.write_bytes(b"first-bytes")
for _ in range(4):
    time.sleep(0.25)
    with rollout.open("ab") as stream:
        stream.write(b"more-bytes")
""",
    )
    res = run_cli(["start", "--idle-timeout", "0.6"], env=fake_runner_env, input_text="check")
    assert res.returncode == 0, res.stderr + res.stdout


def test_finalize_preserves_already_cancelled_terminal_exit_code(tmp_path, monkeypatch):
    runner = load_runner()
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response="time.sleep(0.25)\n",
    )
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    orig_update = runner.update_run_meta_atomic
    injected = {"done": False}

    def inject_external_cancel(run_dir, meta_path, mutator):
        # Simulate handle_cancel finishing terminal write (cancelled / 143) before runner's finalize().
        if mutator.__name__ == "finalize" and not injected["done"]:
            injected["done"] = True
            orig_update(
                run_dir,
                meta_path,
                lambda latest: {
                    "status": "cancelled",
                    "exit_code": 143,
                    "finished_at": "2026-12-02T00:00:00Z",
                    "errors": ["Cancelled via codex_run.py cancel."],
                },
            )
            os.kill(os.getpid(), signal.SIGINT)
        return orig_update(run_dir, meta_path, mutator)

    monkeypatch.setattr(runner, "update_run_meta_atomic", inject_external_cancel)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    rc = runner.main(["start", "--skip-git-repo-check", "--prompt-file", str(prompt)])
    assert rc == 143
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "cancelled"
    assert meta["exit_code"] == 143
    assert meta["finished_at"] == "2026-12-02T00:00:00Z"
    assert meta["timed_out"] is False
    assert meta["timeout_reason"] is None


def test_sigterm_during_blocked_final_stdout_releases_worktree_lock(tmp_path):
    repo = init_git_repo(tmp_path / "repo")
    fake = make_fake_codex(tmp_path / "bin" / "codex")
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    big_file = tmp_path / "big_reply.txt"
    big_file.write_text("A" * (512 * 1024), encoding="utf-8")
    env = {
        "HOME": str(home),
        "PATH": str(fake.parent) + os.pathsep + os.environ.get("PATH", ""),
        "CODEX_BIN": str(fake),
        "CODEX_DELEGATE_CACHE_DIR": str(cache),
        "FAKE_CODEX_RESPONSE_FILE": str(big_file),
    }
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT_PATH), "start", "--write", "--cwd", str(repo), "--max-inline-bytes", "1048576"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None
    proc.stdin.write(b"check")
    proc.stdin.close()

    # Wait until terminal meta.json is written while we intentionally do NOT read stdout (full pipe blocks write).
    run_id = None
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        runs_dir = cache / "runs"
        if runs_dir.is_dir():
            for d in runs_dir.iterdir():
                mf = d / "meta.json"
                if mf.is_file():
                    md = json.loads(mf.read_text(encoding="utf-8"))
                    if md.get("status") == "succeeded":
                        run_id = md["run_id"]
                        break
        if run_id is not None:
            break
        time.sleep(0.05)
    assert run_id is not None

    # Process must genuinely be blocked on stdout write after terminal meta.json was persisted.
    time.sleep(0.15)
    assert proc.poll() is None, "Expected runner to still be blocked on unread stdout pipe"
    proc.terminate()
    proc.wait(timeout=3.0)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()

    clean = run_cli(["cleanup", run_id], env={k: v for k, v in env.items() if k != "FAKE_CODEX_RESPONSE_FILE"})
    assert clean.returncode == 0, clean.stderr + clean.stdout
    data = json.loads(clean.stdout)
    assert run_id in data["cleaned"]


def test_meta_structured_model_field_is_redacted(fake_runner_env, tmp_path):
    res = run_cli(
        ["start", "--skip-git-repo-check", "--model", "https://u:model-secret@proxy.test/v1"],
        env=fake_runner_env,
        input_text="check",
    )
    assert res.returncode == 0, res.stderr + res.stdout
    meta_raw = next((tmp_path / "cache" / "runs").glob("*/meta.json")).read_text(encoding="utf-8")
    assert "model-secret" not in meta_raw
    meta = json.loads(meta_raw)
    assert meta["model"] == "https://***@proxy.test/v1"


def test_explicit_codex_bin_pointing_to_local_wrapper_resolves_underlying_binary(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    sys_bin = tmp_path / "sys_bin"
    real_codex = make_version_shim(sys_bin / "codex", "codex-cli 0.172.0-real")
    local_wrapper = write_executable(
        home / ".local" / "bin" / "codex",
        f'#!/bin/sh\n# proxy wrapper\nexec "{real_codex}" "$@"\n',
    )
    env = {
        "HOME": str(home),
        "PATH": str(sys_bin),
        "CODEX_BIN": str(local_wrapper),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
    }
    res = run_cli(["status"], env=env)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["resolution_source"] == "CODEX_BIN"
    assert data["resolved_binary"] == str(real_codex)
    assert data["proxy_launcher"]["using_local_wrapper"] is True


def test_config_defaults_reads_quoted_top_level_service_tier(tmp_path, monkeypatch):
    runner = load_runner()
    monkeypatch.delenv("CODEX_HOME", raising=False)
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        'developer_instructions = """\n'
        'service_tier = "priority"\n'
        '"""\n'
        '"\\u0073ervice_tier" = """flex"""\n'
        "'model' = '''gpt-6.2-sol'''\n",
        encoding="utf-8",
    )
    parsed = runner.read_codex_config_defaults(tmp_path)
    assert parsed["service_tier"] == "flex"
    assert parsed["model"] == "gpt-6.2-sol"


def test_rollout_rediscovery_after_vanishing_does_not_count_static_file_as_activity(tmp_path, monkeypatch):
    runner = load_runner()
    now_t = 0.0
    monkeypatch.setattr(runner.time, "monotonic", lambda: now_t)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    sessions = tmp_path / ".codex" / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / "rollout-tid.jsonl"
    rollout.write_bytes(b"initial")
    watchdog = runner.RolloutActivity(tmp_path, allow_initial_discovery_activity=True)
    try:
        # First discovery of newly created non-empty rollout counts as initial activity.
        assert watchdog.check("tid") is True
        # File vanishes -> baseline cleared, returns False.
        rollout.unlink()
        now_t = 1.0
        assert watchdog.check("tid") is False
        # Static file reappears -> ever_bound is True, must NOT count as fresh activity.
        rollout.write_bytes(b"initial")
        now_t = 4.0
        assert watchdog.check("tid") is False
    finally:
        watchdog.close()


def test_popen_failure_concurrent_with_cancel_preserves_cancelled_status_and_exit_code(tmp_path, monkeypatch):
    runner = load_runner()
    fake = make_fake_codex(tmp_path / "bin" / "codex")
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    def fail_popen_with_concurrent_cancel(*args, **kwargs):
        run_dir = next((cache / "runs").iterdir())
        (run_dir / "cancel.requested").write_text("cancel", encoding="utf-8")
        raise OSError(errno.ENOENT, "No such file or directory")

    monkeypatch.setattr(runner.subprocess, "Popen", fail_popen_with_concurrent_cancel)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    rc = runner.main(["start", "--skip-git-repo-check", "--prompt-file", str(prompt)])
    assert rc == 143
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "cancelled"
    assert meta["exit_code"] == 143


def test_cancel_during_reply_prebind_never_spawns_codex(tmp_path, monkeypatch):
    runner = load_runner()
    marker = tmp_path / "spawned.txt"
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response=f"Path({str(marker)!r}).write_text('RAN', encoding='utf-8')\n",
    )
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    def slow_prebind_with_cancel(self, tid):
        run_dir = next((cache / "runs").iterdir())
        (run_dir / "cancel.requested").write_text("cancel", encoding="utf-8")
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(runner.RolloutActivity, "prebind", slow_prebind_with_cancel)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    rc = runner.main(["reply", "tid-1", "--idle-timeout", "5", "--skip-git-repo-check", "--prompt-file", str(prompt)])
    assert rc == 143
    assert not marker.exists()
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "cancelled"
    assert meta["pid"] is None


def test_idle_expiry_not_reclassified_when_recheck_crosses_wall_or_child_exits(tmp_path, monkeypatch):
    runner = load_runner()
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response="""
print(json.dumps({"type": "thread.started", "thread_id": "idle-first-tid"}), flush=True)
time.sleep(0.30)
""",
    )
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    orig_check = runner.RolloutActivity.check

    def slow_immediate_recheck(self, tid, *, immediate=False, max_wait=None):
        if immediate:
            time.sleep(0.22)
            return False
        return orig_check(self, tid, immediate=immediate, max_wait=max_wait)

    monkeypatch.setattr(runner.RolloutActivity, "check", slow_immediate_recheck)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    rc = runner.main([
        "start", "--skip-git-repo-check", "--idle-timeout", "0.18", "--timeout", "0.32", "--prompt-file", str(prompt)
    ])
    assert rc == 124
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "timed_out"
    assert meta["timeout_reason"] == "idle"


def test_hung_post_exit_rollout_scan_unblocks_on_cancel_and_releases_worktree(tmp_path, monkeypatch):
    runner = load_runner()
    repo = init_git_repo(tmp_path / "repo")
    fake = make_fake_codex(tmp_path / "bin" / "codex")
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(fake.parent))
    monkeypatch.setenv("CODEX_BIN", str(fake))
    monkeypatch.setenv("CODEX_DELEGATE_CACHE_DIR", str(cache))

    def hung_rollout_read(home_arg, tid, *, rollout_path=None):
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5.0)
        return None

    monkeypatch.setattr(runner, "read_rollout_context_usage", hung_rollout_read)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check", encoding="utf-8")
    t0 = time.monotonic()
    rc = runner.main(["start", "--write", "--cwd", str(repo), "--prompt-file", str(prompt)])
    elapsed = time.monotonic() - t0
    assert rc == 143
    assert elapsed < 2.0
    meta = json.loads(next((cache / "runs").glob("*/meta.json")).read_text(encoding="utf-8"))
    assert meta["status"] == "cancelled"
    clean = run_cli(["cleanup", meta["run_id"]], env={
        "HOME": str(home), "PATH": str(fake.parent) + os.pathsep + os.environ.get("PATH", ""),
        "CODEX_BIN": str(fake), "CODEX_DELEGATE_CACHE_DIR": str(cache),
    })
    assert clean.returncode == 0
    assert meta["run_id"] in json.loads(clean.stdout)["cleaned"]


def test_explicit_codex_bin_direct_node_script_at_local_bin_not_treated_as_shell_wrapper(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    sys_bin = tmp_path / "sys_bin"
    other_codex = make_version_shim(sys_bin / "codex", "codex-cli 0.172.0-other")
    direct_cli = write_executable(
        home / ".local" / "bin" / "codex",
        "#!/usr/bin/env python3\nimport sys\nprint('codex-cli 0.172.0-direct')\n",
    )
    env = {
        "HOME": str(home),
        "PATH": str(sys_bin) + os.pathsep + os.environ.get("PATH", ""),
        "CODEX_BIN": str(direct_cli),
        "CODEX_DELEGATE_CACHE_DIR": str(tmp_path / "cache"),
    }
    res = run_cli(["status"], env=env)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["resolved_binary"] == str(direct_cli)
    assert data["proxy_launcher"]["using_local_wrapper"] is False


def test_nested_recursive_delegation_blocked_by_depth_guard(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    captured_depth = tmp_path / "depth.txt"
    fake = make_fake_codex(
        tmp_path / "bin" / "codex",
        before_response=f"Path({str(captured_depth)!r}).write_text(os.environ.get('CODEX_DELEGATE_DEPTH', ''), encoding='utf-8')",
    )
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("check depth", encoding="utf-8")
    base_env = {
        "HOME": str(home),
        "PATH": str(fake.parent) + os.pathsep + os.environ.get("PATH", ""),
        "CODEX_BIN": str(fake),
        "CODEX_DELEGATE_CACHE_DIR": str(cache),
    }

    # Normal depth=0 run succeeds and exports CODEX_DELEGATE_DEPTH=1 to child
    res_ok = run_cli(["start", "--skip-git-repo-check", "--prompt-file", str(prompt)], env=base_env)
    assert res_ok.returncode == 0, res_ok.stderr
    assert captured_depth.read_text(encoding="utf-8") == "1"

    # Nested recursive call (CODEX_DELEGATE_DEPTH=1) is blocked before spawning child
    nested_env = {**base_env, "CODEX_DELEGATE_DEPTH": "1"}
    res_blocked = run_cli(["start", "--skip-git-repo-check", "--prompt-file", str(prompt)], env=nested_env)
    assert res_blocked.returncode == 2
    assert "CODEX_DELEGATE_DEPTH" in res_blocked.stderr


def test_status_parses_multiline_toml_arrays_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """config.toml with multiline arrays, dates, and [[tables]] must parse cleanly on tomllib and fallback."""
    home = tmp_path / "home"
    sys_bin = tmp_path / "sys_bin"
    sys_bin.mkdir(parents=True)
    make_fake_codex(sys_bin / "codex")

    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    raw_toml = (
        "# Multiline array before scalar defaults\n"
        "notify = [\n"
        '  "terminal-notifier",\n'
        '  "-title",\n'
        '  "Codex"\n'
        "]\n"
        "last_checked = 2026-12-01\n"
        "non_finite = nan\n"
        'model = "gpt-6-astra"\n'
        'model_reasoning_effort = "xhigh"\n'
        'service_tier = "default"\n'
        "\n"
        '[projects."/other"]\n'
        'model = "gpt-4.1-mini"\n'
        "\n"
        "[[mcp_servers]]\n"
        'name = "should-not-leak-into-top-level"\n'
    )
    codex_cfg.write_text(raw_toml, encoding="utf-8")

    env = {"HOME": str(home), "PATH": str(sys_bin)}
    res = run_cli(["status"], env=env)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)

    cfg = data["config"]
    assert cfg["model"] == "gpt-6-astra"
    assert cfg["model_reasoning_effort"] == "xhigh"
    assert cfg["reasoning_effort"] == "xhigh"
    assert cfg["service_tier"] == "default"
    assert cfg["top_level"]["service_tier"] == "default"
    assert "mcp_servers" not in cfg["top_level"]
    assert "projects" not in cfg["top_level"]
    if sys.version_info >= (3, 11):
        assert cfg["top_level"]["notify"] == ["terminal-notifier", "-title", "Codex"]
        assert cfg["top_level"]["last_checked"] == "2026-12-01"
        assert cfg["top_level"]["non_finite"] == "nan"

    # Also verify Python < 3.11 fallback scanner handles multiline arrays (including nested `[`),
    # multiline strings, and quoted keys without leaking table sections.
    mod = load_runner()
    fallback_toml = (
        'developer_instructions = """\n'
        'service_tier = "priority"\n'
        '"""\n'
        "notify = [\n"
        '  ["nested", "entry"],\n'
        '  "ok"\n'
        "]\n"
        '"\\u0073ervice_tier" = """flex"""\n'
        "'model' = '''gpt-6-astra'''\n"
        'model_reasoning_effort = "high"\n'
        "\n"
        "[nested]\n"
        'model = "should-not-override"\n'
    )
    fb = mod._parse_toml_top_level_fallback(fallback_toml)
    assert "notify" not in fb
    assert fb["service_tier"] == "flex"
    assert fb["model"] == "gpt-6-astra"
    assert fb["model_reasoning_effort"] == "high"

    # Exercise read_codex_config_defaults with tomllib disabled (Python 3.9/3.10 path).
    monkeypatch.setattr(mod, "tomllib", None)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    fb_home = tmp_path / "fb_home"
    fb_cfg = fb_home / ".codex" / "config.toml"
    fb_cfg.parent.mkdir(parents=True)
    fb_cfg.write_text(fallback_toml, encoding="utf-8")
    parsed_fb = mod.read_codex_config_defaults(fb_home)
    assert parsed_fb["service_tier"] == "flex"
    assert parsed_fb["model"] == "gpt-6-astra"
    assert parsed_fb["model_reasoning_effort"] == "high"


def test_max_inline_bytes_env_override_and_validation(tmp_path: Path) -> None:
    """CODEX_DELEGATE_MAX_INLINE_BYTES configures default cap; CLI flag takes precedence."""
    home = tmp_path / "home"
    sys_bin = tmp_path / "sys_bin"
    sys_bin.mkdir(parents=True)
    make_fake_codex(sys_bin / "codex")

    reply_body = "ENV_CAP_START\n" + ("a" * 1600) + "\nENV_CAP_END"
    reply_file = tmp_path / "reply.md"
    reply_file.write_text(reply_body, encoding="utf-8")

    cache_dir = tmp_path / "cache"
    base_env = {
        "HOME": str(home),
        "PATH": str(sys_bin),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "FAKE_CODEX_RESPONSE_FILE": str(reply_file),
    }

    # 1. Env var triggers truncation when smaller than response.
    res_env_cap = run_cli(
        ["start"],
        env={**base_env, "CODEX_DELEGATE_MAX_INLINE_BYTES": "600"},
        input_text="Check env cap truncation",
    )
    assert res_env_cap.returncode == 0, res_env_cap.stderr
    assert "[TRUNCATED:" in res_env_cap.stdout
    assert "inline limit 600 bytes" in res_env_cap.stdout

    # 2. Explicit CLI --max-inline-bytes overrides env var.
    res_cli_override = run_cli(
        ["start", "--max-inline-bytes", "4000"],
        env={**base_env, "CODEX_DELEGATE_MAX_INLINE_BYTES": "600"},
        input_text="Check CLI override over env cap",
    )
    assert res_cli_override.returncode == 0, res_cli_override.stderr
    assert "[TRUNCATED:" not in res_cli_override.stdout
    assert reply_body in res_cli_override.stdout

    # 3. Invalid CLI --max-inline-bytes still fails fast even when env var is valid.
    res_bad_cli = run_cli(
        ["start", "--max-inline-bytes", "0"],
        env={**base_env, "CODEX_DELEGATE_MAX_INLINE_BYTES": "600"},
        input_text="Invalid CLI cap",
    )
    assert res_bad_cli.returncode == 2
    assert "--max-inline-bytes" in res_bad_cli.stderr

    # 4. Invalid env var fails fast with exit code 2.
    for bad_val in ("not-a-number", "0", "-10"):
        res_bad_env = run_cli(
            ["start"],
            env={**base_env, "CODEX_DELEGATE_MAX_INLINE_BYTES": bad_val},
            input_text=f"Invalid env cap {bad_val}",
        )
        assert res_bad_env.returncode == 2
        assert "CODEX_DELEGATE_MAX_INLINE_BYTES" in res_bad_env.stderr

