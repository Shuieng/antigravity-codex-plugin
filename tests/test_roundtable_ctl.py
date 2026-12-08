from __future__ import annotations

import ast
import fcntl
import http.server
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "skills" / "codex-roundtable" / "scripts" / "roundtable_ctl.py"
SKILL_MD_PATH = REPO_ROOT / "skills" / "codex-roundtable" / "SKILL.md"


def run_ctl(
    *args: str,
    env_overrides: dict[str, str | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    # Strip ambient host Antigravity vars by default so tests are hermetic.
    for key in (
        "ANTIGRAVITY_CONVERSATION_ID",
        "ANTIGRAVITY_LS_ADDRESS",
        "ANTIGRAVITY_CSRF_TOKEN",
        "ANTIGRAVITY_PROJECT_ID",
        "CODEX_DELEGATE_CACHE_DIR",
    ):
        env.pop(key, None)
    if env_overrides:
        for k, v in env_overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_init_and_show_persist_and_recover_three_bucket_roundtable_ledger(
    tmp_path: Path,
) -> None:
    assert SCRIPT_PATH.is_file(), "roundtable_ctl.py must exist"
    assert os.access(SCRIPT_PATH, os.X_OK), "roundtable_ctl.py must be executable (chmod +x)"
    first_line = SCRIPT_PATH.read_text(encoding="utf-8").splitlines()[0]
    assert first_line == "#!/usr/bin/env python3"

    cache_dir = tmp_path / "cache"
    res_init = run_ctl(
        "init",
        "--roundtable-id",
        "auth-race",
        "--topic",
        "Refresh token rotation race condition",
        "--parent-conversation-id",
        "parent-conv-001",
        "--codex-thread-id",
        "thread-initial-42",
        env_overrides={
            "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
            "ANTIGRAVITY_CONVERSATION_ID": "child-conv-002",
        },
    )
    assert res_init.returncode == 0, res_init.stderr
    assert "auth-race" in res_init.stdout

    rt_dir = cache_dir / "roundtables" / "auth-race"
    ledger_json_path = rt_dir / "ledger.json"
    ledger_md_path = rt_dir / "ledger.md"
    assert ledger_json_path.is_file()
    assert ledger_md_path.is_file()

    ledger = json.loads(ledger_json_path.read_text(encoding="utf-8"))
    assert ledger["roundtable_id"] == "auth-race"
    assert ledger["topic"] == "Refresh token rotation race condition"
    assert ledger["parent_conversation_id"] == "parent-conv-001"
    assert ledger["conversation_id"] == "child-conv-002"
    assert ledger["codex_thread_id"] == "thread-initial-42"
    assert ledger["cumulative_input_tokens"] == 0
    assert ledger["verified_facts"] == []
    assert ledger["falsifiable_claims"] == []
    assert ledger["normative_tradeoffs"] == []
    assert ledger["locked_decisions"] == []

    md_text = ledger_md_path.read_text(encoding="utf-8")
    assert "Refresh token rotation race condition" in md_text
    assert "Verified Facts" in md_text
    assert "Falsifiable Technical Claims" in md_text
    assert "Normative Trade-offs" in md_text
    assert "Locked Decisions" in md_text

    # Duplicate init without --force must refuse to clobber state after compaction.
    dup_init = run_ctl(
        "init",
        "--roundtable-id",
        "auth-race",
        "--topic",
        "Accidental overwrite",
        "--cache-dir",
        str(cache_dir),
    )
    assert dup_init.returncode != 0

    # Simulate post-/compact recovery via `show` in one call.
    res_show = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        "--roundtable-id",
        "auth-race",
    )
    assert res_show.returncode == 0, res_show.stderr
    assert "auth-race" in res_show.stdout
    assert "Refresh token rotation race condition" in res_show.stdout
    assert "parent-conv-001" in res_show.stdout
    assert "child-conv-002" in res_show.stdout
    assert "thread-initial-42" in res_show.stdout
    assert "Verified Facts" in res_show.stdout
    assert "Falsifiable Technical Claims" in res_show.stdout
    assert "Normative Trade-offs" in res_show.stdout
    assert "Locked Decisions" in res_show.stdout


def test_concurrent_init_waits_for_ledger_lock_and_preserves_updates(tmp_path: Path) -> None:
    rt_dir = tmp_path / "roundtables" / "shared"
    rt_dir.mkdir(parents=True)
    args = ["--cache-dir", str(tmp_path), "init", "--roundtable-id", "shared"]
    children = []
    with (rt_dir / ".ledger.lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            for topic in ("First initializer", "Second initializer"):
                children.append(subprocess.Popen(
                    [sys.executable, str(SCRIPT_PATH), *args, "--topic", topic],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                ))
            for child in children:
                with pytest.raises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.4)
            assert not (rt_dir / "ledger.json").exists()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            results = [child.communicate(timeout=5) for child in children]

    assert sorted(child.returncode for child in children) == [0, 1], results
    assert any("already exists" in stderr for _, stderr in results)
    update = run_ctl("--cache-dir", str(tmp_path), "update", "shared", "--add-fact", "Retained fact")
    assert update.returncode == 0, update.stderr
    duplicate = run_ctl(*args)
    assert duplicate.returncode == 1, duplicate.stderr
    shown = run_ctl("--cache-dir", str(tmp_path), "show", "shared", "--json")
    assert shown.returncode == 0, shown.stderr
    assert "Retained fact" in json.loads(shown.stdout)["verified_facts"]


def test_update_mutates_buckets_tracks_tokens_and_flags_rotation(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    env = {
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "ANTIGRAVITY_CONVERSATION_ID": "conv-active-77",
    }

    init_res = run_ctl(
        "init",
        "--roundtable-id",
        "cache-policy",
        "--topic",
        "Run cache eviction policy",
        env_overrides=env,
    )
    assert init_res.returncode == 0, init_res.stderr

    up1 = run_ctl(
        "update",
        "--roundtable-id",
        "cache-policy",
        "--codex-thread-id",
        "thread-r1",
        "--increment-round",
        "--add-input-tokens",
        "420000",
        "--add-fact",
        "os.replace is atomic on POSIX filesystems (src/store.py:44)",
        "--add-claim",
        "Hypothesis A: directory scan exceeds 50ms above 10k entries",
        "--add-tradeoff",
        "Age-based TTL vs count-based LRU cap",
        "--add-decision",
        "[Grounded: src/store.py:44] Keep cache outside git worktree",
        env_overrides=env,
    )
    assert up1.returncode == 0, up1.stderr
    assert "ROTATE_RECOMMENDED" not in up1.stdout

    ledger_path = cache_dir / "roundtables" / "cache-policy" / "ledger.json"
    ledger1 = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger1["codex_thread_id"] == "thread-r1"
    assert ledger1["round_count"] == 1
    assert ledger1["cumulative_input_tokens"] == 420000
    assert ledger1["rotate_recommended"] is False
    assert ledger1["verified_facts"] == [
        "os.replace is atomic on POSIX filesystems (src/store.py:44)"
    ]
    assert ledger1["falsifiable_claims"] == [
        "Hypothesis A: directory scan exceeds 50ms above 10k entries"
    ]
    assert ledger1["normative_tradeoffs"] == [
        "Age-based TTL vs count-based LRU cap"
    ]
    assert ledger1["locked_decisions"] == [
        "[Grounded: src/store.py:44] Keep cache outside git worktree"
    ]

    # Crossing the 1,000,000 input-token threshold triggers ROTATE_RECOMMENDED,
    # and --set-claims replaces falsifiable_claims cleanly.
    up2 = run_ctl(
        "update",
        "--roundtable-id",
        "cache-policy",
        "--increment-round",
        "--add-input-tokens",
        "610000",
        "--set-claims",
        "Measured 10k scandir at 3.8ms on ext4; Hypothesis A refuted",
        env_overrides=env,
    )
    assert up2.returncode == 0, up2.stderr
    assert "ROTATE_RECOMMENDED" in up2.stdout

    ledger2 = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert ledger2["round_count"] == 2
    assert ledger2["cumulative_input_tokens"] == 1030000
    assert ledger2["rotate_recommended"] is True
    assert ledger2["falsifiable_claims"] == [
        "Measured 10k scandir at 3.8ms on ext4; Hypothesis A refuted"
    ]

    # Post-compaction `show` without explicit --roundtable-id resolves via ANTIGRAVITY_CONVERSATION_ID
    show_res = run_ctl("show", env_overrides=env)
    assert show_res.returncode == 0, show_res.stderr
    assert "os.replace is atomic on POSIX filesystems" in show_res.stdout
    assert "Measured 10k scandir at 3.8ms on ext4" in show_res.stdout
    assert "[Grounded: src/store.py:44] Keep cache outside git worktree" in show_res.stdout

    # Major topic switch below token threshold also triggers ROTATE_RECOMMENDED
    init_sub = run_ctl(
        "init",
        "--roundtable-id",
        "low-tok-shift",
        "--topic",
        "Subcommand CLI flags",
        "--cache-dir",
        str(cache_dir),
    )
    assert init_sub.returncode == 0
    up_topic = run_ctl(
        "update",
        "--roundtable-id",
        "low-tok-shift",
        "--input-tokens",
        "25000",
        "--new-topic",
        "Worktree cleanup semantics",
        "--cache-dir",
        str(cache_dir),
    )
    assert up_topic.returncode == 0, up_topic.stderr
    assert "ROTATE_RECOMMENDED" in up_topic.stdout


@pytest.mark.parametrize("threshold_args", [(), ("--token-threshold", "1000000")])
def test_rotate_check_context_utilization_survives_token_threshold_override(
    tmp_path: Path, threshold_args: tuple[str, ...],
) -> None:
    cache_args = ("--cache-dir", str(tmp_path))
    init = run_ctl(*cache_args, "init", "--roundtable-id", "context-rotation")
    assert init.returncode == 0, init.stderr
    update = run_ctl(
        *cache_args, "update", "context-rotation",
        "--input-tokens", "1", "--context-tokens", "80", "--context-window", "100",
    )
    assert update.returncode == 0, update.stderr

    check = run_ctl(*cache_args, "rotate-check", "context-rotation", "--json", *threshold_args)
    assert check.returncode == 0, check.stderr
    status = json.loads(check.stdout)
    assert status["status"] == "ROTATE_RECOMMENDED"
    assert status["cumulative_input_tokens"] == 1
    assert status["reasons"] == ["context_utilization 80/100 (80.0%) >= 70%"]


def test_rotate_check_emits_seed_summary_and_rotated_update_resets_thread_watermark(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    run_ctl(
        "init",
        "--roundtable-id",
        "lease-lock",
        "--topic",
        "Local process group teardown",
        "--codex-thread-id",
        "thread-old-1",
        "--cache-dir",
        str(cache_dir),
    )
    run_ctl(
        "update",
        "--roundtable-id",
        "lease-lock",
        "--input-tokens",
        "300000",
        "--add-fact",
        "os.killpg sends signals to entire process group (runner.py:88)",
        "--add-claim",
        "SIGTERM grace period of 2s avoids truncated JSONL flush",
        "--add-tradeoff",
        "Immediate SIGKILL vs bounded SIGTERM->SIGKILL escalation",
        "--add-decision",
        "[Grounded: runner.py:88] Spawn child with start_new_session=True",
        "--cache-dir",
        str(cache_dir),
    )

    # Below threshold and same topic: keep current thread
    rc_keep = run_ctl(
        "rotate-check",
        "--roundtable-id",
        "lease-lock",
        "--cache-dir",
        str(cache_dir),
    )
    assert rc_keep.returncode == 0, rc_keep.stderr
    assert "rotate_recommended: false" in rc_keep.stdout.lower()
    assert "status: KEEP_CURRENT_THREAD" in rc_keep.stdout

    # Switching major topic flags rotation and emits compact Three-Bucket seed summary
    rc_topic = run_ctl(
        "rotate-check",
        "--roundtable-id",
        "lease-lock",
        "--new-topic",
        "Worktree cleanup safety",
        "--cache-dir",
        str(cache_dir),
    )
    assert rc_topic.returncode == 0, rc_topic.stderr
    assert "status: ROTATE_RECOMMENDED" in rc_topic.stdout
    assert "--fresh" in rc_topic.stdout
    assert "Worktree cleanup safety" in rc_topic.stdout
    assert "os.killpg sends signals to entire process group" in rc_topic.stdout
    assert "SIGTERM grace period of 2s avoids truncated JSONL flush" in rc_topic.stdout
    assert "Immediate SIGKILL vs bounded SIGTERM->SIGKILL escalation" in rc_topic.stdout
    assert "[Grounded: runner.py:88] Spawn child with start_new_session=True" in rc_topic.stdout

    # Crossing 1,000,000 input tokens also makes rotate-check recommend --fresh rotation
    run_ctl(
        "update",
        "--roundtable-id",
        "lease-lock",
        "--add-input-tokens",
        "750000",
        "--cache-dir",
        str(cache_dir),
    )
    rc_tokens = run_ctl(
        "rotate-check",
        "--roundtable-id",
        "lease-lock",
        "--cache-dir",
        str(cache_dir),
    )
    assert rc_tokens.returncode == 0, rc_tokens.stderr
    assert "status: ROTATE_RECOMMENDED" in rc_tokens.stdout
    assert "1050000" in rc_tokens.stdout

    # Rotating to a fresh Codex Thread resets active thread token watermark while preserving history
    up_rotated = run_ctl(
        "update",
        "--roundtable-id",
        "lease-lock",
        "--codex-thread-id",
        "thread-fresh-2",
        "--rotated",
        "--add-input-tokens",
        "18000",
        "--cache-dir",
        str(cache_dir),
    )
    assert up_rotated.returncode == 0, up_rotated.stderr
    assert "ROTATE_RECOMMENDED" not in up_rotated.stdout

    ledger = json.loads(
        (cache_dir / "roundtables" / "lease-lock" / "ledger.json").read_text(encoding="utf-8")
    )
    assert ledger["codex_thread_id"] == "thread-fresh-2"
    assert ledger["previous_codex_thread_ids"] == ["thread-old-1"]
    assert ledger["cumulative_input_tokens"] == 18000
    assert ledger["lifetime_input_tokens"] == 1068000
    assert ledger["rotate_recommended"] is False

    rc_after = run_ctl(
        "rotate-check",
        "--roundtable-id",
        "lease-lock",
        "--cache-dir",
        str(cache_dir),
    )
    assert rc_after.returncode == 0, rc_after.stderr
    assert "status: KEEP_CURRENT_THREAD" in rc_after.stdout


class _CaptureCreateConversationServer:
    def __init__(
        self, status_code: int = 200, response_body: dict[str, Any] | None = None,
        *, truncate_response: bool = False,
    ) -> None:
        self.status_code = status_code
        self.response_body = (
            response_body
            if response_body is not None
            else {"conversation": {"id": "spawned-conv-888"}}
        )
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8")
                outer.requests.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "raw_body": raw_body,
                    }
                )
                payload = json.dumps(outer.response_body).encode("utf-8")
                self.send_response(outer.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload[:5] if truncate_response else payload)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )

    def __enter__(self) -> _CaptureCreateConversationServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


