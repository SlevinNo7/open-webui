<script lang="ts">
	// fork:notes-graph – backlinks and unlinked mentions of the open note.
	// Self-contained: NoteEditor only places this button next to its comments button.
	import { getContext, onDestroy } from 'svelte';
	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Link from '$lib/components/icons/Link.svelte';
	import { getNoteBacklinks, getNoteMentions, type NoteReference } from '$lib/apis/notes-graph';

	const i18n = getContext<any>('i18n');

	export let noteId: string;
	export let onOpen: (noteId: string, pageId: string | null) => void;

	let show = false;
	let tab: 'backlinks' | 'mentions' = 'backlinks';
	let backlinks: NoteReference[] = [];
	let mentions: NoteReference[] | null = null;
	let loading = false;
	let error = '';
	let version = 0;

	const loadBacklinks = async (id: string) => {
		const current = ++version;
		try {
			const result = await getNoteBacklinks(localStorage.token, id);
			if (current === version) {
				backlinks = result;
				error = '';
			}
		} catch (e) {
			if (current === version) error = String(e);
		}
	};

	const loadMentions = async (id: string) => {
		loading = true;
		try {
			mentions = await getNoteMentions(localStorage.token, id);
		} catch (e) {
			error = String(e);
			mentions = [];
		}
		loading = false;
	};

	// A different note starts from scratch.
	$: if (noteId) {
		backlinks = [];
		mentions = null;
		loadBacklinks(noteId);
	}

	$: if (show && tab === 'mentions' && mentions === null && noteId) loadMentions(noteId);

	const open = (reference: NoteReference) => {
		show = false;
		onOpen(reference.note_id, reference.page_id === 'main' ? null : reference.page_id);
	};

	onDestroy(() => {
		++version;
	});
</script>

<svelte:window on:focus={() => noteId && loadBacklinks(noteId)} />

<Dropdown
	bind:show
	align="end"
	maxHeight="min(36rem, calc(100dvh - 6rem))"
	contentClass="w-[min(24rem,calc(100vw-2rem))] max-h-[min(36rem,calc(100dvh-6rem))] rounded-3xl border border-base-100/50 dark:border-base-800/50 bg-base-0 dark:bg-base-900 shadow-lg overflow-hidden! z-50"
	onOpenChange={(open) => {
		if (open) {
			loadBacklinks(noteId);
			mentions = null;
		}
	}}
>
	<Tooltip content={$i18n.t('Links')}>
		<button
			type="button"
			class="relative flex items-center justify-center gap-1 p-1 bg-transparent hover:bg-base-0/5 transition rounded-lg text-base-500 hover:text-base-700 dark:text-base-400 dark:hover:text-base-300"
			aria-label={$i18n.t('Links')}
		>
			<Link className="size-4" />
			{#if backlinks.length > 0}
				<span class="text-xs tabular-nums">{backlinks.length}</span>
			{/if}
		</button>
	</Tooltip>

	<div slot="content" class="flex h-full max-h-[min(36rem,calc(100dvh-6rem))] flex-col">
		<div class="flex gap-1 px-3 pt-3 pb-2 text-sm" role="tablist">
			<button
				type="button"
				role="tab"
				aria-selected={tab === 'backlinks'}
				class="rounded-xl px-2.5 py-1 transition {tab === 'backlinks'
					? 'bg-base-100 dark:bg-base-800'
					: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
				on:click={() => (tab = 'backlinks')}
			>
				{$i18n.t('Backlinks')}
				<span class="ml-1 text-xs tabular-nums text-base-500">{backlinks.length}</span>
			</button>
			<button
				type="button"
				role="tab"
				aria-selected={tab === 'mentions'}
				class="rounded-xl px-2.5 py-1 transition {tab === 'mentions'
					? 'bg-base-100 dark:bg-base-800'
					: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
				on:click={() => (tab = 'mentions')}
			>
				{$i18n.t('Unlinked mentions')}
				{#if mentions}
					<span class="ml-1 text-xs tabular-nums text-base-500">{mentions.length}</span>
				{/if}
			</button>
		</div>

		<div class="min-h-0 flex-1 overflow-y-auto px-2 pb-3 scrollbar-thin">
			{#if error}
				<div class="px-2 py-3 text-sm text-base-500">{error}</div>
			{:else if tab === 'backlinks'}
				{#if backlinks.length === 0}
					<div class="px-2 py-3 text-sm text-base-500">
						{$i18n.t('No other note links to this note yet.')}
					</div>
				{/if}
				{#each backlinks as reference (reference.note_id + reference.page_id)}
					<button
						type="button"
						class="block w-full rounded-xl px-2 py-2 text-left transition hover:bg-base-50 dark:hover:bg-base-850"
						on:click={() => open(reference)}
					>
						<div class="truncate text-sm font-medium">
							{reference.title}
							{#if reference.page_title}
								<span class="font-normal text-base-500"> › {reference.page_title}</span>
							{/if}
						</div>
						{#if reference.snippet}
							<div class="mt-0.5 line-clamp-2 text-xs text-base-500">{reference.snippet}</div>
						{/if}
					</button>
				{/each}
			{:else if loading || mentions === null}
				<div class="px-2 py-3 text-sm text-base-500">{$i18n.t('Loading...')}</div>
			{:else}
				{#if mentions.length === 0}
					<div class="px-2 py-3 text-sm text-base-500">
						{$i18n.t('No unlinked mentions found.')}
					</div>
				{/if}
				{#each mentions as reference (reference.note_id + reference.page_id)}
					<button
						type="button"
						class="block w-full rounded-xl px-2 py-2 text-left transition hover:bg-base-50 dark:hover:bg-base-850"
						on:click={() => open(reference)}
					>
						<div class="truncate text-sm font-medium">
							{reference.title}
							{#if reference.page_title}
								<span class="font-normal text-base-500"> › {reference.page_title}</span>
							{/if}
							{#if reference.occurrences > 1}
								<span class="ml-1 text-xs font-normal text-base-500">×{reference.occurrences}</span>
							{/if}
						</div>
						{#if reference.snippet}
							<div class="mt-0.5 line-clamp-2 text-xs text-base-500">{reference.snippet}</div>
						{/if}
					</button>
				{/each}
			{/if}
		</div>
	</div>
</Dropdown>
