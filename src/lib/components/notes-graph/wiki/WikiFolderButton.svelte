<script lang="ts">
	// fork:notes-graph – wiki marker and settings button of a folder in the notes folder tree.
	// A wiki root shows its marker (opens the settings); a folder that may become a wiki shows
	// "Set up as wiki" on hover. Subfolders of a wiki and parents of one cannot become a wiki.
	import { getContext } from 'svelte';

	import type { TreeFolder } from '$lib/apis/notes-graph/tree';
	import FileNavIcon from '$lib/components/chat/FileNav/Icon.svelte';
	import WikiSettingsModal from './WikiSettingsModal.svelte';
	import {
		isAncestorOf,
		setWikiOfFolder,
		wikiRootOf,
		wikisByFolder,
		wikiUserConfig
	} from './wikiStore';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let folder: TreeFolder;
	/** Parent of every visible folder, to find the wiki a folder belongs to. */
	export let parents: Map<string, string | null>;

	let show = false;

	$: wiki = $wikisByFolder.get(folder.id) ?? null;
	$: insideWiki = !wiki && wikiRootOf(folder.id, parents, $wikisByFolder) !== null;
	$: hasWikiBelow =
		!wiki && [...$wikisByFolder.keys()].some((root) => isAncestorOf(folder.id, root, parents));
	$: canSetUp = !!$wikiUserConfig?.available && folder.write && !insideWiki && !hasWikiBelow;
</script>

{#if wiki}
	<button
		type="button"
		class="flex size-5 shrink-0 items-center justify-center rounded-md text-violet-500 hover:text-violet-700 dark:text-violet-400 dark:hover:text-violet-200"
		aria-label={$i18n.t('Wiki settings of {{name}}', { name: wiki.name })}
		title={$i18n.t('Wiki: {{name}}', { name: wiki.name })}
		on:click|stopPropagation={() => (show = true)}
	>
		<FileNavIcon name="brain" size={12} />
	</button>
{:else if canSetUp}
	<button
		type="button"
		class="hidden size-5 shrink-0 items-center justify-center rounded-md text-base-400 hover:text-base-700 group-hover:flex focus-visible:flex dark:hover:text-base-200"
		aria-label={$i18n.t('Set up {{name}} as wiki', { name: folder.name })}
		title={$i18n.t('Set up as wiki')}
		on:click|stopPropagation={() => (show = true)}
	>
		<FileNavIcon name="brain" size={12} />
	</button>
{/if}

{#if show}
	<WikiSettingsModal
		bind:show
		{folder}
		{wiki}
		onChange={(result) => setWikiOfFolder(folder.id, result)}
	/>
{/if}
