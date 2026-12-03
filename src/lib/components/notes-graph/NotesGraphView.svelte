<script lang="ts">
	// fork:notes-graph – force-directed canvas graph of notes and their links.
	import { onDestroy, onMount } from 'svelte';
	import type { GraphNode, NotesGraph } from '$lib/apis/notes-graph';

	export let graph: NotesGraph = { nodes: [], edges: [] };
	export let centerId: string | null = null;
	// Ids to show prominently (e.g. search matches); others fade when set.
	export let highlightIds: Set<string> | null = null;
	export let onOpen: (node: GraphNode) => void = () => {};
	export let height = 400;

	let container: HTMLDivElement;
	let instance: any = null;
	let resizeObserver: ResizeObserver | null = null;
	let hoveredId: string | null = null;
	let neighbours = new Map<string, Set<string>>();

	const COLORS = {
		own: '#3b82f6',
		shared: '#8b5cf6',
		ghost: '#9ca3af',
		center: '#f59e0b'
	};

	const isDark = () => document.documentElement.classList.contains('dark');

	const nodeColor = (node: GraphNode) => {
		if (node.id === centerId) return COLORS.center;
		if (node.type === 'ghost') return COLORS.ghost;
		return node.own === false ? COLORS.shared : COLORS.own;
	};

	const dimmed = (node: GraphNode) => {
		if (hoveredId) return node.id !== hoveredId && !neighbours.get(hoveredId)?.has(node.id);
		if (highlightIds) return !highlightIds.has(node.id);
		return false;
	};

	const toData = (data: NotesGraph) => {
		neighbours = new Map();
		for (const edge of data.edges) {
			if (!neighbours.has(edge.source)) neighbours.set(edge.source, new Set());
			if (!neighbours.has(edge.target)) neighbours.set(edge.target, new Set());
			neighbours.get(edge.source)!.add(edge.target);
			neighbours.get(edge.target)!.add(edge.source);
		}
		return {
			nodes: data.nodes.map((node) => ({ ...node })),
			links: data.edges.map((edge) => ({ ...edge }))
		};
	};

	const radius = (node: GraphNode) => 3 + Math.sqrt(node.degree ?? 0) * 1.6;

	const drawNode = (node: any, ctx: CanvasRenderingContext2D, scale: number) => {
		const r = radius(node);
		const faded = dimmed(node);
		ctx.globalAlpha = faded ? 0.15 : 1;
		ctx.beginPath();
		ctx.arc(node.x, node.y, r, 0, 2 * Math.PI);
		if (node.type === 'ghost') {
			ctx.strokeStyle = COLORS.ghost;
			ctx.lineWidth = 1 / scale;
			ctx.setLineDash([2 / scale, 2 / scale]);
			ctx.stroke();
			ctx.setLineDash([]);
		} else {
			ctx.fillStyle = nodeColor(node);
			ctx.fill();
		}
		const showLabel =
			scale > 1.4 || node.id === centerId || node.id === hoveredId || (!faded && !!highlightIds);
		if (showLabel) {
			const fontSize = 11 / scale;
			ctx.font = `${fontSize}px system-ui, sans-serif`;
			ctx.textAlign = 'center';
			ctx.textBaseline = 'top';
			ctx.fillStyle = isDark() ? '#e5e7eb' : '#374151';
			ctx.fillText(node.title, node.x, node.y + r + 2 / scale);
		}
		ctx.globalAlpha = 1;
	};

	const render = (data: NotesGraph) => {
		if (!instance) return;
		instance.graphData(toData(data));
		setTimeout(() => instance?.zoomToFit(400, 40), 600);
	};

	$: if (instance) render(graph);
	$: if (instance && height) {
		instance.height(height);
		instance.zoomToFit(0, 40);
	}

	onMount(async () => {
		const { default: ForceGraph } = await import('force-graph');
		instance = new ForceGraph(container)
			.width(container.clientWidth)
			.height(height)
			.backgroundColor('rgba(0,0,0,0)')
			// Keep drawing after the layout settles, so hover and search highlights show at once.
			.autoPauseRedraw(false)
			.minZoom(0.2)
			.maxZoom(3)
			.nodeId('id')
			.nodeLabel((node: any) => node.title)
			.nodeCanvasObject(drawNode)
			.nodePointerAreaPaint((node: any, color: string, ctx: CanvasRenderingContext2D) => {
				ctx.fillStyle = color;
				ctx.beginPath();
				ctx.arc(node.x, node.y, radius(node) + 2, 0, 2 * Math.PI);
				ctx.fill();
			})
			.linkColor((link: any) => {
				const source = typeof link.source === 'object' ? link.source.id : link.source;
				const target = typeof link.target === 'object' ? link.target.id : link.target;
				const active = hoveredId && (source === hoveredId || target === hoveredId);
				if (active) return '#3b82f6';
				return isDark() ? 'rgba(156,163,175,0.35)' : 'rgba(107,114,128,0.35)';
			})
			.linkWidth((link: any) => Math.min(3, 0.6 + Math.log2(link.weight ?? 1)))
			.linkDirectionalArrowLength(3)
			.linkDirectionalArrowRelPos(1)
			.onNodeHover((node: any) => {
				hoveredId = node?.id ?? null;
				container.style.cursor = node ? 'pointer' : '';
			})
			.onNodeClick((node: any) => onOpen(node))
			.cooldownTicks(200);
		resizeObserver = new ResizeObserver(() => instance?.width(container.clientWidth));
		resizeObserver.observe(container);
		render(graph);
	});

	onDestroy(() => {
		resizeObserver?.disconnect();
		instance?._destructor?.();
		instance = null;
	});
</script>

<div bind:this={container} class="w-full overflow-hidden" style="height: {height}px"></div>
