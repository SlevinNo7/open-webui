// fork:notes-graph – Markdown → HTML for the notes editor.
//
// Notes written by the wiki agent, the OKF import or the API only carry Markdown
// (`content.md`). The upstream editor feeds it through the global `marked`, which knows
// neither `[[Wikilinks]]` nor footnotes: links stayed plain text and footnote markers
// (`[^1]`, `[^1]: …`) lost their syntax as soon as the page was edited.
//
// This module uses its own `Marked` instance (the global one is shared with the chat) and
// turns both into the HTML the editor's nodes parse:
// - `[[Title#Page|Alias]]` → `<span data-type="wikilink" …>[[…]]</span>` (WikiLink.ts)
// - `[^key]` and `[^key]: text` → `<sup data-type="footnote" …>[^key]</sup>` (Footnote.ts)
// Both nodes render their original syntax as text, so Turndown writes it back unchanged.
import { Marked, type TokenizerAndRendererExtension, type Tokens } from 'marked';

import { parseWikiLinkQuery } from './wikiLinkSyntax';

const escapeHtml = (value: string) =>
	value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

const attrs = (values: Record<string, string | null | undefined | boolean>) =>
	Object.entries(values)
		.filter(([, value]) => value !== null && value !== undefined && value !== false)
		.map(([name, value]) => (value === true ? name : `${name}="${escapeHtml(String(value))}"`))
		.join(' ');

const WIKILINK = /^\[\[([^[\]\n]+?)\]\]/;
const FOOTNOTE_REF = /^\[\^([^\]\s^]+)\](?!:)/;
// One definition line plus indented continuation lines.
const FOOTNOTE_DEF = /^\[\^([^\]\s^]+)\]:[ \t]*([^\n]*(?:\n[ \t]{2,}[^\n]+)*)(?:\n|$)/;

export const footnoteHtml = (key: string, definition = false) =>
	`<sup ${attrs({
		'data-type': 'footnote',
		'data-key': key,
		'data-definition': definition ? 'true' : null
	})}>${escapeHtml(`[^${key}]${definition ? ':' : ''}`)}</sup>`;

const wikiLinkExtension: TokenizerAndRendererExtension = {
	name: 'wikiLink',
	level: 'inline',
	start: (src) => {
		const index = src.indexOf('[[');
		return index < 0 ? undefined : index;
	},
	tokenizer(src) {
		const match = WIKILINK.exec(src);
		if (!match) return;
		const parsed = parseWikiLinkQuery(match[1]);
		if (!parsed.title) return;
		return { type: 'wikiLink', raw: match[0], ...parsed };
	},
	renderer(token) {
		const { title, pageTitle, alias } = token as unknown as {
			title: string;
			pageTitle: string | null;
			alias: string | null;
		};
		const text = `[[${title}${pageTitle ? `#${pageTitle}` : ''}${alias ? `|${alias}` : ''}]]`;
		return `<span ${attrs({
			'data-type': 'wikilink',
			'data-title': title,
			'data-page-title': pageTitle,
			'data-alias': alias
		})}>${escapeHtml(text)}</span>`;
	}
};

const footnoteRefExtension: TokenizerAndRendererExtension = {
	name: 'footnoteRef',
	level: 'inline',
	start: (src) => {
		const index = src.indexOf('[^');
		return index < 0 ? undefined : index;
	},
	tokenizer(src) {
		const match = FOOTNOTE_REF.exec(src);
		if (!match) return;
		return { type: 'footnoteRef', raw: match[0], key: match[1] };
	},
	renderer(token) {
		return footnoteHtml((token as unknown as { key: string }).key);
	}
};

const footnoteDefExtension: TokenizerAndRendererExtension = {
	name: 'footnoteDef',
	level: 'block',
	start: (src) => {
		const match = /^\[\^[^\]\s^]+\]:/m.exec(src);
		return match ? match.index : undefined;
	},
	tokenizer(src) {
		const match = FOOTNOTE_DEF.exec(src);
		if (!match) return;
		const text = match[2].replace(/\n[ \t]+/g, ' ').trim();
		const token = {
			type: 'footnoteDef',
			raw: match[0],
			key: match[1],
			text,
			tokens: [] as Tokens.Generic[]
		};
		this.lexer.inline(text, token.tokens);
		return token;
	},
	renderer(token) {
		const body = this.parser.parseInline((token as Tokens.Generic).tokens ?? []);
		return `<p>${footnoteHtml((token as unknown as { key: string }).key, true)}${
			body ? ` ${body}` : ''
		}</p>\n`;
	}
};

const noteMarked = new Marked({
	extensions: [footnoteDefExtension, wikiLinkExtension, footnoteRefExtension],
	// Mirrors RichTextInput: task list items in the form TipTap's taskItem node parses.
	renderer: {
		listitem(text: string, task: boolean, checked: boolean) {
			if (task) {
				return `<li data-type="taskItem" data-checked="${checked ? 'true' : 'false'}">${text}</li>`;
			}
			return `<li>${text}</li>`;
		}
	} as any
});

export const noteMarkdownToHtml = (md: string | null | undefined): string =>
	md ? (noteMarked.parse(md) as string) : '';
