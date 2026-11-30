from __future__ import annotations

import ast
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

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
    def __init__(self, status_code: int = 200, response_body: dict[str, Any] | None = None) -> None:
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
                self.wfile.write(payload)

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


def test_default_cache_root_respects_xdg_and_home_and_uses_stdlib_only(
    tmp_path: Path,
) -> None:
    # Verify pure Python standard-library imports only
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH))
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported_roots.add(node.module.split(".")[0])
    non_stdlib = imported_roots - sys.stdlib_module_names
    assert not non_stdlib, f"Third-party imports forbidden in roundtable_ctl.py: {non_stdlib}"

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

    # Conciseness / anti-sprawl check
    non_empty_lines = [ln for ln in raw.splitlines() if ln.strip()]
    assert len(non_empty_lines) <= 160, (
        f"SKILL.md should stay concise and scannable (got {len(non_empty_lines)} non-empty lines)"
    )





