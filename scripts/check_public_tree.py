#!/usr/bin/env python3
"""Check a reviewed, text-only release allowlist. This is not a complete secret scanner."""
import argparse
from pathlib import Path
import re
import sys

ALLOWED = {
    "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "requirements.txt", ".gitignore",
    "docs/tutorial.md", "docs/data-fields.md", "docs/publishing.md",
    "scripts/configure_wechat_export.py", "scripts/capture_verified_keys.py",
    "scripts/decrypt_snapshot.py", "scripts/wechat_to_chatlab.py",
    "scripts/build_call_report.py", "scripts/check_public_tree.py",
    "examples/synthetic.chatlab.json", "tests/test_export.py", "tests/test_snapshot.py",
    ".github/workflows/tests.yml",
    "requirements-voice.txt", "scripts/export_voice_files.py", "scripts/voice_index.html",
    "tests/test_voice.py", "docs/voice-export.md",
}
SKIP_DIRECTORIES = {".git", ".venv", "__pycache__"}
PATTERNS = {
    "absolute personal home path": re.compile(r"(?:/Users|/home)/[A-Za-z0-9_.-]+/"),
    "possible account ID": re.compile(r"\bwxid_[A-Za-z0-9_-]{8,}\b"),
    "possible private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "possible database key": re.compile(r'''["']enc_key["']\s*:\s*["'][0-9a-fA-F]{64}["']'''),
    "possible token": re.compile(r"\b(?:ghp_|github_pat_)[A-Za-z0-9_]{20,}\b"),
    "possible media key": re.compile(r'''\baeskey\s*=\s*["'][0-9a-fA-F]{16,}["']'''),
}


def check(root):
    errors, inspected = [], set()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in SKIP_DIRECTORIES for part in relative.parts):
            continue
        if path.is_symlink():
            errors.append(f"{relative}: symbolic link is not allowed")
            continue
        if not path.is_file():
            continue
        name = relative.as_posix()
        if name not in ALLOWED:
            errors.append(f"{name}: not in release allowlist")
            continue
        inspected.add(name)
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            errors.append(f"{name}: cannot read as UTF-8 text")
            continue
        for label, pattern in PATTERNS.items():
            if pattern.search(text):
                # Never echo the actual matched value.
                errors.append(f"{name}: {label}")
    errors.extend(f"{name}: missing release file" for name in sorted(ALLOWED - inspected))
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查白名单发布目录；不输出命中的敏感值。")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    problems = check(args.root.resolve())
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        sys.exit(1)
    print(f"发布目录检查通过：{len(ALLOWED)} 个白名单文本文件。")
