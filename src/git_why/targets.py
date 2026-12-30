"""Resolve file, line-range and symbol targets."""

from __future__ import annotations

import ast
import re
from pathlib import PurePosixPath
from typing import List, Optional, Tuple

from .gitio import WhyError, split_lines


def parse_range(value: str) -> Tuple[int, int]:
    m = re.fullmatch(r"(\d+)(?:\s*[-,]\s*(\d+))?", value.strip())
    if not m:
        raise WhyError(f"Invalid line range {value!r}; use START-END or a single line number.")
    start = int(m.group(1))
    end = int(m.group(2) or m.group(1))
    if start < 1 or end < start:
        raise WhyError(f"Invalid line range {value!r}; lines start at 1 and END must be >= START.")
    return start, end


def split_target(target: str) -> Tuple[str, Optional[Tuple[int, int]], Optional[str]]:
    """Split file.py:10-40 or file.py::Class.method."""
    if "::" in target:
        path, symbol = target.split("::", 1)
        if not path or not symbol:
            raise WhyError(f"Invalid symbol target: {target!r}")
        return path, None, symbol.replace("::", ".")
    m = re.fullmatch(r"(.+):(\d+(?:\s*[-,]\s*\d*)?)", target)
    if m:
        return m.group(1), parse_range(m.group(2)), None
    return target, None, None


def _symbol(name: str, kind: str, start: int, end: int) -> dict:
    return {"name": name, "kind": kind, "start": start, "end": end}


