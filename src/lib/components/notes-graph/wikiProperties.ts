// fork:notes-graph – helpers of the OKF property bar of wiki notes.
import type { NoteConceptUpdate, WikiConcept, WikiConceptSource } from '$lib/apis/notes-graph';

export const STATUSES = ['draft', 'stable', 'deprecated'] as const;

/** Types the OKF examples use; any other value is allowed. */
export const COMMON_TYPES = [
	'Concept',
	'Entity',
	'Person',
	'Organization',
	'Event',
	'Guide',
	'Reference'
];

export type PropertiesDraft = {
	type: string;
	description: string;
	status: string;
	/** `YYYY-MM-DD` or '' */
	staleAfter: string;
	sources: { resource: string; title: string }[];
};

/** Epoch seconds → `YYYY-MM-DD` (UTC). */
export const epochToDate = (seconds: number | null | undefined): string =>
	seconds === null || seconds === undefined
		? ''
		: new Date(seconds * 1000).toISOString().slice(0, 10);

/** `YYYY-MM-DD` → epoch seconds at the start of that day (UTC), like an OKF full date. */
export const dateToEpoch = (date: string): number | null => {
	if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
	const ms = Date.parse(`${date}T00:00:00Z`);
	return Number.isNaN(ms) ? null : Math.floor(ms / 1000);
};

const asSources = (value: WikiConcept['sources']): WikiConceptSource[] =>
	Array.isArray(value) ? value : value ? [value as WikiConceptSource] : [];

export const toDraft = (concept: WikiConcept | null): PropertiesDraft => ({
	type: concept?.type ?? '',
	description: concept?.description ?? '',
	status: concept?.status ?? '',
	staleAfter: epochToDate(concept?.stale_after),
	sources: asSources(concept?.sources ?? null).map((s) => ({
		resource: s.resource ?? '',
		title: s.title ?? ''
	}))
});

const cleanSources = (sources: PropertiesDraft['sources']): WikiConceptSource[] =>
	sources
		.map((s) => ({ resource: s.resource.trim(), title: s.title.trim() }))
		.filter((s) => s.resource)
		.map((s) => (s.title ? s : { resource: s.resource }));

/** Only the fields that differ from the stored concept; empty values become null. */
export const changedFields = (
	concept: WikiConcept | null,
	draft: PropertiesDraft
): NoteConceptUpdate => {
	const before = toDraft(concept);
	const changes: NoteConceptUpdate = {};
	for (const key of ['type', 'description', 'status'] as const) {
		const value = draft[key].trim();
		if (value !== before[key].trim()) changes[key] = value || null;
	}
	if (draft.staleAfter !== before.staleAfter) changes.stale_after = dateToEpoch(draft.staleAfter);
	const sources = cleanSources(draft.sources);
	if (JSON.stringify(sources) !== JSON.stringify(cleanSources(before.sources)))
		changes.sources = sources.length ? sources : null;
	return changes;
};

/** The person part of an actor: `human:lukas` → `lukas`, `open-webui-wiki/llama3` → as is. */
export const actorLabel = (actor: string | undefined | null): string => {
	if (!actor) return '';
	const match = /^([A-Za-z][A-Za-z0-9+.-]*):(.+)$/.exec(actor);
	return match ? match[2] : actor;
};
