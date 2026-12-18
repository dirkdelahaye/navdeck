"""Set a few ``key = value`` lines in one table of a TOML file, keeping everything else.

The app's Home Assistant and Voice pages edit ``[homeassistant]``, ``[state]`` and ``[voice]``
in ``bridge.toml``. A full TOML writer would lose the person's comments and layout, so this
only rewrites the lines it is asked to: a key that exists gets its value replaced in place
(a trailing comment stays), a new key goes after the table's last key, a missing table is
appended at the end. Values: str, bool, int, float, or ``None`` (= remove the key).

Only simple single-line values are touched; a key whose current value spans lines (a
multi-line string or array) is refused rather than half-rewritten. The result is always
re-parsed with ``tomllib`` before it is returned, so a bug here can never write a file the
bridge can't read.
"""
from __future__ import annotations

import json
import math
import re
import tomllib
from typing import Any, Mapping

_HEADER = re.compile(r"^\s*\[\s*([A-Za-z0-9_.\-\"' ]+?)\s*\]\s*(#.*)?$")
_ARRAY_HEADER = re.compile(r"^\s*\[\[")
_KEY = re.compile(r"^(\s*)([A-Za-z0-9_\-]+)(\s*=\s*)(.*)$")
_BARE = re.compile(r"^[A-Za-z0-9_\-]+$")


class PatchError(ValueError):
    pass


def value(v: Any) -> str:
    """A TOML literal for a simple value."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise PatchError("numbers must be finite")
        return repr(v)
    if isinstance(v, str):
        if any(ord(c) < 32 and c not in "\t" for c in v):
            raise PatchError("text can't contain control characters")
        return json.dumps(v, ensure_ascii=False)  # a JSON string is a valid TOML basic string
    raise PatchError(f"unsupported value type {type(v).__name__}")


def _split_comment(rest: str) -> tuple[str, str]:
    """``'"a # b"  # note'`` -> (``'"a # b"'``, ``'  # note'``), respecting quotes."""
    q: str | None = None
    i = 0
    while i < len(rest):
        c = rest[i]
        if q:
            if c == "\\" and q == '"':
                i += 2
                continue
            if c == q:
                q = None
        elif c in "\"'":
            q = c
        elif c == "#":
            j = i
            while j > 0 and rest[j - 1] in " \t":
                j -= 1
            return rest[:j], rest[j:]
        i += 1
    return rest.rstrip(), rest[len(rest.rstrip()):]


def _table_name(line: str) -> str | None:
    if _ARRAY_HEADER.match(line):
        return "[[array]]"
    m = _HEADER.match(line)
    if not m:
        return None
    return ".".join(p.strip().strip("\"'") for p in m.group(1).split("."))


def patch(text: str, table: str, values: Mapping[str, Any]) -> str:
    """``text`` with ``values`` set in ``[table]`` (``None`` removes a key)."""
    for k in values:
        if not _BARE.match(k):
            raise PatchError(f"key {k!r} is not a bare TOML key")
    lit = {k: (None if v is None else value(v)) for k, v in values.items()}
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PatchError(f"the file isn't valid TOML now: {e}") from None

    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    # find the table's span
    start = end = None
    for i, line in enumerate(lines):
        name = _table_name(line)
        if name is None:
            continue
        if start is not None and end is None:
            end = i
        if name == table and start is None:
            start = i
    todo = dict(lit)
    if start is None:
        add = [f"{k} = {v}" for k, v in todo.items() if v is not None]
        if not add:
            return text
        out = list(lines)
        while out and not out[-1].strip():
            out.pop()
        if out:
            out.append("")
        out += [f"[{table}]", *add]
        result = nl.join(out) + nl
    else:
        end = len(lines) if end is None else end
        body = lines[start + 1:end]
        new_body: list[str] = []
        for line in body:
            m = _KEY.match(line)
            if m and m.group(2) in todo:
                key = m.group(2)
                val, comment = _split_comment(m.group(4))
                if val.startswith(('"""', "'''")) or (val.startswith("[") and
                                                      val.count("[") != val.count("]")):
                    raise PatchError(f"{table}.{key} spans several lines; edit it by hand")
                v = todo.pop(key)
                if v is None:
                    continue
                new_body.append(f"{m.group(1)}{key}{m.group(3)}{v}{comment}")
            else:
                new_body.append(line)
        # new keys after the last key line (before trailing blanks/comments)
        last = max((i for i, ln in enumerate(new_body) if _KEY.match(ln)), default=-1)
        add = [f"{k} = {v}" for k, v in todo.items() if v is not None]
        new_body[last + 1:last + 1] = add
        out = lines[:start + 1] + new_body + lines[end:]
        result = nl.join(out) + (nl if text.endswith(("\n", "\r\n")) or not text else "")
    try:
        parsed = tomllib.loads(result)
    except tomllib.TOMLDecodeError as e:  # pragma: no cover - a bug in this module
        raise PatchError(f"internal error, nothing written: {e}") from None
    got = parsed
    for part in table.split("."):
        got = got.get(part, {}) if isinstance(got, dict) else {}
    for k, v in values.items():
        if (got.get(k) if isinstance(got, dict) else None) != v:
            raise PatchError(f"{table}.{k} could not be set")  # e.g. a dotted-key definition
    return result


def remove_table(text: str, table: str) -> str:
    """``text`` without ``[table]`` and its sub-tables (``[table.x]``): each header through
    its last key line goes. Comments and blank lines after that last key stay (they usually
    introduce the next table), and so does everything else. Unchanged if there is no such
    table; refused if the table is defined some other way (dotted keys elsewhere)."""
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise PatchError(f"the file isn't valid TOML now: {e}") from None
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        name = _table_name(lines[i])
        if name is None or not (name == table or name.startswith(table + ".")):
            out.append(lines[i])
            i += 1
            continue
        j = i + 1
        while j < len(lines) and _table_name(lines[j]) is None:
            j += 1
        k = j  # keep the span's trailing blank and comment lines
        while k > i + 1 and (not lines[k - 1].strip() or lines[k - 1].lstrip().startswith("#")):
            k -= 1
        kept = lines[k:j]
        if not out or not out[-1].strip():
            while kept and not kept[0].strip():
                kept.pop(0)
        out.extend(kept)
        i = j
    while out and not out[-1].strip():
        out.pop()
    result = nl.join(out) + (nl if out else "")
    try:
        parsed = tomllib.loads(result)
    except tomllib.TOMLDecodeError as e:  # pragma: no cover - a bug in this module
        raise PatchError(f"internal error, nothing written: {e}") from None
    got: Any = parsed
    for part in table.split("."):
        got = got.get(part) if isinstance(got, dict) else None
    if got is not None:
        raise PatchError(f"[{table}] is defined some other way; edit it by hand")
    return result
