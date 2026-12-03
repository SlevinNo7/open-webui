<script lang="ts">
	// fork:notes-graph – puts the folder tree to the left of the notes list.
	import NotesFolderTree from './NotesFolderTree.svelte';
	import { notesTreeAvailable, showNotesTree } from './folderTree';

	$: visible = $showNotesTree && $notesTreeAvailable;
</script>

<div class="flex h-full min-h-0 w-full">
	{#if visible}
		<aside
			class="h-full w-60 shrink-0 border-r border-base-100 pr-1 dark:border-base-850 rtl:border-l rtl:border-r-0"
		>
			<NotesFolderTree />
		</aside>
	{/if}
	<div class="h-full min-w-0 flex-1 {visible ? 'pl-2' : ''}">
		<slot />
	</div>
</div>