def python_symbols(text: str) -> List[dict]:
    tree = ast.parse(text)
    result: List[dict] = []

    def walk(node: ast.AST, parents: List[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = ".".join(parents + [child.name])
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                kind = "class" if isinstance(child, ast.ClassDef) else "function"
                result.append(_symbol(name, kind, start, child.end_lineno or child.lineno))
                walk(child, parents + [child.name])
            else:
                if not parents and isinstance(child, (ast.Assign, ast.AnnAssign)):
                    assigned = child.targets if isinstance(child, ast.Assign) else [child.target]
                    for t in assigned:
                        if isinstance(t, ast.Name):
                            result.append(_symbol(t.id, "variable", child.lineno, child.end_lineno or child.lineno))
                walk(child, parents)

    walk(tree, [])
    return result


def _mask_code(lines: List[str], suffix: str) -> List[str]:
    """Replace comments and string contents with spaces."""
    text = "\n".join(lines)
    out = list(text)
    hash_comments = suffix in (".py", ".rb", ".sh", ".bash", ".pl", ".r", ".php", ".ex", ".exs")
    i = 0
    n = len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif text.startswith("//", i) or (hash_comments and text[i] == "#"):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif text[i] in ("'", '"', "`"):
            quote = text[i]
            # A Rust lifetime is not the start of a character literal.
            if suffix == ".rs" and quote == "'":
                if not (i + 2 < n and (text[i + 2] == "'" or text[i + 1] == "\\")):
                    i += 1
                    continue
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == quote:
                    j += 1
                    break
                if text[j] == "\n" and quote != "`":
                    break
                j += 1
            j = min(j, n)
            blank(i + 1, max(i + 1, j - 1))
            i = j
        else:
            i += 1
    return "".join(out).split("\n")


KEYWORDS = {
    "if", "for", "while", "switch", "catch", "return", "else", "do", "try",
    "sizeof", "new", "throw", "await", "yield", "function", "super", "elif",
}


def generic_symbols(lines: List[str], suffix: str) -> List[dict]:
    masked = _mask_code(lines, suffix)
    ident = r"[A-Za-z_$][\w$]*"
    patterns: List[Tuple[re.Pattern, str]] = [
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:(?:abstract|final|public|private|internal|static|sealed|export)\s+)*(?:class|interface|struct|enum|trait|record)\s+(" + ident + ")"), "class"),
        (re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(" + ident + r")\s*[\(\[]"), "function"),
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:(?:def|fn|function|func|fun)\s*\*?)\s+(" + ident + r"[!?]?)\b"), "function"),
        (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(" + ident + r")\s*(?::[^=]+)?=\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|" + ident + r"\s*=>)"), "function"),
        (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?impl(?:\s*<[^>]*>)?\s+(?:[\w:<>, ]+?\s+for\s+)?(" + ident + ")"), "impl"),
    ]
    method = re.compile(
        r"^\s*(?:[\w$<>\[\],.*?&:]+\s+)*?(" + ident + r")\s*\([^;]*\)\s*(?:const\b\s*)?(?:throws\s+[\w., ]+)?\s*(?:->\s*[^{}]+)?\s*\{?\s*$"
    )
    constant = re.compile(
        r"^\s*(?:export\s+)?(?:pub\s+)?(?:(?:static|final|public|private|readonly|const|let|var)\s+)*"
        r"(?:[\w<>\[\]]+\s+)?([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=(?!=)"
    )

    candidates: List[Tuple[int, str, str]] = []
    for i, line in enumerate(masked):
        if not line.strip():
            continue
        matched = None
        for pattern, kind in patterns:
            m = pattern.search(line)
            if m:
                matched = (m.group(1), kind)
                break
        if not matched:
            m = constant.search(line)
            if m:
                matched = (m.group(1), "variable")
        if not matched and suffix not in (".rb", ".sh", ".bash"):
            m = method.search(line)
            if m and m.group(1) not in KEYWORDS:
                stripped = line.strip()
                following_brace = i + 1 < len(masked) and masked[i + 1].strip().startswith("{")
                if stripped.endswith("{") or following_brace:
                    matched = (m.group(1), "function")
        if matched:
            candidates.append((i, matched[0], matched[1]))

    result: List[dict] = []
    for i, name, kind in candidates:
        end = _find_end(lines, masked, i, kind, suffix)
        start = i
        while start > 0 and re.match(r"^\s*(?:@[\w.]+(?:\(.*\))?|#\[.*\])\s*$", lines[start - 1]):
            start -= 1
        result.append(_symbol(name, kind, start + 1, end + 1))

    for sym in result:
        sym["_bare"] = sym["name"]
    for sym in result:
        parents = [
            p for p in result
            if p is not sym and p["kind"] in ("class", "impl", "function")
            and p["start"] <= sym["start"] and p["end"] >= sym["end"]
            and (p["start"], -p["end"]) != (sym["start"], -sym["end"])
        ]
        parents.sort(key=lambda p: (p["start"], -p["end"]))
        if parents:
            sym["name"] = ".".join([p["_bare"] for p in parents] + [sym["_bare"]])
    for sym in result:
        sym.pop("_bare", None)
    return result


def _find_end(lines: List[str], masked: List[str], i: int, kind: str, suffix: str) -> int:
    n = len(lines)
    if suffix == ".rb":
        indent = len(lines[i]) - len(lines[i].lstrip())
        if kind == "variable" or re.search(r"\bend\s*$", masked[i]):
            return i
        for j in range(i + 1, n):
            if masked[j].strip() == "end" and len(lines[j]) - len(lines[j].lstrip()) == indent:
                return j
        return _indented_end(lines, i)

    depth = 0
    opened = False
    parens = 0
    for j in range(i, n):
        line = masked[j]
        for ch in line:
            if ch == "{":
                opened = True
                depth += 1
            elif ch in "([":
                parens += 1
            elif ch == "}":
                if opened:
                    depth -= 1
                    if depth == 0 and parens <= 0:
                        return j
            elif ch in ")]":
                parens -= 1
            elif ch == ";" and not opened and parens <= 0:
                return j
        if not opened and parens <= 0:
            if j == i and kind == "variable":
                if not line.rstrip().endswith(("=", "\\", "+", ",", "=>", "{", "[")):
                    return j
            if "=>" in line and line.split("=>", 1)[1].strip():
                return j
            if j > i + 8:
                return _indented_end(lines, i)
    return _indented_end(lines, i)


def _indented_end(lines: List[str], i: int) -> int:
    indent = len(lines[i]) - len(lines[i].lstrip())
    end = i
    for j in range(i + 1, len(lines)):
        if not lines[j].strip():
            continue
        current = len(lines[j]) - len(lines[j].lstrip())
        if current <= indent:
            break
        end = j
    return end


def list_symbols(path: str, text: str) -> List[dict]:
    lines = split_lines(text)
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in (".py", ".pyi", ".pyw"):
        try:
            return python_symbols(text)
        except (SyntaxError, ValueError):
            pass
    return generic_symbols(lines, suffix)


def find_symbol(path: str, text: str, symbol: str) -> dict:
    symbols = list_symbols(path, text)
    exact = [s for s in symbols if s["name"] == symbol]
    matches = exact or [s for s in symbols if s["name"].endswith("." + symbol)]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        choices = ", ".join(f"{s['name']} (lines {s['start']}-{s['end']})" for s in matches)
        raise WhyError(f"Ambiguous symbol {symbol!r}: {choices}. Use a qualified name or a line range.")
    available = ", ".join(s["name"] for s in symbols[:20])
    hint = f" Available symbols: {available}." if available else ""
    raise WhyError(f"Symbol {symbol!r} not found in {path}.{hint}")
