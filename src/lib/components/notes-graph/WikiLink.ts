// fork:notes-graph – [[Wikilinks]] for the notes editor.
//
// A wikiLink node is an inline atom with the attributes the backend indexes
// (noteId, pageId, title, pageTitle, alias). Its HTML text is `[[Title#Page|Alias]]`,
// so the Markdown that RichTextInput derives via Turndown keeps the plain syntax.
import { InputRule, Node, mergeAttributes, type Editor } from '@tiptap/core';
import { PluginKey } from '@tiptap/pm/state';
import Suggestion from '@tiptap/suggestion';

import { getSuggestionRenderer } from '$lib/components/common/RichTextInput/suggestions';
import { createNewNote } from '$lib/apis/notes';
import { suggestNotes, type NoteSuggestion } from '$lib/apis/notes-graph';
import WikiLinkSuggestionList from './WikiLinkSuggestionList.svelte';
import { InlineTags } from './InlineTags';

export type WikiLinkAttributes = {
	noteId: string | null;
	pageId: string | null;
	title: string;
	pageTitle: string | null;
	alias: string | null;
};

export type WikiLinkItem =
	| {
			kind: 'note';
			note: NoteSuggestion;
			page?: { id: string; title: string } | null;
			alias?: string | null;
	  }
	| { kind: 'create'; title: string; alias?: string | null };

export type WikiLinkOptions = {
	i18n: any;
	onOpen: (noteId: string, pageId: string | null) => void;
};

