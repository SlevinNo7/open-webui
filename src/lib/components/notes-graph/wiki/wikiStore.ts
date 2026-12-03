// fork:notes-graph – the wikis the user may read, by root folder, shared by the folder tree
// and later wiki views. Loading fails quietly (wikis off or not allowed): the map stays empty.
import { writable } from 'svelte/store';

import {
	getWikis,
	getWikiUserConfig,
	type Wiki,
	type WikiUserConfig
} from '$lib/apis/notes-graph/wiki';

export const wikisByFolder = writable<Map<string, Wiki>>(new Map());
export const wikiUserConfig = writable<WikiUserConfig | null>(null);

let pending: Promise<void> | null = null;

export const loadWikis = (token: string): Promise<void> => {
	pending ??= (async () => {
		try {
			const config = await getWikiUserConfig(token);
			wikiUserConfig.set(config);
			const wikis = config.available ? await getWikis(token) : [];
			wikisByFolder.set(new Map(wikis.map((wiki) => [wiki.root_folder_id, wiki])));
		} catch {
			wikisByFolder.set(new Map());
		} finally {
			pending = null;
		}
	})();
	return pending;
};

export const setWikiOfFolder = (folderId: string, wiki: Wiki | null) =>
	wikisByFolder.update((map) => {
		const next = new Map(map);
		if (wiki) next.set(folderId, wiki);
		else next.delete(folderId);
		return next;
	});

/** The root folder of the wiki the folder belongs to, if any (the folder itself or a parent). */
export const wikiRootOf = (
	folderId: string,
	parents: Map<string, string | null>,
	wikis: Map<string, Wiki>
): string | null => {
	const seen = new Set<string>();
	let current: string | null = folderId;
	while (current && !seen.has(current)) {
		if (wikis.has(current)) return current;
		seen.add(current);
		current = parents.get(current) ?? null;
	}
	return null;
};

/** Whether ``ancestorId`` is a parent (at any depth) of ``folderId``. */
export const isAncestorOf = (
	ancestorId: string,
	folderId: string,
	parents: Map<string, string | null>
): boolean => {
	const seen = new Set<string>([folderId]);
	let current = parents.get(folderId) ?? null;
	while (current && !seen.has(current)) {
		if (current === ancestorId) return true;
		seen.add(current);
		current = parents.get(current) ?? null;
	}
	return false;
};
