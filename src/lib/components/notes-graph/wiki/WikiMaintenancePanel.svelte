<script lang="ts">
	// fork:notes-graph – maintenance row of the wiki settings: "Check now" (step W11) starts a
	// lint job, follows it and links the report page ("Prüfbericht"); "Export" downloads the
	// wiki as an OKF bundle (step W5).
	import { getContext, onDestroy, onMount } from 'svelte';
	import { toast } from 'svelte-sonner';

	import Spinner from '$lib/components/common/Spinner.svelte';
	import {
		exportWiki,
		getLatestWikiLint,
		getWikiLintJob,
		startWikiLint,
		type LintJob
	} from '$lib/apis/notes-graph/wikiMaintenance';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let wikiId: string;
	export let readOnly = false;
	/** Called before navigating to the report, e.g. to close the dialog. */
	export let onOpenReport: () => void = () => {};

	let latest: LintJob | null = null;
	let running: LintJob | null = null;
	let timer: ReturnType<typeof setTimeout> | null = null;

	const loadLatest = async () => {
		try {
			latest = await getLatestWikiLint(localStorage.token, wikiId);
		} catch {
			latest = null;
		}
	};

	const follow = async () => {
		if (!running) return;
		try {
			running = await getWikiLintJob(localStorage.token, wikiId, running.id);
		} catch (e) {
			toast.error(`${e}`);
			running = null;
			return;
		}
		if (running && ['queued', 'running'].includes(running.status)) {
			timer = setTimeout(follow, 1500);
			return;
		}
		if (running?.status === 'failed') {
			toast.error(running.result?.error ?? running.result?.stop_reason ?? $i18n.t('Failed'));
		}
		running = null;
		await loadLatest();
	};

	const check = async () => {
		try {
			running = await startWikiLint(localStorage.token, wikiId);
			timer = setTimeout(follow, 800);
		} catch (e) {
			toast.error(`${e}`);
		}
	};

	let exporting = false;
	const download = async () => {
		exporting = true;
		try {
			const { blob, filename } = await exportWiki(localStorage.token, wikiId);
			const url = URL.createObjectURL(blob);
			const link = document.createElement('a');
			link.href = url;
			link.download = filename;
			link.click();
			setTimeout(() => URL.revokeObjectURL(url), 1000);
		} catch (e) {
			toast.error(`${e}`);
		}
		exporting = false;
	};

	onMount(loadLatest);
	onDestroy(() => timer && clearTimeout(timer));

	$: counts = latest?.result?.rules?.counts ?? null;
	$: reportId = latest?.result?.report_page?.id ?? null;
	const when = (ns?: number | null) => (ns ? new Date(ns / 1e6).toLocaleString() : '');
</script>

<div class="flex flex-wrap items-center gap-2 text-xs" data-wiki-lint>
	<button
		type="button"
		class="flex items-center gap-1.5 rounded-lg border border-base-200 px-2.5 py-1 text-sm hover:bg-base-50 disabled:opacity-50 dark:border-base-800 dark:hover:bg-base-850"
		disabled={readOnly || !!running}
		on:click={check}
	>
		{#if running}<Spinner className="size-3.5" />{/if}
		{running ? $i18n.t('Checking…') : $i18n.t('Check now')}
	</button>
	<button
		type="button"
		class="flex items-center gap-1.5 rounded-lg border border-base-200 px-2.5 py-1 text-sm hover:bg-base-50 disabled:opacity-50 dark:border-base-800 dark:hover:bg-base-850"
		disabled={exporting}
		title={$i18n.t('Download the wiki as an OKF bundle (ZIP)')}
		on:click={download}
	>
		{#if exporting}<Spinner className="size-3.5" />{/if}
		{$i18n.t('Export')}
	</button>
	{#if latest && counts}
		<span class="text-base-500">
			{$i18n.t('Last check {{date}}: {{errors}} errors, {{warnings}} warnings, {{infos}} notes', {
				date: when(latest.finished_at ?? latest.created_at),
				errors: counts.error ?? 0,
				warnings: counts.warning ?? 0,
				infos: counts.info ?? 0
			})}
		</span>
		{#if reportId}
			<a
				class="text-base-600 underline dark:text-base-300"
				href={`/notes/${reportId}`}
				on:click={onOpenReport}>{$i18n.t('Open report')}</a
			>
		{/if}
	{:else if !running}
		<span class="text-base-500">{$i18n.t('Not checked yet.')}</span>
	{/if}
</div>