def test_spawn_creates_dedicated_conversation_via_rpc_and_records_parent_link(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    with _CaptureCreateConversationServer() as stub:
        res = run_ctl(
            "spawn",
            "--roundtable-id",
            "dedicated-arch",
            "--topic",
            "DDP gradient synchronization bottleneck",
            "--title",
            "Roundtable: DDP Sync",
            "--question",
            "Should we overlap all-reduce with backward pass or fuse buckets?",
            "--evidence",
            "src/trainer.py:120-165",
            "--scope",
            "Strict read-only: do not launch GPU jobs",
            env_overrides={
                "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
                "ANTIGRAVITY_LS_ADDRESS": stub.address,
                "ANTIGRAVITY_CSRF_TOKEN": "csrf-secret-xyz",
                "ANTIGRAVITY_PROJECT_ID": "proj-spectrum-99",
                "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-555",
                "HTTP_PROXY": "http://127.0.0.1:1",
            },
        )

    assert res.returncode == 0, res.stderr
    assert "[Roundtable: DDP Sync](conversation://spawned-conv-888)" in res.stdout

    assert len(stub.requests) == 1
    req = stub.requests[0]
    assert req["path"] == "/product.v1.ConversationService/CreateConversation"
    assert req["headers"]["content-type"] == "application/json"
    assert req["headers"]["connect-protocol-version"] == "1"
    assert req["headers"]["x-antigravity-csrf-token"] == "csrf-secret-xyz"

    body = json.loads(req["raw_body"])
    assert body["projectId"] == "proj-spectrum-99"
    assert body["model"] == "pro"
    assert body["title"] == "Roundtable: DDP Sync"
    assert isinstance(body["prompt"], list) and len(body["prompt"]) == 1
    prompt_text = body["prompt"][0]["text"]
    assert "dedicated-arch" in prompt_text
    assert "codex-roundtable" in prompt_text

    rt_dir = cache_dir / "roundtables" / "dedicated-arch"
    brief_path = rt_dir / "handoff_brief.md"
    assert brief_path.is_file()
    assert str(brief_path) in prompt_text

    brief_text = brief_path.read_text(encoding="utf-8")
    assert "DDP gradient synchronization bottleneck" in brief_text
    assert "Should we overlap all-reduce with backward pass or fuse buckets?" in brief_text
    assert "src/trainer.py:120-165" in brief_text
    assert "Strict read-only: do not launch GPU jobs" in brief_text
    assert "parent-conv-555" in brief_text

    ledger = json.loads((rt_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["parent_conversation_id"] == "parent-conv-555"
    assert ledger["conversation_id"] == "spawned-conv-888"
    assert ledger["handoff_brief_path"] == str(brief_path)


@pytest.mark.parametrize("status_code", [200, 503])
def test_spawn_falls_back_when_rpc_response_body_is_truncated(
    tmp_path: Path, status_code: int,
) -> None:
    with _CaptureCreateConversationServer(status_code, truncate_response=True) as server:
        result = run_ctl(
            "--cache-dir", str(tmp_path), "spawn", "--roundtable-id", "rpc-truncated",
            env_overrides={
                "ANTIGRAVITY_LS_ADDRESS": server.address,
                "ANTIGRAVITY_CSRF_TOKEN": "test-token",
            },
        )

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "spawn_mode: fallback" in result.stdout
    assert "fallback_reason:" in result.stdout
    assert "IncompleteRead" in result.stdout
    if status_code == 503:
        assert "HTTP 503" in result.stdout
    assert "READY-TO-COPY HANDOFF PROMPT" in result.stdout
    brief = tmp_path / "roundtables" / "rpc-truncated" / "handoff_brief.md"
    assert brief.is_file()
    assert str(brief) in result.stdout.split("READY-TO-COPY HANDOFF PROMPT", 1)[1]


def test_spawn_graceful_fallbacks_and_resolve_with_and_without_parent_link(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"

    # 1. Missing host RPC env vars -> exits 0 with ready-to-copy Handoff Prompt + brief path
    # Even if `init` ran first in the parent Conversation, `spawn` must not leave parent ID as child conversation_id.
    run_ctl(
        "init",
        "--roundtable-id",
        "fallback-missing-env",
        "--topic",
        "Fallback when env vars missing",
        env_overrides={
            "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
            "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-fallback-1",
        },
    )
    res_missing = subprocess.run(
        [
            str(SCRIPT_PATH),
            "spawn",
            "--roundtable-id",
            "fallback-missing-env",
            "--question",
            "How should fallback handoff behave?",
        ],
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
            "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-fallback-1",
        },
        check=False,
    )
    assert res_missing.returncode == 0, res_missing.stderr
    assert "spawn_mode: fallback" in res_missing.stdout
    brief_1 = cache_dir / "roundtables" / "fallback-missing-env" / "handoff_brief.md"
    assert brief_1.is_file()
    assert str(brief_1) in res_missing.stdout
    assert "READY-TO-COPY HANDOFF PROMPT" in res_missing.stdout
    fb_ledger = json.loads(
        (cache_dir / "roundtables" / "fallback-missing-env" / "ledger.json").read_text(encoding="utf-8")
    )
    assert fb_ledger["parent_conversation_id"] == "parent-conv-fallback-1"
    assert fb_ledger["conversation_id"] is None

    # 2. Unreachable / closed port -> exits 0 gracefully without traceback
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]

    res_refused = run_ctl(
        "spawn",
        "--roundtable-id",
        "fallback-refused",
        "--topic",
        "Fallback on connection refused",
        env_overrides={
            "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
            "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{closed_port}",
            "ANTIGRAVITY_CSRF_TOKEN": "tok-123",
            "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-refused",
        },
    )
    assert res_refused.returncode == 0, res_refused.stderr
    assert "spawn_mode: fallback" in res_refused.stdout
    assert "Traceback" not in res_refused.stderr

    # 3. HTTP 403 sandbox block without ANTIGRAVITY_PROJECT_ID -> omits projectId and falls back cleanly
    with _CaptureCreateConversationServer(
        status_code=403,
        response_body={"message": "Port not allowed for HTTP"},
    ) as stub_403:
        res_403 = run_ctl(
            "spawn",
            "--roundtable-id",
            "fallback-403",
            "--topic",
            "Sandbox blocked localhost RPC",
            env_overrides={
                "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
                "ANTIGRAVITY_LS_ADDRESS": stub_403.address,
                "ANTIGRAVITY_CSRF_TOKEN": "tok-403",
                "ANTIGRAVITY_CONVERSATION_ID": "parent-conv-403",
            },
        )
    assert res_403.returncode == 0, res_403.stderr
    assert "spawn_mode: fallback" in res_403.stdout
    assert "403" in res_403.stdout
    sent_payload = json.loads(stub_403.requests[0]["raw_body"])
    assert "projectId" not in sent_payload

    # 4. Resolve the dedicated roundtable (parent_conversation_id='parent-conv-403')
    run_ctl(
        "update",
        "--roundtable-id",
        "fallback-403",
        "--conversation-id",
        "manual-child-conv-403",
        "--codex-thread-id",
        "design-thread-99",
        "--add-decision",
        "[Grounded: scripts/roundtable_ctl.py:1] Use stdlib urllib with ProxyHandler({})",
        "--cache-dir",
        str(cache_dir),
    )
    res_resolve_parent = run_ctl(
        "resolve",
        "--roundtable-id",
        "fallback-403",
        "--decision",
        "Emit ready-to-copy handoff prompt on HTTP 403",
        "--rejected",
        "Hard crash on missing CSRF token — breaks non-RPC environments",
        "--scope",
        "skills/codex-roundtable/scripts/roundtable_ctl.py",
        "--verify",
        "python3 -m pytest tests/test_roundtable_ctl.py -v",
        "--cache-dir",
        str(cache_dir),
    )
    assert res_resolve_parent.returncode == 0, res_resolve_parent.stderr
    assert "[Return to Parent Conversation](conversation://parent-conv-403)" in res_resolve_parent.stdout

    res_brief_path = cache_dir / "roundtables" / "fallback-403" / "resolution_brief.md"
    assert res_brief_path.is_file()
    assert str(res_brief_path) in res_resolve_parent.stdout

    # Verify one-line pasteable execution command references resolution_brief.md
    exec_lines = [
        ln for ln in res_resolve_parent.stdout.splitlines() if ln.startswith("execution_command: ")
    ]
    assert len(exec_lines) == 1
    assert str(res_brief_path) in exec_lines[0]

    brief_md = res_brief_path.read_text(encoding="utf-8")
    assert "## Final Decisions" in brief_md
    assert "[Grounded: scripts/roundtable_ctl.py:1] Use stdlib urllib with ProxyHandler({})" in brief_md
    assert "Emit ready-to-copy handoff prompt on HTTP 403" in brief_md
    assert "## Rejected Alternatives & Evidence" in brief_md
    assert "Hard crash on missing CSRF token" in brief_md
    assert "## Affected Scope" in brief_md
    assert "skills/codex-roundtable/scripts/roundtable_ctl.py" in brief_md
    assert "## Verification Criteria" in brief_md
    assert "adversarial-review" in brief_md
    assert "--fresh" in brief_md

    resolved_ledger = json.loads(
        (cache_dir / "roundtables" / "fallback-403" / "ledger.json").read_text(encoding="utf-8")
    )
    assert resolved_ledger["status"] == "resolved"
    assert resolved_ledger["resolution_brief_path"] == str(res_brief_path)

    # 5. In-place roundtable (no parent_conversation_id) resolves cleanly without bogus conversation:// link
    run_ctl(
        "init",
        "--roundtable-id",
        "inplace-rt",
        "--topic",
        "In-place roundtable resolution",
        "--cache-dir",
        str(cache_dir),
    )
    res_inplace = run_ctl(
        "resolve",
        "--roundtable-id",
        "inplace-rt",
        "--decision",
        "Keep CLI zero-dependency",
        "--cache-dir",
        str(cache_dir),
    )
    assert res_inplace.returncode == 0, res_inplace.stderr
    assert "conversation://" not in res_inplace.stdout
    assert "execution_command: " in res_inplace.stdout

    # 6. Path traversal in --roundtable-id is rejected cleanly
    bad_id = run_ctl(
        "init",
        "--roundtable-id",
        "../escape",
        "--cache-dir",
        str(cache_dir),
    )
    assert bad_id.returncode != 0


_PY39_STDLIB_FALLBACK = frozenset(
    {
        "__future__",
        "argparse",
        "ast",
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
        "math",
        "os",
        "pathlib",
        "re",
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
        "typing",
        "urllib",
        "uuid",
        "xml",
    }
)


def _stdlib_module_names() -> frozenset[str]:
    if sys.version_info >= (3, 10) and hasattr(sys, "stdlib_module_names"):
        return frozenset(sys.stdlib_module_names)
    return _PY39_STDLIB_FALLBACK


@pytest.mark.parametrize("existing_state", [False, True], ids=["new", "existing"])
def test_roundtable_state_is_private_with_permissive_umask(
    tmp_path: Path, existing_state: bool,
) -> None:
    cache = tmp_path / "cache"
    rt_dir = cache / "roundtables" / "private"
    directories = (cache, rt_dir.parent, rt_dir)
    files = tuple(rt_dir / name for name in (
        ".ledger.lock", "ledger.json", "ledger.md", "handoff_brief.md", "resolution_brief.md",
    ))
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    export_dir.chmod(0o755)
    exported_brief = export_dir / "handoff.md"

    previous_umask = os.umask(0o022)
    try:
        if existing_state:
            rt_dir.mkdir(parents=True)
            cache.chmod(0o755)
            for path in files:
                path.write_text("old contents", encoding="utf-8")
        for args in (
            ("init", "--roundtable-id", "private", "--force"),
            ("spawn", "private", "--brief-out", str(exported_brief)),
            ("resolve", "private", "--decision", "Keep state private"),
        ):
            result = run_ctl("--cache-dir", str(cache), *args)
            assert result.returncode == 0, result.stderr
    finally:
        os.umask(previous_umask)

    if existing_state:
        assert stat.S_IMODE(cache.stat().st_mode) == 0o755
    else:
        assert stat.S_IMODE(cache.stat().st_mode) == 0o700

    for path in (rt_dir.parent, rt_dir):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
    for path in (*files, exported_brief):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    assert stat.S_IMODE(export_dir.stat().st_mode) == 0o755
    assert set(rt_dir.iterdir()) == set(files)


def test_spawn_does_not_bind_old_conversation_after_concurrent_init_force(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("roundtable_ctl_test_mod", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    ctl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ctl)
    cache = tmp_path / "cache"
    rt_id = "rt-reset-race"

    class RacingOpener:
        def open(self, req, timeout=10):
            # While CreateConversation RPC is in flight, reset the ledger with init --force!
            res = run_ctl(
                "--cache-dir",
                str(cache),
                "init",
                "--roundtable-id",
                rt_id,
                "--topic",
                "Brand New Topic",
                "--force",
            )
            assert res.returncode == 0, res.stderr

            class FakeResp:
                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def read(self):
                    return b'{"conversation":{"id":"conv-stale-old-topic"}}'

            return FakeResp()

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:43210")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "csrf-test")
    monkeypatch.setattr(ctl.urllib.request, "build_opener", lambda *_a, **_kw: RacingOpener())

    args = ctl.build_parser().parse_args(
        ["--cache-dir", str(cache), "spawn", "--roundtable-id", rt_id, "--topic", "Old Topic", "--json"]
    )
    rc = ctl.cmd_spawn(args, cache)
    assert rc == 0
    captured = capsys.readouterr()
    out = json.loads(captured.out)
    assert out["spawn_mode"] == "rpc"
    assert out["conversation_id"] == "conv-stale-old-topic"
    assert out["ledger_bound"] is False
    assert "reset" in captured.err.lower()

    latest = json.loads((cache / "roundtables" / rt_id / "ledger.json").read_text(encoding="utf-8"))
    assert latest["topic"] == "Brand New Topic"
    assert latest["conversation_id"] is None

    # Even if the stale Conversation runs its emitted handoff `show --conversation-id ... --expected-generation ...`,
    # the generation guard refuses to overwrite the reset ledger!
    brief_text = Path(out["handoff_brief"]).read_text(encoding="utf-8")
    m = re.search(r"--expected-generation\s+([A-Za-z0-9_-]+)", brief_text)
    assert m is not None, "handoff_brief must embed --expected-generation guard"
    stale_gen = m.group(1)
    stale_show = run_ctl(
        "--cache-dir",
        str(cache),
        "show",
        "--roundtable-id",
        rt_id,
        "--conversation-id",
        "conv-stale-old-topic",
        "--expected-generation",
        stale_gen,
    )
    assert stale_show.returncode == 1
    assert "newer generation" in stale_show.stderr
    after_stale = json.loads((cache / "roundtables" / rt_id / "ledger.json").read_text(encoding="utf-8"))
    assert after_stale["topic"] == "Brand New Topic"
    assert after_stale["conversation_id"] is None
    assert after_stale["conversation_id_aliases"] == []

    # Same generation guard blocks stale `resolve --expected-generation` from resolving the reset ledger!
    stale_resolve = run_ctl(
        "--cache-dir",
        str(cache),
        "resolve",
        "--roundtable-id",
        rt_id,
        "--expected-generation",
        stale_gen,
        "--decision",
        "Stale decision",
    )
    assert stale_resolve.returncode == 1
    assert "newer generation" in stale_resolve.stderr
    after_stale_res = json.loads((cache / "roundtables" / rt_id / "ledger.json").read_text(encoding="utf-8"))
    assert after_stale_res["status"] == "active"
    assert after_stale_res["locked_decisions"] == []


def test_default_cache_root_respects_xdg_and_home_and_uses_stdlib_only(
    tmp_path: Path,
) -> None:
    # Verify pure Python 3.9+ standard-library imports only
    tree = ast.parse(
        SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH), feature_version=(3, 9),
    )
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported_roots.add(node.module.split(".")[0])
    non_stdlib = imported_roots - _stdlib_module_names()
    assert not non_stdlib, f"Third-party imports forbidden in roundtable_ctl.py: {non_stdlib}"
    assert not (imported_roots - _PY39_STDLIB_FALLBACK), (
        f"Imports must also exist in Python 3.9 fallback set: {imported_roots - _PY39_STDLIB_FALLBACK}"
    )

    # Verify default ~/.cache/codex-delegate when XDG_CACHE_HOME and CODEX_DELEGATE_CACHE_DIR unset
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    res_home = run_ctl(
        "init",
        "--topic",
        "Auto ID under HOME cache",
        "--json",
        env_overrides={
            "HOME": str(fake_home),
            "XDG_CACHE_HOME": None,
        },
    )
    assert res_home.returncode == 0, res_home.stderr
    home_data = json.loads(res_home.stdout)
    auto_id = home_data["ledger"]["roundtable_id"]
    expected_home_ledger = (
        fake_home / ".cache" / "codex-delegate" / "roundtables" / auto_id / "ledger.json"
    )
    assert expected_home_ledger.is_file()

    # Verify XDG_CACHE_HOME/codex-delegate override
    xdg_root = tmp_path / "xdg"
    res_xdg = run_ctl(
        "init",
        "--roundtable-id",
        "xdg-check",
        "--topic",
        "XDG cache check",
        env_overrides={
            "HOME": str(fake_home),
            "XDG_CACHE_HOME": str(xdg_root),
        },
    )
    assert res_xdg.returncode == 0, res_xdg.stderr
    assert (xdg_root / "codex-delegate" / "roundtables" / "xdg-check" / "ledger.json").is_file()


def test_roundtable_skill_md_encodes_bilingual_triggers_and_locked_protocol() -> None:
    assert SKILL_MD_PATH.is_file(), "skills/codex-roundtable/SKILL.md must exist"
    raw = SKILL_MD_PATH.read_text(encoding="utf-8")

    # YAML frontmatter checks
    fm_match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, flags=re.DOTALL)
    assert fm_match is not None, "SKILL.md must start with valid YAML frontmatter"
    frontmatter, body = fm_match.group(1), fm_match.group(2)

    assert re.search(r"^name:\s*codex-roundtable\s*$", frontmatter, flags=re.MULTILINE)
    assert "disable-model-invocation: true" not in frontmatter
    assert "description:" in frontmatter

    # Bilingual (EN + ZH) trigger phrases in frontmatter description
    assert "roundtable" in frontmatter.lower()
    assert re.search(r"[\u4e00-\u9fff]", frontmatter), (
        "SKILL.md description must include Chinese trigger phrases alongside English"
    )

    # Relative executable links
    assert "./scripts/roundtable_ctl.py" in body
    assert "../codex-delegate/scripts/codex_run.py" in body

    # Canonical GLOSSARY terms
    for term in (
        "Conversation",
        "Codex Thread",
        "Neutral Brief",
        "Backstage Cross-Check",
        "Roundtable Ledger",
        "Resolution Brief",
    ):
        assert term in body, f"SKILL.md must use canonical glossary term {term!r}"

    # Protocol contracts
    assert "language" in body.lower(), "Must instruct matching user's active conversation language"
    assert "read-only" in body.lower(), "Must preserve read-only deliberation & permit read-only scripts"
    assert "[Grounded:" in body and "[Hypothesis:" in body, (
        "Must require [Grounded: ...] and [Hypothesis: ...] tags on joint recommendations"
    )
    assert "last_message.md" in body, "Must preserve raw Codex output file path pointer"
    assert "rotate-check" in body and ("1,000,000" in body or "1M" in body)
    assert "2" in body and "Backstage Cross-Check" in body
    assert "clarification" in body.lower() and "sign-off" in body.lower()
    assert "adversarial-review" in body and "--spec" in body and "--fresh" in body
    assert re.search(r"adversarial-review\s+--fresh\s+--spec\s+\S+\s+--base\b", body), (
        "SKILL.md must align `adversarial-review --fresh --spec <resolution_brief.md> --base <branch>`"
    )
    assert not re.search(r"--prompt(?!-file)\b", raw), "SKILL.md must not reference removed inline --prompt flag"
    assert "Connect-Protocol-Version" not in raw and "CreateConversation" not in raw, (
        "SKILL.md should delegate RPC wire details to roundtable_ctl.py spawn instead of restating headers"
    )
    assert len(frontmatter) <= 460, f"Frontmatter description should avoid synonym stuffing (got {len(frontmatter)} chars)"

    # Conciseness / anti-sprawl check
    non_empty_lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(non_empty_lines) <= 160, (
        f"SKILL.md should stay concise and scannable (got {len(non_empty_lines)} non-empty lines)"
    )


def test_show_conversation_id_update_autobind_rotated_new_topic_and_real_brief_cli_commands(
    tmp_path: Path,
) -> None:
    import shlex
    import stat

    cache_dir = tmp_path / "cache"
    expected_codex_run = (REPO_ROOT / "skills" / "codex-delegate" / "scripts" / "codex_run.py").resolve()

    # 1. Fallback spawn leaves conversation_id=None; `show --roundtable-id <id> --conversation-id <cid>` works
    sp1 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-show-bind",
        "--topic",
        "Initial Architecture Framing",
        "--question",
        "How should ledger recovery bind conversation IDs?",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "parent-conv-10"},
    )
    assert sp1.returncode == 0, sp1.stderr

    rt1_dir = cache_dir / "roundtables" / "rt-show-bind"
    handoff_md = (rt1_dir / "handoff_brief.md").read_text(encoding="utf-8")
    assert str(expected_codex_run) in handoff_md

    show_bind = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        "--roundtable-id",
        "rt-show-bind",
        "--conversation-id",
        "child-conv-10",
    )
    assert show_bind.returncode == 0, show_bind.stderr

    # Lookup via `show --conversation-id` without `--roundtable-id` also succeeds
    show_by_conv = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        "--conversation-id",
        "child-conv-10",
    )
    assert show_by_conv.returncode == 0, show_by_conv.stderr
    assert "rt-show-bind" in show_by_conv.stdout

    # 2. Fallback spawn followed by `update` auto-binds $ANTIGRAVITY_CONVERSATION_ID when conversation_id is None,
    # enabling post-/compact `show` without `--roundtable-id`
    sp2 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-auto-bind",
        "--topic",
        "Fallback Auto Bind",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "parent-conv-20"},
    )
    assert sp2.returncode == 0, sp2.stderr

    up_auto = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-auto-bind",
        "--codex-thread-id",
        "tid-r1",
        "--increment-round",
        "--add-input-tokens",
        "50000",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "child-conv-20"},
    )
    assert up_auto.returncode == 0, up_auto.stderr

    post_compact_show = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "child-conv-20"},
    )
    assert post_compact_show.returncode == 0, post_compact_show.stderr
    assert "rt-auto-bind" in post_compact_show.stdout

    # 3. `update --rotated --new-topic "<topic>"` updates topic and keeps pending_topic_shift cleared (no ROTATE_RECOMMENDED)
    up_flag_shift = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-auto-bind",
        "--new-topic",
        "Zero-copy IPC framing",
    )
    assert up_flag_shift.returncode == 0
    assert "ROTATE_RECOMMENDED" in up_flag_shift.stdout

    up_rotated_topic = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-auto-bind",
        "--codex-thread-id",
        "tid-fresh-r2",
        "--rotated",
        "--new-topic",
        "Zero-copy IPC framing",
        "--add-input-tokens",
        "12000",
    )
    assert up_rotated_topic.returncode == 0, up_rotated_topic.stderr
    assert "ROTATE_RECOMMENDED" not in up_rotated_topic.stdout
    ledger_rot = json.loads((cache_dir / "roundtables" / "rt-auto-bind" / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_rot["topic"] == "Zero-copy IPC framing"
    assert not ledger_rot["pending_topic_shift"]
    assert ledger_rot["rotate_recommended"] is False

    # 4. `resolve` renders exact sibling codex_run.py path and `--base <base-branch>` guidance,
    # and every CLI command printed in handoff_brief.md and resolution_brief.md runs cleanly!
    res_resolve = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "resolve",
        "--roundtable-id",
        "rt-show-bind",
        "--decision",
        "Bind conversation ID automatically on update",
    )
    assert res_resolve.returncode == 0, res_resolve.stderr
    assert str(expected_codex_run) in res_resolve.stdout
    assert "--base <base-branch>" in res_resolve.stdout

    res_brief_path = rt1_dir / "resolution_brief.md"
    res_md = res_brief_path.read_text(encoding="utf-8")
    assert str(expected_codex_run) in res_md
    assert "--base <base-branch>" in res_md

    # Set up a real temporary Git repo + fake Codex binary so extracted CLI commands run end-to-end
    repo_dir = tmp_path / "mini_repo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    (repo_dir / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)

    neutral_brief_file = tmp_path / "neutral_brief.md"
    neutral_brief_file.write_text("Evaluate neutral framing.\n", encoding="utf-8")

    fake_codex = tmp_path / "fake_codex"
    fake_codex.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "argv = sys.argv[1:]\n"
        "if '-o' in argv:\n"
        "    Path(argv[argv.index('-o') + 1]).write_text('Verdict: PASS\\n', encoding='utf-8')\n"
        "print(json.dumps({'type': 'thread.started', 'thread_id': '0195f3a0-1111-7222-8333-444455556666'}))\n"
        "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 5}}))\n",
        encoding="utf-8",
    )
    fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IXUSR)

    cmd_pattern = re.compile(r"`(python3\s+[^`]+)`")
    extracted_cmds = cmd_pattern.findall(handoff_md) + cmd_pattern.findall(res_md)
    assert len(extracted_cmds) >= 4, f"Expected runnable python3 commands in briefs, got {extracted_cmds}"

    exec_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "CODEX_BIN": str(fake_codex),
        "CODEX_DELEGATE_CACHE_DIR": str(cache_dir),
        "ANTIGRAVITY_CONVERSATION_ID": "child-conv-10",
    }
    for raw_cmd in extracted_cmds:
        concrete_cmd = (
            raw_cmd.replace("$ANTIGRAVITY_CONVERSATION_ID", "child-conv-10")
            .replace("<repo_root>", str(repo_dir))
            .replace("<neutral_brief.md>", str(neutral_brief_file))
            .replace("<base-branch>", "main")
        )
        argv_tokens = [sys.executable if idx == 0 else tok for idx, tok in enumerate(shlex.split(concrete_cmd))]
        proc_res = subprocess.run(
            argv_tokens,
            cwd=repo_dir,
            env=exec_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc_res.returncode == 0, f"Brief command failed: {raw_cmd!r}\nstderr: {proc_res.stderr}"


def test_btw_promotion_id_rebind_standalone_resolve_cleanup_reopen_and_context_rotation(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"

    # 1. init rejects non-positive --token-threshold
    bad_init = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "init",
        "--roundtable-id",
        "bad-thresh",
        "--token-threshold",
        "0",
    )
    assert bad_init.returncode != 0

    # 2. Simulate /btw side-session roundtable initialized under ephemeral ID `btw-conv-old`
    # with parent `main-parent-01`, then promoted to standalone `promoted-conv-new`.
    init_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "init",
        "--roundtable-id",
        "rt-btw",
        "--topic",
        "Section 3.1 architecture",
        "--conversation-id",
        "btw-conv-old",
        "--parent-conversation-id",
        "main-parent-01",
    )
    assert init_res.returncode == 0, init_res.stderr

    # 3. Context-occupancy rotation: 909,717 billed tokens with 154,786 / 828,400 real context (18.7%)
    # must NOT trigger premature ROTATE_RECOMMENDED even after Round 2 pushes billed > 1,000,000.
    up1 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--codex-thread-id",
        "tid-btw-1",
        "--increment-round",
        "--add-net-input-tokens",
        "143893",
        "--add-billed-input-tokens",
        "909717",
        "--context-tokens",
        "154786",
        "--context-window",
        "828400",
        "--add-tradeoff",
        "T1: 0 subsections vs 2 subsections",
        "--add-tradeoff",
        "T2: delete Table 3-1 vs keep compact table",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "btw-conv-old"},
    )
    assert up1.returncode == 0, up1.stderr
    assert "ROTATE_RECOMMENDED" not in up1.stdout

    # Combining any two of --input-tokens / --add-input-tokens / --add-net-input-tokens must be rejected cleanly
    for bad_args in (
        ["--input-tokens", "1000", "--add-input-tokens", "500"],
        ["--add-input-tokens", "1000", "--add-net-input-tokens", "500"],
    ):
        bad_mix = run_ctl("--cache-dir", str(cache_dir), "update", "--roundtable-id", "rt-btw", *bad_args)
        assert bad_mix.returncode != 0

    # Round 2 adds 160,000 billed (total billed > 1,069,717), real context 175,000 / 828,400 (21.1%) -> still NO rotate!
    # Also simulate /btw promotion: ANTIGRAVITY_CONVERSATION_ID is now `promoted-conv-new`
    up2 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--increment-round",
        "--add-net-input-tokens",
        "20214",
        "--add-billed-input-tokens",
        "160000",
        "--context-tokens",
        "175000",
        "--context-window",
        "828400",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )
    assert up2.returncode == 0, up2.stderr
    assert "ROTATE_RECOMMENDED" not in up2.stdout

    # An update running under the archived obsolete alias must NOT revert canonical conversation_id
    up_stale_alias = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--add-fact",
        "Observed alias stability",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "btw-conv-old"},
    )
    assert up_stale_alias.returncode == 0, up_stale_alias.stderr

    ledger_after_promo = json.loads(
        (cache_dir / "roundtables" / "rt-btw" / "ledger.json").read_text(encoding="utf-8")
    )
    assert ledger_after_promo["conversation_id"] == "promoted-conv-new"
    assert "btw-conv-old" in ledger_after_promo["conversation_id_aliases"]
    assert ledger_after_promo["lifetime_billed_input_tokens"] == 1069717
    assert ledger_after_promo["context_tokens"] == 175000
    assert ledger_after_promo["context_window"] == 828400

    # Stale low context_tokens must NOT suppress rotation when net tokens cross 1,000,000
    up_net_cross = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--add-net-input-tokens",
        "900000",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )
    assert up_net_cross.returncode == 0, up_net_cross.stderr
    assert "ROTATE_RECOMMENDED" in up_net_cross.stdout
    # Reset back below 1M so we also verify high context utilization triggers independently
    run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--rotated",
        "--add-net-input-tokens",
        "100000",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )

    # Post-promotion `show` without --roundtable-id works for BOTH new ID and archived alias
    show_new = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )
    assert show_new.returncode == 0, show_new.stderr
    assert "rt-btw" in show_new.stdout

    show_old = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "show",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "btw-conv-old"},
    )
    assert show_old.returncode == 0, show_old.stderr
    assert "rt-btw" in show_old.stdout

    # Crossing >= 70% real context utilization triggers ROTATE_RECOMMENDED
    up_high_ctx = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--context-tokens",
        "600000",
        "--context-window",
        "828400",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )
    assert up_high_ctx.returncode == 0, up_high_ctx.stderr
    assert "ROTATE_RECOMMENDED" in up_high_ctx.stdout

    # 4. Resolve with --standalone (suppresses return link while preserving parent_conversation_id),
    # custom --base & --files, --summary persisted, and clears open tradeoffs + rotation flags.
    res_resolve = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "resolve",
        "--roundtable-id",
        "rt-btw",
        "--standalone",
        "--summary",
        "Keep 3.1 flat with zero L3 headings.",
        "--decision",
        "D1: Flat 3-paragraph Section 3.1",
        "--scope",
        "docs/specs/plan.md",
        "--base",
        "main",
        "--files",
        "docs/specs/plan.md",
        env_overrides={"ANTIGRAVITY_CONVERSATION_ID": "promoted-conv-new"},
    )
    assert res_resolve.returncode == 0, res_resolve.stderr
    assert "conversation://" not in res_resolve.stdout
    assert "--base main" in res_resolve.stdout
    assert "--files docs/specs/plan.md" in res_resolve.stdout

    resolved = json.loads(
        (cache_dir / "roundtables" / "rt-btw" / "ledger.json").read_text(encoding="utf-8")
    )
    assert resolved["status"] == "resolved"
    assert resolved["conversation_id"] == "promoted-conv-new"
    assert resolved["parent_conversation_id"] == "main-parent-01"
    assert resolved["standalone"] is True
    assert resolved["normative_tradeoffs"] == []
    assert len(resolved["resolved_tradeoffs"]) == 2
    assert resolved["rotate_recommended"] is False
    assert resolved["rotate_reasons"] == []
    assert resolved["resolution_summary"] == "Keep 3.1 flat with zero L3 headings."

    brief_md = (cache_dir / "roundtables" / "rt-btw" / "resolution_brief.md").read_text(encoding="utf-8")
    assert "promoted-conv-new" in brief_md
    assert "main-parent-01" in brief_md
    assert "Return to Parent Conversation" not in brief_md
    assert "--files docs/specs/plan.md" in brief_md

    # 5. Updating a resolved ledger without reopening is rejected; `reopen` + `resolve --replace-decisions` amends cleanly
    blocked_up = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-btw",
        "--add-fact",
        "Late edit",
    )
    assert blocked_up.returncode != 0

    reopen_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "reopen",
        "--roundtable-id",
        "rt-btw",
        "--reason",
        "User revised Figure 3-1 title",
    )
    assert reopen_res.returncode == 0, reopen_res.stderr
    reopened = json.loads(
        (cache_dir / "roundtables" / "rt-btw" / "ledger.json").read_text(encoding="utf-8")
    )
    assert reopened["status"] == "active"

    # `show` on reopened ledger flags the prior brief as stale
    show_reopened = run_ctl("--cache-dir", str(cache_dir), "show", "--roundtable-id", "rt-btw")
    assert show_reopened.returncode == 0
    assert "stale - reopened" in show_reopened.stdout

    # Passing a directory to --out fails BEFORE overwriting canonical resolution_brief.md
    bad_out = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "resolve",
        "--roundtable-id",
        "rt-btw",
        "--replace-decisions",
        "--decision",
        "SHOULD NOT PUBLISH",
        "--out",
        str(tmp_path),
    )
    assert bad_out.returncode != 0
    assert "SHOULD NOT PUBLISH" not in (
        cache_dir / "roundtables" / "rt-btw" / "resolution_brief.md"
    ).read_text(encoding="utf-8")

    amend_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "resolve",
        "--roundtable-id",
        "rt-btw",
        "--replace-decisions",
        "--decision",
        "D1-v2: Flat 3-paragraph Section 3.1 with renamed Figure 3-1",
    )
    assert amend_res.returncode == 0, amend_res.stderr
    amended = json.loads(
        (cache_dir / "roundtables" / "rt-btw" / "ledger.json").read_text(encoding="utf-8")
    )
    assert amended["locked_decisions"] == ["D1-v2: Flat 3-paragraph Section 3.1 with renamed Figure 3-1"]
    assert amended["resolution_summary"] == "Keep 3.1 flat with zero L3 headings."
    amended_brief = (cache_dir / "roundtables" / "rt-btw" / "resolution_brief.md").read_text(encoding="utf-8")
    assert "Keep 3.1 flat with zero L3 headings." in amended_brief
    assert "D1-v2" in amended_brief and "D1: Flat" not in amended_brief

    # 6. `resolve --help` includes clear flag descriptions including repeatable hint
    help_res = run_ctl("resolve", "--help")
    assert help_res.returncode == 0
    assert "repeatable" in help_res.stdout.lower()
    assert "--standalone" in help_res.stdout


