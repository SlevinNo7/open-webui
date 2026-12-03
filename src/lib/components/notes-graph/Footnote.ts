// fork:notes-graph – Markdown footnotes (`[^key]`, `[^key]: text`) in the notes editor.
//
// The wiki agent cites its sources with footnotes. TipTap has no footnote node, so the
// markers turned into plain text and Turndown wrote `key` instead of `[^key]` on the next
// save. This inline atom keeps the marker: its HTML text is the original syntax, which the
// editor's Turndown passes through unchanged (escaping is off), and it shows as a superscript.
// A definition (`definition: true`) is the marker at the start of its paragraph, so
// `<p><sup …>[^1]:</sup> Source</p>` becomes `[^1]: Source` again.
import { InputRule, Node, mergeAttributes } from '@tiptap/core';

export const footnoteText = (key: string, definition = false) =>
	`[^${key}]${definition ? ':' : ''}`;

export const Footnote = Node.create({
	name: 'footnote',
	group: 'inline',
	inline: true,
	atom: true,
	selectable: true,

	addAttributes() {
		return {
			key: {
				default: '',
				parseHTML: (element: HTMLElement) => element.getAttribute('data-key') || '',
				renderHTML: (attrs: Record<string, any>) => ({ 'data-key': attrs.key })
			},
			definition: {
				default: false,
				parseHTML: (element: HTMLElement) => element.getAttribute('data-definition') === 'true',
				renderHTML: (attrs: Record<string, any>) =>
					attrs.definition ? { 'data-definition': 'true' } : {}
			}
		};
	},

	parseHTML() {
		return [{ tag: 'sup[data-type="footnote"]' }];
	},

	renderHTML({ node, HTMLAttributes }) {
		return [
			'sup',
			mergeAttributes({ 'data-type': 'footnote', class: 'footnote' }, HTMLAttributes),
			footnoteText(node.attrs.key, node.attrs.definition)
		];
	},

	renderText({ node }) {
		return footnoteText(node.attrs.key, node.attrs.definition);
	},

	addNodeView() {
		return ({ node }) => {
			const dom = document.createElement('sup');
			dom.setAttribute('data-type', 'footnote');
			dom.setAttribute('contenteditable', 'false');
			dom.className = node.attrs.definition
				? 'footnote-definition font-medium text-gray-500 dark:text-gray-400'
				: 'footnote-ref text-blue-600 dark:text-blue-400';
			dom.textContent = node.attrs.definition ? `${node.attrs.key}:` : node.attrs.key;
			dom.title = footnoteText(node.attrs.key, node.attrs.definition);
			return { dom };
		};
	},

	addInputRules() {
		// `[^1]` typed inside a paragraph becomes a marker; `[^1]:` at its start a definition.
		// (A marker typed at the very start waits for a possible `:`.)
		const rule = (find: RegExp, definition: boolean) =>
			new InputRule({
				find,
				handler: ({ state, range, match }) => {
					const atStart = state.doc.resolve(range.from).parentOffset === 0;
					if (atStart !== definition) return null;
					state.tr.replaceWith(
						range.from,
						range.to,
						this.type.create({ key: match[1], definition })
					);
				}
			});
		return [rule(/\[\^([^\]\s^]+)\]:$/, true), rule(/\[\^([^\]\s^]+)\]$/, false)];
	}
});
