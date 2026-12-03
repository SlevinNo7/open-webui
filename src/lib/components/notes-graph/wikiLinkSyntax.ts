// fork:notes-graph – `[[Title#Page|Alias]]` syntax without editor dependencies,
// shared by WikiLink.ts and noteMarkdown.ts (and usable in unit tests).

// Parses the text inside `[[…]]` (or typed after `[[`): `Title#Page|Alias`.
export const parseWikiLinkQuery = (query: string) => {
	const [target, ...aliasParts] = query.split('|');
	const [title, ...pageParts] = target.split('#');
	return {
		title: title.trim(),
		pageTitle: pageParts.length ? pageParts.join('#').trim() : null,
		alias: aliasParts.length ? aliasParts.join('|').trim() || null : null
	};
};
