// fork:notes-graph – API client for the OKF import (/api/v1/notes-graph/wiki/import)
import { WEBUI_API_BASE_URL } from '$lib/constants';

export type ConflictAction = 'update' | 'skip' | 'copy';
export type UntypedAction = 'note' | 'skip';

export type ImportItem = {
	path: string;
	kind: 'concept' | 'page' | 'note' | 'asset' | 'index' | 'log' | 'agents' | 'ignored' | 'invalid';
	action: 'create' | ConflictAction;
	title: string | null;
	folder: string;
	concept_path: string | null;
	note_id: string | null;
	page_id: string | null;
	conflict: 'id' | 'path' | null;
	reason: string | null;
	parent: string | null;
};

export type ImportIssue = {
	severity: 'error' | 'warning' | 'info';
	path: string;
	code: string;
	message: string;
};

export type ImportPreview = {
	folder_id: string;
	wiki: { id: string; name: string } | null;
	wiki_name: string;
	new_wiki: boolean;
	okf_version: string | null;
	legacy: boolean;
	metadata: Record<string, unknown>;
	summary: { create: number; update: number; copy: number; skip: number; conflicts: number };
	items: ImportItem[];
	issues: ImportIssue[];
	conformant: boolean;
};

export type ImportResult = {
	created: string[];
	updated: string[];
	skipped: string[];
	failed: { path: string; error: string }[];
	wiki_id: string;
	job_id: string;
	log_entries?: number;
};

export type ImportOptions = {
	folderId: string;
	onConflict: ConflictAction;
	untyped: UntypedAction;
	overrides?: Record<string, ConflictAction>;
	wikiName?: string;
};

const post = async (token: string, path: string, file: File, options: ImportOptions) => {
	const form = new FormData();
	form.append('file', file);
	form.append('folder_id', options.folderId);
	form.append('on_conflict', options.onConflict);
	form.append('untyped', options.untyped);
	if (options.overrides && Object.keys(options.overrides).length) {
		form.append('overrides', JSON.stringify(options.overrides));
	}
	if (options.wikiName) form.append('wiki_name', options.wikiName);
	const res = await fetch(`${WEBUI_API_BASE_URL}/notes-graph/wiki/import${path}`, {
		method: 'POST',
		headers: { Accept: 'application/json', authorization: `Bearer ${token}` },
		body: form
	});
	if (!res.ok) {
		const error = await res.json().catch(() => ({}));
		throw error?.detail ?? `${res.status} ${res.statusText}`;
	}
	return res.json();
};

export const previewWikiImport = (
	token: string,
	file: File,
	options: ImportOptions
): Promise<ImportPreview> => post(token, '/preview', file, options);

export const runWikiImport = (
	token: string,
	file: File,
	options: ImportOptions
): Promise<{ plan: ImportPreview; result: ImportResult }> => post(token, '', file, options);
