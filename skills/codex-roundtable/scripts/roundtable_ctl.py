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
import http.client
import json
import os
import re
import shlex
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Literal

RoundtableStatus = Literal["active", "resolved"]
ArtifactLang = Literal["en", "zh"]

DEFAULT_TOKEN_THRESHOLD = 1_000_000
DEFAULT_CONTEXT_UTILIZATION_THRESHOLD = 0.70
VALID_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
KEYED_ITEM_RE = re.compile(
    r"^(?:(?:\[(?:Grounded|Hypothesis)\s*:[^\]]*\])\s*)*"
    r"(?:\[([A-Za-z]{1,4}\d+(?:\.\d+)?)\]|([A-Za-z]{1,4}\d+(?:\.\d+)?)\s*[:：])\s*",
    flags=re.IGNORECASE,
)
SELF_SCRIPT_PATH = Path(__file__).resolve()
CODEX_RUN_PATH = SELF_SCRIPT_PATH.parents[2] / "codex-delegate" / "scripts" / "codex_run.py"


def normalize_language(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if not cleaned or cleaned == "auto":
        return None
    if cleaned in ("zh", "zh-cn", "zh_cn", "zh-hans", "zh-tw", "chinese"):
        return "zh"
    if cleaned in ("en", "en-us", "en_us", "english"):
        return "en"
    raise ValueError(f"Unsupported --lang {raw!r}: choose 'auto', 'en', or 'zh'.")


def detect_language_from_texts(*texts: Any) -> str:
    for item in texts:
        if isinstance(item, str) and CJK_RE.search(item):
            return "zh"
    return "en"


def resolve_ledger_language(ledger: dict[str, Any], explicit: str | None = None, *extra_texts: Any) -> str:
    norm = normalize_language(explicit)
    if norm is not None:
        ledger["language"] = norm
        ledger["language_explicit"] = True
        return norm
    if ledger.get("language_explicit") and ledger.get("language") in ("en", "zh"):
        return str(ledger["language"])
    if ledger.get("language") == "zh":
        return "zh"
    candidates: list[Any] = [
        ledger.get("topic"),
        ledger.get("core_question"),
        ledger.get("resolution_summary"),
        *(ledger.get("verified_facts") or []),
        *(ledger.get("falsifiable_claims") or []),
        *(ledger.get("normative_tradeoffs") or []),
        *(ledger.get("locked_decisions") or []),
        *(ledger.get("scope_guardrails") or []),
        *extra_texts,
    ]
    detected = detect_language_from_texts(*candidates)
    ledger["language"] = detected
    return detected


def _extract_item_key(text: str) -> str | None:
    m = KEYED_ITEM_RE.match(text.strip())
    if not m:
        return None
    token = m.group(1) or m.group(2)
    return token.upper() if token else None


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
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            os.chmod(tmp_name, 0o600)
            tmp_file.write(content)
        os.replace(tmp_name, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)


def format_bullet_list(items: list[str], empty_label: str = "_(none yet)_") -> str:
    if not items:
        return empty_label
    return "\n".join(f"- {item}" for item in items)


def render_ledger_markdown(ledger: dict[str, Any]) -> str:
    is_zh = ledger.get("language") == "zh"
    reasons = ", ".join(ledger.get("rotate_reasons") or []) or ("无" if is_zh else "none")
    ctx_tokens = ledger.get("context_tokens")
    ctx_window = ledger.get("context_window")
    empty_label = "_（暂无）_" if is_zh else "_(none yet)_"
    open_tradeoff_empty = (
        ("_（已全部结案）_" if is_zh else "_(all resolved)_")
        if ledger.get("status") == "resolved"
        else empty_label
    )

    if is_zh:
        lines = [
            f"# 圆桌台账 (Roundtable Ledger): {ledger['roundtable_id']}",
            "",
            f"- **议题**: {ledger['topic']}",
            f"- **状态**: {ledger['status']}",
            f"- **当前会话 ID (Conversation ID)**: {ledger.get('conversation_id') or 'none'}",
            f"- **父会话 ID (Parent Conversation ID)**: {ledger.get('parent_conversation_id') or 'none'}",
            f"- **活跃 Codex Thread ID**: {ledger.get('codex_thread_id') or 'none'}",
            f"- **轮次**: {ledger.get('round_count', 0)}",
            f"- **累计净输入 Token**: {ledger.get('cumulative_input_tokens', 0)} / {ledger.get('token_threshold', DEFAULT_TOKEN_THRESHOLD)}",
        ]
        if isinstance(ctx_tokens, int) and isinstance(ctx_window, int) and ctx_window > 0:
            pct = (ctx_tokens / ctx_window) * 100.0
            lines.append(f"- **上下文占用**: {ctx_tokens} / {ctx_window} ({pct:.1f}%)")
        lines.extend(
            [
                f"- **建议轮换线程**: {'是' if ledger.get('rotate_recommended') else '否'} ({reasons})",
                f"- **更新时间**: {ledger.get('updated_at', '')}",
                "",
            ]
        )
        if (ledger.get("core_question") or "").strip():
            lines.extend(["## 核心问题", str(ledger["core_question"]).strip(), ""])
        if ledger.get("scope_guardrails"):
            lines.extend(["## 范围与硬性约束", format_bullet_list(ledger["scope_guardrails"], empty_label), ""])
        if ledger.get("affected_scope"):
            lines.extend(["## 影响范围", format_bullet_list(ledger["affected_scope"], empty_label), ""])
        if ledger.get("verification_criteria"):
            lines.extend(["## 验收标准", format_bullet_list(ledger["verification_criteria"], empty_label), ""])
        lines.extend(
            [
                "## 1. 已核实事实",
                format_bullet_list(ledger.get("verified_facts") or [], empty_label),
                "",
                "## 2. 可证伪技术判断",
                format_bullet_list(ledger.get("falsifiable_claims") or [], empty_label),
                "",
                "## 3. 价值权衡与已锁定决议",
                "### 未决权衡项",
                format_bullet_list(ledger.get("normative_tradeoffs") or [], open_tradeoff_empty),
                "",
            ]
        )
        if ledger.get("resolved_tradeoffs"):
            lines.extend(
                [
                    "### 已结案权衡项",
                    format_bullet_list(ledger["resolved_tradeoffs"], empty_label),
                    "",
                ]
            )
        lines.extend(
            [
                "### 已锁定决议",
                format_bullet_list(ledger.get("locked_decisions") or [], empty_label),
                "",
            ]
        )
        return "\n".join(lines)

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
    ]
    if isinstance(ctx_tokens, int) and isinstance(ctx_window, int) and ctx_window > 0:
        pct = (ctx_tokens / ctx_window) * 100.0
        lines.append(f"- **Context Occupancy**: {ctx_tokens} / {ctx_window} ({pct:.1f}%)")
    lines.extend(
        [
            f"- **Rotate Recommended**: {'yes' if ledger.get('rotate_recommended') else 'no'} ({reasons})",
            f"- **Updated At**: {ledger.get('updated_at', '')}",
            "",
        ]
    )
    if (ledger.get("core_question") or "").strip():
        lines.extend(["## Core Question", str(ledger["core_question"]).strip(), ""])
    if ledger.get("scope_guardrails"):
        lines.extend(["## Scope & Hard Guardrails", format_bullet_list(ledger["scope_guardrails"], empty_label), ""])
    if ledger.get("affected_scope"):
        lines.extend(["## Affected Scope", format_bullet_list(ledger["affected_scope"], empty_label), ""])
    if ledger.get("verification_criteria"):
        lines.extend(["## Verification Criteria", format_bullet_list(ledger["verification_criteria"], empty_label), ""])
    lines.extend(
        [
            "## 1. Verified Facts",
            format_bullet_list(ledger.get("verified_facts") or [], empty_label),
            "",
            "## 2. Falsifiable Technical Claims",
            format_bullet_list(ledger.get("falsifiable_claims") or [], empty_label),
            "",
            "## 3. Normative Trade-offs & Locked Decisions",
            "### Open Normative Trade-offs",
            format_bullet_list(ledger.get("normative_tradeoffs") or [], open_tradeoff_empty),
            "",
        ]
    )
    if ledger.get("resolved_tradeoffs"):
        lines.extend(
            [
                "### Resolved Trade-offs",
                format_bullet_list(ledger["resolved_tradeoffs"], empty_label),
                "",
            ]
        )
    lines.extend(
        [
            "### Locked Decisions",
            format_bullet_list(ledger.get("locked_decisions") or [], empty_label),
            "",
        ]
    )
    return "\n".join(lines)


