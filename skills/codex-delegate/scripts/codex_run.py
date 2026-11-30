#!/usr/bin/env python3
"""Zero-dependency Delegation Runner CLI for asynchronous Codex Thread execution."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid
from xml.sax.saxutils import escape as xml_escape, quoteattr as xml_quoteattr

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
DEFAULT_MAX_INLINE_BYTES = 8192
DEFAULT_CACHE_MAX_AGE_DAYS = 14.0
DEFAULT_CACHE_MAX_RUNS = 100
VALID_REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh"}


def strip_ansi(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_run_id(subcommand: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{subcommand}-{uuid.uuid4().hex[:8]}"


def get_home_dir() -> Path:
    env_home = os.environ.get("HOME", "").strip()
    if env_home:
        return Path(env_home)
    return Path.home()


def expand_path(raw: str, home: Path) -> Path:
    if raw == "~":
        expanded = str(home)
    elif raw.startswith("~/"):
        expanded = str(home / raw[2:])
    else:
        expanded = os.path.expanduser(raw)
    return Path(os.path.abspath(expanded))


def parse_semver(version_str: str) -> Tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", version_str)]
    return tuple(nums) if nums else (0,)


def discover_nvm_codex_bins(home: Path) -> List[Dict[str, Any]]:
    nvm_root_raw = os.environ.get("NVM_DIR", "").strip()
    nvm_root = expand_path(nvm_root_raw, home) if nvm_root_raw else (home / ".nvm")
    nvm_nodes = nvm_root / "versions" / "node"
    ranked: List[Tuple[Tuple[int, ...], Tuple[int, ...], float, str, Dict[str, Any]]] = []
    if not nvm_nodes.is_dir():
        return []

    for node_dir in nvm_nodes.iterdir():
        codex_bin = node_dir / "bin" / "codex"
        if not (codex_bin.is_file() and os.access(codex_bin, os.X_OK)):
            continue
        pkg_ver = "0.0.0"
        pkg_json = node_dir / "lib" / "node_modules" / "@openai" / "codex" / "package.json"
        if pkg_json.is_file():
            try:
                data = json.loads(pkg_json.read_text(encoding="utf-8"))
                if isinstance(data.get("version"), str) and data["version"].strip():
                    pkg_ver = data["version"].strip()
            except (OSError, json.JSONDecodeError):
                pass
        try:
            mtime = codex_bin.lstat().st_mtime
        except OSError:
            mtime = 0.0
        entry = {
            "bin_dir": str(node_dir / "bin"),
            "binary_path": str(codex_bin),
            "version": pkg_ver,
            "node_version": node_dir.name,
        }
        ranked.append(
            (parse_semver(pkg_ver), parse_semver(node_dir.name), mtime, node_dir.name, entry)
        )

    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return [item[4] for item in ranked]


def build_codex_env(home: Path, nvm_candidates: Optional[List[Dict[str, Any]]] = None) -> Dict[str, str]:
    env = os.environ.copy()
    if nvm_candidates is None:
        nvm_candidates = discover_nvm_codex_bins(home)

    ordered_dirs: List[str] = []
    local_bin = home / ".local" / "bin"
    if local_bin.is_dir():
        ordered_dirs.append(str(local_bin))

    for item in nvm_candidates:
        ordered_dirs.append(item["bin_dir"])

    raw_path = env.get("PATH")
    if raw_path is None:
        raw_path = os.defpath
    for entry in raw_path.split(os.pathsep):
        if entry:
            ordered_dirs.append(entry)

    deduped: List[str] = []
    seen = set()
    for d in ordered_dirs:
        if d not in seen:
            seen.add(d)
            deduped.append(d)

    env["PATH"] = os.pathsep.join(deduped)
    return env


def resolve_codex_launcher(home: Path, nvm_candidates: Optional[List[Dict[str, Any]]] = None) -> Tuple[Optional[str], str]:
    if nvm_candidates is None:
        nvm_candidates = discover_nvm_codex_bins(home)

    override = os.environ.get("CODEX_BIN", "").strip()
    if override:
        expanded = str(expand_path(override, home)) if override.startswith("~") else override
        found = shutil.which(expanded, path=os.environ.get("PATH")) if os.sep not in expanded else expanded
        return (found or expanded), "CODEX_BIN"

    local_launcher = home / ".local" / "bin" / "codex"
    if local_launcher.is_file() and os.access(local_launcher, os.X_OK):
        return str(local_launcher), "local_launcher"

    if nvm_candidates:
        return nvm_candidates[0]["binary_path"], "nvm"

    sys_found = shutil.which("codex", path=os.environ.get("PATH"))
    if sys_found:
        return sys_found, "system_path"

    return None, "missing"


def resolve_underlying_codex(launcher: Optional[str], env: Dict[str, str]) -> Optional[str]:
    if not launcher:
        return None
    try:
        launcher_stat = os.stat(launcher)
    except OSError:
        return None

    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        candidate = os.path.join(entry, "codex")
        if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
            continue
        try:
            if os.path.samestat(os.stat(candidate), launcher_stat):
                continue
        except OSError:
            pass
        return candidate
    return launcher if os.path.isfile(launcher) and os.access(launcher, os.X_OK) else None


def inspect_proxy_launcher(home: Path, launcher: Optional[str], resolved_binary: Optional[str]) -> Dict[str, Any]:
    local_launcher = home / ".local" / "bin" / "codex"
    local_exists = local_launcher.is_file() and os.access(local_launcher, os.X_OK)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    cfg_base = expand_path(xdg_cfg, home) if xdg_cfg else (home / ".config")
    proxy_env_path = cfg_base / "codex" / "clash-proxy.env"
    proxy_env_exists = proxy_env_path.is_file()

    env_proxy = any(
        bool(os.environ.get(k, "").strip())
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")
    )
    wrapper_mentions_proxy = False
    if local_exists:
        try:
            head_bytes = local_launcher.read_bytes()[:4096]
            if b"\x00" not in head_bytes:
                text = head_bytes.decode("utf-8", errors="ignore").lower()
                wrapper_mentions_proxy = "proxy" in text
        except OSError:
            pass

    using_local_wrapper = bool(
        launcher
        and local_exists
        and os.path.abspath(launcher) == os.path.abspath(str(local_launcher))
        and resolved_binary
        and os.path.abspath(resolved_binary) != os.path.abspath(launcher)
    )
    return {
        "detected": bool(proxy_env_exists or env_proxy or wrapper_mentions_proxy),
        "using_local_wrapper": using_local_wrapper,
        "local_launcher_path": str(local_launcher),
        "local_launcher_exists": local_exists,
        "proxy_env_path": str(proxy_env_path),
        "proxy_env_exists": proxy_env_exists,
        "env_proxy_configured": env_proxy,
    }


def parse_toml_scalar(raw_val: str) -> Optional[Any]:
    s = raw_val.strip()
    if not s:
        return None
    if s[0] in ('"', "'"):
        quote = s[0]
        end_idx = 1
        escaped = False
        chars: List[str] = []
        while end_idx < len(s):
            ch = s[end_idx]
            if escaped:
                chars.append(ch)
                escaped = False
            elif quote == '"' and ch == "\\":
                escaped = True
            elif ch == quote:
                return "".join(chars)
            else:
                chars.append(ch)
            end_idx += 1
        return None

    comment_split = s.split("#", 1)[0].strip()
    if comment_split == "true":
        return True
    if comment_split == "false":
        return False
    if re.fullmatch(r"[+-]?\d+", comment_split):
        return int(comment_split)
    return comment_split or None


def read_codex_config_defaults(home: Path) -> Dict[str, Any]:
    codex_home_raw = os.environ.get("CODEX_HOME", "").strip()
    codex_home = expand_path(codex_home_raw, home) if codex_home_raw else (home / ".codex")
    cfg_path = codex_home / "config.toml"
    top_level: Dict[str, Any] = {}
    exists = cfg_path.is_file()

    if exists:
        try:
            for raw_line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    break
                m = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(.+)$", line)
                if not m:
                    continue
                key = m.group(1)
                val = parse_toml_scalar(m.group(2))
                if val is not None:
                    top_level[key] = val
        except OSError:
            pass

    effort = top_level.get("model_reasoning_effort")
    effort_str = effort if isinstance(effort, str) else None
    return {
        "config_path": str(cfg_path),
        "exists": exists,
        "model": top_level.get("model") if isinstance(top_level.get("model"), str) else None,
        "sandbox_mode": top_level.get("sandbox_mode") if isinstance(top_level.get("sandbox_mode"), str) else None,
        "model_reasoning_effort": effort_str,
        "reasoning_effort": effort_str,
        "approval_policy": top_level.get("approval_policy") if isinstance(top_level.get("approval_policy"), str) else None,
        "top_level": top_level,
    }


def resolve_cache_dir(cli_cache_dir: Optional[str], home: Path) -> Path:
    if cli_cache_dir and cli_cache_dir.strip():
        raw = cli_cache_dir.strip()
    elif os.environ.get("CODEX_DELEGATE_CACHE_DIR", "").strip():
        raw = os.environ["CODEX_DELEGATE_CACHE_DIR"].strip()
    elif os.environ.get("XDG_CACHE_HOME", "").strip():
        raw = str(Path(os.environ["XDG_CACHE_HOME"].strip()) / "codex-delegate")
    else:
        raw = str(home / ".cache" / "codex-delegate")
    return expand_path(raw, home)


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        try:
            stat_text = stat_file.read_text(encoding="utf-8")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                rest = stat_text[rparen + 1 :].split()
                if rest and rest[0] == "Z":
                    return False
        except OSError:
            pass
    return True


def prune_run_cache(runs_dir: Path, *, preserve_run_id: str) -> None:
    if not runs_dir.is_dir():
        return

    try:
        max_age_days = float(os.environ.get("CODEX_DELEGATE_MAX_AGE_DAYS", str(DEFAULT_CACHE_MAX_AGE_DAYS)))
    except ValueError:
        max_age_days = DEFAULT_CACHE_MAX_AGE_DAYS
    try:
        max_runs = int(os.environ.get("CODEX_DELEGATE_MAX_RUNS", str(DEFAULT_CACHE_MAX_RUNS)))
    except ValueError:
        max_runs = DEFAULT_CACHE_MAX_RUNS

    cutoff = time.time() - max(0.0, max_age_days) * 86400.0
    protected_count = 0
    prunable: List[Tuple[float, str, Path]] = []

    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return

    for entry in entries:
        if not entry.is_dir():
            continue
        if entry.name == preserve_run_id:
            protected_count += 1
            continue

        meta_file = entry / "meta.json"
        is_protected = False
        mtime = 0.0
        try:
            mtime = meta_file.stat().st_mtime if meta_file.is_file() else entry.stat().st_mtime
        except OSError:
            continue

        if meta_file.is_file():
            try:
                mdata = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(mdata, dict):
                    if mdata.get("status") == "running":
                        rec_pid = mdata.get("pid")
                        if rec_pid is None or (isinstance(rec_pid, int) and is_pid_alive(rec_pid)):
                            is_protected = True
                    wt = mdata.get("worktree_path")
                    if isinstance(wt, str) and wt and os.path.exists(wt):
                        is_protected = True
            except (OSError, json.JSONDecodeError):
                pass

        if is_protected:
            protected_count += 1
        else:
            prunable.append((mtime, entry.name, entry))

    survivors: List[Tuple[float, str, Path]] = []
    for item in prunable:
        mtime, _name, path = item
        if mtime < cutoff:
            shutil.rmtree(path, ignore_errors=True)
        else:
            survivors.append(item)

    if max_runs > 0 and (protected_count + len(survivors)) > max_runs:
        survivors.sort(key=lambda x: (x[0], x[1]))
        while survivors and (protected_count + len(survivors)) > max_runs:
            _, _, oldest_path = survivors.pop(0)
            shutil.rmtree(oldest_path, ignore_errors=True)


def extract_text_from_item(item: Dict[str, Any]) -> Optional[str]:
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        return text
    content = item.get("content")
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                t = block.get("text")
                if isinstance(t, str) and t:
                    parts.append(t)
            elif isinstance(block, str) and block:
                parts.append(block)
        joined = "\n".join(parts).strip()
        if joined:
            return joined
    return None


def parse_events_jsonl(raw_jsonl: str) -> Dict[str, Any]:
    thread_id: Optional[str] = None
    agent_messages: List[str] = []
    usage_totals: Dict[str, int] = {}
    has_usage = False
    errors: List[str] = []
    plain_lines: List[str] = []

    for raw_line in raw_jsonl.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            plain_lines.append(raw_line)
            continue
        if not isinstance(ev, dict):
            continue

        ev_type = ev.get("type", "")
        if ev_type == "thread.started":
            tid = ev.get("thread_id") or ev.get("session_id")
            if isinstance(tid, str) and tid:
                thread_id = tid
        elif ev_type == "item.completed":
            item = ev.get("item")
            if isinstance(item, dict):
                itype = item.get("type", "")
                if itype in ("agent_message", "assistant_message", "message"):
                    msg = extract_text_from_item(item)
                    if msg:
                        agent_messages.append(msg)
        elif ev_type == "turn.completed":
            u = ev.get("usage")
            if isinstance(u, dict):
                for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
                    val = u.get(key)
                    if isinstance(val, int) and not isinstance(val, bool):
                        usage_totals[key] = usage_totals.get(key, 0) + val
                        has_usage = True
        elif ev_type in ("error", "turn.failed"):
            err_obj = ev.get("error")
            if isinstance(err_obj, dict) and isinstance(err_obj.get("message"), str):
                errors.append(err_obj["message"])
            elif isinstance(ev.get("message"), str):
                errors.append(ev["message"])
            elif isinstance(err_obj, str):
                errors.append(err_obj)

    return {
        "thread_id": thread_id,
        "agent_messages": agent_messages,
        "token_usage": usage_totals if has_usage else None,
        "errors": errors,
        "plain_text": "\n".join(plain_lines).strip(),
    }


def format_token_summary(usage: Optional[Dict[str, int]]) -> str:
    if not usage:
        return "unavailable"
    bits: List[str] = []
    if "input_tokens" in usage:
        bits.append(f"in={usage['input_tokens']}")
    if "cached_input_tokens" in usage:
        bits.append(f"cached={usage['cached_input_tokens']}")
    if "output_tokens" in usage:
        bits.append(f"out={usage['output_tokens']}")
    return ", ".join(bits) if bits else "unavailable"


def render_output_body(body: str, last_msg_path: Path, max_inline_bytes: int) -> Tuple[str, bool]:
    raw_bytes = body.encode("utf-8")
    total_bytes = len(raw_bytes)
    if total_bytes <= max_inline_bytes:
        return body.rstrip(), False

    slice_budget = min(max(64, int(max_inline_bytes * 0.42)), total_bytes // 2)
    head_text = raw_bytes[:slice_budget].decode("utf-8", errors="ignore").rstrip()

    tail_raw = raw_bytes[-slice_budget:]
    idx = 0
    while idx < len(tail_raw) and (tail_raw[idx] & 0xC0) == 0x80:
        idx += 1
    tail_text = tail_raw[idx:].decode("utf-8", errors="ignore").lstrip("\r\n").rstrip()

    shown_bytes = len(head_text.encode("utf-8")) + len(tail_text.encode("utf-8"))
    omitted_bytes = max(0, total_bytes - shown_bytes)

    preview = (
        f"[TRUNCATED: response is {total_bytes} bytes (inline limit {max_inline_bytes} bytes). "
        f"Full output saved to: {last_msg_path}]\n\n"
        f"--- BEGIN HEAD PREVIEW ---\n"
        f"{head_text}\n"
        f"--- OMITTED {omitted_bytes} BYTES (read {last_msg_path} for full response) ---\n"
        f"{tail_text}\n"
        f"--- END TAIL PREVIEW ---"
    )
    return preview, True


def read_prompt_input(args: argparse.Namespace, home: Path) -> str:
    prompt_str = getattr(args, "prompt", None)
    prompt_file = getattr(args, "prompt_file", None)
    stdin_marker = getattr(args, "stdin_marker", None)

    if stdin_marker is not None and stdin_marker != "-":
        raise ValueError(
            f"Unexpected positional prompt {stdin_marker!r}. Pass prompt via stdin ('-'), --prompt-file, or --prompt."
        )

    if prompt_str is not None and prompt_str != "-":
        text = prompt_str
    elif prompt_file is not None and prompt_file != "-":
        p = expand_path(prompt_file, home)
        if not p.is_file():
            raise ValueError(f"--prompt-file does not exist or is not a file: {prompt_file}")
        text = p.read_text(encoding="utf-8")
    else:
        if sys.stdin.isatty() and stdin_marker != "-" and prompt_str != "-" and prompt_file != "-":
            raise ValueError("No prompt provided. Pipe prompt via stdin or pass --prompt-file / --prompt.")
        text = sys.stdin.read()

    if not text or not text.strip():
        raise ValueError("Prompt must be a non-empty string.")
    return text


def read_optional_prompt_input(args: argparse.Namespace, home: Path) -> Optional[str]:
    prompt_str = getattr(args, "prompt", None)
    prompt_file = getattr(args, "prompt_file", None)
    stdin_marker = getattr(args, "stdin_marker", None)

    if stdin_marker is not None and stdin_marker != "-":
        raise ValueError(
            f"Unexpected positional prompt {stdin_marker!r}. Pass prompt via stdin ('-'), --prompt-file, or --prompt."
        )

    if prompt_str is not None and prompt_str != "-":
        if not prompt_str.strip():
            raise ValueError("Prompt must be a non-empty string.")
        return prompt_str

    if prompt_file is not None and prompt_file != "-":
        p = expand_path(prompt_file, home)
        if not p.is_file():
            raise ValueError(f"--prompt-file does not exist or is not a file: {prompt_file}")
        text = p.read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError("Prompt file must not be empty.")
        return text

    if stdin_marker == "-" or prompt_str == "-" or prompt_file == "-":
        text = sys.stdin.read()
        if not text or not text.strip():
            raise ValueError("Prompt read from stdin must be a non-empty string.")
        return text

    if sys.stdin.isatty():
        return None

    try:
        ready, _, _ = select.select([sys.stdin], [], [], 0.0)
    except (OSError, ValueError):
        return None
    if not ready:
        return None
    text = sys.stdin.read()
    return text if (text and text.strip()) else None


def resolve_review_request(
    args: argparse.Namespace,
    *,
    home: Path,
    effective_cwd: str,
) -> Dict[str, Any]:
    sub = args.subcommand
    uncommitted = bool(getattr(args, "uncommitted", False))
    base_raw = getattr(args, "base", None)
    commit_raw = getattr(args, "commit", None)
    title_raw = getattr(args, "title", None)
    spec_raw = getattr(args, "spec", None)

    base_ref = base_raw.strip() if isinstance(base_raw, str) else None
    if base_raw is not None and not base_ref:
        raise ValueError("--base must be a non-empty string.")

    commit_sha = commit_raw.strip() if isinstance(commit_raw, str) else None
    if commit_raw is not None and not commit_sha:
        raise ValueError("--commit must be a non-empty string.")

    title_str = title_raw.strip() if isinstance(title_raw, str) else None
    if title_raw is not None and not title_str:
        raise ValueError("--title must be a non-empty string.")

    optional_prompt = read_optional_prompt_input(args, home)
    diff_flag_count = int(uncommitted) + int(bool(base_ref)) + int(bool(commit_sha))

    if sub == "review":
        total_targets = diff_flag_count + int(optional_prompt is not None)
        if total_targets > 1:
            raise ValueError(
                "`review` targets (`--uncommitted`, `--base`, `--commit`, and custom prompt) are mutually exclusive "
                "in Codex CLI. Use `adversarial-review` to combine a diff target with custom instructions or `--spec`."
            )
        if total_targets == 0:
            uncommitted = True

        if uncommitted:
            review_args = ["--uncommitted"]
            prompt_record = "[review --uncommitted]\n"
            stdin_payload = ""
        elif base_ref:
            review_args = ["--base", base_ref]
            prompt_record = f"[review --base {base_ref}]\n"
            stdin_payload = ""
        elif commit_sha:
            review_args = ["--commit", commit_sha]
            prompt_record = f"[review --commit {commit_sha}]\n"
            stdin_payload = ""
        else:
            assert optional_prompt is not None
            review_args = ["-"]
            prompt_record = optional_prompt
            stdin_payload = optional_prompt

        if title_str:
            review_args = ["--title", title_str, *review_args]

        return {
            "review_args": review_args,
            "stdin_payload": stdin_payload,
            "prompt_record": prompt_record,
            "spec_path": None,
            "fresh_thread": True,
        }

    if sub == "adversarial-review":
        if diff_flag_count > 1:
            raise ValueError("Choose at most one diff selector among `--uncommitted`, `--base`, and `--commit`.")

        spec_path_resolved: Optional[Path] = None
        spec_text: Optional[str] = None
        if spec_raw is not None:
            spec_candidate = expand_path(spec_raw, home)
            if not spec_candidate.is_file():
                raise ValueError(f"--spec does not exist or is not a file: {spec_raw}")
            spec_path_resolved = spec_candidate.resolve()
            spec_text = spec_path_resolved.read_text(encoding="utf-8")

        if uncommitted:
            diff_desc = (
                "Inspect uncommitted staged, unstaged, and untracked working-tree changes "
                "(`git status --short` and `git diff HEAD`)."
            )
        elif base_ref:
            diff_desc = (
                f"Inspect all changes against base ref `{base_ref}` "
                f"(`git diff {base_ref}...HEAD` plus any uncommitted working-tree changes)."
            )
        elif commit_sha:
            diff_desc = f"Inspect the changes introduced by commit `{commit_sha}` (`git show {commit_sha}`)."
        else:
            diff_desc = (
                "Inspect uncommitted working-tree changes (`git status --short` and `git diff HEAD`); "
                "if the working tree is clean, inspect the latest commit on HEAD (`git show HEAD`)."
            )

        xml_parts: List[str] = [
            "<task>\n"
            "Run an independent, fresh-eyes adversarial architecture, correctness, rollback-safety, and risk review "
            "in strictly read-only mode. Hunt for subtle failure modes, concurrency or signal races, state-recovery "
            "gaps, boundary-condition bugs, sandbox/security leaks, tautological tests, and specification drift.\n"
            "</task>",
            "<review_target>\n"
            f"  <cwd>{xml_escape(effective_cwd)}</cwd>\n"
            f"  <diff_scope>{xml_escape(diff_desc)}</diff_scope>"
            + (
                f"\n  <focus_instructions>{xml_escape(optional_prompt)}</focus_instructions>\n</review_target>"
                if optional_prompt
                else "\n</review_target>"
            ),
        ]

        if spec_path_resolved is not None and spec_text is not None:
            xml_parts.append(
                f"<specification path={xml_quoteattr(str(spec_path_resolved))}>\n"
                f"{xml_escape(spec_text)}\n"
                "</specification>"
            )

        xml_parts.extend(
            [
                "<anti_sycophancy_rules>\n"
                "- Evaluate the code with zero co-author loyalty or benefit of the doubt.\n"
                "- Do not praise style or offer filler summaries; challenge unstated assumptions and edge cases.\n"
                "- Verify every suspected defect directly against repository files before reporting it.\n"
                "</anti_sycophancy_rules>",
                "<grounding_rules>\n"
                "- Every finding MUST cite concrete `file:line` (or `file:start-end`) primary evidence.\n"
                "- Assign an explicit severity tier (`[P0 / Critical]`, `[P1 / High]`, `[P2 / Medium]`, `[P3 / Low]`) "
                "and describe the exact failure trigger and user-visible blast radius.\n"
                "- Omit ungrounded style nitpicks that lack a concrete `file:line` defect or specification violation.\n"
                "- Conclude with `Verdict: PASS` or `Verdict: CHANGES_REQUIRED`.\n"
                "</grounding_rules>",
                "<dig_deeper_nudge>\n"
                "Before finalizing, trace at least one cross-boundary interaction beyond the changed lines "
                "(caller/callee contracts, error/signal cleanup paths, persisted metadata invariants, and test seam "
                "coverage) using read-only commands.\n"
                "</dig_deeper_nudge>",
            ]
        )

        xml_prompt = "\n\n".join(xml_parts) + "\n"
        return {
            "review_args": [],
            "stdin_payload": xml_prompt,
            "prompt_record": xml_prompt,
            "spec_path": str(spec_path_resolved) if spec_path_resolved is not None else None,
            "fresh_thread": True,
        }

    raise ValueError(f"Unsupported review subcommand: {sub}")


def handle_status(args: argparse.Namespace) -> int:
    home = get_home_dir()
    nvm_candidates = discover_nvm_codex_bins(home)
    launcher, source = resolve_codex_launcher(home, nvm_candidates)
    env = build_codex_env(home, nvm_candidates)
    resolved_binary = resolve_underlying_codex(launcher, env)
    proxy_info = inspect_proxy_launcher(home, launcher, resolved_binary)
    config_info = read_codex_config_defaults(home)
    cache_dir = resolve_cache_dir(getattr(args, "cache_dir", None), home)

    launcher_exists = bool(launcher and os.path.isfile(launcher) and os.access(launcher, os.X_OK))
    version_out: Optional[str] = None
    version_err: Optional[str] = None
    version_rc: Optional[int] = None

    if launcher and launcher_exists:
        try:
            res = subprocess.run(
                [launcher, "--version"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            version_rc = res.returncode
            version_out = strip_ansi(res.stdout).strip() or None
            version_err = strip_ansi(res.stderr).strip() or None
        except (OSError, subprocess.SubprocessError) as exc:
            version_err = str(exc)

    ok = bool(launcher_exists and version_rc == 0)
    payload = {
        "ok": ok,
        "resolution_source": source,
        "launcher_path": launcher,
        "launcher_exists": launcher_exists,
        "resolved_binary": resolved_binary,
        "proxy_launcher": proxy_info,
        "version": version_out,
        "version_exit_code": version_rc,
        "version_stderr": version_err,
        "config": config_info,
        "nvm_candidates": nvm_candidates,
        "cache_dir": str(cache_dir),
        "enforced_default_sandbox": "read-only",
    }
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return 0 if ok else 1


def resolve_target_thread_and_marker(args: argparse.Namespace) -> Tuple[Optional[str], Optional[str]]:
    sub = args.subcommand
    if sub in ("start", "review", "adversarial-review"):
        return None, getattr(args, "stdin_marker", None)

    pos = list(getattr(args, "pos_args", []) or [])
    opt_tid = getattr(args, "thread_id_opt", None)
    use_last = bool(getattr(args, "last", False))

    chosen: Optional[str] = None
    if use_last:
        chosen = "last"
    if opt_tid is not None:
        if chosen is not None and opt_tid.strip() != chosen:
            raise ValueError("Cannot combine --last and --thread-id.")
        chosen = opt_tid.strip()

    if chosen is None and pos and pos[0] != "-":
        chosen = pos.pop(0).strip()

    stdin_marker: Optional[str] = None
    if pos:
        if pos == ["-"]:
            stdin_marker = "-"
        else:
            raise ValueError(
                f"Unexpected positional arguments {pos!r}. Pass prompt via stdin ('-'), --prompt-file, or --prompt."
            )

    if not chosen:
        raise ValueError(f"`{sub}` requires a Codex Thread ID (positional <thread_id> or --thread-id).")
    if chosen.startswith("-"):
        raise ValueError(f"Invalid thread_id {chosen!r}: must not start with '-'.")
    if sub == "fork" and chosen == "last":
        raise ValueError("`fork` requires an explicit Codex Thread ID (cannot use 'last').")
    return chosen, stdin_marker


def find_git_binary() -> str:
    found = shutil.which("git")
    if found:
        return found
    fallback_path = os.pathsep.join([os.defpath, "/usr/local/bin", "/usr/bin", "/bin"])
    return shutil.which("git", path=fallback_path) or "git"


def run_git(git_args: List[str], *, cwd: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    cmd = [find_git_binary()]
    if cwd is not None:
        cmd.extend(["-C", cwd])
    cmd.extend(git_args)
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def find_prior_thread_worktree(runs_dir: Path, target_thread: Optional[str]) -> Optional[Dict[str, Any]]:
    if not runs_dir.is_dir() or not target_thread:
        return None
    candidates: List[Tuple[float, str, str, Dict[str, Any]]] = []
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return None

    for entry in entries:
        meta_file = entry / "meta.json"
        if not meta_file.is_file():
            continue
        try:
            mdata = json.loads(meta_file.read_text(encoding="utf-8"))
            mtime = meta_file.stat().st_mtime
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(mdata, dict):
            continue
        if target_thread != "last" and mdata.get("thread_id") != target_thread:
            continue
        wt = mdata.get("worktree_path")
        if not (isinstance(wt, str) and wt and os.path.isdir(wt) and not mdata.get("worktree_cleaned")):
            if target_thread == "last":
                # Still record newest overall run so we only reuse if the latest run had a worktree
                candidates.append((mtime, str(mdata.get("started_at") or ""), entry.name, mdata))
            continue
        candidates.append((mtime, str(mdata.get("started_at") or ""), entry.name, mdata))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    chosen = candidates[0][3]
    wt = chosen.get("worktree_path")
    if isinstance(wt, str) and wt and os.path.isdir(wt) and not chosen.get("worktree_cleaned"):
        return chosen
    return None


def prepare_workspace_and_sandbox(
    args: argparse.Namespace,
    *,
    home: Path,
    cache_root: Path,
    run_id: str,
    cwd_arg: Optional[str],
    target_cwd: str,
    target_thread: Optional[str],
) -> Dict[str, Any]:
    want_write = bool(getattr(args, "write", False))
    in_place = bool(getattr(args, "in_place", False))
    wt_override = getattr(args, "worktree_path", None)
    new_worktree = bool(getattr(args, "new_worktree", False))

    if not want_write:
        if in_place:
            raise ValueError("`--in-place` requires `--write`.")
        if wt_override:
            raise ValueError("`--worktree-path` requires `--write`.")
        if new_worktree:
            raise ValueError("`--new-worktree` requires `--write`.")
        return {
            "sandbox_mode": "read-only",
            "write_mode": None,
            "effective_cwd": target_cwd,
            "pass_cd": cwd_arg is not None,
            "worktree_path": None,
            "worktree_branch": None,
            "source_repo_root": None,
            "worktree_reused": False,
            "auto_skip_git": False,
        }

    if in_place:
        if wt_override or new_worktree:
            raise ValueError("Cannot combine `--in-place` with `--worktree-path` or `--new-worktree`.")
        git_chk = run_git(["rev-parse", "--is-inside-work-tree"], cwd=target_cwd)
        inside_git = git_chk.returncode == 0 and git_chk.stdout.strip() == "true"
        return {
            "sandbox_mode": "workspace-write",
            "write_mode": "in-place",
            "effective_cwd": target_cwd,
            "pass_cd": True,
            "worktree_path": None,
            "worktree_branch": None,
            "source_repo_root": None,
            "worktree_reused": False,
            "auto_skip_git": not inside_git,
        }

    if wt_override:
        if new_worktree:
            raise ValueError("Cannot combine `--worktree-path` and `--new-worktree`.")
        wt_dir = expand_path(wt_override, home)
        if not wt_dir.is_dir():
            raise ValueError(f"--worktree-path does not exist or is not a directory: {wt_override}")
        top_res = run_git(["rev-parse", "--show-toplevel"], cwd=str(wt_dir))
        if top_res.returncode != 0:
            raise ValueError(f"--worktree-path is not inside a Git worktree: {wt_override}")
        wt_root = Path(top_res.stdout.strip()).resolve()
        branch_res = run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=str(wt_root))
        wt_branch = branch_res.stdout.strip() if branch_res.returncode == 0 else None
        src_root: Optional[str] = None
        common_res = run_git(["rev-parse", "--git-common-dir"], cwd=str(wt_root))
        if common_res.returncode == 0 and common_res.stdout.strip():
            cdir = Path(common_res.stdout.strip())
            if not cdir.is_absolute():
                cdir = (wt_root / cdir).resolve()
            else:
                cdir = cdir.resolve()
            if cdir.name == ".git":
                src_root = str(cdir.parent)
        mapped_cwd = wt_dir.resolve()
        if cwd_arg is not None and src_root:
            req_cwd = Path(target_cwd).resolve()
            src_path = Path(src_root).resolve()
            if req_cwd.is_relative_to(src_path):
                cand = wt_root / req_cwd.relative_to(src_path)
                if cand.is_dir():
                    mapped_cwd = cand
        return {
            "sandbox_mode": "workspace-write",
            "write_mode": "worktree",
            "effective_cwd": str(mapped_cwd),
            "pass_cd": True,
            "worktree_path": str(wt_root),
            "worktree_branch": wt_branch,
            "source_repo_root": src_root,
            "worktree_reused": True,
            "auto_skip_git": False,
        }

    if args.subcommand in ("reply", "fork") and not new_worktree:
        prior = find_prior_thread_worktree(cache_root / "runs", target_thread)
        if prior is not None:
            wt_root = Path(prior["worktree_path"]).resolve()
            src_raw = prior.get("source_repo_root")
            src_path = Path(src_raw).resolve() if isinstance(src_raw, str) and src_raw else None
            wt_branch = prior.get("worktree_branch") if isinstance(prior.get("worktree_branch"), str) else None
            if cwd_arg is not None:
                req_cwd = Path(target_cwd).resolve()
                if req_cwd.is_relative_to(wt_root):
                    mapped = req_cwd
                elif src_path is not None and req_cwd.is_relative_to(src_path):
                    mapped = wt_root / req_cwd.relative_to(src_path)
                else:
                    mapped = wt_root
            else:
                prior_cwd = prior.get("cwd")
                if (
                    isinstance(prior_cwd, str)
                    and prior_cwd
                    and os.path.isdir(prior_cwd)
                    and Path(prior_cwd).resolve().is_relative_to(wt_root)
                ):
                    mapped = Path(prior_cwd).resolve()
                else:
                    mapped = wt_root
            if not mapped.is_dir():
                mapped = wt_root
            return {
                "sandbox_mode": "workspace-write",
                "write_mode": "worktree",
                "effective_cwd": str(mapped),
                "pass_cd": True,
                "worktree_path": str(wt_root),
                "worktree_branch": wt_branch,
                "source_repo_root": str(src_path) if src_path else None,
                "worktree_reused": True,
                "auto_skip_git": False,
            }

    top_res = run_git(["rev-parse", "--show-toplevel"], cwd=target_cwd)
    if top_res.returncode != 0:
        raise ValueError(
            f"`--write` isolates changes in a Git worktree by default, but {target_cwd!r} is not inside a Git "
            "repository. Pass `--write --in-place` to mutate a non-Git directory directly."
        )

    src_root_path = Path(top_res.stdout.strip()).resolve()
    req_resolved = Path(target_cwd).resolve()
    rel_sub = req_resolved.relative_to(src_root_path) if req_resolved.is_relative_to(src_root_path) else Path(".")

    wt_path = cache_root / "worktrees" / run_id
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    branch_name: Optional[str] = f"codex-delegate/{run_id}"

    add_res = run_git(["worktree", "add", "-b", branch_name, str(wt_path), "HEAD"], cwd=str(src_root_path))
    if add_res.returncode != 0:
        branch_name = None
        detach_res = run_git(["worktree", "add", "--detach", str(wt_path), "HEAD"], cwd=str(src_root_path))
        if detach_res.returncode != 0:
            raise ValueError(
                f"Failed to create isolated Git worktree at {wt_path}: {detach_res.stderr.strip() or add_res.stderr.strip()}"
            )

    mapped_dir = wt_path / rel_sub
    if not mapped_dir.is_dir():
        mapped_dir = wt_path

    return {
        "sandbox_mode": "workspace-write",
        "write_mode": "worktree",
        "effective_cwd": str(mapped_dir),
        "pass_cd": True,
        "worktree_path": str(wt_path),
        "worktree_branch": branch_name,
        "source_repo_root": str(src_root_path),
        "worktree_reused": False,
        "auto_skip_git": False,
    }


def build_exec_command(
    launcher: str,
    args: argparse.Namespace,
    *,
    home: Path,
    pass_cd: bool,
    effective_cwd: str,
    last_msg_path: Path,
    target_thread: Optional[str],
    sandbox_mode: str = "read-only",
    auto_skip_git: bool = False,
    review_args: Optional[List[str]] = None,
) -> List[str]:
    sub = args.subcommand
    cmd: List[str] = [launcher, "exec", "--color", "never"]
    if pass_cd or sub in ("review", "adversarial-review"):
        cmd.extend(["-C", effective_cwd])

    for raw_dir in getattr(args, "add_dirs", None) or []:
        d_path = expand_path(raw_dir, home)
        if not d_path.is_dir():
            raise ValueError(f"--add-dir does not exist or is not a directory: {raw_dir}")
        cmd.extend(["--add-dir", str(d_path)])

    if sub == "review":
        for raw_img in getattr(args, "images", None) or []:
            img_path = expand_path(raw_img, home)
            if not img_path.is_file():
                raise ValueError(f"--image does not exist or is not a file: {raw_img}")
            cmd.extend(["-i", str(img_path)])

    if sub in ("start", "adversarial-review"):
        cmd.extend(["--json", "-o", str(last_msg_path), "-s", sandbox_mode])
    elif sub == "reply":
        cmd.extend(["resume", "--json", "-o", str(last_msg_path)])
    elif sub == "fork":
        cmd.extend(["fork", "--json", "-o", str(last_msg_path)])
    elif sub == "review":
        cmd.extend(["review", "--json", "-o", str(last_msg_path)])
    else:
        raise ValueError(f"Unsupported execution subcommand: {sub}")

    model = getattr(args, "model", None)
    if model is not None:
        if not model.strip():
            raise ValueError("--model must be a non-empty string.")
        cmd.extend(["-m", model.strip()])

    effort = getattr(args, "reasoning_effort", None)
    if effort is not None:
        effort_clean = effort.strip()
        if effort_clean not in VALID_REASONING_EFFORTS:
            raise ValueError(
                f"--reasoning-effort must be one of {sorted(VALID_REASONING_EFFORTS)}, got {effort!r}."
            )
        cmd.extend(["-c", f'model_reasoning_effort="{effort_clean}"'])

    if sub != "review":
        for raw_img in getattr(args, "images", None) or []:
            img_path = expand_path(raw_img, home)
            if not img_path.is_file():
                raise ValueError(f"--image does not exist or is not a file: {raw_img}")
            cmd.extend(["-i", str(img_path)])

    if bool(getattr(args, "skip_git_repo_check", False)) or auto_skip_git:
        cmd.append("--skip-git-repo-check")

    for item in getattr(args, "config_overrides", None) or []:
        if "=" not in item:
            raise ValueError(f"Invalid -c/--config override (expected key=value): {item!r}")
        cfg_key = item.split("=", 1)[0].strip()
        if not cfg_key:
            raise ValueError(f"Invalid -c/--config override with empty key: {item!r}")
        if cfg_key == "sandbox_mode" or cfg_key.startswith("sandbox_mode."):
            raise ValueError(
                "Overriding `sandbox_mode` via -c/--config is forbidden; sandboxing is enforced by codex_run.py."
            )
        cmd.extend(["-c", item])

    if sub in ("reply", "fork"):
        cmd.extend(["-c", f'sandbox_mode="{sandbox_mode}"'])
        assert target_thread is not None
        if sub == "reply" and target_thread == "last":
            cmd.append("--last")
        else:
            cmd.append(target_thread)
        cmd.append("-")
    elif sub == "review":
        cmd.extend(["-c", 'sandbox_mode="read-only"'])
        cmd.extend(review_args or ["--uncommitted"])
    else:
        cmd.append("-")

    return cmd


def is_pgid_alive(pgid: int) -> bool:
    if pgid <= 0:
        return False
    proc_root = Path("/proc")
    if proc_root.is_dir():
        try:
            for entry in proc_root.iterdir():
                if not entry.name.isdigit():
                    continue
                stat_file = entry / "stat"
                try:
                    stat_text = stat_file.read_text(encoding="utf-8")
                except OSError:
                    continue
                rparen = stat_text.rfind(")")
                if rparen == -1:
                    continue
                fields = stat_text[rparen + 1 :].split()
                if len(fields) >= 3 and fields[0] != "Z":
                    try:
                        if int(fields[2]) == pgid:
                            return True
                    except ValueError:
                        continue
            return False
        except OSError:
            pass
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_pgid_by_id(pgid: Optional[int], pid: Optional[int]) -> None:
    target_pgid = pgid if isinstance(pgid, int) and pgid > 0 else (pid if isinstance(pid, int) and pid > 0 else None)
    if target_pgid is not None:
        try:
            os.killpg(target_pgid, signal.SIGTERM)
        except OSError:
            if isinstance(pid, int) and pid > 0:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass

        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if not is_pgid_alive(target_pgid):
                return
            time.sleep(0.05)

        try:
            os.killpg(target_pgid, signal.SIGKILL)
        except OSError:
            if isinstance(pid, int) and pid > 0:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline:
            if not is_pgid_alive(target_pgid):
                return
            time.sleep(0.05)


def terminate_process_group(proc: subprocess.Popen) -> None:
    terminate_pgid_by_id(proc.pid, proc.pid)
    if proc.poll() is None:
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass


def rollback_created_worktree(ws: Dict[str, Any], worktrees_root: Path) -> None:
    if ws.get("write_mode") != "worktree" or ws.get("worktree_reused"):
        return
    wt_raw = ws.get("worktree_path")
    src_root = ws.get("source_repo_root")
    wt_branch = ws.get("worktree_branch")
    if isinstance(wt_raw, str) and wt_raw:
        if isinstance(src_root, str) and src_root and os.path.isdir(src_root):
            if os.path.exists(wt_raw):
                rm_res = run_git(["worktree", "remove", "--force", wt_raw], cwd=src_root)
                if rm_res.returncode != 0 and Path(wt_raw).resolve().is_relative_to(worktrees_root.resolve()):
                    shutil.rmtree(wt_raw, ignore_errors=True)
            run_git(["worktree", "prune"], cwd=src_root)
            if isinstance(wt_branch, str) and wt_branch.startswith("codex-delegate/"):
                run_git(["branch", "-D", wt_branch], cwd=src_root)
        elif os.path.exists(wt_raw) and Path(wt_raw).resolve().is_relative_to(worktrees_root.resolve()):
            shutil.rmtree(wt_raw, ignore_errors=True)


def execute_codex_run(args: argparse.Namespace) -> int:
    home = get_home_dir()
    is_review_sub = args.subcommand in ("review", "adversarial-review")

    try:
        target_thread, stdin_marker = resolve_target_thread_and_marker(args)
        args.stdin_marker = stdin_marker
        if not is_review_sub:
            prompt_text = read_prompt_input(args, home)
        else:
            prompt_text = ""
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    max_inline_bytes = getattr(args, "max_inline_bytes", DEFAULT_MAX_INLINE_BYTES)
    if max_inline_bytes <= 0:
        sys.stderr.write("Error: --max-inline-bytes must be > 0.\n")
        return 2

    timeout_seconds = getattr(args, "timeout", None)
    if timeout_seconds is not None and (
        math.isnan(timeout_seconds) or math.isinf(timeout_seconds) or timeout_seconds <= 0
    ):
        sys.stderr.write("Error: --timeout must be a positive number of seconds (> 0).\n")
        return 2

    cwd_arg = getattr(args, "cwd", None)
    if cwd_arg is not None:
        cwd_path = expand_path(cwd_arg, home)
        if not cwd_path.is_dir():
            sys.stderr.write(f"Error: --cwd does not exist or is not a directory: {cwd_arg}\n")
            return 2
        target_cwd = str(cwd_path)
    else:
        target_cwd = os.getcwd()

    nvm_candidates = discover_nvm_codex_bins(home)
    launcher, _ = resolve_codex_launcher(home, nvm_candidates)
    if not launcher or not (os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
        sys.stderr.write("Error: Codex CLI binary not found. Run `codex_run.py status` to inspect launcher discovery.\n")
        return 127
    env = build_codex_env(home, nvm_candidates)

    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    run_id = make_run_id(args.subcommand)
    run_dir = cache_root / "runs" / run_id
    last_msg_path = run_dir / "last_message.md"

    try:
        ws = prepare_workspace_and_sandbox(
            args,
            home=home,
            cache_root=cache_root,
            run_id=run_id,
            cwd_arg=cwd_arg,
            target_cwd=target_cwd,
            target_thread=target_thread,
        )
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    effective_cwd = ws["effective_cwd"]
    sandbox_mode = ws["sandbox_mode"]

    review_req: Optional[Dict[str, Any]] = None
    stdin_payload = prompt_text
    prompt_record = prompt_text
    if is_review_sub:
        try:
            review_req = resolve_review_request(args, home=home, effective_cwd=effective_cwd)
        except ValueError as exc:
            rollback_created_worktree(ws, cache_root / "worktrees")
            sys.stderr.write(f"Error: {exc}\n")
            return 2
        stdin_payload = review_req["stdin_payload"]
        prompt_record = review_req["prompt_record"]

    try:
        cmd = build_exec_command(
            launcher,
            args,
            home=home,
            pass_cd=ws["pass_cd"],
            effective_cwd=effective_cwd,
            last_msg_path=last_msg_path,
            target_thread=target_thread,
            sandbox_mode=sandbox_mode,
            auto_skip_git=ws["auto_skip_git"],
            review_args=review_req["review_args"] if review_req is not None else None,
        )
    except ValueError as exc:
        rollback_created_worktree(ws, cache_root / "worktrees")
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = run_dir / "prompt.txt"
    events_path = run_dir / "events.jsonl"
    stderr_path = run_dir / "stderr.log"
    meta_path = run_dir / "meta.json"

    prompt_path.write_text(prompt_record, encoding="utf-8")
    events_path.write_text("", encoding="utf-8")
    stderr_path.write_text("", encoding="utf-8")

    paths_record = {
        "run_dir": str(run_dir),
        "prompt": str(prompt_path),
        "last_message": str(last_msg_path),
        "events": str(events_path),
        "stderr": str(stderr_path),
        "meta": str(meta_path),
    }

    started_wall = time.monotonic()
    started_iso = utc_now_iso()
    meta: Dict[str, Any] = {
        "run_id": run_id,
        "subcommand": args.subcommand,
        "status": "running",
        "thread_id": target_thread if (args.subcommand == "reply" and target_thread != "last") else None,
        "parent_thread_id": target_thread,
        "fresh_thread": True if args.subcommand in ("start", "review", "adversarial-review") else False,
        "spec_path": review_req["spec_path"] if review_req is not None else None,
        "sandbox_mode": sandbox_mode,
        "write_mode": ws["write_mode"],
        "model": getattr(args, "model", None),
        "reasoning_effort": getattr(args, "reasoning_effort", None),
        "cwd": effective_cwd,
        "source_repo_root": ws["source_repo_root"],
        "worktree_path": ws["worktree_path"],
        "worktree_branch": ws["worktree_branch"],
        "worktree_reused": ws["worktree_reused"],
        "worktree_cleaned": False if ws["write_mode"] == "worktree" else None,
        "launcher_path": launcher,
        "command": cmd,
        "runner_pid": os.getpid(),
        "pid": None,
        "pgid": None,
        "exit_code": None,
        "timed_out": False,
        "timeout_seconds": getattr(args, "timeout", None),
        "started_at": started_iso,
        "finished_at": None,
        "duration_seconds": None,
        "token_usage": None,
        "errors": [],
        "output_bytes": 0,
        "truncated": False,
        "paths": paths_record,
    }
    write_json_atomic(meta_path, meta)

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=effective_cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        meta["status"] = "failed"
        meta["finished_at"] = utc_now_iso()
        meta["errors"] = [f"Failed to launch Codex CLI: {exc}"]
        last_msg_path.write_text("", encoding="utf-8")
        write_json_atomic(meta_path, meta)
        sys.stderr.write(f"Error: Failed to launch Codex CLI: {exc}\n")
        return 127

    meta["pid"] = proc.pid
    meta["pgid"] = proc.pid
    write_json_atomic(meta_path, meta)

    stdout_chunks: List[str] = []
    stderr_chunks: List[str] = []

    def feed_stdin() -> None:
        assert proc.stdin is not None
        try:
            if stdin_payload:
                proc.stdin.write(stdin_payload)
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def drain_stdout() -> None:
        assert proc.stdout is not None
        with events_path.open("w", encoding="utf-8") as ef:
            for line in proc.stdout:
                stdout_chunks.append(line)
                ef.write(line)
                ef.flush()

    def drain_stderr() -> None:
        assert proc.stderr is not None
        with stderr_path.open("w", encoding="utf-8") as sf:
            for line in proc.stderr:
                clean = strip_ansi(line)
                stderr_chunks.append(clean)
                sf.write(clean)
                sf.flush()

    t_in = threading.Thread(target=feed_stdin, daemon=True)
    t_out = threading.Thread(target=drain_stdout, daemon=True)
    t_err = threading.Thread(target=drain_stderr, daemon=True)
    t_in.start()
    t_out.start()
    t_err.start()

    timed_out = False
    cancelled_by_signal: Optional[int] = None

    def _on_signal(signum: int, _frame: Any) -> None:
        nonlocal cancelled_by_signal
        if cancelled_by_signal is not None:
            return
        cancelled_by_signal = signum
        terminate_process_group(proc)

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)
    try:
        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            terminate_process_group(proc)
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)

    t_in.join(timeout=2)
    t_out.join(timeout=2)
    t_err.join(timeout=2)

    raw_events = "".join(stdout_chunks)
    clean_stderr = "".join(stderr_chunks).strip()
    parsed = parse_events_jsonl(raw_events)
    resolved_tid = parsed["thread_id"] or (
        target_thread if (args.subcommand == "reply" and target_thread != "last") else None
    )

    body = ""
    if last_msg_path.is_file():
        body = last_msg_path.read_text(encoding="utf-8", errors="replace")
    if not body.strip() and parsed["agent_messages"]:
        body = "\n\n".join(parsed["agent_messages"])
        last_msg_path.write_text(body, encoding="utf-8")
    elif not last_msg_path.is_file():
        last_msg_path.write_text("", encoding="utf-8")

    external_cancel = (run_dir / "cancel.requested").is_file()
    was_cancelled = cancelled_by_signal is not None or external_cancel

    errors_list = list(parsed["errors"])
    if was_cancelled:
        status = "cancelled"
        final_rc = (128 + cancelled_by_signal) if cancelled_by_signal is not None else 143
        if cancelled_by_signal is not None:
            errors_list.append(f"Terminated by signal {cancelled_by_signal}.")
        else:
            errors_list.append("Cancelled via codex_run.py cancel.")
    elif timed_out:
        status = "timed_out"
        final_rc = 124
        errors_list.append(f"Codex run timed out after {timeout_seconds}s.")
    elif proc.returncode == 0:
        status = "succeeded"
        final_rc = 0
    else:
        status = "failed"
        final_rc = proc.returncode if proc.returncode is not None else 1

    output_bytes = len(body.encode("utf-8"))
    rendered_body, truncated = render_output_body(body, last_msg_path, max_inline_bytes)
    meta.update(
        {
            "status": status,
            "thread_id": resolved_tid,
            "exit_code": final_rc if timed_out or was_cancelled else proc.returncode,
            "timed_out": timed_out,
            "finished_at": utc_now_iso(),
            "duration_seconds": round(time.monotonic() - started_wall, 3),
            "token_usage": parsed["token_usage"],
            "errors": errors_list,
            "output_bytes": output_bytes,
            "truncated": truncated,
        }
    )
    write_json_atomic(meta_path, meta)
    prune_run_cache(cache_root / "runs", preserve_run_id=run_id)

    tok_str = format_token_summary(parsed["token_usage"])
    tid_str = resolved_tid or "none"
    wt_part = f" | worktree={ws['worktree_path']}" if ws["worktree_path"] else ""
    header = (
        f"[codex-delegate | run_id={run_id} | thread_id={tid_str} | "
        f"status={status}{wt_part} | tokens({tok_str}) | output={last_msg_path}]"
    )

    sections: List[str] = [header]
    if status != "succeeded":
        diag_lines = [f"Run {status} (exit_code={meta['exit_code']})."]
        if errors_list:
            diag_lines.append("Errors: " + "; ".join(errors_list))
        if clean_stderr:
            diag_lines.append(f"Stderr tail ({stderr_path}):\n{clean_stderr[-1500:]}")
        sections.append("\n".join(diag_lines))
    if rendered_body:
        sections.append(rendered_body)

    sys.stdout.write("\n\n".join(sections) + "\n")
    return final_rc


def validate_run_id_token(raw_id: str) -> str:
    rid = raw_id.strip()
    if not rid or "/" in rid or "\\" in rid or ".." in rid:
        raise ValueError(f"Invalid run_id: {raw_id!r}")
    return rid


def is_meta_run_active(mdata: Dict[str, Any]) -> bool:
    if mdata.get("status") != "running":
        return False
    pid = mdata.get("pid")
    if isinstance(pid, int) and is_pid_alive(pid):
        return True
    runner_pid = mdata.get("runner_pid")
    if pid is None and isinstance(runner_pid, int) and is_pid_alive(runner_pid):
        return True
    return False


def infer_source_repo_from_worktree(wt_path: Path) -> Optional[str]:
    if not wt_path.is_dir():
        return None
    common_res = run_git(["rev-parse", "--git-common-dir"], cwd=str(wt_path))
    if common_res.returncode != 0 or not common_res.stdout.strip():
        return None
    cdir = Path(common_res.stdout.strip())
    if not cdir.is_absolute():
        cdir = (wt_path / cdir).resolve()
    else:
        cdir = cdir.resolve()
    if cdir.name == ".git":
        return str(cdir.parent)
    return None


def handle_cancel(args: argparse.Namespace) -> int:
    home = get_home_dir()
    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    runs_dir = cache_root / "runs"

    raw_ids = list(getattr(args, "run_ids", []) or [])
    opt_id = getattr(args, "run_id_opt", None)
    if opt_id:
        raw_ids.append(opt_id)
    cancel_all = bool(getattr(args, "all", False))

    if cancel_all and raw_ids:
        sys.stderr.write("Error: Cannot combine `<run_id>` with `--all`.\n")
        return 2
    if not cancel_all and not raw_ids:
        sys.stderr.write("Error: `cancel` requires `<run_id>` or `--all`.\n")
        return 2

    try:
        target_ids = [validate_run_id_token(r) for r in raw_ids]
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    cancelled: List[str] = []
    already_finished: List[str] = []
    errors: List[str] = []

    if cancel_all:
        candidate_ids: List[str] = []
        if runs_dir.is_dir():
            for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name):
                mfile = entry / "meta.json"
                if not mfile.is_file():
                    continue
                try:
                    mdata = json.loads(mfile.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(mdata, dict) and mdata.get("status") == "running":
                    candidate_ids.append(entry.name)
    else:
        candidate_ids = target_ids

    for rid in candidate_ids:
        run_dir = runs_dir / rid
        meta_path = run_dir / "meta.json"
        if not meta_path.is_file():
            msg = f"Run not found: {rid}"
            errors.append(msg)
            sys.stderr.write(f"Error: {msg}\n")
            continue

        try:
            mdata = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to read meta.json for {rid}: {exc}"
            errors.append(msg)
            sys.stderr.write(f"Error: {msg}\n")
            continue

        if not isinstance(mdata, dict):
            msg = f"Corrupt meta.json for {rid}"
            errors.append(msg)
            sys.stderr.write(f"Error: {msg}\n")
            continue

        cur_status = mdata.get("status")
        if cur_status != "running":
            already_finished.append(rid)
            continue

        # Mark cancellation intent before signaling so wrapper process records status="cancelled"
        try:
            (run_dir / "cancel.requested").write_text(utc_now_iso() + "\n", encoding="utf-8")
        except OSError:
            pass

        pid = mdata.get("pid") if isinstance(mdata.get("pid"), int) else None
        pgid = mdata.get("pgid") if isinstance(mdata.get("pgid"), int) else pid
        runner_pid = mdata.get("runner_pid") if isinstance(mdata.get("runner_pid"), int) else None

        if runner_pid and runner_pid != os.getpid() and is_pid_alive(runner_pid):
            try:
                os.kill(runner_pid, signal.SIGTERM)
            except OSError:
                pass

        terminate_pgid_by_id(pgid, pid)

        if runner_pid and runner_pid != os.getpid():
            wait_deadline = time.monotonic() + 1.0
            while time.monotonic() < wait_deadline and is_pid_alive(runner_pid):
                time.sleep(0.03)

        # Ensure meta.json reflects status == "cancelled" even if wrapper had already died
        try:
            latest = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(latest, dict):
                mdata = latest
        except (OSError, json.JSONDecodeError):
            pass

        if mdata.get("status") != "cancelled":
            mdata["status"] = "cancelled"
            if mdata.get("finished_at") is None:
                mdata["finished_at"] = utc_now_iso()
            if mdata.get("exit_code") is None:
                mdata["exit_code"] = 143
            errs = list(mdata.get("errors") or [])
            if not any("cancel" in str(e).lower() or "signal" in str(e).lower() for e in errs):
                errs.append("Cancelled via codex_run.py cancel.")
            mdata["errors"] = errs
            write_json_atomic(meta_path, mdata)

        cancelled.append(rid)

    ok = len(errors) == 0
    payload = {
        "ok": ok,
        "cancelled": cancelled,
        "already_finished": already_finished,
        "errors": errors,
    }
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return 0 if ok else 1


def handle_cleanup(args: argparse.Namespace) -> int:
    home = get_home_dir()
    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    runs_dir = cache_root / "runs"
    worktrees_root = cache_root / "worktrees"

    raw_ids = list(getattr(args, "run_ids", []) or [])
    opt_id = getattr(args, "run_id_opt", None)
    if opt_id:
        raw_ids.append(opt_id)
    clean_all = bool(getattr(args, "all", False))
    force = bool(getattr(args, "force", False))

    if clean_all and raw_ids:
        sys.stderr.write("Error: Cannot combine `<run_id>` with `--all`.\n")
        return 2
    if not clean_all and not raw_ids:
        sys.stderr.write("Error: `cleanup` requires `<run_id>` or `--all`.\n")
        return 2

    try:
        target_ids = [validate_run_id_token(r) for r in raw_ids]
    except ValueError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2

    all_metas: Dict[str, Tuple[Path, Dict[str, Any]]] = {}
    if runs_dir.is_dir():
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name):
            mfile = entry / "meta.json"
            if not mfile.is_file():
                continue
            try:
                mdata = json.loads(mfile.read_text(encoding="utf-8"))
                if isinstance(mdata, dict):
                    all_metas[entry.name] = (mfile, mdata)
            except (OSError, json.JSONDecodeError):
                continue

    cleaned_ids: List[str] = []
    cleaned_worktrees: List[str] = []
    skipped: List[Dict[str, Any]] = []
    errors: List[str] = []
    processed_wt_paths: set[str] = set()

    if clean_all:
        candidate_ids = list(all_metas.keys())
        if worktrees_root.is_dir():
            for wt_entry in sorted(worktrees_root.iterdir(), key=lambda p: p.name):
                if wt_entry.is_dir() and wt_entry.name not in all_metas:
                    candidate_ids.append(wt_entry.name)
    else:
        candidate_ids = target_ids

    for rid in candidate_ids:
        meta_pair = all_metas.get(rid)
        fallback_wt = worktrees_root / rid
        if meta_pair is None and not fallback_wt.exists():
            if not clean_all:
                msg = f"Run not found: {rid}"
                errors.append(msg)
                sys.stderr.write(f"Error: {msg}\n")
            continue

        mdata = meta_pair[1] if meta_pair is not None else {}
        wt_raw = mdata.get("worktree_path")
        if not isinstance(wt_raw, str) or not wt_raw:
            if fallback_wt.is_dir():
                wt_raw = str(fallback_wt)
            else:
                if not clean_all:
                    skipped.append({"run_id": rid, "reason": "no_worktree"})
                continue

        wt_resolved_str = str(Path(wt_raw).resolve())
        if wt_resolved_str in processed_wt_paths:
            if mdata.get("worktree_cleaned") and rid not in cleaned_ids:
                cleaned_ids.append(rid)
            continue

        if mdata.get("worktree_cleaned") and not os.path.exists(wt_raw):
            if not clean_all:
                skipped.append({"run_id": rid, "worktree_path": wt_raw, "reason": "already_cleaned"})
            continue

        # Check whether any run sharing this worktree is still actively running
        sharing_runs = [
            (other_rid, other_mfile, other_meta)
            for other_rid, (other_mfile, other_meta) in all_metas.items()
            if isinstance(other_meta.get("worktree_path"), str)
            and other_meta["worktree_path"]
            and str(Path(other_meta["worktree_path"]).resolve()) == wt_resolved_str
        ]
        active_holders = [other_rid for other_rid, _, other_meta in sharing_runs if is_meta_run_active(other_meta)]
        if active_holders and not force:
            skipped.append(
                {
                    "run_id": rid,
                    "worktree_path": wt_raw,
                    "reason": "active_run",
                    "active_runs": active_holders,
                }
            )
            if not clean_all:
                msg = f"Run {active_holders[0]} is still active; cancel it first or pass --force."
                errors.append(msg)
                sys.stderr.write(f"Error: {msg}\n")
            continue

        src_root = mdata.get("source_repo_root") if isinstance(mdata.get("source_repo_root"), str) else None
        if not src_root:
            for _, _, other_meta in sharing_runs:
                if isinstance(other_meta.get("source_repo_root"), str) and other_meta["source_repo_root"]:
                    src_root = other_meta["source_repo_root"]
                    break
        if not src_root or not os.path.isdir(src_root):
            src_root = infer_source_repo_from_worktree(Path(wt_raw))

        wt_branch = mdata.get("worktree_branch") if isinstance(mdata.get("worktree_branch"), str) else None
        if not wt_branch:
            for _, _, other_meta in sharing_runs:
                if isinstance(other_meta.get("worktree_branch"), str) and other_meta["worktree_branch"]:
                    wt_branch = other_meta["worktree_branch"]
                    break
        if not wt_branch and fallback_wt.name == rid:
            wt_branch = f"codex-delegate/{rid}"

        if src_root and Path(src_root).resolve() == Path(wt_raw).resolve():
            msg = f"Refusing to delete primary repository root {src_root!r}."
            errors.append(msg)
            sys.stderr.write(f"Error: {msg}\n")
            continue

        wt_under_cache = Path(wt_raw).resolve().is_relative_to(worktrees_root.resolve())
        if src_root and os.path.isdir(src_root):
            if os.path.exists(wt_raw):
                rm_res = run_git(["worktree", "remove", "--force", wt_raw], cwd=src_root)
                if rm_res.returncode != 0 and wt_under_cache:
                    shutil.rmtree(wt_raw, ignore_errors=True)
            run_git(["worktree", "prune"], cwd=src_root)
            if wt_branch and wt_branch.startswith("codex-delegate/"):
                run_git(["branch", "-D", wt_branch], cwd=src_root)
        elif os.path.exists(wt_raw) and wt_under_cache:
            shutil.rmtree(wt_raw, ignore_errors=True)

        if os.path.exists(wt_raw):
            msg = f"Failed to remove worktree directory: {wt_raw}"
            errors.append(msg)
            sys.stderr.write(f"Error: {msg}\n")
            continue

        processed_wt_paths.add(wt_resolved_str)
        cleaned_worktrees.append(wt_raw)
        cleaned_at = utc_now_iso()
        if sharing_runs:
            for other_rid, other_mfile, other_meta in sharing_runs:
                other_meta["worktree_cleaned"] = True
                other_meta["worktree_cleaned_at"] = cleaned_at
                write_json_atomic(other_mfile, other_meta)
                if other_rid not in cleaned_ids:
                    cleaned_ids.append(other_rid)
        else:
            cleaned_ids.append(rid)

    ok = len(errors) == 0
    payload = {
        "ok": ok,
        "cleaned": cleaned_ids,
        "cleaned_worktrees": cleaned_worktrees,
        "skipped": skipped,
        "errors": errors,
    }
    sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return 0 if ok else 1


def add_execution_arguments(sub: argparse.ArgumentParser) -> None:
    prompt_group = sub.add_mutually_exclusive_group()
    prompt_group.add_argument("--prompt-file", help="Read prompt text from UTF-8 file (or '-' for stdin).")
    prompt_group.add_argument("--prompt", help="Inline prompt text (or '-' for stdin).")
    sub.add_argument("--cwd", "-C", help="Working directory for the Codex run.")
    sub.add_argument("--add-dir", dest="add_dirs", action="append", default=[], help="Additional directory path.")
    sub.add_argument("--model", "-m", help="Override Codex model name.")
    sub.add_argument("--reasoning-effort", help="Override model reasoning effort (low, medium, high, xhigh).")
    sub.add_argument("--image", "-i", dest="images", action="append", default=[], help="Attach image file(s).")
    sub.add_argument("--skip-git-repo-check", action="store_true", help="Allow running outside a Git repository.")
    sub.add_argument(
        "-c",
        "--config",
        dest="config_overrides",
        action="append",
        default=[],
        help="Codex config override key=value (repeatable; sandbox_mode is disallowed).",
    )
    sub.add_argument("--timeout", type=float, default=None, help="Optional timeout in seconds (default: unbounded).")


def add_write_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--write",
        action="store_true",
        help="Authorize workspace mutations (isolated in a Git worktree by default unless --in-place is set).",
    )
    sub.add_argument(
        "--in-place",
        action="store_true",
        help="With --write, mutate the target working directory directly instead of creating a Git worktree.",
    )
    sub.add_argument(
        "--worktree-path",
        help="With --write, reuse an existing delegated Git worktree path.",
    )
    sub.add_argument(
        "--new-worktree",
        action="store_true",
        help="With --write on reply/fork, create a fresh Git worktree instead of reusing the thread's worktree.",
    )


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--cache-dir",
        default=argparse.SUPPRESS,
        help="Override external cache directory (default: $CODEX_DELEGATE_CACHE_DIR or ~/.cache/codex-delegate).",
    )
    common.add_argument(
        "--max-inline-bytes",
        type=int,
        default=argparse.SUPPRESS,
        help="Maximum response bytes returned inline before head/tail truncation (default: 8192).",
    )

    parser = argparse.ArgumentParser(
        prog="codex_run.py",
        description="Zero-dependency Delegation Runner CLI for Codex Thread execution.",
        parents=[common],
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    subparsers.add_parser(
        "status",
        parents=[common],
        help="Inspect Codex CLI launcher resolution, proxy wrapper, version, and config defaults.",
    )

    start_parser = subparsers.add_parser(
        "start",
        parents=[common],
        help="Start a new Codex Thread (read-only by default; isolated Git worktree with --write).",
    )
    add_execution_arguments(start_parser)
    add_write_arguments(start_parser)
    start_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Explicitly confirm starting a brand-new Codex Thread.",
    )
    start_parser.add_argument(
        "stdin_marker",
        nargs="?",
        default=None,
        help="Optional '-' marker indicating prompt should be read from stdin.",
    )

    reply_parser = subparsers.add_parser(
        "reply",
        parents=[common],
        help="Continue an existing Codex Thread (read-only by default; isolated Git worktree with --write).",
    )
    reply_parser.add_argument("--thread-id", dest="thread_id_opt", help="Target Codex Thread ID (or 'last').")
    reply_parser.add_argument("--last", action="store_true", help="Resume the most recent Codex Thread.")
    add_execution_arguments(reply_parser)
    add_write_arguments(reply_parser)
    reply_parser.add_argument(
        "pos_args",
        nargs="*",
        help="Target <thread_id> (or 'last') and optional '-' stdin marker.",
    )

    fork_parser = subparsers.add_parser(
        "fork",
        parents=[common],
        help="Fork an existing Codex Thread into a new Codex Thread.",
    )
    fork_parser.add_argument("--thread-id", dest="thread_id_opt", help="Source Codex Thread ID to fork.")
    add_execution_arguments(fork_parser)
    add_write_arguments(fork_parser)
    fork_parser.add_argument(
        "pos_args",
        nargs="*",
        help="Source <thread_id> and optional '-' stdin marker.",
    )

    review_parser = subparsers.add_parser(
        "review",
        parents=[common],
        help="Run a read-only Codex code review (--uncommitted, --base, --commit, or custom instructions).",
    )
    add_execution_arguments(review_parser)
    review_parser.add_argument(
        "--uncommitted",
        action="store_true",
        help="Review staged, unstaged, and untracked changes (default when no target or prompt is passed).",
    )
    review_parser.add_argument("--base", help="Review changes against the given base branch/ref.")
    review_parser.add_argument("--commit", help="Review changes introduced by a commit SHA.")
    review_parser.add_argument("--title", help="Optional commit/PR title to display in the review summary.")
    review_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Explicitly confirm running in a fresh read-only Codex Thread.",
    )
    review_parser.add_argument(
        "stdin_marker",
        nargs="?",
        default=None,
        help="Optional '-' marker indicating custom review instructions should be read from stdin.",
    )

    adv_parser = subparsers.add_parser(
        "adversarial-review",
        parents=[common],
        help="Run a fresh read-only skeptical architecture/risk review with file:line grounding and optional --spec.",
    )
    add_execution_arguments(adv_parser)
    adv_parser.add_argument(
        "--spec",
        help="Optional specification or Resolution Brief file path to verify the diff against.",
    )
    adv_parser.add_argument(
        "--uncommitted",
        action="store_true",
        help="Focus review on staged, unstaged, and untracked working-tree changes.",
    )
    adv_parser.add_argument("--base", help="Focus review on changes against the given base branch/ref.")
    adv_parser.add_argument("--commit", help="Focus review on changes introduced by a commit SHA.")
    adv_parser.add_argument(
        "--fresh",
        action="store_true",
        default=True,
        help="Run in a brand-new fresh Codex Thread (always enforced on adversarial-review per ADR-0002).",
    )
    adv_parser.add_argument(
        "stdin_marker",
        nargs="?",
        default=None,
        help="Optional '-' marker indicating additional focus instructions should be read from stdin.",
    )

    cancel_parser = subparsers.add_parser(
        "cancel",
        parents=[common],
        help="Terminate active Codex run process groups cleanly and mark meta.json cancelled.",
    )
    cancel_parser.add_argument("--run-id", dest="run_id_opt", help="Specific active run_id to cancel.")
    cancel_parser.add_argument("--all", action="store_true", help="Cancel all actively running Codex runs.")
    cancel_parser.add_argument("--json", action="store_true", help="Emit JSON output (default).")
    cancel_parser.add_argument("run_ids", nargs="*", help="One or more active <run_id> values to cancel.")

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        parents=[common],
        help="Remove temporary delegated Git worktrees safely without harming the primary checkout.",
    )
    cleanup_parser.add_argument("--run-id", dest="run_id_opt", help="Specific run_id worktree to clean up.")
    cleanup_parser.add_argument("--all", action="store_true", help="Clean up all inactive delegated worktrees.")
    cleanup_parser.add_argument("--force", action="store_true", help="Force removal even if run is marked active.")
    cleanup_parser.add_argument("--json", action="store_true", help="Emit JSON output (default).")
    cleanup_parser.add_argument("run_ids", nargs="*", help="One or more <run_id> values to clean up.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.subcommand == "status":
        return handle_status(args)
    if args.subcommand == "cancel":
        return handle_cancel(args)
    if args.subcommand == "cleanup":
        return handle_cleanup(args)
    if args.subcommand in ("start", "reply", "fork", "review", "adversarial-review"):
        return execute_codex_run(args)
    parser.error(f"Unknown subcommand: {args.subcommand}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
