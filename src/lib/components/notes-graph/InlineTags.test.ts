import { describe, expect, it } from 'vitest';
import { findInlineTags } from './InlineTags';

describe('findInlineTags', () => {
	it('uses the same rules as the server', () => {
		const text =
			'#projekt und #Projekt/Alpha, #größe-2. Nicht: #1, #2024, #_, C#, a#b, https://x.de/#anker, &#123;, ##doppelt';
		expect(findInlineTags(text).map((tag) => tag.name)).toEqual([
			'projekt',
			'Projekt/Alpha',
			'größe-2'
		]);
	});

	it('returns the range of the tag including #', () => {
		expect(findInlineTags('Ein #tag/ hier')).toEqual([{ from: 4, to: 8, name: 'tag' }]);
	});
});
