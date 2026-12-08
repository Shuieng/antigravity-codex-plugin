#!/usr/bin/env python3
"""Zero-dependency Delegation Runner CLI for asynchronous Codex Thread execution."""

from __future__ import annotations

import argparse
import codecs
import contextlib
from datetime import date, datetime, time as dt_time, timezone
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import io
import json
import math
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]
import traceback
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Tuple
import urllib.parse
import uuid
from xml.sax.saxutils import escape as xml_escape, quoteattr as xml_quoteattr

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
SandboxMode = Literal["read-only", "workspace-write"]
TimeoutReason = Literal["wall", "idle"]
RunStatus = Literal["running", "succeeded", "failed", "cancelled", "timed_out"]

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
ANSI_PREFIX_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*)?")
STDERR_TAIL_BYTES = 64 * 1024
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
DEFAULT_MAX_INLINE_BYTES = 8192
DEFAULT_CACHE_MAX_AGE_DAYS = 14.0
DEFAULT_CACHE_MAX_RUNS = 100
DELEGATE_DEPTH_ENV = "CODEX_DELEGATE_DEPTH"
VALID_REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
MODELS_CACHE_MAX_BYTES = 4 * 1024 * 1024
MODEL_CATALOG_FIELD_TYPES = {
    "display_name": str,
    "visibility": str,
    "default_reasoning_level": str,
    "supported_reasoning_levels": list,
    "service_tiers": list,
    "additional_speed_tiers": list,
    "context_window": int,
}


def normalize_review_lang(raw: Optional[str]) -> Optional[str]:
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


def _parse_delegate_depth() -> int:
    raw = os.environ.get(DELEGATE_DEPTH_ENV, "").strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 1


def build_codex_env(home: Path, nvm_candidates: Optional[List[Dict[str, Any]]] = None) -> Dict[str, str]:
    env = os.environ.copy()
    env.pop("CODEX_THREAD_ID", None)
    env.pop("CODEX_SESSION_ID", None)
    env["NO_COLOR"] = "1"
    env[DELEGATE_DEPTH_ENV] = str(_parse_delegate_depth() + 1)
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
        has_sep = (os.sep in override) or bool(os.altsep and os.altsep in override)
        if override.startswith("~") or has_sep:
            return str(expand_path(override, home)), "CODEX_BIN"
        found = shutil.which(override, path=os.environ.get("PATH"))
        return (os.path.abspath(found) if found else override), "CODEX_BIN"

    local_launcher = home / ".local" / "bin" / "codex"
    if local_launcher.is_file() and os.access(local_launcher, os.X_OK):
        return str(local_launcher), "local_launcher"

    if nvm_candidates:
        return nvm_candidates[0]["binary_path"], "nvm"

    sys_found = shutil.which("codex", path=os.environ.get("PATH"))
    if sys_found:
        return sys_found, "system_path"

    if sys.platform == "darwin":
        app_binary = Path("Applications/Codex.app/Contents/Resources/codex")
        for candidate in (Path("/") / app_binary, home / app_binary):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate), "macos_app"

    return None, "missing"


def _is_shell_wrapper_head(head: bytes) -> bool:
    if not head.startswith(b"#!"):
        return False
    first_line = head.splitlines()[0][2:].decode("utf-8", errors="ignore").strip()
    parts = first_line.split()
    if not parts:
        return False
    interp = os.path.basename(parts[0])
    if interp == "env":
        for tok in parts[1:]:
            if tok.startswith("-") or "=" in tok:
                continue
            interp = os.path.basename(tok)
            break
    return interp in ("sh", "bash", "dash", "zsh", "ash", "ksh")


