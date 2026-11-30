#!/usr/bin/env python3
"""Zero-dependency Roundtable Controller CLI for codex-roundtable."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import shlex
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DEFAULT_TOKEN_THRESHOLD = 1_000_000
VALID_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SELF_SCRIPT_PATH = Path(__file__).resolve()
CODEX_RUN_PATH = SELF_SCRIPT_PATH.parents[2] / "codex-delegate" / "scripts" / "codex_run.py"


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_cache_root(cli_cache_dir: str | None) -> Path:
    if cli_cache_dir:
        return Path(cli_cache_dir).expanduser().resolve()
    env_cache = os.environ.get("CODEX_DELEGATE_CACHE_DIR", "").strip()
    if env_cache:
        return Path(env_cache).expanduser().resolve()
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg_cache:
        return (Path(xdg_cache).expanduser() / "codex-delegate").resolve()
    return (Path.home() / ".cache" / "codex-delegate").resolve()


def validate_roundtable_id(raw_id: str) -> str:
    cleaned = raw_id.strip()
    if not VALID_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        raise ValueError(
            f"Invalid roundtable_id {raw_id!r}: must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,127}}$ without '..'"
        )
    return cleaned


def generate_roundtable_id(topic: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:32].strip("-")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    short = uuid.uuid4().hex[:6]
    prefix = slug if slug else "rt"
    return f"{prefix}-{stamp}-{short}"


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def format_bullet_list(items: list[str], empty_label: str = "_(none yet)_") -> str:
    if not items:
        return empty_label
    return "\n".join(f"- {item}" for item in items)


def render_ledger_markdown(ledger: dict[str, Any]) -> str:
    reasons = ", ".join(ledger.get("rotate_reasons") or []) or "none"
    lines = [
        f"# Roundtable Ledger: {ledger['roundtable_id']}",
        "",
        f"- **Topic**: {ledger['topic']}",
        f"- **Status**: {ledger['status']}",
        f"- **Conversation ID**: {ledger.get('conversation_id') or 'none'}",
        f"- **Parent Conversation ID**: {ledger.get('parent_conversation_id') or 'none'}",
        f"- **Active Codex Thread ID**: {ledger.get('codex_thread_id') or 'none'}",
        f"- **Round**: {ledger.get('round_count', 0)}",
        f"- **Cumulative Input Tokens**: {ledger.get('cumulative_input_tokens', 0)} / {ledger.get('token_threshold', DEFAULT_TOKEN_THRESHOLD)}",
        f"- **Rotate Recommended**: {'yes' if ledger.get('rotate_recommended') else 'no'} ({reasons})",
        f"- **Updated At**: {ledger.get('updated_at', '')}",
        "",
        "## 1. Verified Facts",
        format_bullet_list(ledger.get("verified_facts") or []),
        "",
        "## 2. Falsifiable Technical Claims",
        format_bullet_list(ledger.get("falsifiable_claims") or []),
        "",
        "## 3. Normative Trade-offs & Locked Decisions",
        "### Open Normative Trade-offs",
        format_bullet_list(ledger.get("normative_tradeoffs") or []),
        "",
        "### Locked Decisions",
        format_bullet_list(ledger.get("locked_decisions") or []),
        "",
    ]
    return "\n".join(lines)


@contextlib.contextmanager
def ledger_lock(rt_dir: Path):
    rt_dir.mkdir(parents=True, exist_ok=True)
    lock_file = rt_dir / ".ledger.lock"
    with lock_file.open("w", encoding="utf-8") as lf:
        if fcntl is not None:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def save_ledger(rt_dir: Path, ledger: dict[str, Any]) -> tuple[Path, Path]:
    ledger["updated_at"] = utc_now_iso()
    json_path = rt_dir / "ledger.json"
    md_path = rt_dir / "ledger.md"
    atomic_write_text(json_path, json.dumps(ledger, indent=2, ensure_ascii=False) + "\n")
    atomic_write_text(md_path, render_ledger_markdown(ledger))
    return json_path, md_path


def new_ledger_record(
    *,
    roundtable_id: str,
    topic: str,
    conversation_id: str | None,
    parent_conversation_id: str | None,
    codex_thread_id: str | None,
    token_threshold: int = DEFAULT_TOKEN_THRESHOLD,
) -> dict[str, Any]:
    now = utc_now_iso()
    return {
        "roundtable_id": roundtable_id,
        "topic": topic,
        "status": "active",
        "created_at": now,
        "updated_at": now,
        "parent_conversation_id": parent_conversation_id or None,
        "conversation_id": conversation_id or None,
        "codex_thread_id": codex_thread_id or None,
        "previous_codex_thread_ids": [],
        "round_count": 0,
        "cumulative_input_tokens": 0,
        "lifetime_input_tokens": 0,
        "token_threshold": token_threshold,
        "pending_topic_shift": None,
        "rotate_recommended": False,
        "rotate_reasons": [],
        "verified_facts": [],
        "falsifiable_claims": [],
        "normative_tradeoffs": [],
        "locked_decisions": [],
        "rejected_alternatives": [],
        "affected_scope": [],
        "verification_criteria": [],
        "handoff_brief_path": None,
        "resolution_brief_path": None,
    }


def resolve_existing_roundtable_dir(
    cache_root: Path,
    explicit_id: str | None,
    fallback_conv_id: str | None = None,
) -> Path:
    roundtables_dir = cache_root / "roundtables"
    if explicit_id:
        rt_id = validate_roundtable_id(explicit_id)
        rt_dir = roundtables_dir / rt_id
        if not (rt_dir / "ledger.json").is_file():
            raise FileNotFoundError(f"Roundtable ledger not found for id={rt_id!r} under {roundtables_dir}")
        return rt_dir

    conv_id = fallback_conv_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if conv_id and roundtables_dir.is_dir():
        matches: list[tuple[str, Path]] = []
        for candidate in sorted(roundtables_dir.iterdir()):
            lj = candidate / "ledger.json"
            if lj.is_file():
                try:
                    data = json.loads(lj.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    continue
                if data.get("conversation_id") == conv_id:
                    matches.append((str(data.get("updated_at", "")), candidate))
        if matches:
            matches.sort(key=lambda item: item[0], reverse=True)
            return matches[0][1]

    available: list[str] = []
    if roundtables_dir.is_dir():
        available = [
            p.name for p in sorted(roundtables_dir.iterdir()) if (p / "ledger.json").is_file()
        ]
    hint = f" Available roundtables: {', '.join(available)}" if available else ""
    raise FileNotFoundError(f"Specify --roundtable-id to select a roundtable ledger.{hint}")


def load_ledger(rt_dir: Path) -> dict[str, Any]:
    return json.loads((rt_dir / "ledger.json").read_text(encoding="utf-8"))


def append_unique(existing: list[str], additions: list[str] | None) -> list[str]:
    result = list(existing)
    for raw in additions or []:
        cleaned = raw.strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def clean_items(items: list[str] | None) -> list[str]:
    result: list[str] = []
    for raw in items or []:
        cleaned = raw.strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def evaluate_rotation(
    ledger: dict[str, Any],
    *,
    threshold_override: int | None = None,
    new_topic_arg: str | bool | None = None,
) -> tuple[bool, list[str]]:
    threshold = (
        threshold_override
        if threshold_override is not None
        else int(ledger.get("token_threshold") or DEFAULT_TOKEN_THRESHOLD)
    )
    tokens = int(ledger.get("cumulative_input_tokens") or 0)
    reasons: list[str] = []
    if tokens >= threshold:
        reasons.append(f"cumulative_input_tokens {tokens} >= threshold {threshold}")
    pending_shift = ledger.get("pending_topic_shift")
    if new_topic_arg is not None and new_topic_arg is not False:
        topic_desc = new_topic_arg if isinstance(new_topic_arg, str) and new_topic_arg.strip() else "major topic shift"
        reasons.append(f"topic_shift ({topic_desc})")
    elif pending_shift:
        reasons.append(f"topic_shift ({pending_shift})")
    return (len(reasons) > 0, reasons)


def render_seed_summary(ledger: dict[str, Any], next_topic: str | None = None) -> str:
    effective_topic = next_topic.strip() if isinstance(next_topic, str) and next_topic.strip() else ledger["topic"]
    lines = [
        f"# Fresh Codex Thread Seed Summary ({ledger['roundtable_id']})",
        "",
        f"- **Active Topic**: {effective_topic}",
        f"- **Prior Rounds Completed**: {ledger.get('round_count', 0)}",
        "",
        "## Verified Facts (Ground Truth)",
        format_bullet_list(ledger.get("verified_facts") or []),
        "",
        "## Open Falsifiable Technical Claims",
        format_bullet_list(ledger.get("falsifiable_claims") or []),
        "",
        "## Open Normative Trade-offs",
        format_bullet_list(ledger.get("normative_tradeoffs") or []),
        "",
        "## Locked Decisions (Do Not Re-litigate Without New Evidence)",
        format_bullet_list(ledger.get("locked_decisions") or []),
    ]
    return "\n".join(lines)


def cmd_init(args: argparse.Namespace, cache_root: Path) -> int:
    topic = (args.topic or "General Roundtable").strip() or "General Roundtable"
    rt_id = (
        validate_roundtable_id(args.roundtable_id)
        if args.roundtable_id
        else generate_roundtable_id(topic)
    )
    rt_dir = cache_root / "roundtables" / rt_id
    if (rt_dir / "ledger.json").exists() and not args.force:
        print(
            f"Error: Roundtable ledger {rt_id!r} already exists at {rt_dir / 'ledger.json'}. "
            "Use 'show' or 'update', or pass --force to overwrite.",
            file=sys.stderr,
        )
        return 1

    conv_id = args.conversation_id
    if conv_id is None:
        conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip() or None

    ledger = new_ledger_record(
        roundtable_id=rt_id,
        topic=topic,
        conversation_id=conv_id,
        parent_conversation_id=(args.parent_conversation_id or "").strip() or None,
        codex_thread_id=(args.codex_thread_id or "").strip() or None,
        token_threshold=args.token_threshold,
    )
    json_path, md_path = save_ledger(rt_dir, ledger)
    if args.json:
        print(json.dumps({"ledger": ledger, "ledger_json": str(json_path), "ledger_md": str(md_path)}, indent=2))
    else:
        print(f"roundtable_id: {rt_id}")
        print(f"status: {ledger['status']}")
        print(f"topic: {ledger['topic']}")
        print(f"conversation_id: {ledger['conversation_id'] or 'none'}")
        print(f"parent_conversation_id: {ledger['parent_conversation_id'] or 'none'}")
        print(f"codex_thread_id: {ledger['codex_thread_id'] or 'none'}")
        print(f"ledger_json: {json_path}")
        print(f"ledger_md: {md_path}")
    return 0


def cmd_show(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    explicit_conv = (args.conversation_id or "").strip() or None
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id, fallback_conv_id=explicit_conv)
    ledger = load_ledger(rt_dir)
    if explicit_conv and ledger.get("conversation_id") != explicit_conv:
        ledger["conversation_id"] = explicit_conv
        save_ledger(rt_dir, ledger)
    if args.json:
        print(json.dumps(ledger, indent=2, ensure_ascii=False))
        return 0

    print(render_ledger_markdown(ledger).rstrip())
    print("")
    print(f"ledger_json: {rt_dir / 'ledger.json'}")
    print(f"ledger_md: {rt_dir / 'ledger.md'}")
    if ledger.get("handoff_brief_path"):
        print(f"handoff_brief: {ledger['handoff_brief_path']}")
    if ledger.get("resolution_brief_path"):
        print(f"resolution_brief: {ledger['resolution_brief_path']}")
    return 0


def cmd_update(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    with ledger_lock(rt_dir):
        return _cmd_update_locked(args, rt_dir)


def _cmd_update_locked(args: argparse.Namespace, rt_dir: Path) -> int:
    ledger = load_ledger(rt_dir)

    if args.token_threshold is not None:
        if args.token_threshold <= 0:
            raise ValueError("--token-threshold must be > 0")
        ledger["token_threshold"] = args.token_threshold

    if args.input_tokens is not None and args.input_tokens < 0:
        raise ValueError("--input-tokens must be >= 0")
    if args.add_input_tokens is not None and args.add_input_tokens < 0:
        raise ValueError("--add-input-tokens must be >= 0")

    if args.topic:
        ledger["topic"] = args.topic.strip()
    if args.conversation_id is not None:
        ledger["conversation_id"] = args.conversation_id.strip() or None
    elif ledger.get("conversation_id") is None:
        env_conv = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        if env_conv and env_conv != ledger.get("parent_conversation_id"):
            ledger["conversation_id"] = env_conv
    if args.parent_conversation_id is not None:
        ledger["parent_conversation_id"] = args.parent_conversation_id.strip() or None

    if args.codex_thread_id is not None:
        new_tid = args.codex_thread_id.strip() or None
        old_tid = ledger.get("codex_thread_id")
        if old_tid and new_tid and old_tid != new_tid:
            prev = list(ledger.get("previous_codex_thread_ids") or [])
            if old_tid not in prev:
                prev.append(old_tid)
            ledger["previous_codex_thread_ids"] = prev
        ledger["codex_thread_id"] = new_tid

    if args.round is not None:
        if args.round < 0:
            raise ValueError("--round must be >= 0")
        ledger["round_count"] = args.round
    if args.increment_round:
        ledger["round_count"] = int(ledger.get("round_count") or 0) + 1

    if args.rotated:
        ledger["cumulative_input_tokens"] = 0
        ledger["pending_topic_shift"] = None

    if args.input_tokens is not None:
        prev_cum = int(ledger.get("cumulative_input_tokens") or 0)
        delta = max(0, args.input_tokens - prev_cum)
        ledger["cumulative_input_tokens"] = args.input_tokens
        ledger["lifetime_input_tokens"] = int(ledger.get("lifetime_input_tokens") or 0) + delta

    if args.add_input_tokens is not None:
        ledger["cumulative_input_tokens"] = int(ledger.get("cumulative_input_tokens") or 0) + args.add_input_tokens
        ledger["lifetime_input_tokens"] = int(ledger.get("lifetime_input_tokens") or 0) + args.add_input_tokens

    if args.new_topic is not None and args.new_topic is not False:
        if isinstance(args.new_topic, str) and args.new_topic.strip():
            shift_label = args.new_topic.strip()
            ledger["topic"] = shift_label
            if not args.rotated:
                ledger["pending_topic_shift"] = shift_label
        elif not args.rotated:
            ledger["pending_topic_shift"] = "major topic shift"

    # Bucket 1: Verified Facts
    if args.clear_facts:
        ledger["verified_facts"] = []
    if args.set_facts is not None:
        ledger["verified_facts"] = clean_items(args.set_facts)
    if args.add_facts:
        ledger["verified_facts"] = append_unique(ledger.get("verified_facts") or [], args.add_facts)

    # Bucket 2: Falsifiable Technical Claims
    if args.clear_claims:
        ledger["falsifiable_claims"] = []
    if args.set_claims is not None:
        ledger["falsifiable_claims"] = clean_items(args.set_claims)
    if args.add_claims:
        ledger["falsifiable_claims"] = append_unique(ledger.get("falsifiable_claims") or [], args.add_claims)

    # Bucket 3a: Normative Trade-offs
    if args.clear_tradeoffs:
        ledger["normative_tradeoffs"] = []
    if args.set_tradeoffs is not None:
        ledger["normative_tradeoffs"] = clean_items(args.set_tradeoffs)
    if args.add_tradeoffs:
        ledger["normative_tradeoffs"] = append_unique(ledger.get("normative_tradeoffs") or [], args.add_tradeoffs)

    # Bucket 3b: Locked Decisions
    if args.clear_decisions:
        ledger["locked_decisions"] = []
    if args.set_decisions is not None:
        ledger["locked_decisions"] = clean_items(args.set_decisions)
    if args.add_decisions:
        ledger["locked_decisions"] = append_unique(ledger.get("locked_decisions") or [], args.add_decisions)

    rotate, reasons = evaluate_rotation(ledger)
    ledger["rotate_recommended"] = rotate
    ledger["rotate_reasons"] = reasons

    json_path, md_path = save_ledger(rt_dir, ledger)
    if args.json:
        print(json.dumps(ledger, indent=2, ensure_ascii=False))
        return 0

    print(f"roundtable_id: {ledger['roundtable_id']}")
    print(f"round_count: {ledger['round_count']}")
    print(f"codex_thread_id: {ledger.get('codex_thread_id') or 'none'}")
    print(f"cumulative_input_tokens: {ledger['cumulative_input_tokens']}")
    print(f"ledger_json: {json_path}")
    print(f"ledger_md: {md_path}")
    if rotate:
        print(
            f"ROTATE_RECOMMENDED: Start a --fresh Codex Thread seeded with 'rotate-check' ({'; '.join(reasons)})"
        )
    return 0


def cmd_rotate_check(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    ledger = load_ledger(rt_dir)

    if args.token_threshold is not None and args.token_threshold <= 0:
        raise ValueError("--token-threshold must be > 0")

    rotate, reasons = evaluate_rotation(
        ledger,
        threshold_override=args.token_threshold,
        new_topic_arg=args.new_topic,
    )
    next_topic = args.new_topic if isinstance(args.new_topic, str) and args.new_topic.strip() else None
    seed_summary = render_seed_summary(ledger, next_topic=next_topic)
    effective_threshold = (
        args.token_threshold
        if args.token_threshold is not None
        else int(ledger.get("token_threshold") or DEFAULT_TOKEN_THRESHOLD)
    )

    if args.json:
        print(
            json.dumps(
                {
                    "roundtable_id": ledger["roundtable_id"],
                    "status": "ROTATE_RECOMMENDED" if rotate else "KEEP_CURRENT_THREAD",
                    "rotate_recommended": rotate,
                    "reasons": reasons,
                    "codex_thread_id": ledger.get("codex_thread_id"),
                    "cumulative_input_tokens": ledger.get("cumulative_input_tokens", 0),
                    "token_threshold": effective_threshold,
                    "seed_summary": seed_summary,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    status_str = "ROTATE_RECOMMENDED" if rotate else "KEEP_CURRENT_THREAD"
    print(f"roundtable_id: {ledger['roundtable_id']}")
    print(f"status: {status_str}")
    print(f"rotate_recommended: {'true' if rotate else 'false'}")
    print(f"codex_thread_id: {ledger.get('codex_thread_id') or 'none'}")
    print(f"cumulative_input_tokens: {ledger.get('cumulative_input_tokens', 0)} / {effective_threshold}")
    if rotate:
        print(f"reasons: {'; '.join(reasons)}")
        print("action: Start a --fresh Codex Thread via codex_run.py start seeded with the summary below, then run update --rotated --codex-thread-id <new-id>.")
    print("")
    print("--- SEED SUMMARY ---")
    print(seed_summary)
    return 0


def render_handoff_brief(
    *,
    ledger: dict[str, Any],
    question: str,
    evidence_items: list[str],
    scope_items: list[str],
    cache_root: Path,
    custom_cache: bool = False,
) -> str:
    parent_id = ledger.get("parent_conversation_id") or "none"
    q_self = shlex.quote(str(SELF_SCRIPT_PATH))
    q_codex = shlex.quote(str(CODEX_RUN_PATH))
    q_rt = shlex.quote(ledger["roundtable_id"])
    cache_flag = f" --cache-dir {shlex.quote(str(cache_root))}" if custom_cache else ""
    default_scope = [
        "Strict read-only deliberation: do not edit repository files, submit compute jobs, or touch sealed splits until settled and explicitly authorized.",
    ]
    effective_scope = append_unique(default_scope, scope_items)
    combined_evidence = append_unique(ledger.get("verified_facts") or [], evidence_items)

    lines = [
        f"# Roundtable Handoff Brief: {ledger['topic']}",
        "",
        f"- **Roundtable ID**: `{ledger['roundtable_id']}`",
        f"- **Parent Conversation ID**: `{parent_id}`",
        f"- **Cache Root**: `{cache_root}`",
        f"- **Ledger JSON**: `{cache_root / 'roundtables' / ledger['roundtable_id'] / 'ledger.json'}`",
        "",
        "## Core Question & Context",
        question.strip() if question.strip() else ledger["topic"],
        "",
        "## Primary Evidence & Verified Pointers",
        format_bullet_list(combined_evidence, "_(inspect repository primary sources directly)_"),
        "",
        "## Scope & Read-Only Guardrails",
        format_bullet_list(effective_scope),
        "",
        "## Protocol Bootstrap",
        "1. Activate the `codex-roundtable` skill and match the user's conversation language.",
        f'2. Recover ledger state and bind this Conversation: `python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"`',
        f"3. Frame Round 1 as an unbiased `Neutral Brief` via `python3 {q_codex} start --cwd <repo_root> --prompt-file <neutral_brief.md>` while investigating primary sources independently in parallel.",
        f"4. When settled, run `python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}` to emit `resolution_brief.md` and return to the parent Conversation.",
        "",
    ]
    return "\n".join(lines)


def render_handoff_prompt(
    *,
    roundtable_id: str,
    topic: str,
    brief_path: Path,
    parent_conversation_id: str | None,
    cache_root: Path,
    custom_cache: bool,
) -> str:
    q_self = shlex.quote(str(SELF_SCRIPT_PATH))
    q_rt = shlex.quote(roundtable_id)
    cache_flag = f" --cache-dir {shlex.quote(str(cache_root))}" if custom_cache else ""
    parent_note = (
        f" Parent Conversation: conversation://{parent_conversation_id}."
        if parent_conversation_id
        else ""
    )
    return (
        f"Run a three-way roundtable (`codex-roundtable`) on: {topic}.{parent_note}\n"
        f"Read the self-contained Handoff Brief at `{brief_path}` and attach to Roundtable Ledger "
        f'`{roundtable_id}` (`python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"`). '
        f"Follow strict read-only dual investigation with an unbiased Neutral Brief, evidence-gated "
        f"Backstage Cross-Check, and conclude with `python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}`."
    )


def cmd_spawn(args: argparse.Namespace, cache_root: Path) -> int:
    raw_id = args.roundtable_id or args.roundtable_id_pos
    parent_conv = (
        (args.parent_conversation_id or "").strip()
        or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        or None
    )

    if raw_id:
        rt_id = validate_roundtable_id(raw_id)
        rt_dir = cache_root / "roundtables" / rt_id
        if (rt_dir / "ledger.json").is_file():
            ledger = load_ledger(rt_dir)
            if args.topic:
                ledger["topic"] = args.topic.strip()
            if parent_conv:
                if ledger.get("conversation_id") == parent_conv:
                    ledger["conversation_id"] = None
                ledger["parent_conversation_id"] = parent_conv
        else:
            topic = (args.topic or args.title or "Three-Way Roundtable").strip()
            ledger = new_ledger_record(
                roundtable_id=rt_id,
                topic=topic,
                conversation_id=None,
                parent_conversation_id=parent_conv,
                codex_thread_id=None,
            )
    else:
        topic = (args.topic or args.title or "Three-Way Roundtable").strip()
        rt_id = generate_roundtable_id(topic)
        rt_dir = cache_root / "roundtables" / rt_id
        ledger = new_ledger_record(
            roundtable_id=rt_id,
            topic=topic,
            conversation_id=None,
            parent_conversation_id=parent_conv,
            codex_thread_id=None,
        )

    question_parts: list[str] = []
    if args.question:
        question_parts.append(args.question.strip())
    if args.context_file:
        question_parts.append(Path(args.context_file).read_text(encoding="utf-8").strip())
    question_text = "\n\n".join(p for p in question_parts if p)

    custom_cache = bool(
        getattr(args, "sub_cache_dir", None)
        or getattr(args, "top_cache_dir", None)
        or os.environ.get("CODEX_DELEGATE_CACHE_DIR", "").strip()
    )
    brief_path = rt_dir / "handoff_brief.md"
    brief_content = render_handoff_brief(
        ledger=ledger,
        question=question_text,
        evidence_items=clean_items(args.evidence),
        scope_items=clean_items(args.scope),
        cache_root=cache_root,
        custom_cache=custom_cache,
    )
    atomic_write_text(brief_path, brief_content)
    if args.brief_out:
        atomic_write_text(Path(args.brief_out).expanduser().resolve(), brief_content)

    ledger["handoff_brief_path"] = str(brief_path)
    save_ledger(rt_dir, ledger)

    title = (args.title or f"Roundtable: {ledger['topic']}").strip()
    handoff_prompt = render_handoff_prompt(
        roundtable_id=rt_id,
        topic=ledger["topic"],
        brief_path=brief_path,
        parent_conversation_id=ledger.get("parent_conversation_id"),
        cache_root=cache_root,
        custom_cache=custom_cache,
    )

    ls_address = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    project_id = (
        (args.project_id if args.project_id is not None else os.environ.get("ANTIGRAVITY_PROJECT_ID", ""))
        .strip()
    )
    model_name = (args.model or "pro").strip() or "pro"
    tags = clean_items(args.tags) if args.tags else ["codex-roundtable"]

    new_conv_id: str | None = None
    fallback_reason: str | None = None

    if not ls_address or not csrf_token:
        missing = [
            name
            for name, val in (
                ("ANTIGRAVITY_LS_ADDRESS", ls_address),
                ("ANTIGRAVITY_CSRF_TOKEN", csrf_token),
            )
            if not val
        ]
        fallback_reason = f"missing environment variable(s): {', '.join(missing)}"
    else:
        base_url = ls_address if ls_address.startswith(("http://", "https://")) else f"http://{ls_address}"
        endpoint = f"{base_url.rstrip('/')}/product.v1.ConversationService/CreateConversation"
        payload: dict[str, Any] = {
            "title": title,
            "model": model_name,
            "tags": tags,
            "prompt": [{"text": handoff_prompt}],
        }
        if project_id:
            payload["projectId"] = project_id

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf_token,
            },
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=args.timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw_resp)
                conv_obj = parsed.get("conversation") if isinstance(parsed, dict) else None
                if isinstance(conv_obj, dict) and isinstance(conv_obj.get("id"), str) and conv_obj["id"].strip():
                    new_conv_id = conv_obj["id"].strip()
                elif isinstance(parsed, dict) and isinstance(parsed.get("id"), str) and parsed["id"].strip():
                    new_conv_id = parsed["id"].strip()
                else:
                    fallback_reason = "CreateConversation response did not include conversation.id"
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace").strip()[:200]
            detail = f" ({err_body})" if err_body else ""
            fallback_reason = f"HTTP {exc.code} from ConversationService{detail}"
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            fallback_reason = f"ConversationService unreachable or invalid response: {exc}"

    if new_conv_id:
        lock_file = rt_dir / ".ledger.lock"
        rt_dir.mkdir(parents=True, exist_ok=True)
        with lock_file.open("w", encoding="utf-8") as lf:
            if fcntl is not None:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            latest_ledger = load_ledger(rt_dir) if (rt_dir / "ledger.json").is_file() else ledger
            if not latest_ledger.get("conversation_id"):
                latest_ledger["conversation_id"] = new_conv_id
            latest_ledger["updated_at"] = utc_now_iso()
            save_ledger(rt_dir, latest_ledger)
            ledger = latest_ledger
        link = f"[{title}](conversation://{new_conv_id})"
        if args.json:
            print(
                json.dumps(
                    {
                        "spawn_mode": "rpc",
                        "roundtable_id": rt_id,
                        "conversation_id": new_conv_id,
                        "parent_conversation_id": ledger.get("parent_conversation_id"),
                        "handoff_brief": str(brief_path),
                        "conversation_link": link,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0

        print("spawn_mode: rpc")
        print(f"roundtable_id: {rt_id}")
        print(f"conversation_id: {new_conv_id}")
        print(f"parent_conversation_id: {ledger.get('parent_conversation_id') or 'none'}")
        print(f"handoff_brief: {brief_path}")
        print(f"conversation_link: {link}")
        return 0

    if args.json:
        print(
            json.dumps(
                {
                    "spawn_mode": "fallback",
                    "fallback_reason": fallback_reason,
                    "roundtable_id": rt_id,
                    "parent_conversation_id": ledger.get("parent_conversation_id"),
                    "handoff_brief": str(brief_path),
                    "handoff_prompt": handoff_prompt,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print("spawn_mode: fallback")
    print(f"fallback_reason: {fallback_reason}")
    print(f"roundtable_id: {rt_id}")
    print(f"parent_conversation_id: {ledger.get('parent_conversation_id') or 'none'}")
    print(f"handoff_brief: {brief_path}")
    print("")
    print("--- READY-TO-COPY HANDOFF PROMPT ---")
    print(handoff_prompt)
    return 0


def render_resolution_brief(
    *,
    ledger: dict[str, Any],
    brief_path: Path,
    summary: str | None,
) -> str:
    parent_id = ledger.get("parent_conversation_id")
    decisions = ledger.get("locked_decisions") or []
    rejected = list(ledger.get("rejected_alternatives") or [])
    if not rejected and ledger.get("falsifiable_claims"):
        rejected = [f"Evaluated claim: {c}" for c in ledger["falsifiable_claims"]]
    scope = ledger.get("affected_scope") or []
    q_codex = shlex.quote(str(CODEX_RUN_PATH))
    q_brief = shlex.quote(str(brief_path))
    mandatory_review = (
        f"Mandatory post-implementation check in a brand-new `--fresh` Codex Thread: "
        f"`python3 {q_codex} adversarial-review --fresh --spec {q_brief} --base <base-branch>`"
    )
    verify_items = append_unique(ledger.get("verification_criteria") or [], [mandatory_review])

    lines = [
        f"# Resolution Brief: {ledger['topic']}",
        "",
        f"- **Roundtable ID**: `{ledger['roundtable_id']}`",
        f"- **Resolved At**: `{ledger['updated_at']}`",
        f"- **Conversation ID**: `{ledger.get('conversation_id') or 'none'}`",
        f"- **Parent Conversation ID**: `{parent_id or 'none'}`",
        f"- **Co-Design Codex Thread ID**: `{ledger.get('codex_thread_id') or 'none'}` _(do not reuse for post-implementation review)_",
    ]
    if parent_id:
        lines.append(f"- **Return Link**: [Return to Parent Conversation](conversation://{parent_id})")
    lines.append("")

    if summary and summary.strip():
        lines.extend(["## Summary", summary.strip(), ""])

    lines.extend(
        [
            "## Final Decisions",
            format_bullet_list(decisions, "_(no explicit decisions recorded)_"),
            "",
            "## Rejected Alternatives & Evidence",
            format_bullet_list(rejected, "_(no rejected alternatives recorded)_"),
        ]
    )
    if ledger.get("verified_facts"):
        lines.extend(
            [
                "",
                "### Supporting Verified Facts",
                format_bullet_list(ledger["verified_facts"]),
            ]
        )

    lines.extend(
        [
            "",
            "## Affected Scope",
            format_bullet_list(scope, "_(to be confirmed at implementation time)_"),
            "",
            "## Verification Criteria",
            format_bullet_list(verify_items),
            "",
        ]
    )
    return "\n".join(lines)


def cmd_resolve(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    with ledger_lock(rt_dir):
        return _cmd_resolve_locked(args, rt_dir)


def _cmd_resolve_locked(args: argparse.Namespace, rt_dir: Path) -> int:
    ledger = load_ledger(rt_dir)

    if args.parent_conversation_id is not None:
        ledger["parent_conversation_id"] = args.parent_conversation_id.strip() or None
    if args.decisions:
        ledger["locked_decisions"] = append_unique(ledger.get("locked_decisions") or [], args.decisions)
    if args.rejected:
        ledger["rejected_alternatives"] = append_unique(
            ledger.get("rejected_alternatives") or [], args.rejected
        )
    if args.scope:
        ledger["affected_scope"] = append_unique(ledger.get("affected_scope") or [], args.scope)
    if args.verify:
        ledger["verification_criteria"] = append_unique(
            ledger.get("verification_criteria") or [], args.verify
        )

    brief_path = rt_dir / "resolution_brief.md"
    ledger["status"] = "resolved"
    ledger["resolution_brief_path"] = str(brief_path)
    ledger["updated_at"] = utc_now_iso()

    brief_md = render_resolution_brief(
        ledger=ledger,
        brief_path=brief_path,
        summary=args.summary,
    )
    atomic_write_text(brief_path, brief_md)
    if args.out:
        atomic_write_text(Path(args.out).expanduser().resolve(), brief_md)

    save_ledger(rt_dir, ledger)

    parent_id = ledger.get("parent_conversation_id")
    return_link = (
        f"[Return to Parent Conversation](conversation://{parent_id})"
        if parent_id
        else None
    )
    q_codex = shlex.quote(str(CODEX_RUN_PATH))
    q_brief = shlex.quote(str(brief_path))
    exec_cmd = (
        f"Execute the settled Resolution Brief at {brief_path} "
        f"and verify the diff in a --fresh Codex Thread via `python3 {q_codex} adversarial-review --fresh --spec {q_brief} --base <base-branch>`."
    )

    if args.json:
        payload: dict[str, Any] = {
            "status": "resolved",
            "roundtable_id": ledger["roundtable_id"],
            "resolution_brief": str(brief_path),
            "execution_command": exec_cmd,
        }
        if parent_id:
            payload["parent_conversation_id"] = parent_id
            payload["return_link"] = return_link
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print("status: resolved")
    print(f"roundtable_id: {ledger['roundtable_id']}")
    print(f"resolution_brief: {brief_path}")
    if return_link:
        print(f"return_link: {return_link}")
    print(f"execution_command: {exec_cmd}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--cache-dir",
        dest="sub_cache_dir",
        default=None,
        help="Override cache root (default: $CODEX_DELEGATE_CACHE_DIR or ~/.cache/codex-delegate)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit JSON output on stdout",
    )

    parser = argparse.ArgumentParser(
        prog="roundtable_ctl.py",
        description="Manage Three-Bucket Roundtable Ledgers, dedicated Conversation spawning, and Resolution Briefs.",
    )
    parser.add_argument(
        "--cache-dir",
        dest="top_cache_dir",
        default=None,
        help="Override cache root (default: $CODEX_DELEGATE_CACHE_DIR or ~/.cache/codex-delegate)",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    p_init = subparsers.add_parser("init", parents=[common], help="Initialize a new Roundtable Ledger")
    p_init.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_init.add_argument("--topic", "-t", default="General Roundtable")
    p_init.add_argument("--conversation-id", default=None)
    p_init.add_argument("--parent-conversation-id", default=None)
    p_init.add_argument("--codex-thread-id", default=None)
    p_init.add_argument("--token-threshold", type=int, default=DEFAULT_TOKEN_THRESHOLD)
    p_init.add_argument("--force", action="store_true", default=False)
    p_init.set_defaults(handler=cmd_init)

    p_show = subparsers.add_parser("show", parents=[common], help="Show compact Roundtable Ledger state")
    p_show.add_argument("roundtable_id_pos", nargs="?", default=None)
    p_show.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_show.add_argument("--conversation-id", default=None)
    p_show.set_defaults(handler=cmd_show)

    p_update = subparsers.add_parser("update", parents=[common], help="Update Roundtable Ledger buckets and metadata")
    p_update.add_argument("roundtable_id_pos", nargs="?", default=None)
    p_update.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_update.add_argument("--topic", default=None)
    p_update.add_argument("--new-topic", nargs="?", const=True, default=None)
    p_update.add_argument("--conversation-id", default=None)
    p_update.add_argument("--parent-conversation-id", default=None)
    p_update.add_argument("--codex-thread-id", default=None)
    p_update.add_argument("--rotated", "--reset-tokens", dest="rotated", action="store_true", default=False)
    p_update.add_argument("--increment-round", action="store_true", default=False)
    p_update.add_argument("--round", type=int, default=None)
    p_update.add_argument("--add-input-tokens", type=int, default=None)
    p_update.add_argument("--input-tokens", type=int, default=None)
    p_update.add_argument("--token-threshold", type=int, default=None)
    p_update.add_argument("--add-fact", "--verified-fact", "--add-verified-fact", dest="add_facts", action="append", default=None)
    p_update.add_argument("--set-facts", nargs="*", default=None)
    p_update.add_argument("--clear-facts", action="store_true", default=False)
    p_update.add_argument("--add-claim", "--falsifiable-claim", "--add-falsifiable-claim", dest="add_claims", action="append", default=None)
    p_update.add_argument("--set-claims", nargs="*", default=None)
    p_update.add_argument("--clear-claims", action="store_true", default=False)
    p_update.add_argument("--add-tradeoff", "--normative-tradeoff", "--add-normative-tradeoff", dest="add_tradeoffs", action="append", default=None)
    p_update.add_argument("--set-tradeoffs", nargs="*", default=None)
    p_update.add_argument("--clear-tradeoffs", action="store_true", default=False)
    p_update.add_argument("--add-decision", "--locked-decision", "--add-locked-decision", dest="add_decisions", action="append", default=None)
    p_update.add_argument("--set-decisions", nargs="*", default=None)
    p_update.add_argument("--clear-decisions", action="store_true", default=False)
    p_update.set_defaults(handler=cmd_update)

    p_rotate = subparsers.add_parser(
        "rotate-check",
        parents=[common],
        help="Check whether --fresh Codex Thread rotation is recommended and emit compact seed summary",
    )
    p_rotate.add_argument("roundtable_id_pos", nargs="?", default=None)
    p_rotate.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_rotate.add_argument("--new-topic", nargs="?", const=True, default=None)
    p_rotate.add_argument("--token-threshold", type=int, default=None)
    p_rotate.set_defaults(handler=cmd_rotate_check)

    p_spawn = subparsers.add_parser(
        "spawn",
        parents=[common],
        help="Write Handoff Brief and spawn a dedicated Roundtable Conversation via ConversationService",
    )
    p_spawn.add_argument("roundtable_id_pos", nargs="?", default=None)
    p_spawn.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_spawn.add_argument("--topic", "-t", default=None)
    p_spawn.add_argument("--title", default=None)
    p_spawn.add_argument("--question", "--context", dest="question", default=None)
    p_spawn.add_argument("--context-file", default=None)
    p_spawn.add_argument("--evidence", "--path", dest="evidence", action="append", default=None)
    p_spawn.add_argument("--scope", action="append", default=None)
    p_spawn.add_argument("--parent-conversation-id", default=None)
    p_spawn.add_argument("--project-id", default=None)
    p_spawn.add_argument("--model", default="pro")
    p_spawn.add_argument("--tag", dest="tags", action="append", default=None)
    p_spawn.add_argument("--brief-out", default=None)
    p_spawn.add_argument("--timeout", type=float, default=10.0)
    p_spawn.set_defaults(handler=cmd_spawn)

    p_resolve = subparsers.add_parser(
        "resolve",
        parents=[common],
        help="Generate Resolution Brief and emit parent Conversation return link + execution command",
    )
    p_resolve.add_argument("roundtable_id_pos", nargs="?", default=None)
    p_resolve.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None)
    p_resolve.add_argument("--decision", "--final-decision", dest="decisions", action="append", default=None)
    p_resolve.add_argument("--rejected", "--rejected-alternative", dest="rejected", action="append", default=None)
    p_resolve.add_argument("--scope", "--affected-scope", dest="scope", action="append", default=None)
    p_resolve.add_argument("--verify", "--verification", "--verification-criterion", dest="verify", action="append", default=None)
    p_resolve.add_argument("--summary", default=None)
    p_resolve.add_argument("--parent-conversation-id", default=None)
    p_resolve.add_argument("--out", default=None)
    p_resolve.set_defaults(handler=cmd_resolve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cli_cache_dir = getattr(args, "sub_cache_dir", None) or getattr(args, "top_cache_dir", None)
    cache_root = resolve_cache_root(cli_cache_dir)
    try:
        return int(args.handler(args, cache_root))
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
