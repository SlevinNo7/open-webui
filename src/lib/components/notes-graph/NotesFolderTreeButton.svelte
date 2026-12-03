<script lang="ts">
	// fork:notes-graph – shows or hides the folder tree beside the notes list.
	import { getContext } from 'svelte';
	import FileNavIcon from '$lib/components/chat/FileNav/Icon.svelte';
	import { notesTreeAvailable, showNotesTree } from './folderTree';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let className = '';
</script>

{#if $notesTreeAvailable}
	<button
		type="button"
		class="{className} {$showNotesTree ? 'text-base-800 dark:text-base-100' : ''}"
		aria-pressed={$showNotesTree}
		aria-label={$i18n.t('Folder tree')}
		title={$i18n.t('Folder tree')}
		on:click={() => showNotesTree.update((open) => !open)}
	>
		<FileNavIcon name="folder" size={14} />
	</button>
{/if}
