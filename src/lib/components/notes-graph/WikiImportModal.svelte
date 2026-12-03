<script lang="ts">
	// fork:notes-graph – import an OKF bundle (ZIP) into a folder: pick the file and options,
	// look at the preview (what is created, updated, skipped; validator findings), choose per
	// conflict, then import. The server plans again on import, so the preview is advisory.
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import Modal from '$lib/components/common/Modal.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import {
		previewWikiImport,
		runWikiImport,
		type ConflictAction,
		type ImportPreview,
		type UntypedAction
	} from '$lib/apis/notes-graph/wikiImport';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let show = false;
	export let folderId: string;
	export let folderName = '';
	export let onImported: (wikiId: string) => void = () => {};

	let file: File | null = null;
	let onConflict: ConflictAction = 'update';
	let untyped: UntypedAction = 'note';
	let overrides: Record<string, ConflictAction> = {};
	let preview: ImportPreview | null = null;
	let busy = false;

	$: if (!show) reset();

	const reset = () => {
		file = null;
		preview = null;
		overrides = {};
		busy = false;
	};

	const options = () => ({ folderId, onConflict, untyped, overrides });

	const loadPreview = async () => {
		if (!file) return;
		busy = true;
		try {
			preview = await previewWikiImport(localStorage.token, file, options());
		} catch (e) {
			toast.error(`${e}`);
			preview = null;
		}
		busy = false;
	};

	const runImport = async () => {
		if (!file) return;
		busy = true;
		try {
			const { result } = await runWikiImport(localStorage.token, file, options());
			if (result.failed.length) {
				toast.warning(
					$i18n.t('{{count}} files could not be imported', { count: result.failed.length })
				);
			} else {
				toast.success($i18n.t('Wiki imported'));
			}
			onImported(result.wiki_id);
			show = false;
		} catch (e) {
			toast.error(`${e}`);
		}
		busy = false;
	};

	$: noteItems = (preview?.items ?? []).filter((item) =>
		['concept', 'page', 'note'].includes(item.kind)
	);
	$: otherItems = (preview?.items ?? []).filter(
		(item) => !['concept', 'page', 'note'].includes(item.kind)
	);
	$: errors = (preview?.issues ?? []).filter((issue) => issue.severity === 'error');
	$: warnings = (preview?.issues ?? []).filter((issue) => issue.severity === 'warning');

	const actionLabel = (action: string) =>
		({
			create: $i18n.t('Create'),
			update: $i18n.t('Update'),
			skip: $i18n.t('Skip'),
			copy: $i18n.t('Copy')
		})[action] ?? action;

	const select =
		'rounded-lg border border-base-200 bg-transparent px-2 py-1 text-sm dark:border-base-800';
</script>

