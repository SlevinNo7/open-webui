// fork:notes-graph – API client for /api/v1/notes-graph
import { WEBUI_API_BASE_URL } from '$lib/constants';

const BASE = `${WEBUI_API_BASE_URL}/notes-graph`;

export type NoteSuggestion = {
	id: string;
	title: string;
	folder_id?: string | null;
	pages: { id: string; title: string }[];
	updated_at: number;
};

export type NoteReference = {
	note_id: string;
	title: string;
	page_id: string;
	page_title?: string | null;
	target_page_id?: string | null;
	target_page_title?: string | null;
	occurrences: number;
	snippet?: string | null;
	updated_at: number;
	// Unlinked mentions only: whether the viewer may turn them into links.
	writable?: boolean;
};

export type GraphNode = {
	id: string;
	type: 'note' | 'ghost';
	title: string;
	folder_id?: string | null;
	own?: boolean;
	tags?: string[];
	updated_at?: number;
	degree: number;
	distance?: number;
};

export type GraphEdge = { source: string; target: string; weight: number };
export type NotesGraph = { nodes: GraphNode[]; edges: GraphEdge[] };

const request = async <T>(
	token: string,
	path: string,
	params: Record<string, string | number | boolean | undefined> = {},
	init: RequestInit = {},
	signal?: AbortSignal
): Promise<T> => {
	const search = new URLSearchParams();
	for (const [key, value] of Object.entries(params)) {
		if (value !== undefined && value !== '') search.set(key, String(value));
	}
	const query = search.toString();
	const res = await fetch(`${BASE}${path}${query ? `?${query}` : ''}`, {
		...init,
		signal,
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		}
	});
	if (!res.ok) {
		const error = await res.json().catch(() => ({}));
		throw error?.detail ?? `${res.status} ${res.statusText}`;
	}
	return res.json();
};

export const suggestNotes = (token: string, q: string, limit = 20, signal?: AbortSignal) =>
	request<NoteSuggestion[]>(token, '/suggest', { q, limit }, {}, signal);

export const getNoteBacklinks = (token: string, id: string) =>
	request<NoteReference[]>(token, `/notes/${encodeURIComponent(id)}/backlinks`);

export const getNoteMentions = (token: string, id: string, limit = 50) =>
	request<NoteReference[]>(token, `/notes/${encodeURIComponent(id)}/mentions`, { limit });

// Turns the mentions of note `id` in one page of another note into [[wikilinks]].
export const linkNoteMentions = (token: string, id: string, sourceNoteId: string, pageId: string) =>
	request<{ status: string; linked: number }>(
		token,
		`/notes/${encodeURIComponent(id)}/mentions/link`,
		{},
		{ method: 'POST', body: JSON.stringify({ source_note_id: sourceNoteId, page_id: pageId }) }
	);

export const getNotesGraph = (token: string, includeUnresolved = true) =>
	request<NotesGraph>(token, '/graph', { include_unresolved: includeUnresolved });

export const getLocalNotesGraph = (
	token: string,
	id: string,
	depth = 1,
	includeUnresolved = true
) =>
	request<NotesGraph>(token, `/notes/${encodeURIComponent(id)}/graph`, {
		depth,
		include_unresolved: includeUnresolved
	});

export const reindexNotesGraph = (token: string) =>
	request<{ status: string; notes: number }>(token, '/reindex', {}, { method: 'POST' });

// OKF properties of a note in a wiki (property bar in the note editor)

export type WikiConceptSource = { resource: string; title?: string; accessed?: string };

export type WikiConcept = {
	note_id: string;
	wiki_id: string;
	path: string;
	type?: string | null;
	description?: string | null;
	status?: string | null;
	superseded_by?: string | null;
	resource?: string | null;
	/** Epoch seconds. */
	stale_after?: number | null;
	generated?: { by?: string; at?: string } | null;
	verified?: { by?: string; at?: string }[] | { by?: string; at?: string } | null;
	sources?: WikiConceptSource[] | null;
	updated_at: number;
};

export type TrustTier = 'unverified' | 'machine-confirmed' | 'human-reviewed';

export type NoteConceptInfo =
	| { wiki: null }
	| {
			/** `types`: the wiki's page types (config.types), suggested in the property bar. */
			wiki: { id: string; name: string; types?: string[] };
			concept: WikiConcept | null;
			trust_tier: TrustTier;
			staleness: 'fresh' | 'stale' | 'malformed' | null;
			effective_status: string;
			last_verified: { by: string; at: string } | null;
			can_write: boolean;
			/** Display names of `human:<user id>` actors. */
			actor_names?: Record<string, string>;
	  };

export type NoteConceptUpdate = Partial<{
	type: string | null;
	description: string | null;
	status: string | null;
	stale_after: number | null;
	sources: WikiConceptSource[] | null;
}>;

export const getNoteConcept = (token: string, id: string, signal?: AbortSignal) =>
	request<NoteConceptInfo>(token, `/notes/${encodeURIComponent(id)}/concept`, {}, {}, signal);

export const updateNoteConcept = (token: string, id: string, changes: NoteConceptUpdate) =>
	request<NoteConceptInfo>(
		token,
		`/notes/${encodeURIComponent(id)}/concept`,
		{},
		{ method: 'POST', body: JSON.stringify(changes) }
	);

export const verifyNoteConcept = (token: string, id: string) =>
	request<NoteConceptInfo>(
		token,
		`/notes/${encodeURIComponent(id)}/concept/verify`,
		{},
		{ method: 'POST' }
	);
