// fork:notes-graph – state and helpers of the notes folder tree.
import { derived, writable } from 'svelte/store';
import { config, mobile, user } from '$lib/stores';
import type { TreeFolder, TreeNote } from '$lib/apis/notes-graph/tree';

const read = (key: string) => {
	try {
		return localStorage.getItem(key);
	} catch {
		return null;
	}
};
const write = (key: string, value: string) => {
	try {
		localStorage.setItem(key, value);
	} catch {
		// Private mode or blocked storage: the setting only lasts for this visit.
	}
};

/** Whether the folder tree pane beside the notes list is open (personal preference). */
export const showNotesTree = writable(read('notesTreeOpen') !== 'false');
showNotesTree.subscribe((open) => write('notesTreeOpen', String(open)));

/**
 * The tree follows upstream's folder switch and permission: without folders the server would
 * only return a flat list, which the notes list already is. On phones there is no room for it.
 */
export const notesTreeAvailable = derived(
	[config, user, mobile],
	([$config, $user, $mobile]) =>
		!$mobile &&
		($config?.features as Record<string, unknown> | undefined)?.enable_folders !== false &&
		($user?.role === 'admin' || ($user?.permissions?.features?.folders ?? true))
);

/** Folders the user opened in the tree. */
export const expandedTreeFolders = writable<Set<string>>(
	new Set(JSON.parse(read('notesTreeExpanded') ?? '[]') as string[])
);
expandedTreeFolders.subscribe((ids) => write('notesTreeExpanded', JSON.stringify([...ids])));

export type TreeNode = {
	folder: TreeFolder;
	children: TreeNode[];
	notes: TreeNote[];
	/** Notes in this folder and all folders below it. */
	count: number;
};

const byName = (a: string, b: string) =>
	a.localeCompare(b, undefined, { sensitivity: 'base', numeric: true });

/** Nests folders and their notes; notes without a visible folder end up in `rootNotes`. */
export const buildTree = (folders: TreeFolder[], notes: TreeNote[]) => {
	const nodes = new Map<string, TreeNode>(
		folders.map((folder) => [folder.id, { folder, children: [], notes: [], count: 0 }])
	);
	const roots: TreeNode[] = [];
	for (const node of nodes.values()) {
		const parent = node.folder.parent_id ? nodes.get(node.folder.parent_id) : undefined;
		(parent ? parent.children : roots).push(node);
	}

	const rootNotes: TreeNote[] = [];
	for (const note of notes) {
		const node = note.folder_id ? nodes.get(note.folder_id) : undefined;
		(node ? node.notes : rootNotes).push(note);
	}

	const sortNotes = (list: TreeNote[]) => list.sort((a, b) => byName(a.title || '', b.title || ''));
	const finish = (list: TreeNode[], seen: Set<string>): number => {
		list.sort((a, b) => byName(a.folder.name || '', b.folder.name || ''));
		let total = 0;
		for (const node of list) {
			// The server already breaks parent loops; this only guards against bad input.
			if (seen.has(node.folder.id)) continue;
			seen.add(node.folder.id);
			sortNotes(node.notes);
			node.count = node.notes.length + finish(node.children, seen);
			total += node.count;
		}
		return total;
	};
	finish(roots, new Set());
	sortNotes(rootNotes);
	return { roots, rootNotes };
};

/** Ids of the folders on the way to `folderId`, so a note's folder can be revealed. */
export const ancestorIds = (folders: TreeFolder[], folderId: string | null) => {
	const parents = new Map(folders.map((folder) => [folder.id, folder.parent_id]));
	const ids: string[] = [];
	let current = folderId;
	while (current && parents.has(current) && !ids.includes(current)) {
		ids.push(current);
		current = parents.get(current) ?? null;
	}
	return ids;
};

/** A note dragged from the notes list, the tree or the sidebar. */
export const draggedNoteId = (event: DragEvent): string | null => {
	try {
		const data = JSON.parse(event.dataTransfer?.getData('text/plain') || 'null');
		return data?.type === 'note' && typeof data.id === 'string' ? data.id : null;
	} catch {
		return null;
	}
};