export const wikiLinkText = (attrs: Partial<WikiLinkAttributes>) =>
	`[[${attrs.title ?? ''}${attrs.pageTitle ? `#${attrs.pageTitle}` : ''}${
		attrs.alias ? `|${attrs.alias}` : ''
	}]]`;

const displayText = (attrs: Partial<WikiLinkAttributes>) =>
	attrs.alias || (attrs.pageTitle ? `${attrs.title} › ${attrs.pageTitle}` : attrs.title) || '';

// Parses the text typed after `[[`: `Title#Page|Alias`.
export const parseWikiLinkQuery = (query: string) => {
	const [target, ...aliasParts] = query.split('|');
	const [title, ...pageParts] = target.split('#');
	return {
		title: title.trim(),
		pageTitle: pageParts.length ? pageParts.join('#').trim() : null,
		alias: aliasParts.length ? aliasParts.join('|').trim() || null : null
	};
};

const normalize = (title: string) =>
	title.normalize('NFC').toLocaleLowerCase().split(/\s+/).join(' ').trim();

// One lookup per title and page load, shared by all node views.
const lookups = new Map<string, Promise<NoteSuggestion | null>>();
export const findNoteByTitle = (title: string) => {
	const key = normalize(title);
	if (!lookups.has(key)) {
		lookups.set(
			key,
			suggestNotes(localStorage.token, title, 10)
				.then((notes) => notes.find((note) => normalize(note.title) === key) ?? null)
				.catch(() => null)
		);
	}
	return lookups.get(key)!;
};
export const forgetNoteLookup = (title: string) => lookups.delete(normalize(title));

const setIdForTitle = (editor: Editor, title: string, noteId: string) => {
	const key = normalize(title);
	const { tr } = editor.state;
	let changed = false;
	editor.state.doc.descendants((node, pos) => {
		if (
			node.type.name === 'wikiLink' &&
			!node.attrs.noteId &&
			normalize(node.attrs.title) === key
		) {
			tr.setNodeMarkup(pos, undefined, { ...node.attrs, noteId });
			changed = true;
		}
	});
	if (changed) editor.view.dispatch(tr);
};

export const WikiLink = Node.create<WikiLinkOptions>({
	name: 'wikiLink',
	group: 'inline',
	inline: true,
	atom: true,
	selectable: true,
	draggable: false,

	addOptions() {
		return { i18n: null, onOpen: () => {} };
	},

	// Comes along with wikilinks, so the editor needs no further change for #tag highlighting.
	addExtensions() {
		return [InlineTags];
	},

	addAttributes() {
		const attribute = (name: string, html: string) => ({
			default: null,
			parseHTML: (element: HTMLElement) => element.getAttribute(html) || null,
			renderHTML: (attrs: Record<string, any>) => (attrs[name] ? { [html]: attrs[name] } : {})
		});
		return {
			noteId: attribute('noteId', 'data-note-id'),
			pageId: attribute('pageId', 'data-page-id'),
			title: {
				default: '',
				parseHTML: (element: HTMLElement) => element.getAttribute('data-title') || '',
				renderHTML: (attrs: Record<string, any>) => ({ 'data-title': attrs.title })
			},
			pageTitle: attribute('pageTitle', 'data-page-title'),
			alias: attribute('alias', 'data-alias')
		};
	},

	parseHTML() {
		return [{ tag: 'span[data-type="wikilink"]' }];
	},

	renderHTML({ node, HTMLAttributes }) {
		return [
			'span',
			mergeAttributes({ 'data-type': 'wikilink', class: 'wikilink' }, HTMLAttributes),
			wikiLinkText(node.attrs)
		];
	},

	renderText({ node }) {
		return wikiLinkText(node.attrs);
	},

	addNodeView() {
		return ({ node, editor, getPos }) => {
			const dom = document.createElement('a');
			dom.setAttribute('data-type', 'wikilink');
			dom.setAttribute('contenteditable', 'false');
			let current = node;

			const render = () => {
				const resolved = !!current.attrs.noteId;
				dom.textContent = displayText(current.attrs);
				dom.title = wikiLinkText(current.attrs);
				dom.href = resolved
					? `/notes/${current.attrs.noteId}${current.attrs.pageId ? `?page=${current.attrs.pageId}` : ''}`
					: '#';
				// Inline styles: the editor's prose styles would override utility classes on links.
				dom.className = 'wikilink cursor-pointer';
				dom.style.color = resolved ? '#3b82f6' : '#9ca3af';
				dom.style.textDecoration = 'none';
				dom.style.borderBottom = resolved ? '1px dotted #3b82f6' : '1px dashed #9ca3af';
			};
			render();

			// Typed links carry no id yet: attach it once a readable note with that title is found.
			if (!current.attrs.noteId && current.attrs.title && editor.isEditable) {
				findNoteByTitle(current.attrs.title).then((found) => {
					const pos = typeof getPos === 'function' ? getPos() : null;
					if (!found || pos == null || editor.isDestroyed) return;
					const at = editor.state.doc.nodeAt(pos);
					if (at?.type.name === 'wikiLink' && !at.attrs.noteId) {
						editor.view.dispatch(
							editor.state.tr.setNodeMarkup(pos, undefined, { ...at.attrs, noteId: found.id })
						);
					}
				});
			}

			const open = async (event: MouseEvent) => {
				event.preventDefault();
				event.stopPropagation();
				const { noteId, pageId, title } = current.attrs;
				if (noteId) return this.options.onOpen(noteId, pageId);
				if (!title) return;
				const found = await findNoteByTitle(title);
				if (found) return this.options.onOpen(found.id, null);
				// Obsidian-style: clicking a link to a missing note creates it.
				const created = await createNewNote(localStorage.token, {
					title,
					data: { content: { json: null, html: '', md: '' } }
				}).catch(() => null);
				if (created?.id) {
					forgetNoteLookup(title);
					this.options.onOpen(created.id, null);
				}
			};
			dom.addEventListener('click', open);

			return {
				dom,
				update: (updated) => {
					if (updated.type.name !== 'wikiLink') return false;
					current = updated;
					render();
					return true;
				},
				// The view owns this DOM; ProseMirror must not re-parse our style or text changes.
				ignoreMutation: () => true,
				destroy: () => dom.removeEventListener('click', open)
			};
		};
	},

	addInputRules() {
		return [
			// Typing the closing `]]` turns `[[Title#Page|Alias]]` into a link node, brackets included.
			new InputRule({
				find: /\[\[([^[\]\n|#]+)(?:#([^[\]\n|]*))?(?:\|([^[\]\n]*))?\]\]$/,
				handler: ({ state, range, match }) => {
					const title = match[1]?.trim();
					if (!title) return null;
					state.tr.replaceWith(
						range.from,
						range.to,
						this.type.create({
							title,
							pageTitle: match[2]?.trim() || null,
							alias: match[3]?.trim() || null
						})
					);
				}
			})
		];
	},

	addProseMirrorPlugins() {
		const extension = this;
		return [
			Suggestion<WikiLinkItem>({
				editor: this.editor,
				pluginKey: new PluginKey('wikiLinkSuggestion'),
				char: '[[',
				allowSpaces: true,
				startOfLine: false,
				items: () => [],
				command: ({ editor, range, props: item }) => {
					let attrs: WikiLinkAttributes;
					if (item.kind === 'note') {
						attrs = {
							noteId: item.note.id,
							pageId: item.page?.id ?? null,
							title: item.note.title,
							pageTitle: item.page?.title ?? null,
							alias: item.alias ?? null
						};
					} else {
						attrs = {
							noteId: null,
							pageId: null,
							title: item.title,
							pageTitle: null,
							alias: item.alias ?? null
						};
					}
					editor
						.chain()
						.focus()
						.insertContentAt(range, [
							{ type: extension.name, attrs },
							{ type: 'text', text: ' ' }
						])
						.run();

					if (item.kind === 'create') {
						createNewNote(localStorage.token, {
							title: item.title,
							data: { content: { json: null, html: '', md: '' } }
						})
							.then((created) => {
								if (created?.id && !editor.isDestroyed) {
									forgetNoteLookup(item.title);
									setIdForTitle(editor, item.title, created.id);
								}
							})
							.catch(() => {});
					}
				},
				render: getSuggestionRenderer(WikiLinkSuggestionList, { i18n: this.options.i18n })
			})
		];
	}
});

export default WikiLink;
