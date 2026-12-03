<script lang="ts">
	// fork:notes-graph – OKF properties of a note that lies in a wiki, shown under the note header.
	// Renders nothing for notes outside a wiki. NoteEditor only places it.
	import { getContext, onDestroy } from 'svelte';
	import { socket } from '$lib/stores';
	import { toast } from 'svelte-sonner';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import ChevronUp from '$lib/components/icons/ChevronUp.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import {
		getNoteConcept,
		updateNoteConcept,
		verifyNoteConcept,
		type NoteConceptInfo
	} from '$lib/apis/notes-graph';
	import {
		COMMON_TYPES,
		STATUSES,
		actorLabel,
		changedFields,
		toDraft,
		type PropertiesDraft
	} from './wikiProperties';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let noteId: string;

	let info: NoteConceptInfo | null = null;
	let expanded = false;
	let draft: PropertiesDraft = toDraft(null);
	let dirty = false;
	let saving = false;
	let version = 0;
	let reloadTimer: ReturnType<typeof setTimeout> | null = null;

	$: wiki = info && info.wiki ? info : null;
	$: concept = wiki?.concept ?? null;
	$: canWrite = !!wiki?.can_write;

	const load = async (id: string) => {
		const current = ++version;
		try {
			const result = await getNoteConcept(localStorage.token, id);
			if (current !== version) return;
			info = result;
			if (!dirty) draft = toDraft(result.wiki ? result.concept : null);
		} catch {
			if (current === version) info = null;
		}
	};

	let loadedFor = '';
	$: if (noteId && noteId !== loadedFor) {
		loadedFor = noteId;
		info = null;
		expanded = false;
		dirty = false;
		load(noteId);
	}

	// After a save of the text (by anyone): reload a moment later, `generated` changed and
	// the trust tier may have dropped. Debounced, collaboration saves come in bursts.
	const scheduleReload = () => {
		if (reloadTimer) clearTimeout(reloadTimer);
		reloadTimer = setTimeout(() => {
			reloadTimer = null;
			if (noteId && wiki) load(noteId);
		}, 1500);
	};

	const noteEventHandler = (event: { data?: { type?: string; data?: { id?: string } } }) => {
		const { type, data } = event?.data ?? {};
		if (type === 'note:updated' && data?.id === noteId) scheduleReload();
	};

	let boundSocket: typeof $socket = null;
	$: if ($socket !== boundSocket) {
		boundSocket?.off('events', noteEventHandler);
		boundSocket = $socket;
		boundSocket?.on('events', noteEventHandler);
	}

	const apply = (result: NoteConceptInfo) => {
		++version;
		info = result;
		dirty = false;
		draft = toDraft(result.wiki ? result.concept : null);
	};

	const save = async () => {
		if (!wiki) return;
		const changes = changedFields(concept, draft);
		if (Object.keys(changes).length === 0) {
			dirty = false;
			return;
		}
		saving = true;
		try {
			apply(await updateNoteConcept(localStorage.token, noteId, changes));
			toast.success($i18n.t('Properties saved'));
		} catch (e) {
			toast.error(`${e}`);
		}
		saving = false;
	};

	const confirm = async () => {
		saving = true;
		try {
			apply(await verifyNoteConcept(localStorage.token, noteId));
			toast.success($i18n.t('Content confirmed'));
		} catch (e) {
			toast.error(`${e}`);
		}
		saving = false;
	};

	const reset = () => {
		dirty = false;
		draft = toDraft(concept);
	};

	const actorName = (actor: string | undefined | null) =>
		(actor && wiki?.actor_names?.[actor]) || actorLabel(actor);

	const touch = () => (dirty = true);

	const trustClass = {
		'human-reviewed': 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300',
		'machine-confirmed': 'bg-sky-50 text-sky-700 dark:bg-sky-950/60 dark:text-sky-300',
		unverified: 'bg-base-100 text-base-600 dark:bg-base-800 dark:text-base-300'
	};

	const trustLabel = (tier: string) =>
		tier === 'human-reviewed'
			? $i18n.t('Reviewed by a person')
			: tier === 'machine-confirmed'
				? $i18n.t('Confirmed by a machine')
				: $i18n.t('Unverified');

	const statusLabel = (status: string) =>
		status === 'draft'
			? $i18n.t('Draft')
			: status === 'deprecated'
				? $i18n.t('Deprecated')
				: status === 'stable'
					? $i18n.t('Stable')
					: status;

	onDestroy(() => {
		++version;
		if (reloadTimer) clearTimeout(reloadTimer);
		boundSocket?.off('events', noteEventHandler);
	});

	const chip = 'shrink-0 rounded-full px-2 py-0.5 text-xs whitespace-nowrap';
	const input =
		'w-full rounded-lg bg-base-50 px-2 py-1 text-sm outline-hidden dark:bg-base-850 disabled:opacity-60';
