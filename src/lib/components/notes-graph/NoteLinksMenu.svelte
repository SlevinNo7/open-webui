<script lang="ts">
	// fork:notes-graph – backlinks and unlinked mentions of the open note.
	// Self-contained: NoteEditor only places this button next to its comments button.
	import { getContext, onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Link from '$lib/components/icons/Link.svelte';
	import {
		getLocalNotesGraph,
		getNoteBacklinks,
		getNoteMentions,
		linkNoteMentions,
		type NoteReference,
		type NotesGraph
	} from '$lib/apis/notes-graph';
	import NotesGraphView from './NotesGraphView.svelte';

	const i18n = getContext<any>('i18n');

	export let noteId: string;
	export let onOpen: (noteId: string, pageId: string | null) => void;

	let show = false;
	let tab: 'backlinks' | 'mentions' | 'graph' = 'backlinks';
	let localGraph: NotesGraph | null = null;
	let depth = 1;
	let graphKey = '';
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

	const loadGraph = async (key: string) => {
		const [id, level] = key.split('|');
		try {
			const result = await getLocalNotesGraph(localStorage.token, id, Number(level));
			if (key === graphKey) localGraph = result;
		} catch (e) {
			error = String(e);
		}
	};

	$: if (show && tab === 'graph' && noteId && graphKey !== `${noteId}|${depth}`) {
		graphKey = `${noteId}|${depth}`;
		localGraph = null;
		loadGraph(graphKey);
	}

	let linking: string | null = null;

	// Rewrites the other note's page so its mentions become links; it then moves to Backlinks.
	const linkMention = async (reference: NoteReference) => {
		const key = reference.note_id + reference.page_id;
		linking = key;
		try {
			await linkNoteMentions(localStorage.token, noteId, reference.note_id, reference.page_id);
			mentions = (mentions ?? []).filter((item) => item.note_id + item.page_id !== key);
			await loadBacklinks(noteId);
		} catch (e) {
			toast.error(String(e));
		}
		linking = null;
	};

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
			graphKey = '';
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
		<div class="flex gap-1 overflow-x-auto px-3 pt-3 pb-2 text-sm scrollbar-none" role="tablist">
			<button
				type="button"
				role="tab"
				aria-selected={tab === 'backlinks'}
				class="whitespace-nowrap rounded-xl px-2 py-1 transition {tab === 'backlinks'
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
				class="whitespace-nowrap rounded-xl px-2 py-1 transition {tab === 'mentions'
					? 'bg-base-100 dark:bg-base-800'
					: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
				on:click={() => (tab = 'mentions')}
			>
				{$i18n.t('Unlinked mentions')}
				{#if mentions}
					<span class="ml-1 text-xs tabular-nums text-base-500">{mentions.length}</span>
				{/if}
			</button>
			<button
				type="button"
				role="tab"
				aria-selected={tab === 'graph'}
				class="whitespace-nowrap rounded-xl px-2 py-1 transition {tab === 'graph'
					? 'bg-base-100 dark:bg-base-800'
					: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
				on:click={() => (tab = 'graph')}
			>
				{$i18n.t('Graph')}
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
			{:else if tab === 'graph'}
				<div class="flex items-center gap-2 px-2 pb-1 text-xs text-base-500">
					<label for="notes-graph-depth">{$i18n.t('Depth')}</label>
					<select
						id="notes-graph-depth"
						class="w-14 rounded-lg bg-base-50 px-1.5 py-0.5 text-base-800 outline-hidden dark:bg-base-850 dark:text-base-100"
						bind:value={depth}
					>
						<option value={1}>1</option>
						<option value={2}>2</option>
						<option value={3}>3</option>
					</select>
					<div class="flex-1"></div>
					<a href="/notes/graph" class="hover:text-base-800 dark:hover:text-base-100"
						>{$i18n.t('Open full graph')}</a
					>
				</div>
				{#if localGraph}
					<NotesGraphView
						graph={localGraph}
						centerId={noteId}
						height={320}
						onOpen={(node) => {
							if (node.type !== 'note' || node.id === noteId) return;
							show = false;
							onOpen(node.id, null);
						}}
					/>
				{:else}
					<div class="px-2 py-3 text-sm text-base-500">{$i18n.t('Loading...')}</div>
				{/if}
			{:else if loading || mentions === null}
				<div class="px-2 py-3 text-sm text-base-500">{$i18n.t('Loading...')}</div>
			{:else}
				{#if mentions.length === 0}
					<div class="px-2 py-3 text-sm text-base-500">
						{$i18n.t('No unlinked mentions found.')}
					</div>
				{/if}
				{#each mentions as reference (reference.note_id + reference.page_id)}
					<div
						class="group flex items-start gap-1 rounded-xl transition hover:bg-base-50 dark:hover:bg-base-850"
					>
						<button
							type="button"
							class="block min-w-0 flex-1 px-2 py-2 text-left"
							on:click={() => open(reference)}
						>
							<div class="truncate text-sm font-medium">
								{reference.title}
								{#if reference.page_title}
									<span class="font-normal text-base-500"> › {reference.page_title}</span>
								{/if}
								{#if reference.occurrences > 1}
									<span class="ml-1 text-xs font-normal text-base-500"
										>×{reference.occurrences}</span
									>
								{/if}
							</div>
							{#if reference.snippet}
								<div class="mt-0.5 line-clamp-2 text-xs text-base-500">{reference.snippet}</div>
							{/if}
						</button>
						{#if reference.writable}
							<button
								type="button"
								class="mt-1.5 mr-1.5 shrink-0 rounded-lg px-2 py-1 text-xs text-base-600 transition hover:bg-base-100 hover:text-base-900 disabled:opacity-50 dark:text-base-300 dark:hover:bg-base-800 dark:hover:text-base-100"
								disabled={linking !== null}
								title={$i18n.t('Turn the mentions in this note into links')}
								on:click={() => linkMention(reference)}
							>
								{linking === reference.note_id + reference.page_id
									? $i18n.t('Linking...')
									: $i18n.t('Create link')}
							</button>
						{/if}
					</div>
				{/each}
			{/if}
		</div>
	</div>
</Dropdown>
