<script lang="ts">
	// fork:notes-graph – suggestion list shown after typing `[[` in a note.
	import { getContext, onDestroy } from 'svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import { suggestNotes, type NoteSuggestion } from '$lib/apis/notes-graph';
	import { parseWikiLinkQuery, type WikiLinkItem } from './WikiLink';

	const i18n = getContext<any>('i18n');

	export let query = '';
	export let command: (item: WikiLinkItem) => void;

	let notes: NoteSuggestion[] = [];
	let selectedIndex = 0;
	let loading = false;
	let timer: ReturnType<typeof setTimeout>;
	let controller: AbortController | null = null;

	$: parsed = parseWikiLinkQuery(query ?? '');
	$: load(parsed.title);

	const load = (title: string) => {
		clearTimeout(timer);
		timer = setTimeout(async () => {
			controller?.abort();
			controller = new AbortController();
			loading = true;
			try {
				notes = await suggestNotes(localStorage.token, title, 20, controller.signal);
			} catch {
				notes = [];
			}
			loading = false;
			selectedIndex = 0;
		}, 120);
	};

	const key = (text: string) => text.normalize('NFC').toLocaleLowerCase().trim();

	$: exact = notes.find((note) => key(note.title) === key(parsed.title)) ?? null;

	let items: WikiLinkItem[] = [];
	$: {
		if (parsed.pageTitle !== null) {
			// `[[Note#` lists the pages of the matching notes.
			const targets = exact ? [exact] : notes.slice(0, 5);
			items = targets.flatMap((note) =>
				note.pages
					.filter((page) => page.id !== 'main' || note.pages.length === 1)
					.filter((page) => key(page.title).includes(key(parsed.pageTitle ?? '')))
					.map((page) => ({ kind: 'note' as const, note, page, alias: parsed.alias }))
			);
		} else {
			items = notes.map((note) => ({ kind: 'note' as const, note, alias: parsed.alias }));
			if (parsed.title && !exact) {
				items = [...items, { kind: 'create' as const, title: parsed.title, alias: parsed.alias }];
			}
		}
		if (selectedIndex >= items.length) selectedIndex = Math.max(0, items.length - 1);
	}

	const select = (index: number) => {
		const item = items[index];
		if (item) command(item);
	};

	export function _onKeyDown(event: KeyboardEvent) {
		if (!['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(event.key)) return false;
		if (event.key === 'Escape') return false;
		if (items.length === 0) return false;
		if (event.key === 'ArrowUp') {
			selectedIndex = (selectedIndex + items.length - 1) % items.length;
		} else if (event.key === 'ArrowDown') {
			selectedIndex = (selectedIndex + 1) % items.length;
		} else {
			event.preventDefault();
			select(selectedIndex);
		}
		document
			.querySelector('[data-wikilink-selected="true"]')
			?.scrollIntoView({ block: 'nearest', behavior: 'instant' });
		return true;
	}

	onDestroy(() => {
		clearTimeout(timer);
		controller?.abort();
	});
</script>

<div class={items.length > 0 || loading ? '' : 'hidden'}>
	<DropdownMenu className="w-72 max-w-[calc(100vw-1rem)] overflow-x-hidden font-sans text-xs">
		<div class="max-h-60 overflow-y-auto overflow-x-hidden scrollbar-thin p-1">
			<div class="px-2 pt-1 pb-1.5 text-[0.7rem] text-gray-500">
				{parsed.pageTitle !== null ? $i18n.t('Link to page') : $i18n.t('Link to note')}
			</div>
			{#each items as item, idx}
				<button
					type="button"
					data-wikilink-selected={idx === selectedIndex}
					class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left {idx ===
					selectedIndex
						? 'bg-gray-100 dark:bg-gray-800'
						: 'hover:bg-gray-50 dark:hover:bg-gray-850'}"
					on:mouseenter={() => (selectedIndex = idx)}
					on:mousedown|preventDefault={() => select(idx)}
				>
					{#if item.kind === 'note'}
						<span class="min-w-0 flex-1 truncate">
							{item.note.title}
							{#if item.page}<span class="text-gray-500"> › {item.page.title}</span>{/if}
						</span>
					{:else}
						<span class="min-w-0 flex-1 truncate">
							{$i18n.t('Create note "{{title}}"', { title: item.title })}
						</span>
					{/if}
				</button>
			{/each}
			{#if loading && items.length === 0}
				<div class="px-2 py-1.5 text-gray-500">{$i18n.t('Loading...')}</div>
			{/if}
		</div>
	</DropdownMenu>
</div>
