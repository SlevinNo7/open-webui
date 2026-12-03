<script lang="ts">
	// fork:notes-graph – sets up a notes folder as an LLM wiki and edits the wiki's settings.
	// Rights come from the folder: readers see the settings, writers change them. The server
	// checks every change again; this dialog only hides what the user may not do.
	import { getContext } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { models, user } from '$lib/stores';
	import { getKnowledgeBases } from '$lib/apis/knowledge';
	import {
		createWiki,
		deleteWiki,
		getWikiUserConfig,
		updateWiki,
		type Wiki,
		type WikiConfig,
		type WikiConfigPatch,
		type WikiUserConfig
	} from '$lib/apis/notes-graph/wiki';
	import Modal from '$lib/components/common/Modal.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import XMark from '$lib/components/icons/XMark.svelte';
	import WikiMaintenancePanel from './WikiMaintenancePanel.svelte';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	export let show = false;
	export let folder: { id: string; name: string; write: boolean; own?: boolean };
	/** The folder's wiki, or null to set one up. */
	export let wiki: Wiki | null = null;
	export let onChange: (wiki: Wiki | null) => void = () => {};

	let userConfig: WikiUserConfig | null = null;
	let knowledgeBases: { id: string; name: string }[] = [];
	let loading = false;
	let saving = false;
	let showDelete = false;
	let showAdvanced = false;

	let name = '';
	let config: WikiConfig | null = null;
	let typesText = '';
	let staleDays = '';

	$: readOnly = !folder?.write;
	$: canDelete = !!wiki && ($user?.role === 'admin' || wiki.user_id === $user?.id || !!folder?.own);
	$: allowedModels = (userConfig?.allowed_models ?? []).length
		? ($models ?? []).filter((model) => userConfig?.allowed_models.includes(model.id))
		: ($models ?? []);
	$: defaultModelName = userConfig?.default_model
		? (($models ?? []).find((model) => model.id === userConfig?.default_model)?.name ??
			userConfig.default_model)
		: null;

	const init = async () => {
		loading = true;
		showAdvanced = false;
		try {
			userConfig = await getWikiUserConfig(localStorage.token);
		} catch (error) {
			toast.error(`${error}`);
			userConfig = null;
		}
		config = structuredClone(wiki?.config ?? userConfig?.defaults ?? null);
		name = wiki?.name ?? folder?.name ?? '';
		typesText = (config?.types ?? []).join(', ');
		staleDays = config?.stale_after_days ? `${config.stale_after_days}` : '';
		loading = false;

		getKnowledgeBases(localStorage.token)
			.then((result) => {
				const items = Array.isArray(result) ? result : (result?.items ?? []);
				knowledgeBases = items.map((item: { id: string; name: string }) => ({
					id: item.id,
					name: item.name
				}));
			})
			.catch(() => {
				knowledgeBases = [];
			});
	};

	$: if (show) init();

	const toggleKnowledge = (id: string) => {
		if (!config) return;
		const ids = new Set(config.knowledge_ids);
		if (!ids.delete(id)) ids.add(id);
		config.knowledge_ids = [...ids];
	};

	const patch = (): WikiConfigPatch | null => {
		if (!config) return null;
		const days = parseInt(staleDays, 10);
		return {
			description: config.description.trim(),
			license: config.license?.trim() || null,
			model: config.model || null,
			instructions: config.instructions,
			types: typesText
				.split(',')
				.map((type) => type.trim())
				.filter(Boolean),
			knowledge_ids: config.knowledge_ids,
			allow_url_ingest: config.allow_url_ingest,
			allow_chat_ingest: config.allow_chat_ingest,
			autonomy: config.autonomy,
			lint_schedule: config.lint_schedule,
			lint_with_ai: config.lint_with_ai,
			actor_naming: config.actor_naming,
			stale_after_days: Number.isFinite(days) && days > 0 ? days : null,
			export: { ...config.export }
		};
	};

	const submit = async () => {
		if (readOnly || !config) return;
		const trimmed = name.trim();
		if (!trimmed) {
			toast.error($i18n.t('Please enter a name.'));
			return;
		}
		saving = true;
		try {
			const result = wiki
				? await updateWiki(localStorage.token, wiki.id, { name: trimmed, config: patch() ?? {} })
				: await createWiki(localStorage.token, folder.id, trimmed, patch() ?? {});
			toast.success(wiki ? $i18n.t('Wiki settings saved.') : $i18n.t('Wiki set up.'));
			onChange(result);
			show = false;
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			saving = false;
		}
	};

	const remove = async () => {
		if (!wiki) return;
		try {
			await deleteWiki(localStorage.token, wiki.id);
			toast.success($i18n.t('Wiki removed. The notes stay.'));
			onChange(null);
			show = false;
		} catch (error) {
			toast.error(`${error}`);
		}
	};

	const field =
		'w-full rounded-lg border border-base-100 bg-transparent px-2.5 py-1.5 text-sm outline-hidden placeholder:text-base-300 focus:border-base-300 disabled:opacity-60 dark:border-base-800 dark:placeholder:text-base-700 dark:focus:border-base-700';
	const select =
		'h-8 w-full rounded-lg border border-base-100 bg-transparent px-2 text-sm outline-hidden disabled:opacity-60 dark:border-base-800 dark:bg-base-900';
	const label = 'mb-1 block text-xs text-base-500';
	const hint = 'mt-1 text-[0.6875rem] text-base-400 dark:text-base-600';
	const row = 'flex items-center justify-between gap-4 text-sm';
	const section = 'mt-4 mb-2 text-xs font-medium text-base-700 dark:text-base-300';
