// fork:notes-graph – API client for wikis in the chat (# picker, "Add to wiki")
import { WEBUI_API_BASE_URL } from '$lib/constants';

const BASE = `${WEBUI_API_BASE_URL}/notes-graph/wiki`;

export type ChatWiki = {
	id: string;
	name: string;
	folder_name?: string | null;
	permission: 'read' | 'write';
};

export type ChatIngestResult = {
	status: 'started' | 'unchanged';
	source?: { id: string; title?: string | null } | null;
	job?: { id: string; status: string } | null;
};

const call = async <T>(
	token: string,
	path: string,
	init: RequestInit = {},
	signal?: AbortSignal
) => {
	const res = await fetch(`${BASE}${path}`, {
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
	return (await res.json()) as T;
};

/** Wikis whose root folder the user may read; throws if wikis are off or not allowed. */
export const getChatWikis = (token: string, signal?: AbortSignal) =>
	call<ChatWiki[]>(token, '/', {}, signal);

/** Starts an ingest with the chat up to `messageId` as the source (endpoint of the ingest step). */
export const ingestChat = (
	token: string,
	wikiId: string,
	chatId: string,
	messageId?: string | null,
	force = false
) =>
	call<ChatIngestResult>(token, `/${encodeURIComponent(wikiId)}/sources`, {
		method: 'POST',
		body: JSON.stringify({ kind: 'chat', chat_id: chatId, message_id: messageId ?? null, force })
	});
