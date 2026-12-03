"""Reading and validating whole OKF bundles (fork:notes-graph).

A ``Bundle`` is built from a mapping of bundle-relative POSIX paths to file contents,
so it works for a ZIP upload, a directory or files generated in memory alike. It
classifies files (§3.2), resolves links and path fields (§6), builds the bundle graph
(§6.4) and checks conformance (§11) plus the warnings that validators SHOULD give.
"""

from __future__ import annotations

import datetime as dt
import posixpath
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from open_webui.notes_graph.okf import model
from open_webui.notes_graph.okf.frontmatter import Document
from open_webui.notes_graph.okf.markdown import footnote_labels, links, parse_log
from open_webui.notes_graph.okf.paths import Resolved, is_hidden, is_reserved, resolve

__all__ = ['Bundle', 'Concept', 'Edge', 'Issue', 'path_fields']

ERROR = 'error'
WARNING = 'warning'
INFO = 'info'


@dataclass(frozen=True)
class Issue:
    severity: str  # error (not conformant) | warning | info
    path: str
    code: str
    message: str


@dataclass
class Concept:
    path: str
    document: Document

    @property
    def id(self) -> str:
        return self.path[:-3]

    @property
    def frontmatter(self) -> dict:
        return self.document.data

    @property
    def body(self) -> str:
        return self.document.body

    @property
    def type(self) -> str:
        return str(self.frontmatter.get('type'))

    @property
    def title(self) -> str:
        title = self.frontmatter.get('title')
        if model.is_absent(title):
            return posixpath.basename(self.id).replace('-', ' ').replace('_', ' ')
        return str(title)


@dataclass(frozen=True)
class Edge:
    source: str  # concept path
    target: str  # concept path
    kind: str  # 'link' or the name of the path field
    fragment: str | None = None


def path_fields(fm: dict) -> list[tuple[str, object]]:
    """(field name, value) for each path field of §6.2 present in ``fm``."""
    found: list[tuple[str, object]] = []
    for key in ('resource', 'computation', 'superseded_by'):
        if not model.is_absent(fm.get(key)):
            found.append((key, fm[key]))
    for source in model.sources(fm):
        found.append(('sources.resource', source['resource']))
    for key in ('executor', 'attester'):
        value = fm.get(key)
        if isinstance(value, dict) and not model.is_absent(value.get('resource')):
            found.append((f'{key}.resource', value['resource']))
    return found


