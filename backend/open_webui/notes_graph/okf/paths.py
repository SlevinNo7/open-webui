"""Links and path fields: resolution, relative links, file names (fork:notes-graph).

Resolution follows §6: a value with a URI scheme is a URL, a value that starts with
``/`` resolves from the bundle root, any other value from the directory of the file
that contains it. Values are URI references, so they are percent-decoded; paths are
case-sensitive. Everything that resolves above the bundle root is external.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, unquote

__all__ = [
    'RESERVED_NAMES',
    'Resolved',
    'concept_id',
    'is_hidden',
    'is_reserved',
    'relative_link',
    'resolve',
    'slugify',
]

RESERVED_NAMES = ('index.md', 'log.md')

_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.\-]*:')

URL = 'url'
BUNDLE = 'bundle'
EXTERNAL = 'external'
DESCRIPTOR = 'descriptor'
EMPTY = 'empty'


@dataclass(frozen=True)
class Resolved:
    kind: str  # url | bundle | external | descriptor | empty
    value: str
    path: str | None = None  # bundle-relative POSIX path without leading '/', '' for the root
    fragment: str | None = None
    is_dir: bool = False

    @property
    def in_bundle(self) -> bool:
        return self.kind == BUNDLE


def _clean(path: str) -> str:
    return path.replace('\\', '/')


def resolve(value: str, from_file: str, *, from_root: bool = False) -> Resolved:
    """Resolves a link target or path field value found in ``from_file``.

    ``from_file`` is the bundle-relative path of the containing file. ``from_root``
    forces resolution from the bundle root (the v0.2 fallback of §6.2).
    """
    raw = '' if value is None else str(value).strip()
    if raw.startswith('<') and raw.endswith('>'):
        raw = raw[1:-1].strip()
    if not raw:
        return Resolved(EMPTY, raw)
    if _SCHEME.match(raw):
        return Resolved(URL, raw)
    if re.search(r'\s', raw):
        # Paths must percent-encode spaces; free text is a scope descriptor (§5.1).
        return Resolved(DESCRIPTOR, raw)

    target, _, fragment = raw.partition('#')
    target = target.split('?', 1)[0]
    if not target:
        # "#heading": a link into the same file
        return Resolved(BUNDLE, raw, path=_clean(from_file), fragment=fragment or None)

    target = unquote(target)
    is_dir = target.endswith('/')
    if target.startswith('/'):
        joined = target.lstrip('/')
    elif from_root:
        joined = target
    else:
        joined = posixpath.join(posixpath.dirname(_clean(from_file)), target)
    normalized = posixpath.normpath(joined) if joined else '.'
    if normalized == '..' or normalized.startswith('../') or normalized.startswith('/'):
        return Resolved(EXTERNAL, raw, path=normalized, fragment=fragment or None, is_dir=is_dir)
    if normalized == '.':
        normalized, is_dir = '', True
    return Resolved(BUNDLE, raw, path=normalized, fragment=fragment or None, is_dir=is_dir)


def relative_link(from_file: str, to_file: str, fragment: str | None = None) -> str:
    """A percent-encoded relative link from one bundle file to another (§6)."""
    base = posixpath.dirname(_clean(from_file)) or '.'
    rel = posixpath.relpath(_clean(to_file), base)
    link = quote(rel, safe='/-._~')
    if fragment:
        link += '#' + quote(fragment, safe='-._~')
    return link


def concept_id(path: str) -> str:
    """The concept ID: the bundle path without ``.md`` (§2)."""
    path = _clean(path).lstrip('/')
    return path[:-3] if path.endswith('.md') else path


def is_reserved(path: str) -> bool:
    return posixpath.basename(_clean(path)) in RESERVED_NAMES


def is_hidden(path: str) -> bool:
    """Files and directories whose names start with ``.`` are not part of a bundle (§3.2)."""
    return any(part.startswith('.') for part in _clean(path).split('/') if part not in ('', '.'))


_TRANSLIT = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue', 'Ä': 'Ae', 'Ö': 'Oe', 'Ü': 'Ue', 'ß': 'ss'})


def slugify(title: str, fallback: str = 'concept', max_length: int = 80) -> str:
    """A file name stem for a title: lower-case ASCII words joined by ``-``.

    German umlauts are transliterated (``Größe`` → ``groesse``). Titles without any
    Latin letters keep their letters so they do not all collapse to the fallback. The
    reserved stems ``index`` and ``log`` get a ``-1`` suffix.
    """
    text = unicodedata.normalize('NFKC', title or '').translate(_TRANSLIT)
    ascii_text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')
    slug = re.sub(r'[^a-z0-9]+', '-', ascii_text.lower()).strip('-')
    if not slug:
        slug = re.sub(r'[^\w]+', '-', text.lower(), flags=re.UNICODE).strip('-_')
    slug = slug[:max_length].rstrip('-') or fallback
    if slug in ('index', 'log'):
        slug += '-1'
    return slug
