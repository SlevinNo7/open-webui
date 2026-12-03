<script lang="ts">
	// fork:notes-graph – opens the wiki history of the open note. Shows nothing for notes
	// the wiki agent never touched, so NoteEditor only places it next to the links button.
	import { getContext } from 'svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ClockRotateRight from '$lib/components/icons/ClockRotateRight.svelte';
	import { getNoteWikiHistory } from '$lib/apis/notes-graph/wikiHistory';

	const i18n = getContext<any>('i18n');

	export let noteId: string;

	let wikiId: string | null = null;
	let pending = 0;
	let version = 0;

	const load = async (id: string) => {
		const current = ++version;
		try {
			const history = await getNoteWikiHistory(localStorage.token, id, 200);
			if (current !== version) return;
			wikiId = history.wiki_id;
			pending = history.pending;
		} catch {
			// The wiki feature is off or the note is not readable: no button.
			if (current === version) wikiId = null;
		}
	};

	$: if (noteId) {
		wikiId = null;
		pending = 0;
		load(noteId);
	}
</script>

<svelte:window on:focus={() => noteId && load(noteId)} />

{#if wikiId}
	<Tooltip
		content={pending
			? $i18n.t('{{count}} open wiki proposal(s)', { count: pending })
			: $i18n.t('Wiki history')}
	>
		<a
			href={`/notes/wiki-history?wiki=${encodeURIComponent(wikiId)}&note=${encodeURIComponent(noteId)}${pending ? '&tab=review' : ''}`}
			class="relative flex items-center justify-center gap-1 p-1 bg-transparent hover:bg-base-0/5 transition rounded-lg text-base-500 hover:text-base-700 dark:text-base-400 dark:hover:text-base-300"
			aria-label={$i18n.t('Wiki history')}
		>
			<ClockRotateRight className="size-4" />
			{#if pending > 0}
				<span
					class="rounded-full bg-amber-500/20 px-1.5 text-xs tabular-nums text-amber-700 dark:text-amber-300"
					>{pending}</span
				>
			{/if}
		</a>
	</Tooltip>
{/if}
