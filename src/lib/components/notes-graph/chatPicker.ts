// fork:notes-graph – notes as items of the chat's `#` picker.
// Selecting one attaches `{ type: 'note', id }`, the same attachment as the notes
// menu and drag and drop; the backend checks read access again when it is used.
import { get } from 'svelte/store';
import { config, user } from '$lib/stores';
import { suggestNotes } from '$lib/apis/notes-graph';

export const notesEnabledForUser = () => {
	const $config = get(config) as any;
	const $user = get(user) as any;
	return (
		($config?.features?.enable_notes ?? false) &&
		($user?.role === 'admin' || ($user?.permissions?.features?.notes ?? true))
	);
};

export const searchNoteItems = async (query: string, signal?: AbortSignal, limit = 8) => {
	if (!notesEnabledForUser()) return [];
	const notes = await suggestNotes(localStorage.token, query.trim(), limit, signal).catch(() => []);
	return notes.map((note) => ({
		type: 'note',
		id: note.id,
		name: note.title,
		title: note.title,
		description: note.pages.length > 1 ? `${note.pages.length} pages` : '',
		status: 'processed'
	}));
};
