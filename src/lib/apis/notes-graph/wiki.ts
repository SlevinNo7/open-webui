// fork:notes-graph – API client for the LLM wiki (/api/v1/notes-graph/wiki)
import { WEBUI_API_BASE_URL } from '$lib/constants';

export type WikiAutonomy = 'suggest' | 'draft' | 'autonomous';
export type WikiLintSchedule = 'off' | 'daily' | 'weekly';

export type WikiExportOptions = {
	include_drafts: boolean;
	include_deprecated: boolean;
	include_references: boolean;
	link_style: 'relative' | 'root';
};

export type WikiConfig = {
	description: string;
	license: string | null;
	model: string | null;
	instructions: string;
	types: string[];
	knowledge_ids: string[];
	allow_url_ingest: boolean;
	allow_chat_ingest: boolean;
	autonomy: WikiAutonomy;
	lint_schedule: WikiLintSchedule;
	lint_with_ai: boolean;
	okf_version: '0.3';
	actor_naming: 'username' | 'pseudonym';
	stale_after_days: number | null;
	export: WikiExportOptions;
	[key: string]: unknown;
};

// A key set to null goes back to its default.
export type WikiConfigPatch = {
	[K in keyof Omit<WikiConfig, 'export'>]?: WikiConfig[K] | null;
} & { export?: { [K in keyof WikiExportOptions]?: WikiExportOptions[K] | null } | null };

export type Wiki = {
	id: string;
	user_id: string;
	root_folder_id: string;
	folder_name: string | null;
	name: string;
	// config.model is null when the wiki uses the admin's default model.
	config: WikiConfig;
	// The model the wiki runs with.
	model: string | null;
	permission: 'read' | 'write';
	created_at: number;
	updated_at: number;
};

export type WikiUserConfig = {
	enabled: boolean;
	available: boolean;
	allowed_models: string[];
	default_model: string | null;
	allow_url_ingest: boolean;
	allow_schedules: boolean;
	defaults: WikiConfig;
};

export type WikiGlobalSettings = {
	enabled: boolean;
	access: 'all' | 'groups';
	group_ids: string[];
	allowed_models: string[];
	default_model: string | null;
	max_steps: number;
	max_tokens: number;
	max_pages_per_ingest: number;
	max_source_mb: number;
	max_concurrent_jobs: number;
	allow_schedules: boolean;
	min_schedule_interval_hours: number;
	allow_url_ingest: boolean;
};

const request = async <T>(
	token: string,
	path: string,
	options: { method?: string; body?: unknown; signal?: AbortSignal } = {}
): Promise<T> => {
	const res = await fetch(`${WEBUI_API_BASE_URL}/notes-graph/wiki${path}`, {
		method: options.method ?? 'GET',
		signal: options.signal,
		headers: {
			Accept: 'application/json',
			'Content-Type': 'application/json',
			authorization: `Bearer ${token}`
		},
		body: options.body === undefined ? undefined : JSON.stringify(options.body)
	});
	if (!res.ok) {
		const error = await res.json().catch(() => ({}));
		const detail = error?.detail;
		if (Array.isArray(detail)) {
			// FastAPI validation errors
			throw detail.map((item) => item?.msg ?? `${item}`).join('; ');
		}
		throw detail ?? `${res.status} ${res.statusText}`;
	}
	return res.json();
};

export const getWikiUserConfig = (token: string) => request<WikiUserConfig>(token, '/config');

export const getWikis = (token: string, signal?: AbortSignal) =>
	request<Wiki[]>(token, '/', { signal });

export const getWikiById = (token: string, id: string) =>
	request<Wiki>(token, `/${encodeURIComponent(id)}`);

/** The wiki the folder belongs to (as root or subfolder), or null. */
export const getWikiByFolder = (token: string, folderId: string) =>
	request<Wiki | null>(token, `/folder/${encodeURIComponent(folderId)}`);

export const createWiki = (
	token: string,
	folderId: string,
	name?: string | null,
	config?: WikiConfigPatch
) =>
	request<Wiki>(token, '/create', {
		method: 'POST',
		body: { folder_id: folderId, ...(name ? { name } : {}), ...(config ? { config } : {}) }
	});

export const updateWiki = (
	token: string,
	id: string,
	form: { name?: string; config?: WikiConfigPatch }
) => request<Wiki>(token, `/${encodeURIComponent(id)}/update`, { method: 'POST', body: form });

export const deleteWiki = (token: string, id: string) =>
	request<{ status: boolean }>(token, `/${encodeURIComponent(id)}/delete`, { method: 'DELETE' });

export const getWikiSettings = (token: string) => request<WikiGlobalSettings>(token, '/settings');

export const updateWikiSettings = (token: string, settings: Partial<WikiGlobalSettings>) =>
	request<WikiGlobalSettings>(token, '/settings', { method: 'POST', body: settings });