</script>

{#if wiki}
	<div class="mx-3 mt-1.5 mb-1 text-sm" data-testid="note-wiki-properties">
		<div class="flex items-center gap-1.5 overflow-x-auto scrollbar-none">
			<Tooltip
				content={$i18n.t('This note belongs to the wiki {{name}}', { name: wiki.wiki.name })}
			>
				<span class="{chip} bg-base-50 text-base-600 dark:bg-base-850 dark:text-base-300"
					>{$i18n.t('Wiki')}: {wiki.wiki.name}</span
				>
			</Tooltip>

			{#if concept?.type}
				<span class="{chip} bg-base-50 text-base-700 dark:bg-base-850 dark:text-base-200"
					>{concept.type}</span
				>
			{/if}

			{#if concept?.status && concept.status !== 'stable'}
				<span
					class="{chip} {wiki.effective_status === 'deprecated'
						? 'bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300'
						: 'bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300'}"
					>{statusLabel(concept.status)}</span
				>
			{/if}

			<Tooltip
				content={wiki.last_verified
					? $i18n.t('Last confirmed by {{by}} on {{at}}', {
							by: actorName(wiki.last_verified.by),
							at: wiki.last_verified.at.slice(0, 10)
						})
					: concept?.generated?.by
						? $i18n.t('Written by {{by}}, not confirmed since', {
								by: actorName(concept.generated.by)
							})
						: $i18n.t('Nobody has confirmed this content yet')}
			>
				<span class="{chip} {trustClass[wiki.trust_tier]}" data-testid="note-wiki-trust"
					>{trustLabel(wiki.trust_tier)}</span
				>
			</Tooltip>

			{#if wiki.staleness === 'stale'}
				<span class="{chip} bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300"
					>{$i18n.t('Stale')}</span
				>
			{:else if wiki.staleness === 'malformed'}
				<span class="{chip} bg-rose-50 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300"
					>{$i18n.t('Invalid stale date')}</span
				>
			{/if}

			<div class="flex-1"></div>

			{#if canWrite && wiki.trust_tier !== 'human-reviewed'}
				<Tooltip content={$i18n.t('Confirm that the current content is correct')}>
					<button
						type="button"
						class="shrink-0 rounded-lg px-2 py-0.5 text-xs font-medium text-emerald-700 transition hover:bg-emerald-50 disabled:opacity-50 dark:text-emerald-300 dark:hover:bg-emerald-950/60"
						disabled={saving}
						on:click={confirm}>{$i18n.t('Confirm')}</button
					>
				</Tooltip>
			{/if}

			<button
				type="button"
				class="flex shrink-0 items-center gap-0.5 rounded-lg px-1.5 py-0.5 text-xs text-base-500 transition hover:bg-base-50 hover:text-base-800 dark:hover:bg-base-850 dark:hover:text-base-100"
				aria-expanded={expanded}
				on:click={() => (expanded = !expanded)}
			>
				{$i18n.t('Properties')}
				{#if expanded}
					<ChevronUp className="size-3" />
				{:else}
					<ChevronDown className="size-3" />
				{/if}
			</button>
		</div>

		{#if !expanded && concept?.description}
			<div class="mt-1 line-clamp-1 px-0.5 text-xs text-base-500">{concept.description}</div>
		{/if}

		{#if expanded}
			<form
				class="mt-2 grid grid-cols-1 gap-2 rounded-2xl border border-base-100 p-3 sm:grid-cols-[8rem_1fr] sm:items-start dark:border-base-800"
				on:submit|preventDefault={save}
				on:input={touch}
				on:change={touch}
			>
				<label class="pt-1 text-xs text-base-500" for="wiki-prop-type">{$i18n.t('Type')}</label>
				<div>
					<input
						id="wiki-prop-type"
						class={input}
						list="wiki-prop-types"
						bind:value={draft.type}
						disabled={!canWrite}
						placeholder="Concept"
					/>
					<datalist id="wiki-prop-types">
						{#each wiki?.wiki?.types?.length ? wiki.wiki.types : COMMON_TYPES as type}
							<option value={type}></option>
						{/each}
					</datalist>
				</div>

				<label class="pt-1 text-xs text-base-500" for="wiki-prop-description"
					>{$i18n.t('Description')}</label
				>
				<textarea
					id="wiki-prop-description"
					class="{input} min-h-14 resize-y"
					rows="2"
					bind:value={draft.description}
					disabled={!canWrite}
					placeholder={$i18n.t('One or two sentences on what this note covers')}
				></textarea>

				<label class="pt-1 text-xs text-base-500" for="wiki-prop-status">{$i18n.t('Status')}</label>
				<select id="wiki-prop-status" class={input} bind:value={draft.status} disabled={!canWrite}>
					<option value="">{$i18n.t('Stable')} ({$i18n.t('default')})</option>
					{#each STATUSES as status}
						<option value={status}>{statusLabel(status)}</option>
					{/each}
					{#if draft.status && !(STATUSES as readonly string[]).includes(draft.status)}
						<option value={draft.status}>{draft.status}</option>
					{/if}
				</select>

				<label class="pt-1 text-xs text-base-500" for="wiki-prop-stale"
					>{$i18n.t('Stale after')}</label
				>
				<input
					id="wiki-prop-stale"
					class={input}
					type="date"
					bind:value={draft.staleAfter}
					disabled={!canWrite}
				/>

				<div class="pt-1 text-xs text-base-500">{$i18n.t('Sources')}</div>
				<div class="flex flex-col gap-1.5">
					{#each draft.sources as source, idx}
						<div class="flex items-center gap-1.5">
							<input
								class="{input} flex-[2]"
								bind:value={source.resource}
								disabled={!canWrite}
								placeholder={$i18n.t('URL or reference')}
								aria-label={$i18n.t('Source')}
							/>
							<input
								class="{input} flex-1"
								bind:value={source.title}
								disabled={!canWrite}
								placeholder={$i18n.t('Title')}
								aria-label={$i18n.t('Title')}
							/>
							{#if canWrite}
								<button
									type="button"
									class="shrink-0 rounded-lg p-1 text-base-500 hover:bg-base-50 dark:hover:bg-base-850"
									aria-label={$i18n.t('Remove')}
									on:click={() => {
										draft.sources = draft.sources.filter((_, i) => i !== idx);
										touch();
									}}><XMark className="size-3.5" /></button
								>
							{/if}
						</div>
					{/each}
					{#if canWrite}
						<button
							type="button"
							class="self-start rounded-lg px-1.5 py-0.5 text-xs text-base-500 hover:bg-base-50 hover:text-base-800 dark:hover:bg-base-850 dark:hover:text-base-100"
							on:click={() => {
								draft.sources = [...draft.sources, { resource: '', title: '' }];
								touch();
							}}>+ {$i18n.t('Add source')}</button
						>
					{:else if draft.sources.length === 0}
						<div class="pt-1 text-xs text-base-400">–</div>
					{/if}
				</div>

				{#if concept?.generated?.by || concept?.path}
					<div class="text-xs text-base-500">{$i18n.t('Origin')}</div>
					<div class="text-xs text-base-500">
						{#if concept?.generated?.by}
							{$i18n.t('Written by {{by}} on {{at}}', {
								by: actorName(concept.generated.by),
								at: (concept.generated.at ?? '').slice(0, 10)
							})}
						{/if}
						{#if concept?.path}
							<span class="ml-1 font-mono text-base-400">{concept.path}.md</span>
						{/if}
					</div>
				{/if}

				{#if canWrite}
					<div class="flex justify-end gap-2 sm:col-span-2">
						<button
							type="button"
							class="rounded-lg px-3 py-1 text-xs text-base-600 hover:bg-base-50 disabled:opacity-50 dark:text-base-300 dark:hover:bg-base-850"
							disabled={!dirty || saving}
							on:click={reset}>{$i18n.t('Reset')}</button
						>
						<button
							type="submit"
							class="rounded-lg bg-base-900 px-3 py-1 text-xs text-base-0 transition hover:bg-base-800 disabled:opacity-50 dark:bg-base-100 dark:text-base-900 dark:hover:bg-base-200"
							disabled={!dirty || saving}>{$i18n.t('Save')}</button
						>
					</div>
				{/if}
			</form>
		{/if}
	</div>
{/if}