@contextlib.contextmanager
def ledger_lock(rt_dir: Path):
    cache_root_dir = rt_dir.parent.parent
    try:
        cache_root_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError:
        pass
    else:
        cache_root_dir.chmod(0o700)
    for directory in (rt_dir.parent, rt_dir):
        if directory.is_symlink():
            raise OSError(f"Refusing to traverse symlinked roundtable state directory: {directory}")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    lock_file = rt_dir / ".ledger.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock_file, flags, 0o600), "rb+") as lf:
        if fcntl is not None:
            os.fchmod(lf.fileno(), 0o600)
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        else:  # pragma: no cover - non-POSIX fallback
            lock_file.chmod(0o600)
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
    language: str | None = None,
    core_question: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    norm_lang = normalize_language(language)
    resolved_lang = norm_lang if norm_lang is not None else detect_language_from_texts(topic, core_question)
    return {
        "roundtable_id": roundtable_id,
        "ledger_generation": uuid.uuid4().hex[:12],
        "topic": topic,
        "language": resolved_lang,
        "language_explicit": norm_lang is not None,
        "core_question": (core_question or "").strip() or None,
        "status": "active",
        "created_at": now,
        "updated_at": now,
        "parent_conversation_id": parent_conversation_id or None,
        "origin_parent_conversation_id": None,
        "standalone": False,
        "conversation_id": conversation_id or None,
        "conversation_id_aliases": [],
        "codex_thread_id": codex_thread_id or None,
        "previous_codex_thread_ids": [],
        "round_count": 0,
        "cumulative_input_tokens": 0,
        "lifetime_input_tokens": 0,
        "lifetime_billed_input_tokens": 0,
        "token_threshold": token_threshold,
        "context_tokens": None,
        "context_window": None,
        "context_utilization_threshold": DEFAULT_CONTEXT_UTILIZATION_THRESHOLD,
        "pending_topic_shift": None,
        "rotate_recommended": False,
        "rotate_reasons": [],
        "verified_facts": [],
        "falsifiable_claims": [],
        "normative_tradeoffs": [],
        "resolved_tradeoffs": [],
        "locked_decisions": [],
        "rejected_alternatives": [],
        "scope_guardrails": [],
        "affected_scope": [],
        "verification_criteria": [],
        "resolution_summary": None,
        "review_base": None,
        "review_files": [],
        "handoff_brief_path": None,
        "resolution_brief_path": None,
    }


def sync_conversation_id(ledger: dict[str, Any], explicit_conv: str | None = None) -> bool:
    current = ledger.get("conversation_id")
    aliases = list(ledger.get("conversation_id_aliases") or [])

    if explicit_conv is not None:
        cleaned = explicit_conv.strip() or None
        if cleaned == current:
            return False
        if current and current not in aliases:
            aliases.append(current)
        ledger["conversation_id_aliases"] = aliases
        ledger["conversation_id"] = cleaned
        return True

    env_conv = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    if not env_conv:
        return False
    if env_conv in (ledger.get("parent_conversation_id"), ledger.get("origin_parent_conversation_id")):
        return False
    if env_conv == current or env_conv in aliases:
        return False
    if current and current not in aliases:
        aliases.append(current)
    ledger["conversation_id_aliases"] = aliases
    ledger["conversation_id"] = env_conv
    return True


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
                if data.get("conversation_id") == conv_id or conv_id in (data.get("conversation_id_aliases") or []):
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


def upsert_unique(existing: list[str], additions: list[str] | None) -> list[str]:
    result = list(existing)
    for raw in additions or []:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = _extract_item_key(cleaned)
        if key is not None:
            replaced = False
            deduped: list[str] = []
            for item in result:
                if _extract_item_key(item) == key:
                    if not replaced:
                        deduped.append(cleaned)
                        replaced = True
                else:
                    deduped.append(item)
            if not replaced:
                deduped.append(cleaned)
            result = deduped
        elif cleaned not in result:
            result.append(cleaned)
    return result


def clean_items(items: list[str] | None) -> list[str]:
    return upsert_unique([], items)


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
    ctx_tokens = ledger.get("context_tokens")
    ctx_window = ledger.get("context_window")
    ctx_util_threshold = float(
        ledger.get("context_utilization_threshold") or DEFAULT_CONTEXT_UTILIZATION_THRESHOLD
    )
    reasons: list[str] = []
    if (
        isinstance(ctx_tokens, int)
        and isinstance(ctx_window, int)
        and ctx_window > 0
    ):
        util = ctx_tokens / ctx_window
        if util >= ctx_util_threshold:
            reasons.append(
                f"context_utilization {ctx_tokens}/{ctx_window} ({util * 100:.1f}%) >= {ctx_util_threshold * 100:.0f}%"
            )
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
    is_zh = ledger.get("language") == "zh"
    empty_label = "_（暂无）_" if is_zh else "_(none yet)_"
    core_question = (ledger.get("core_question") or "").strip()
    guardrails = list(ledger.get("scope_guardrails") or [])
    affected_scope = list(ledger.get("affected_scope") or [])
    verify_items = list(ledger.get("verification_criteria") or [])

    if is_zh:
        lines = [
            f"# 全新 Codex Thread 轮换种子摘要 ({ledger['roundtable_id']})",
            "",
            f"- **当前议题**: {effective_topic}",
            f"- **已完成轮次**: {ledger.get('round_count', 0)}",
            "- **参与角色与输出要求**: 你正作为本次三方会谈的 Codex 参与方直接作答。请使用中文与仓库既定准确术语，直接查证一手源码与只读脚本并附上精确 `file:line` 或实测数据；无需迎合科普文风（前台负责面向用户的人话重构），未查清的缺口请直接标明而非死循环；严禁调用 `agy`、`antigravity` 或嵌套 `codex` CLI。",
            "",
        ]
        if core_question:
            lines.extend(["## 核心问题", core_question, ""])
        if guardrails:
            lines.extend(["## 范围与硬性约束（不可越界）", format_bullet_list(guardrails, empty_label), ""])
        if affected_scope:
            lines.extend(["## 影响范围", format_bullet_list(affected_scope, empty_label), ""])
        if verify_items:
            lines.extend(["## 验收条件", format_bullet_list(verify_items, empty_label), ""])
        lines.extend(
            [
                "## 已核实事实（基准真值）",
                format_bullet_list(ledger.get("verified_facts") or [], empty_label),
                "",
                "## 待证伪技术判断",
                format_bullet_list(ledger.get("falsifiable_claims") or [], empty_label),
                "",
                "## 未决价值权衡",
                format_bullet_list(ledger.get("normative_tradeoffs") or [], empty_label),
                "",
                "## 已锁定决议（无新证据不推翻）",
                format_bullet_list(ledger.get("locked_decisions") or [], empty_label),
            ]
        )
        return "\n".join(lines)

    lines = [
        f"# Fresh Codex Thread Seed Summary ({ledger['roundtable_id']})",
        "",
        f"- **Active Topic**: {effective_topic}",
        f"- **Prior Rounds Completed**: {ledger.get('round_count', 0)}",
        "- **Peer Role & Precision**: You are answering directly as the Codex peer in this roundtable. Match the user's language using established repository terminology, cite exact `file:line` or read-only measurements, report remaining gaps explicitly rather than looping (foreground handles plain-language human synthesis), and do not invoke `agy`, `antigravity`, or nested `codex` CLIs.",
        "",
    ]
    if core_question:
        lines.extend(["## Core Question", core_question, ""])
    if guardrails:
        lines.extend(["## Scope & Hard Guardrails", format_bullet_list(guardrails, empty_label), ""])
    if affected_scope:
        lines.extend(["## Affected Scope", format_bullet_list(affected_scope, empty_label), ""])
    if verify_items:
        lines.extend(["## Verification Criteria", format_bullet_list(verify_items, empty_label), ""])
    lines.extend(
        [
            "## Verified Facts (Ground Truth)",
            format_bullet_list(ledger.get("verified_facts") or [], empty_label),
            "",
            "## Open Falsifiable Technical Claims",
            format_bullet_list(ledger.get("falsifiable_claims") or [], empty_label),
            "",
            "## Open Normative Trade-offs",
            format_bullet_list(ledger.get("normative_tradeoffs") or [], empty_label),
            "",
            "## Locked Decisions (Do Not Re-litigate Without New Evidence)",
            format_bullet_list(ledger.get("locked_decisions") or [], empty_label),
        ]
    )
    return "\n".join(lines)


