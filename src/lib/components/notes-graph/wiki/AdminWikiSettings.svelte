<script lang="ts">
	// fork:notes-graph – Admin settings → Wiki: global switch, who may use wikis, allowed models
	// and limits for the wiki agent. Stored in the fork's wiki_settings table, not in config.py.
	import { getContext, onMount, tick } from 'svelte';
	import { toast } from 'svelte-sonner';

	import { models } from '$lib/stores';
	import { getGroups } from '$lib/apis/groups';
	import {
		getWikiSettings,
		updateWikiSettings,
		type WikiGlobalSettings
	} from '$lib/apis/notes-graph/wiki';
	import AdminSettingRow from '$lib/components/admin/Settings/AdminSettingRow.svelte';
	import AdminSettingSaveButton from '$lib/components/admin/Settings/AdminSettingSaveButton.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import Switch from '$lib/components/common/Switch.svelte';
	import { wikiUserConfig } from './wikiStore';

	const i18n = getContext<typeof import('$lib/i18n').default>('i18n');

	let loading = true;
	let saving = false;
	let settings: WikiGlobalSettings | null = null;
	let savedConfig: Record<string, any> | null = null;
	let groups: { id: string; name: string }[] = [];

	$: labels = {
		enabled: $i18n.t('Wikis'),
		access: $i18n.t('Who may use wikis'),
		group_ids: $i18n.t('Groups'),
		allowed_models: $i18n.t('Allowed models'),
		default_model: $i18n.t('Default model'),
		max_steps: $i18n.t('Steps per job'),
		max_tokens: $i18n.t('Tokens per job'),
		max_pages_per_ingest: $i18n.t('Pages per ingest'),
		max_source_mb: $i18n.t('Source size (MB)'),
		max_concurrent_jobs: $i18n.t('Jobs at the same time'),
		allow_schedules: $i18n.t('Scheduled checks'),
		min_schedule_interval_hours: $i18n.t('Shortest interval (hours)'),
		allow_url_ingest: $i18n.t('Ingest web pages (URL)')
	};

	const limits: { key: keyof WikiGlobalSettings; min: number; max: number }[] = [
		{ key: 'max_steps', min: 1, max: 500 },
		{ key: 'max_tokens', min: 1000, max: 10_000_000 },
		{ key: 'max_pages_per_ingest', min: 1, max: 200 },
		{ key: 'max_source_mb', min: 1, max: 1000 },
		{ key: 'max_concurrent_jobs', min: 1, max: 50 }
	];

	$: modelOptions = ($models ?? []).map((model) => ({
		id: model.id,
		name: model.name ?? model.id
	}));
	$: defaultModelOptions = settings?.allowed_models.length
		? modelOptions.filter((model) => settings?.allowed_models.includes(model.id))
		: modelOptions;

	onMount(async () => {
		try {
			settings = await getWikiSettings(localStorage.token);
		} catch (error) {
			toast.error(`${error}`);
		}
		getGroups(localStorage.token)
			.then(
				(result) =>
					(groups = (result ?? []).map((g: { id: string; name: string }) => ({
						id: g.id,
						name: g.name
					})))
			)
			.catch(() => (groups = []));
		loading = false;
		await tick();
		savedConfig = structuredClone(settings);
	});

	const toggleIn = (key: 'allowed_models' | 'group_ids', id: string) => {
		if (!settings) return;
		const ids = new Set(settings[key]);
		if (!ids.delete(id)) ids.add(id);
		settings[key] = [...ids];
		if (
			key === 'allowed_models' &&
			settings.default_model &&
			settings.allowed_models.length &&
			!settings.allowed_models.includes(settings.default_model)
		) {
			settings.default_model = null;
		}
	};

	const save = async () => {
		if (!settings) return;
		saving = true;
		try {
			settings = await updateWikiSettings(localStorage.token, {
				...settings,
				default_model: settings.default_model || null
			});
			savedConfig = structuredClone(settings);
			wikiUserConfig.set(null);
			toast.success($i18n.t('Settings saved successfully!'));
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			saving = false;
		}
	};

	const input =
		'h-7 w-24 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden transition-colors focus:border-blue-400 dark:border-base-0/[0.04] dark:bg-base-0/[0.03] dark:text-base-300 dark:focus:border-blue-500';
	const select =
		'h-7 rounded-lg border border-base-100/50 bg-base-50/40 px-2 text-xs text-base-700 outline-hidden dark:border-base-0/[0.04] dark:bg-base-900 dark:text-base-300';
	const hint = 'text-[0.6875rem] text-base-400 dark:text-base-600';
	const list =
		'max-h-36 overflow-y-auto rounded-lg border border-base-100/50 px-2 py-1 dark:border-base-0/[0.04]';
	const section = 'mt-3 text-xs font-medium text-base-700 dark:text-base-300';
</script>

