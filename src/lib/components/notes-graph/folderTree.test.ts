// fork:notes-graph
import { describe, expect, it } from 'vitest';
import { ancestorIds, buildTree } from './folderTree';

const folder = (id: string, name: string, parent_id: string | null = null) => ({
	id,
	name,
	parent_id,
	own: true,
	write: true
});
const note = (id: string, title: string, folder_id: string | null = null) => ({
	id,
	title,
	folder_id,
	own: true,
	updated_at: 0
});

describe('buildTree', () => {
	it('nests folders, sorts by name and counts notes below a folder', () => {
		const { roots, rootNotes } = buildTree(
			[folder('b', 'Beta'), folder('a', 'alpha'), folder('c', 'Kind', 'a')],
			[note('1', 'Zeta', 'a'), note('2', 'Eins', 'c'), note('3', 'Lose'), note('4', 'x', 'gone')]
		);
		expect(roots.map((node) => node.folder.name)).toEqual(['alpha', 'Beta']);
		expect(roots[0].children[0].folder.name).toBe('Kind');
		expect(roots[0].count).toBe(2);
		expect(roots[1].count).toBe(0);
		// A note whose folder is not visible sits at the root.
		expect(rootNotes.map((n) => n.title)).toEqual(['Lose', 'x']);
	});

	it('survives a parent loop', () => {
		const { roots } = buildTree([folder('a', 'A', 'b'), folder('b', 'B', 'a')], []);
		expect(roots).toEqual([]);
	});
});

describe('ancestorIds', () => {
	it('walks up to the root and stops at loops', () => {
		const folders = [folder('a', 'A'), folder('b', 'B', 'a'), folder('c', 'C', 'b')];
		expect(ancestorIds(folders, 'c')).toEqual(['c', 'b', 'a']);
		expect(ancestorIds([folder('x', 'X', 'y'), folder('y', 'Y', 'x')], 'x')).toEqual(['x', 'y']);
		expect(ancestorIds(folders, null)).toEqual([]);
	});
});
