from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

DOCUMENTED_MANIFEST_FIELDS = {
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


def test_plugin_manifest_conforms_to_public_antigravity_schema() -> None:
    manifest_path = REPO_ROOT / "plugin.json"
    assert manifest_path.is_file(), "plugin.json must exist at repository root"

    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    unknown_fields = set(data.keys()) - DOCUMENTED_MANIFEST_FIELDS
    assert not unknown_fields, f"Undocumented top-level fields in plugin.json: {unknown_fields}"

    required_present = {
        "name",
        "displayName",
        "version",
        "description",
        "logo",
        "author",
        "homepage",
        "repository",
        "suggestedPrompts",
    }
    missing = required_present - set(data.keys())
    assert not missing, f"Missing expected manifest fields: {missing}"

    assert data["name"] == "antigravity-codex-plugin"
    assert isinstance(data["displayName"], str) and data["displayName"].strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", data["version"])
    assert isinstance(data["description"], str) and data["description"].strip()
    assert data["logo"] == "assets/logo.svg"
    assert not data["logo"].startswith(("http://", "https://", "/"))
    assert (REPO_ROOT / data["logo"]).is_file(), "Manifest logo path must resolve to an existing file"
    assert data["author"] == "Shuieng Yuan"
    assert isinstance(data["homepage"], str) and data["homepage"].startswith("https://")
    assert isinstance(data["repository"], str) and data["repository"].startswith("https://")

    prompts = data["suggestedPrompts"]
    assert isinstance(prompts, list) and len(prompts) == 3
    assert all(isinstance(p, str) and p.strip() for p in prompts)


def test_license_is_mit_with_copyright_notice() -> None:
    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file(), "LICENSE must exist at repository root"

    text = license_path.read_text(encoding="utf-8")
    assert "MIT License" in text
    assert "Copyright (c) 2026 Shuieng" in text
    assert "Permission is hereby granted, free of charge" in text


def test_logo_svg_is_valid_square_with_transparent_margin() -> None:
    logo_path = REPO_ROOT / "assets" / "logo.svg"
    assert logo_path.is_file(), "assets/logo.svg must exist"

    svg_text = logo_path.read_text(encoding="utf-8")
    root = ET.fromstring(svg_text)
    assert root.tag.endswith("svg"), f"Expected <svg> root element, got {root.tag}"

    viewbox = root.attrib.get("viewBox", "")
    parts = [float(x) for x in viewbox.replace(",", " ").split()]
    assert len(parts) == 4, f"Expected 4-part viewBox, got {viewbox!r}"
    min_x, min_y, width, height = parts
    assert min_x == 0 and min_y == 0
    assert width == height and width >= 128

    # Ensure no full-bleed background rect covers the outer ~10% margin.
    for elem in root.iter():
        if elem.tag.endswith("rect"):
            rx = float(elem.attrib.get("x", "0"))
            ry = float(elem.attrib.get("y", "0"))
            rw = float(elem.attrib.get("width", "0").rstrip("%") or 0)
            rh = float(elem.attrib.get("height", "0").rstrip("%") or 0)
            fill = elem.attrib.get("fill", "").strip().lower()
            if fill and fill != "none":
                margin = width * 0.08
                assert rx >= margin and ry >= margin, (
                    f"Opaque rect at ({rx}, {ry}) violates ~10% transparent outer margin"
                )
                assert rx + rw <= width - margin and ry + rh <= height - margin, (
                    f"Opaque rect ({rx + rw}, {ry + rh}) violates ~10% transparent outer margin"
                )


CANONICAL_GLOSSARY_TERMS = [
    "Conversation",
    "Codex Thread",
    "Neutral Brief",
    "Backstage Cross-Check",
    "Roundtable Ledger",
    "Resolution Brief",
]


def test_glossary_defines_six_canonical_terms_without_implementation_leaks() -> None:
    glossary_path = REPO_ROOT / "GLOSSARY.md"
    assert glossary_path.is_file(), "GLOSSARY.md must exist at repository root"

    text = glossary_path.read_text(encoding="utf-8")
    assert "## Language" in text

    found_terms = re.findall(r"^\*\*(.+?)\*\*:\s*$", text, flags=re.MULTILINE)
    assert found_terms == CANONICAL_GLOSSARY_TERMS, (
        f"Expected exact 6 canonical terms {CANONICAL_GLOSSARY_TERMS}, got {found_terms}"
    )

    avoid_lines = re.findall(r"^_Avoid_:\s*(.+)$", text, flags=re.MULTILINE)
    assert len(avoid_lines) == 6, f"Each canonical term must have an _Avoid_ line, got {len(avoid_lines)}"
    assert all(line.strip() for line in avoid_lines)

    # No code/file-path/CLI implementation details in GLOSSARY.md
    assert "`" not in text, "GLOSSARY.md must not contain inline code or code blocks"
    leak_patterns = [
        r"\.(?:py|sh|json|jsonl|toml|yaml|yml|md)\b",
        r"(?:^|\s)--[a-zA-Z0-9-]+",
        r"(?:~|/home/|/tmp/|\.cache/)",
    ]
    for pattern in leak_patterns:
        match = re.search(pattern, text)
        assert match is None, f"Implementation leak matched {pattern!r} in GLOSSARY.md: {match.group(0)!r}"


def test_adrs_record_cli_companion_and_roundtable_invariants() -> None:
    adr_dir = REPO_ROOT / "docs" / "adr"
    adr_0001 = adr_dir / "0001-cli-companion-over-sync-mcp.md"
    adr_0002 = adr_dir / "0002-evidence-gated-roundtable-and-fresh-review.md"
    adr_0003 = adr_dir / "0003-pair-complementary-models-with-foreground-human-mediation.md"

    assert adr_0001.is_file(), "ADR 0001 must exist"
    assert adr_0002.is_file(), "ADR 0002 must exist"
    assert adr_0003.is_file(), "ADR 0003 must exist"

    text_1 = adr_0001.read_text(encoding="utf-8").strip()
    assert text_1.startswith("# ")
    assert "MCP" in text_1 and "CLI" in text_1
    assert "Conversation" in text_1 or "Codex Thread" in text_1
    non_empty_1 = [ln for ln in text_1.splitlines() if ln.strip()]
    assert 2 <= len(non_empty_1) <= 20, "ADR 0001 must stay concise"

    text_2 = adr_0002.read_text(encoding="utf-8").strip()
    assert text_2.startswith("# ")
    assert "Backstage Cross-Check" in text_2
    assert "Resolution Brief" in text_2
    assert "--fresh" in text_2
    non_empty_2 = [ln for ln in text_2.splitlines() if ln.strip()]
    assert 2 <= len(non_empty_2) <= 20, "ADR 0002 must stay concise"

    text_3 = adr_0003.read_text(encoding="utf-8").strip()
    assert text_3.startswith("# ")
    assert "Conversation" in text_3 and "Codex Thread" in text_3
    assert "plain-language" in text_3.lower()
    non_empty_3 = [ln for ln in text_3.splitlines() if ln.strip()]
    assert 2 <= len(non_empty_3) <= 20, "ADR 0003 must stay concise"


def test_always_on_routing_rule_has_no_frontmatter_and_fits_three_line_budget() -> None:
    rules_path = REPO_ROOT / "rules" / "AGENTS.md"
    assert rules_path.is_file(), "rules/AGENTS.md must exist"

    raw = rules_path.read_text(encoding="utf-8")
    assert not raw.lstrip().startswith("---"), "rules/AGENTS.md must not have YAML frontmatter"

    non_empty_lines = [line for line in raw.splitlines() if line.strip()]
    assert 1 <= len(non_empty_lines) <= 3, (
        f"rules/AGENTS.md must be strictly <= 3 non-empty lines, got {len(non_empty_lines)}"
    )

    assert "codex-delegate" in raw
    assert "codex-roundtable" in raw
    assert "MCP" in raw
    assert "second-opinion" in raw.lower() or "stubborn" in raw.lower(), (
        "rules/AGENTS.md must route proactive lightweight second-opinion checks rather than waiting only for explicit 'Codex' mentions"
    )


def test_github_showcase_assets_community_docs_and_ci_matrix_stay_aligned() -> None:
    import struct

    manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    version_tag = f"v{version}"

    assets_dir = REPO_ROOT / ".github" / "assets"
    expected_svgs = (
        "hero-light.svg",
        "hero-dark.svg",
        "workflow-light.svg",
        "workflow-dark.svg",
        "architecture-light.svg",
        "architecture-dark.svg",
        "social-preview.svg",
    )
    for svg_name in expected_svgs:
        svg_path = assets_dir / svg_name
        assert svg_path.is_file(), f"Missing showcase asset: {svg_name}"
        raw = svg_path.read_text(encoding="utf-8")
        root = ET.fromstring(raw)
        assert root.tag.endswith("svg")
        assert "03:00 KILLED" not in raw, f"Stale v0.1 timeout copy left in {svg_name}"
        assert "pytest: 45 passed" not in raw, f"Stale test count left in {svg_name}"

    for versioned_svg in ("hero-light.svg", "hero-dark.svg", "social-preview.svg"):
        raw = (assets_dir / versioned_svg).read_text(encoding="utf-8")
        assert version_tag in raw, f"{versioned_svg} must match plugin.json version {version_tag}"
        assert "plain" in raw.lower() and "complementary" in raw.lower()

    social_png = assets_dir / "social-preview.png"
    assert social_png.is_file(), "social-preview.png must exist"
    png_bytes = social_png.read_bytes()
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png_bytes[16:24])
    assert (width, height) == (1280, 640)

    community_docs = (
        REPO_ROOT / "CHANGELOG.md",
        REPO_ROOT / "CONTRIBUTING.md",
        REPO_ROOT / "SECURITY.md",
        REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md",
        REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml",
        REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml",
        REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "feature_request.yml",
    )
    for doc in community_docs:
        assert doc.is_file(), f"Missing community file: {doc.relative_to(REPO_ROOT)}"
        text = doc.read_text(encoding="utf-8")
        assert str(Path.home()) not in text
        assert "/home/" not in text
        assert "/Users/" not in text

    changelog_text = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog_text, f"CHANGELOG.md must document version {version}"

    ci_text = (REPO_ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    for py_ver in ('"3.9"', '"3.11"', '"3.12"', '"3.13"'):
        assert py_ver in ci_text, f"CI workflow must test Python {py_ver}"

    for readme_name in ("README.md", "README.zh-CN.md"):
        readme_text = (REPO_ROOT / readme_name).read_text(encoding="utf-8")
        for link in ("CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md", "last_message.md"):
            assert link in readme_text, f"{readme_name} must reference {link}"





