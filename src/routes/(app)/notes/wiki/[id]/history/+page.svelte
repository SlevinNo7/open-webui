<script lang="ts">
	// fork:notes-graph – change history and review list of one wiki (?note=<id> for one note)
	import { page } from '$app/stores';
	import WikiHistoryPage from '$lib/components/notes-graph/wiki/WikiHistoryPage.svelte';
</script>

{#key `${$page.params.id}|${$page.url.searchParams.get('note') ?? ''}|${$page.url.searchParams.get('tab') ?? ''}`}
	<WikiHistoryPage
		wikiId={$page.params.id ?? ''}
		noteId={$page.url.searchParams.get('note')}
		initialTab={$page.url.searchParams.get('tab') === 'review' ? 'pending' : 'all'}
	/>
{/key}