def test_brief_templates_and_skills_enforce_anti_recursion_and_plain_language_synthesis(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"
    init_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "init",
        "--roundtable-id",
        "rt-human-prose",
        "--topic",
        "V2 5A 归一化与带内信噪比权衡",
    )
    assert init_res.returncode == 0, init_res.stderr

    rot_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "rotate-check",
        "--roundtable-id",
        "rt-human-prose",
        "--json",
    )
    assert rot_res.returncode == 0, rot_res.stderr
    seed_summary = json.loads(rot_res.stdout)["seed_summary"]
    assert re.search(r"严禁调用.*`agy`", seed_summary)
    assert "人话" in seed_summary and "file:line" in seed_summary

    sp_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-human-prose-spawn",
        "--topic",
        "第 3.1 节架构定位",
        "--question",
        "从第一性原理审视第 3.1 节各子小节是否必要",
    )
    assert sp_res.returncode == 0, sp_res.stderr
    handoff_md = (
        cache_dir / "roundtables" / "rt-human-prose-spawn" / "handoff_brief.md"
    ).read_text(encoding="utf-8")
    assert re.search(r"严禁调用.*`agy`", handoff_md)
    assert "人话" in handoff_md

    # English topic renders matching English templates with anti-recursion and plain-language synthesis
    sp_en = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-en-prose-spawn",
        "--topic",
        "Cache eviction trade-offs",
        "--question",
        "Compare age TTL vs count LRU",
    )
    assert sp_en.returncode == 0, sp_en.stderr
    handoff_en = (
        cache_dir / "roundtables" / "rt-en-prose-spawn" / "handoff_brief.md"
    ).read_text(encoding="utf-8")
    assert re.search(r"do not invoke.*`agy`", handoff_en, flags=re.IGNORECASE)
    assert "plain-language" in handoff_en.lower() or "plain language" in handoff_en.lower()
    rot_en = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "rotate-check",
        "--roundtable-id",
        "rt-en-prose-spawn",
        "--json",
    )
    assert rot_en.returncode == 0, rot_en.stderr
    seed_en = json.loads(rot_en.stdout)["seed_summary"]
    assert re.search(r"do not invoke.*`agy`", seed_en, flags=re.IGNORECASE)
    assert "file:line" in seed_en

    rt_skill = SKILL_MD_PATH.read_text(encoding="utf-8")
    assert "verbatim" not in rt_skill.lower(), (
        "codex-roundtable SKILL.md must translate peer claims into plain prose rather than copying Codex verbatim"
    )
    assert re.search(r"do not invoke.*`agy`", rt_skill, flags=re.IGNORECASE), (
        "codex-roundtable SKILL.md must forbid nested agy/antigravity CLI recursion inside Neutral Briefs"
    )
    assert "Neutral Brief" in rt_skill and "Roundtable Ledger" in rt_skill
    assert re.search(
        r"match the user's active conversation language.*Neutral Brief",
        rt_skill,
        flags=re.IGNORECASE | re.DOTALL,
    ), (
        "Language rule must cover backstage Neutral Briefs and Roundtable Ledgers to prevent translationese"
    )
    assert re.search(r"keep.*`\[Grounded:.*backstage|only in.*`Roundtable Ledger`", rt_skill, flags=re.IGNORECASE | re.DOTALL), (
        "codex-roundtable SKILL.md must keep [Grounded:...]/[Hypothesis:...] and bucket headers in disk artifacts rather than user-facing chat"
    )

    delegate_skill = (REPO_ROOT / "skills" / "codex-delegate" / "SKILL.md").read_text(encoding="utf-8")
    assert re.search(r"do not invoke.*`agy`", delegate_skill, flags=re.IGNORECASE), (
        "codex-delegate SKILL.md must guard delegated prompts against recursive agy/codex CLI invocation"
    )