</script>

<Modal ariaLabel={wiki ? $i18n.t('Wiki settings') : $i18n.t('Set up as wiki')} size="md" bind:show>
	<div class="dark:text-base-200">
		<div class="flex items-center justify-between px-4 pt-3 pb-1">
			<div class="min-w-0">
				<div class="truncate text-sm">
					{wiki ? $i18n.t('Wiki settings') : $i18n.t('Set up as wiki')}
				</div>
				<div class="truncate text-xs text-base-500">
					{$i18n.t('Folder')}: {folder?.name}
				</div>
			</div>
			<button
				type="button"
				aria-label={$i18n.t('Close')}
				class="rounded-lg py-1 text-base-500 transition hover:text-base-700 dark:text-base-400 dark:hover:text-base-200"
				on:click={() => (show = false)}
			>
				<XMark className="size-4" />
			</button>
		</div>

		{#if loading || !config}
			<div class="flex justify-center py-10">
				{#if loading}
					<Spinner className="size-5" />
				{:else}
					<span class="text-sm text-base-500">{$i18n.t('Wikis are not available.')}</span>
				{/if}
			</div>
		{:else}
			<form class="px-4 pb-4" on:submit|preventDefault={submit}>
				{#if !wiki}
					<p class="mb-3 text-xs text-base-500">
						{$i18n.t(
							'The folder and its subfolders become a wiki that an AI model maintains: it ingests sources, answers questions from the wiki and checks it. Notes stay normal notes.'
						)}
					</p>
				{/if}
				{#if userConfig && !userConfig.available}
					<p role="alert" class="mb-3 text-xs text-red-600 dark:text-red-400">
						{$i18n.t('Wikis are switched off or not allowed for you.')}
					</p>
				{/if}
				{#if readOnly}
					<p class="mb-3 text-xs text-base-500">
						{$i18n.t(
							'You can read this wiki. Only people who may write to the folder can change it.'
						)}
					</p>
				{/if}

				<fieldset disabled={readOnly || saving} class="flex flex-col gap-3">
					<div>
						<label for="wiki-name" class={label}>{$i18n.t('Name')}</label>
						<input id="wiki-name" class={field} bind:value={name} autocomplete="off" />
					</div>

					<div>
						<label for="wiki-description" class={label}>{$i18n.t('Description')}</label>
						<textarea
							id="wiki-description"
							class={field}
							rows="2"
							bind:value={config.description}
							placeholder={$i18n.t('What this wiki is about (exported to index.md)')}
						></textarea>
					</div>

					<div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
						<div>
							<label for="wiki-model" class={label}>{$i18n.t('Model')}</label>
							<select id="wiki-model" class={select} bind:value={config.model}>
								<option value={null}
									>{defaultModelName
										? $i18n.t('Default ({{name}})', { name: defaultModelName })
										: $i18n.t('Default')}</option
								>
								{#each allowedModels as model (model.id)}
									<option value={model.id}>{model.name ?? model.id}</option>
								{/each}
							</select>
						</div>
						<div>
							<label for="wiki-autonomy" class={label}>{$i18n.t('How the AI writes')}</label>
							<select id="wiki-autonomy" class={select} bind:value={config.autonomy}>
								<option value="autonomous">{$i18n.t('Autonomous')}</option>
								<option value="draft">{$i18n.t('Drafts')}</option>
								<option value="suggest">{$i18n.t('Suggestions')}</option>
							</select>
						</div>
					</div>
					<p class="-mt-2 {hint}">
						{#if config.autonomy === 'autonomous'}
							{$i18n.t('The AI writes directly. Every change is logged and can be undone.')}
						{:else if config.autonomy === 'draft'}
							{$i18n.t(
								'New pages are created as drafts; changes to existing pages wait for review.'
							)}
						{:else}
							{$i18n.t('Every change waits in a review list until someone accepts it.')}
						{/if}
					</p>

					<div>
						<label for="wiki-instructions" class={label}>{$i18n.t('Wiki instructions')}</label>
						<textarea
							id="wiki-instructions"
							class="{field} font-mono text-xs"
							rows="8"
							bind:value={config.instructions}
						></textarea>
						<p class={hint}>
							{$i18n.t('Purpose, page types, style and naming for the AI. Exported as AGENTS.md.')}
						</p>
					</div>

					<div>
						<label for="wiki-types" class={label}>{$i18n.t('Page types')}</label>
						<input
							id="wiki-types"
							class={field}
							bind:value={typesText}
							placeholder={$i18n.t('Comma separated')}
						/>
					</div>

					<div class={section}>{$i18n.t('Sources')}</div>
					<div class={row}>
						<span id="wiki-url-label">{$i18n.t('Ingest web pages (URL)')}</span>
						<Switch
							ariaLabelledbyId="wiki-url-label"
							bind:state={config.allow_url_ingest}
							disabled={readOnly || !userConfig?.allow_url_ingest}
						/>
					</div>
					{#if !userConfig?.allow_url_ingest}
						<p class="-mt-2 {hint}">{$i18n.t('Switched off by an admin.')}</p>
					{/if}
					<div class={row}>
						<span id="wiki-chat-label">{$i18n.t('Take chats into the wiki')}</span>
						<Switch
							ariaLabelledbyId="wiki-chat-label"
							bind:state={config.allow_chat_ingest}
							disabled={readOnly}
						/>
					</div>
					<div>
						<div class={label}>{$i18n.t('Inbox knowledge bases')}</div>
						{#if knowledgeBases.length}
							<div
								class="max-h-28 overflow-y-auto rounded-lg border border-base-100 px-2 py-1 dark:border-base-800"
							>
								{#each knowledgeBases as kb (kb.id)}
									<label class="flex items-center gap-2 py-0.5 text-sm">
										<input
											type="checkbox"
											checked={config.knowledge_ids.includes(kb.id)}
											on:change={() => toggleKnowledge(kb.id)}
										/>
										<span class="truncate">{kb.name}</span>
									</label>
								{/each}
							</div>
						{:else}
							<p class={hint}>{$i18n.t('No knowledge bases available.')}</p>
						{/if}
						<p class={hint}>
							{$i18n.t('New files in these knowledge bases are ingested automatically.')}
						</p>
					</div>

					<div class={section}>{$i18n.t('Maintenance')}</div>
					<div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
						<div>
							<label for="wiki-lint" class={label}>{$i18n.t('Check the wiki')}</label>
							<select
								id="wiki-lint"
								class={select}
								bind:value={config.lint_schedule}
								disabled={readOnly || !userConfig?.allow_schedules}
							>
								<option value="off">{$i18n.t('Only on request')}</option>
								<option value="daily">{$i18n.t('Daily')}</option>
								<option value="weekly">{$i18n.t('Weekly')}</option>
							</select>
						</div>
						<div class="flex items-end">
							<div class="{row} w-full pb-1.5">
								<span id="wiki-lint-ai-label">{$i18n.t('Also check with AI')}</span>
								<Switch
									ariaLabelledbyId="wiki-lint-ai-label"
									bind:state={config.lint_with_ai}
									disabled={readOnly}
								/>
							</div>
						</div>
					</div>

					{#if wiki}
						<!-- W11: check now and the last report -->
						<WikiMaintenancePanel wikiId={wiki.id} {readOnly} onOpenReport={() => (show = false)} />
					{/if}

					<button
						type="button"
						class="mt-2 self-start text-xs text-base-500 underline-offset-2 hover:underline"
						aria-expanded={showAdvanced}
						on:click={() => (showAdvanced = !showAdvanced)}
					>
						{showAdvanced ? $i18n.t('Hide OKF options') : $i18n.t('Show OKF options')}
					</button>

					{#if showAdvanced}
						<div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
							<div>
								<label for="wiki-license" class={label}>{$i18n.t('License')}</label>
								<input
									id="wiki-license"
									class={field}
									bind:value={config.license}
									placeholder="CC-BY-4.0"
								/>
							</div>
							<div>
								<label for="wiki-stale" class={label}>{$i18n.t('Review after (days)')}</label>
								<input
									id="wiki-stale"
									class={field}
									type="number"
									min="1"
									bind:value={staleDays}
									placeholder={$i18n.t('Never')}
								/>
							</div>
							<div>
								<label for="wiki-actor" class={label}>{$i18n.t('Name people as')}</label>
								<select id="wiki-actor" class={select} bind:value={config.actor_naming}>
									<option value="username">{$i18n.t('User name')}</option>
									<option value="pseudonym">{$i18n.t('Pseudonym')}</option>
								</select>
							</div>
							<div>
								<label for="wiki-links" class={label}>{$i18n.t('Links in the export')}</label>
								<select id="wiki-links" class={select} bind:value={config.export.link_style}>
									<option value="relative">{$i18n.t('Relative')}</option>
									<option value="root">{$i18n.t('From the bundle root')}</option>
								</select>
							</div>
						</div>
						<div class={row}>
							<span id="wiki-drafts-label">{$i18n.t('Export drafts')}</span>
							<Switch
								ariaLabelledbyId="wiki-drafts-label"
								bind:state={config.export.include_drafts}
								disabled={readOnly}
							/>
						</div>
						<div class={row}>
							<span id="wiki-deprecated-label">{$i18n.t('Export deprecated pages')}</span>
							<Switch
								ariaLabelledbyId="wiki-deprecated-label"
								bind:state={config.export.include_deprecated}
								disabled={readOnly}
							/>
						</div>
						<div class={row}>
							<span id="wiki-references-label">{$i18n.t('Export raw sources (references/)')}</span>
							<Switch
								ariaLabelledbyId="wiki-references-label"
								bind:state={config.export.include_references}
								disabled={readOnly}
							/>
						</div>
						<p class="-mt-2 {hint}">
							{$i18n.t('Off by default: sources may be protected by copyright.')}
						</p>
						<p class={hint}>{$i18n.t('OKF version')}: {config.okf_version}</p>
					{/if}
				</fieldset>

				<div class="mt-5 flex items-center justify-between gap-2">
					<div>
						{#if canDelete}
							<button
								type="button"
								class="rounded-full px-3 py-1.5 text-sm text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
								on:click={() => (showDelete = true)}
							>
								{$i18n.t('Remove wiki')}
							</button>
						{/if}
					</div>
					<div class="flex items-center gap-2">
						<button
							type="button"
							class="rounded-full px-3.5 py-1.5 text-sm text-base-600 hover:bg-base-50 dark:text-base-300 dark:hover:bg-base-850"
							on:click={() => (show = false)}
						>
							{readOnly ? $i18n.t('Close') : $i18n.t('Cancel')}
						</button>
						{#if !readOnly}
							<button
								type="submit"
								class="flex items-center gap-1.5 rounded-full bg-black px-3.5 py-1.5 text-sm text-white transition hover:bg-base-900 disabled:opacity-60 dark:bg-white dark:text-black dark:hover:bg-base-100"
								disabled={saving || (userConfig ? !userConfig.available : true)}
							>
								{#if saving}<Spinner className="size-3.5" />{/if}
								{wiki ? $i18n.t('Save') : $i18n.t('Set up wiki')}
							</button>
						{/if}
					</div>
				</div>
			</form>
		{/if}
	</div>
</Modal>

<ConfirmDialog
	bind:show={showDelete}
	title={$i18n.t('Remove wiki?')}
	message={$i18n.t(
		'The notes and folders stay. The wiki settings, sources, jobs, change history and log are deleted.'
	)}
	confirmLabel={$i18n.t('Remove')}
	onConfirm={remove}
/>
