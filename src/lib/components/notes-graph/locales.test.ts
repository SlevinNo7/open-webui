// fork:notes-graph – guards the hand-maintained locale files.
import { describe, expect, it } from 'vitest';
import de from '$lib/i18n/locales/de-DE/translation.json';

describe('de-DE translation', () => {
	it('has no key named "default"', () => {
		// Vite turns JSON keys into named exports: a key "default" replaces the whole bundle
		// on `import(...).default`, and the German UI falls back to English.
		expect(Object.prototype.hasOwnProperty.call(de, 'default')).toBe(false);
	});
});
