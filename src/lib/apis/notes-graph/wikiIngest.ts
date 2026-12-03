// fork:notes-graph – API client for adding sources to a wiki (/api/v1/notes-graph/wiki/{id}/sources)
// and following the ingest job they start.
import { WEBUI_API_BASE_URL } from '$lib/constants';

const BASE = `${WEBUI_API_BASE_URL}/notes-graph/wiki`;

export type SourceKind = 'file' | 'knowledge' | 'url' | 'chat' | 'note';

export type WikiSummary = {
	id: string;
	root_folder_id: string;
	name: string;
	permission: 'read' | 'write';
	config: Record<string, unknown>;
};

export type WikiSource = {
	id: string;
	wiki_id: string;
	user_id: string;
	kind: SourceKind;
	ref: string | null;
	title: string | null;
	hash: string | null;
	citation: string;
	ingested_at: number;
};

export type WikiChange = {
	id: string;
	note_id: string;
	action: 'create' | 'update' | 'deprecate' | 'revert';
	/** `pending`/`rejected`: proposals of the autonomy levels 'suggest' and 'draft' (W9). */
	status: 'applied' | 'reverted' | 'pending' | 'rejected';
	after?: { title?: string } | null;
	before?: { title?: string } | null;
};

export type WikiJob = {
	id: string;
	wiki_id: string;
	kind: string;
	status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
	model?: string | null;
	input?: Record<string, unknown> | null;
	result?: {
		stop_reason?: string;
		answer?: string | null;
		steps?: number;
		pages?: string[];
		changes?: string[];
		proposals?: string[];
		error?: string;
	} | null;
	usage?: { total_tokens?: number } | null;
	created_at: number;
	started_at?: number | null;
	finished_at?: number | null;
	changes?: WikiChange[];
};

export type SourceAddForm = {
	kind: SourceKind;
	file_id?: string;
	knowledge_id?: string;
	url?: string;
	chat_id?: string;
	message_id?: string;
	note_id?: string;
	model?: string;
	force?: boolean;
	lang?: string;
};

export type SourceAddResult = {
	status: 'started' | 'unchanged';
	source: WikiSource;
	job: WikiJob | null;
};

const call = async <T>(token: string, path: string, init: RequestInit = {}): Promise<T> => {
	const res = await fetch(`${BASE}${path}`, {
		...init,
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

export const getWikis = (token: string) => call<WikiSummary[]>(token, '/');

export const addWikiSource = (token: string, wikiId: string, form: SourceAddForm) =>
	call<SourceAddResult>(token, `/${wikiId}/sources`, {
		method: 'POST',
		body: JSON.stringify(form)
	});

export const getWikiSources = (token: string, wikiId: string) =>
	call<WikiSource[]>(token, `/${wikiId}/sources`);

export const syncWikiSources = (token: string, wikiId: string, includeExisting = false) =>
	call<{ pending: number }>(token, `/${wikiId}/sources/sync`, {
		method: 'POST',
		body: JSON.stringify({ include_existing: includeExisting })
	});

export const getWikiJob = (token: string, wikiId: string, jobId: string) =>
	call<WikiJob>(token, `/${wikiId}/jobs/${jobId}`);

export const cancelWikiJob = (token: string, wikiId: string, jobId: string) =>
	call<WikiJob>(token, `/${wikiId}/jobs/${jobId}/cancel`, { method: 'POST' });

export const JOB_RUNNING = ['queued', 'running'];
