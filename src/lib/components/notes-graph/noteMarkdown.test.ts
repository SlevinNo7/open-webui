// fork:notes-graph
import { describe, expect, it } from 'vitest';
// @ts-ignore – turndown ships no types (same as in RichTextInput)
import TurndownService from 'turndown';

import { noteMarkdownToHtml } from './noteMarkdown';

// The editor's Turndown (RichTextInput) has escaping switched off; the nodes' HTML text
// is their Markdown syntax. This mirrors the relevant part for an md → html → md check.
const turndown = new TurndownService({ headingStyle: 'atx', codeBlockStyle: 'fenced' });
turndown.escape = (s: string) => s;
turndown.addRule('p', { filter: 'p', replacement: (content: string) => '\n' + content + '\n' });
const roundtrip = (md: string) => turndown.turndown(noteMarkdownToHtml(md)).trim();

const AI_PAGE = `# Sauerteig

Ein Sauerteig braucht [[Anstellgut]] und Zeit[^1]. Siehe auch [[Roggenbrot#Rezept|das Rezept]].

[^1]: Quelle: Brotbuch, S. 12
[^quelle-2]: Zweite Quelle`;

describe('noteMarkdownToHtml', () => {
	it('turns [[wikilinks]] into wikilink spans', () => {
		const html = noteMarkdownToHtml('Siehe [[Roggenbrot#Rezept|das Rezept]] und [[A & B]].');
		expect(html).toContain(
			'<span data-type="wikilink" data-title="Roggenbrot" data-page-title="Rezept" data-alias="das Rezept">[[Roggenbrot#Rezept|das Rezept]]</span>'
		);
		expect(html).toContain('data-title="A &amp; B">[[A &amp; B]]</span>');
	});

	it('turns footnote references and definitions into footnote markers', () => {
		const html = noteMarkdownToHtml(AI_PAGE);
		expect(html).toContain('Zeit<sup data-type="footnote" data-key="1">[^1]</sup>.');
		expect(html).toContain(
			'<p><sup data-type="footnote" data-key="1" data-definition="true">[^1]:</sup> Quelle: Brotbuch, S. 12</p>'
		);
		expect(html).toContain('data-key="quelle-2" data-definition="true"');
	});

	it('does not touch code', () => {
		const html = noteMarkdownToHtml('`[[Kein Link]]` und\n\n```\n[^1]: x\n```');
		expect(html).not.toContain('data-type');
		expect(html).toContain('[[Kein Link]]');
	});

	it('keeps task lists in the form TipTap parses', () => {
		expect(noteMarkdownToHtml('- [x] fertig\n- [ ] offen')).toContain(
			'<li data-type="taskItem" data-checked="true">'
		);
	});

	it('survives the editor roundtrip md → html → md', () => {
		const md = roundtrip(AI_PAGE);
		expect(md).toContain('Ein Sauerteig braucht [[Anstellgut]] und Zeit[^1].');
		expect(md).toContain('[[Roggenbrot#Rezept|das Rezept]]');
		expect(md).toContain('[^1]: Quelle: Brotbuch, S. 12');
		expect(md).toContain('[^quelle-2]: Zweite Quelle');
	});

	it('returns an empty string for empty content', () => {
		expect(noteMarkdownToHtml('')).toBe('');
		expect(noteMarkdownToHtml(null)).toBe('');
	});
});