def cmd_init(args: argparse.Namespace, cache_root: Path) -> int:
    if args.token_threshold <= 0:
        raise ValueError("--token-threshold must be > 0")
    topic = (args.topic or "General Roundtable").strip() or "General Roundtable"
    rt_id = (
        validate_roundtable_id(args.roundtable_id)
        if args.roundtable_id
        else generate_roundtable_id(topic)
    )
    rt_dir = cache_root / "roundtables" / rt_id
    with ledger_lock(rt_dir):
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
            language=getattr(args, "lang", None),
            core_question=getattr(args, "question", None),
        )
        if getattr(args, "scope", None):
            ledger["scope_guardrails"] = upsert_unique([], args.scope)
        if getattr(args, "verify", None):
            ledger["verification_criteria"] = upsert_unique([], args.verify)
        resolve_ledger_language(ledger, getattr(args, "lang", None))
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
    expected_gen = (getattr(args, "expected_generation", None) or "").strip() or None
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id, fallback_conv_id=explicit_conv)
    preview_ledger: dict[str, Any] | None = None
    if expected_gen:
        preview_ledger = load_ledger(rt_dir)
        if preview_ledger.get("ledger_generation") != expected_gen:
            print(
                f"Error: Roundtable ledger {preview_ledger['roundtable_id']!r} was reset to a newer generation "
                f"({preview_ledger.get('ledger_generation') or 'none'} != {expected_gen}); refusing to rebind conversation_id.",
                file=sys.stderr,
            )
            return 1
    if explicit_conv:
        with ledger_lock(rt_dir):
            ledger = load_ledger(rt_dir)
            if expected_gen and ledger.get("ledger_generation") != expected_gen:
                print(
                    f"Error: Roundtable ledger {ledger['roundtable_id']!r} was reset to a newer generation "
                    f"({ledger.get('ledger_generation') or 'none'} != {expected_gen}); refusing to rebind conversation_id.",
                    file=sys.stderr,
                )
                return 1
            if sync_conversation_id(ledger, explicit_conv):
                save_ledger(rt_dir, ledger)
    else:
        ledger = preview_ledger if preview_ledger is not None else load_ledger(rt_dir)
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
        if ledger.get("status") != "resolved":
            print(f"resolution_brief (stale - reopened): {ledger['resolution_brief_path']}")
        else:
            print(f"resolution_brief: {ledger['resolution_brief_path']}")
    return 0


