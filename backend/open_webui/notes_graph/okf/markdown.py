"""The Markdown side of OKF: links, footnotes, index.md and log.md (fork:notes-graph).

Only ``[text](target)`` and reference-style links are links in OKF (§6.1); images,
autolinks and ``[[wikilinks]]`` are not. Code is skipped. This is a small scanner for
the CommonMark subset OKF relies on, not a full Markdown parser.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

__all__ = [
    'IndexEntry',
    'IndexSection',
    'Link',
    'LogDay',
    'LogEntry',
    'footnote_labels',
    'legacy_citations',
    'links',
    'parse_log',
    'render_index',
    'render_log',
    'strip_code',
]


# --------------------------------------------------------------------------- code


_FENCE = re.compile(r'^( {0,3})(`{3,}|~{3,})')


def strip_code(text: str) -> str:
    """Replaces fenced code blocks and inline code spans with spaces (keeps offsets)."""
    out: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        match = _FENCE.match(line)
        if fence is None and match:
            fence = match.group(2)
            out.append(_blank(line))
            continue
        if fence is not None:
            if (
                match
                and match.group(2)[0] == fence[0]
                and len(match.group(2)) >= len(fence)
                and not line[match.end() :].strip()
            ):
                fence = None
            out.append(_blank(line))
            continue
        out.append(line)
    text = ''.join(out)
    return re.sub(r'(`+)(?!`)(.+?)(?<!`)\1(?!`)', lambda m: _blank(m.group(0)), text, flags=re.S)


def _blank(s: str) -> str:
    return re.sub(r'[^\n]', ' ', s)


# --------------------------------------------------------------------------- links

_LINK_TEXT = r'\[((?:[^\[\]\\]|\\.|\[(?:[^\[\]\\]|\\.)*\])*)\]'
_INLINE = re.compile(
    r'(?<!\\)(!?)' + _LINK_TEXT + r'\(\s*(<[^<>\n]*>|(?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))*)'
    r'(?:\s+(?:"[^"]*"|\'[^\']*\'|\([^)]*\)))?\s*\)'
)
_REF_DEF = re.compile(r'^ {0,3}\[(?!\^)([^\]]+)\]:\s*(<[^<>\n]*>|\S+)', re.M)
_REF_USE = re.compile(r'(?<!\\)(!?)' + _LINK_TEXT + r'(?:\[([^\]]*)\])?(?![(:])')
_FOOTNOTE_USE = re.compile(r'\[\^([^\]\s]+)\](?!:)')


@dataclass(frozen=True)
class Link:
    text: str
    target: str
    start: int
    end: int
    reference: bool = False


def _norm_label(label: str) -> str:
    return re.sub(r'\s+', ' ', label.strip()).casefold()


def links(body: str) -> list[Link]:
    """Inline and reference-style links in a Markdown body, in order. Images excluded."""
    text = strip_code(body)
    found: list[Link] = []
    for m in _INLINE.finditer(text):
        if m.group(1):
            continue
        target = m.group(3)
        if target.startswith('<') and target.endswith('>'):
            target = target[1:-1]
        found.append(Link(m.group(2), target, m.start(), m.end()))

    definitions = {_norm_label(m.group(1)): m.group(2).strip('<>') for m in _REF_DEF.finditer(text)}
    if definitions:
        taken = [(link.start, link.end) for link in found]
        def_spans = [(m.start(), m.end()) for m in _REF_DEF.finditer(text)]
        for m in _REF_USE.finditer(text):
            if m.group(1) or any(s <= m.start() < e for s, e in taken + def_spans):
                continue
            label = m.group(3) if m.group(3) else m.group(2)
            target = definitions.get(_norm_label(label))
            if target is not None and not m.group(2).startswith('^'):
                found.append(Link(m.group(2), target, m.start(), m.end(), reference=True))
    found.sort(key=lambda link: link.start)
    return found


def footnote_labels(body: str) -> list[str]:
    """Labels of footnote references (``[^id]``), excluding definitions, in order, unique."""
    seen: dict[str, None] = {}
    for m in _FOOTNOTE_USE.finditer(strip_code(body)):
        seen.setdefault(m.group(1), None)
    return list(seen)


def legacy_citations(body: str) -> list[dict]:
    """v0.1 fallback (Appendix B): links listed under a ``# Citations`` heading as sources."""
    match = re.search(r'^(#{1,6})\s+Citations\s*$', body, re.M | re.I)
    if not match:
        return []
    level = len(match.group(1))
    rest = body[match.end() :]
    end = re.search(rf'^#{{1,{level}}}\s', rest, re.M)
    section = rest[: end.start()] if end else rest
    return [{'resource': link.target, 'title': link.text} for link in links(section)]


