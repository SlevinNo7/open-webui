// fork:notes-graph
import { describe, expect, it } from 'vitest';
import { actorLabel, changedFields, dateToEpoch, epochToDate, toDraft } from './wikiProperties';

const concept = {
	note_id: 'n',
	wiki_id: 'w',
	path: 'p',
	type: 'Concept',
	description: 'Text',
	status: null,
	stale_after: 1893456000, // 2030-01-01
	sources: [{ resource: 'https://a', title: 'A' }],
	updated_at: 1
};

describe('dates', () => {
	it('round-trips a UTC day', () => {
		expect(epochToDate(1893456000)).toBe('2030-01-01');
		expect(dateToEpoch('2030-01-01')).toBe(1893456000);
		expect(dateToEpoch('')).toBeNull();
		expect(epochToDate(null)).toBe('');
	});
});

describe('changedFields', () => {
	it('is empty without changes', () => {
		expect(changedFields(concept, toDraft(concept))).toEqual({});
	});

	it('sends only changed fields and clears with null', () => {
		const draft = toDraft(concept);
		draft.description = '  ';
		draft.status = 'draft';
		draft.staleAfter = '';
		expect(changedFields(concept, draft)).toEqual({
			description: null,
			status: 'draft',
			stale_after: null
		});
	});

	it('drops sources without a resource', () => {
		const draft = toDraft(null);
		draft.sources = [
			{ resource: ' https://b ', title: '' },
			{ resource: '', title: 'nur Titel' }
		];
		expect(changedFields(null, draft)).toEqual({ sources: [{ resource: 'https://b' }] });
		draft.sources = [];
		expect(changedFields(concept, draft)).toEqual({
			type: null,
			description: null,
			stale_after: null,
			sources: null
		});
	});
});

describe('actorLabel', () => {
	it('strips the scheme of a person', () => {
		expect(actorLabel('human:lukas')).toBe('lukas');
		expect(actorLabel('open-webui-wiki/llama3.1:8b')).toBe('open-webui-wiki/llama3.1:8b');
		expect(actorLabel(undefined)).toBe('');
	});
});
