<script lang="ts">
	// fork:notes-graph – global graph of all notes the user may read.
	import { getContext, onMount } from 'svelte';
	import { getPageContext } from '$lib/utils/page';
	import { showSidebar } from '$lib/stores';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import { getNotesGraph, type GraphNode, type NotesGraph } from '$lib/apis/notes-graph';
	import NotesGraphView from './NotesGraphView.svelte';

	const i18n = getContext<any>('i18n');
	const { goto, tab: pageTab } = getPageContext();

	let graph: NotesGraph = { nodes: [], edges: [] };
	let loading = true;
	let error = '';
	let query = '';
	let tag = '';
	let showGhosts = true;
	let showOrphans = true;
	let height = 600;
	let wrapper: HTMLDivElement;

	const load = async () => {
		loading = true;
		try {
			graph = await getNotesGraph(localStorage.token, true);
			error = '';
		} catch (e) {
			error = String(e);
		}
		loading = false;
	};

	$: tags = [...new Set(graph.nodes.flatMap((node) => node.tags ?? []))].sort((a, b) =>
		a.localeCompare(b)
	);

	// Filters change what is drawn; the search only highlights.
	$: visible = (() => {
		let nodes = graph.nodes.filter((node) => showGhosts || node.type !== 'ghost');
		if (tag) nodes = nodes.filter((node) => node.type === 'ghost' || node.tags?.includes(tag));
		let ids = new Set(nodes.map((node) => node.id));
		let edges = graph.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target));
		const linked = new Set(edges.flatMap((edge) => [edge.source, edge.target]));
		nodes = nodes.filter(
			(node) => linked.has(node.id) || (node.type === 'note' && (showOrphans || !!tag))
		);
		ids = new Set(nodes.map((node) => node.id));
		edges = edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target));
		return { nodes, edges };
	})();

	$: highlightIds = query.trim()
		? new Set(
				visible.nodes
					.filter((node) => node.title.toLowerCase().includes(query.trim().toLowerCase()))
					.map((node) => node.id)
			)
		: null;

	const open = (node: GraphNode) => {
		if (node.type === 'note') goto(`/notes/${node.id}`);
	};

	onMount(() => {
		load();
		const resize = () => (height = Math.max(320, (wrapper?.clientHeight ?? 600) - 8));
		resize();
		const observer = new ResizeObserver(resize);
		observer.observe(wrapper);
		return () => observer.disconnect();
	});
</script>

<div
	class="flex h-full max-h-full w-full max-w-full flex-col transition-width duration-200 ease-in-out {$showSidebar &&
	!pageTab
		? 'md:max-w-[calc(100%-var(--sidebar-width))]'
		: ''}"
>
	<div class="flex flex-wrap items-center gap-2 px-4 pt-3 pb-2 text-sm">
		<a href="/notes" class="text-base-500 hover:text-base-800 dark:hover:text-base-100"
			>{$i18n.t('Notes')}</a
		>
		<span class="text-base-400">/</span>
		<h1 class="font-medium">{$i18n.t('Graph')}</h1>
		<span class="text-xs text-base-500 tabular-nums">
			{visible.nodes.length}
			{$i18n.t('Notes')} · {visible.edges.length}
			{$i18n.t('Links')}
		</span>
		<div class="flex-1"></div>
		<input
			class="w-44 rounded-xl bg-base-50 px-3 py-1.5 text-sm outline-hidden dark:bg-base-850"
			placeholder={$i18n.t('Search')}
			aria-label={$i18n.t('Search')}
			bind:value={query}
		/>
		{#if tags.length}
			<select
				class="rounded-xl bg-base-50 px-2 py-1.5 text-sm outline-hidden dark:bg-base-850"
				aria-label={$i18n.t('Tag')}
				bind:value={tag}
			>
				<option value="">{$i18n.t('All tags')}</option>
				{#each tags as name}
					<option value={name}>{name}</option>
				{/each}
			</select>
		{/if}
		<label class="flex items-center gap-1.5 text-xs text-base-600 dark:text-base-300">
			<input type="checkbox" bind:checked={showGhosts} />
			{$i18n.t('Unresolved links')}
		</label>
		<label class="flex items-center gap-1.5 text-xs text-base-600 dark:text-base-300">
			<input type="checkbox" bind:checked={showOrphans} />
			{$i18n.t('Notes without links')}
		</label>
	</div>

	<div class="relative min-h-0 flex-1 px-2" bind:this={wrapper}>
		{#if loading}
			<div class="flex h-full items-center justify-center"><Spinner className="size-5" /></div>
		{:else if error}
			<div class="p-4 text-sm text-base-500">{error}</div>
		{:else if graph.nodes.length === 0}
			<div class="p-4 text-sm text-base-500">{$i18n.t('No notes yet.')}</div>
		{:else}
			<NotesGraphView graph={visible} {highlightIds} {height} onOpen={open} />
		{/if}
	</div>
</div>
