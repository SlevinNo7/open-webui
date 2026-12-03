// fork:notes-graph – history, diffs, undo and review of wiki changes (step W9)
import { WEBUI_API_BASE_URL } from '$lib/constants';

const BASE = `${WEBUI_API_BASE_URL}/notes-graph/wiki`;

export type ChangeStatus = 'applied' | 'reverted' | 'pending' | 'rejected';
export type Autonomy = 'suggest' | 'draft' | 'autonomous';

export type WikiChangeSummary = {
	id: string;
	job_id: string | null;
	wiki_id: string;
	note_id: string | null;
	action: 'create' | 'update' | 'deprecate' | 'revert';
	status: ChangeStatus;
	actor: string | null;
	created_at: number; // epoch nanoseconds
	title: string | null;
	old_title: string | null;
	path: string | null;
	reviewed: { by: string; at: number; decision: 'accepted' | 'rejected' } | null;
	stats: { added: number; removed: number };
};

export type DiffLine = { op: ' ' | '+' | '-' | '@'; text: string };
export type WikiChangeDetail = WikiChangeSummary & { diff: DiffLine[] };

export type WikiHistory = {
	items: WikiChangeSummary[];
	autonomy: Autonomy;
	can_review: boolean;
	next_skip: number | null;
};

export type NoteWikiHistory = {
	wiki_id: string | null;
	items: WikiChangeSummary[];
	pending: number;
	can_review?: boolean;
};

export type ReviewResult = {
	done: WikiChangeSummary[];
	skipped: { change_id: string; title: string | null; reason: string }[];
};

export type UndoResult = {
	reverted: { change_id: string; revert_id: string }[];
	skipped: { change_id: string; note_id: string; reason: string }[];
};

export class WikiApiError extends Error {
	constructor(
		public status: number,
		message: string
	) {
		super(message);
	}
}

const request = async <T>(
	token: string,
	path: string,
	params: Record<string, string | number | boolean | undefined | null> = {},
	init: RequestInit = {}
): Promise<T> => {
	const search = new URLSearchParams();
	for (const [key, value] of Object.entries(params)) {
		if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
	}
	const query = search.toString();
	const res = await fetch(`${BASE}${path}${query ? `?${query}` : ''}`, {
		...init,
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		}
	});
	if (!res.ok) {
		const error = await res.json().catch(() => ({}));
		throw new WikiApiError(res.status, error?.detail ?? `${res.status} ${res.statusText}`);
	}
	return res.json();
};

const id = encodeURIComponent;

export const getWikiHistory = (
	token: string,
	wikiId: string,
	filter: {
		note_id?: string;
		job_id?: string;
		status?: ChangeStatus;
		skip?: number;
		limit?: number;
	} = {}
) => request<WikiHistory>(token, `/${id(wikiId)}/history`, filter);

export const getNoteWikiHistory = (token: string, noteId: string, limit = 50) =>
	request<NoteWikiHistory>(token, `/notes/${id(noteId)}/history`, { limit });

export const getWikiChange = (token: string, wikiId: string, changeId: string) =>
	request<WikiChangeDetail>(token, `/${id(wikiId)}/changes/${id(changeId)}`);

export const acceptWikiChange = (token: string, wikiId: string, changeId: string, force = false) =>
	request<WikiChangeSummary>(
		token,
		`/${id(wikiId)}/changes/${id(changeId)}/accept`,
		{ force: force || undefined },
		{ method: 'POST' }
	);

export const rejectWikiChange = (token: string, wikiId: string, changeId: string) =>
	request<WikiChangeSummary>(
		token,
		`/${id(wikiId)}/changes/${id(changeId)}/reject`,
		{},
		{ method: 'POST' }
	);

export const reviewWikiChanges = (
	token: string,
	wikiId: string,
	form: { decision: 'accept' | 'reject'; change_ids?: string[]; job_id?: string; force?: boolean }
) =>
	request<ReviewResult>(
		token,
		`/${id(wikiId)}/review`,
		{},
		{ method: 'POST', body: JSON.stringify(form) }
	);

export const undoWikiChange = (token: string, wikiId: string, changeId: string, force = false) =>
	request<unknown>(
		token,
		`/${id(wikiId)}/changes/${id(changeId)}/undo`,
		{ force: force || undefined },
		{ method: 'POST' }
	);

export const undoWikiJob = (token: string, wikiId: string, jobId: string, force = false) =>
	request<UndoResult>(
		token,
		`/${id(wikiId)}/jobs/${id(jobId)}/undo`,
		{ force: force || undefined },
		{ method: 'POST' }
	);

export const getWikiInfo = (token: string, wikiId: string) =>
	request<{ id: string; name: string; root_folder_id: string }>(token, `/${id(wikiId)}`);