def resolve_underlying_codex(
    launcher: Optional[str],
    env: Dict[str, str],
    resolution_source: Optional[str] = None,
    home: Optional[Path] = None,
) -> Optional[str]:
    if not launcher or not (os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
        return None
    is_local_wrapper_path = bool(
        home is not None
        and os.path.abspath(launcher) == os.path.abspath(str(home / ".local" / "bin" / "codex"))
    )
    if resolution_source not in (None, "local_launcher") and not (
        resolution_source == "CODEX_BIN" and is_local_wrapper_path
    ):
        return launcher
    try:
        with open(launcher, "rb") as stream:
            launcher_stat = os.fstat(stream.fileno())
            head = stream.read(4096)
    except OSError:
        return launcher
    if resolution_source == "CODEX_BIN" and is_local_wrapper_path:
        if not _is_shell_wrapper_head(head):
            return launcher
    elif not head.startswith(b"#!"):
        try:
            text = head.decode("utf-8")
        except UnicodeError:
            return launcher
        if not text or any(not (ch.isprintable() or ch in "\t\r\n") for ch in text):
            return launcher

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
    return launcher


PROXY_ENV_KEYS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
PROXY_SCHEME_START = r"(?:https?|socks4a?|socks5h?):(?:\\?/){2}"
PROXY_AUTHORITY = r"""(?:(?!""" + PROXY_SCHEME_START + r""")[^\s/?#"<>`\\])*"""
PROXY_AUTHORITY_RE = re.compile(PROXY_AUTHORITY, re.I)
PROXY_URL_RE = re.compile(r"(" + PROXY_SCHEME_START + r")(" + PROXY_AUTHORITY + r")", re.I)
PROXY_SCHEME_OVERLAP = len(r"socks5h:\/\/") - 1
BARE_HOST_PORT_RE = re.compile(r"^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$")


def _parse_shell_env_file(env_file: Path) -> Dict[str, str]:
    parsed: Dict[str, str] = {}
    if not env_file.is_file():
        return parsed
    try:
        lines = env_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return parsed
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") or line.startswith("export\t"):
            line = line[6:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            quote = val[0]
            val = val[1:-1].strip()
        else:
            quote = ""
            val = val.split("#", 1)[0].strip()
        if val and quote != "'":
            def _expand_var(m: re.Match[str]) -> str:
                ref = m.group(1) or m.group(2)
                return parsed.get(ref, m.group(0))
            val = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", _expand_var, val)
        if val:
            parsed[key] = val
    return parsed


def _probe_proxy_tcp_reachability(proxy_url: Optional[str]) -> Optional[bool]:
    if not proxy_url:
        return None
    candidate = proxy_url if "://" in proxy_url else f"http://{proxy_url}"
    try:
        split = urllib.parse.urlsplit(candidate)
        host = split.hostname
        port = split.port
    except ValueError:
        return False
    if not host:
        return False
    if port is None:
        scheme = (split.scheme or "http").lower()
        if scheme == "https":
            port = 443
        elif scheme.startswith("socks"):
            port = 1080
        else:
            port = 80
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def redact_proxy_url(raw_url: Optional[str]) -> Optional[str]:
    if not raw_url:
        return None
    candidate = raw_url.strip()
    if not candidate:
        return None
    has_scheme = "://" in candidate
    parse_target = candidate if has_scheme else f"http://{candidate}"
    try:
        parsed = urllib.parse.urlsplit(parse_target)
        port = parsed.port
    except ValueError:
        return "[REDACTED_PROXY_URL]" if "@" in candidate else candidate
    if parsed.username is None and parsed.password is None:
        return candidate
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"***@{host}"
    if port is not None:
        netloc = f"{netloc}:{port}"
    rebuilt = urllib.parse.urlunsplit((parsed.scheme if has_scheme else "", netloc, parsed.path, parsed.query, parsed.fragment))
    return rebuilt if has_scheme else rebuilt.lstrip("/")


def proxy_env_file_path(home: Path) -> Path:
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    cfg_base = expand_path(xdg_cfg, home) if xdg_cfg else (home / ".config")
    return cfg_base / "codex" / "clash-proxy.env"


def known_proxy_values(home: Path) -> Iterable[str]:
    for source in (os.environ, _parse_shell_env_file(proxy_env_file_path(home))):
        for key in PROXY_ENV_KEYS:
            value = source.get(key, "").strip()
            if "@" in value:
                yield value


def redact_proxy_authority(match: re.Match[str], *, preceding_char: str = "") -> str:
    authority = match[2]
    if "@" not in authority:
        return match[0]
    prev = match.string[match.start() - 1] if match.start() > 0 else preceding_char
    if prev == "'":
        for delim in ("','", "';'"):
            sep_idx = authority.find(delim)
            if sep_idx != -1 and "@" not in authority[:sep_idx] and BARE_HOST_PORT_RE.fullmatch(authority[:sep_idx]):
                return match[0]
    _, at, host = authority.rpartition("@")
    return f"{match[1]}***@{host}" if at else match[0]


class ProxyRedactor:
    def __init__(self, values: Iterable[str]) -> None:
        self.replacements: Dict[str, str] = {}
        self.truncated_tails: List[Tuple[str, int, int, str]] = []
        for raw in values:
            safe = redact_proxy_url(raw)
            if safe is None or safe == raw:
                continue
            variants = [
                raw,
                repr(raw)[1:-1],
                json.dumps(raw, ensure_ascii=False)[1:-1],
                json.dumps(raw, ensure_ascii=True)[1:-1],
            ]
            for variant in variants:
                self.replacements[variant] = safe
                self.replacements[variant.replace("/", r"\/")] = safe
            at_idx = raw.rfind("@")
            if at_idx > 0:
                scheme_idx = raw.find("://")
                scheme_end = scheme_idx + 3 if scheme_idx != -1 and scheme_idx < at_idx else 0
                colon_idx = raw.find(":", scheme_end, at_idx)
                if scheme_end:
                    min_len = (colon_idx + 1) if colon_idx != -1 else (scheme_end + 1)
                else:
                    min_len = max(6, (colon_idx + 2) if colon_idx != -1 else at_idx)
                mask = f"{raw[:scheme_end]}***" if scheme_end else "[REDACTED_PROXY_URL]"
                if min_len <= at_idx:
                    self.truncated_tails.append((raw, min_len, at_idx, mask))
        variants = sorted(self.replacements, key=len, reverse=True)
        self.pattern = re.compile("|".join(map(re.escape, variants))) if variants else None
        self.overlap = len(variants[0]) - 1 if variants else 0

    def _redact_truncated_tail(self, text: str) -> str:
        if not text or not self.truncated_tails:
            return text
        for raw, min_len, at_idx, mask in self.truncated_tails:
            max_k = min(len(text), at_idx)
            for k in range(max_k, min_len - 1, -1):
                if text.endswith(raw[:k]):
                    return text[:-k] + mask
        return text

    def __call__(self, text: str) -> str:
        if self.pattern is not None:
            text = self.pattern.sub(lambda match: self.replacements[match[0]], text)
        text = PROXY_URL_RE.sub(redact_proxy_authority, text)
        return self._redact_truncated_tail(text)

    def data(self, value: Any) -> Any:
        if isinstance(value, str):
            return self(value)
        if isinstance(value, list):
            return [self.data(item) for item in value]
        if isinstance(value, dict):
            return {self(key): self.data(item) for key, item in value.items()}
        return value

    def write_stderr(self, text: str) -> None:
        sys.stderr.write(self(text))

    def write_stdout(self, text: str) -> None:
        sys.stdout.write(self(text))


def redact_proxy_credentials(text: str, known_proxy_values: Iterable[str] = ()) -> str:
    return ProxyRedactor(known_proxy_values)(text)


class StderrProxyRedactor:
    """Apply both passes across arbitrary read boundaries with bounded carry."""

    def __init__(self, redact: ProxyRedactor) -> None:
        self.redact = redact
        self.known_pending = ""
        self.url_pending = ""
        self.prev_char = ""
        self.discard_authority = False

    def replace_known(self, text: str, *, final: bool) -> str:
        pattern = self.redact.pattern
        if pattern is None:
            return text
        text = self.known_pending + text
        cutoff = len(text) if final else max(0, len(text) - self.redact.overlap)
        start = 0
        pieces = []
        for match in pattern.finditer(text):
            if match.start() >= cutoff:
                break
            pieces.extend((text[start:match.start()], self.redact.replacements[match[0]]))
            start = match.end()
        cutoff = max(start, cutoff)
        self.known_pending = text[cutoff:]
        return "".join(pieces) + text[start:cutoff]

    def feed(self, text: str, *, final: bool = False) -> str:
        text = self.url_pending + self.replace_known(text, final=final)
        if self.discard_authority:
            authority = PROXY_AUTHORITY_RE.match(text)
            assert authority is not None
            text = text[authority.end():]
            if not text:
                return ""
            self.discard_authority = False

        cutoff = len(text) if final else max(0, len(text) - PROXY_SCHEME_OVERLAP)
        marker = ""
        for match in PROXY_URL_RE.finditer(text):
            if not final and match.end() == len(text):
                cutoff = min(cutoff, match.start())
                if len(text) - cutoff > STDERR_TAIL_BYTES:
                    # The unfinished authority could be userinfo of arbitrary length.
                    # Mask it and discard the rest of that authority up to its delimiter.
                    marker = "[REDACTED_PROXY_URL]"
                    self.discard_authority = True
                break
            if match.start() < cutoff < match.end():
                cutoff = match.end()
        prefix = text[:cutoff]
        prev = self.prev_char
        self.url_pending = "" if self.discard_authority else text[cutoff:]
        if prefix:
            self.prev_char = prefix[-1]
        elif self.discard_authority:
            self.prev_char = ""
        out = PROXY_URL_RE.sub(lambda m: redact_proxy_authority(m, preceding_char=prev), prefix) + marker
        if final:
            out = self.redact._redact_truncated_tail(out)
        return out


def write_diagnostic_json(payload: Dict[str, Any], redact: ProxyRedactor) -> None:
    sys.stdout.write(json.dumps(redact.data(payload), indent=2, ensure_ascii=False) + "\n")


def inspect_proxy_launcher(home: Path, launcher: Optional[str], resolved_binary: Optional[str]) -> Dict[str, Any]:
    local_launcher = home / ".local" / "bin" / "codex"
    local_exists = local_launcher.is_file() and os.access(local_launcher, os.X_OK)
    proxy_env_path = proxy_env_file_path(home)
    proxy_env_exists = proxy_env_path.is_file()

    env_proxy_url: Optional[str] = None
    for k in PROXY_ENV_KEYS:
        val = os.environ.get(k, "").strip()
        if val:
            env_proxy_url = val
            break
    env_proxy = env_proxy_url is not None

    wrapper_mentions_proxy = False
    if local_exists:
        try:
            with local_launcher.open("rb") as stream:
                head_bytes = stream.read(4096)
            if b"\x00" not in head_bytes:
                text = head_bytes.decode("utf-8", errors="ignore").lower()
                wrapper_mentions_proxy = "proxy" in text
        except OSError:
            pass

    launcher_is_local = bool(
        launcher
        and local_exists
        and os.path.abspath(launcher) == os.path.abspath(str(local_launcher))
    )
    using_local_wrapper = bool(
        launcher_is_local
        and resolved_binary
        and os.path.abspath(resolved_binary) != os.path.abspath(launcher)
    )

    effective_proxy_url = env_proxy_url
    if effective_proxy_url is None and proxy_env_exists and launcher_is_local:
        file_vars = _parse_shell_env_file(proxy_env_path)
        for k in PROXY_ENV_KEYS:
            if file_vars.get(k):
                effective_proxy_url = file_vars[k]
                break

    proxy_reachable = _probe_proxy_tcp_reachability(effective_proxy_url)
    safe_proxy_url = redact_proxy_url(effective_proxy_url)
    return {
        "detected": bool(proxy_env_exists or env_proxy or wrapper_mentions_proxy),
        "using_local_wrapper": using_local_wrapper,
        "local_launcher_path": str(local_launcher),
        "local_launcher_exists": local_exists,
        "proxy_env_path": str(proxy_env_path),
        "proxy_env_exists": proxy_env_exists,
        "env_proxy_configured": env_proxy,
        "proxy_url": safe_proxy_url,
        "proxy_reachable": proxy_reachable,
    }


def parse_toml_scalar(raw_val: str) -> Optional[Any]:
    s = raw_val.strip()
    if not s:
        return None
    if s.startswith('"""') or s.startswith("'''"):
        delim = s[:3]
        end_pos = s.find(delim, 3)
        return s[3:end_pos] if end_pos != -1 else None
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


def resolve_codex_home(home: Path) -> Path:
    codex_home_raw = os.environ.get("CODEX_HOME", "").strip()
    return expand_path(codex_home_raw, home) if codex_home_raw else (home / ".codex")


def _decode_toml_basic_escapes(raw: str) -> Optional[str]:
    out: List[str] = []
    idx = 0
    length = len(raw)
    escapes = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
    while idx < length:
        ch = raw[idx]
        if ch != "\\":
            out.append(ch)
            idx += 1
            continue
        idx += 1
        if idx >= length:
            return None
        esc = raw[idx]
        if esc in escapes:
            out.append(escapes[esc])
            idx += 1
        elif esc in ("u", "U"):
            width = 4 if esc == "u" else 8
            hex_part = raw[idx + 1:idx + 1 + width]
            if len(hex_part) != width or not re.fullmatch(r"[0-9A-Fa-f]+", hex_part):
                return None
            codepoint = int(hex_part, 16)
            if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                return None
            out.append(chr(codepoint))
            idx += 1 + width
        else:
            return None
    return "".join(out)


def _find_toml_multiline_close(text: str, start: int, delim: str) -> int:
    idx = start
    length = len(text)
    is_basic = delim == '"""'
    while idx < length:
        if is_basic and text[idx] == "\\":
            idx += 2
            continue
        if text.startswith(delim, idx):
            return idx
        idx += 1
    return -1


def _parse_toml_top_level_key(line: str) -> Optional[Tuple[str, str]]:
    if not line:
        return None
    if line[0] == '"':
        idx = 1
        escaped = False
        while idx < len(line):
            ch = line[idx]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                key = _decode_toml_basic_escapes(line[1:idx])
                rest = line[idx + 1:].lstrip()
                if key is not None and rest.startswith("="):
                    return key, rest[1:].strip()
                return None
            idx += 1
        return None
    if line[0] == "'":
        end_idx = line.find("'", 1)
        if end_idx == -1:
            return None
        key = line[1:end_idx]
        rest = line[end_idx + 1:].lstrip()
        return (key, rest[1:].strip()) if rest.startswith("=") else None
    m = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(.+)$", line)
    return (m.group(1), m.group(2).strip()) if m else None


def _json_safe_toml_value(val: Any) -> Any:
    if isinstance(val, (datetime, date, dt_time)):
        return val.isoformat()
    if isinstance(val, float) and not math.isfinite(val):
        return str(val)
    if isinstance(val, list):
        return [_json_safe_toml_value(item) for item in val]
    if isinstance(val, dict):
        return {str(k): _json_safe_toml_value(v) for k, v in val.items()}
    return val


def _is_toml_table_value(val: Any) -> bool:
    if isinstance(val, dict):
        return True
    if isinstance(val, list):
        return any(_is_toml_table_value(item) for item in val)
    return False


def _toml_bracket_delta(line: str) -> int:
    """Count net square-bracket depth outside quotes and comments for fallback scanning."""
    depth = 0
    in_quote: Optional[str] = None
    escaped = False
    for ch in line:
        if in_quote is not None:
            if escaped:
                escaped = False
            elif in_quote == '"' and ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch == "#":
            break
        if ch in ('"', "'"):
            in_quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
    return depth


def _parse_toml_top_level_fallback(raw_text: str) -> Dict[str, Any]:
    top_level: Dict[str, Any] = {}
    multiline_delim: Optional[str] = None
    array_depth = 0
    for raw_line in raw_text.splitlines():
        if multiline_delim is not None:
            close_idx = _find_toml_multiline_close(raw_line, 0, multiline_delim)
            if close_idx != -1:
                multiline_delim = None
            continue
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if array_depth > 0:
            array_depth = max(0, array_depth + _toml_bracket_delta(line))
            continue
        if line.startswith("["):
            break
        parsed_pair = _parse_toml_top_level_key(line)
        if parsed_pair is None:
            continue
        key, rhs = parsed_pair
        if rhs.startswith('"""') or rhs.startswith("'''"):
            delim = rhs[:3]
            close_idx = _find_toml_multiline_close(rhs, 3, delim)
            if close_idx == -1:
                multiline_delim = delim
                continue
            raw_content = rhs[3:close_idx]
            val = _decode_toml_basic_escapes(raw_content) if delim == '"""' else raw_content
            if val is not None:
                top_level[key] = val
            continue
        if rhs.startswith("["):
            array_depth = max(0, _toml_bracket_delta(rhs))
            continue
        val = parse_toml_scalar(rhs)
        if val is not None:
            top_level[key] = val
    return top_level


def read_codex_config_defaults(home: Path) -> Dict[str, Any]:
    cfg_path = resolve_codex_home(home) / "config.toml"
    top_level: Dict[str, Any] = {}
    exists = cfg_path.is_file()

    if exists:
        try:
            raw_text = cfg_path.read_text(encoding="utf-8", errors="replace")
            parsed_with_tomllib = False
            if tomllib is not None:
                try:
                    doc = tomllib.loads(raw_text)
                    if isinstance(doc, dict):
                        for key, val in doc.items():
                            if not _is_toml_table_value(val):
                                top_level[key] = _json_safe_toml_value(val)
                        parsed_with_tomllib = True
                except ValueError:
                    parsed_with_tomllib = False
            if not parsed_with_tomllib:
                top_level = _parse_toml_top_level_fallback(raw_text)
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
        "service_tier": top_level.get("service_tier") if isinstance(top_level.get("service_tier"), str) else None,
        "approval_policy": top_level.get("approval_policy") if isinstance(top_level.get("approval_policy"), str) else None,
        "top_level": top_level,
    }


def validate_catalog_value(value: Any, depth: int = 0) -> None:
    if depth > 64:
        raise ValueError("model cache contains an overly nested field")
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            validate_catalog_value(item, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            validate_catalog_value(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("model cache contains a non-finite field")


def read_codex_models_catalog(home: Path, config_defaults: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    path = resolve_codex_home(home) / "models_cache.json"

    def reject_json_constant(_: str) -> None:
        raise ValueError("model cache contains a non-JSON number")

    try:
        fd, _ = open_regular_file(path)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(MODELS_CACHE_MAX_BYTES + 1)
        if len(raw) > MODELS_CACHE_MAX_BYTES:
            raise ValueError("model cache exceeds 4 MiB")
        data = json.loads(raw.decode("utf-8"), parse_constant=reject_json_constant)
        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            raise ValueError("model cache must contain a models list")
        metadata = {key: data.get(key) for key in ("fetched_at", "client_version")}
        if any(value is not None and not isinstance(value, str) for value in metadata.values()):
            raise ValueError("model cache metadata must contain strings")

        models = []
        for model in data["models"]:
            if not isinstance(model, dict):
                raise ValueError("model cache entry is not an object")
            if model.get("hidden") is True or model.get("visibility") in ("hide", "hidden"):
                continue
            slug = next(
                (model[key] for key in ("slug", "model", "id") if isinstance(model.get(key), str) and model[key].strip()),
                None,
            )
            if slug is None:
                raise ValueError("model cache entry has no model identifier")
            projected = {"slug": slug}
            for key, field_type in MODEL_CATALOG_FIELD_TYPES.items():
                if key in model:
                    value = model[key]
                    if value is not None and type(value) is not field_type:
                        raise ValueError(f"model cache entry has an invalid {key}")
                    projected[key] = value
            models.append(projected)
        catalog = {
            "source": "models_cache",
            **metadata,
            "models": models,
        }
        validate_catalog_value(catalog)
        return catalog
    except FileNotFoundError:
        reason = "models_cache.json is missing"
    except OSError:
        reason = "models_cache.json could not be opened or read safely"
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        reason = "models_cache.json is not valid UTF-8 JSON"
    except ValueError as exc:
        reason = str(exc)

    defaults = read_codex_config_defaults(home) if config_defaults is None else config_defaults
    model = defaults.get("model")
    return {
        "source": "config_toml" if model else "unavailable",
        "fetched_at": None,
        "client_version": None,
        "models": [{"slug": model}] if model else [],
        "degraded_reason": reason,
    }


def open_regular_file(path: Path) -> Tuple[int, os.stat_result]:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    if not (nofollow and nonblock):
        raise OSError("safe regular-file open is unavailable on this platform")
    fd = os.open(path, os.O_RDONLY | nofollow | nonblock)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        return fd, info
    except BaseException:
        os.close(fd)
        raise


MAX_SANDBOX_ENV = "CODEX_DELEGATE_MAX_SANDBOX"
MAX_INLINE_BYTES_ENV = "CODEX_DELEGATE_MAX_INLINE_BYTES"


def parse_max_sandbox_ceiling(env: Optional[Dict[str, str]] = None) -> Optional[str]:
    raw = (os.environ if env is None else env).get(MAX_SANDBOX_ENV)
    if raw is None:
        return None
    value = raw.strip()
    if value not in ("read-only", "workspace-write"):
        raise ValueError(f"{MAX_SANDBOX_ENV} must be read-only or workspace-write when set.")
    return value


def enforce_sandbox_ceiling(
    args: argparse.Namespace, ceiling: Optional[str], sandbox_mode: str = "read-only",
) -> None:
    if ceiling != "read-only":
        return
    for attr, flag in (("write", "--write"), ("in_place", "--in-place"), ("add_dirs", "--add-dir")):
        if getattr(args, attr, None):
            raise ValueError(f"{flag} exceeds the {MAX_SANDBOX_ENV}=read-only ceiling.")
    if sandbox_mode == "workspace-write":
        raise ValueError(f"workspace-write exceeds the {MAX_SANDBOX_ENV}=read-only ceiling.")


def resolve_max_inline_bytes(cli_value: Optional[int]) -> int:
    if cli_value is not None:
        if cli_value <= 0:
            raise ValueError("--max-inline-bytes must be > 0.")
        return cli_value
    env_raw = os.environ.get(MAX_INLINE_BYTES_ENV, "").strip()
    if env_raw:
        try:
            parsed = int(env_raw)
        except ValueError as exc:
            raise ValueError(f"{MAX_INLINE_BYTES_ENV} must be a positive integer (> 0).") from exc
        if parsed <= 0:
            raise ValueError(f"{MAX_INLINE_BYTES_ENV} must be a positive integer (> 0).")
        return parsed
    return DEFAULT_MAX_INLINE_BYTES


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


def ensure_cache_root(path: Path) -> None:
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError:
        return
    path.chmod(0o700)


def ensure_private_directory(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to traverse symlinked cache directory: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def open_private_file(path: Path, mode: str):
    def private_opener(name: str, flags: int) -> int:
        fd = os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            os.close(fd)
            raise
        return fd

    return open(path, mode, encoding=None if "b" in mode else "utf-8", opener=private_opener)


def write_private_text(path: Path, text: str) -> None:
    with open_private_file(path, "w") as stream:
        stream.write(text)


def write_private_text_atomic(path: Path, text: str) -> None:
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    stream = open_private_file(tmp, "x")
    try:
        with stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    write_private_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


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
            stat_text = stat_file.read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                rest = stat_text[rparen + 1 :].split()
                if rest and rest[0] == "Z":
                    return False
        except OSError:
            pass
    return True


def get_process_start_id(pid: int) -> Optional[str]:
    if pid <= 0:
        return None
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        try:
            stat_text = stat_file.read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                rest = stat_text[rparen + 1 :].split()
                if len(rest) >= 20:
                    return f"proc_starttime:{rest[19]}"
        except OSError:
            pass
    try:
        res = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
        )
        val = res.stdout.strip()
        if res.returncode == 0 and val:
            return f"ps_lstart:{val}"
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def matches_process_identity(pid: Optional[int], expected_start_id: Optional[str]) -> bool:
    if not isinstance(pid, int) or pid <= 0 or not is_pid_alive(pid):
        return False
    if not expected_start_id:
        return True
    actual = get_process_start_id(pid)
    return actual is not None and actual == expected_start_id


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
                    if is_meta_run_active(mdata):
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


class EventStreamAccumulator:
    def __init__(
        self, *, retain_history: bool = True,
        redact: Callable[[str], str] = redact_proxy_credentials,
    ) -> None:
        self.retain_history = retain_history
        self.redact = redact
        self.thread_id: Optional[str] = None
        self.last_message: Optional[str] = None
        self.agent_messages: List[str] = []
        self.usage_totals: Dict[str, int] = {}
        self.turn_completed = False
        self.errors: List[str] = []
        self.warnings: List[str] = []
        self.plain_lines: List[str] = []
        self.progress: Dict[str, Any] = {
            "completed_commands": 0,
            "agent_messages": 0,
            "last_event_at": None,
            "last_message_preview": None,
        }

    def feed_line(self, raw_line: str) -> bool:
        """Consume an event and report whether live progress changed."""
        line = raw_line.strip()
        if not line:
            return False
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            if self.retain_history:
                self.plain_lines.append(raw_line.rstrip("\r\n"))
            return False
        if not isinstance(event, dict):
            return False

        event_type = event.get("type", "")
        changed = False
        if event_type == "thread.started":
            tid = event.get("thread_id") or event.get("session_id")
            if isinstance(tid, str) and tid and tid != self.thread_id:
                self.thread_id = tid
                changed = True
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                changed = self._complete_item(item)
        elif event_type == "turn.completed":
            self.turn_completed = True
            usage = event.get("usage")
            if isinstance(usage, dict):
                for key in (
                    "input_tokens",
                    "cached_input_tokens",
                    "cache_write_input_tokens",
                    "output_tokens",
                    "reasoning_output_tokens",
                ):
                    val = usage.get(key)
                    if isinstance(val, int) and not isinstance(val, bool):
                        self.usage_totals[key] = self.usage_totals.get(key, 0) + val
        elif event_type in ("error", "turn.failed"):
            error = event.get("error")
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                self.errors.append(error["message"])
            elif isinstance(event.get("message"), str):
                self.errors.append(event["message"])
            elif isinstance(error, str):
                self.errors.append(error)

        if changed:
            self.progress["last_event_at"] = utc_now_iso()
        return changed

    def _complete_item(self, item: Dict[str, Any]) -> bool:
        item_type = item.get("type", "")
        if item_type == "command_execution":
            self.progress["completed_commands"] += 1
            return True
        if item_type in ("agent_message", "assistant_message", "message"):
            message = extract_text_from_item(item)
            if message:
                if self.retain_history:
                    self.agent_messages.append(message)
                self.last_message = message
                self.progress["agent_messages"] += 1
                self.progress["last_message_preview"] = self.redact(message).strip()[:160]
                return True
        elif item_type == "error":
            message = item.get("message")
            warning = message.strip() if isinstance(message, str) and message.strip() else extract_text_from_item(item)
            if warning:
                self.warnings.append(warning)
        return False

    def result(self) -> Dict[str, Any]:
        net_new_input = None
        if "input_tokens" in self.usage_totals:
            net_new_input = max(0, self.usage_totals["input_tokens"] - self.usage_totals.get("cached_input_tokens", 0))

        messages = self.agent_messages
        if not self.retain_history and self.last_message is not None:
            messages = [self.last_message]
        return {
            "thread_id": self.thread_id,
            "agent_messages": list(messages),
            "token_usage": dict(self.usage_totals) or None,
            "net_new_input_tokens": net_new_input,
            "turn_completed": self.turn_completed,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "plain_text": "\n".join(self.plain_lines).strip(),
        }


def parse_events_jsonl(raw_jsonl: str) -> Dict[str, Any]:
    accumulator = EventStreamAccumulator()
    for line in io.StringIO(raw_jsonl):
        accumulator.feed_line(line)
    return accumulator.result()


def find_thread_rollout(home: Path, thread_id: Optional[str]) -> Optional[Tuple[Path, os.stat_result]]:
    if not thread_id or not re.fullmatch(r"[A-Za-z0-9_-]+", thread_id):
        return None
    sessions_dir = resolve_codex_home(home) / "sessions"
    newest: Optional[Tuple[Path, os.stat_result]] = None
    suffix = f"-{thread_id}.jsonl"
    try:
        for path in sessions_dir.rglob("*.jsonl"):
            if not path.name.endswith(suffix):
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and (newest is None or info.st_mtime > newest[1].st_mtime):
                newest = (path, info)
    except OSError:
        return None
    return newest


class RolloutActivity:
    """Track append activity for one run's thread, using a size and inode baseline."""

    def __init__(
        self,
        home: Path,
        *,
        idle_timeout_seconds: Optional[float] = None,
        async_discovery: bool = False,
        allow_initial_discovery_activity: bool = False,
    ) -> None:
        self.home = home
        self.async_discovery = async_discovery
        self.allow_initial_discovery_activity = allow_initial_discovery_activity
        if idle_timeout_seconds is not None and idle_timeout_seconds > 0:
            self.discovery_interval = min(2.0, max(0.05, idle_timeout_seconds / 4.0))
            self.stat_interval = min(0.5, max(0.05, idle_timeout_seconds / 4.0))
        else:
            self.discovery_interval = 2.0
            self.stat_interval = 0.5
        self.thread_id: Optional[str] = None
        self.path: Optional[Path] = None
        self.fd: Optional[int] = None
        self.baseline: Optional[Tuple[int, int, int]] = None
        self.ever_bound = False
        self.next_check = 0.0
        self._scan_lock = threading.Lock()
        self._scan_thread: Optional[threading.Thread] = None
        self._scan_result: Optional[Tuple[str, Optional[Path]]] = None

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def bind(self, path: Path) -> os.stat_result:
        # Hold the inode open so rapid file replacement cannot recycle its identity.
        fd, info = open_regular_file(path)
        self.close()
        self.fd = fd
        self.path = path
        self.baseline = (info.st_dev, info.st_ino, info.st_size)
        self.ever_bound = True
        return info

    def prebind(self, thread_id: Optional[str]) -> None:
        if not thread_id:
            return
        self.close()
        self.thread_id = thread_id
        self.path = None
        self.baseline = None
        self.ever_bound = False
        found = find_thread_rollout(self.home, thread_id)
        if found is not None:
            try:
                self.bind(found[0])
                self.next_check = time.monotonic() + self.stat_interval
                return
            except OSError:
                pass
        self.next_check = time.monotonic() + self.discovery_interval

    def _start_async_scan(self, thread_id: str) -> threading.Thread:
        with self._scan_lock:
            if self._scan_thread is not None and self._scan_thread.is_alive():
                return self._scan_thread
            self._scan_result = None

            def _worker() -> None:
                found = find_thread_rollout(self.home, thread_id)
                found_path = found[0] if found is not None else None
                with self._scan_lock:
                    self._scan_result = (thread_id, found_path)

            worker = threading.Thread(target=_worker, daemon=True)
            self._scan_thread = worker
            worker.start()
            return worker

    def _consume_async_result(self, thread_id: str) -> Tuple[bool, Optional[Path]]:
        with self._scan_lock:
            if self._scan_thread is not None and not self._scan_thread.is_alive():
                self._scan_thread = None
            res = self._scan_result
            if res is None:
                return False, None
            self._scan_result = None
            scanned_tid, found_path = res
            if scanned_tid != thread_id:
                return False, None
            return True, found_path

    def _bind_discovered(self, found_path: Path) -> bool:
        first_bind = not self.ever_bound
        try:
            info = self.bind(found_path)
        except OSError:
            return False
        self.next_check = time.monotonic() + self.stat_interval
        return bool(first_bind and self.allow_initial_discovery_activity and info.st_size > 0)

    def check(
        self,
        thread_id: Optional[str],
        *,
        immediate: bool = False,
        max_wait: Optional[float] = None,
    ) -> bool:
        if not thread_id:
            return False
        now = time.monotonic()
        if thread_id != self.thread_id:
            self.close()
            self.thread_id = thread_id
            self.path = None
            self.baseline = None
            self.ever_bound = False
            self.next_check = now
        if self.path is None:
            if not self.async_discovery:
                if now >= self.next_check or immediate:
                    found = find_thread_rollout(self.home, thread_id)
                    self.next_check = time.monotonic() + self.discovery_interval
                    if found is not None:
                        return self._bind_discovered(found[0])
                return False
            completed, found_path = self._consume_async_result(thread_id)
            if completed and found_path is not None:
                return self._bind_discovered(found_path)
            if immediate:
                budget = 0.5 if max_wait is None else max(0.0, min(0.5, max_wait))
                deadline = time.monotonic() + budget
                worker = self._start_async_scan(thread_id)
                if budget > 0:
                    worker.join(timeout=budget)
                completed, found_path = self._consume_async_result(thread_id)
                if completed and found_path is not None:
                    return self._bind_discovered(found_path)
                rem = deadline - time.monotonic()
                if completed and found_path is None and rem > 0.01:
                    worker = self._start_async_scan(thread_id)
                    worker.join(timeout=rem)
                    completed, found_path = self._consume_async_result(thread_id)
                    if completed and found_path is not None:
                        return self._bind_discovered(found_path)
                return False
            if now >= self.next_check:
                self._start_async_scan(thread_id)
                self.next_check = now + self.discovery_interval
            return False
        if now < self.next_check and not immediate:
            return False
        try:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise OSError("rollout is no longer a regular file")
            current = (info.st_dev, info.st_ino, info.st_size)
            prior = self.baseline
            if prior is None or current[:2] != prior[:2]:
                self.bind(self.path)
                self.next_check = time.monotonic() + self.stat_interval
                return False
        except OSError:
            self.close()
            self.path = None
            self.baseline = None
            self.next_check = time.monotonic() + self.discovery_interval
            return False
        self.next_check = time.monotonic() + self.stat_interval
        self.baseline = current
        return current[2] > prior[2]


def read_rollout_context_usage(
    home: Path, thread_id: Optional[str], *, rollout_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    if rollout_path is None:
        rollout = find_thread_rollout(home, thread_id)
        if rollout is None:
            return None
        rollout_path, _ = rollout

    ctx_tokens: Optional[int] = None
    ctx_window: Optional[int] = None
    rollout_model: Optional[str] = None
    try:
        fd, _ = open_regular_file(rollout_path)
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as rf:
            for raw_line in rf:
                if "token_count" not in raw_line and "turn_context" not in raw_line:
                    continue
                try:
                    rec = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                rtype = rec.get("type")
                payload = rec.get("payload")
                if not isinstance(payload, dict):
                    continue
                if rtype == "turn_context":
                    m = payload.get("model")
                    if isinstance(m, str) and m.strip():
                        rollout_model = m.strip()
                elif rtype == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info")
                    if not isinstance(info, dict):
                        continue
                    last_u = info.get("last_token_usage")
                    if isinstance(last_u, dict):
                        inp = last_u.get("input_tokens")
                        if isinstance(inp, int) and not isinstance(inp, bool):
                            ctx_tokens = inp
                    win = info.get("model_context_window")
                    if isinstance(win, int) and not isinstance(win, bool) and win > 0:
                        ctx_window = win
    except OSError:
        return None

    if ctx_tokens is None and rollout_model is None:
        return None
    utilization = round(ctx_tokens / ctx_window, 4) if (ctx_tokens is not None and ctx_window) else None
    return {
        "context_tokens": ctx_tokens,
        "context_window": ctx_window,
        "utilization": utilization,
        "model": rollout_model,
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


def render_output_body(
    body: str, last_msg_path: Path, max_inline_bytes: int, *, persisted: bool = True,
) -> Tuple[str, bool]:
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

    if persisted:
        save_note = f"Full output saved to: {last_msg_path}"
        omit_note = f"read {last_msg_path} for full response"
    else:
        save_note = f"Full output could NOT be saved to {last_msg_path}"
        omit_note = "full output was not persisted to disk"
    preview = (
        f"[TRUNCATED: response is {total_bytes} bytes (inline limit {max_inline_bytes} bytes). "
        f"{save_note}]\n\n"
        f"--- BEGIN HEAD PREVIEW ---\n"
        f"{head_text}\n"
        f"--- OMITTED {omitted_bytes} BYTES ({omit_note}) ---\n"
        f"{tail_text}\n"
        f"--- END TAIL PREVIEW ---"
    )
    return preview, True


def read_prompt_input(args: argparse.Namespace, home: Path) -> str:
    prompt_file = getattr(args, "prompt_file", None)
    stdin_marker = getattr(args, "stdin_marker", None)

    if stdin_marker is not None and stdin_marker != "-":
        raise ValueError(
            f"Unexpected positional prompt {stdin_marker!r}. Pass prompt via stdin ('-') or --prompt-file."
        )

    if prompt_file is not None and prompt_file != "-":
        p = expand_path(prompt_file, home)
        if not p.is_file():
            raise ValueError(f"--prompt-file does not exist or is not a file: {prompt_file}")
        text = p.read_text(encoding="utf-8")
    else:
        if sys.stdin.isatty() and stdin_marker != "-" and prompt_file != "-":
            raise ValueError("No prompt provided. Pipe prompt via stdin or pass --prompt-file.")
        text = sys.stdin.read()

    if not text or not text.strip():
        raise ValueError("Prompt must be a non-empty string.")
    return text


def read_optional_prompt_input(args: argparse.Namespace, home: Path) -> Optional[str]:
    prompt_file = getattr(args, "prompt_file", None)
    stdin_marker = getattr(args, "stdin_marker", None)

    if stdin_marker is not None and stdin_marker != "-":
        raise ValueError(
            f"Unexpected positional prompt {stdin_marker!r}. Pass prompt via stdin ('-') or --prompt-file."
        )

    if prompt_file is not None and prompt_file != "-":
        p = expand_path(prompt_file, home)
        if not p.is_file():
            raise ValueError(f"--prompt-file does not exist or is not a file: {prompt_file}")
        text = p.read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError("Prompt file must not be empty.")
        return text

    if stdin_marker == "-" or prompt_file == "-":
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


def _infer_default_adversarial_diff_desc(effective_cwd: str) -> str:
    st_res = run_git(["status", "--porcelain"], cwd=effective_cwd)
    if st_res.returncode != 0:
        return (
            "Inspect uncommitted working-tree changes (`git status --short` and `git diff HEAD`); "
            "if the working tree is clean, inspect the latest commit on HEAD (`git show HEAD`)."
        )
    if st_res.stdout.strip():
        return (
            "Inspect uncommitted staged, unstaged, and untracked working-tree changes "
            "(`git status --short` and `git diff HEAD`)."
        )

    head_res = run_git(["rev-parse", "--verify", "HEAD"], cwd=effective_cwd)
    head_sha = head_res.stdout.strip() if head_res.returncode == 0 else ""
    if head_sha:
        for cand in ("main", "master", "origin/HEAD", "origin/main", "origin/master"):
            ver_res = run_git(["rev-parse", "--verify", "--quiet", cand], cwd=effective_cwd)
            if ver_res.returncode != 0:
                continue
            mb_res = run_git(["merge-base", cand, "HEAD"], cwd=effective_cwd)
            if mb_res.returncode == 0:
                mb_sha = mb_res.stdout.strip()
                if mb_sha and mb_sha != head_sha:
                    return (
                        f"Inspect all committed branch changes ahead of `{cand}` "
                        f"(`{mb_sha}..HEAD`: `git log --oneline {mb_sha}..HEAD` and `git diff {mb_sha}..HEAD`)."
                    )
    return "Inspect the latest commit on HEAD (`git show HEAD`)."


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
        if title_str is not None and commit_sha is None:
            raise ValueError("--title requires --commit for review.")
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

        target_files = [f.strip() for f in (getattr(args, "files", None) or []) if isinstance(f, str) and f.strip()]
        untracked_targets: List[str] = []
        if target_files:
            for tf in target_files:
                ls_res = run_git(["ls-files", "--error-unmatch", "--", tf], cwd=effective_cwd)
                if ls_res.returncode != 0:
                    tf_path = Path(tf) if Path(tf).is_absolute() else (Path(effective_cwd) / tf)
                    if tf_path.exists():
                        untracked_targets.append(tf)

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
            diff_desc = _infer_default_adversarial_diff_desc(effective_cwd)

        if untracked_targets:
            diff_desc += (
                " Note: target file(s) "
                + ", ".join(f"`{p}`" for p in untracked_targets)
                + " are untracked in Git (`??`), so `git diff` produces zero lines for them; "
                "read those files directly against the specification and disclose baseline diff unavailability."
            )
        elif not target_files and not commit_sha:
            st_chk = run_git(["status", "--porcelain"], cwd=effective_cwd)
            if st_chk.returncode == 0:
                porcelain_lines = [ln for ln in st_chk.stdout.splitlines() if ln.strip()]
                has_untracked = any(ln.startswith("?? ") for ln in porcelain_lines)
                has_tracked_dirty = any(not ln.startswith("?? ") for ln in porcelain_lines)
                if has_untracked and not has_tracked_dirty:
                    diff_desc += (
                        " Note: working-tree changes are untracked in Git (`??`), so `git diff` returns zero lines "
                        "for them; inspect untracked files directly against the specification."
                    )

        target_lines = [
            "<review_target>",
            f"  <cwd>{xml_escape(effective_cwd)}</cwd>",
            f"  <diff_scope>{xml_escape(diff_desc)}</diff_scope>",
        ]
        if target_files:
            target_lines.append("  <target_files>" + xml_escape(", ".join(target_files)) + "</target_files>")
        if optional_prompt:
            target_lines.append(f"  <focus_instructions>{xml_escape(optional_prompt)}</focus_instructions>")
        target_lines.append("</review_target>")

        xml_parts: List[str] = [
            "<task>\n"
            "Run an independent, fresh-eyes adversarial architecture, correctness, rollback-safety, and risk review "
            "in strictly read-only mode. Hunt for subtle failure modes, concurrency or signal races, state-recovery "
            "gaps, boundary-condition bugs, sandbox/security leaks, tautological tests, and specification drift.\n"
            "</task>",
            "\n".join(target_lines),
        ]

        if spec_path_resolved is not None and spec_text is not None:
            xml_parts.append(
                f"<specification path={xml_quoteattr(str(spec_path_resolved))}>\n"
                f"{xml_escape(spec_text)}\n"
                "</specification>"
            )

        lang_pref = normalize_review_lang(getattr(args, "lang", None))
        if lang_pref is None:
            if (spec_text and CJK_RE.search(spec_text)) or (optional_prompt and CJK_RE.search(optional_prompt)):
                lang_pref = "zh"
        if lang_pref == "zh":
            lang_rule = "Write the entire review in Chinese using established repository terminology."
        elif lang_pref == "en":
            lang_rule = "Write the entire review in English using established repository terminology."
        else:
            lang_rule = "Match the language of the specification or focus instructions using established repository terminology."

        xml_parts.extend(
            [
                "<execution_rules>\n"
                f"- {lang_rule}\n"
                "- Answer directly from repository evidence; do not invoke `agy`, `antigravity`, or nested `codex` CLIs.\n"
                "- Keep read-only verification bounded to the target diff, specification, and direct cross-boundary callers; disclose unverified gaps explicitly instead of looping endlessly.\n"
                "</execution_rules>",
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
            "target_files": target_files,
            "untracked_targets": untracked_targets,
        }

    raise ValueError(f"Unsupported review subcommand: {sub}")


def handle_status(args: argparse.Namespace) -> int:
    home = get_home_dir()
    redact = ProxyRedactor(known_proxy_values(home))
    nvm_candidates = discover_nvm_codex_bins(home)
    launcher, source = resolve_codex_launcher(home, nvm_candidates)
    env = build_codex_env(home, nvm_candidates)
    resolved_binary = resolve_underlying_codex(launcher, env, source, home=home)
    proxy_info = inspect_proxy_launcher(home, launcher, resolved_binary)
    config_info = read_codex_config_defaults(home)
    try:
        ceiling = {"value": parse_max_sandbox_ceiling(), "valid": True}
    except ValueError as exc:
        ceiling = {"value": os.environ[MAX_SANDBOX_ENV], "valid": False, "error": str(exc)}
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
        "proxy_url": proxy_info["proxy_url"],
        "proxy_reachable": proxy_info["proxy_reachable"],
        "proxy_launcher": proxy_info,
        "version": version_out,
        "version_exit_code": version_rc,
        "version_stderr": version_err,
        "config": config_info,
        "model_catalog": read_codex_models_catalog(home, config_info),
        "nvm_candidates": nvm_candidates,
        "cache_dir": str(cache_dir),
        "enforced_default_sandbox": "read-only",
        "max_sandbox_ceiling": ceiling,
    }
    write_diagnostic_json(payload, redact)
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
                f"Unexpected positional arguments {pos!r}. Pass prompt via stdin ('-') or --prompt-file."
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


READONLY_GIT_SUBCOMMANDS = {"status", "rev-parse", "merge-base", "diff", "show", "log"}


def run_git(git_args: List[str], *, cwd: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    cmd = [find_git_binary()]
    first = git_args[0] if git_args else ""
    if first in READONLY_GIT_SUBCOMMANDS or (first == "worktree" and len(git_args) >= 2 and git_args[1] == "list"):
        cmd.append("--no-optional-locks")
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


def resolve_git_common_dir(repo_or_wt: Path) -> Optional[Path]:
    if not repo_or_wt.is_dir():
        return None
    common_res = run_git(["rev-parse", "--git-common-dir"], cwd=str(repo_or_wt))
    if common_res.returncode != 0 or not common_res.stdout.strip():
        return None
    cdir = Path(common_res.stdout.strip())
    if not cdir.is_absolute():
        return (repo_or_wt / cdir).resolve()
    return cdir.resolve()


def infer_source_repo_from_worktree(wt_path: Path) -> Optional[str]:
    cdir = resolve_git_common_dir(wt_path)
    if cdir is not None and cdir.name == ".git":
        return str(cdir.parent)
    return None


def is_managed_worktree_path(wt_raw: str, worktrees_root: Path) -> bool:
    if worktrees_root.is_symlink():
        return False
    cache_resolved = worktrees_root.parent.resolve()
    wt_root_resolved = worktrees_root.resolve()
    if wt_root_resolved.parent != cache_resolved:
        return False
    wt_path = Path(wt_raw)
    if wt_path.is_symlink():
        return False
    wt_resolved = wt_path.resolve()
    return wt_resolved != wt_root_resolved and wt_resolved.parent == wt_root_resolved


def is_registered_git_worktree(src_root: str, wt_resolved: Path) -> bool:
    res = run_git(["worktree", "list", "--porcelain"], cwd=src_root)
    if res.returncode != 0:
        return False
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            cand = line[len("worktree ") :].strip()
            if cand:
                try:
                    if Path(cand).resolve() == wt_resolved:
                        return True
                except OSError:
                    continue
    return False


def remove_managed_worktree(
    *,
    wt_raw: str,
    worktrees_root: Path,
    src_root: Optional[str],
    wt_branch: Optional[str],
) -> Optional[str]:
    if not is_managed_worktree_path(wt_raw, worktrees_root):
        return f"Refusing to remove unmanaged worktree path outside {worktrees_root}: {wt_raw}"

    wt_resolved = Path(wt_raw).resolve()
    if src_root and Path(src_root).resolve() == wt_resolved:
        return f"Refusing to delete primary repository root {src_root!r}."

    if src_root and os.path.isdir(src_root):
        if os.path.exists(wt_raw) or os.path.islink(wt_raw):
            rm_res = run_git(["worktree", "remove", "--force", wt_raw], cwd=src_root)
            if rm_res.returncode != 0:
                if is_registered_git_worktree(src_root, wt_resolved):
                    detail = rm_res.stderr.strip() or rm_res.stdout.strip() or f"exit code {rm_res.returncode}"
                    return f"Git refused to remove registered worktree {wt_raw}: {detail}"
                shutil.rmtree(wt_raw, ignore_errors=True)
        run_git(["worktree", "prune"], cwd=src_root)
        if wt_branch and wt_branch.startswith("codex-delegate/"):
            run_git(["branch", "-D", wt_branch], cwd=src_root)
    elif os.path.exists(wt_raw) or os.path.islink(wt_raw):
        shutil.rmtree(wt_raw, ignore_errors=True)

    if os.path.exists(wt_raw) or os.path.islink(wt_raw):
        return f"Failed to remove worktree directory: {wt_raw}"
    return None


def _worktree_lock_path(worktrees_root: Path, wt_path: Path) -> Path:
    locks_dir = worktrees_root.parent / "locks"
    ensure_cache_root(worktrees_root.parent)
    ensure_private_directory(locks_dir)
    return locks_dir / f"{wt_path.name}.lock"


@contextlib.contextmanager
def hold_worktree_shared_lock(wt_raw: Optional[str], worktrees_root: Path):
    if not wt_raw or not is_managed_worktree_path(wt_raw, worktrees_root):
        yield
        return
    if fcntl is None:
        raise OSError("Worktree locking is unavailable.")
    lpath = _worktree_lock_path(worktrees_root, Path(wt_raw).resolve())
    with open_private_file(lpath, "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_SH)
        yield


@contextlib.contextmanager
def try_acquire_worktree_exclusive_lock(wt_raw: str, worktrees_root: Path):
    if not is_managed_worktree_path(wt_raw, worktrees_root):
        yield True  # Removal will reject this path without touching it.
        return
    if fcntl is None:
        raise OSError("Worktree locking is unavailable.")
    lpath = _worktree_lock_path(worktrees_root, Path(wt_raw).resolve())
    with open_private_file(lpath, "a+") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def resolve_latest_cached_thread_id(runs_dir: Path, *, requested_cwd: Optional[str] = None) -> Optional[str]:
    if not runs_dir.is_dir():
        return None
    req_path = Path(requested_cwd).resolve() if requested_cwd else None
    req_git_root: Optional[Path] = None
    if req_path is not None:
        top = run_git(["rev-parse", "--show-toplevel"], cwd=str(req_path))
        if top.returncode == 0 and top.stdout.strip():
            req_git_root = Path(top.stdout.strip()).resolve()

    newest: Optional[Tuple[float, str, str, str]] = None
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
        if is_meta_run_active(mdata):
            continue
        tid = mdata.get("thread_id")
        if not isinstance(tid, str) or not tid.strip() or tid.strip() == "last":
            continue
        if req_path is not None:
            m_src = mdata.get("source_repo_root")
            m_wt = mdata.get("worktree_path")
            m_cwd = mdata.get("cwd")
            matched = False
            for raw_p in (m_src, m_wt, m_cwd):
                if isinstance(raw_p, str) and raw_p:
                    try:
                        rp = Path(raw_p).resolve()
                        if req_path == rp or req_path.is_relative_to(rp) or (req_git_root is not None and req_git_root == rp):
                            matched = True
                            break
                    except OSError:
                        continue
            if not matched:
                continue
        cand = (mtime, str(mdata.get("started_at") or ""), entry.name, tid.strip())
        if newest is None or cand[:3] > newest[:3]:
            newest = cand
    return newest[3] if newest is not None else None


def _latest_run_had_worktree(runs_dir: Path) -> bool:
    if not runs_dir.is_dir():
        return False
    newest: Optional[Tuple[float, str, str, Dict[str, Any]]] = None
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return False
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
        cand = (mtime, str(mdata.get("started_at") or ""), entry.name, mdata)
        if newest is None or cand[:3] > newest[:3]:
            newest = cand
    if newest is None:
        return False
    return bool(newest[3].get("worktree_path"))


def find_prior_thread_worktree(
    runs_dir: Path,
    target_thread: Optional[str],
    *,
    _visited_last: bool = False,
) -> Optional[Dict[str, Any]]:
    if not runs_dir.is_dir() or not target_thread:
        return None
    worktrees_root = runs_dir.parent / "worktrees"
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
        valid_wt = (
            isinstance(wt, str)
            and bool(wt)
            and os.path.isdir(wt)
            and not mdata.get("worktree_cleaned")
            and is_managed_worktree_path(wt, worktrees_root)
        )
        if not valid_wt:
            if target_thread == "last":
                # Still record newest overall run so we only reuse if the latest thread has a live worktree
                candidates.append((mtime, str(mdata.get("started_at") or ""), entry.name, mdata))
            continue
        candidates.append((mtime, str(mdata.get("started_at") or ""), entry.name, mdata))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    chosen = candidates[0][3]
    wt = chosen.get("worktree_path")
    if (
        isinstance(wt, str)
        and wt
        and os.path.isdir(wt)
        and not chosen.get("worktree_cleaned")
        and is_managed_worktree_path(wt, worktrees_root)
    ):
        return chosen
    if target_thread == "last" and not _visited_last:
        newest_tid = chosen.get("thread_id")
        if isinstance(newest_tid, str) and newest_tid and newest_tid != "last":
            return find_prior_thread_worktree(runs_dir, newest_tid, _visited_last=True)
    return None


def _build_reused_worktree_workspace(
    prior: Dict[str, Any],
    *,
    sandbox_mode: str,
    write_mode: Optional[str],
    cwd_arg: Optional[str],
    target_cwd: str,
) -> Dict[str, Any]:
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
        elif src_path is not None and Path(target_cwd).resolve().is_relative_to(src_path):
            mapped = wt_root / Path(target_cwd).resolve().relative_to(src_path)
        else:
            mapped = wt_root
    if not mapped.is_dir() or not mapped.resolve().is_relative_to(wt_root):
        mapped = wt_root
    return {
        "sandbox_mode": sandbox_mode,
        "write_mode": write_mode,
        "effective_cwd": str(mapped),
        "pass_cd": True,
        "worktree_path": str(wt_root),
        "worktree_branch": wt_branch,
        "source_repo_root": str(src_path) if src_path else None,
        "worktree_reused": True,
        "auto_skip_git": False,
    }


def prepare_workspace_and_sandbox(
    args: argparse.Namespace,
    *,
    home: Path,
    cache_root: Path,
    run_id: str,
    cwd_arg: Optional[str],
    target_cwd: str,
    target_thread: Optional[str],
    lock_stack: Optional[contextlib.ExitStack] = None,
) -> Dict[str, Any]:
    want_write = bool(getattr(args, "write", False))
    in_place = bool(getattr(args, "in_place", False))
    new_worktree = bool(getattr(args, "new_worktree", False))

    if not want_write:
        if in_place:
            raise ValueError("`--in-place` requires `--write`.")
        if new_worktree:
            raise ValueError("`--new-worktree` requires `--write`.")
        if getattr(args, "add_dirs", None):
            raise ValueError("`--add-dir` grants writable directory access and requires `--write`.")
        if args.subcommand == "reply":
            prior_ro = find_prior_thread_worktree(cache_root / "runs", target_thread)
            if prior_ro is not None:
                return _build_reused_worktree_workspace(
                    prior_ro,
                    sandbox_mode="read-only",
                    write_mode=None,
                    cwd_arg=cwd_arg,
                    target_cwd=target_cwd,
                )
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
        if new_worktree:
            raise ValueError("Cannot combine `--in-place` with `--new-worktree`.")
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

    if args.subcommand == "reply" and not new_worktree:
        prior = find_prior_thread_worktree(cache_root / "runs", target_thread)
        if prior is not None:
            return _build_reused_worktree_workspace(
                prior,
                sandbox_mode="workspace-write",
                write_mode="worktree",
                cwd_arg=cwd_arg,
                target_cwd=target_cwd,
            )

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
    ensure_cache_root(cache_root)
    if wt_path.parent.is_symlink():
        raise ValueError(f"Refusing to create worktree inside symlinked directory: {wt_path.parent}")
    ensure_private_directory(wt_path.parent)
    if not is_managed_worktree_path(str(wt_path), wt_path.parent):
        raise ValueError(f"Refusing to create worktree outside managed cache boundary: {wt_path}")
    lock_held = False
    if lock_stack is not None:
        lock_stack.enter_context(hold_worktree_shared_lock(str(wt_path), wt_path.parent))
        lock_held = True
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
    if not mapped_dir.is_dir() or not mapped_dir.resolve().is_relative_to(wt_path.resolve()):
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
        "worktree_lock_held": lock_held,
        "auto_skip_git": False,
    }


FORBIDDEN_CONFIG_KEYS = {
    "sandbox_mode",
    "sandbox_permissions",
    "sandbox_workspace_write",
    "writable_roots",
    "network_access",
    "approval_policy",
    "profile",
}


def _is_forbidden_config_segment(seg: str) -> bool:
    norm = seg.strip().lower()
    return norm in FORBIDDEN_CONFIG_KEYS or norm.startswith(("dangerously_bypass", "sandbox_"))


def should_disable_memories(args: argparse.Namespace) -> bool:
    sub = args.subcommand
    if bool(getattr(args, "with_memories", False)):
        return False
    if sub == "adversarial-review":
        return True
    if sub == "start" and bool(getattr(args, "fresh", False)):
        return True
    return False


class ConfigOverrideScanner:
    """Scan one CLI key=value override and collect decoded assignment paths."""

    BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
    # Codex also accepts bare strings such as inherit=all.
    BARE_VALUE = re.compile(r"[A-Za-z0-9_+./:-]+")
    ESCAPES = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.paths: List[Tuple[str, ...]] = []

    def invalid(self) -> ValueError:
        return ValueError(f"Invalid -c/--config override near character {self.pos + 1} (expected key=value).")

    def peek(self) -> str:
        while self.pos < len(self.text) and self.text[self.pos] in " \t":
            self.pos += 1
        return self.text[self.pos:self.pos + 1]

    def take(self, token: str) -> bool:
        if self.peek() != token:
            return False
        self.pos += 1
        return True

    def match(self, pattern: re.Pattern) -> str:
        match = pattern.match(self.text, self.pos)
        if match is None:
            raise self.invalid()
        self.pos = match.end()
        return match.group()

    def _decode_basic_escape(self, *, allow_line_ending: bool = False) -> str:
        escape = self.text[self.pos:self.pos + 1]
        self.pos += 1
        if escape in self.ESCAPES:
            return self.ESCAPES[escape]
        if escape in ("u", "U"):
            width = 4 if escape == "u" else 8
            digits = self.text[self.pos:self.pos + width]
            if len(digits) != width or re.fullmatch(r"[0-9a-fA-F]+", digits) is None:
                raise self.invalid()
            codepoint = int(digits, 16)
            if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                raise self.invalid()
            self.pos += width
            return chr(codepoint)
        if allow_line_ending and escape in (" ", "\t", "\n", "\r"):
            pos = self.pos - 1
            while pos < len(self.text) and self.text[pos] in (" ", "\t"):
                pos += 1
            if pos < len(self.text) and self.text[pos] == "\r":
                pos += 1
            if pos >= len(self.text) or self.text[pos] != "\n":
                raise self.invalid()
            pos += 1
            while pos < len(self.text) and self.text[pos] in (" ", "\t", "\n", "\r"):
                pos += 1
            self.pos = pos
            return ""
        raise self.invalid()

    def quoted(self, quote: str) -> str:
        self.pos += 1
        parts: List[str] = []
        while self.pos < len(self.text):
            char = self.text[self.pos]
            self.pos += 1
            if char == quote:
                return "".join(parts)
            if quote == '"' and char == "\\":
                char = self._decode_basic_escape(allow_line_ending=False)
            elif (ord(char) < 32 and char != "\t") or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF:
                raise self.invalid()
            parts.append(char)
        raise self.invalid()

    def multiline_quoted(self, quote: str) -> str:
        delim = quote * 3
        self.pos += 3
        if self.text.startswith("\r\n", self.pos):
            self.pos += 2
        elif self.text.startswith("\n", self.pos):
            self.pos += 1
        parts: List[str] = []
        while self.pos < len(self.text):
            if self.text.startswith(delim, self.pos):
                run_end = self.pos
                while run_end < len(self.text) and self.text[run_end] == quote:
                    run_end += 1
                run_len = run_end - self.pos
                if run_len > 5:
                    raise self.invalid()
                if run_len > 3:
                    parts.append(quote * (run_len - 3))
                self.pos = run_end
                return "".join(parts)
            char = self.text[self.pos]
            self.pos += 1
            if quote == '"' and char == "\\":
                parts.append(self._decode_basic_escape(allow_line_ending=True))
                continue
            if (ord(char) < 32 and char not in ("\t", "\n", "\r")) or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF:
                raise self.invalid()
            parts.append(char)
        raise self.invalid()

    def assignment(self, depth: int, prefix: Tuple[str, ...]) -> None:
        keys = list(prefix)
        while True:
            char = self.peek()
            keys.append(self.quoted(char) if char in ("'", '"') else self.match(self.BARE_KEY))
            if not self.take("."):
                break
        if not self.take("="):
            raise self.invalid()
        path = tuple(keys)
        self.paths.append(path)
        self.value(depth, path)

    def array_whitespace(self) -> None:
        # Arrays can span lines and include TOML comments.
        while self.pos < len(self.text):
            self.peek()
            ch = self.text[self.pos:self.pos + 1]
            if ch in ("\n", "\r"):
                self.pos += 1
            elif ch == "#":
                self.pos += 1
                while self.pos < len(self.text) and self.text[self.pos] not in ("\n", "\r"):
                    c = self.text[self.pos]
                    if (ord(c) < 32 and c != "\t") or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF:
                        raise self.invalid()
                    self.pos += 1
            else:
                break

    def value(self, depth: int, path: Tuple[str, ...]) -> None:
        if depth > 64:
            raise self.invalid()
        char = self.peek()
        if char in ("'", '"'):
            if self.text.startswith(char * 3, self.pos):
                self.multiline_quoted(char)
            else:
                self.quoted(char)
        elif self.take("{"):
            if not self.take("}"):
                while True:
                    self.assignment(depth + 1, path)
                    if self.take("}"):
                        break
                    if not self.take(","):
                        raise self.invalid()
        elif self.take("["):
            self.array_whitespace()
            while not self.take("]"):
                self.value(depth + 1, path)
                self.array_whitespace()
                if self.take("]"):
                    break
                if not self.take(","):
                    raise self.invalid()
                self.array_whitespace()
        else:
            self.match(self.BARE_VALUE)

    def scan(self) -> List[Tuple[str, ...]]:
        self.assignment(0, ())
        if self.peek():
            raise self.invalid()
        return self.paths


@contextlib.contextmanager
def hold_run_meta_lock(run_dir: Path):
    if fcntl is None:
        raise OSError("Run metadata locking is unavailable.")
    if run_dir.is_symlink():
        raise ValueError(f"Refusing to lock symlinked run directory: {run_dir}")
    run_dir.chmod(0o700)
    lock_path = run_dir / ".meta.lock"
    with open_private_file(lock_path, "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        yield


def update_run_meta_atomic(
    run_dir: Path,
    meta_path: Path,
    mutator: Callable[[Dict[str, Any]], Dict[str, Any]],
) -> Dict[str, Any]:
    with hold_run_meta_lock(run_dir):
        try:
            latest = json.loads(meta_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            latest = {}
        if not isinstance(latest, dict):
            raise ValueError(f"Expected a JSON object in {meta_path}")
        changes = mutator(latest)
        if changes:
            latest.update(changes)
            write_json_atomic(meta_path, latest)
        return latest


def validate_config_override(
    item: str, *, memories_disabled: bool = False, service_tier: Optional[str] = None,
) -> None:
    for path in ConfigOverrideScanner(item).scan():
        if service_tier is not None and len(path) == 1 and path[0].lower() == "service_tier":
            raise ValueError("--service-tier conflicts with a top-level service_tier -c/--config override.")
        if tuple(seg.lower() for seg in path[:2]) == ("windows", "sandbox"):
            raise ValueError(
                "Overriding `windows.sandbox` via -c/--config is forbidden; sandboxing is enforced by codex_run.py."
            )
        for seg in path:
            if _is_forbidden_config_segment(seg):
                raise ValueError(
                    f"Overriding `{seg}` via -c/--config is forbidden; sandboxing and approval policy are enforced by codex_run.py."
                )
            if memories_disabled and seg.strip().lower() in ("memories", "use_memories", "generate_memories"):
                raise ValueError(
                    f"Overriding `{seg}` via -c/--config conflicts with --fresh memory isolation; pass --with-memories explicitly."
                )


def normalize_service_tier(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    clean = raw.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", clean) or re.search(r"[\x00-\x1f\x7f-\x9f]", raw):
        raise ValueError("--service-tier must contain 1–32 ASCII letters, digits, underscores, or hyphens.")
    return clean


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
    resume_all: bool = False,
    review_args: Optional[List[str]] = None,
    max_sandbox_ceiling: Optional[str] = None,
) -> List[str]:
    enforce_sandbox_ceiling(args, max_sandbox_ceiling, sandbox_mode)
    sub = args.subcommand
    cmd: List[str] = [launcher, "exec", "--color", "never"]
    if pass_cd or sub in ("review", "adversarial-review"):
        cmd.extend(["-C", effective_cwd])

    if getattr(args, "add_dirs", None) and sandbox_mode != "workspace-write":
        raise ValueError("`--add-dir` grants writable directory access and requires `--write`.")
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

    service_tier = normalize_service_tier(getattr(args, "service_tier", None))
    if service_tier is not None:
        cmd.extend(["-c", f'service_tier="{service_tier}"'])

    if sub != "review":
        for raw_img in getattr(args, "images", None) or []:
            img_path = expand_path(raw_img, home)
            if not img_path.is_file():
                raise ValueError(f"--image does not exist or is not a file: {raw_img}")
            cmd.extend(["-i", str(img_path)])

    if bool(getattr(args, "skip_git_repo_check", False)) or auto_skip_git:
        cmd.append("--skip-git-repo-check")

    disable_mem = should_disable_memories(args)
    if disable_mem:
        cmd.extend(
            [
                "-c",
                "features.memories=false",
                "-c",
                "memories.use_memories=false",
                "-c",
                "memories.generate_memories=false",
            ]
        )

    for item in getattr(args, "config_overrides", None) or []:
        validate_config_override(item, memories_disabled=disable_mem, service_tier=service_tier)
        cmd.extend(["-c", item])

    if sub in ("reply", "fork"):
        cmd.extend(["-c", f'sandbox_mode="{sandbox_mode}"'])
        assert target_thread is not None
        if sub == "reply" and target_thread == "last":
            if resume_all:
                cmd.append("--all")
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
                    stat_text = stat_file.read_text(encoding="utf-8", errors="replace")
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


def terminate_pgid_by_id(
    pgid: Optional[int],
    pid: Optional[int],
    *,
    proc: Optional[subprocess.Popen] = None,
) -> None:
    target_pgid = pgid if isinstance(pgid, int) and pgid > 0 else (pid if isinstance(pid, int) and pid > 0 else None)
    if target_pgid is not None:
        try:
            os.killpg(target_pgid, signal.SIGTERM)
        except OSError:
            if isinstance(pid, int) and pid > 0 and (proc is None or proc.returncode is None):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass

        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if proc is not None:
                proc.poll()
            if not is_pgid_alive(target_pgid):
                return
            time.sleep(0.05)

        try:
            os.killpg(target_pgid, signal.SIGKILL)
        except OSError:
            if isinstance(pid, int) and pid > 0 and (proc is None or proc.returncode is None):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline:
            if proc is not None:
                proc.poll()
            if not is_pgid_alive(target_pgid):
                return
            time.sleep(0.05)


def terminate_process_group(proc: subprocess.Popen) -> None:
    terminate_pgid_by_id(proc.pid, proc.pid if proc.poll() is None else None, proc=proc)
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
        remove_managed_worktree(
            wt_raw=wt_raw,
            worktrees_root=worktrees_root,
            src_root=src_root if isinstance(src_root, str) else None,
            wt_branch=wt_branch if isinstance(wt_branch, str) else None,
        )


def execute_codex_run(args: argparse.Namespace) -> int:
    home = get_home_dir()
    redact = ProxyRedactor(known_proxy_values(home))
    is_review_sub = args.subcommand in ("review", "adversarial-review")

    try:
        delegate_depth = _parse_delegate_depth()
        if delegate_depth >= 1:
            raise ValueError(
                f"Nested recursive codex_run.py invocation is blocked ({DELEGATE_DEPTH_ENV}={delegate_depth})."
            )
        max_sandbox_ceiling = parse_max_sandbox_ceiling()
        enforce_sandbox_ceiling(args, max_sandbox_ceiling)
        idle_timeout_seconds = getattr(args, "idle_timeout", None)
        if idle_timeout_seconds is not None and (not math.isfinite(idle_timeout_seconds) or idle_timeout_seconds <= 0):
            raise ValueError("--idle-timeout must be a positive finite number of seconds (> 0).")
        service_tier = normalize_service_tier(getattr(args, "service_tier", None))
        for item in getattr(args, "config_overrides", None) or []:
            validate_config_override(
                item, memories_disabled=should_disable_memories(args), service_tier=service_tier,
            )
        target_thread, stdin_marker = resolve_target_thread_and_marker(args)
        args.stdin_marker = stdin_marker
        if not is_review_sub:
            prompt_text = read_prompt_input(args, home)
        else:
            prompt_text = ""
    except ValueError as exc:
        redact.write_stderr(f"Error: {exc}\n")
        return 2

    try:
        max_inline_bytes = resolve_max_inline_bytes(getattr(args, "max_inline_bytes", None))
    except ValueError as exc:
        redact.write_stderr(f"Error: {exc}\n")
        return 2

    timeout_seconds = getattr(args, "timeout", None)
    if timeout_seconds is not None and (
        math.isnan(timeout_seconds) or math.isinf(timeout_seconds) or timeout_seconds <= 0
    ):
        redact.write_stderr("Error: --timeout must be a positive number of seconds (> 0).\n")
        return 2

    cwd_arg = getattr(args, "cwd", None)
    if cwd_arg is not None:
        cwd_path = expand_path(cwd_arg, home)
        if not cwd_path.is_dir():
            redact.write_stderr(f"Error: --cwd does not exist or is not a directory: {cwd_arg}\n")
            return 2
        target_cwd = str(cwd_path)
    else:
        target_cwd = os.getcwd()

    nvm_candidates = discover_nvm_codex_bins(home)
    launcher, _ = resolve_codex_launcher(home, nvm_candidates)
    if not launcher or not (os.path.isfile(launcher) and os.access(launcher, os.X_OK)):
        redact.write_stderr("Error: Codex CLI binary not found. Run `codex_run.py status` to inspect launcher discovery.\n")
        return 127
    env = build_codex_env(home, nvm_candidates)

    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    if args.subcommand == "reply" and target_thread == "last":
        resolved_last_tid = resolve_latest_cached_thread_id(
            cache_root / "runs",
            requested_cwd=target_cwd if cwd_arg is not None else None,
        )
        if resolved_last_tid is not None:
            target_thread = resolved_last_tid
    run_id = make_run_id(args.subcommand)
    run_dir = cache_root / "runs" / run_id
    last_msg_path = run_dir / "last_message.md"

    with contextlib.ExitStack() as worktree_lock_stack:
        try:
            ws = prepare_workspace_and_sandbox(
                args,
                home=home,
                cache_root=cache_root,
                run_id=run_id,
                cwd_arg=cwd_arg,
                target_cwd=target_cwd,
                target_thread=target_thread,
                lock_stack=worktree_lock_stack,
            )
        except ValueError as exc:
            redact.write_stderr(f"Error: {exc}\n")
            return 2

        if ws["worktree_path"]:
            if not ws.get("worktree_lock_held"):
                worktree_lock_stack.enter_context(
                    hold_worktree_shared_lock(ws["worktree_path"], cache_root / "worktrees")
                )
            if not (Path(ws["worktree_path"]).is_dir() and Path(ws["effective_cwd"]).is_dir()):
                label = "Reused worktree" if ws["worktree_reused"] else "Worktree"
                redact.write_stderr(
                    f"Error: {label} was removed or its working directory is missing: {ws['effective_cwd']}\n"
                )
                return 2
        return _execute_codex_run_with_workspace(
            args,
            home=home,
            cache_root=cache_root,
            launcher=launcher,
            env=env,
            run_id=run_id,
            run_dir=run_dir,
            last_msg_path=last_msg_path,
            ws=ws,
            target_thread=target_thread,
            is_review_sub=is_review_sub,
            prompt_text=prompt_text,
            max_inline_bytes=max_inline_bytes,
            timeout_seconds=timeout_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
            max_sandbox_ceiling=max_sandbox_ceiling,
            run_scope=worktree_lock_stack,
            redact=redact,
        )


def _execute_codex_run_with_workspace(
    args: argparse.Namespace,
    *,
    home: Path,
    cache_root: Path,
    launcher: str,
    env: Dict[str, str],
    run_id: str,
    run_dir: Path,
    last_msg_path: Path,
    ws: Dict[str, Any],
    target_thread: Optional[str],
    is_review_sub: bool,
    prompt_text: str,
    max_inline_bytes: int,
    timeout_seconds: Optional[float],
    idle_timeout_seconds: Optional[float],
    max_sandbox_ceiling: Optional[str],
    run_scope: contextlib.ExitStack,
    redact: ProxyRedactor,
) -> int:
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
            redact.write_stderr(f"Error: {exc}\n")
            return 2
        stdin_payload = review_req["stdin_payload"]
        prompt_record = review_req["prompt_record"]

    raw_last_msg_path = run_dir / ".last_message.raw.md"

    def _unlink_raw_last_msg() -> None:
        try:
            raw_last_msg_path.unlink()
        except OSError:
            pass

    try:
        cmd = build_exec_command(
            launcher,
            args,
            home=home,
            pass_cd=ws["pass_cd"],
            effective_cwd=effective_cwd,
            last_msg_path=raw_last_msg_path,
            target_thread=target_thread,
            sandbox_mode=sandbox_mode,
            auto_skip_git=ws["auto_skip_git"],
            resume_all=bool(
                ws.get("worktree_path")
                or (args.subcommand == "reply" and target_thread == "last" and _latest_run_had_worktree(cache_root / "runs"))
            ),
            review_args=review_req["review_args"] if review_req is not None else None,
            max_sandbox_ceiling=max_sandbox_ceiling,
        )
    except ValueError as exc:
        rollback_created_worktree(ws, cache_root / "worktrees")
        redact.write_stderr(f"Error: {exc}\n")
        return 2

    try:
        ensure_cache_root(cache_root)
        ensure_private_directory(run_dir.parent)
        ensure_private_directory(run_dir)
    except (ValueError, OSError) as exc:
        rollback_created_worktree(ws, cache_root / "worktrees")
        redact.write_stderr(f"Error: {exc}\n")
        return 2
    run_scope.callback(_unlink_raw_last_msg)
    prompt_path = run_dir / "prompt.txt"
    events_path = run_dir / "events.jsonl"
    stderr_path = run_dir / "stderr.log"
    meta_path = run_dir / "meta.json"

    write_private_text(prompt_path, prompt_record)
    for artifact in (events_path, stderr_path, last_msg_path, raw_last_msg_path):
        write_private_text(artifact, "")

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
    config_defaults = read_codex_config_defaults(home)
    raw_effective_model = getattr(args, "model", None) or config_defaults.get("model")
    effective_model = redact(raw_effective_model) if isinstance(raw_effective_model, str) else raw_effective_model
    stream_lock = threading.Lock()
    event_stream = EventStreamAccumulator(retain_history=False, redact=redact)
    meta: Dict[str, Any] = {
        "run_id": run_id,
        "subcommand": args.subcommand,
        "status": "running",
        "thread_id": target_thread if (args.subcommand == "reply" and target_thread != "last") else None,
        "parent_thread_id": target_thread,
        "fresh": bool(getattr(args, "fresh", False)),
        "fresh_thread": True if args.subcommand in ("start", "review", "adversarial-review") else False,
        "memories_disabled": should_disable_memories(args),
        "spec_path": review_req["spec_path"] if review_req is not None else None,
        "target_files": review_req.get("target_files", []) if review_req is not None else [],
        "untracked_targets": review_req.get("untracked_targets", []) if review_req is not None else [],
        "sandbox_mode": sandbox_mode,
        "write_mode": ws["write_mode"],
        "model": effective_model,
        "reasoning_effort": getattr(args, "reasoning_effort", None),
        "service_tier": normalize_service_tier(getattr(args, "service_tier", None)),
        "cwd": effective_cwd,
        "source_repo_root": ws["source_repo_root"],
        "worktree_path": ws["worktree_path"],
        "worktree_branch": ws["worktree_branch"],
        "worktree_reused": ws["worktree_reused"],
        "worktree_cleaned": False if ws["worktree_path"] else None,
        "launcher_path": launcher,
        "command": [redact(arg) for arg in cmd],
        "runner_pid": os.getpid(),
        "runner_start_id": get_process_start_id(os.getpid()),
        "pid": None,
        "pid_start_id": None,
        "pgid": None,
        "exit_code": None,
        "timed_out": False,
        "timeout_reason": None,
        "timeout_seconds": timeout_seconds,
        "idle_timeout_seconds": idle_timeout_seconds,
        "started_at": started_iso,
        "finished_at": None,
        "duration_seconds": None,
        "token_usage": None,
        "net_new_input_tokens": None,
        "context_usage": None,
        "errors": [],
        "warnings": [],
        "progress": dict(event_stream.progress),
        "output_bytes": 0,
        "output_source": None,
        "partial_output": False,
        "truncated": False,
        "paths": paths_record,
    }
    update_run_meta_atomic(run_dir, meta_path, lambda latest: {**meta, **latest})

    def update_meta(**fields: Any) -> None:
        update_run_meta_atomic(run_dir, meta_path, lambda latest: fields)

    _cancelled = threading.Event()
    proc_holder: Dict[str, Any] = {"proc": None, "signum": None}

    def _on_signal(signum: int, _frame: Any) -> None:
        if proc_holder["signum"] is None:
            proc_holder["signum"] = signum
        _cancelled.set()
        p = proc_holder["proc"]
        if p is not None and p.pid > 0:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                if p.returncode is None:
                    try:
                        os.kill(p.pid, signal.SIGTERM)
                    except OSError:
                        pass

    triggered_timeout_reason = None
    stderr_tail = bytearray()
    stderr_truncated = False
    stop_draining = threading.Event()
    drain_errors: List[str] = []

    prev_handlers: Dict[int, Any] = {}

    def restore_signals() -> None:
        for sig, prev in list(prev_handlers.items()):
            signal.signal(sig, prev)
            prev_handlers.pop(sig, None)

    for sig in (signal.SIGINT, signal.SIGTERM):
        prev_handlers[sig] = signal.signal(sig, _on_signal)
    run_scope.callback(restore_signals)
    def _finish_prelaunch_cancel() -> int:
        sig = proc_holder["signum"]

        def _mark_cancelled(latest: Dict[str, Any]) -> Dict[str, Any]:
            if latest.get("status") == "cancelled":
                return {}
            code = (128 + int(sig)) if sig is not None else 143
            msg = f"Terminated by signal {sig}." if sig is not None else "Cancelled via codex_run.py cancel."
            return {
                "status": "cancelled",
                "exit_code": code,
                "timed_out": False,
                "timeout_reason": None,
                "finished_at": utc_now_iso(),
                "duration_seconds": round(time.monotonic() - started_wall, 3),
                "errors": [msg],
            }

        final_meta = update_run_meta_atomic(run_dir, meta_path, _mark_cancelled)
        restore_signals()
        rc = final_meta.get("exit_code")
        return rc if isinstance(rc, int) else ((128 + int(sig)) if sig is not None else 143)

    try:
        if _cancelled.is_set() or (run_dir / "cancel.requested").is_file():
            return _finish_prelaunch_cancel()

        rollout_activity = (
            RolloutActivity(
                home,
                idle_timeout_seconds=idle_timeout_seconds,
                async_discovery=True,
                allow_initial_discovery_activity=(args.subcommand != "reply"),
            )
            if idle_timeout_seconds is not None
            else None
        )
        known_reply_thread = target_thread if args.subcommand == "reply" and target_thread != "last" else None
        if rollout_activity is not None:
            run_scope.callback(rollout_activity.close)
            rollout_activity.prebind(known_reply_thread)

        if _cancelled.is_set() or (run_dir / "cancel.requested").is_file():
            return _finish_prelaunch_cancel()

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=effective_cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,
                start_new_session=True,
            )
            run_started_mono = last_activity_mono = time.monotonic()
            proc_holder["proc"] = proc
        except OSError as exc:
            if _cancelled.is_set() or (run_dir / "cancel.requested").is_file():
                return _finish_prelaunch_cancel()
            launch_msg = redact(f"Failed to launch Codex CLI: {exc}")

            def _mark_launch_failed(latest: Dict[str, Any]) -> Dict[str, Any]:
                if latest.get("status") == "cancelled":
                    return {}
                if (run_dir / "cancel.requested").is_file():
                    return {
                        "status": "cancelled",
                        "exit_code": 143,
                        "timed_out": False,
                        "timeout_reason": None,
                        "finished_at": utc_now_iso(),
                        "duration_seconds": round(time.monotonic() - started_wall, 3),
                        "errors": ["Cancelled via codex_run.py cancel."],
                    }
                if latest.get("status") == "running":
                    return {
                        "status": "failed",
                        "exit_code": 127,
                        "finished_at": utc_now_iso(),
                        "duration_seconds": round(time.monotonic() - started_wall, 3),
                        "errors": [launch_msg],
                    }
                return {}

            final_meta = update_run_meta_atomic(run_dir, meta_path, _mark_launch_failed)
            restore_signals()
            if final_meta.get("status") == "cancelled":
                rc = final_meta.get("exit_code")
                return rc if isinstance(rc, int) else 143
            redact.write_stderr(f"Error: Failed to launch Codex CLI: {exc}\n")
            return 127

        update_meta(pid=proc.pid, pid_start_id=get_process_start_id(proc.pid), pgid=proc.pid)

        startup_line = redact(
            f"[codex-delegate | started | run_id={run_id} | meta={meta_path} | "
            f"inspect: codex_run.py runs {run_id} | cancel: codex_run.py cancel {run_id}]\n"
        )
        try:
            err_fd: Optional[int] = sys.stderr.fileno()
        except (OSError, ValueError, AttributeError):
            err_fd = None
        if err_fd is not None:
            try:
                os.write(err_fd, startup_line.encode("utf-8"))
            except OSError:
                pass
        else:
            try:
                redact.write_stderr(startup_line)
                sys.stderr.flush()
            except OSError:
                pass

        def feed_stdin() -> None:
            assert proc.stdin is not None
            try:
                if stdin_payload:
                    proc.stdin.write(stdin_payload.encode("utf-8", errors="replace"))
            except OSError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        def note_activity() -> None:
            nonlocal last_activity_mono
            now = time.monotonic()
            with stream_lock:
                last_activity_mono = max(last_activity_mono, now)

        def pipe_chunks(pipe):
            while not stop_draining.is_set():
                chunk = os.read(pipe.fileno(), 8192)
                if not chunk:
                    break
                note_activity()
                yield chunk

        reported_thread_id = None

        def drain_stdout() -> None:
            nonlocal reported_thread_id
            assert proc.stdout is not None
            last_meta_flush = 0.0
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            pending_line: List[str] = []

            def feed_line(line: str) -> None:
                nonlocal last_meta_flush, reported_thread_id
                if stop_draining.is_set():
                    return
                old_thread = event_stream.thread_id
                if not event_stream.feed_line(line):
                    return
                thread_id = event_stream.thread_id
                urgent = old_thread != thread_id
                if urgent:
                    with stream_lock:
                        reported_thread_id = thread_id
                now = time.monotonic()
                if urgent or now - last_meta_flush >= 2.0:
                    progress = dict(event_stream.progress)
                    try:
                        update_run_meta_atomic(
                            run_dir, meta_path,
                            lambda latest: {
                                "thread_id": thread_id or latest.get("thread_id"),
                                "progress": progress,
                            } if not stop_draining.is_set() and latest.get("status") == "running" else {},
                        )
                        last_meta_flush = now
                    except OSError:
                        pass

            with proc.stdout as stdout, open_private_file(events_path, "wb") as ef:
                for chunk in pipe_chunks(stdout):
                    if stop_draining.is_set():
                        return
                    ef.write(chunk)
                    ef.flush()
                    lines = decoder.decode(chunk).split("\n")
                    if len(lines) > 1:
                        pending_line.append(lines[0])
                        feed_line("".join(pending_line))
                        pending_line.clear()
                        for line in lines[1:-1]:
                            feed_line(line)
                    pending_line.append(lines[-1])
                pending_line.append(decoder.decode(b"", final=True))
                if pending_line:
                    feed_line("".join(pending_line))

        def drain_stderr() -> None:
            assert proc.stderr is not None
            carry = ""
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            stderr_redactor = StderrProxyRedactor(redact)
            with proc.stderr as stderr, open_private_file(stderr_path, "w") as sf:
                for chunk in pipe_chunks(stderr):
                    if stop_draining.is_set():
                        return
                    text = carry + decoder.decode(chunk)
                    carry = ""
                    # Preserve an ANSI sequence split across a read boundary.
                    offset = text.rfind("\x1b")
                    if offset >= 0 and ANSI_PREFIX_RE.fullmatch(text, offset) and len(text) - offset <= 8192:
                        text, carry = text[:offset], text[offset:]
                    persist_stderr(sf, stderr_redactor.feed(strip_ansi(text)))
                if not stop_draining.is_set():
                    text = strip_ansi(carry + decoder.decode(b"", final=True))
                    persist_stderr(sf, stderr_redactor.feed(text, final=True))

        def persist_stderr(stream, text: str) -> None:
            nonlocal stderr_truncated
            if not text:
                return
            stream.write(text)
            stream.flush()
            encoded = text.encode("utf-8")
            with stream_lock:
                if stop_draining.is_set():
                    return
                stderr_tail.extend(encoded)
                overflow = len(stderr_tail) - STDERR_TAIL_BYTES
                if overflow > 0:
                    del stderr_tail[:overflow]
                    stderr_truncated = True

        def drain_log(name: str, drain: Callable[[], None]) -> None:
            try:
                drain()
            except Exception as exc:
                message = redact(f"Failed to drain {name}: {exc}")
                with stream_lock:
                    if not stop_draining.is_set():
                        drain_errors.append(message)

        t_in = threading.Thread(target=feed_stdin, daemon=True)
        t_out = threading.Thread(target=drain_log, args=("stdout", drain_stdout), daemon=True)
        t_err = threading.Thread(target=drain_log, args=("stderr", drain_stderr), daemon=True)
        t_in.start()
        t_out.start()
        t_err.start()

        wall_deadline = run_started_mono + timeout_seconds if timeout_seconds is not None else math.inf

        def check_rollout(*, immediate: bool = False, max_wait: Optional[float] = None) -> bool:
            if rollout_activity is None:
                return False
            with stream_lock:
                thread_id = known_reply_thread or reported_thread_id
            if args.subcommand == "fork" and thread_id == target_thread:
                return False
            if rollout_activity.check(thread_id, immediate=immediate, max_wait=max_wait):
                note_activity()
                return True
            return False

        def idle_deadline() -> float:
            if idle_timeout_seconds is None:
                return math.inf
            with stream_lock:
                return last_activity_mono + idle_timeout_seconds

        while True:
            if _cancelled.is_set():
                terminate_process_group(proc)
                break
            if proc.poll() is not None:
                break
            if time.monotonic() < min(wall_deadline, idle_deadline()):
                check_rollout()
            if proc.poll() is not None:
                break
            if _cancelled.is_set():
                continue
            idle_at = idle_deadline()
            remaining = min(wall_deadline, idle_at) - time.monotonic()
            if remaining <= 0:
                if idle_at < wall_deadline:
                    prior_idle_at = idle_at
                    with stream_lock:
                        fresh_activity = last_activity_mono
                    if fresh_activity <= prior_idle_at and fresh_activity + idle_timeout_seconds > prior_idle_at:
                        if time.monotonic() < min(wall_deadline, fresh_activity + idle_timeout_seconds):
                            continue
                    wall_rem = max(0.0, wall_deadline - time.monotonic())
                    rollout_grew = check_rollout(immediate=True, max_wait=wall_rem)
                    if _cancelled.is_set():
                        continue
                    with stream_lock:
                        latest_activity = last_activity_mono
                    active_before_expiry = rollout_grew or (
                        latest_activity <= prior_idle_at
                        and latest_activity + idle_timeout_seconds > prior_idle_at
                    )
                    if active_before_expiry:
                        now = time.monotonic()
                        idle_at = idle_deadline()
                        if now >= wall_deadline:
                            if proc.poll() is None:
                                triggered_timeout_reason = "wall"
                                terminate_process_group(proc)
                            break
                        if proc.poll() is not None:
                            break
                        if now < min(wall_deadline, idle_at):
                            continue
                    else:
                        triggered_timeout_reason = "idle"
                        terminate_process_group(proc)
                        break
                triggered_timeout_reason = "wall" if wall_deadline <= idle_at else "idle"
                terminate_process_group(proc)
                break
            try:
                proc.wait(timeout=min(0.1, remaining))
                break
            except subprocess.TimeoutExpired:
                continue

        if is_pgid_alive(proc.pid):
            terminate_process_group(proc)
        proc_holder["proc"] = None

        drain_deadline = time.monotonic() + 2.0
        for worker in (t_out, t_err, t_in):
            worker.join(timeout=max(0.0, drain_deadline - time.monotonic()))
        pending_logs = [
            name for name, worker in (("stdout", t_out), ("stderr", t_err)) if worker.is_alive()
        ]
        with stream_lock:
            stop_draining.set()
    except BaseException as exc:
        p = proc_holder.get("proc")
        if p is not None:
            try:
                terminate_process_group(p)
            except Exception:
                pass
        try:
            update_run_meta_atomic(
                run_dir, meta_path,
                lambda latest: {
                    "status": "failed",
                    "finished_at": utc_now_iso(),
                    "duration_seconds": round(time.monotonic() - started_wall, 3),
                    "errors": [
                        *(latest.get("errors") or []), redact(f"Runner aborted unexpectedly: {exc!r}"),
                    ],
                } if latest.get("status") == "running" else {},
            )
        except (OSError, ValueError):
            pass
        raise
    clean_stderr = stderr_tail.decode("utf-8", errors="ignore").strip()
    parsed = event_stream.result()
    resolved_tid = parsed["thread_id"] or (
        target_thread if (args.subcommand == "reply" and target_thread != "last") else None
    )

    body = ""
    output_source = "empty"
    if raw_last_msg_path.is_file():
        try:
            raw_last_msg_path.chmod(0o600)
        except OSError:
            pass
        try:
            body = raw_last_msg_path.read_text(encoding="utf-8", errors="replace")
            if body.strip():
                output_source = "final_file"
        except OSError as exc:
            drain_errors.append(redact(f"Failed to read staged output: {exc}"))
    _unlink_raw_last_msg()
    if not body.strip() and parsed["agent_messages"]:
        body = parsed["agent_messages"][-1]
        output_source = "events_fallback"
    safe_body = redact(body)
    publish_error: Optional[str] = None
    try:
        if safe_body or not last_msg_path.is_file():
            write_private_text_atomic(last_msg_path, safe_body)
    except OSError as exc:
        publish_error = redact(f"Failed to publish last_message.md: {exc}")
        drain_errors.append(publish_error)
    body = safe_body

    bound_rollout = (
        rollout_activity.path
        if (rollout_activity is not None and rollout_activity.thread_id == resolved_tid)
        else None
    )
    rollout_ctx: Optional[Dict[str, Any]] = None
    if resolved_tid and not _cancelled.is_set() and not (run_dir / "cancel.requested").is_file():
        ctx_holder: Dict[str, Any] = {"value": None}
        ctx_done = threading.Event()

        def _read_ctx() -> None:
            try:
                if bound_rollout is not None:
                    ctx_holder["value"] = read_rollout_context_usage(
                        home, resolved_tid, rollout_path=bound_rollout
                    )
                else:
                    ctx_holder["value"] = read_rollout_context_usage(home, resolved_tid)
            finally:
                ctx_done.set()

        ctx_thread = threading.Thread(target=_read_ctx, daemon=True)
        ctx_thread.start()
        ctx_deadline = time.monotonic() + 2.0
        while not ctx_done.is_set():
            if _cancelled.is_set() or (run_dir / "cancel.requested").is_file():
                break
            rem = ctx_deadline - time.monotonic()
            if rem <= 0:
                break
            ctx_done.wait(timeout=min(0.02, rem))
        if ctx_done.is_set():
            rollout_ctx = ctx_holder["value"]

    final_model = meta["model"]
    context_usage: Optional[Dict[str, Any]] = None
    if rollout_ctx is not None:
        if not getattr(args, "model", None) and rollout_ctx.get("model"):
            final_model = redact(rollout_ctx["model"]) if isinstance(rollout_ctx["model"], str) else rollout_ctx["model"]
        if rollout_ctx.get("context_tokens") is not None:
            context_usage = {
                "context_tokens": rollout_ctx["context_tokens"],
                "context_window": rollout_ctx["context_window"],
                "utilization": rollout_ctx["utilization"],
            }

    output_bytes = len(body.encode("utf-8"))
    rendered_body, truncated = render_output_body(
        body, last_msg_path, max_inline_bytes, persisted=(publish_error is None)
    )
    event_errors = [redact(error) for error in parsed["errors"]]
    warnings_list = [*(redact(warning) for warning in parsed["warnings"]), *drain_errors]
    if stderr_truncated:
        warnings_list.append("In-memory stderr tail capped at 64 KiB. See stderr.log for the full log.")
    if pending_logs:
        warnings_list.append(f"Log drain timed out for {', '.join(pending_logs)}. Output may be incomplete.")

    def finalize(latest: Dict[str, Any]) -> Dict[str, Any]:
        already_cancelled = latest.get("status") == "cancelled"
        cancelled_by_signal: Optional[int] = proc_holder["signum"]
        external_cancel = already_cancelled or (run_dir / "cancel.requested").is_file()
        was_cancelled = cancelled_by_signal is not None or external_cancel

        errors_list = list(event_errors)
        timeout_reason = None if was_cancelled else triggered_timeout_reason
        finished_at = utc_now_iso()
        if already_cancelled:
            status = "cancelled"
            final_rc = latest["exit_code"] if latest.get("exit_code") is not None else 143
            finished_at = latest.get("finished_at") or finished_at
            prior_errors = [e for e in (latest.get("errors") or []) if isinstance(e, str)]
            errors_list = list(prior_errors)
            for err in event_errors:
                if err not in errors_list:
                    errors_list.append(err)
        elif was_cancelled:
            status = "cancelled"
            final_rc = (128 + cancelled_by_signal) if cancelled_by_signal is not None else 143
            if cancelled_by_signal is not None:
                errors_list.append(f"Terminated by signal {cancelled_by_signal}.")
            else:
                errors_list.append("Cancelled via codex_run.py cancel.")
        elif timeout_reason is not None:
            status = "timed_out"
            final_rc = 124
            if timeout_reason == "wall":
                errors_list.append(f"Codex run timed out after {timeout_seconds}s of total runtime.")
            else:
                errors_list.append(f"Codex run timed out after {idle_timeout_seconds}s of idle time.")
        elif publish_error is not None:
            status = "failed"
            final_rc = 1
            errors_list.append(publish_error)
        elif proc.returncode == 0:
            status = "succeeded"
            final_rc = 0
        else:
            status = "failed"
            final_rc = proc.returncode if proc.returncode is not None else 1
            if not errors_list and warnings_list:
                errors_list.extend(warnings_list)

        partial_output = (
            bool(pending_logs or drain_errors)
            or (status != "succeeded" and bool(body.strip()))
            or (status == "succeeded" and output_source == "empty")
            or (status == "succeeded" and output_source == "events_fallback" and not parsed["turn_completed"])
        )

        return {
            "status": status,
            "thread_id": resolved_tid,
            "model": final_model,
            "exit_code": final_rc,
            "timed_out": timeout_reason is not None,
            "timeout_reason": timeout_reason,
            "finished_at": finished_at,
            "duration_seconds": round(time.monotonic() - started_wall, 3),
            "token_usage": parsed["token_usage"],
            "net_new_input_tokens": parsed["net_new_input_tokens"],
            "context_usage": context_usage,
            "errors": errors_list,
            "warnings": warnings_list,
            "output_bytes": output_bytes,
            "output_source": output_source,
            "partial_output": partial_output,
            "truncated": truncated,
            "progress": dict(event_stream.progress),
        }

    meta = update_run_meta_atomic(run_dir, meta_path, finalize)
    status = meta["status"]
    final_rc = meta["exit_code"] if meta["exit_code"] is not None else 1
    errors_list = meta["errors"]
    warnings_list = meta["warnings"]
    partial_output = meta["partial_output"]
    prune_run_cache(cache_root / "runs", preserve_run_id=run_id)
    restore_signals()

    tok_str = format_token_summary(parsed["token_usage"])
    tid_str = resolved_tid or "none"
    wt_part = f" | worktree={ws['worktree_path']}" if ws["worktree_path"] else ""
    net_part = (
        f" | net_in={parsed['net_new_input_tokens']}"
        if parsed["net_new_input_tokens"] is not None
        else ""
    )
    ctx_part = ""
    if context_usage is not None and context_usage.get("context_tokens") is not None:
        if context_usage.get("context_window"):
            pct = (context_usage["context_tokens"] / context_usage["context_window"]) * 100.0
            ctx_part = f" | ctx={context_usage['context_tokens']}/{context_usage['context_window']} ({pct:.1f}%)"
        else:
            ctx_part = f" | ctx={context_usage['context_tokens']}"
    warn_part = f" | warnings={len(warnings_list)}" if warnings_list else ""
    partial_part = " | partial=true" if partial_output else ""
    output_ref = str(last_msg_path) if publish_error is None else "none"
    header = (
        f"[codex-delegate | run_id={run_id} | thread_id={tid_str} | "
        f"status={status}{wt_part} | tokens({tok_str}){net_part}{ctx_part}{warn_part}{partial_part} | output={output_ref}]"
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
        if partial_output:
            sections.append(
                "[PARTIAL / UNFINISHED OUTPUT: run lacked a verified final completion output; "
                "treat below strictly as unfinished intermediate notes, not a final verdict]\n\n"
                + rendered_body
            )
        else:
            sections.append(rendered_body)

    redact.write_stdout("\n\n".join(sections) + "\n")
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
    pid_start_id = mdata.get("pid_start_id") if isinstance(mdata.get("pid_start_id"), str) else None
    if isinstance(pid, int) and matches_process_identity(pid, pid_start_id):
        return True
    runner_pid = mdata.get("runner_pid")
    runner_start_id = mdata.get("runner_start_id") if isinstance(mdata.get("runner_start_id"), str) else None
    if isinstance(runner_pid, int) and matches_process_identity(runner_pid, runner_start_id):
        return True
    return False


def _parse_utc_iso_seconds(raw: Optional[str]) -> Optional[float]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return max(0.0, round((datetime.now(timezone.utc) - parsed).total_seconds(), 1))
    except ValueError:
        return None


def _summarize_run_meta(run_dir: Path, mdata: Dict[str, Any]) -> Dict[str, Any]:
    active = is_meta_run_active(mdata)
    raw_status = str(mdata.get("status") or "unknown")
    effective_status = raw_status if (raw_status != "running" or active) else "stale_running"
    progress = mdata.get("progress") if isinstance(mdata.get("progress"), dict) else {}
    paths = mdata.get("paths") if isinstance(mdata.get("paths"), dict) else {}
    dur = mdata.get("duration_seconds")
    elapsed = _parse_utc_iso_seconds(mdata.get("started_at")) if effective_status == "running" else dur
    return {
        "run_id": str(mdata.get("run_id") or run_dir.name),
        "subcommand": mdata.get("subcommand"),
        "status": effective_status,
        "raw_status": raw_status,
        "is_active": active,
        "thread_id": mdata.get("thread_id"),
        "model": mdata.get("model"),
        "reasoning_effort": mdata.get("reasoning_effort"),
        "service_tier": mdata.get("service_tier"),
        "timeout_reason": mdata.get("timeout_reason"),
        "cwd": mdata.get("cwd"),
        "started_at": mdata.get("started_at"),
        "finished_at": mdata.get("finished_at"),
        "elapsed_seconds": elapsed,
        "completed_commands": progress.get("completed_commands", 0),
        "agent_messages": progress.get("agent_messages", 0),
        "last_event_at": progress.get("last_event_at"),
        "last_message_preview": progress.get("last_message_preview"),
        "output_source": mdata.get("output_source"),
        "partial_output": bool(mdata.get("partial_output", False)),
        "truncated": bool(mdata.get("truncated", False)),
        "meta_path": paths.get("meta") or str(run_dir / "meta.json"),
        "last_message_path": paths.get("last_message") or str(run_dir / "last_message.md"),
    }


def handle_runs(args: argparse.Namespace) -> int:
    home = get_home_dir()
    redact = ProxyRedactor(known_proxy_values(home))
    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    runs_dir = cache_root / "runs"

    explicit_id = getattr(args, "run_id_opt", None) or getattr(args, "run_id_pos", None)
    use_last = bool(getattr(args, "last", False))
    active_only = bool(getattr(args, "active", False))
    limit = int(getattr(args, "limit", 10))
    if limit <= 0:
        redact.write_stderr("Error: --limit must be > 0.\n")
        return 2

    if explicit_id and use_last:
        redact.write_stderr("Error: Cannot combine `<run_id>` with `--last`.\n")
        return 2

    entries: List[Tuple[str, float, Path, Dict[str, Any]]] = []
    if runs_dir.is_dir():
        for entry in runs_dir.iterdir():
            mfile = entry / "meta.json"
            if not mfile.is_file():
                continue
            try:
                mdata = json.loads(mfile.read_text(encoding="utf-8"))
                mtime = mfile.stat().st_mtime
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(mdata, dict):
                continue
            started_key = str(mdata.get("started_at") or "")
            entries.append((started_key, mtime, entry, mdata))

    entries.sort(key=lambda item: (item[0], item[1], item[2].name), reverse=True)

    if explicit_id or use_last:
        target_summary: Optional[Dict[str, Any]] = None
        if explicit_id:
            try:
                rid = validate_run_id_token(explicit_id)
            except ValueError as exc:
                redact.write_stderr(f"Error: {exc}\n")
                return 2
            mpath = runs_dir / rid / "meta.json"
            if not mpath.is_file():
                redact.write_stderr(f"Error: Run not found: {rid}\n")
                return 1
            try:
                mdata = json.loads(mpath.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                redact.write_stderr(f"Error: Failed to read meta.json for {rid}: {exc}\n")
                return 1
            target_summary = _summarize_run_meta(runs_dir / rid, mdata)
        else:
            if not entries:
                redact.write_stderr(f"Error: No cached runs found under {runs_dir}\n")
                return 1
            _, _, rdir, mdata = entries[0]
            target_summary = _summarize_run_meta(rdir, mdata)

        if getattr(args, "json", False):
            write_diagnostic_json({"run": target_summary}, redact)
        else:
            s = target_summary
            dur_str = f"{s['elapsed_seconds']}s" if s["elapsed_seconds"] is not None else "n/a"
            redact.write_stdout(
                f"run_id: {s['run_id']}\n"
                f"status: {s['status']} (active={s['is_active']}, partial={s['partial_output']})\n"
                f"subcommand: {s['subcommand']} | thread_id: {s['thread_id'] or 'none'}\n"
                f"elapsed: {dur_str} | completed_commands: {s['completed_commands']} | last_event_at: {s['last_event_at'] or 'none'}\n"
                f"meta: {s['meta_path']}\n"
                f"last_message: {s['last_message_path']}\n"
            )
        return 0

    summaries = [_summarize_run_meta(rdir, mdata) for _, _, rdir, mdata in entries]
    if active_only:
        summaries = [s for s in summaries if s["is_active"]]
    summaries = summaries[:limit]

    if getattr(args, "json", False):
        write_diagnostic_json({"cache_dir": str(cache_root), "runs": summaries}, redact)
    else:
        if not summaries:
            redact.write_stdout("No matching Codex runs.\n")
        else:
            for s in summaries:
                dur_str = f"{s['elapsed_seconds']}s" if s["elapsed_seconds"] is not None else "n/a"
                p_flag = " [PARTIAL]" if s["partial_output"] else ""
                redact.write_stdout(
                    f"{s['run_id']} | {s['status']}{p_flag} | cmds={s['completed_commands']} | "
                    f"elapsed={dur_str} | thread={s['thread_id'] or 'none'}\n"
                )
    return 0


def handle_cancel(args: argparse.Namespace) -> int:
    home = get_home_dir()
    redact = ProxyRedactor(known_proxy_values(home))
    cache_root = resolve_cache_dir(getattr(args, "cache_dir", None), home)
    runs_dir = cache_root / "runs"

    raw_ids = list(getattr(args, "run_ids", []) or [])
    opt_id = getattr(args, "run_id_opt", None)
    if opt_id:
        raw_ids.append(opt_id)
    cancel_all = bool(getattr(args, "all", False))

    if cancel_all and raw_ids:
        redact.write_stderr("Error: Cannot combine `<run_id>` with `--all`.\n")
        return 2
    if not cancel_all and not raw_ids:
        redact.write_stderr("Error: `cancel` requires `<run_id>` or `--all`.\n")
        return 2

    try:
        target_ids = [validate_run_id_token(r) for r in raw_ids]
    except ValueError as exc:
        redact.write_stderr(f"Error: {exc}\n")
        return 2

    cancelled: List[str] = []
    already_finished: List[str] = []
    errors: List[str] = []

    if runs_dir.is_symlink():
        redact.write_stderr(f"Error: Refusing symlinked runs directory: {runs_dir}\n")
        return 1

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

    if runs_dir.is_dir() and not runs_dir.is_symlink():
        ensure_cache_root(cache_root)
        ensure_private_directory(runs_dir)

    for rid in candidate_ids:
        run_dir = runs_dir / rid
        meta_path = run_dir / "meta.json"
        if run_dir.is_symlink() or meta_path.is_symlink():
            msg = f"Refusing symlinked run state for {rid}"
            errors.append(msg)
            redact.write_stderr(f"Error: {msg}\n")
            continue
        if not meta_path.is_file():
            msg = f"Run not found: {rid}"
            errors.append(msg)
            redact.write_stderr(f"Error: {msg}\n")
            continue

        def request_cancel(latest: Dict[str, Any]) -> Dict[str, Any]:
            if latest.get("status") == "running":
                write_private_text(run_dir / "cancel.requested", utc_now_iso() + "\n")
            return {}

        try:
            mdata = update_run_meta_atomic(run_dir, meta_path, request_cancel)
        except (OSError, ValueError) as exc:
            msg = f"Failed to request cancellation for {rid}: {exc}"
            errors.append(msg)
            redact.write_stderr(f"Error: {msg}\n")
            continue

        if mdata.get("status") != "running":
            already_finished.append(rid)
            continue

        pid = mdata.get("pid") if isinstance(mdata.get("pid"), int) else None
        pid_start_id = mdata.get("pid_start_id") if isinstance(mdata.get("pid_start_id"), str) else None
        pgid = mdata.get("pgid") if isinstance(mdata.get("pgid"), int) else pid
        runner_pid = mdata.get("runner_pid") if isinstance(mdata.get("runner_pid"), int) else None
        runner_start_id = (
            mdata.get("runner_start_id") if isinstance(mdata.get("runner_start_id"), str) else None
        )

        runner_verified = bool(
            runner_pid
            and runner_pid != os.getpid()
            and matches_process_identity(runner_pid, runner_start_id)
        )
        child_verified = matches_process_identity(pid, pid_start_id)

        if runner_verified and runner_pid is not None:
            try:
                os.kill(runner_pid, signal.SIGTERM)
            except OSError:
                pass

        if child_verified:
            terminate_pgid_by_id(pgid, pid)

        if runner_verified and runner_pid is not None:
            wait_deadline = time.monotonic() + 1.0
            while time.monotonic() < wait_deadline and matches_process_identity(runner_pid, runner_start_id):
                time.sleep(0.03)

        def finish_cancel(latest: Dict[str, Any]) -> Dict[str, Any]:
            if latest.get("status") != "running":
                return {}
            errs = list(latest.get("errors") or [])
            if not any("cancel" in str(e).lower() or "signal" in str(e).lower() for e in errs):
                errs.append("Cancelled via codex_run.py cancel.")
            return {
                "status": "cancelled",
                "finished_at": latest.get("finished_at") or utc_now_iso(),
                "exit_code": 143,
                "timed_out": False,
                "timeout_reason": None,
                "errors": redact.data(errs),
            }

        try:
            latest = update_run_meta_atomic(run_dir, meta_path, finish_cancel)
        except (OSError, ValueError) as exc:
            msg = f"Failed to record cancellation for {rid}: {exc}"
            errors.append(msg)
            redact.write_stderr(f"Error: {msg}\n")
            continue
        if latest.get("status") == "cancelled":
            cancelled.append(rid)
        else:
            already_finished.append(rid)

    ok = len(errors) == 0
    payload = {
        "ok": ok,
        "cancelled": cancelled,
        "already_finished": already_finished,
        "errors": errors,
    }
    write_diagnostic_json(payload, redact)
    return 0 if ok else 1


def read_cached_run_metas(runs_dir: Path) -> Dict[str, Tuple[Path, Dict[str, Any]]]:
    metas: Dict[str, Tuple[Path, Dict[str, Any]]] = {}
    if runs_dir.is_dir():
        for entry in sorted(runs_dir.iterdir(), key=lambda p: p.name):
            mfile = entry / "meta.json"
            if not mfile.is_file():
                continue
            try:
                mdata = json.loads(mfile.read_text(encoding="utf-8"))
                if isinstance(mdata, dict):
                    metas[entry.name] = (mfile, mdata)
            except (OSError, json.JSONDecodeError):
                continue
    return metas


def handle_cleanup(args: argparse.Namespace) -> int:
    home = get_home_dir()
    redact = ProxyRedactor(known_proxy_values(home))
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
        redact.write_stderr("Error: Cannot combine `<run_id>` with `--all`.\n")
        return 2
    if not clean_all and not raw_ids:
        redact.write_stderr("Error: `cleanup` requires `<run_id>` or `--all`.\n")
        return 2

    try:
        target_ids = [validate_run_id_token(r) for r in raw_ids]
    except ValueError as exc:
        redact.write_stderr(f"Error: {exc}\n")
        return 2

    all_metas = read_cached_run_metas(runs_dir)

    cleaned_ids: List[str] = []
    cleaned_worktrees: List[str] = []
    skipped: List[Dict[str, Any]] = []
    errors: List[str] = []
    processed_wt_paths: set[str] = set()

    if clean_all:
        candidate_ids = list(all_metas.keys())
        if worktrees_root.is_dir() and not worktrees_root.is_symlink():
            for wt_entry in sorted(worktrees_root.iterdir(), key=lambda p: p.name):
                if wt_entry.is_dir() and not wt_entry.is_symlink() and wt_entry.name not in all_metas:
                    candidate_ids.append(wt_entry.name)
    else:
        candidate_ids = target_ids

    if runs_dir.is_dir() and not runs_dir.is_symlink():
        ensure_cache_root(cache_root)
        ensure_private_directory(runs_dir)

    for rid in candidate_ids:
        meta_pair = all_metas.get(rid)
        fallback_wt = worktrees_root / rid
        if meta_pair is None and not fallback_wt.exists():
            if not clean_all:
                msg = f"Run not found: {rid}"
                errors.append(msg)
                redact.write_stderr(f"Error: {msg}\n")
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

        lock = contextlib.nullcontext(True) if force else try_acquire_worktree_exclusive_lock(wt_raw, worktrees_root)
        try:
            with lock as acquired:
                current_metas = read_cached_run_metas(runs_dir) if acquired else all_metas
                if rid in current_metas:
                    mdata = current_metas[rid][1]
                sharing_runs = [
                    (other_rid, other_mfile, other_meta)
                    for other_rid, (other_mfile, other_meta) in current_metas.items()
                    if isinstance(other_meta.get("worktree_path"), str)
                    and other_meta["worktree_path"]
                    and str(Path(other_meta["worktree_path"]).resolve()) == wt_resolved_str
                ]
                active_holders = [other_rid for other_rid, _, other_meta in sharing_runs if is_meta_run_active(other_meta)]
                if (active_holders or not acquired) and not force:
                    holder_list = active_holders or [rid]
                    skipped.append(
                        {
                            "run_id": rid,
                            "worktree_path": wt_raw,
                            "reason": "active_run",
                            "active_runs": holder_list,
                        }
                    )
                    if not clean_all:
                        msg = f"Run {holder_list[0]} is still active; cancel it first or pass --force."
                        errors.append(msg)
                        redact.write_stderr(f"Error: {msg}\n")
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

                rm_err = remove_managed_worktree(
                    wt_raw=wt_raw,
                    worktrees_root=worktrees_root,
                    src_root=src_root,
                    wt_branch=wt_branch,
                )
                if rm_err is not None:
                    errors.append(rm_err)
                    redact.write_stderr(f"Error: {rm_err}\n")
                    continue

                processed_wt_paths.add(wt_resolved_str)
                cleaned_worktrees.append(wt_raw)
                cleaned_at = utc_now_iso()
                if sharing_runs:
                    for other_rid, other_mfile, _ in sharing_runs:
                        update_run_meta_atomic(
                            other_mfile.parent, other_mfile,
                            lambda latest: {
                                "worktree_cleaned": True,
                                "worktree_cleaned_at": cleaned_at,
                            } if latest else {},
                        )
                        if other_rid not in cleaned_ids:
                            cleaned_ids.append(other_rid)
                else:
                    cleaned_ids.append(rid)
        except (OSError, ValueError) as exc:
            msg = f"Failed to clean worktree {wt_raw}: {exc}"
            errors.append(msg)
            redact.write_stderr(f"Error: {msg}\n")

    ok = len(errors) == 0
    payload = {
        "ok": ok,
        "cleaned": cleaned_ids,
        "cleaned_worktrees": cleaned_worktrees,
        "skipped": skipped,
        "errors": errors,
    }
    write_diagnostic_json(payload, redact)
    return 0 if ok else 1


def add_execution_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--prompt-file", help="Read prompt text from UTF-8 file (or '-' for stdin).")
    sub.add_argument("--cwd", "-C", help="Working directory for the Codex run.")
    sub.add_argument(
        "--add-dir",
        dest="add_dirs",
        action="append",
        default=[],
        help="Additional writable directory path (requires --write).",
    )
    sub.add_argument("--model", "-m", help="Override Codex model name.")
    sub.add_argument("--reasoning-effort", help="Override model reasoning effort (none, minimal, low, medium, high, xhigh, max, ultra).")
    sub.add_argument("--service-tier", help="Override Codex service tier (1–32 ASCII letters, digits, underscores, or hyphens).")
    sub.add_argument("--image", "-i", dest="images", action="append", default=[], help="Attach image file(s).")
    sub.add_argument("--skip-git-repo-check", action="store_true", help="Allow running outside a Git repository.")
    sub.add_argument(
        "-c",
        "--config",
        dest="config_overrides",
        action="append",
        default=[],
        help="Codex config override key=value (repeatable; sandbox/approval overrides are disallowed).",
    )
    sub.add_argument("--timeout", type=float, default=None, help="Optional total runtime limit in seconds (default: unbounded).")
    sub.add_argument("--idle-timeout", type=float, default=None, help="Optional inactivity limit in seconds (default: disabled).")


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
        "--new-worktree",
        action="store_true",
        help="With --write on reply, create a fresh Git worktree instead of reusing the thread's worktree.",
    )


class DelegateArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error(redact_proxy_credentials(message, known_proxy_values(get_home_dir())))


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
        help="Maximum response bytes returned inline before head/tail truncation (default: $CODEX_DELEGATE_MAX_INLINE_BYTES or 8192).",
    )

    parser = DelegateArgumentParser(
        prog="codex_run.py",
        description="Zero-dependency Delegation Runner CLI for Codex Thread execution.",
        epilog=(
            "Environment & Artifacts:\n"
            "  CODEX_DELEGATE_MAX_SANDBOX       Optional ceiling: 'read-only' (blocks --write/--in-place/--add-dir) or 'workspace-write'.\n"
            "  CODEX_DELEGATE_MAX_INLINE_BYTES  Optional positive-integer default for --max-inline-bytes (default: 8192).\n"
            "  CODEX_HOME                       Codex config/models_cache.json dir (default: ~/.codex). macOS falls back to Codex.app.\n"
            "  Child env / timeouts             Strips CODEX_THREAD_ID & CODEX_SESSION_ID, sets NO_COLOR=1 & CODEX_DELEGATE_DEPTH (blocks recursive calls); timeouts exit 124 (wall|idle).\n"
            "  Artifacts                        Handoff via proxy-masked last_message.md, stderr.log, meta.json; keep events.jsonl & prompt.txt local."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    subparsers.add_parser(
        "status",
        parents=[common],
        help="Inspect launcher chain, live TCP proxy reachability, version, config defaults, offline model_catalog, and max_sandbox_ceiling.",
    )

    runs_parser = subparsers.add_parser(
        "runs",
        parents=[common],
        help="Inspect active or recent Codex runs (live elapsed time, completed commands, and partial-output flags).",
    )
    runs_parser.add_argument("run_id_pos", nargs="?", default=None, help="Optional <run_id> to inspect in detail.")
    runs_parser.add_argument("--run-id", dest="run_id_opt", default=None, help="Specific <run_id> to inspect in detail.")
    runs_parser.add_argument("--last", action="store_true", help="Inspect the most recent run.")
    runs_parser.add_argument("--active", action="store_true", help="List only actively running Codex runs.")
    runs_parser.add_argument("--limit", type=int, default=10, help="Maximum number of recent runs to list (default: 10).")
    runs_parser.add_argument("--json", action="store_true", help="Emit JSON output.")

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
        help="Explicitly confirm starting a brand-new Codex Thread (disables Codex persistent memories by default).",
    )
    start_parser.add_argument(
        "--with-memories",
        action="store_true",
        help="Keep Codex persistent memories enabled even when --fresh is set.",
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
    review_parser.add_argument("--title", help="Optional title for a --commit review.")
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
        "--files",
        "--file",
        dest="files",
        action="append",
        default=[],
        help="Target file path(s) to focus review on (repeatable; detects Git untracked files).",
    )
    adv_parser.add_argument(
        "--fresh",
        action="store_true",
        default=True,
        help="Run in a brand-new fresh Codex Thread with persistent memories disabled by default (ADR-0002).",
    )
    adv_parser.add_argument(
        "--with-memories",
        action="store_true",
        help="Keep Codex persistent memories enabled during adversarial-review.",
    )
    adv_parser.add_argument(
        "--lang",
        default=None,
        help="Explicit review output language ('auto', 'en', or 'zh'; auto-detects Chinese from --spec/focus).",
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
    cancel_parser.add_argument("run_ids", nargs="*", help="One or more active <run_id> values to cancel.")

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        parents=[common],
        help="Remove temporary delegated Git worktrees safely without harming the primary checkout.",
    )
    cleanup_parser.add_argument("--run-id", dest="run_id_opt", help="Specific run_id worktree to clean up.")
    cleanup_parser.add_argument("--all", action="store_true", help="Clean up all inactive delegated worktrees.")
    cleanup_parser.add_argument("--force", action="store_true", help="Force removal even if run is marked active.")
    cleanup_parser.add_argument("run_ids", nargs="*", help="One or more <run_id> values to clean up.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        if args.subcommand == "status":
            return handle_status(args)
        if args.subcommand == "runs":
            return handle_runs(args)
        if args.subcommand == "cancel":
            return handle_cancel(args)
        if args.subcommand == "cleanup":
            return handle_cleanup(args)
        if args.subcommand in ("start", "reply", "fork", "review", "adversarial-review"):
            return execute_codex_run(args)
        parser.error(f"Unknown subcommand: {args.subcommand}")
        return 2
    except (Exception, KeyboardInterrupt) as exc:
        sys.stderr.write(redact_proxy_credentials(traceback.format_exc(), known_proxy_values(get_home_dir())))
        return 130 if isinstance(exc, KeyboardInterrupt) else 1


if __name__ == "__main__":
    sys.exit(main())
