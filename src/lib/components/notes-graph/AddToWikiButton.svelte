<script lang="ts">
	// fork:notes-graph – "Add to wiki" under an answer: starts an ingest job with this chat
	// (up to this answer) as the source. Only shown for saved chats and wikis the user may write.
	import { getContext, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { goto } from '$app/navigation';

	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import { ingestChat, type ChatWiki } from '$lib/apis/notes-graph/wikiChat';
	import { writableWikis } from './wikiPicker';

	const i18n = getContext<any>('i18n');

	export let chatId = '';
	export let messageId: string;
	export let done = true;
	export let className = '';

	let show = false;
	let wikis: ChatWiki[] = [];
	let busy = false;

	$: savedChat = !!chatId && !chatId.startsWith('local');

	onMount(async () => {
		if (savedChat) wikis = await writableWikis().catch(() => []);
	});

	const add = async (wiki: ChatWiki, force = false) => {
		show = false;
		busy = true;
		try {
			const res = await ingestChat(localStorage.token, wiki.id, chatId, messageId, force);
			if (res.status === 'unchanged') {
				toast.info($i18n.t('This chat is already in the wiki "{{name}}".', { name: wiki.name }), {
					action: {
						label: $i18n.t('Add again'),
						onClick: () => add(wiki, true)
					}
				});
			} else {
				toast.success(
					$i18n.t(
						'The wiki "{{name}}" is taking over this chat. The changes appear in its history.',
						{
							name: wiki.name
						}
					),
					{
						action: {
							label: $i18n.t('Wiki history'),
							onClick: () => goto(`/notes/wiki-history?wiki=${encodeURIComponent(wiki.id)}`)
						}
					}
				);
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			busy = false;
		}
	};
</script>

{#if savedChat && done && wikis.length > 0}
	<Dropdown bind:show align="start" sideOffset={-2}>
		<Tooltip content={$i18n.t('Add to wiki')} placement="bottom">
			<button
				type="button"
				aria-label={$i18n.t('Add to wiki')}
				disabled={busy}
				class="{className} inline-flex size-7 shrink-0 items-center justify-center p-1.5 hover:bg-base-1000/5 dark:hover:bg-base-0/5 rounded-lg dark:hover:text-base-400 hover:text-base-600 transition add-to-wiki-button"
			>
				<svg
					xmlns="http://www.w3.org/2000/svg"
					fill="none"
					viewBox="0 0 24 24"
					stroke-width="1.5"
					stroke="currentColor"
					aria-hidden="true"
					class="size-4 {busy ? 'animate-pulse' : ''}"
				>
					<path
						stroke-linecap="round"
						stroke-linejoin="round"
						d="M12 6.04A8.97 8.97 0 0 0 6 3.75c-1.05 0-2.06.18-3 .51v14.25A8.99 8.99 0 0 1 6 18c2.3 0 4.4.87 6 2.29m0-14.25a8.97 8.97 0 0 1 6-2.29c1.05 0 2.06.18 3 .51v6.24M12 6.04v14.25m6-5.04v6m3-3h-6"
					/>
				</svg>
			</button>
		</Tooltip>

		<div slot="content">
			<DropdownMenu className="max-w-[16rem] transition">
				<div class="app-muted px-2 pt-1 pb-0.5 text-[0.625rem] leading-none">
					{$i18n.t('Add to wiki')}
				</div>
				{#each wikis as wiki (wiki.id)}
					<button
						type="button"
						class="select-none flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-base-50/40 dark:hover:bg-base-800/40"
						on:click={() => add(wiki)}
					>
						<span class="truncate">{wiki.name}</span>
					</button>
				{/each}
			</DropdownMenu>
		</div>
	</Dropdown>
{/if}
