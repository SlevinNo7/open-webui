// fork:notes-graph – highlights #tags in the notes editor.
//
// The server turns #tags into the note's tags when it is saved (notes_graph/inline_tags.py);
// this only marks them in the text, with the same rules: not in code, not after a word
// character, '#', '&' or '/', and not a bare number.
import { Extension } from '@tiptap/core';
import type { Node as ProseMirrorNode } from '@tiptap/pm/model';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

export const INLINE_TAG_PATTERN =
	/(?<![\p{L}\p{N}\p{M}_#&/])#([\p{L}\p{N}\p{M}_][\p{L}\p{N}\p{M}_/-]*)/gu;

const CODE_NODES = new Set(['codeBlock', 'code_block']);

export const findInlineTags = (text: string) => {
	const found: { from: number; to: number; name: string }[] = [];
	for (const match of text.matchAll(INLINE_TAG_PATTERN)) {
		const name = match[1].replace(/[/-]+$/, '');
		if (!name || /^[\d_]+$/.test(name)) continue;
		const from = match.index ?? 0;
		found.push({ from, to: from + 1 + name.length, name });
	}
	return found;
};

const decorate = (doc: ProseMirrorNode) => {
	const decorations: Decoration[] = [];
	doc.descendants((node, pos) => {
		if (CODE_NODES.has(node.type.name)) return false;
		if (!node.isText || node.marks.some((mark) => mark.type.name === 'code')) return;
		for (const tag of findInlineTags(node.text ?? '')) {
			decorations.push(
				Decoration.inline(pos + tag.from, pos + tag.to, {
					class: 'note-inline-tag',
					style: 'color: #8b5cf6;',
					title: tag.name
				})
			);
		}
	});
	return DecorationSet.create(doc, decorations);
};

const key = new PluginKey<DecorationSet>('notesGraphInlineTags');

export const InlineTags = Extension.create({
	name: 'notesGraphInlineTags',

	addProseMirrorPlugins() {
		return [
			new Plugin<DecorationSet>({
				key,
				state: {
					init: (_, state) => decorate(state.doc),
					apply: (tr, previous) => (tr.docChanged ? decorate(tr.doc) : previous)
				},
				props: {
					decorations: (state) => key.getState(state)
				}
			})
		];
	}
});

export default InlineTags;
