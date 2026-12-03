// fork:notes-graph
import { describe, expect, it, vi } from 'vitest';

vi.mock('$lib/apis/notes-graph/wikiChat', () => ({ getChatWikis: vi.fn() }));
vi.mock('./chatPicker', () => ({ notesEnabledForUser: () => true }));

import { ALL_WIKIS, wikiPickerItems } from './wikiPicker';

const labels = { all: 'Alle Wikis', wiki: 'Wiki' };
const wiki = (id: string, name: string, folder_name: string | null = null) => ({
	id,
	name,
	folder_name,
	permission: 'read' as const
});

describe('wikiPickerItems', () => {
	it('lists matching wikis as wiki attachments', () => {
		const items = wikiPickerItems([wiki('w1', 'Rezepte')], 'rez', labels);
		expect(items).toEqual([
			{
				type: 'wiki',
				id: 'w1',
				name: 'Rezepte',
				title: 'Rezepte',
				description: 'Wiki',
				status: 'processed'
			}
		]);
		expect(wikiPickerItems([wiki('w1', 'Rezepte')], 'xyz', labels)).toEqual([]);
	});

	it('matches the folder name too', () => {
		expect(wikiPickerItems([wiki('w1', 'Küche', 'Rezepte')], 'rezepte', labels)).toHaveLength(1);
	});

	it('offers "all wikis" first when there are several', () => {
		const wikis = [wiki('w1', 'Rezepte'), wiki('w2', 'Reisen')];
		expect(wikiPickerItems(wikis, '', labels).map((i) => i.id)).toEqual([ALL_WIKIS, 'w1', 'w2']);
		expect(wikiPickerItems(wikis, 'alle', labels).map((i) => i.id)).toEqual([ALL_WIKIS]);
		expect(wikiPickerItems(wikis, 'reisen', labels).map((i) => i.id)).toEqual(['w2']);
		expect(wikiPickerItems([wiki('w1', 'Rezepte')], '', labels).map((i) => i.id)).toEqual(['w1']);
	});
});
