#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

CODE_EXTENSIONS = {".py", ".js", ".mjs", ".cjs", ".css", ".html"}

DIRECTIVE_PATTERNS = [
    re.compile(r"^\s*(?:noqa|type:\s*ignore|pylint:|pyright:|mypy:|isort:|fmt:\s*(?:off|on|skip)|pragma:\s*no cover|ruff:\s*noqa)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:-\*-\s*coding:|coding[:=]\s*[-\w.]+)", re.IGNORECASE),
    re.compile(r"^\s*eslint-(?:disable|enable|env)\b"),
    re.compile(r"^\s*(?:global|exported)\b"),
    re.compile(r"^\s*@ts-(?:expect-error|ignore|nocheck|check)\b"),
    re.compile(r"^/\s*<reference\b"),
    re.compile(r"^\s*deno-(?:lint-ignore|fmt-ignore)\b"),
    re.compile(r"@jest-environment\b"),
    re.compile(r"^\s*(?:istanbul|c8|v8)\s+ignore\b"),
    re.compile(r"^\s*prettier-ignore\b"),
    re.compile(r"^\s*stylelint-(?:disable|enable)\b"),
    re.compile(r"^\s*(?:webpackChunkName|webpackIgnore|@vite-ignore|vite-ignore|turbopack)\b"),
    re.compile(r"@jsx(?:ImportSource|Frag|Runtime)?\b"),
    re.compile(r"(?:^|\W)(?:SPDX-License-Identifier|Copyright\s+\(c\)|MIT License|Apache License)", re.IGNORECASE),
]

REGEX_PREV_TOKENS = {
    "", "(", "[", "{", ",", ";", ":", "=", "!", "?", "&", "|", "^", "+", "-", "*", "%", "<", ">", "~",
    "return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "yield", "await", "else", "do",
}


@dataclass(frozen=True)
class Comment:
    line: int
    end_line: int
    text: str
    directive: bool

    @property
    def line_count(self) -> int:
        return self.end_line - self.line + 1


def is_directive_body(body: str, start_line: int, is_shebang: bool = False) -> bool:
    if is_shebang and start_line == 1:
        return True
    return any(p.search(body) for p in DIRECTIVE_PATTERNS)


def scan_python(src: str) -> list[Comment]:
    comments: list[Comment] = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            raw = tok.string
            is_shebang = tok.start[0] == 1 and raw.startswith("#!")
            body = raw[1:]
            comments.append(
                Comment(
                    line=tok.start[0],
                    end_line=tok.end[0],
                    text=raw,
                    directive=is_directive_body(body, tok.start[0], is_shebang=is_shebang),
                )
            )
    return comments


