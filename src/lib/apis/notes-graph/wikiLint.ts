// fork:notes-graph – wiki lint (step W11): start a check, read the latest report.
import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { WikiJob } from './wikiIngest';

const BASE = `${WEBUI_API_BASE_URL}/notes-graph/wiki`;

export type LintCounts = { error?: number; warning?: number; info?: number };

export type LintJob = WikiJob & {
	result?:
		| (WikiJob['result'] & {
				rules?: { pages?: number; counts?: LintCounts } | null;
				report_page?: { id: string; path?: string } | null;
		  })
		| null;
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

/** Starts a lint job; `ai` null uses the wiki's setting. */
export const startWikiLint = (token: string, wikiId: string, ai: boolean | null = null) =>
	call<LintJob>(token, `/${wikiId}/lint`, { method: 'POST', body: JSON.stringify({ ai }) });

/** The last finished lint job, or null. */
export const getLatestWikiLint = (token: string, wikiId: string) =>
	call<LintJob | null>(token, `/${wikiId}/lint/latest`);

export const getWikiLintJob = (token: string, wikiId: string, jobId: string) =>
	call<LintJob>(token, `/${wikiId}/jobs/${jobId}`);