@dataclass
class Bundle:
    files: dict[str, bytes]
    concepts: dict[str, Concept] = field(default_factory=dict)
    documents: dict[str, Document] = field(default_factory=dict)  # every parsed .md, reserved included
    other_markdown: list[str] = field(default_factory=list)  # .md without type: not concepts
    assets: list[str] = field(default_factory=list)
    indexes: list[str] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)  # hidden paths
    decode_errors: list[str] = field(default_factory=list)

    # -- construction

    @classmethod
    def from_files(cls, files: Mapping[str, bytes | str]) -> Bundle:
        normalized: dict[str, bytes] = {}
        for path, content in files.items():
            clean = posixpath.normpath(path.replace('\\', '/')).lstrip('/')
            if clean in ('', '.') or clean.startswith('../'):
                continue
            normalized[clean] = content.encode('utf-8') if isinstance(content, str) else content
        bundle = cls(normalized)
        bundle._classify()
        return bundle

    def _classify(self) -> None:
        for path in sorted(self.files):
            if is_hidden(path):
                self.ignored.append(path)
                continue
            if not path.endswith('.md'):
                self.assets.append(path)
                continue
            try:
                text = self.files[path].decode('utf-8')
            except UnicodeDecodeError:
                self.decode_errors.append(path)
                continue
            doc = Document.parse(text)
            self.documents[path] = doc
            if is_reserved(path):
                (self.indexes if path.endswith('index.md') else self.logs).append(path)
                continue
            if not doc.error and not model.is_absent(doc.data.get('type')):
                self.concepts[path] = Concept(path, doc)
            else:
                self.other_markdown.append(path)

    # -- bundle metadata

    @property
    def metadata(self) -> dict:
        """Frontmatter of the bundle-root ``index.md`` (§8.1)."""
        doc = self.documents.get('index.md')
        return doc.data if doc is not None and not doc.error else {}

    @property
    def okf_version(self) -> str | None:
        value = self.metadata.get('okf_version')
        return None if model.is_absent(value) else str(value)

    @property
    def legacy(self) -> bool:
        """True for bundles that declare v0.2 or earlier or no version (§12.1 fallbacks)."""
        version = self.okf_version
        if version is None:
            return True
        try:
            major, minor = (int(p) for p in version.split('.')[:2])
        except ValueError:
            return False
        return (major, minor) <= (0, 2)

    # -- resolution

    def exists(self, path: str) -> bool:
        return path in self.files and not is_hidden(path)

    def is_dir(self, path: str) -> bool:
        prefix = path.rstrip('/') + '/' if path else ''
        return any(p.startswith(prefix) for p in self.files)

    def resolve(self, value, from_file: str, *, path_field: bool = False) -> Resolved:
        """Resolves like §6; for path fields applies the v0.2 root fallback of §6.2."""
        resolved = resolve(value, from_file)
        if (
            path_field
            and self.legacy
            and resolved.kind in ('bundle', 'external')
            and not str(value).strip().startswith('/')
            and not (resolved.in_bundle and self.exists(resolved.path))
        ):
            fallback = resolve(value, from_file, from_root=True)
            if fallback.in_bundle and self.exists(fallback.path):
                return fallback
        return resolved

    def concept_at(self, resolved: Resolved) -> str | None:
        """The concept path a resolved value refers to, if any (§6.1)."""
        if not resolved.in_bundle or resolved.is_dir:
            return None
        return resolved.path if resolved.path in self.concepts else None

    # -- graph

    def edges(self) -> list[Edge]:
        result: list[Edge] = []
        for path, concept in self.concepts.items():
            for link in links(concept.body):
                resolved = self.resolve(link.target, path)
                target = self.concept_at(resolved)
                if target:
                    result.append(Edge(path, target, 'link', resolved.fragment))
            for name, value in path_fields(concept.frontmatter):
                resolved = self.resolve(value, path, path_field=True)
                target = self.concept_at(resolved)
                if target:
                    result.append(Edge(path, target, name, resolved.fragment))
        return result

    # -- validation

    def validate(self, now: dt.datetime | None = None) -> list[Issue]:  # noqa: C901
        issues: list[Issue] = []
        add = lambda sev, path, code, msg: issues.append(Issue(sev, path, code, msg))  # noqa: E731

        for path in self.decode_errors:
            add(ERROR, path, 'not-utf8', 'Markdown file is not valid UTF-8')

        for path, doc in self.documents.items():
            if doc.error:
                add(ERROR, path, 'frontmatter-invalid', doc.error)
            for key in sorted(set(doc.duplicate_keys)):
                add(WARNING, path, 'duplicate-key', f'duplicate frontmatter key {key!r}')
            for tag in sorted(set(doc.custom_tags)):
                add(WARNING, path, 'custom-yaml-tag', f'custom YAML tag {tag!r}')

        for path in self.indexes:
            doc = self.documents[path]
            if path != 'index.md' and doc.has_frontmatter:
                add(ERROR, path, 'index-frontmatter', 'only the bundle-root index.md may have frontmatter')
        if 'index.md' not in self.documents:
            add(INFO, 'index.md', 'no-root-index', 'no bundle-root index.md declaring okf_version')
        elif self.okf_version is None:
            add(INFO, 'index.md', 'no-okf-version', 'bundle-root index.md does not declare okf_version')

        for path in self.logs:
            doc = self.documents[path]
            if doc.has_frontmatter:
                add(ERROR, path, 'log-frontmatter', 'log.md must not have frontmatter')
            _, problems = parse_log(doc.body if doc.has_frontmatter else self.files[path].decode('utf-8'))
            for problem in problems:
                add(ERROR, path, 'log-date', problem)

        for path in self.other_markdown:
            if not self.documents[path].error:
                add(WARNING, path, 'not-a-concept', 'Markdown file without frontmatter "type" is not a concept')

        for path, concept in self.concepts.items():
            issues.extend(self._validate_concept(path, concept, now))
        return issues

    def _validate_concept(self, path: str, concept: Concept, now: dt.datetime | None) -> Iterable[Issue]:  # noqa: C901
        fm = concept.frontmatter
        out: list[Issue] = []
        add = lambda sev, code, msg: out.append(Issue(sev, path, code, msg))  # noqa: E731

        for entry in model.as_list(fm.get('sources')):
            if not isinstance(entry, dict) or model.is_absent(entry.get('resource')):
                add(WARNING, 'source-without-resource', 'sources entry without "resource" is ignored')
            elif not model.is_absent(entry.get('last_modified')):
                self._check_timestamp(entry.get('last_modified'), 'sources[].last_modified', add)
        generated = fm.get('generated')
        if not model.is_absent(generated):
            if not isinstance(generated, dict) or model.is_absent(generated.get('by')):
                add(WARNING, 'generated-without-by', '"generated" without "by"')
            if isinstance(generated, dict) and not model.is_absent(generated.get('at')):
                self._check_timestamp(generated.get('at'), 'generated.at', add)
        for event in model.as_list(fm.get('verified')):
            if not isinstance(event, dict) or model.is_absent(event.get('by')) or model.is_absent(event.get('at')):
                add(WARNING, 'verified-incomplete', 'verification event without "by" and "at" is ignored')
            else:
                self._check_timestamp(event.get('at'), 'verified[].at', add)
        window = fm.get('usage_window')
        if isinstance(window, dict):
            for key in ('from', 'to'):
                if not model.is_absent(window.get(key)):
                    self._check_timestamp(window.get(key), f'usage_window.{key}', add)

        status = model.effective_status(fm)
        if status not in model.STATUSES:
            add(WARNING, 'unknown-status', f'unknown status {status!r}; not treated as current knowledge')
        if not model.is_absent(fm.get('superseded_by')) and status != 'deprecated':
            add(WARNING, 'superseded-not-deprecated', '"superseded_by" only has a meaning with status deprecated')
        if model.staleness(fm, now) == 'malformed':
            add(WARNING, 'stale-after-malformed', f'cannot parse stale_after {fm.get("stale_after")!r}')
        if model.is_absent(fm.get('description')):
            add(INFO, 'no-description', 'no "description" for index files and previews')

        if fm.get('type') == 'Attested Computation' and model.is_absent(fm.get('runtime')):
            add(WARNING, 'computation-without-runtime', 'Attested Computation without "runtime" is not attestable')
        for param in model.as_list(fm.get('parameters')):
            if not isinstance(param, dict) or model.is_absent(param.get('name')) or model.is_absent(param.get('type')):
                add(WARNING, 'parameter-incomplete', 'parameters entry without "name" and "type" is ignored')

        for name, value in path_fields(fm):
            resolved = self.resolve(value, path, path_field=True)
            if resolved.kind == 'external':
                add(WARNING, 'path-outside-bundle', f'{name} {value!r} resolves outside the bundle root')

        for link in links(concept.body):
            resolved = self.resolve(link.target, path)
            if resolved.kind == 'external':
                add(INFO, 'link-outside-bundle', f'link {link.target!r} resolves outside the bundle root')
            elif resolved.in_bundle and not resolved.is_dir and not self.exists(resolved.path):
                add(INFO, 'broken-link', f'link target {link.target!r} is not in the bundle')

        source_ids = {str(s.get('id')) for s in model.sources(fm) if not model.is_absent(s.get('id'))}
        for label in footnote_labels(concept.body):
            if source_ids and label not in source_ids:
                add(INFO, 'footnote-without-source', f'footnote [^{label}] matches no sources[].id')
        return out

    @staticmethod
    def _check_timestamp(value, name: str, add) -> None:
        try:
            model.parse_timestamp(value)
        except model.TimestampError:
            add(WARNING, 'timestamp-malformed', f'{name} {value!r} is not an RFC 3339 date or date-time')

    def is_conformant(self, issues: list[Issue] | None = None) -> bool:
        issues = self.validate() if issues is None else issues
        return not any(i.severity == ERROR for i in issues)
