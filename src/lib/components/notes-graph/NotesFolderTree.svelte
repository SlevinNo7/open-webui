<script lang="ts">
	// fork:notes-graph – folder tree of the notes, shown beside the notes list (like Obsidian's
	// file explorer). Folders are upstream's shared folders; a note belongs to one via folder_id.
	// The server only returns folders and notes the user may read; moving still goes through
	// upstream's /notes/{id}/folder, which checks write access itself.
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import dayjs from '$lib/dayjs';
	import { getPageContext } from '$lib/utils/page';
	import { updateNoteFolderIdById } from '$lib/apis/notes';
	import { getNotesTree, type NotesTree, type TreeNote } from '$lib/apis/notes-graph/tree';
	import { refreshFolderChatLists, registerFolderRefreshHandler } from '$lib/stores/chatList';
	import { createNoteHandler, setNoteDragData } from '$lib/components/notes/utils';
	import FileNavIcon from '$lib/components/chat/FileNav/Icon.svelte';
	import Emoji from '$lib/components/common/Emoji.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import { buildTree, draggedNoteId, expandedTreeFolders, type TreeNode } from './folderTree';
	import WikiFolderButton from './wiki/WikiFolderButton.svelte';
	import { loadWikis } from './wiki/wikiStore';
	import WikiImportModal from './WikiImportModal.svelte';

	import { getWikis, type WikiSummary } from '$lib/apis/notes-graph/wikiIngest';
	import WikiSourceModal from './WikiSourceModal.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');
	const { goto, active } = getPageContext();

	export let className = '';

	let tree: NotesTree | null = null;
	let error = '';
	let controller: AbortController | null = null;
	let dropTarget: string | null = null;
	// Folder an OKF bundle is being imported into (W6).
	let importFolder: { id: string; name: string } | null = null;
	let showImport = false;

	// Wikis by root folder (W8: "Quelle hinzufügen" at the wiki's folder).
	let wikis = new Map<string, WikiSummary>();
	let sourceWiki: WikiSummary | null = null;
	let showSource = false;

	$: built = tree ? buildTree(tree.folders, tree.notes) : null;
	$: noteFolder = new Map((tree?.notes ?? []).map((note) => [note.id, note.folder_id]));
	$: folderParents = new Map((tree?.folders ?? []).map((folder) => [folder.id, folder.parent_id]));

	const load = async () => {
		controller?.abort();
		controller = new AbortController();
		const { signal } = controller;
		try {
			const [result] = await Promise.all([
				getNotesTree(localStorage.token, signal),
				loadWikis(localStorage.token)
			]);
			if (signal.aborted) return;
			tree = result;
			error = '';
			// Wikis are optional: without the feature the call fails and no folder is a wiki.
			getWikis(localStorage.token)
				.then((list) => (wikis = new Map(list.map((wiki) => [wiki.root_folder_id, wiki]))))
				.catch(() => (wikis = new Map()));
		} catch (e) {
			if (signal.aborted) return;
			error = `${e}`;
		}
	};

	let reloadTimer: ReturnType<typeof setTimeout>;
	const scheduleReload = () => {
		clearTimeout(reloadTimer);
		reloadTimer = setTimeout(load, 150);
	};

	const toggle = (id: string) =>
		expandedTreeFolders.update((ids) => {
			const next = new Set(ids);
			if (!next.delete(id)) next.add(id);
			return next;
		});

	const openNote = (note: TreeNote) => goto(`/notes/${note.id}`);

	const newNoteIn = async (folderId: string) => {
		const note = await createNoteHandler(dayjs().format('YYYY-MM-DD'), '', '', folderId);
		if (note) goto(`/notes/${note.id}`);
	};

	const moveNote = async (noteId: string, folderId: string | null) => {
		const previous = noteFolder.get(noteId) ?? null;
		if (previous === folderId) return;
		const res = await updateNoteFolderIdById(localStorage.token, noteId, folderId).catch((e) => {
			toast.error(`${e}`);
			return null;
		});
		if (!res) return;
		toast.success($i18n.t('Note moved successfully'));
		if (folderId) expandedTreeFolders.update((ids) => new Set(ids).add(folderId));
		// Upstream's lists (notes page, sidebar folders) refresh through the same hook as ours.
		await Promise.all([previous, folderId].filter(Boolean).map((id) => refreshFolderChatLists(id)));
		scheduleReload();
	};

	const onDragOver = (event: DragEvent, target: string, allowed: boolean) => {
		if (!event.dataTransfer?.types.includes('text/plain')) return;
		// A folder the user may not write to takes nothing, not even for the root around it.
		if (target !== 'root') event.stopPropagation();
		if (!allowed) return;
		event.preventDefault();
		event.dataTransfer.dropEffect = 'move';
		dropTarget = target;
	};

	const onDrop = (event: DragEvent, folderId: string | null) => {
		dropTarget = null;
		const noteId = draggedNoteId(event);
		if (!noteId) return;
		event.preventDefault();
		event.stopPropagation();
		moveNote(noteId, folderId);
	};

	onMount(() => {
		load();
		const unregister = registerFolderRefreshHandler(() => {
			if ($active) scheduleReload();
		});
		const onFocus = () => scheduleReload();
		window.addEventListener('focus', onFocus);
		return () => {
			unregister();
			controller?.abort();
			clearTimeout(reloadTimer);
			window.removeEventListener('focus', onFocus);
		};
	});

	const row =
		'group flex h-7 w-full items-center gap-1.5 rounded-lg pr-1.5 text-left text-[0.8125rem] transition-colors hover:bg-base-100 dark:hover:bg-base-850';