<form class="flex h-full flex-col justify-between text-sm" on:submit|preventDefault={save}>
	<h2 class="mb-4 text-sm font-medium text-base-900 dark:text-base-0">{$i18n.t('Wiki')}</h2>

	<div class="scrollbar-hover min-h-0 flex-1 overflow-y-auto pr-1.5">
		{#if loading}
			<div class="flex justify-center py-8"><Spinner className="size-6" /></div>
		{:else if settings}
			<div class="flex flex-col gap-2.5">
				<AdminSettingRow let:labelId>
					<span slot="label">{$i18n.t('Wikis')}</span>
					<Switch ariaLabelledbyId={labelId} bind:state={settings.enabled} />
				</AdminSettingRow>
				<p class="-mt-1 {hint}">
					{$i18n.t(
						'Note folders can be set up as wikis that an AI model maintains (LLM wiki after the Open Knowledge Format). Needs notes and folders.'
					)}
				</p>

				{#if settings.enabled}
					<AdminSettingRow let:labelId>
						<span slot="label">{$i18n.t('Who may use wikis')}</span>
						<select class={select} aria-labelledby={labelId} bind:value={settings.access}>
							<option value="all">{$i18n.t('Everyone with access to notes')}</option>
							<option value="groups">{$i18n.t('Selected groups')}</option>
						</select>
					</AdminSettingRow>
					{#if settings.access === 'groups'}
						<div class={list}>
							{#each groups as group (group.id)}
								<label class="flex items-center gap-2 py-0.5 text-xs">
									<input
										type="checkbox"
										checked={settings.group_ids.includes(group.id)}
										on:change={() => toggleIn('group_ids', group.id)}
									/>
									<span class="truncate">{group.name}</span>
								</label>
							{:else}
								<p class={hint}>{$i18n.t('No groups yet.')}</p>
							{/each}
						</div>
						<p class="-mt-1 {hint}">{$i18n.t('Admins may always use wikis.')}</p>
					{/if}

					<div class={section}>{$i18n.t('Models')}</div>
					<div>
						<div class="mb-1 text-xs text-base-600 dark:text-base-400">
							{$i18n.t('Allowed models')}
						</div>
						<div class={list}>
							{#each modelOptions as model (model.id)}
								<label class="flex items-center gap-2 py-0.5 text-xs">
									<input
										type="checkbox"
										checked={settings.allowed_models.includes(model.id)}
										on:change={() => toggleIn('allowed_models', model.id)}
									/>
									<span class="truncate">{model.name}</span>
								</label>
							{:else}
								<p class={hint}>{$i18n.t('No models available.')}</p>
							{/each}
						</div>
						<p class="mt-1 {hint}">
							{$i18n.t('None selected: every model the person may use.')}
						</p>
					</div>
					<AdminSettingRow let:labelId>
						<span slot="label">{$i18n.t('Default model')}</span>
						<select
							class="{select} min-w-32 max-w-56"
							aria-labelledby={labelId}
							bind:value={settings.default_model}
						>
							<option value={null}>{$i18n.t('None')}</option>
							{#each defaultModelOptions as model (model.id)}
								<option value={model.id}>{model.name}</option>
							{/each}
						</select>
					</AdminSettingRow>

					<div class={section}>{$i18n.t('Limits')}</div>
					{#each limits as limit (limit.key)}
						<AdminSettingRow let:labelId>
							<span slot="label">{labels[limit.key]}</span>
							<input
								class={input}
								type="number"
								aria-labelledby={labelId}
								min={limit.min}
								max={limit.max}
								step="1"
								required
								bind:value={settings[limit.key]}
							/>
						</AdminSettingRow>
					{/each}

					<div class={section}>{$i18n.t('Sources and schedules')}</div>
					<AdminSettingRow let:labelId>
						<span slot="label">{$i18n.t('Ingest web pages (URL)')}</span>
						<Switch ariaLabelledbyId={labelId} bind:state={settings.allow_url_ingest} />
					</AdminSettingRow>
					<AdminSettingRow let:labelId>
						<span slot="label">{$i18n.t('Scheduled checks')}</span>
						<Switch ariaLabelledbyId={labelId} bind:state={settings.allow_schedules} />
					</AdminSettingRow>
					{#if settings.allow_schedules}
						<AdminSettingRow let:labelId>
							<span slot="label">{$i18n.t('Shortest interval (hours)')}</span>
							<input
								class={input}
								type="number"
								aria-labelledby={labelId}
								min="1"
								max="720"
								step="1"
								required
								bind:value={settings.min_schedule_interval_hours}
							/>
						</AdminSettingRow>
					{/if}
				{/if}
			</div>
		{/if}
	</div>

	{#if !loading && settings}
		<div class="flex justify-end pt-6 text-sm font-normal">
			<AdminSettingSaveButton {settings} {savedConfig} {labels} disabled={saving} />
		</div>
	{/if}
</form>
