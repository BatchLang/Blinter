#!/usr/bin/env python3
"""Regenerate rule catalog sections in the requirements documents."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.spec._paths import (  # noqa: E402  # pylint: disable=wrong-import-position
    REPO_ROOT,
    REQUIREMENTS_MD,
    RULES_YAML,
)

_README_MD = REPO_ROOT / "README.md"
_DOCS7_REQUIREMENTS = REPO_ROOT / "docs7" / "batch-file-linter-requirements.mdx"

_START = "<!-- GENERATED:rule-catalog:start -->"
_END = "<!-- GENERATED:rule-catalog:end -->"
_MDX_START = "{/* GENERATED:rule-catalog:start */}"
_MDX_END = "{/* GENERATED:rule-catalog:end */}"


def _prefix_heading(prefix: str) -> str:
    mapping = {
        "E": "### Error Level Rules (E001-E999)",
        "W": "### Warning Level Rules (W001-W999)",
        "S": "### Style Level Rules (S001-S999)",
        "SEC": "### Security Level Rules (SEC001+)",
        "P": "### Performance Level Rules (P001-P999)",
    }
    return mapping[prefix]


def _rule_prefix(code: str) -> str:
    return "SEC" if code.startswith("SEC") else code[0]


def _rule_sort_key(rule: dict[str, object]) -> tuple[int, str]:
    code = str(rule["code"])
    prefix = _rule_prefix(code)
    order = {"E": 0, "W": 1, "S": 2, "SEC": 3, "P": 4}
    return (order.get(prefix, 99), code)


def _build_catalog(
    rules: list[dict[str, object]],
    start: str = _START,
    end: str = _END,
) -> str:
    sections: list[str] = [start, ""]
    current_prefix: str | None = None
    for rule in sorted(rules, key=_rule_sort_key):
        code = str(rule["code"])
        prefix = _rule_prefix(code)
        if prefix != current_prefix:
            sections.append(_prefix_heading(prefix))
            sections.append("**Auto-generated from spec/data/rules.yaml**")
            sections.append("")
            current_prefix = prefix
        name = str(rule["name"])
        severity = str(rule["severity"])
        note = ""
        if code == "E006" and severity == "WARNING":
            note = " (Warning severity despite E-prefix)"
        elif code == "SEC006" and severity == "STYLE":
            note = " (Style severity despite SEC-prefix)"
        sections.append(f"- **{code}**: {name}{note}")
    sections.append("")
    sections.append(end)
    return "\n".join(sections)


def _splice_catalog(
    original: str, start: str, end: str, catalog: str, path: Path
) -> str:
    """Replace one generated catalog. Missing markers are a hard error."""
    if start not in original or end not in original:
        print(f"{path} is missing rule-catalog markers", file=sys.stderr)
        raise SystemExit(1)
    return re.sub(
        rf"{re.escape(start)}.*?{re.escape(end)}",
        catalog,
        original,
        count=1,
        flags=re.DOTALL,
    )


def _apply_rule_count_prose(text: str, rule_count: int) -> str:
    updated = re.sub(
        r"\(currently \*\*\d+\*\* rules; see `RULE_COUNT`[^)]*\)",
        f"(currently **{rule_count}** rules; see `RULE_COUNT` in that module)",
        text,
        count=1,
    )
    updated = re.sub(
        r"\(see `RULE_COUNT` in that module for the current count\)",
        f"(currently **{rule_count}** rules; see `RULE_COUNT` in that module)",
        updated,
        count=1,
    )
    updated = re.sub(
        r"\*\*\d+\*\* rules across 5 severity levels \(see `blinter\.rules\.registry\.RULE_COUNT`",
        (
            f"**{rule_count}** rules across 5 severity levels "
            "(see `blinter.rules.registry.RULE_COUNT`"
        ),
        updated,
        count=1,
    )
    return updated


def _rules() -> list[dict[str, object]]:
    data = yaml.safe_load(RULES_YAML.read_text(encoding="utf-8"))
    rules = data["rules"]
    if not isinstance(rules, list):
        print(f"{RULES_YAML} has no rules list", file=sys.stderr)
        raise SystemExit(1)
    typed: list[dict[str, object]] = []
    for rule in rules:
        if not isinstance(rule, dict):
            print(f"{RULES_YAML} has a non-object rule", file=sys.stderr)
            raise SystemExit(1)
        typed.append(rule)
    return typed


def generate_docs_text() -> str:
    """Return requirements doc text with a regenerated rule catalog."""
    rules = _rules()
    catalog = _build_catalog(rules)
    original = REQUIREMENTS_MD.read_text(encoding="utf-8")
    updated = _splice_catalog(original, _START, _END, catalog, REQUIREMENTS_MD)
    return _apply_rule_count_prose(updated, len(rules))


def generate_docs7_text() -> str:
    """Return the Docs7 requirements page with a regenerated rule catalog."""
    rules = _rules()
    catalog = _build_catalog(rules, _MDX_START, _MDX_END)
    original = _DOCS7_REQUIREMENTS.read_text(encoding="utf-8")
    updated = _splice_catalog(
        original, _MDX_START, _MDX_END, catalog, _DOCS7_REQUIREMENTS
    )
    return _apply_rule_count_prose(updated, len(rules))


def generate_readme_text() -> str:
    """Update README rule-count prose to match rules.yaml."""
    rule_count = len(_rules())
    original = _README_MD.read_text(encoding="utf-8")
    return _apply_rule_count_prose(original, rule_count)


def main() -> None:
    """Regenerate docs, or check that they are already current."""
    parser = argparse.ArgumentParser(
        description="Generate Requirements.md rule catalog"
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    generated_docs = generate_docs_text()
    generated_docs7 = generate_docs7_text()
    generated_readme = generate_readme_text()
    targets = (
        (REQUIREMENTS_MD, generated_docs, "Requirements.md catalog is up to date"),
        (_DOCS7_REQUIREMENTS, generated_docs7, "Docs7 catalog is up to date"),
        (_README_MD, generated_readme, "README.md rule count is up to date"),
    )
    if args.check:
        for path, generated, ok_message in targets:
            if path.read_text(encoding="utf-8") != generated:
                print(f"{path} is out of date", file=sys.stderr)
                raise SystemExit(1)
            print(ok_message)
        return
    for path, generated, _ok_message in targets:
        path.write_text(generated, encoding="utf-8", newline="\n")
        print(f"Updated {path}")


if __name__ == "__main__":
    main()
