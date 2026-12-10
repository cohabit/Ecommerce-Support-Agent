"""Pre-push GitHub secret hygiene scanner for publishable repository files."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

_SCAN_ROOTS = ("src", "tests", "eval", "scripts", "data", "spec")
_SCAN_TOP_FILES = (
    "AGENTS.md",
    ".env.example",
    "pyproject.toml",
    "Dockerfile",
    "docker-compose.yml",
    ".gitignore",
)
_TEXT_EXTS = {".py", ".json", ".md", ".toml", ".yml", ".yaml", ".example", ""}

_SK_SECRET_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
_BEARER_SECRET_RE = re.compile(r"Bearer\s+[A-Za-z0-9._-]{12,}", re.IGNORECASE)

_ALLOWED_SYNTHETIC_PREFIXES = (
    "sk-" + "test-fake-key",
    "sk-" + "abcdef1234567890",
)


def scan_publishable_secrets(root: Path) -> dict[str, Any]:
    """Scan publishable repo files for accidental API keys, Bearer tokens, or unignored .env."""
    findings: list[dict[str, str]] = []
    files_scanned = 0

    gitignore = root / ".gitignore"
    gi_text = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if ".env" not in gi_text.splitlines():
        findings.append({"file": ".gitignore", "kind": "MISSING_ENV_IGNORE", "sample": ".env not listed"})

    candidates: list[Path] = []
    for name in _SCAN_TOP_FILES:
        p = root / name
        if p.is_file():
            candidates.append(p)
    for folder in _SCAN_ROOTS:
        base = root / folder
        if base.is_dir():
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                if "__pycache__" in p.parts or p.suffix not in _TEXT_EXTS:
                    continue
                candidates.append(p)

    for p in sorted(candidates):
        files_scanned += 1
        rel = p.relative_to(root).as_posix()
        is_synthetic_area = rel.startswith(("tests/", "eval/"))
        text = p.read_text(encoding="utf-8", errors="ignore")

        for match in _SK_SECRET_RE.finditer(text):
            val = match.group(0)
            if is_synthetic_area and val.startswith(_ALLOWED_SYNTHETIC_PREFIXES):
                continue
            findings.append(
                {
                    "file": rel,
                    "kind": "API_KEY_DETECTED",
                    "sample": f"{val[:6]}...{val[-4:]}",
                }
            )

        for match in _BEARER_SECRET_RE.finditer(text):
            val = match.group(0)
            if is_synthetic_area and ("tok_" in val or "fake" in val.lower()):
                continue
            findings.append(
                {
                    "file": rel,
                    "kind": "BEARER_TOKEN_DETECTED",
                    "sample": f"{val[:12]}...",
                }
            )

    return {
        "status": "CLEAN" if not findings else "FAILED",
        "files_scanned": files_scanned,
        "findings": findings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check publishable files for leaked secrets.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    result = scan_publishable_secrets(args.root.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "CLEAN" else 1


if __name__ == "__main__":
    raise SystemExit(main())
