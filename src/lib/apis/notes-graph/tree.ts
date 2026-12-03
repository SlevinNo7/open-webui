// fork:notes-graph – API client for the notes folder tree (/api/v1/notes-graph/tree)
import { WEBUI_API_BASE_URL } from '$lib/constants';

export type TreeFolder = {
	id: string;
	parent_id: string | null;
	name: string;
	icon?: string | null;
	own: boolean;
	write: boolean;
};

export type TreeNote = {
	id: string;
	title: string;
	folder_id: string | null;
	own: boolean;
	updated_at: number;
};

export type NotesTree = { folders: TreeFolder[]; notes: TreeNote[]; truncated: boolean };

export const getNotesTree = async (token: string, signal?: AbortSignal): Promise<NotesTree> => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/notes-graph/tree`, {
		signal,
		headers: { Accept: 'application/json', authorization: `Bearer ${token}` }
	});
	if (!res.ok) {
		const error = await res.json().catch(() => ({}));
		throw error?.detail ?? `${res.status} ${res.statusText}`;
	}
	return res.json();
};
