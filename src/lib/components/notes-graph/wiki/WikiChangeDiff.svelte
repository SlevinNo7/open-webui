<script lang="ts">
	// fork:notes-graph – line diff of one wiki change (OKF frontmatter and body, before → after).
	import { getContext } from 'svelte';
	import type { DiffLine } from '$lib/apis/notes-graph/wikiHistory';

	const i18n = getContext<any>('i18n');

	export let lines: DiffLine[] = [];
</script>

{#if lines.length === 0}
	<div class="px-3 py-2 text-xs text-base-500">{$i18n.t('No differences.')}</div>
{:else}
	<div
		class="overflow-x-auto rounded-xl border border-base-100 font-mono text-xs leading-5 dark:border-base-800"
		role="table"
		aria-label={$i18n.t('Changes')}
	>
		{#each lines as line}
			{#if line.op === '@'}
				<div class="bg-base-50 px-3 text-base-400 select-none dark:bg-base-850">{line.text}</div>
			{:else}
				<div
					class="flex whitespace-pre-wrap break-words {line.op === '+'
						? 'bg-green-500/10 text-green-800 dark:text-green-300'
						: line.op === '-'
							? 'bg-red-500/10 text-red-800 dark:text-red-300'
							: 'text-base-600 dark:text-base-300'}"
				>
					<span class="w-5 shrink-0 text-center select-none opacity-60" aria-hidden="true"
						>{line.op === ' ' ? '' : line.op}</span
					>
					<span class="sr-only"
						>{line.op === '+' ? $i18n.t('Added') : line.op === '-' ? $i18n.t('Removed') : ''}</span
					>
					<span class="min-w-0 flex-1 pr-3">{line.text || ' '}</span>
				</div>
			{/if}
		{/each}
	</div>
{/if}