<Modal size="md" bind:show ariaLabel={$i18n.t('Import OKF bundle')}>
	<div class="flex flex-col gap-4 p-4 text-sm">
		<div class="flex items-center justify-between">
			<h2 class="text-base font-medium">{$i18n.t('Import OKF bundle')}</h2>
			{#if folderName}
				<span class="truncate text-xs text-base-500">{folderName}</span>
			{/if}
		</div>

		<label class="flex flex-col gap-1">
			<span class="text-xs text-base-500">{$i18n.t('ZIP file')}</span>
			<input
				type="file"
				accept=".zip,application/zip"
				on:change={(event) => {
					file = event.currentTarget.files?.[0] ?? null;
					preview = null;
					overrides = {};
				}}
			/>
		</label>

		<div class="flex flex-wrap gap-4">
			<label class="flex flex-col gap-1">
				<span class="text-xs text-base-500">{$i18n.t('When a note already exists')}</span>
				<select class={select} bind:value={onConflict} on:change={() => preview && loadPreview()}>
					<option value="update">{$i18n.t('Update it')}</option>
					<option value="skip">{$i18n.t('Skip it')}</option>
					<option value="copy">{$i18n.t('Import as a copy')}</option>
				</select>
			</label>
			<label class="flex flex-col gap-1">
				<span class="text-xs text-base-500">{$i18n.t('Markdown without a type')}</span>
				<select class={select} bind:value={untyped} on:change={() => preview && loadPreview()}>
					<option value="note">{$i18n.t('Import as a plain note')}</option>
					<option value="skip">{$i18n.t('Skip it')}</option>
				</select>
			</label>
		</div>

		{#if preview}
			<div class="flex flex-col gap-2 rounded-xl bg-base-50 p-3 dark:bg-base-850">
				<div>
					{#if preview.new_wiki}
						{$i18n.t('A new wiki "{{name}}" is set up in this folder.', {
							name: preview.wiki_name
						})}
					{:else}
						{$i18n.t('Imports into the wiki "{{name}}".', { name: preview.wiki_name })}
					{/if}
					{#if preview.okf_version}
						<span class="text-xs text-base-500">OKF {preview.okf_version}</span>
					{/if}
				</div>
				<div class="text-xs text-base-600 dark:text-base-400">
					{$i18n.t('{{create}} new, {{update}} updated, {{copy}} copies, {{skip}} skipped', {
						...preview.summary
					})}
				</div>
				{#if errors.length || warnings.length}
					<details class="text-xs">
						<summary class="cursor-pointer {errors.length ? 'text-red-600 dark:text-red-400' : ''}">
							{$i18n.t('{{errors}} errors, {{warnings}} warnings in the bundle', {
								errors: errors.length,
								warnings: warnings.length
							})}
						</summary>
						<ul class="mt-1 max-h-32 overflow-y-auto">
							{#each [...errors, ...warnings] as issue}
								<li><code>{issue.path}</code>: {issue.message}</li>
							{/each}
						</ul>
					</details>
				{/if}
			</div>

			<ul class="flex max-h-72 flex-col gap-px overflow-y-auto">
				{#each noteItems as item (item.path)}
					<li
						class="flex items-center gap-2 rounded-lg px-2 py-1 hover:bg-base-50 dark:hover:bg-base-850"
					>
						<div class="min-w-0 flex-1">
							<div class="truncate">{item.title ?? item.path}</div>
							<div class="truncate text-xs text-base-500">
								{item.path}{item.conflict ? ` · ${$i18n.t('exists already')}` : ''}{item.kind ===
								'page'
									? ` · ${$i18n.t('page')}`
									: ''}
							</div>
						</div>
						{#if item.conflict && item.kind !== 'page'}
							<select
								class={select}
								value={overrides[item.path] ?? item.action}
								on:change={(event) => {
									overrides = {
										...overrides,
										[item.path]: event.currentTarget.value as ConflictAction
									};
									loadPreview();
								}}
							>
								<option value="update">{$i18n.t('Update')}</option>
								<option value="skip">{$i18n.t('Skip')}</option>
								<option value="copy">{$i18n.t('Copy')}</option>
							</select>
						{:else}
							<span class="shrink-0 text-xs text-base-500">{actionLabel(item.action)}</span>
						{/if}
					</li>
				{/each}
			</ul>
			{#if otherItems.length}
				<details class="text-xs text-base-500">
					<summary class="cursor-pointer">
						{$i18n.t('{{count}} other files are not imported as notes', {
							count: otherItems.length
						})}
					</summary>
					<ul class="mt-1 max-h-32 overflow-y-auto">
						{#each otherItems as item (item.path)}
							<li><code>{item.path}</code>{item.reason ? `: ${item.reason}` : ''}</li>
						{/each}
					</ul>
				</details>
			{/if}
		{/if}

		<div class="flex justify-end gap-2">
			<button
				type="button"
				class="rounded-full px-4 py-1.5 hover:bg-base-100 dark:hover:bg-base-850"
				on:click={() => (show = false)}>{$i18n.t('Cancel')}</button
			>
			{#if !preview}
				<button
					type="button"
					class="flex items-center gap-2 rounded-full bg-black px-4 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-black"
					disabled={!file || busy}
					on:click={loadPreview}
				>
					{#if busy}<Spinner className="size-3" />{/if}
					{$i18n.t('Preview')}
				</button>
			{:else}
				<button
					type="button"
					class="flex items-center gap-2 rounded-full bg-black px-4 py-1.5 text-white disabled:opacity-50 dark:bg-white dark:text-black"
					disabled={busy}
					on:click={runImport}
				>
					{#if busy}<Spinner className="size-3" />{/if}
					{$i18n.t('Import')}
				</button>
			{/if}
		</div>
	</div>
</Modal>
