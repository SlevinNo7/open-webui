"""Frontmatter of OKF documents: split, parse, and rewrite with small diffs (fork:notes-graph).

OKF (§4) asks for a YAML 1.2 mapping with the core schema between two ``---`` lines.
PyYAML speaks YAML 1.1, where ``no``, ``on`` or ``2026-06-30`` are not strings, so the
loader here replaces PyYAML's implicit resolvers with the four of the core schema
(null, bool, int, float). Timestamps stay strings and ``model.parse_timestamp`` reads
them, which accepts quoted and native timestamps alike (§5).

A producer that changes a file "SHOULD NOT re-serialize values that it did not change".
``Document`` therefore keeps the original frontmatter text and only rewrites the
top-level keys that really changed.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

__all__ = ['Document', 'FrontmatterError', 'dump_value', 'load_yaml', 'split']

DELIMITER = '---'


class FrontmatterError(ValueError):
    """The frontmatter block is not a parseable YAML mapping."""


# --------------------------------------------------------------------------- loading


class _CoreLoader(yaml.SafeLoader):
    """SafeLoader with the YAML 1.2 core schema and duplicate-key detection."""

    def __init__(self, stream):
        super().__init__(stream)
        self.duplicate_keys: list[str] = []
        self.custom_tags: list[str] = []

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            seen = set()
            for key_node, _ in node.value:
                if isinstance(key_node, yaml.ScalarNode):
                    key = key_node.value
                    if key in seen:
                        self.duplicate_keys.append(key)
                    seen.add(key)
        return super().construct_mapping(node, deep=deep)


_CoreLoader.yaml_implicit_resolvers = {}

_CORE_RESOLVERS = [
    ('tag:yaml.org,2002:null', r'^(?:~|null|Null|NULL|)$', ['~', 'n', 'N', '']),
    ('tag:yaml.org,2002:bool', r'^(?:true|True|TRUE|false|False|FALSE)$', list('tTfF')),
    (
        'tag:yaml.org,2002:int',
        r'^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$',
        list('-+0123456789'),
    ),
    (
        'tag:yaml.org,2002:float',
        r'^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?'
        r'|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$',
        list('-+.0123456789'),
    ),
]
for _tag, _pattern, _first in _CORE_RESOLVERS:
    _CoreLoader.add_implicit_resolver(_tag, re.compile(_pattern), _first)


def _construct_core_int(loader, node):
    value = loader.construct_scalar(node)
    if value.startswith('0o'):
        return int(value[2:], 8)
    if value.startswith('0x'):
        return int(value[2:], 16)
    return int(value, 10)  # core schema: a leading zero is still decimal


def _construct_unknown_tag(loader, tag_suffix, node):
    """Custom tags are discouraged (§4) but must not make a document unreadable."""
    loader.custom_tags.append(node.tag)
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


_CoreLoader.add_constructor('tag:yaml.org,2002:int', _construct_core_int)
_CoreLoader.add_multi_constructor('!', _construct_unknown_tag)
_CoreLoader.add_multi_constructor('tag:', _construct_unknown_tag)


@dataclass
class LoadResult:
    data: Any
    duplicate_keys: list[str] = field(default_factory=list)
    custom_tags: list[str] = field(default_factory=list)


def load_yaml(text: str) -> LoadResult:
    """Parses YAML text with the core schema. Raises ``FrontmatterError`` on bad YAML."""
    loader = _CoreLoader(text)
    try:
        data = loader.get_single_data()
    except yaml.YAMLError as e:
        raise FrontmatterError(str(e)) from e
    finally:
        loader.dispose()
    return LoadResult(data, loader.duplicate_keys, loader.custom_tags)


# --------------------------------------------------------------------------- dumping


class _Dumper(yaml.SafeDumper):
    pass


def _needs_quotes(value: str) -> bool:
    """True when a plain scalar would not read back as this string (YAML 1.1 or 1.2)."""
    if value == '' or value != value.strip():
        return True
    for resolvers in (
        yaml.SafeLoader.yaml_implicit_resolvers.get(value[0], []),
        _CoreLoader.yaml_implicit_resolvers.get(value[0], []),
    ):
        for tag, regexp in resolvers:
            if tag != 'tag:yaml.org,2002:str' and regexp.match(value):
                return True
    return False


def _represent_str(dumper, value):
    # Actors like human:ana are quoted in the spec examples; URLs are not.
    actor_like = ':' in value and '://' not in value
    style = '"' if _needs_quotes(value) or actor_like else None
    return dumper.represent_scalar('tag:yaml.org,2002:str', value, style=style)


def _is_scalar(value) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


class _TopLevel(dict):
    """The ``{key: value}`` wrapper of ``dump_value``; always block style."""


class _BlockDict(dict):
    """A mapping that is always written in block style (``sources`` entries, as in the spec)."""


BLOCK_STYLE_LIST_KEYS = ('sources',)


def _represent_top_level(dumper, value):
    return dumper.represent_mapping('tag:yaml.org,2002:map', value.items(), flow_style=False)


def _represent_dict(dumper, value):
    flow = 0 < len(value) <= 3 and all(_is_scalar(v) for v in value.values())
    return dumper.represent_mapping('tag:yaml.org,2002:map', value.items(), flow_style=flow)


def _represent_list(dumper, value):
    flow = all(_is_scalar(v) for v in value)
    return dumper.represent_sequence('tag:yaml.org,2002:seq', value, flow_style=flow)


_Dumper.add_representer(str, _represent_str)
_Dumper.add_representer(_TopLevel, _represent_top_level)
_Dumper.add_representer(_BlockDict, _represent_top_level)
_Dumper.add_representer(dict, _represent_dict)
_Dumper.add_representer(list, _represent_list)
_Dumper.add_representer(tuple, _represent_list)


def dump_value(key: str, value: Any) -> str:
    """Serializes one top-level ``key: value`` entry, ending in a newline.

    Small mappings of scalars (``generated``, ``usage_window``) and lists of scalars
    (``tags``) use flow style like the examples in the specification; ``sources``
    and other nested structures use block style.
    """
    if key in BLOCK_STYLE_LIST_KEYS and isinstance(value, list):
        value = [_BlockDict(v) if isinstance(v, dict) else v for v in value]
    text = yaml.dump(
        _TopLevel({key: value}),
        Dumper=_Dumper,
        sort_keys=False,
        allow_unicode=True,
        width=1_000_000,
        default_flow_style=False,
    )
    # PyYAML writes "{ a: b }" as "{a: b}"; the spec examples use inner spaces.
    return re.sub(r': \{(?! )(.*)(?<! )\}\n', r': { \1 }\n', text) if '{' in text else text


# --------------------------------------------------------------------------- splitting


def split(text: str) -> tuple[str | None, str, bool]:
    """Splits a Markdown file into (frontmatter text, body, unterminated).

    Frontmatter exists only when the first line is exactly ``---`` (§4). A BOM and
    ``\\r\\n`` line endings are tolerated. ``unterminated`` is True when the file starts
    with ``---`` but has no closing line; the whole text is then the body.
    """
    if text.startswith('﻿'):
        text = text[1:]
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip('\r\n') != DELIMITER:
        return None, text, False
    for i in range(1, len(lines)):
        if lines[i].rstrip('\r\n') == DELIMITER:
            return ''.join(lines[1:i]), ''.join(lines[i + 1 :]), False
    return None, text, True


# --------------------------------------------------------------------------- blocks

_KEY_LINE = re.compile(r"""^(?:"((?:[^"\\]|\\.)*)"|'((?:[^']|'')*)'|([^\s#'"\-?:{\[][^:#]*?))\s*:(?:\s|$)""")


@dataclass
class _Block:
    key: str | None  # None for leading comments or blank lines
    lines: list[str]


def _top_level_blocks(text: str) -> list[_Block]:
    """Groups frontmatter lines by top-level key.

    A block starts at a line in column 0 that holds a key. Indented lines, list items
    in column 0 (``- a`` under ``tags:``), comments and blank lines belong to the block
    before them.
    """
    blocks: list[_Block] = []
    for line in text.splitlines(keepends=True):
        match = _KEY_LINE.match(line) if line[:1] not in (' ', '\t', '#', '-', '\r', '\n', '') else None
        if match:
            double, single, plain = match.groups()
            if double is not None:
                key = double.replace('\\"', '"').replace('\\\\', '\\')
            elif single is not None:
                key = single.replace("''", "'")
            else:
                key = plain.strip()
            blocks.append(_Block(key, [line]))
        elif blocks:
            blocks[-1].lines.append(line)
        else:
            blocks.append(_Block(None, [line]))
    return blocks


# --------------------------------------------------------------------------- document


class Document:
    """A Markdown file with optional OKF frontmatter.

    ``data`` is the parsed mapping. Change it through ``set``/``delete`` (or assign
    to ``data`` and call ``dumps``): ``dumps`` keeps every untouched top-level entry
    byte for byte, including comments, key order and unknown keys (§4.1).
    """

    def __init__(
        self,
        data: dict | None = None,
        body: str = '',
        *,
        _raw: str | None = None,
        _original: dict | None = None,
    ):
        self.data: dict = data if data is not None else {}
        self.body = body
        self._raw = _raw
        self._original = _original if _original is not None else {}
        self.has_frontmatter = _raw is not None or data is not None
        self.duplicate_keys: list[str] = []
        self.custom_tags: list[str] = []
        self.error: str | None = None
        self.unterminated = False

    # -- parsing

    @classmethod
    def parse(cls, text: str) -> Document:
        """Parses a file. Never raises: problems are recorded in ``error``.

        A document whose frontmatter does not parse as a mapping keeps its text as
        body, has ``error`` set and an empty ``data``.
        """
        raw, body, unterminated = split(text)
        if raw is None:
            doc = cls(None, body)
            doc.has_frontmatter = False
            doc.unterminated = unterminated
            if unterminated:
                doc.error = 'frontmatter is not terminated by a line "---"'
            return doc
        try:
            result = load_yaml(raw)
        except FrontmatterError as e:
            doc = cls(None, body, _raw=raw)
            doc.error = str(e)
            return doc
        data = result.data
        if data is None:
            data = {}
        if not isinstance(data, dict):
            doc = cls(None, body, _raw=raw)
            doc.error = f'frontmatter is a {type(data).__name__}, not a mapping'
            return doc
        data = {str(k) if not isinstance(k, str) else k: v for k, v in data.items()}
        doc = cls(data, body, _raw=raw, _original=copy.deepcopy(data))
        doc.duplicate_keys = result.duplicate_keys
        doc.custom_tags = result.custom_tags
        return doc

    # -- editing

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.has_frontmatter = True

    def delete(self, key: str) -> None:
        self.data.pop(key, None)

    def update(self, values: dict) -> None:
        """Sets several keys. A value of ``None`` removes the key (§11.2: null equals absent)."""
        for key, value in values.items():
            if value is None:
                self.delete(key)
            else:
                self.set(key, value)

    # -- writing

    def frontmatter_text(self) -> str:
        """The frontmatter between the delimiters, rewritten with the smallest diff."""
        if self._raw is None or self.error:
            return ''.join(dump_value(k, v) for k, v in self.data.items())

        blocks = _top_level_blocks(self._raw)
        out: list[str] = []
        written: set[str] = set()
        for block in blocks:
            key = block.key
            if key is None:
                out.extend(block.lines)
                continue
            if key in written:
                continue  # a duplicate key: keep only the first block
            if key not in self.data:
                # Removed: drop the entry but keep trailing comments/blank lines.
                out.extend(_trailing_trivia(block.lines))
                continue
            written.add(key)
            if key in self._original and self._original[key] == self.data[key]:
                out.extend(block.lines)
            else:
                out.append(dump_value(key, self.data[key]))
                out.extend(_trailing_trivia(block.lines))
        if out and not out[-1].endswith('\n'):
            out[-1] += '\n'
        for key, value in self.data.items():
            if key not in written and not any(b.key == key for b in blocks):
                out.append(dump_value(key, value))
        return ''.join(out)

    def dumps(self) -> str:
        """The whole file. Without frontmatter data the body is returned unchanged."""
        if not self.has_frontmatter or (not self.data and self._raw is None):
            return self.body
        fm = self.frontmatter_text()
        if fm and not fm.endswith('\n'):
            fm += '\n'
        return f'{DELIMITER}\n{fm}{DELIMITER}\n{self.body}'


def _trailing_trivia(lines: list[str]) -> list[str]:
    """Comment and blank lines at column 0 at the end of a block (they belong to no value)."""
    trivia: list[str] = []
    for line in reversed(lines[1:]):
        if line.strip() == '' or line.startswith('#'):
            trivia.insert(0, line)
        else:
            break
    return trivia