def test_roundtable_protocol_scales_investigation_with_bounded_subtracks_and_gap_fill(
    tmp_path: Path,
) -> None:
    rt_skill = SKILL_MD_PATH.read_text(encoding="utf-8")

    # 1. Complexity-tiered investigation: narrow direct lookup vs broad 2-3 non-overlapping sub-questions
    assert re.search(r"2(?:–|-|\s+to\s+)3\s+non-overlapping\s+sub-questions", rt_skill, flags=re.IGNORECASE), (
        "SKILL.md must cap broad/multi-module decomposition at 2-3 non-overlapping sub-questions on high-thinking models"
    )
    assert re.search(r"8(?:–|-|\s+to\s+)12\b", rt_skill), (
        "SKILL.md must bound parallel subagent tracks to 8-12 tool steps so tracks return partial findings + gaps instead of looping"
    )
    assert "research" in rt_skill and "browser" in rt_skill, (
        "SKILL.md must route local code tracks to offline `research` subagents and live web pages to `browser` / host search"
    )
    assert "straggler" in rt_skill.lower() or "stalled" in rt_skill.lower(), (
        "SKILL.md must instruct cancelling stalled straggler tracks once peer tracks complete"
    )

    # 2. Keep Codex on a single Codex Thread (no nested subagent fan-out inside codex exec)
    #    and preserve user's active language rather than demolab's Simplified Technical English rule
    assert "simplified technical english" not in rt_skill.lower(), (
        "SKILL.md must preserve user conversation language rather than importing English-only synthesis mandates"
    )

    # 3. Explicit 1-pass gap fill for shared blind spots alongside Backstage Cross-Check
    assert re.search(r"(?:1|one)[- ]pass.*gap|1\s+targeted\s+(?:follow-up|gap[- ]fill)\s+pass", rt_skill, flags=re.IGNORECASE), (
        "SKILL.md must include at most 1 targeted gap-fill pass to close cheaply verifiable shared blind spots"
    )

    # 4. Dedicated spawned Conversation handoff_brief.md also carries tiered decomposition & gap-fill guidance
    cache_dir = tmp_path / "cache"
    sp_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-tiered-research",
        "--topic",
        "Cross-module checkpointing and recovery",
        "--question",
        "Compare checkpoint state layout across trainer, dataloader, and evaluator",
    )
    assert sp_res.returncode == 0, sp_res.stderr
    handoff_md = (
        cache_dir / "roundtables" / "rt-tiered-research" / "handoff_brief.md"
    ).read_text(encoding="utf-8")
    assert re.search(r"2(?:–|-|\s+to\s+)3\s+non-overlapping\s+sub-questions", handoff_md, flags=re.IGNORECASE)
    assert re.search(r"gap[- ]fill", handoff_md, flags=re.IGNORECASE)