</script>

{#snippet noteRow(note: TreeNote, depth: number)}
	<li>
		<a
			href={`/notes/${note.id}`}
			class="{row} text-base-700 dark:text-base-300"
			style="padding-left: {0.5 + depth * 0.875 + 1.125}rem"
			draggable="true"
			title={note.title}
			on:dragstart={(event) => setNoteDragData(event, note, `/notes/${note.id}`)}
			on:click|preventDefault={() => openNote(note)}
		>
			<FileNavIcon name="page" size={13} class="text-base-400 dark:text-base-500" />
			<span class="min-w-0 flex-1 truncate">{note.title || $i18n.t('Untitled')}</span>
			{#if !note.own}
				<span title={$i18n.t('Shared with you')}>
					<FileNavIcon name="share" size={11} class="text-base-300 dark:text-base-600" />
				</span>
			{/if}
		</a>
	</li>
{/snippet}

{#snippet folderRow(node: TreeNode, depth: number)}
	{@const open = $expandedTreeFolders.has(node.folder.id)}
	<li>
		<!-- svelte-ignore a11y-no-static-element-interactions -->
		<div
			class="{row} {dropTarget === node.folder.id
				? 'bg-base-100 ring-1 ring-base-300 dark:bg-base-850 dark:ring-base-700'
				: ''} text-base-800 dark:text-base-200"
			style="padding-left: {0.5 + depth * 0.875}rem"
			on:dragover={(event) => onDragOver(event, node.folder.id, node.folder.write)}
			on:dragleave={() => {
				if (dropTarget === node.folder.id) dropTarget = null;
			}}
			on:drop={(event) => onDrop(event, node.folder.id)}
		>
			<button
				type="button"
				class="flex min-w-0 flex-1 items-center gap-1.5 text-left"
				aria-expanded={open}
				on:click={() => toggle(node.folder.id)}
			>
				<FileNavIcon
					name={open ? 'chevron-down' : 'chevron-right'}
					size={12}
					class="text-base-400 rtl:rotate-180"
				/>
				{#if node.folder.icon}
					<Emoji className="size-3.5" shortCode={node.folder.icon} />
				{:else}
					<FileNavIcon name="folder" size={13} class="text-base-400 dark:text-base-500" />
				{/if}
				<span class="min-w-0 flex-1 truncate" title={node.folder.name}>{node.folder.name}</span>
			</button>
			<WikiFolderButton folder={node.folder} parents={folderParents} />
			{#if node.folder.write}
				<button
					type="button"
					class="hidden size-5 shrink-0 items-center justify-center rounded-md text-base-400 hover:text-base-700 group-hover:flex focus-visible:flex dark:hover:text-base-200"
					aria-label={$i18n.t('New note in {{name}}', { name: node.folder.name })}
					title={$i18n.t('New note in {{name}}', { name: node.folder.name })}
					on:click={() => newNoteIn(node.folder.id)}
				>
					<FileNavIcon name="plus" size={12} />
				</button>
				<button
					type="button"
					class="hidden size-5 shrink-0 items-center justify-center rounded-md text-base-400 hover:text-base-700 group-hover:flex focus-visible:flex dark:hover:text-base-200"
					aria-label={$i18n.t('Import OKF bundle into {{name}}', { name: node.folder.name })}
					title={$i18n.t('Import OKF bundle into {{name}}', { name: node.folder.name })}
					on:click={() => {
						importFolder = { id: node.folder.id, name: node.folder.name };
						showImport = true;
					}}
				>
					<FileNavIcon name="upload" size={12} />
				</button>
			{/if}
			{#if wikis.get(node.folder.id)?.permission === 'write'}
				<button
					type="button"
					class="hidden size-5 shrink-0 items-center justify-center rounded-md text-base-400 hover:text-base-700 group-hover:flex focus-visible:flex dark:hover:text-base-200"
					aria-label={$i18n.t('Add source to {{name}}', { name: node.folder.name })}
					title={$i18n.t('Add source to {{name}}', { name: node.folder.name })}
					on:click={() => {
						sourceWiki = wikis.get(node.folder.id) ?? null;
						showSource = true;
					}}
				>
					<FileNavIcon name="spark" size={12} />
				</button>
			{/if}
			{#if node.count}
				<span class="shrink-0 text-xs tabular-nums text-base-400 group-hover:hidden"
					>{node.count}</span
				>
			{/if}
		</div>
		{#if open}
			<ul>
				{#each node.children as child (child.folder.id)}
					{@render folderRow(child, depth + 1)}
				{/each}
				{#each node.notes as note (note.id)}
					{@render noteRow(note, depth)}
				{/each}
			</ul>
		{/if}
	</li>
{/snippet}

{#if importFolder}
	<WikiImportModal
		bind:show={showImport}
		folderId={importFolder.id}
		folderName={importFolder.name}
		onImported={async () => {
			if (importFolder) await refreshFolderChatLists(importFolder.id);
			scheduleReload();
		}}
	/>
{/if}

{#if sourceWiki}
	<WikiSourceModal
		bind:show={showSource}
		wiki={sourceWiki}
		onChanged={async () => {
			if (sourceWiki) await refreshFolderChatLists(sourceWiki.root_folder_id);
			scheduleReload();
		}}
	/>
{/if}

<nav
	data-notes-tree
	class="flex h-full min-h-0 flex-col {className}"
	aria-label={$i18n.t('Folders')}
	on:dragover={(event) => onDragOver(event, 'root', true)}
	on:dragleave={(event) => {
		if (!event.currentTarget.contains(event.relatedTarget as Node)) dropTarget = null;
	}}
	on:drop={(event) => onDrop(event, null)}
>
	<div class="flex h-8 shrink-0 items-center gap-1 px-2">
		<span class="flex-1 text-xs font-medium text-base-500 dark:text-base-400"
			>{$i18n.t('Folders')}</span
		>
		<button
			type="button"
			class="flex size-6 items-center justify-center rounded-lg text-base-400 hover:bg-base-100 hover:text-base-700 dark:hover:bg-base-850 dark:hover:text-base-200"
			aria-label={$i18n.t('Collapse all')}
			title={$i18n.t('Collapse all')}
			on:click={() => expandedTreeFolders.set(new Set())}
		>
			<FileNavIcon name="collapse" size={13} />
		</button>
		<button
			type="button"
			class="flex size-6 items-center justify-center rounded-lg text-base-400 hover:bg-base-100 hover:text-base-700 dark:hover:bg-base-850 dark:hover:text-base-200"
			aria-label={$i18n.t('Refresh')}
			title={$i18n.t('Refresh')}
			on:click={load}
		>
			<FileNavIcon name="refresh" size={13} />
		</button>
	</div>

	<div
		class="min-h-0 flex-1 overflow-y-auto pb-4 {dropTarget === 'root'
			? 'rounded-xl bg-base-50 dark:bg-base-900'
			: ''}"
	>
		{#if built}
			<ul class="flex flex-col gap-px px-1">
				{#each built.roots as node (node.folder.id)}
					{@render folderRow(node, 0)}
				{/each}
				{#each built.rootNotes as note (note.id)}
					{@render noteRow(note, -1)}
				{/each}
			</ul>
			{#if !built.roots.length && !built.rootNotes.length}
				<div class="px-3 py-2 text-xs text-base-400 dark:text-base-500">
					{$i18n.t('No Notes')}
				</div>
			{/if}
			{#if tree?.truncated}
				<div class="px-3 py-2 text-xs text-base-400 dark:text-base-500">
					{$i18n.t('Only the most recently updated notes are shown.')}
				</div>
			{/if}
		{:else if error}
			<div role="alert" class="px-3 py-2 text-xs text-red-600 dark:text-red-400">
				{error}
				<button type="button" class="ml-1 underline" on:click={load}>{$i18n.t('Retry')}</button>
			</div>
		{:else}
			<div class="flex justify-center py-6"><Spinner className="size-4" /></div>
		{/if}
	</div>
</nav>
