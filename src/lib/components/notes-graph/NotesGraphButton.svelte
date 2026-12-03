<script lang="ts">
	// fork:notes-graph – opens the global notes graph from the notes list.
	import { getContext } from 'svelte';
	const i18n = getContext<any>('i18n');

	export let className = '';
</script>

<a href="/notes/graph" class={className} aria-label={$i18n.t('Graph')} title={$i18n.t('Graph')}>
	<svg
		aria-hidden="true"
		xmlns="http://www.w3.org/2000/svg"
		fill="none"
		viewBox="0 0 24 24"
		stroke-width="2"
		stroke="currentColor"
		class="size-3.5"
	>
		<circle cx="6" cy="6" r="2.5" />
		<circle cx="18" cy="8" r="2.5" />
		<circle cx="9" cy="18" r="2.5" />
		<path d="M8.3 6.9 15.6 7.6M7 8.3l1.5 7.3M16.6 10l-5.8 6.3" stroke-linecap="round" />
	</svg>
</a>