# --------------------------------------------------------------------------- index.md


@dataclass
class IndexEntry:
    title: str
    href: str  # relative, already percent-encoded
    description: str | None = None


@dataclass
class IndexSection:
    heading: str
    entries: list[IndexEntry] = field(default_factory=list)


def _escape_text(text: str) -> str:
    return re.sub(r'([\[\]\\])', r'\\\1', text.replace('\n', ' ').strip())


def render_index(sections: Iterable[IndexSection], frontmatter: str | None = None) -> str:
    """An ``index.md`` (§8). ``frontmatter`` is the existing bundle-root block, kept verbatim."""
    parts: list[str] = []
    if frontmatter is not None:
        fm = frontmatter if frontmatter.endswith('\n') or not frontmatter else frontmatter + '\n'
        parts.append(f'---\n{fm}---\n\n')
    rendered = []
    for section in sections:
        if not section.entries:
            continue
        lines = [f'# {section.heading.strip()}', '']
        for entry in section.entries:
            line = f'* [{_escape_text(entry.title)}]({entry.href})'
            if entry.description:
                line += f' - {entry.description.replace(chr(10), " ").strip()}'
            lines.append(line)
        rendered.append('\n'.join(lines) + '\n')
    parts.append('\n'.join(rendered))
    return ''.join(parts)


# --------------------------------------------------------------------------- log.md


@dataclass
class LogEntry:
    text: str  # prose without the bullet; may contain Markdown links
    kind: str | None = None  # the bold word, e.g. "Update"


@dataclass
class LogDay:
    date: dt.date
    entries: list[LogEntry] = field(default_factory=list)


_LOG_DATE = re.compile(r'^##\s+(.+?)\s*$')
_LOG_ITEM = re.compile(r'^\s*[*\-+]\s+(.*)$')
_LOG_KIND = re.compile(r'^\*\*([^*]+)\*\*:?\s*(.*)$')


def render_log(days: Iterable[LogDay], title: str = 'Update Log') -> str:
    """A ``log.md`` (§9): date headings in ``YYYY-MM-DD`` form, newest first, no frontmatter."""
    merged: dict[dt.date, list[LogEntry]] = {}
    for day in days:
        merged.setdefault(day.date, []).extend(day.entries)
    lines = [f'# {title}', '']
    for date in sorted(merged, reverse=True):
        lines.append(f'## {date.isoformat()}')
        for entry in merged[date]:
            text = entry.text.replace('\n', ' ').strip()
            lines.append(f'* **{entry.kind}**: {text}' if entry.kind else f'* {text}')
        lines.append('')
    return '\n'.join(lines).rstrip('\n') + '\n'


def parse_log(text: str) -> tuple[list[LogDay], list[str]]:
    """Reads a ``log.md``. Returns the days and a list of problems (bad date headings)."""
    days: list[LogDay] = []
    problems: list[str] = []
    current: LogDay | None = None
    for line in strip_code(text).splitlines():
        heading = _LOG_DATE.match(line)
        if heading and not line.startswith('###'):
            value = heading.group(1)
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                    raise ValueError
                current = LogDay(dt.date.fromisoformat(value))
                days.append(current)
            except ValueError:
                problems.append(f'date heading is not YYYY-MM-DD: {value!r}')
                current = None
            continue
        item = _LOG_ITEM.match(line)
        if item and current is not None:
            kind_match = _LOG_KIND.match(item.group(1))
            if kind_match:
                current.entries.append(LogEntry(kind_match.group(2), kind_match.group(1).strip()))
            else:
                current.entries.append(LogEntry(item.group(1)))
    return days, problems
