<script lang="ts">
	// fork:notes-graph – page around WikiHistory: breadcrumb with the wiki and the note.
	import { getContext } from 'svelte';
	import { showSidebar } from '$lib/stores';
	import { getPageContext } from '$lib/utils/page';
	import { getWikiInfo } from '$lib/apis/notes-graph/wikiHistory';
	import WikiHistory from './WikiHistory.svelte';

	const i18n = getContext<any>('i18n');
	const { tab: pageTab, url } = getPageContext();

	// Works as a route and as a page tab; both read the query of their own URL.
	$: wikiId = $url.searchParams.get('wiki') ?? '';
	$: noteId = $url.searchParams.get('note');
	$: initialTab = ($url.searchParams.get('tab') === 'review' ? 'pending' : 'all') as
		| 'all'
		| 'pending';

	let name = '';
	const loadName = async (id: string) => {
		name = '';
		if (!id) return;
		try {
			const info = await getWikiInfo(localStorage.token, id);
			if (id === wikiId) name = info.name;
		} catch {
			name = '';
		}
	};
	$: loadName(wikiId);
	$: pageTab?.setTitle(`${name ? `${name} · ` : ''}${$i18n.t('Wiki history')}`);
</script>

<svelte:head>
	<title>{name ? `${name} · ` : ''}{$i18n.t('Wiki history')}</title>
</svelte:head>

<div
	class="flex h-full max-h-full w-full max-w-full flex-col overflow-y-auto transition-width duration-200 ease-in-out {$showSidebar &&
	!pageTab
		? 'md:max-w-[calc(100%-var(--sidebar-width))]'
		: ''}"
>
	<div class="mx-auto flex w-full max-w-4xl flex-col gap-3 px-4 pt-3 pb-8">
		<div class="flex flex-wrap items-center gap-2 text-sm">
			<a href="/notes" class="text-base-500 hover:text-base-800 dark:hover:text-base-100"
				>{$i18n.t('Notes')}</a
			>
			<span class="text-base-400">/</span>
			{#if noteId}
				<a
					href={`/notes/wiki-history?wiki=${encodeURIComponent(wikiId)}`}
					class="text-base-500 hover:text-base-800 dark:hover:text-base-100"
					>{name || $i18n.t('Wiki')}</a
				>
				<span class="text-base-400">/</span>
				<a
					href={`/notes/${noteId}`}
					class="text-base-500 hover:text-base-800 dark:hover:text-base-100">{$i18n.t('Note')}</a
				>
				<span class="text-base-400">/</span>
			{:else}
				<span class="text-base-500">{name || $i18n.t('Wiki')}</span>
				<span class="text-base-400">/</span>
			{/if}
			<h1 class="font-medium">{$i18n.t('Wiki history')}</h1>
		</div>
		{#if wikiId}
			{#key `${wikiId}|${noteId ?? ''}|${initialTab}`}
				<WikiHistory {wikiId} {noteId} {initialTab} />
			{/key}
		{/if}
	</div>
</div>
