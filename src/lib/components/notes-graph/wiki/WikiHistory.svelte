<script lang="ts">
	// fork:notes-graph – change history of a wiki (or one note) with diffs, undo and the
	// review list for proposals (autonomy 'suggest' and 'draft').
	import { getContext, onMount } from 'svelte';
	import { user } from '$lib/stores';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import {
		acceptWikiChange,
		getWikiChange,
		getWikiHistory,
		rejectWikiChange,
		reviewWikiChanges,
		undoWikiChange,
		undoWikiJob,
		WikiApiError,
		type Autonomy,
		type WikiChangeDetail,
		type WikiChangeSummary
	} from '$lib/apis/notes-graph/wikiHistory';
	import WikiChangeDiff from './WikiChangeDiff.svelte';

	const i18n = getContext<any>('i18n');

	export let wikiId: string;
	/** Only the changes of this note. */
	export let noteId: string | null = null;
	export let initialTab: 'all' | 'pending' = 'all';

	const PAGE = 50;

	let tab: 'all' | 'pending' = initialTab;
	let items: WikiChangeSummary[] = [];
	let pendingCount = 0;
	let autonomy: Autonomy = 'autonomous';
	let canReview = false;
	let nextSkip: number | null = null;
	let loading = true;
	let error = '';
	let busy = '';
	let details: Record<string, WikiChangeDetail | 'loading' | undefined> = {};
	let notice: { text: string; retry?: () => Promise<void>; retryLabel?: string } | null = null;

	const load = async (more = false) => {
		if (!more) loading = true;
		try {
			const [history, pending] = await Promise.all([
				getWikiHistory(localStorage.token, wikiId, {
					note_id: noteId ?? undefined,
					status: tab === 'pending' ? 'pending' : undefined,
					skip: more ? (nextSkip ?? 0) : 0,
					limit: PAGE
				}),
				getWikiHistory(localStorage.token, wikiId, {
					note_id: noteId ?? undefined,
					status: 'pending',
					limit: 200
				})
			]);
			items = more ? [...items, ...history.items] : history.items;
			nextSkip = history.next_skip;
			autonomy = history.autonomy;
			canReview = history.can_review;
			pendingCount = pending.items.length;
			error = '';
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
		loading = false;
	};

	onMount(() => load());

	const switchTab = (next: 'all' | 'pending') => {
		if (tab === next) return;
		tab = next;
		details = {};
		load();
	};

	const toggle = async (item: WikiChangeSummary) => {
		if (details[item.id]) {
			details = { ...details, [item.id]: undefined };
			return;
		}
		details = { ...details, [item.id]: 'loading' };
		try {
			details = { ...details, [item.id]: await getWikiChange(localStorage.token, wikiId, item.id) };
		} catch (e) {
			details = { ...details, [item.id]: undefined };
			notice = { text: String(e instanceof Error ? e.message : e) };
		}
	};

	/** Runs an action; a conflict (409) offers to retry with force. */
	const act = async (
		key: string,
		run: (force: boolean) => Promise<unknown>,
		done: (result: unknown) => string,
		force = false
	): Promise<void> => {
		busy = key;
		notice = null;
		try {
			const result = await run(force);
			notice = { text: done(result) };
			details = {};
			await load();
		} catch (e) {
			if (e instanceof WikiApiError && e.status === 409 && !force) {
				notice = {
					text: $i18n.t('The page was changed in the meantime: {{reason}}', { reason: e.message }),
					retryLabel: $i18n.t('Apply anyway'),
					retry: () => act(key, run, done, true)
				};
			} else {
				notice = { text: e instanceof Error ? e.message : String(e) };
			}
		}
		busy = '';
	};

	const accept = (item: WikiChangeSummary) =>
		act(
			item.id,
			(force) => acceptWikiChange(localStorage.token, wikiId, item.id, force),
			() => $i18n.t('Proposal accepted.')
		);

	const reject = (item: WikiChangeSummary) =>
		act(
			item.id,
			() => rejectWikiChange(localStorage.token, wikiId, item.id),
			() => $i18n.t('Proposal rejected.')
		);

	const undo = (item: WikiChangeSummary) =>
		act(
			item.id,
			(force) => undoWikiChange(localStorage.token, wikiId, item.id, force),
			() => $i18n.t('Change undone.')
		);

	const undoJob = (jobId: string) =>
		act(
			`job:${jobId}`,
			async (force) => {
				const result = await undoWikiJob(localStorage.token, wikiId, jobId, force);
				// A conflict inside the job stops the undo; offer to force the rest.
				if (result.skipped.length && !force) {
					throw new WikiApiError(409, result.skipped[0].reason);
				}
				return result;
			},
			(result: any) =>
				$i18n.t('{{count}} change(s) of the job undone.', { count: result.reverted.length })
		);

	const reviewAll = (decision: 'accept' | 'reject') =>
		act(
			`all:${decision}`,
			() =>
				reviewWikiChanges(localStorage.token, wikiId, {
					decision,
					change_ids: noteId
						? items.filter((i) => i.status === 'pending').map((i) => i.id)
						: undefined
				}),
			(result: any) => {
				const text =
					decision === 'accept'
						? $i18n.t('{{count}} proposal(s) accepted.', { count: result.done.length })
						: $i18n.t('{{count}} proposal(s) rejected.', { count: result.done.length });
				if (!result.skipped.length) return text;
				const skipped = result.skipped
					.map((s: any) => `${s.title ?? s.change_id}: ${s.reason}`)
					.join('; ');
				return `${text} ${$i18n.t('Skipped')}: ${skipped}`;
			}
		);

	const STATUS: Record<string, { label: string; class: string }> = {
		applied: {
			label: 'Applied',
			class: 'bg-base-100 text-base-600 dark:bg-base-800 dark:text-base-300'
		},
		reverted: { label: 'Undone', class: 'bg-base-100 text-base-400 line-through dark:bg-base-800' },
		pending: { label: 'Proposal', class: 'bg-amber-500/15 text-amber-700 dark:text-amber-300' },
		rejected: { label: 'Rejected', class: 'bg-red-500/10 text-red-700 dark:text-red-300' }
	};

	const ACTION: Record<string, string> = {
		create: 'New page',
		update: 'Changed',
		deprecate: 'Marked deprecated',
		revert: 'Undo'
	};

	const actorLabel = (actor: string | null) => {
		if (!actor) return '';
		if (actor.startsWith('human:')) {
			return actor.slice(6) === $user?.id ? $i18n.t('You') : $i18n.t('A person');
		}
		// 'open-webui-wiki/<model>'
		return actor.includes('/') ? actor.slice(actor.indexOf('/') + 1) : actor;
	};

	const time = (ns: number) =>
		new Date(Math.floor(ns / 1_000_000)).toLocaleString($i18n.language || undefined, {
			dateStyle: 'short',
			timeStyle: 'short'
		});

	// Rows of the same job follow each other, so the job's undo button sits on its first row.
	$: firstOfJob = new Set(
		items.filter((item, i) => item.job_id && items[i - 1]?.job_id !== item.job_id).map((i) => i.id)
	);
	// Only jobs with something to undo get the button.
	$: undoableJobs = new Set(
		items.filter((i) => i.status === 'applied' && i.action !== 'revert').map((i) => i.job_id)
	);
</script>

<div class="flex flex-col gap-2">
	<div class="flex flex-wrap items-center gap-1 text-sm" role="tablist">
		<button
			type="button"
			role="tab"
			aria-selected={tab === 'all'}
			class="rounded-xl px-2 py-1 transition {tab === 'all'
				? 'bg-base-100 dark:bg-base-800'
				: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
			on:click={() => switchTab('all')}
		>
			{$i18n.t('History')}
		</button>
		<button
			type="button"
			role="tab"
			aria-selected={tab === 'pending'}
			class="rounded-xl px-2 py-1 transition {tab === 'pending'
				? 'bg-base-100 dark:bg-base-800'
				: 'text-base-500 hover:text-base-800 dark:hover:text-base-100'}"
			on:click={() => switchTab('pending')}
		>
			{$i18n.t('Review list')}
			{#if pendingCount > 0}
				<span
					class="ml-1 rounded-full bg-amber-500/20 px-1.5 text-xs tabular-nums text-amber-700 dark:text-amber-300"
					>{pendingCount}</span
				>
			{/if}
		</button>
		<div class="flex-1"></div>
		<span class="text-xs text-base-500">
			{$i18n.t('Autonomy')}:
			{autonomy === 'suggest'
				? $i18n.t('Suggestions')
				: autonomy === 'draft'
					? $i18n.t('Drafts')
					: $i18n.t('Autonomous')}
		</span>
	</div>

	{#if tab === 'pending' && canReview && items.length > 0}
		<div class="flex flex-wrap items-center gap-2 text-sm">
			<span class="text-base-500">{$i18n.t('All open proposals')}:</span>
			<button
				type="button"
				class="rounded-xl bg-base-900 px-3 py-1 text-base-0 transition hover:bg-base-800 disabled:opacity-50 dark:bg-base-100 dark:text-base-900"
				disabled={!!busy}
				on:click={() => reviewAll('accept')}
			>
				{$i18n.t('Accept all')}
			</button>
			<button
				type="button"
				class="rounded-xl px-3 py-1 transition hover:bg-base-100 disabled:opacity-50 dark:hover:bg-base-800"
				disabled={!!busy}
				on:click={() => reviewAll('reject')}
			>
				{$i18n.t('Reject all')}
			</button>
		</div>
	{/if}

	{#if notice}
		<div
			class="flex flex-wrap items-center gap-2 rounded-xl bg-base-50 px-3 py-2 text-sm dark:bg-base-850"
			role="status"
		>
			<span class="min-w-0 flex-1">{notice.text}</span>
			{#if notice.retry}
				<button
					type="button"
					class="rounded-lg px-2 py-0.5 text-sm font-medium hover:bg-base-100 dark:hover:bg-base-800"
					on:click={() => notice?.retry?.()}
				>
					{notice.retryLabel}
				</button>
			{/if}
			<button
				type="button"
				class="text-base-400 hover:text-base-700 dark:hover:text-base-200"
				aria-label={$i18n.t('Close')}
				on:click={() => (notice = null)}>×</button
			>
		</div>
	{/if}

	{#if loading}
		<div class="flex justify-center py-6"><Spinner className="size-5" /></div>
	{:else if error}
		<div class="py-3 text-sm text-base-500">{error}</div>
	{:else if items.length === 0}
		<div class="py-3 text-sm text-base-500">
			{tab === 'pending' ? $i18n.t('No open proposals.') : $i18n.t('No changes yet.')}
		</div>
	{:else}
		<ul class="flex flex-col gap-1">
			{#each items as item (item.id)}
				{@const detail = details[item.id]}
				<li
					class="rounded-2xl border border-base-100/70 dark:border-base-800/70"
					data-change-id={item.id}
				>
					<div class="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 text-sm">
						<button
							type="button"
							class="flex min-w-0 flex-1 items-center gap-2 text-left"
							aria-expanded={!!detail}
							on:click={() => toggle(item)}
						>
							<span class="shrink-0 text-base-400" aria-hidden="true">{detail ? '▾' : '▸'}</span>
							<span class="shrink-0 rounded-md px-1.5 text-xs {STATUS[item.status].class}"
								>{$i18n.t(STATUS[item.status].label)}</span
							>
							<span class="min-w-0 truncate">
								<span class="font-medium">{item.title ?? item.path ?? '—'}</span>
								{#if item.old_title}
									<span class="text-base-400">({$i18n.t('was')} {item.old_title})</span>
								{/if}
								<span class="text-base-500"> · {$i18n.t(ACTION[item.action])}</span>
							</span>
						</button>
						<span class="shrink-0 text-xs tabular-nums">
							<span class="text-green-700 dark:text-green-400">+{item.stats.added}</span>
							<span class="text-red-700 dark:text-red-400">−{item.stats.removed}</span>
						</span>
						<span class="shrink-0 text-xs text-base-500"
							>{actorLabel(item.actor)} · {time(item.created_at)}</span
						>
						<div class="flex shrink-0 items-center gap-1">
							{#if item.status === 'pending' && canReview}
								<button
									type="button"
									class="rounded-lg px-2 py-0.5 text-xs font-medium text-green-700 hover:bg-green-500/10 disabled:opacity-50 dark:text-green-400"
									disabled={!!busy}
									on:click={() => accept(item)}
								>
									{$i18n.t('Accept')}
								</button>
								<button
									type="button"
									class="rounded-lg px-2 py-0.5 text-xs text-base-600 hover:bg-base-100 disabled:opacity-50 dark:text-base-300 dark:hover:bg-base-800"
									disabled={!!busy}
									on:click={() => reject(item)}
								>
									{$i18n.t('Reject')}
								</button>
							{:else if item.status === 'applied' && item.action !== 'revert' && canReview}
								<button
									type="button"
									class="rounded-lg px-2 py-0.5 text-xs text-base-600 hover:bg-base-100 disabled:opacity-50 dark:text-base-300 dark:hover:bg-base-800"
									disabled={!!busy}
									on:click={() => undo(item)}
								>
									{$i18n.t('Undo')}
								</button>
							{/if}
							{#if item.job_id && firstOfJob.has(item.id) && undoableJobs.has(item.job_id) && canReview && !noteId && tab === 'all'}
								<button
									type="button"
									class="rounded-lg px-2 py-0.5 text-xs text-base-500 hover:bg-base-100 disabled:opacity-50 dark:hover:bg-base-800"
									disabled={!!busy}
									title={$i18n.t('Undo every applied change of this job')}
									on:click={() => item.job_id && undoJob(item.job_id)}
								>
									{$i18n.t('Undo job')}
								</button>
							{/if}
							{#if busy === item.id}<Spinner className="size-3" />{/if}
						</div>
					</div>
					{#if detail === 'loading'}
						<div class="flex justify-center pb-3"><Spinner className="size-4" /></div>
					{:else if detail}
						<div class="flex flex-col gap-2 px-3 pb-3">
							{#if item.note_id && item.status !== 'rejected'}
								<a
									href={`/notes/${item.note_id}`}
									class="self-start text-xs text-base-500 underline hover:text-base-800 dark:hover:text-base-100"
									>{$i18n.t('Open note')}</a
								>
							{/if}
							{#if item.reviewed}
								<div class="text-xs text-base-500">
									{item.reviewed.decision === 'accepted'
										? $i18n.t('Accepted by {{who}}', { who: actorLabel(item.reviewed.by) })
										: $i18n.t('Rejected by {{who}}', { who: actorLabel(item.reviewed.by) })}
								</div>
							{/if}
							<WikiChangeDiff lines={detail.diff} />
						</div>
					{/if}
				</li>
			{/each}
		</ul>
		{#if nextSkip !== null}
			<button
				type="button"
				class="self-center rounded-xl px-3 py-1 text-sm text-base-500 hover:bg-base-100 dark:hover:bg-base-800"
				on:click={() => load(true)}
			>
				{$i18n.t('Load more')}
			</button>
		{/if}
	{/if}
</div>