def cmd_update(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    with ledger_lock(rt_dir):
        return _cmd_update_locked(args, rt_dir)


def _cmd_update_locked(args: argparse.Namespace, rt_dir: Path) -> int:
    ledger = load_ledger(rt_dir)

    if ledger.get("status") == "resolved":
        if getattr(args, "reopen", False):
            ledger["status"] = "active"
        else:
            raise ValueError(
                "Roundtable ledger is already resolved; run 'reopen' or pass --reopen before updating."
            )

    if args.token_threshold is not None:
        if args.token_threshold <= 0:
            raise ValueError("--token-threshold must be > 0")
        ledger["token_threshold"] = args.token_threshold

    token_update_flags = sum(
        flag is not None for flag in (args.input_tokens, args.add_input_tokens, args.add_net_input_tokens)
    )
    if token_update_flags > 1:
        raise ValueError("Cannot combine --input-tokens, --add-input-tokens, and --add-net-input-tokens.")
    if args.input_tokens is not None and args.input_tokens < 0:
        raise ValueError("--input-tokens must be >= 0")
    if args.add_input_tokens is not None and args.add_input_tokens < 0:
        raise ValueError("--add-input-tokens must be >= 0")
    if args.add_net_input_tokens is not None and args.add_net_input_tokens < 0:
        raise ValueError("--add-net-input-tokens must be >= 0")
    if args.add_billed_input_tokens is not None and args.add_billed_input_tokens < 0:
        raise ValueError("--add-billed-input-tokens must be >= 0")
    if args.context_tokens is not None and args.context_tokens < 0:
        raise ValueError("--context-tokens must be >= 0")
    if args.context_window is not None and args.context_window <= 0:
        raise ValueError("--context-window must be > 0")
    if args.context_utilization_threshold is not None and not (0.0 < args.context_utilization_threshold <= 1.0):
        raise ValueError("--context-utilization-threshold must be in (0, 1].")

    if args.topic:
        ledger["topic"] = args.topic.strip()
    if args.parent_conversation_id is not None:
        new_parent = args.parent_conversation_id.strip() or None
        if new_parent is None and ledger.get("parent_conversation_id") and not ledger.get("origin_parent_conversation_id"):
            ledger["origin_parent_conversation_id"] = ledger["parent_conversation_id"]
        ledger["parent_conversation_id"] = new_parent
    sync_conversation_id(ledger, args.conversation_id)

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
        ledger["context_tokens"] = None
        ledger["pending_topic_shift"] = None

    if args.input_tokens is not None:
        prev_cum = int(ledger.get("cumulative_input_tokens") or 0)
        delta = max(0, args.input_tokens - prev_cum)
        ledger["cumulative_input_tokens"] = args.input_tokens
        ledger["lifetime_input_tokens"] = int(ledger.get("lifetime_input_tokens") or 0) + delta

    if args.add_input_tokens is not None:
        ledger["cumulative_input_tokens"] = int(ledger.get("cumulative_input_tokens") or 0) + args.add_input_tokens
        ledger["lifetime_input_tokens"] = int(ledger.get("lifetime_input_tokens") or 0) + args.add_input_tokens

    if args.add_net_input_tokens is not None:
        ledger["cumulative_input_tokens"] = int(ledger.get("cumulative_input_tokens") or 0) + args.add_net_input_tokens
        ledger["lifetime_input_tokens"] = int(ledger.get("lifetime_input_tokens") or 0) + args.add_net_input_tokens

    if args.add_billed_input_tokens is not None:
        ledger["lifetime_billed_input_tokens"] = (
            int(ledger.get("lifetime_billed_input_tokens") or 0) + args.add_billed_input_tokens
        )

    if args.context_tokens is not None:
        ledger["context_tokens"] = args.context_tokens
    if args.context_window is not None:
        ledger["context_window"] = args.context_window
    if args.context_utilization_threshold is not None:
        ledger["context_utilization_threshold"] = args.context_utilization_threshold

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
        ledger["verified_facts"] = upsert_unique(ledger.get("verified_facts") or [], args.add_facts)

    # Bucket 2: Falsifiable Technical Claims
    if args.clear_claims:
        ledger["falsifiable_claims"] = []
    if args.set_claims is not None:
        ledger["falsifiable_claims"] = clean_items(args.set_claims)
    if args.add_claims:
        ledger["falsifiable_claims"] = upsert_unique(ledger.get("falsifiable_claims") or [], args.add_claims)

    # Bucket 3a: Normative Trade-offs
    if args.clear_tradeoffs:
        ledger["normative_tradeoffs"] = []
    if args.set_tradeoffs is not None:
        ledger["normative_tradeoffs"] = clean_items(args.set_tradeoffs)
    if args.add_tradeoffs:
        ledger["normative_tradeoffs"] = upsert_unique(ledger.get("normative_tradeoffs") or [], args.add_tradeoffs)

    # Bucket 3b: Locked Decisions
    if args.clear_decisions:
        ledger["locked_decisions"] = []
    if args.set_decisions is not None:
        ledger["locked_decisions"] = clean_items(args.set_decisions)
    if args.add_decisions:
        ledger["locked_decisions"] = upsert_unique(ledger.get("locked_decisions") or [], args.add_decisions)

    # Boundaries & context preserved across thread rotation
    if getattr(args, "question", None) is not None:
        ledger["core_question"] = args.question.strip() or None
    if getattr(args, "set_scope", None) is not None:
        ledger["affected_scope"] = clean_items(args.set_scope)
    if getattr(args, "add_scope", None):
        ledger["affected_scope"] = upsert_unique(ledger.get("affected_scope") or [], args.add_scope)
    if getattr(args, "add_guardrails", None):
        ledger["scope_guardrails"] = upsert_unique(ledger.get("scope_guardrails") or [], args.add_guardrails)
    if getattr(args, "set_verify", None) is not None:
        ledger["verification_criteria"] = clean_items(args.set_verify)
    if getattr(args, "add_verify", None):
        ledger["verification_criteria"] = upsert_unique(ledger.get("verification_criteria") or [], args.add_verify)

    resolve_ledger_language(ledger, getattr(args, "lang", None))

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
        print("action: Start a --fresh Codex Thread via codex_run.py start --fresh seeded with the summary below, then run update --rotated --codex-thread-id <new-id>.")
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
    is_zh = ledger.get("language") == "zh"
    q_self = shlex.quote(str(SELF_SCRIPT_PATH))
    q_codex = shlex.quote(str(CODEX_RUN_PATH))
    q_rt = shlex.quote(ledger["roundtable_id"])
    cache_flag = f" --cache-dir {shlex.quote(str(cache_root))}" if custom_cache else ""
    gen_flag = (
        f" --expected-generation {shlex.quote(str(ledger['ledger_generation']))}"
        if ledger.get("ledger_generation")
        else ""
    )
    combined_evidence = upsert_unique(ledger.get("verified_facts") or [], evidence_items)

    if is_zh:
        default_scope = [
            "严格只读讨论：在决议定稿并收到用户单独的执行指令前，不得修改仓库文件、提交算力任务或触碰封存数据集。",
        ]
        effective_scope = upsert_unique(default_scope, upsert_unique(ledger.get("scope_guardrails") or [], scope_items))
        lines = [
            f"# 圆桌交接简报 (Handoff Brief): {ledger['topic']}",
            "",
            f"- **圆桌 ID**: `{ledger['roundtable_id']}`",
            f"- **父会话 ID**: `{parent_id}`",
            f"- **缓存根目录**: `{cache_root}`",
            f"- **台账 JSON**: `{cache_root / 'roundtables' / ledger['roundtable_id'] / 'ledger.json'}`",
            "",
            "## 核心问题与背景",
            question.strip() if question.strip() else ledger["topic"],
            "",
            "## 一手证据与文件线索",
            format_bullet_list(combined_evidence, "_（直接查阅仓库一手源码与日志）_"),
            "",
            "## 范围与只读护栏",
            format_bullet_list(effective_scope),
            "",
            "## 协议启动步骤",
            "1. 激活 `codex-roundtable` 技能，全程使用中文编写 `Neutral Brief`、`Roundtable Ledger` 与面向用户的平实人话综合分析。",
            f'2. 恢复台账状态并绑定当前 Conversation：`python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"{gen_flag}`',
            f"3. 将首轮问题整理为无偏 `Neutral Brief`（声明 Codex 单方角色：直接使用中文和准确仓库术语基于一手证据作答、明确报告未查清缺口而非死循环、严禁调用 `agy`、`antigravity` 或嵌套 `codex` CLI），后台运行 `python3 {q_codex} start --fresh --cwd <repo_root> --prompt-file <neutral_brief.md>` 并同时独立查证源码（跨 ≥3 模块的复杂议题拆分为 2-3 个互不重叠子问题，Antigravity 侧派发限 8-12 步的只读 `research` 子智能体并行取证，Codex 保持单 `Codex Thread`，随后最多执行 1 轮针对性缺口补查）。",
            f"4. 将 `[Grounded: ...]` / `[Hypothesis: ...]` 等机器标签留在后台台账中，面向用户先讲大白话结论与因果影响并保留原件链接；敲定后执行 `python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}{gen_flag}` 生成 `resolution_brief.md` 并回跳父会话。",
            "",
        ]
        return "\n".join(lines)

    default_scope = [
        "Strict read-only deliberation: do not edit repository files, submit compute jobs, or touch sealed splits until settled and explicitly authorized.",
    ]
    effective_scope = upsert_unique(default_scope, upsert_unique(ledger.get("scope_guardrails") or [], scope_items))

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
        "1. Activate the `codex-roundtable` skill and match the user's active conversation language across the `Neutral Brief`, `Roundtable Ledger`, and plain-language user synthesis.",
        f'2. Recover ledger state and bind this Conversation: `python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"{gen_flag}`',
        f"3. Frame Round 1 as an unbiased `Neutral Brief` (stating Codex's single-party peer role: answer directly using accurate repo terminology and exact `file:line` evidence, report remaining gaps rather than looping, and do not invoke `agy`, `antigravity`, or nested `codex` CLIs) via `python3 {q_codex} start --fresh --cwd <repo_root> --prompt-file <neutral_brief.md>` while investigating primary sources independently in parallel (for broad >= 3-module topics, decompose into 2-3 non-overlapping sub-questions across 8-12-step read-only `research` subagents on Antigravity and the single `Codex Thread`, followed by at most 1 targeted gap-fill pass).",
        f"4. Keep `[Grounded: ...]` / `[Hypothesis: ...]` tags backstage in the ledger, explain findings to the human in everyday prose, and when settled run `python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}{gen_flag}` to emit `resolution_brief.md` and return to the parent Conversation.",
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
    language: str = "en",
    ledger_generation: str | None = None,
) -> str:
    q_self = shlex.quote(str(SELF_SCRIPT_PATH))
    q_rt = shlex.quote(roundtable_id)
    cache_flag = f" --cache-dir {shlex.quote(str(cache_root))}" if custom_cache else ""
    gen_flag = f" --expected-generation {shlex.quote(ledger_generation)}" if ledger_generation else ""
    if language == "zh":
        parent_note = (
            f" 父会话：conversation://{parent_conversation_id}。"
            if parent_conversation_id
            else ""
        )
        return (
            f"启动三方会谈（`codex-roundtable`），议题：{topic}。{parent_note}\n"
            f'请先运行 `python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"{gen_flag}` 校验台账代际并挂载圆桌台账 `{roundtable_id}`，确认通过后再阅读自包含交接简报 `{brief_path}`。'
            f"严格遵守只读双盲调研、无偏 `Neutral Brief`、证据门控幕后核验与前台人话转译，定稿后运行 "
            f"`python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}{gen_flag}`。"
        )
    parent_note = (
        f" Parent Conversation: conversation://{parent_conversation_id}."
        if parent_conversation_id
        else ""
    )
    return (
        f"Run a three-way roundtable (`codex-roundtable`) on: {topic}.{parent_note}\n"
        f'First run `python3 {q_self}{cache_flag} show --roundtable-id {q_rt} --conversation-id "$ANTIGRAVITY_CONVERSATION_ID"{gen_flag}` to verify ledger generation and attach to Roundtable Ledger `{roundtable_id}`, then read the self-contained Handoff Brief at `{brief_path}`. '
        f"Follow strict read-only dual investigation with an unbiased Neutral Brief, evidence-gated "
        f"Backstage Cross-Check, plain-language human synthesis, and conclude with `python3 {q_self}{cache_flag} resolve --roundtable-id {q_rt}{gen_flag}`."
    )


