// fork:notes-graph
import { describe, expect, it } from 'vitest';

import type { Wiki } from '$lib/apis/notes-graph/wiki';
import { isAncestorOf, wikiRootOf } from './wikiStore';

const parents = new Map<string, string | null>([
	['root', null],
	['child', 'root'],
	['grandchild', 'child'],
	['other', null],
	['loop-a', 'loop-b'],
	['loop-b', 'loop-a']
]);

describe('wikiRootOf', () => {
	const wikis = new Map([['child', { id: 'w' } as Wiki]]);

	it('finds the wiki of the folder itself or a parent', () => {
		expect(wikiRootOf('child', parents, wikis)).toBe('child');
		expect(wikiRootOf('grandchild', parents, wikis)).toBe('child');
	});

	it('returns null outside a wiki and survives loops', () => {
		expect(wikiRootOf('root', parents, wikis)).toBeNull();
		expect(wikiRootOf('other', parents, wikis)).toBeNull();
		expect(wikiRootOf('loop-a', parents, wikis)).toBeNull();
	});
});

describe('isAncestorOf', () => {
	it('checks parents at any depth', () => {
		expect(isAncestorOf('root', 'grandchild', parents)).toBe(true);
		expect(isAncestorOf('child', 'grandchild', parents)).toBe(true);
		expect(isAncestorOf('grandchild', 'root', parents)).toBe(false);
		expect(isAncestorOf('root', 'root', parents)).toBe(false);
		expect(isAncestorOf('other', 'loop-a', parents)).toBe(false);
	});
});