def test_roundtable_ctl_upserts_keyed_decisions_preserves_claims_boundaries_and_renders_zh_templates(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "cache"

    # 1. Spawn a Chinese roundtable with explicit question, scope guardrails, and evidence:
    #    language auto-detects as 'zh', rendering clean Chinese templates while preserving runnable CLI commands
    sp_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "spawn",
        "--roundtable-id",
        "rt-zh-audit",
        "--topic",
        "第 3.1 节架构精简",
        "--question",
        "第 3.1 节应该拆三级小节还是平铺四段？",
        "--evidence",
        "docs/spec.md:120-147",
        "--scope",
        "严格只读，绝不打开 test.h5",
    )
    assert sp_res.returncode == 0, sp_res.stderr

    rt_dir = cache_dir / "roundtables" / "rt-zh-audit"
    ledger_init = json.loads((rt_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_init["language"] == "zh"
    assert ledger_init["core_question"] == "第 3.1 节应该拆三级小节还是平铺四段？"
    assert "严格只读，绝不打开 test.h5" in ledger_init["scope_guardrails"]

    handoff_md = (rt_dir / "handoff_brief.md").read_text(encoding="utf-8")
    assert "## 核心问题与背景" in handoff_md
    assert "## 范围与只读护栏" in handoff_md
    assert "严格只读，绝不打开 test.h5" in handoff_md
    assert "`agy`" in handoff_md

    # 2. Keyed-prefix upsert: revising bare D1 or provenance-tagged `[Grounded: ...] D1:` replaces old entries
    up1 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-zh-audit",
        "--add-claim",
        "H1: 平铺四段在单臂测试下可减少 30% 冗余字数",
        "--add-decision",
        "[Grounded: old.py:1] D1: 平铺为 3 个自然段",
        "--add-decision",
        "D2: 取消原表 3-1",
        "--add-guardrail",
        "G1: 绝不打开 test.h5",
        "--add-scope",
        "G1: 仅修改 docs/spec.md",
        "--add-verify",
        "pytest -v 全部通过",
    )
    assert up1.returncode == 0, up1.stderr

    up2 = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "update",
        "--roundtable-id",
        "rt-zh-audit",
        "--add-decision",
        "[Grounded: new.py:2] D1: 平铺为 4 个自然段并配 2 幅静态图",
    )
    assert up2.returncode == 0, up2.stderr

    ledger_mid = json.loads((rt_dir / "ledger.json").read_text(encoding="utf-8"))
    assert ledger_mid["locked_decisions"] == [
        "[Grounded: new.py:2] D1: 平铺为 4 个自然段并配 2 幅静态图",
        "D2: 取消原表 3-1",
    ], f"Keyed decision D1 with provenance tag must be upserted in place, got {ledger_mid['locked_decisions']}"

    ledger_md = (rt_dir / "ledger.md").read_text(encoding="utf-8")
    assert "## 1. 已核实事实" in ledger_md
    assert "## 2. 可证伪技术判断" in ledger_md

    # Default `show` recovery path exposes core_question, scope_guardrails, affected_scope, and verification_criteria
    show_zh = run_ctl("--cache-dir", str(cache_dir), "show", "--roundtable-id", "rt-zh-audit")
    assert show_zh.returncode == 0, show_zh.stderr
    assert "第 3.1 节应该拆三级小节还是平铺四段？" in show_zh.stdout
    assert "G1: 绝不打开 test.h5" in show_zh.stdout
    assert "G1: 仅修改 docs/spec.md" in show_zh.stdout
    assert "pytest -v 全部通过" in show_zh.stdout

    # 3. rotate-check seed_summary preserves core_question, scope_guardrails & affected_scope separately (no G1 collision!)
    rot_res = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "rotate-check",
        "--roundtable-id",
        "rt-zh-audit",
        "--json",
    )
    assert rot_res.returncode == 0, rot_res.stderr
    seed_summary = json.loads(rot_res.stdout)["seed_summary"]
    assert "第 3.1 节应该拆三级小节还是平铺四段？" in seed_summary
    assert "G1: 绝不打开 test.h5" in seed_summary
    assert "G1: 仅修改 docs/spec.md" in seed_summary
    assert "pytest -v 全部通过" in seed_summary
    assert "`agy`" in seed_summary

    # 4. resolve preserves scope_guardrails in Resolution Brief, upserts D1 cleanly, and never misclassifies H1 as rejected
    res_resolve = run_ctl(
        "--cache-dir",
        str(cache_dir),
        "resolve",
        "--roundtable-id",
        "rt-zh-audit",
        "--decision",
        "D1: 最终定稿为 4 段正文 + 2 幅静态图",
    )
    assert res_resolve.returncode == 0, res_resolve.stderr
    brief_md = (rt_dir / "resolution_brief.md").read_text(encoding="utf-8")
    assert brief_md.count("D1:") == 1
    assert "D1: 最终定稿为 4 段正文 + 2 幅静态图" in brief_md
    assert "平铺为 3 个自然段" not in brief_md
    assert "## 范围与硬性约束" in brief_md
    assert "G1: 绝不打开 test.h5" in brief_md
    assert "## 已否决方案与依据" in brief_md
    # H1 is a technical claim/hypothesis in its own top-level ## section, NEVER inside ## 已否决方案与依据
    h2_sections = {
        sec.splitlines()[0].strip(): sec
        for sec in re.split(r"(?m)^## ", brief_md)[1:]
        if sec.strip()
    }
    assert "已否决方案与依据" in h2_sections
    assert "已评估或待核验的技术判断" in h2_sections
    assert "H1:" not in h2_sections["已否决方案与依据"]
    assert "H1: 平铺四段在单臂测试下可减少 30% 冗余字数" in h2_sections["已评估或待核验的技术判断"]

    # Resolved ledger.md renders "all resolved" rather than misleading "none yet" for open trade-offs
    resolved_zh_ledger = (rt_dir / "ledger.md").read_text(encoding="utf-8")
    assert "_（已全部结案）_" in resolved_zh_ledger

    init_en = run_ctl("--cache-dir", str(cache_dir), "init", "--roundtable-id", "rt-en-res", "--topic", "Lock check")
    assert init_en.returncode == 0
    assert run_ctl("--cache-dir", str(cache_dir), "resolve", "--roundtable-id", "rt-en-res", "--decision", "D1: Keep").returncode == 0
    resolved_en_ledger = (cache_dir / "roundtables" / "rt-en-res" / "ledger.md").read_text(encoding="utf-8")
    assert "_(all resolved)_" in resolved_en_ledger











