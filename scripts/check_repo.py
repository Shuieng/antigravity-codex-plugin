#!/usr/bin/env python3
"""Executable repository linter and architectural-contract verifier.

Replaces unstructured prose invariants with deterministic Python 3.9+ stdlib checks:
- Python 3.9 syntax & stdlib-only imports for runtime and repo scripts
- Executable permissions, shebangs, and `bash -n` shell syntax
- Safety & sandbox CLI parser invariants (no inline --prompt, no bypass flags)
- Canonical domain terminology (rejects all 18 banned synonyms repo-wide)
- No hardcoded personal home-directory paths across tracked text files
- Skill/rule structural contracts, relative markdown link integrity, and CLI/README parity
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

# Python 3.9 standard library module allowlist for runtime/repo scripts.
# Excludes modules added in Python 3.10+ by default so CI stays green on Python 3.9.
PY39_STDLIB_MODULES: frozenset[str] = frozenset(
    {
        "__future__",
        "abc",
        "argparse",
        "ast",
        "base64",
        "binascii",
        "bisect",
        "codecs",
        "collections",
        "contextlib",
        "copy",
        "csv",
        "dataclasses",
        "datetime",
        "difflib",
        "enum",
        "errno",
        "fcntl",
        "fnmatch",
        "functools",
        "glob",
        "gzip",
        "hashlib",
        "heapq",
        "hmac",
        "html",
        "http",
        "importlib",
        "inspect",
        "io",
        "ipaddress",
        "itertools",
        "json",
        "locale",
        "logging",
        "math",
        "mimetypes",
        "operator",
        "os",
        "pathlib",
        "platform",
        "posixpath",
        "pprint",
        "queue",
        "random",
        "re",
        "secrets",
        "select",
        "shlex",
        "shutil",
        "signal",
        "socket",
        "sqlite3",
        "ssl",
        "stat",
        "string",
        "struct",
        "subprocess",
        "sys",
        "tarfile",
        "tempfile",
        "textwrap",
        "threading",
        "time",
        "traceback",
        "types",
        "typing",
        "unicodedata",
        "urllib",
        "uuid",
        "warnings",
        "weakref",
        "xml",
        "zipfile",
        "zlib",
    }
)

# Optional Python 3.11+ stdlib modules allowed only inside try/except ImportError guards.
OPTIONAL_PY311_STDLIB_MODULES: frozenset[str] = frozenset({"tomllib"})

# All 18 non-canonical synonyms mapped to their canonical domain term.
BANNED_DOMAIN_SYNONYMS: Dict[str, str] = {
    "chat window": "Conversation",
    "host session": "Conversation",
    "antigravity thread": "Conversation",
    "codex session": "Codex Thread",
    "sub-conversation": "Codex Thread",
    "mcp session": "Codex Thread",
    "seed prompt": "Neutral Brief",
    "framed question": "Neutral Brief",
    "moderator prompt": "Neutral Brief",
    "debate loop": "Backstage Cross-Check",
    "consensus round": "Backstage Cross-Check",
    "multi-agent chat": "Backstage Cross-Check",
    "peer cross-check": "Backstage Cross-Check",
    "peer verification": "Backstage Cross-Check",
    "scratchpad": "Roundtable Ledger",
    "discussion log": "Roundtable Ledger",
    "state dump": "Roundtable Ledger",
    "handoff note": "Resolution Brief",
    "meeting summary": "Resolution Brief",
    "closing report": "Resolution Brief",
}

DOCUMENTED_MANIFEST_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "description",
        "logo",
        "suggestedPrompts",
        "displayName",
        "version",
        "author",
        "homepage",
        "repository",
        "disabled",
    }
)

TEXT_SUFFIXES: frozenset[str] = frozenset({".md", ".py", ".sh", ".json", ".yml", ".yaml", ".svg"})
SKIP_DIRS: frozenset[str] = frozenset({".git", ".pytest_cache", "__pycache__", "node_modules", ".venv", "venv"})
PERSONAL_PATH_RE = re.compile(r"(?:/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/)")
INLINE_PROMPT_RE = re.compile(r"--prompt(?!-file)\b")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


class Violation(NamedTuple):
    rule: str
    path: str
    line: int
    message: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line > 0 else self.path
        return f"{loc}: [{self.rule}] {self.message}"


def _iter_repo_files(repo_root: Path) -> List[Path]:
    files: List[Path] = []
    for root, dirs, filenames in os.walk(repo_root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(filenames):
            files.append(Path(root) / name)
    return files


def _rel(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)


def _line_of_offset(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _catches_import_error(try_node: ast.Try) -> bool:
    for handler in try_node.handlers:
        if handler.type is None:
            return True
        if isinstance(handler.type, ast.Name) and handler.type.id in {"ImportError", "ModuleNotFoundError"}:
            return True
        if isinstance(handler.type, ast.Tuple) and any(
            isinstance(elt, ast.Name) and elt.id in {"ImportError", "ModuleNotFoundError"}
            for elt in handler.type.elts
        ):
            return True
    return False


def _iter_try_body_imports(stmts: Iterable[ast.stmt]) -> Iterable[ast.AST]:
    for stmt in stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            yield stmt
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        else:
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, ast.stmt):
                    yield from _iter_try_body_imports([child])


def _collect_guarded_import_node_ids(tree: ast.AST) -> Set[int]:
    guarded: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and _catches_import_error(node):
            for imp in _iter_try_body_imports(node.body):
                guarded.add(id(imp))
    return guarded


def check_python_scripts(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []
    script_paths = sorted(
        list((repo_root / "skills").glob("*/scripts/*.py"))
        + list((repo_root / "scripts").glob("*.py"))
    )
    for path in script_paths:
        rel = _rel(path, repo_root)
        raw = path.read_text(encoding="utf-8")
        lines = raw.splitlines()
        if not lines or lines[0] != "#!/usr/bin/env python3":
            violations.append(Violation("script-shebang", rel, 1, "Must start with '#!/usr/bin/env python3'."))
        if not os.access(path, os.X_OK):
            violations.append(Violation("script-executable", rel, 0, "Python CLI script must be executable (+x)."))

        try:
            tree = ast.parse(raw, filename=str(path), feature_version=(3, 9))
        except SyntaxError as exc:
            violations.append(
                Violation(
                    "py39-syntax",
                    rel,
                    exc.lineno or 0,
                    f"Not valid Python 3.9 syntax: {exc.msg}",
                )
            )
            continue

        guarded_import_ids = _collect_guarded_import_node_ids(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                is_guarded = id(node) in guarded_import_ids
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod not in PY39_STDLIB_MODULES and not (
                        is_guarded and root_mod in OPTIONAL_PY311_STDLIB_MODULES
                    ):
                        violations.append(
                            Violation(
                                "py39-stdlib-only",
                                rel,
                                node.lineno,
                                f"Disallowed non-Python-3.9-stdlib import {alias.name!r}.",
                            )
                        )
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                is_guarded = id(node) in guarded_import_ids
                root_mod = node.module.split(".")[0]
                if root_mod not in PY39_STDLIB_MODULES and not (
                    is_guarded and root_mod in OPTIONAL_PY311_STDLIB_MODULES
                ):
                    violations.append(
                        Violation(
                            "py39-stdlib-only",
                            rel,
                            node.lineno,
                            f"Disallowed non-Python-3.9-stdlib import from {node.module!r}.",
                        )
                    )
    return violations


def check_shell_scripts(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []
    for path in sorted((repo_root / "scripts").glob("*.sh")):
        rel = _rel(path, repo_root)
        raw = path.read_text(encoding="utf-8")
        lines = raw.splitlines()
        if not lines or lines[0] != "#!/usr/bin/env bash":
            violations.append(Violation("shell-shebang", rel, 1, "Must start with '#!/usr/bin/env bash'."))
        if not os.access(path, os.X_OK):
            violations.append(Violation("shell-executable", rel, 0, "Shell script must be executable (+x)."))
        res = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            violations.append(Violation("shell-syntax", rel, 0, f"bash -n failed: {res.stderr.strip()}"))
    return violations


def _extract_subcommands(parser) -> Tuple[Set[str], Dict[str, Set[str]], List[Tuple[str, str]]]:
    subcommands: Set[str] = set()
    options_by_sub: Dict[str, Set[str]] = {}
    missing_help: List[Tuple[str, str]] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, subparser in action.choices.items():
                subcommands.add(name)
                opts: Set[str] = set()
                for sub_act in subparser._actions:
                    opts.update(sub_act.option_strings)
                    if isinstance(sub_act, argparse._HelpAction):
                        continue
                    if not sub_act.help or sub_act.help == argparse.SUPPRESS:
                        label = "/".join(sub_act.option_strings) or sub_act.dest
                        missing_help.append((name, label))
                options_by_sub[name] = opts
    return subcommands, options_by_sub, missing_help


def check_cli_safety_and_parity(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []
    codex_run_path = repo_root / "skills" / "codex-delegate" / "scripts" / "codex_run.py"
    rt_ctl_path = repo_root / "skills" / "codex-roundtable" / "scripts" / "roundtable_ctl.py"

    codex_subs: Set[str] = set()
    rt_subs: Set[str] = set()

    if codex_run_path.is_file():
        rel = _rel(codex_run_path, repo_root)
        src = codex_run_path.read_text(encoding="utf-8")
        if "--dangerously-bypass-approvals-and-sandbox" in src:
            violations.append(
                Violation("safety-guardrail", rel, 0, "Must never reference --dangerously-bypass-approvals-and-sandbox.")
            )
        if "start_new_session=True" not in src:
            violations.append(
                Violation("safety-guardrail", rel, 0, "Must isolate child process groups with start_new_session=True.")
            )
        try:
            mod = _load_module(codex_run_path, "_check_repo_codex_run")
            parser = mod.build_parser()
            codex_subs, opts_by_sub, missing_help = _extract_subcommands(parser)
            for sub_name, opts in opts_by_sub.items():
                for forbidden in ("--prompt", "--dangerously-bypass-approvals-and-sandbox", "--worktree"):
                    if forbidden in opts:
                        violations.append(
                            Violation(
                                "safety-cli-flag",
                                rel,
                                0,
                                f"Subcommand {sub_name!r} exposes forbidden option {forbidden!r}.",
                            )
                        )
            for sub_name, label in missing_help:
                violations.append(
                    Violation(
                        "cli-help-required",
                        rel,
                        0,
                        f"Subcommand {sub_name!r} argument {label!r} is missing a help= description.",
                    )
                )
        except Exception as exc:
            violations.append(Violation("cli-import", rel, 0, f"Failed to inspect codex_run parser: {exc}"))

    if rt_ctl_path.is_file():
        rel = _rel(rt_ctl_path, repo_root)
        try:
            mod = _load_module(rt_ctl_path, "_check_repo_roundtable_ctl")
            parser = mod.build_parser()
            rt_subs, _, rt_missing_help = _extract_subcommands(parser)
            for sub_name, label in rt_missing_help:
                violations.append(
                    Violation(
                        "cli-help-required",
                        rel,
                        0,
                        f"Subcommand {sub_name!r} argument {label!r} is missing a help= description.",
                    )
                )
        except Exception as exc:
            violations.append(Violation("cli-import", rel, 0, f"Failed to inspect roundtable_ctl parser: {exc}"))

    # Check README parity with live CLI subcommands and forbidden flag typos.
    for readme_name in ("README.md", "README.zh-CN.md"):
        readme_path = repo_root / readme_name
        if not readme_path.is_file():
            continue
        txt = readme_path.read_text(encoding="utf-8")
        for sub in sorted(codex_subs):
            if f"`{sub}`" not in txt:
                violations.append(
                    Violation("cli-readme-parity", readme_name, 0, f"Missing codex_run subcommand `{sub}` in {readme_name}.")
                )
        for sub in sorted(rt_subs):
            if f"`{sub}`" not in txt:
                violations.append(
                    Violation("cli-readme-parity", readme_name, 0, f"Missing roundtable_ctl subcommand `{sub}` in {readme_name}.")
                )
        m_prompt = INLINE_PROMPT_RE.search(txt)
        if m_prompt:
            violations.append(
                Violation("forbidden-flag-doc", readme_name, _line_of_offset(txt, m_prompt.start()), "References removed inline --prompt flag.")
            )
        if "--worktree" in txt:
            idx = txt.index("--worktree")
            violations.append(
                Violation("forbidden-flag-doc", readme_name, _line_of_offset(txt, idx), "References --worktree instead of --write.")
            )

    return violations


def check_banned_domain_synonyms(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []
    patterns = [
        (term, canonical, re.compile(r"\b" + re.escape(term) + r"\b", flags=re.IGNORECASE))
        for term, canonical in BANNED_DOMAIN_SYNONYMS.items()
    ]
    for path in _iter_repo_files(repo_root):
        if path.suffix not in TEXT_SUFFIXES:
            continue
        rel = _rel(path, repo_root)
        if rel == "GLOSSARY.md" or rel == "scripts/check_repo.py" or rel.startswith("tests/"):
            continue
        txt = path.read_text(encoding="utf-8", errors="replace")
        for term, canonical, pat in patterns:
            for match in pat.finditer(txt):
                violations.append(
                    Violation(
                        "domain-terminology",
                        rel,
                        _line_of_offset(txt, match.start()),
                        f"Non-canonical synonym {match.group(0)!r}; use {canonical!r}.",
                    )
                )
    return violations


def check_no_personal_paths(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []
    home_str = str(Path.home())
    for path in _iter_repo_files(repo_root):
        if path.suffix not in TEXT_SUFFIXES:
            continue
        rel = _rel(path, repo_root)
        if rel == "scripts/check_repo.py" or rel.startswith("tests/"):
            continue
        txt = path.read_text(encoding="utf-8", errors="replace")
        if home_str and len(home_str) > 1 and home_str in txt:
            idx = txt.index(home_str)
            violations.append(
                Violation("personal-path", rel, _line_of_offset(txt, idx), "Contains hardcoded current user home path.")
            )
        for match in PERSONAL_PATH_RE.finditer(txt):
            violations.append(
                Violation(
                    "personal-path",
                    rel,
                    _line_of_offset(txt, match.start()),
                    f"Contains hardcoded personal path {match.group(0)!r}.",
                )
            )
    return violations


def check_rules_skills_and_links(repo_root: Path) -> List[Violation]:
    violations: List[Violation] = []

    root_agents = repo_root / "AGENTS.md"
    if root_agents.is_file():
        rel = "AGENTS.md"
        raw = root_agents.read_text(encoding="utf-8")
        if raw.lstrip().startswith("---"):
            violations.append(Violation("root-agents-format", rel, 1, "Root AGENTS.md must not have YAML frontmatter."))
        non_empty = [ln for ln in raw.splitlines() if ln.strip()]
        if not (1 <= len(non_empty) <= 5):
            violations.append(
                Violation("root-agents-budget", rel, 0, f"Root AGENTS.md must stay <= 5 non-empty lines (got {len(non_empty)}).")
            )

    rules_path = repo_root / "rules" / "AGENTS.md"
    if rules_path.is_file():
        rel = _rel(rules_path, repo_root)
        raw = rules_path.read_text(encoding="utf-8")
        if raw.lstrip().startswith("---"):
            violations.append(Violation("rule-format", rel, 1, "rules/AGENTS.md must not have YAML frontmatter."))
        non_empty = [ln for ln in raw.splitlines() if ln.strip()]
        if not (1 <= len(non_empty) <= 3):
            violations.append(
                Violation("rule-budget", rel, 0, f"rules/AGENTS.md must be 1-3 non-empty lines (got {len(non_empty)}).")
            )
        for token in ("codex-delegate", "codex-roundtable"):
            if token not in raw:
                violations.append(Violation("rule-routing", rel, 0, f"rules/AGENTS.md must reference {token!r}."))

    skills_dir = repo_root / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            rel = _rel(skill_md, repo_root)
            expected_name = skill_md.parent.name
            raw = skill_md.read_text(encoding="utf-8")
            fm_match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, flags=re.DOTALL)
            if fm_match is None:
                violations.append(Violation("skill-frontmatter", rel, 1, "SKILL.md must start with YAML frontmatter."))
                continue
            frontmatter, body = fm_match.group(1), fm_match.group(2)
            if not re.search(rf"^name:\s*{re.escape(expected_name)}\s*$", frontmatter, flags=re.MULTILINE):
                violations.append(
                    Violation("skill-frontmatter", rel, 1, f"Frontmatter name must match directory {expected_name!r}.")
                )
            if "description:" not in frontmatter:
                violations.append(Violation("skill-frontmatter", rel, 1, "Frontmatter must include description."))
            if "disable-model-invocation: true" in frontmatter:
                violations.append(Violation("skill-frontmatter", rel, 1, "Must not set disable-model-invocation: true."))
            if len(frontmatter) > 520:
                violations.append(
                    Violation("skill-frontmatter", rel, 1, f"Frontmatter exceeds 520 chars ({len(frontmatter)}).")
                )
            m_prompt = INLINE_PROMPT_RE.search(raw)
            if m_prompt:
                violations.append(
                    Violation("forbidden-flag-doc", rel, _line_of_offset(raw, m_prompt.start()), "References removed inline --prompt flag.")
                )
            if "--dangerously-bypass-approvals-and-sandbox" in raw:
                idx = raw.index("--dangerously-bypass-approvals-and-sandbox")
                violations.append(
                    Violation("forbidden-flag-doc", rel, _line_of_offset(raw, idx), "Must not reference bypass flag.")
                )
            if "--worktree" in raw:
                idx = raw.index("--worktree")
                violations.append(
                    Violation("forbidden-flag-doc", rel, _line_of_offset(raw, idx), "References --worktree instead of --write.")
                )
            # Validate all relative markdown links inside SKILL.md
            for m_link in MD_LINK_RE.finditer(body):
                target = m_link.group(1).strip()
                if not target or target.startswith(("http://", "https://", "#", "conversation://", "customization://")):
                    continue
                clean_target = target.split("#", 1)[0]
                if not clean_target:
                    continue
                resolved = (skill_md.parent / clean_target).resolve()
                if not resolved.exists():
                    violations.append(
                        Violation(
                            "broken-link",
                            rel,
                            _line_of_offset(raw, fm_match.start(2) + m_link.start()),
                            f"Broken relative link target {target!r}.",
                        )
                    )

    # Check plugin.json schema & version parity with CHANGELOG.md
    manifest_path = repo_root / "plugin.json"
    if manifest_path.is_file():
        rel = "plugin.json"
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            violations.append(Violation("manifest-json", rel, 0, f"Invalid JSON: {exc}"))
        else:
            unknown = set(data.keys()) - DOCUMENTED_MANIFEST_FIELDS
            if unknown:
                violations.append(Violation("manifest-schema", rel, 0, f"Undocumented fields: {sorted(unknown)}"))
            logo = data.get("logo", "")
            if isinstance(logo, str) and logo and not (repo_root / logo).is_file():
                violations.append(Violation("manifest-logo", rel, 0, f"Logo file missing: {logo!r}"))
            version = data.get("version")
            changelog = repo_root / "CHANGELOG.md"
            if isinstance(version, str) and changelog.is_file():
                if f"## [{version}]" not in changelog.read_text(encoding="utf-8"):
                    violations.append(
                        Violation("version-parity", "CHANGELOG.md", 0, f"Missing '## [{version}]' entry matching plugin.json.")
                    )

    return violations


def run_all_checks(repo_root: Path) -> List[Violation]:
    root = repo_root.resolve()
    violations: List[Violation] = []
    violations.extend(check_python_scripts(root))
    violations.extend(check_shell_scripts(root))
    violations.extend(check_cli_safety_and_parity(root))
    violations.extend(check_banned_domain_synonyms(root))
    violations.extend(check_no_personal_paths(root))
    violations.extend(check_rules_skills_and_links(root))
    return violations


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run executable repository lints and contract checks.")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]), help="Repository root path.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    violations = run_all_checks(repo_root)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": not violations,
                    "violation_count": len(violations),
                    "violations": [v._asdict() for v in violations],
                },
                indent=2,
            )
        )
    else:
        if not violations:
            print("check_repo: OK (0 violations)")
        else:
            for v in violations:
                print(v.format(), file=sys.stderr)
            print(f"check_repo: FAILED ({len(violations)} violation(s))", file=sys.stderr)
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