def cmd_spawn(args: argparse.Namespace, cache_root: Path) -> int:
    raw_id = args.roundtable_id or args.roundtable_id_pos
    parent_conv = (
        (args.parent_conversation_id or "").strip()
        or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        or None
    )

    # Validate and read external context file before mutating or saving any ledger state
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

    if raw_id:
        rt_id = validate_roundtable_id(raw_id)
        rt_dir = cache_root / "roundtables" / rt_id
    else:
        topic_seed = (args.topic or args.title or "Three-Way Roundtable").strip()
        rt_id = generate_roundtable_id(topic_seed)
        rt_dir = cache_root / "roundtables" / rt_id

    brief_path = rt_dir / "handoff_brief.md"
    scope_clean = clean_items(args.scope)
    evidence_clean = clean_items(args.evidence)
    with ledger_lock(rt_dir):
        if raw_id and (rt_dir / "ledger.json").is_file():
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
                language=getattr(args, "lang", None),
                core_question=question_text or None,
            )

        if question_text:
            ledger["core_question"] = question_text
        if scope_clean:
            ledger["scope_guardrails"] = upsert_unique(ledger.get("scope_guardrails") or [], scope_clean)
        # Mint a fresh generation on every spawn so a superseded spawn's Conversation cannot overwrite a newer spawn.
        expected_gen = uuid.uuid4().hex[:12]
        ledger["ledger_generation"] = expected_gen
        resolve_ledger_language(ledger, getattr(args, "lang", None), question_text, *evidence_clean, *scope_clean)

        brief_content = render_handoff_brief(
            ledger=ledger,
            question=question_text,
            evidence_items=evidence_clean,
            scope_items=scope_clean,
            cache_root=cache_root,
            custom_cache=custom_cache,
        )
        if args.brief_out:
            atomic_write_text(Path(args.brief_out).expanduser().resolve(), brief_content)
        atomic_write_text(brief_path, brief_content)
        spawn_token = uuid.uuid4().hex
        ledger["handoff_brief_path"] = str(brief_path)
        ledger["pending_spawn_token"] = spawn_token
        save_ledger(rt_dir, ledger)

    title = (args.title or f"Roundtable: {ledger['topic']}").strip()
    handoff_prompt = render_handoff_prompt(
        roundtable_id=rt_id,
        topic=ledger["topic"],
        brief_path=brief_path,
        parent_conversation_id=ledger.get("parent_conversation_id"),
        cache_root=cache_root,
        custom_cache=custom_cache,
        language=str(ledger.get("language") or "en"),
        ledger_generation=expected_gen,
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
            try:
                with exc:
                    err_body = exc.read().decode("utf-8", errors="replace").strip()[:200]
                detail = f" ({err_body})" if err_body else ""
            except (http.client.HTTPException, OSError) as read_error:
                detail = f" (could not read error response: {read_error})"
            fallback_reason = f"HTTP {exc.code} from ConversationService{detail}"
        except (http.client.HTTPException, OSError, json.JSONDecodeError) as exc:
            fallback_reason = f"ConversationService unreachable or invalid response: {exc}"

    if new_conv_id:
        ledger_bound = False
        stale_ledger_reset = False
        with ledger_lock(rt_dir):
            if (rt_dir / "ledger.json").is_file():
                latest_ledger = load_ledger(rt_dir)
                if (
                    latest_ledger.get("ledger_generation") == expected_gen
                    and latest_ledger.get("pending_spawn_token") == spawn_token
                ):
                    latest_ledger.pop("pending_spawn_token", None)
                    if not latest_ledger.get("conversation_id"):
                        latest_ledger["conversation_id"] = new_conv_id
                        ledger_bound = True
                    latest_ledger["updated_at"] = utc_now_iso()
                    save_ledger(rt_dir, latest_ledger)
                    ledger = latest_ledger
                else:
                    stale_ledger_reset = True
                    ledger = latest_ledger
            else:
                ledger.pop("pending_spawn_token", None)
                ledger["conversation_id"] = new_conv_id
                ledger["updated_at"] = utc_now_iso()
                save_ledger(rt_dir, ledger)
                ledger_bound = True
        link = f"[{title}](conversation://{new_conv_id})"
        if stale_ledger_reset:
            print(
                f"Warning: Roundtable ledger {rt_id!r} was reset or replaced while CreateConversation was in flight; "
                f"skipped binding conversation {new_conv_id!r} to the newer ledger.",
                file=sys.stderr,
            )
        if args.json:
            payload_out: dict[str, Any] = {
                "spawn_mode": "rpc",
                "roundtable_id": rt_id,
                "conversation_id": new_conv_id,
                "parent_conversation_id": ledger.get("parent_conversation_id"),
                "handoff_brief": str(brief_path),
                "conversation_link": link,
                "ledger_bound": ledger_bound,
            }
            if stale_ledger_reset:
                payload_out["warning"] = "ledger was reset concurrently; skipped binding conversation_id"
            print(json.dumps(payload_out, indent=2, ensure_ascii=False))
            return 0

        print("spawn_mode: rpc")
        print(f"roundtable_id: {rt_id}")
        print(f"conversation_id: {new_conv_id}")
        print(f"parent_conversation_id: {ledger.get('parent_conversation_id') or 'none'}")
        print(f"ledger_bound: {'true' if ledger_bound else 'false'}")
        print(f"handoff_brief: {brief_path}")
        print(f"conversation_link: {link}")
        return 0

    with ledger_lock(rt_dir):
        if (rt_dir / "ledger.json").is_file():
            latest_ledger = load_ledger(rt_dir)
            if latest_ledger.get("pending_spawn_token") == spawn_token:
                latest_ledger.pop("pending_spawn_token", None)
                save_ledger(rt_dir, latest_ledger)
                ledger = latest_ledger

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


def _format_adversarial_review_cmd(ledger: dict[str, Any], brief_path: Path) -> str:
    q_codex = shlex.quote(str(CODEX_RUN_PATH))
    q_brief = shlex.quote(str(brief_path))
    review_base = ledger.get("review_base")
    review_files = [f for f in (ledger.get("review_files") or []) if isinstance(f, str) and f.strip()]
    files_part = "".join(f" --files {shlex.quote(f)}" for f in review_files)
    if isinstance(review_base, str) and review_base.strip():
        return f"python3 {q_codex} adversarial-review --fresh --spec {q_brief} --base {shlex.quote(review_base)}{files_part}"
    if review_files:
        return f"python3 {q_codex} adversarial-review --fresh --spec {q_brief} --uncommitted{files_part}"
    return f"python3 {q_codex} adversarial-review --fresh --spec {q_brief} --base <base-branch>"


def render_resolution_brief(
    *,
    ledger: dict[str, Any],
    brief_path: Path,
    summary: str | None,
) -> str:
    parent_id = ledger.get("parent_conversation_id")
    standalone = bool(ledger.get("standalone"))
    is_zh = ledger.get("language") == "zh"
    decisions = ledger.get("locked_decisions") or []
    rejected = list(ledger.get("rejected_alternatives") or [])
    claims = list(ledger.get("falsifiable_claims") or [])
    guardrails = list(ledger.get("scope_guardrails") or [])
    scope = ledger.get("affected_scope") or []
    review_cmd = _format_adversarial_review_cmd(ledger, brief_path)
    effective_summary = summary if (summary is not None and summary.strip()) else ledger.get("resolution_summary")

    if is_zh:
        mandatory_review = f"实现完成后的强制全新线程（`--fresh`）对抗式审查：`{review_cmd}`"
        verify_items = upsert_unique(ledger.get("verification_criteria") or [], [mandatory_review])
        lines = [
            f"# 决议简报 (Resolution Brief): {ledger['topic']}",
            "",
            f"- **圆桌 ID**: `{ledger['roundtable_id']}`",
            f"- **定稿时间**: `{ledger['updated_at']}`",
            f"- **当前会话 ID**: `{ledger.get('conversation_id') or 'none'}`",
            f"- **父会话 ID**: `{parent_id or 'none'}`",
            f"- **协同设计 Codex Thread ID**: `{ledger.get('codex_thread_id') or 'none'}` _（实现后审查禁止复用此线程）_",
        ]
        if parent_id and not standalone:
            lines.append(f"- **返回链接**: [返回父会话 (Return to Parent Conversation)](conversation://{parent_id})")
        lines.append("")

        if isinstance(effective_summary, str) and effective_summary.strip():
            lines.extend(["## 决议摘要", effective_summary.strip(), ""])

        lines.extend(
            [
                "## 最终锁定决议",
                format_bullet_list(decisions, "_（尚未记录显式决议）_"),
                "",
                "## 已否决方案与依据",
                format_bullet_list(rejected, "_（未记录显式否决方案）_"),
            ]
        )
        if claims:
            lines.extend(
                [
                    "",
                    "## 已评估或待核验的技术判断",
                    format_bullet_list(claims),
                ]
            )
        if ledger.get("verified_facts"):
            lines.extend(
                [
                    "",
                    "## 支撑性已核实事实",
                    format_bullet_list(ledger["verified_facts"]),
                ]
            )
        if guardrails:
            lines.extend(
                [
                    "",
                    "## 范围与硬性约束",
                    format_bullet_list(guardrails),
                ]
            )

        lines.extend(
            [
                "",
                "## 影响范围",
                format_bullet_list(scope, "_（实施阶段确认）_"),
                "",
                "## 验收标准",
                format_bullet_list(verify_items),
                "",
            ]
        )
        return "\n".join(lines)

    mandatory_review = (
        f"Mandatory post-implementation check in a brand-new `--fresh` Codex Thread: `{review_cmd}`"
    )
    verify_items = upsert_unique(ledger.get("verification_criteria") or [], [mandatory_review])

    lines = [
        f"# Resolution Brief: {ledger['topic']}",
        "",
        f"- **Roundtable ID**: `{ledger['roundtable_id']}`",
        f"- **Resolved At**: `{ledger['updated_at']}`",
        f"- **Conversation ID**: `{ledger.get('conversation_id') or 'none'}`",
        f"- **Parent Conversation ID**: `{parent_id or 'none'}`",
        f"- **Co-Design Codex Thread ID**: `{ledger.get('codex_thread_id') or 'none'}` _(do not reuse for post-implementation review)_",
    ]
    if parent_id and not standalone:
        lines.append(f"- **Return Link**: [Return to Parent Conversation](conversation://{parent_id})")
    lines.append("")

    if isinstance(effective_summary, str) and effective_summary.strip():
        lines.extend(["## Summary", effective_summary.strip(), ""])

    lines.extend(
        [
            "## Final Decisions",
            format_bullet_list(decisions, "_(no explicit decisions recorded)_"),
            "",
            "## Rejected Alternatives & Evidence",
            format_bullet_list(rejected, "_(no rejected alternatives recorded)_"),
        ]
    )
    if claims:
        lines.extend(
            [
                "",
                "## Evaluated / Open Technical Claims",
                format_bullet_list(claims),
            ]
        )
    if ledger.get("verified_facts"):
        lines.extend(
            [
                "",
                "## Supporting Verified Facts",
                format_bullet_list(ledger["verified_facts"]),
            ]
        )
    if guardrails:
        lines.extend(
            [
                "",
                "## Scope & Hard Guardrails",
                format_bullet_list(guardrails),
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


def cmd_reopen(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    with ledger_lock(rt_dir):
        ledger = load_ledger(rt_dir)
        sync_conversation_id(ledger, args.conversation_id)
        ledger["status"] = "active"
        if args.reason and args.reason.strip():
            ledger["reopen_reason"] = args.reason.strip()
        ledger["reopened_at"] = utc_now_iso()
        json_path, md_path = save_ledger(rt_dir, ledger)
    if args.json:
        print(json.dumps(ledger, indent=2, ensure_ascii=False))
        return 0
    print("status: active")
    print(f"roundtable_id: {ledger['roundtable_id']}")
    print(f"ledger_json: {json_path}")
    print(f"ledger_md: {md_path}")
    return 0


def cmd_resolve(args: argparse.Namespace, cache_root: Path) -> int:
    target_id = args.roundtable_id or args.roundtable_id_pos
    rt_dir = resolve_existing_roundtable_dir(cache_root, target_id)
    expected_gen = (getattr(args, "expected_generation", None) or "").strip() or None
    if expected_gen:
        preview = load_ledger(rt_dir)
        if preview.get("ledger_generation") != expected_gen:
            print(
                f"Error: Roundtable ledger {preview['roundtable_id']!r} was reset to a newer generation "
                f"({preview.get('ledger_generation') or 'none'} != {expected_gen}); refusing to resolve.",
                file=sys.stderr,
            )
            return 1
    with ledger_lock(rt_dir):
        return _cmd_resolve_locked(args, rt_dir)


def _cmd_resolve_locked(args: argparse.Namespace, rt_dir: Path) -> int:
    ledger = load_ledger(rt_dir)
    expected_gen = (getattr(args, "expected_generation", None) or "").strip() or None
    if expected_gen and ledger.get("ledger_generation") != expected_gen:
        print(
            f"Error: Roundtable ledger {ledger['roundtable_id']!r} was reset to a newer generation "
            f"({ledger.get('ledger_generation') or 'none'} != {expected_gen}); refusing to resolve.",
            file=sys.stderr,
        )
        return 1

    if args.parent_conversation_id is not None:
        new_parent = args.parent_conversation_id.strip() or None
        if new_parent is None and ledger.get("parent_conversation_id") and not ledger.get("origin_parent_conversation_id"):
            ledger["origin_parent_conversation_id"] = ledger["parent_conversation_id"]
        ledger["parent_conversation_id"] = new_parent
    sync_conversation_id(ledger, args.conversation_id)

    if args.standalone:
        ledger["standalone"] = True

    if args.replace_decisions:
        ledger["locked_decisions"] = clean_items(args.decisions)
    elif args.decisions:
        ledger["locked_decisions"] = upsert_unique(ledger.get("locked_decisions") or [], args.decisions)

    if args.replace_rejected:
        ledger["rejected_alternatives"] = clean_items(args.rejected)
    elif args.rejected:
        ledger["rejected_alternatives"] = upsert_unique(
            ledger.get("rejected_alternatives") or [], args.rejected
        )

    if args.replace_scope:
        ledger["affected_scope"] = clean_items(args.scope)
    elif args.scope:
        ledger["affected_scope"] = upsert_unique(ledger.get("affected_scope") or [], args.scope)

    if args.replace_verify:
        ledger["verification_criteria"] = clean_items(args.verify)
    elif args.verify:
        ledger["verification_criteria"] = upsert_unique(
            ledger.get("verification_criteria") or [], args.verify
        )

    if args.summary is not None:
        ledger["resolution_summary"] = args.summary.strip() or None
    resolve_ledger_language(ledger, getattr(args, "lang", None))
    if args.base is not None:
        ledger["review_base"] = args.base.strip() or None
    if args.files:
        ledger["review_files"] = clean_items(args.files)

    if not args.keep_open_tradeoffs and ledger.get("normative_tradeoffs"):
        ledger["resolved_tradeoffs"] = append_unique(
            ledger.get("resolved_tradeoffs") or [], ledger["normative_tradeoffs"]
        )
        ledger["normative_tradeoffs"] = []

    ledger["pending_topic_shift"] = None
    ledger["rotate_recommended"] = False
    ledger["rotate_reasons"] = []

    brief_path = rt_dir / "resolution_brief.md"
    ledger["status"] = "resolved"
    ledger["resolution_brief_path"] = str(brief_path)
    ledger["updated_at"] = utc_now_iso()

    brief_md = render_resolution_brief(
        ledger=ledger,
        brief_path=brief_path,
        summary=ledger.get("resolution_summary"),
    )
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        if out_path.is_dir():
            raise ValueError(f"--out must be a file path, not a directory: {args.out}")
        atomic_write_text(out_path, brief_md)
    atomic_write_text(brief_path, brief_md)

    save_ledger(rt_dir, ledger)

    parent_id = ledger.get("parent_conversation_id")
    standalone = bool(ledger.get("standalone"))
    return_link = (
        f"[Return to Parent Conversation](conversation://{parent_id})"
        if (parent_id and not standalone)
        else None
    )
    review_cmd = _format_adversarial_review_cmd(ledger, brief_path)
    exec_cmd = (
        f"Execute the settled Resolution Brief at {brief_path} "
        f"and verify the diff in a --fresh Codex Thread via `{review_cmd}`."
    )

    if args.json:
        payload: dict[str, Any] = {
            "status": "resolved",
            "roundtable_id": ledger["roundtable_id"],
            "conversation_id": ledger.get("conversation_id"),
            "resolution_brief": str(brief_path),
            "execution_command": exec_cmd,
        }
        if parent_id:
            payload["parent_conversation_id"] = parent_id
        if return_link:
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
        epilog=(
            "State & Rotation:\n"
            "  show / update / resolve auto-sync $ANTIGRAVITY_CONVERSATION_ID (preserving prior aliases across /compact or /btw).\n"
            "  ROTATE_RECOMMENDED triggers at >=70% context utilization (--context-tokens/--context-window), >=1,000,000 net input tokens, or --new-topic."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--cache-dir",
        dest="top_cache_dir",
        default=None,
        help="Override cache root (default: $CODEX_DELEGATE_CACHE_DIR or ~/.cache/codex-delegate)",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    p_init = subparsers.add_parser("init", parents=[common], help="Initialize a new Roundtable Ledger")
    p_init.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Explicit roundtable ID (auto-generated if omitted)")
    p_init.add_argument("--topic", "-t", default="General Roundtable", help="Roundtable discussion topic")
    p_init.add_argument("--lang", default=None, help="Artifact language ('auto', 'en', or 'zh'; auto-detects from topic/content)")
    p_init.add_argument("--question", default=None, help="Core question preserved across thread rotations")
    p_init.add_argument("--scope", action="append", default=None, help="Scope guardrail item preserved across thread rotations (repeatable)")
    p_init.add_argument("--verify", action="append", default=None, help="Verification criterion preserved across thread rotations (repeatable)")
    p_init.add_argument("--conversation-id", default=None, help="Host Conversation ID (defaults to $ANTIGRAVITY_CONVERSATION_ID)")
    p_init.add_argument("--parent-conversation-id", default=None, help="Parent Conversation ID for lineage/return link")
    p_init.add_argument("--codex-thread-id", default=None, help="Initial Codex Thread ID if already started")
    p_init.add_argument("--token-threshold", type=int, default=DEFAULT_TOKEN_THRESHOLD, help="Cumulative net input-token rotation threshold (> 0)")
    p_init.add_argument("--force", action="store_true", default=False, help="Overwrite an existing ledger with the same ID")
    p_init.set_defaults(handler=cmd_init)

    p_show = subparsers.add_parser("show", parents=[common], help="Show compact Roundtable Ledger state")
    p_show.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_show.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Target roundtable ID (falls back to $ANTIGRAVITY_CONVERSATION_ID)")
    p_show.add_argument("--conversation-id", default=None, help="Bind or look up ledger by host Conversation ID")
    p_show.add_argument(
        "--expected-generation",
        default=None,
        help="Optional ledger generation guard emitted by spawn so stale Conversations cannot rebind a reset ledger",
    )
    p_show.set_defaults(handler=cmd_show)

    p_update = subparsers.add_parser("update", parents=[common], help="Update Roundtable Ledger buckets and metadata")
    p_update.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_update.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Target roundtable ID")
    p_update.add_argument("--topic", default=None, help="Update roundtable topic")
    p_update.add_argument("--lang", default=None, help="Set or override artifact language ('auto', 'en', or 'zh')")
    p_update.add_argument("--question", default=None, help="Set or update core question preserved across thread rotations")
    p_update.add_argument("--new-topic", nargs="?", const=True, default=None, help="Mark a major topic shift (triggers rotation unless --rotated is set)")
    p_update.add_argument("--conversation-id", default=None, help="Explicitly rebind host Conversation ID (archives old ID as alias)")
    p_update.add_argument("--parent-conversation-id", default=None, help="Update parent Conversation ID")
    p_update.add_argument("--codex-thread-id", default=None, help="Record active Codex Thread ID (archives previous ID)")
    p_update.add_argument("--rotated", "--reset-tokens", dest="rotated", action="store_true", default=False, help="Reset per-thread token/context watermarks after rotating to a --fresh thread")
    p_update.add_argument("--reopen", action="store_true", default=False, help="Reopen a resolved ledger back to active before applying updates")
    p_update.add_argument("--increment-round", action="store_true", default=False, help="Increment round_count by 1")
    p_update.add_argument("--round", type=int, default=None, help="Set explicit round_count (>= 0)")
    p_update.add_argument("--add-input-tokens", type=int, default=None, help="Add input tokens to cumulative watermark (mutually exclusive with --input-tokens)")
    p_update.add_argument("--input-tokens", type=int, default=None, help="Set explicit cumulative input tokens (mutually exclusive with --add-input-tokens)")
    p_update.add_argument("--add-net-input-tokens", type=int, default=None, help="Add net-new uncached input tokens (from codex_run.py net_in) to cumulative watermark")
    p_update.add_argument("--add-billed-input-tokens", type=int, default=None, help="Add total billed input tokens to lifetime billing counter (does not inflate rotation)")
    p_update.add_argument("--context-tokens", type=int, default=None, help="Latest thread context occupancy tokens (from codex_run.py ctx)")
    p_update.add_argument("--context-window", type=int, default=None, help="Model context window size in tokens (> 0)")
    p_update.add_argument("--context-utilization-threshold", type=float, default=None, help="Context occupancy ratio in (0, 1] that triggers rotation (default: 0.70)")
    p_update.add_argument("--token-threshold", type=int, default=None, help="Override fallback cumulative token rotation threshold (> 0)")
    p_update.add_argument("--add-fact", "--verified-fact", "--add-verified-fact", dest="add_facts", action="append", default=None, help="Upsert a Verified Fact (repeatable)")
    p_update.add_argument("--set-facts", nargs="*", default=None, help="Replace all Verified Facts")
    p_update.add_argument("--clear-facts", action="store_true", default=False, help="Clear all Verified Facts")
    p_update.add_argument("--add-claim", "--falsifiable-claim", "--add-falsifiable-claim", dest="add_claims", action="append", default=None, help="Upsert a Falsifiable Technical Claim (repeatable)")
    p_update.add_argument("--set-claims", nargs="*", default=None, help="Replace all Falsifiable Technical Claims")
    p_update.add_argument("--clear-claims", action="store_true", default=False, help="Clear all Falsifiable Technical Claims")
    p_update.add_argument("--add-tradeoff", "--normative-tradeoff", "--add-normative-tradeoff", dest="add_tradeoffs", action="append", default=None, help="Upsert an Open Normative Trade-off (repeatable)")
    p_update.add_argument("--set-tradeoffs", nargs="*", default=None, help="Replace all Open Normative Trade-offs")
    p_update.add_argument("--clear-tradeoffs", action="store_true", default=False, help="Clear all Open Normative Trade-offs")
    p_update.add_argument("--add-decision", "--locked-decision", "--add-locked-decision", dest="add_decisions", action="append", default=None, help="Upsert a Locked Decision (keyed IDs like D1: replace old entries; repeatable)")
    p_update.add_argument("--set-decisions", nargs="*", default=None, help="Replace all Locked Decisions")
    p_update.add_argument("--clear-decisions", action="store_true", default=False, help="Clear all Locked Decisions")
    p_update.add_argument("--add-scope", dest="add_scope", action="append", default=None, help="Upsert an affected scope item preserved across rotations (repeatable)")
    p_update.add_argument("--set-scope", nargs="*", default=None, help="Replace affected scope items")
    p_update.add_argument("--add-guardrail", dest="add_guardrails", action="append", default=None, help="Upsert a scope guardrail preserved across rotations (repeatable)")
    p_update.add_argument("--add-verify", dest="add_verify", action="append", default=None, help="Upsert a verification criterion preserved across rotations (repeatable)")
    p_update.add_argument("--set-verify", nargs="*", default=None, help="Replace verification criteria")
    p_update.set_defaults(handler=cmd_update)

    p_rotate = subparsers.add_parser(
        "rotate-check",
        parents=[common],
        help="Check whether --fresh Codex Thread rotation is recommended and emit compact seed summary",
    )
    p_rotate.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_rotate.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Target roundtable ID")
    p_rotate.add_argument("--new-topic", nargs="?", const=True, default=None, help="Check rotation for an upcoming topic shift")
    p_rotate.add_argument("--token-threshold", type=int, default=None, help="Override fallback cumulative token threshold (> 0)")
    p_rotate.set_defaults(handler=cmd_rotate_check)

    p_spawn = subparsers.add_parser(
        "spawn",
        parents=[common],
        help="Write Handoff Brief and spawn a dedicated Roundtable Conversation via ConversationService",
    )
    p_spawn.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_spawn.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Existing or explicit roundtable ID")
    p_spawn.add_argument("--topic", "-t", default=None, help="Roundtable topic")
    p_spawn.add_argument("--lang", default=None, help="Artifact language ('auto', 'en', or 'zh'; auto-detects from topic/question)")
    p_spawn.add_argument("--title", default=None, help="Dedicated Conversation title")
    p_spawn.add_argument("--question", "--context", dest="question", default=None, help="Core question/context for the Handoff Brief")
    p_spawn.add_argument("--context-file", default=None, help="Path to file with additional context")
    p_spawn.add_argument("--evidence", "--path", dest="evidence", action="append", default=None, help="Primary evidence pointer file:line (repeatable)")
    p_spawn.add_argument("--scope", action="append", default=None, help="Scope guardrail item (repeatable)")
    p_spawn.add_argument("--parent-conversation-id", default=None, help="Parent Conversation ID (defaults to $ANTIGRAVITY_CONVERSATION_ID)")
    p_spawn.add_argument("--project-id", default=None, help="Optional project ID override for CreateConversation")
    p_spawn.add_argument("--model", default="pro", help="Model name for spawned Conversation (default: pro)")
    p_spawn.add_argument("--tag", dest="tags", action="append", default=None, help="Conversation tag (repeatable)")
    p_spawn.add_argument("--brief-out", default=None, help="Optional extra path to write handoff_brief.md")
    p_spawn.add_argument("--timeout", type=float, default=10.0, help="RPC timeout in seconds (default: 10.0)")
    p_spawn.set_defaults(handler=cmd_spawn)

    p_reopen = subparsers.add_parser(
        "reopen",
        parents=[common],
        help="Reopen a resolved Roundtable Ledger back to active for revisions before re-resolving",
    )
    p_reopen.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_reopen.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Target roundtable ID")
    p_reopen.add_argument("--conversation-id", default=None, help="Optional host Conversation ID to bind")
    p_reopen.add_argument("--reason", default=None, help="Optional reason for reopening the roundtable")
    p_reopen.set_defaults(handler=cmd_reopen)

    p_resolve = subparsers.add_parser(
        "resolve",
        parents=[common],
        help="Generate Resolution Brief and emit parent Conversation return link + execution command",
    )
    p_resolve.add_argument("roundtable_id_pos", nargs="?", default=None, help="Optional positional roundtable ID")
    p_resolve.add_argument("--roundtable-id", "--id", dest="roundtable_id", default=None, help="Target roundtable ID")
    p_resolve.add_argument("--lang", default=None, help="Artifact language ('auto', 'en', or 'zh')")
    p_resolve.add_argument("--conversation-id", default=None, help="Explicit host Conversation ID (auto-syncs $ANTIGRAVITY_CONVERSATION_ID)")
    p_resolve.add_argument(
        "--expected-generation",
        default=None,
        help="Optional ledger generation guard emitted by spawn so stale Conversations cannot resolve a reset ledger",
    )
    p_resolve.add_argument("--decision", "--final-decision", dest="decisions", action="append", default=None, help="Final locked decision item (repeatable)")
    p_resolve.add_argument("--replace-decisions", action="store_true", default=False, help="Replace existing locked decisions instead of appending (for amending)")
    p_resolve.add_argument("--rejected", "--rejected-alternative", dest="rejected", action="append", default=None, help="Rejected alternative with evidence (repeatable)")
    p_resolve.add_argument("--replace-rejected", action="store_true", default=False, help="Replace existing rejected alternatives instead of appending")
    p_resolve.add_argument("--scope", "--affected-scope", dest="scope", action="append", default=None, help="Affected file/module scope item (repeatable)")
    p_resolve.add_argument("--replace-scope", action="store_true", default=False, help="Replace existing affected scope instead of appending")
    p_resolve.add_argument("--verify", "--verification", "--verification-criterion", dest="verify", action="append", default=None, help="Verification criterion item (repeatable)")
    p_resolve.add_argument("--replace-verify", action="store_true", default=False, help="Replace existing verification criteria instead of appending")
    p_resolve.add_argument("--summary", default=None, help="Concise executive summary persisted to ledger and Resolution Brief")
    p_resolve.add_argument("--base", default=None, help="Explicit Git base branch/ref for the post-implementation adversarial-review command")
    p_resolve.add_argument("--files", "--file", dest="files", action="append", default=None, help="Target file path(s) to forward to adversarial-review --files (repeatable)")
    p_resolve.add_argument("--standalone", "--no-return-link", dest="standalone", action="store_true", default=False, help="Suppress parent return link (e.g. promoted /btw) without erasing parent_conversation_id")
    p_resolve.add_argument("--keep-open-tradeoffs", action="store_true", default=False, help="Keep open normative_tradeoffs instead of archiving them to resolved_tradeoffs")
    p_resolve.add_argument("--parent-conversation-id", default=None, help="Override parent Conversation ID (old value archived if cleared)")
    p_resolve.add_argument("--out", default=None, help="Optional extra path to copy resolution_brief.md")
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
