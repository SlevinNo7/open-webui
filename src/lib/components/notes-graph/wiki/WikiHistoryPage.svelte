<script lang="ts">
	// fork:notes-graph – page around WikiHistory: breadcrumb with the wiki and the note.
	import { getContext, onMount } from 'svelte';
	import { showSidebar } from '$lib/stores';
	import { getPageContext } from '$lib/utils/page';
	import { getWikiInfo } from '$lib/apis/notes-graph/wikiHistory';
	import WikiHistory from './WikiHistory.svelte';

	const i18n = getContext<any>('i18n');
	const { tab: pageTab } = getPageContext();

	export let wikiId: string;
	export let noteId: string | null = null;
	export let initialTab: 'all' | 'pending' = 'all';

	let name = '';

	onMount(async () => {
		try {
			name = (await getWikiInfo(localStorage.token, wikiId)).name;
		} catch {
			name = '';
		}
	});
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
					href={`/notes/wiki/${wikiId}/history`}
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
		<WikiHistory {wikiId} {noteId} {initialTab} />
	</div>
</div>
