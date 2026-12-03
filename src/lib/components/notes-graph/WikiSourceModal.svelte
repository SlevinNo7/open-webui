<script lang="ts">
	// fork:notes-graph – add a source to a wiki (step W8): an uploaded file (upstream extracts the
	// text), a file from a knowledge base, a web page, a chat or a note. The server checks that
	// the user may read the source and write to the wiki, skips a text it already ingested, and
	// starts an ingest job; this dialog follows the job and shows its report.
	import { getContext, onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import { uploadFile } from '$lib/apis/files';
	import { getKnowledgeBases, searchKnowledgeFilesById } from '$lib/apis/knowledge';
	import { getChatList, getChatListBySearchText } from '$lib/apis/chats';
	import { suggestNotes } from '$lib/apis/notes-graph';
	import {
		addWikiSource,
		cancelWikiJob,
		getWikiJob,
		JOB_RUNNING,
		syncWikiSources,
		type SourceAddForm,
		type SourceKind,
		type WikiJob,
		type WikiSummary
	} from '$lib/apis/notes-graph/wikiIngest';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let show = false;
	export let wiki: WikiSummary;
	export let onChanged: () => void = () => {};

	type Item = { id: string; title: string; hint?: string };
	// Rows of upstream's knowledge, file and chat lists, as far as this dialog reads them.
	type Row = {
		id: string;
		name?: string;
		title?: string;
		filename?: string;
		meta?: { name?: string };
	};

	let kind: SourceKind = 'file';
	let file: File | null = null;
	let url = '';
	let query = '';
	let items: Item[] = [];
	let knowledgeBases: Item[] = [];
	let knowledgeId = '';
	let selected: Item | null = null;
	let force = false;
	let busy = false;
	let loadingItems = false;

	let job: WikiJob | null = null;
	let sourceTitle = '';
	let pollTimer: ReturnType<typeof setTimeout> | undefined;

	$: subscribed = ((wiki?.config?.knowledge_ids as string[] | undefined) ?? []).length > 0;
	$: allowUrl = wiki?.config?.allow_url_ingest !== false;
	$: allowChat = wiki?.config?.allow_chat_ingest !== false;
	$: running = job ? JOB_RUNNING.includes(job.status) : false;
	// Autonomy 'suggest'/'draft' (W9): proposals wait in the wiki's review list.
	$: pendingCount = (job?.changes ?? []).filter((change) => change.status === 'pending').length;
	$: reviewHref = `/notes/wiki-history?wiki=${encodeURIComponent(wiki?.id ?? '')}&tab=review`;

	$: if (!show) reset();

	const reset = () => {
		clearTimeout(pollTimer);
		file = null;
		url = '';
		query = '';
		items = [];
		selected = null;
		force = false;
		busy = false;
		job = null;
		sourceTitle = '';
	};

	onDestroy(() => clearTimeout(pollTimer));

	const kinds: { value: SourceKind; label: string }[] = [
		{ value: 'file', label: 'File' },
		{ value: 'knowledge', label: 'Knowledge Base' },
		{ value: 'url', label: 'Web page' },
		{ value: 'chat', label: 'Chat' },
		{ value: 'note', label: 'Note' }
	];

	// ---- pickers

	let searchTimer: ReturnType<typeof setTimeout> | undefined;
	const searchSoon = () => {
		clearTimeout(searchTimer);
		searchTimer = setTimeout(loadItems, 250);
	};

	const loadItems = async () => {
		const token = localStorage.token;
		loadingItems = true;
		try {
			if (kind === 'knowledge') {
				if (!knowledgeBases.length) {
					const res = await getKnowledgeBases(token);
					knowledgeBases = (res?.items ?? res ?? []).map((kb: Row) => ({
						id: kb.id,
						title: kb.name
					}));
				}
				if (knowledgeId) {
					const res = await searchKnowledgeFilesById(token, knowledgeId, query || null);
					items = (res?.items ?? []).map((f: Row) => ({
						id: f.id,
						title: f.meta?.name ?? f.filename ?? f.id
					}));
				} else {
					items = [];
				}
			} else if (kind === 'chat') {
				const res = query
					? await getChatListBySearchText(token, query)
					: await getChatList(token, 1);
				items = (res?.items ?? res ?? []).map((c: Row) => ({
					id: c.id,
					title: c.title || $i18n.t('Chat')
				}));
			} else if (kind === 'note') {
				const res = await suggestNotes(token, query, 30);
				items = res.map((n) => ({ id: n.id, title: n.title || $i18n.t('Untitled') }));
			}
		} catch (e) {
			items = [];
			toast.error(`${e}`);
		}
		loadingItems = false;
	};

	const pickKind = (value: SourceKind) => {
		kind = value;
		query = '';
		items = [];
		selected = null;
		if (['knowledge', 'chat', 'note'].includes(value)) loadItems();
	};

	// ---- start and follow the job

	const form = async (): Promise<SourceAddForm | null> => {
		const lang = $i18n.language;
		if (kind === 'file') {
			if (!file) return null;
			const uploaded = await uploadFile(localStorage.token, file);
			if (!uploaded?.id) return null;
			if (uploaded.error) throw uploaded.error;
			return { kind, file_id: uploaded.id, force, lang };
		}
		if (kind === 'url') return url.trim() ? { kind, url: url.trim(), force, lang } : null;
		if (!selected) return null;
		if (kind === 'knowledge')
			return { kind, knowledge_id: knowledgeId, file_id: selected.id, force, lang };
		if (kind === 'chat') return { kind, chat_id: selected.id, force, lang };
		return { kind: 'note', note_id: selected.id, force, lang };
	};

	const submit = async () => {
		busy = true;
		try {
			const body = await form();
			if (!body) {
				busy = false;
				return;
			}
			const result = await addWikiSource(localStorage.token, wiki.id, body);
			sourceTitle = result.source.title ?? '';
			if (result.status === 'unchanged' || !result.job) {
				toast.info($i18n.t('This source is already in the wiki'));
			} else {
				job = result.job;
				poll();
			}
		} catch (e) {
			toast.error(`${e}`);
		}
		busy = false;
	};

	const poll = async () => {
		if (!job) return;
		try {
			job = await getWikiJob(localStorage.token, wiki.id, job.id);
		} catch (e) {
			toast.error(`${e}`);
			return;
		}
		if (JOB_RUNNING.includes(job.status)) {
			pollTimer = setTimeout(poll, 1500);
		} else {
			onChanged();
		}
	};

	const cancel = async () => {
		if (!job) return;
		try {
			job = await cancelWikiJob(localStorage.token, wiki.id, job.id);
			poll();
		} catch (e) {
			toast.error(`${e}`);
		}
	};

	const sync = async (includeExisting: boolean) => {
		busy = true;
		try {
			const { pending } = await syncWikiSources(localStorage.token, wiki.id, includeExisting);
			toast.success(
				pending
					? $i18n.t('{{count}} files from knowledge bases are being added', { count: pending })
					: $i18n.t('No new files in the subscribed knowledge bases')
			);
		} catch (e) {
			toast.error(`${e}`);
		}
		busy = false;
	};

	const statusLabel = (status: string) =>
		({
			queued: $i18n.t('Waiting'),
			running: $i18n.t('Running'),
			succeeded: $i18n.t('Done'),
			failed: $i18n.t('Failed'),
			cancelled: $i18n.t('Cancelled')
		})[status] ?? status;

	const actionLabel = (action: string) =>
		({
			create: $i18n.t('Created'),
			update: $i18n.t('Extended'),
			deprecate: $i18n.t('Deprecated'),
			revert: $i18n.t('Reverted')
		})[action] ?? action;

	$: canSubmit =
		!busy &&
		((kind === 'file' && !!file) ||
			(kind === 'url' && !!url.trim() && allowUrl) ||
			(['knowledge', 'chat', 'note'].includes(kind) &&
				!!selected &&
				(kind !== 'chat' || allowChat)));

	const tab =
		'rounded-lg px-2.5 py-1 text-xs transition-colors hover:bg-base-100 dark:hover:bg-base-850';
	const input =
		'w-full rounded-lg border border-base-200 bg-transparent px-2.5 py-1.5 text-sm outline-hidden dark:border-base-800';
</script>

<Modal size="md" bind:show ariaLabel={$i18n.t('Add source')}>
	<div class="flex flex-col gap-4 p-4 text-sm">
		<div class="flex items-center justify-between gap-2">
			<h2 class="text-base font-medium">{$i18n.t('Add source')}</h2>
			<span class="truncate text-xs text-base-500">{wiki?.name}</span>
		</div>

		{#if job}
			<!-- Progress and report of the ingest job -->
			<div class="flex flex-col gap-3" aria-live="polite">
				<div class="flex items-center gap-2">
					{#if running}<Spinner className="size-4" />{/if}
					<span class="font-medium">{statusLabel(job.status)}</span>
					<span class="min-w-0 flex-1 truncate text-base-500">{sourceTitle}</span>
					{#if running}
						<button
							type="button"
							class="rounded-lg px-2 py-1 text-xs text-base-600 hover:bg-base-100 dark:text-base-300 dark:hover:bg-base-850"
							on:click={cancel}>{$i18n.t('Cancel')}</button
						>
					{/if}
				</div>
				{#if running}
					<p class="text-xs text-base-500">
						{$i18n.t(
							'The model reads the source and updates the wiki. You can close this dialog; the job keeps running.'
						)}
					</p>
				{/if}
				{#if job.result?.answer}
					<div
						class="max-h-64 overflow-y-auto whitespace-pre-wrap rounded-xl bg-base-50 p-3 text-[0.8125rem] dark:bg-base-850"
					>
						{job.result.answer}
					</div>
				{/if}
				{#if job.result?.error}
					<p class="text-xs text-red-600 dark:text-red-400">{job.result.error}</p>
				{:else if job.status === 'failed' && job.result?.stop_reason}
					<p class="text-xs text-red-600 dark:text-red-400">
						{$i18n.t('Stopped: {{reason}}', { reason: job.result.stop_reason })}
					</p>
				{/if}
				{#if job.changes?.length}
					<div class="flex flex-col gap-1">
						<span class="text-xs text-base-500"
							>{$i18n.t('{{count}} pages changed', { count: job.changes.length })}</span
						>
						<ul class="flex flex-col gap-0.5">
							{#each job.changes as change (change.id)}
								<li class="flex items-center gap-2 text-[0.8125rem]">
									<span class="w-20 shrink-0 text-xs text-base-500"
										>{change.status === 'pending'
											? $i18n.t('Proposed')
											: actionLabel(change.action)}</span
									>
									<!-- Proposals (W9) open the review list; a proposed new page has no note yet. -->
									<a
										class="min-w-0 truncate hover:underline"
										href={change.status === 'pending'
											? reviewHref
											: `/notes/${change.note_id}`}
										on:click={() => (show = false)}
										>{change.after?.title ?? change.before?.title ?? change.note_id}</a
									>
								</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if !running && pendingCount > 0}
					<a
						class="text-xs text-base-600 underline dark:text-base-300"
						href={reviewHref}
						on:click={() => (show = false)}
						>{$i18n.t('{{count}} proposals wait for review', { count: pendingCount })}</a
					>
				{/if}
				{#if !running}
					<div class="flex justify-end gap-2">
						<button
							type="button"
							class="rounded-lg px-3 py-1.5 text-sm hover:bg-base-100 dark:hover:bg-base-850"
							on:click={() => {
								job = null;
								file = null;
								url = '';
								selected = null;
							}}>{$i18n.t('Add another source')}</button
						>
						<button
							type="button"
							class="rounded-lg bg-base-900 px-3 py-1.5 text-sm text-white dark:bg-base-100 dark:text-base-900"
							on:click={() => (show = false)}>{$i18n.t('Close')}</button
						>
					</div>
				{/if}
			</div>
		{:else}
			<div class="flex flex-wrap gap-1" role="tablist">
				{#each kinds as option (option.value)}
					<button
						type="button"
						role="tab"
						aria-selected={kind === option.value}
						class="{tab} {kind === option.value
							? 'bg-base-100 font-medium dark:bg-base-850'
							: 'text-base-500'}"
						on:click={() => pickKind(option.value)}>{$i18n.t(option.label)}</button
					>
				{/each}
			</div>

			{#if kind === 'file'}
				<label class="flex flex-col gap-1">
					<span class="text-xs text-base-500"
						>{$i18n.t(
							'PDF, Word, text and other documents; the text is extracted like for knowledge bases.'
						)}</span
					>
					<input
						type="file"
						on:change={(event) => (file = event.currentTarget.files?.[0] ?? null)}
					/>
				</label>
			{:else if kind === 'url'}
				{#if allowUrl}
					<input
						class={input}
						type="url"
						placeholder="https://"
						bind:value={url}
						on:keydown={(event) => event.key === 'Enter' && canSubmit && submit()}
					/>
				{:else}
					<p class="text-xs text-base-500">
						{$i18n.t('Adding web pages is turned off for this wiki.')}
					</p>
				{/if}
			{:else if kind === 'chat' && !allowChat}
				<p class="text-xs text-base-500">{$i18n.t('Adding chats is turned off for this wiki.')}</p>
			{:else}
				{#if kind === 'knowledge'}
					<select
						class={input}
						bind:value={knowledgeId}
						on:change={() => {
							selected = null;
							loadItems();
						}}
					>
						<option value="">{$i18n.t('Select a knowledge base')}</option>
						{#each knowledgeBases as kb (kb.id)}
							<option value={kb.id}>{kb.title}</option>
						{/each}
					</select>
				{/if}
				<input
					class={input}
					type="search"
					placeholder={$i18n.t('Search')}
					bind:value={query}
					on:input={searchSoon}
				/>
				<ul
					class="flex max-h-56 flex-col gap-px overflow-y-auto rounded-xl border border-base-100 p-1 dark:border-base-850"
				>
					{#if loadingItems}
						<li class="flex justify-center p-2"><Spinner className="size-4" /></li>
					{:else}
						{#each items as item (item.id)}
							<li>
								<button
									type="button"
									class="w-full truncate rounded-lg px-2 py-1 text-left text-[0.8125rem] hover:bg-base-100 dark:hover:bg-base-850 {selected?.id ===
									item.id
										? 'bg-base-100 font-medium dark:bg-base-850'
										: ''}"
									on:click={() => (selected = item)}>{item.title}</button
								>
							</li>
						{:else}
							<li class="px-2 py-1 text-xs text-base-400">{$i18n.t('No results found')}</li>
						{/each}
					{/if}
				</ul>
			{/if}

			<label class="flex items-center gap-2 text-xs text-base-500">
				<input type="checkbox" bind:checked={force} />
				{$i18n.t('Ingest again even if the wiki already has this text')}
			</label>

			<div class="flex items-center justify-between gap-2">
				{#if subscribed && wiki.permission === 'write'}
					<button
						type="button"
						class="rounded-lg px-2 py-1 text-xs text-base-500 hover:bg-base-100 dark:hover:bg-base-850"
						disabled={busy}
						title={$i18n.t('Files added to subscribed knowledge bases are ingested automatically')}
						on:click={() => sync(false)}>{$i18n.t('Check subscribed knowledge bases')}</button
					>
				{:else}
					<span></span>
				{/if}
				<button
					type="button"
					class="flex items-center gap-2 rounded-lg bg-base-900 px-3 py-1.5 text-sm text-white disabled:opacity-50 dark:bg-base-100 dark:text-base-900"
					disabled={!canSubmit}
					on:click={submit}
				>
					{#if busy}<Spinner className="size-3.5" />{/if}
					{$i18n.t('Add to wiki')}
				</button>
			</div>
		{/if}
	</div>
</Modal>
