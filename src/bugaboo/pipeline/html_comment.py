"""The PR comment as HTML.

Forges render a small, safe HTML subset inside comments (headings, tables, lists, blockquotes,
details, pre/code, bold). ``to_html`` turns the evidence comment's markdown into exactly that
subset. Nothing in the input is trusted to be markup: every text run and every code span is
escaped, and the only raw HTML that passes through is the fixed set of tags this module and
``evidence.py`` write themselves (``<details>``, ``<summary>``, ``<sub>``, comments). Mermaid
fences stay fences, because forges draw diagrams from fenced blocks, not from ``<pre>``.
"""

from __future__ import annotations

import html
import re

_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_PLACE = re.compile(r"\x00(\d+)\x00")
_RAW_START = ("<details>", "</details>", "<summary>", "<sub>", "<!--")
_NUMBERED = re.compile(r"^\d+\.\s+(.*)$")
_SEPARATOR = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def inline(text: str) -> str:
    """Escape a text run and turn ``**bold**`` and `` `code` `` into tags."""
    spans: list[str] = []

    def stash(m: re.Match[str]) -> str:
        spans.append(f"<code>{html.escape(html.unescape(m.group(1)))}</code>")
        return f"\x00{len(spans) - 1}\x00"

    stashed = _CODE.sub(stash, text)
    escaped = html.escape(html.unescape(stashed), quote=False)
    bold = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", escaped)
    return _PLACE.sub(lambda m: spans[int(m.group(1))], bold)


def _cells(row: str) -> list[str]:
    parts = row.strip().strip("|").split("|")
    return [p.strip() for p in parts]


def _table(rows: list[str]) -> list[str]:
    header = _cells(rows[0])
    body = [r for r in rows[1:] if not _SEPARATOR.match(r.strip())]
    out = ["<table>"]
    if any(header):
        out.append(
            "<thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in header) + "</tr></thead>"
        )
    out.append("<tbody>")
    out += ["<tr>" + "".join(f"<td>{inline(c)}</td>" for c in _cells(r)) + "</tr>" for r in body]
    out += ["</tbody>", "</table>"]
    return out


def _take(lines: list[str], i: int, starts: str) -> tuple[list[str], int]:
    j = i
    while j < len(lines) and lines[j].strip().startswith(starts):
        j += 1
    return lines[i:j], j


def _fence(lines: list[str], i: int) -> tuple[list[str], int]:
    lang = lines[i].strip()[3:].strip()
    j = i + 1
    block: list[str] = []
    while j < len(lines) and not lines[j].strip().startswith("```"):
        block.append(lines[j])
        j += 1
    if lang == "mermaid":  # forges draw diagrams from fences, not from <pre>
        return ["", "```mermaid", *block, "```", ""], j + 1
    return ["<pre><code>" + html.escape("\n".join(block), quote=False) + "</code></pre>"], j + 1


def _quote(rows: list[str]) -> list[str]:
    text = [r.strip().lstrip(">").strip() for r in rows]
    return ["<blockquote>" + "<br>".join(inline(t) for t in text if t) + "</blockquote>"]


def _bullets(rows: list[str]) -> list[str]:
    return ["<ul>" + "".join(f"<li>{inline(r.strip()[2:])}</li>" for r in rows) + "</ul>"]


def _numbered(lines: list[str], i: int) -> tuple[list[str], int]:
    items: list[str] = []
    j = i
    while j < len(lines) and (m := _NUMBERED.match(lines[j].strip())):
        items.append(m.group(1))
        j += 1
    return ["<ol>" + "".join(f"<li>{inline(t)}</li>" for t in items) + "</ol>"], j


def _single(stripped: str) -> list[str]:
    heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
    if heading:
        level = len(heading.group(1))
        return [f"<h{level}>{inline(heading.group(2))}</h{level}>"]
    if stripped == "---":
        return ["<hr>"]
    sub = re.match(r"^<sub>(.*)</sub>$", stripped)
    if sub:
        return [f"<sub>{inline(sub.group(1))}</sub>"]
    if stripped.startswith(_RAW_START):
        return [stripped]
    return [f"<p>{inline(stripped)}</p>"] if stripped else []


def to_html(markdown: str) -> str:
    lines = markdown.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("```"):
            block, i = _fence(lines, i)
        elif stripped.startswith("|"):
            rows, i = _take(lines, i, "|")
            block = _table(rows)
        elif stripped.startswith(">"):
            rows, i = _take(lines, i, ">")
            block = _quote(rows)
        elif stripped.startswith("- "):
            rows, i = _take(lines, i, "- ")
            block = _bullets(rows)
        elif _NUMBERED.match(stripped):
            block, i = _numbered(lines, i)
        else:
            block = _single(stripped)
            i += 1
        out += block
    return "\n".join(out)