def scan_js(src: str) -> list[Comment]:
    comments: list[Comment] = []
    i = 0
    n = len(src)
    line = 1
    prev = ""
    if src.startswith("#!"):
        j = src.find("\n")
        if j == -1:
            j = n
        comments.append(Comment(1, 1, src[:j], True))
        i = j

    template_brace_depths: list[int] = []

    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r":
            i += 1
            continue
        if c in ("'", '"'):
            q = c
            i += 1
            while i < n:
                ch = src[i]
                if ch == "\\":
                    if i + 1 < n and src[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if ch == "\n":
                    line += 1
                i += 1
                if ch == q:
                    break
            prev = "str"
            continue
        if c == "`" or (c == "}" and template_brace_depths and template_brace_depths[-1] == 0):
            if c == "}":
                template_brace_depths.pop()
            i += 1
            while i < n:
                ch = src[i]
                if ch == "\\":
                    if i + 1 < n and src[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if ch == "\n":
                    line += 1
                    i += 1
                    continue
                if ch == "$" and i + 1 < n and src[i + 1] == "{":
                    template_brace_depths.append(0)
                    i += 2
                    prev = "{"
                    break
                if ch == "`":
                    i += 1
                    prev = "str"
                    break
                i += 1
            continue
        if c == "{" and template_brace_depths:
            template_brace_depths[-1] += 1
            prev = "{"
            i += 1
            continue
        if c == "}" and template_brace_depths:
            template_brace_depths[-1] -= 1
            prev = "}"
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            start_line = line
            j = src.find("\n", i)
            if j == -1:
                j = n
            raw = src[i:j]
            body = raw[2:]
            comments.append(Comment(start_line, start_line, raw, is_directive_body(body, start_line)))
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            start_line = line
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            raw = src[i:j]
            end_line = start_line + raw.count("\n")
            body = raw[2:-2] if raw.endswith("*/") else raw[2:]
            comments.append(Comment(start_line, end_line, raw, is_directive_body(body, start_line)))
            line = end_line
            i = j
            continue
        if c == "/" and prev in REGEX_PREV_TOKENS:
            i += 1
            in_cls = False
            while i < n:
                ch = src[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == "[":
                    in_cls = True
                elif ch == "]":
                    in_cls = False
                elif ch == "/" and not in_cls:
                    i += 1
                    while i < n and src[i].isalpha():
                        i += 1
                    break
                elif ch == "\n":
                    line += 1
                    break
                i += 1
            prev = "regex"
            continue
        if c.isalnum() or c in "_$":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            prev = src[i:j]
            i = j
            continue
        prev = c
        i += 1
    return comments


def scan_css(src: str) -> list[Comment]:
    comments: list[Comment] = []
    i = 0
    n = len(src)
    line = 1
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in ("'", '"'):
            q = c
            i += 1
            while i < n:
                ch = src[i]
                if ch == "\\":
                    if i + 1 < n and src[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if ch == "\n":
                    line += 1
                i += 1
                if ch == q:
                    break
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            start_line = line
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            raw = src[i:j]
            end_line = start_line + raw.count("\n")
            body = raw[2:-2] if raw.endswith("*/") else raw[2:]
            comments.append(Comment(start_line, end_line, raw, is_directive_body(body, start_line)))
            line = end_line
            i = j
            continue
        i += 1
    return comments


def scan_html(src: str) -> list[Comment]:
    comments: list[Comment] = []
    for m in re.finditer(r"<!--[\s\S]*?-->", src):
        start_line = src.count("\n", 0, m.start()) + 1
        raw = m.group(0)
        end_line = start_line + raw.count("\n")
        body = raw[4:-3]
        comments.append(Comment(start_line, end_line, raw, is_directive_body(body, start_line)))
    return comments


def scan_source(path: Path, src: str) -> list[Comment]:
    ext = path.suffix.lower()
    if ext == ".py":
        return scan_python(src)
    if ext in {".js", ".mjs", ".cjs"}:
        return scan_js(src)
    if ext == ".css":
        return scan_css(src)
    if ext == ".html":
        return scan_html(src)
    return []


def parse_limit(entry: object) -> tuple[int, int]:
    if isinstance(entry, int) and not isinstance(entry, bool) and entry >= 0:
        return entry, entry
    if isinstance(entry, list) and len(entry) == 2 and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in entry):
        return entry[0], entry[1]
    if isinstance(entry, dict):
        c = int(entry.get("comments", 0))
        l = int(entry.get("lines", c))
        return max(0, c), max(0, l)
    return 0, 0


def count_non_directive(comments: list[Comment]) -> tuple[int, int]:
    non_dir = [c for c in comments if not c.directive]
    return len(non_dir), sum(c.line_count for c in non_dir)


def list_repo_files(root: Path) -> list[Path]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), "ls-files"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        paths = [root / line for line in out.splitlines() if line]
        return [p for p in paths if p.is_file() and p.suffix.lower() in CODE_EXTENSIONS]
    except (OSError, subprocess.CalledProcessError):
        found: list[Path] = []
        skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv"}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for name in filenames:
                p = Path(dirpath) / name
                if p.suffix.lower() in CODE_EXTENSIONS:
                    found.append(p)
        return sorted(found)


def check_repo(root: Path, ratchet_path: Path | None = None) -> list[str]:
    rpath = ratchet_path or (root / ".comment-ratchet.json")
    data = json.loads(rpath.read_text(encoding="utf-8")) if rpath.exists() else {"files": {}}
    limits = data.get("files", {}) if isinstance(data, dict) else {}
    errors: list[str] = []
    for path in list_repo_files(root):
        rel = path.relative_to(root).as_posix()
        src = path.read_text(encoding="utf-8")
        comments = scan_source(path, src)
        actual_c, actual_l = count_non_directive(comments)
        max_c, max_l = parse_limit(limits.get(rel, 0))
        if actual_c > max_c:
            errors.append(
                f"{rel}: {actual_c} non-directive comment(s) exceed ratchet limit {max_c}"
            )
        if actual_l > max_l:
            errors.append(
                f"{rel}: {actual_l} non-directive comment line(s) exceed ratchet limit {max_l}"
            )
    return errors


def tighten_ratchet(root: Path, ratchet_path: Path | None = None) -> dict[str, object]:
    rpath = ratchet_path or (root / ".comment-ratchet.json")
    existing = json.loads(rpath.read_text(encoding="utf-8")) if rpath.exists() else {}
    description = existing.get(
        "description",
        "Per-file ceiling for non-directive comments: N means at most N comments and N lines; [C, L] means at most C comments and L lines. Files omitted default to 0.",
    )
    old_files = existing.get("files", {}) if isinstance(existing, dict) else {}
    new_files: dict[str, object] = {}
    for path in list_repo_files(root):
        rel = path.relative_to(root).as_posix()
        src = path.read_text(encoding="utf-8")
        actual_c, actual_l = count_non_directive(scan_source(path, src))
        if rel in old_files:
            old_c, old_l = parse_limit(old_files[rel])
            actual_c = min(actual_c, old_c)
            actual_l = min(actual_l, old_l)
        if actual_c == 0 and actual_l == 0:
            continue
        new_files[rel] = actual_c if actual_c == actual_l else [actual_c, actual_l]
    payload = {"description": description, "files": dict(sorted(new_files.items()))}
    rpath.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or tighten the non-directive code comment ratchet.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--ratchet", type=Path, default=None)
    parser.add_argument("--tighten", action="store_true")
    args = parser.parse_args(argv)
    if args.tighten:
        tighten_ratchet(args.root, args.ratchet)
        return 0
    errors = check_repo(args.root, args.ratchet)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
