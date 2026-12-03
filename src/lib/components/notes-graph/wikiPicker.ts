// fork:notes-graph – wikis as items of the chat's `#` picker.
// Selecting one attaches `{ type: 'wiki', id }` to the chat; the backend then gives the model
// read-only wiki tools (notes_graph/wiki/chat.py) and checks the rights again on every call.
// The id '*' stands for every wiki the user may read (the "wiki tool").
import { getChatWikis, type ChatWiki } from '$lib/apis/notes-graph/wikiChat';
import { notesEnabledForUser } from './chatPicker';

export const ALL_WIKIS = '*';

export type WikiPickerItem = {
	type: 'wiki';
	id: string;
	name: string;
	title: string;
	description: string;
	status: 'processed';
};

const CACHE_MS = 30_000;
let cache: { at: number; wikis: ChatWiki[] } | null = null;

export const clearWikiCache = () => {
	cache = null;
};

/** The user's readable wikis, cached briefly; empty when wikis are off or not allowed. */
export const loadChatWikis = async (signal?: AbortSignal): Promise<ChatWiki[]> => {
	if (!notesEnabledForUser()) return [];
	if (cache && Date.now() - cache.at < CACHE_MS) return cache.wikis;
	const wikis = await getChatWikis(localStorage.token, signal).catch(() => null);
	if (wikis === null) return [];
	cache = { at: Date.now(), wikis };
	return wikis;
};

/** Picker items for the wikis matching `query`, plus "all wikis" when there are several. */
export const wikiPickerItems = (
	wikis: ChatWiki[],
	query: string,
	labels: { all: string; wiki: string }
): WikiPickerItem[] => {
	const q = query.trim().toLowerCase();
	const matches = (text: string) => !q || text.toLowerCase().includes(q);
	const items: WikiPickerItem[] = wikis
		.filter((wiki) => matches(wiki.name) || matches(wiki.folder_name ?? ''))
		.map((wiki) => ({
			type: 'wiki',
			id: wiki.id,
			name: wiki.name,
			title: wiki.name,
			description: labels.wiki,
			status: 'processed'
		}));
	if (wikis.length > 1 && (matches(labels.all) || matches('wiki') || items.length > 1)) {
		items.unshift({
			type: 'wiki',
			id: ALL_WIKIS,
			name: labels.all,
			title: labels.all,
			description: labels.wiki,
			status: 'processed'
		});
	}
	return items;
};

export const searchWikiItems = async (
	query: string,
	labels: { all: string; wiki: string },
	signal?: AbortSignal
) => wikiPickerItems(await loadChatWikis(signal), query, labels);

/** Wikis the user may add sources to ("Add to wiki" under an answer). */
export const writableWikis = async () =>
	(await loadChatWikis()).filter((wiki) => wiki.permission === 'write');
