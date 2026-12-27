<script lang="ts">
  // What a commit would hold, or a pull bring, drawn on the canvas: one picture per tab with both versions in it.
  import { Background, BackgroundVariant, Controls, SvelteFlow, ViewportPortal, type Edge, type Node } from '@xyflow/svelte';
  import { ArrowDown, Boxes, LoaderCircle, Workflow, X } from '@lucide/svelte';
  import { api } from '../api';
  import { findType, typeOf } from '../catalog.svelte';
  import { GROUP_PAD, GROUP_TITLE } from '../stores/flows.svelte';
  import { ui } from '../stores/ui.svelte';
  import { edgeFromApi, type ApiNode } from '../types';
  import type { CodeFormat } from './codefield';
  import DiffNode from './DiffNode.svelte';
  import { NODE_SIZE } from './dropposition';
  import { graphDiffs, type Flows, type State } from './flowdiff';
  import { changeMark, type GitStatus } from './git';
  import TextDiff from './TextDiff.svelte';

  let { incoming, blocked = '', onclose, onpull }: { incoming: boolean; blocked?: string; onclose: () => void; onpull: () => void } = $props();

  interface Answer {
    from: Flows;
    to: Flows;
    files: GitStatus['changes'];
    ahead?: number;
    behind?: number;
  }
  let got = $state.raw<Answer | null>(null);
  let failed = $state('');
  let tabId = $state('');
  let nodeId = $state('');

  $effect(() => {
    (incoming ? api.post<Answer>('/api/git/incoming') : api.get<Answer>('/api/git/diff')).then((r) => (got = r)).catch((e) => (failed = String(e?.message ?? e)));
  });

  const graphs = $derived(got ? graphDiffs(got.from, got.to) : []);
  const graph = $derived(graphs.find((g) => g.id === tabId) ?? graphs[0]);
  const chosen = $derived(graph?.nodes.find((n) => n.node.id === nodeId));
  /** the changes that are in no tab */
  const others = $derived((got?.files ?? []).filter((f) => !/^(flows|subflows)\//.test(f.path)));

  const subflowLabel = (type: string) => [...(got?.to.subflows ?? []), ...(got?.from.subflows ?? [])].find((s) => `subflow:${s.id}` === type)?.label;
  const nameOf = (n: ApiNode) => String(n.config.name || '').trim() || subflowLabel(n.type) || typeOf(n.type).label;

  const COLORS: Record<State, string> = { added: 'var(--ok)', removed: 'var(--danger)', changed: '#f5a524', same: 'var(--border-strong)' };
  const nodes = $derived<Node[]>(
    (graph?.nodes ?? []).map(({ node, state }) => ({
      id: node.id,
      type: 'diff',
      position: { x: node.x, y: node.y },
      data: {
        type: node.type,
        config: node.config,
        disabled: node.disabled,
        state,
        label: nameOf(node),
        outs: Math.max(0, ...graph!.edges.filter((e) => e.edge.source === node.id && !e.edge.service).map((e) => e.edge.output + 1)),
        slots: [...new Set(graph!.edges.filter((e) => e.edge.target === node.id && e.edge.service).map((e) => e.edge.service!))],
      },
    })),
  );
  const edges = $derived<Edge[]>(
    (graph?.edges ?? []).map(({ edge, state }, i) => ({
      ...edgeFromApi(edge),
      id: String(i),
      type: 'default',
      style: `stroke: ${COLORS[state]}; stroke-width: ${state === 'same' ? 1.5 : 2.5}px;${state === 'removed' || edge.disabled ? ' stroke-dasharray: 6 5;' : ''}`,
    })),
  );
  const frames = $derived(
    (graph?.groups ?? []).flatMap((g) => {
      const ns = graph!.nodes.filter((n) => g.nodes.includes(n.node.id)).map((n) => n.node);
      if (!ns.length) return [];
      const [x, y] = [Math.min(...ns.map((n) => n.x)) - GROUP_PAD, Math.min(...ns.map((n) => n.y)) - GROUP_PAD - GROUP_TITLE];
      const w = Math.max(...ns.map((n) => n.x)) + NODE_SIZE.width + GROUP_PAD - x;
      const h = Math.max(...ns.map((n) => n.y)) + NODE_SIZE.height + GROUP_PAD - y;
      return [{ g, x, y, w, h }];
    }),
  );

  const isSetting = (w: string) => !!chosen && (w in chosen.node.config || w in (chosen.before?.config ?? {}));
  const show = (v: unknown) => (v === undefined ? '(none)' : typeof v === 'string' ? v || '(empty)' : JSON.stringify(v, null, 1));
  const long = (a: unknown, b: unknown) => [a, b].some((v) => typeof v === 'string' && v.includes('\n'));
  const formatOf = (type: string, key: string) => (findType(type)?.config.properties[key]?.format ?? 'template') as CodeFormat;
  const text = (v: unknown) => (typeof v === 'string' ? v : v === undefined ? '' : JSON.stringify(v, null, 1));

  function keydown(e: KeyboardEvent) {
    if (e.key !== 'Escape') return;
    e.stopImmediatePropagation(); // this window only, not the dialog under it
    onclose();
  }
</script>

<svelte:window onkeydowncapture={keydown} />

<div class="window" role="dialog" aria-modal="true" aria-label={incoming ? 'What a pull would bring' : 'Changes since the last commit'}>
  <header>
    <h2>{incoming ? 'What a pull would bring' : 'Changes since the last commit'}</h2>
    <span class="legend"><i class="added"></i> added <i class="changed"></i> changed <i class="removed"></i> removed</span>
    {#if incoming && got?.behind}
      {#if blocked && !got.ahead}<span class="muted">{blocked}</span>{/if}
      <button class="btn btn-primary btn-sm" onclick={onpull} disabled={!!blocked || !!got.ahead} title={blocked || 'Bring these commits, and deploy them'}><ArrowDown size={13} /> Pull and deploy</button>
    {/if}
    <button class="close" onclick={onclose} aria-label="Close"><X size={16} /></button>
  </header>

  {#if failed}
    <p class="empty" role="alert">{failed}</p>
  {:else if !got}
    <p class="empty"><LoaderCircle size={15} class="spin" /> {incoming ? 'Asking the remote…' : 'Comparing…'}</p>
  {:else}
    {#if incoming && got.ahead && got.behind}
      <p class="note">This project has {got.ahead} commit{got.ahead > 1 ? 's' : ''} the remote does not: Wirefly cannot pull. Merge them with git first.</p>
    {/if}
    {#if !graphs.length && !others.length}
      <p class="empty">{incoming ? 'Nothing new on the remote.' : 'Nothing changed: the flows are as in the last commit.'}</p>
    {:else}
      <div class="body">
        <nav aria-label="What differs">
          {#each graphs as g (g.id)}
            <button class="tab" class:on={g === graph} onclick={() => ((tabId = g.id), (nodeId = ''))}>
              {#if g.subflow}<Boxes size={14} />{:else}<Workflow size={14} />{/if}
              <span class="grow">{g.label}</span>
              {#if g.state !== 'changed'}<span class="word {g.state}">{g.state}</span>{:else if g.count}<span class="muted">{g.count}</span>{/if}
            </button>
          {:else}
            <p class="muted pad">No flow differs.</p>
          {/each}
          {#if others.length}
            <h3>Other files</h3>
            <ul>
              {#each others as f (f.path)}<li><span class="word {f.change}">{changeMark(f.change)}</span> {f.path}</li>{/each}
            </ul>
          {/if}
        </nav>
        <div class="canvas">
          {#if graph}
            {#if graph.notes.length}<p class="notes">{graph.notes.join(', ')}</p>{/if}
            {#key graph.id}
              <SvelteFlow
                {nodes}
                {edges}
                nodeTypes={{ diff: DiffNode as never }}
                colorMode={ui.theme}
                fitView
                fitViewOptions={{ padding: 0.2, maxZoom: 1 }}
                minZoom={0.1}
                nodesDraggable={false}
                nodesConnectable={false}
                deleteKey={null}
                onnodeclick={({ node }) => (nodeId = node.id)}
                onpaneclick={() => (nodeId = '')}
                proOptions={{ hideAttribution: true }}
              >
                <Background variant={BackgroundVariant.Dots} gap={20} />
                <Controls showLock={false} />
                <ViewportPortal target="back">
                  {#each frames as f (f.g.id)}
                    <div class="frame" style:--c={f.g.color || 'var(--text-3)'} style:transform="translate({f.x}px, {f.y}px)" style:width="{f.w}px" style:height="{f.h}px">{f.g.label || 'Group'}</div>
                  {/each}
                </ViewportPortal>
              </SvelteFlow>
            {/key}
          {/if}
        </div>
        {#if chosen}
          <aside aria-label="The node's changes">
            <h3>{nameOf(chosen.node)}</h3>
            <p class="muted">{typeOf(chosen.node.type).label} · <span class="word {chosen.state}">{chosen.state === 'same' ? 'not changed' : chosen.state}</span></p>
            {#each chosen.what as w (w)}
              {#if chosen.before && isSetting(w)}
                {@const [a, b] = [chosen.before.config[w], chosen.node.config[w]]}
                <h4>{w}</h4>
                {#if long(a, b)}
                  {#key `${nodeId} ${w}`}<TextDiff before={text(a)} after={text(b)} format={formatOf(chosen.node.type, w)} />{/key}
                {:else}
                  <pre class="removed">{show(a)}</pre>
                  <pre class="added">{show(b)}</pre>
                {/if}
              {:else}
                <h4>{w === 'type' ? `type: ${chosen.before?.type} → ${chosen.node.type}` : w}</h4>
              {/if}
            {/each}
          </aside>
        {/if}
      </div>
    {/if}
  {/if}
</div>

<style>
  .window { position: fixed; inset: 3vh 2vw; z-index: 60; display: flex; flex-direction: column; border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--surface); box-shadow: var(--shadow-lg); overflow: hidden; }
  header { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; padding: 10px 16px; border-bottom: 1px solid var(--border); }
  h2 { margin: 0; font-size: 14px; }
  h3 { margin: 0; font-size: 13px; overflow-wrap: anywhere; }
  h4 { margin: 14px 0 4px; font-size: 12px; }
  .legend { flex: 1; font-size: 12px; color: var(--text-2); }
  .legend i { display: inline-block; width: 9px; height: 9px; margin-left: 10px; border-radius: 3px; background: var(--c); }
  .added { --c: var(--ok); }
  .removed, .deleted { --c: var(--danger); }
  .changed, .modified, .renamed { --c: #f5a524; }
  .word { color: var(--c, var(--text-3)); font-size: 11.5px; font-weight: 600; }
  header .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .close { display: grid; place-items: center; width: 30px; height: 30px; border: 0; border-radius: 8px; background: none; color: var(--text-2); cursor: pointer; }
  .close:hover { background: var(--surface-2); }
  .empty { margin: auto; padding: 24px; color: var(--text-2); }
  .note { margin: 0; padding: 8px 16px; font-size: 12.5px; background: color-mix(in srgb, #f5a524 12%, transparent); }
  .body { flex: 1; display: flex; min-height: 0; }
  nav { width: 210px; flex: none; padding: 8px; border-right: 1px solid var(--border); overflow-y: auto; font-size: 12.5px; }
  nav h3 { margin: 14px 8px 4px; font-size: 11.5px; color: var(--text-3); }
  nav ul { margin: 0; padding: 0 8px; list-style: none; overflow-wrap: anywhere; }
  .tab { display: flex; align-items: center; gap: 8px; width: 100%; padding: 7px 8px; border: 0; border-radius: 8px; background: none; color: var(--text); font: inherit; text-align: left; cursor: pointer; }
  .tab.on { background: color-mix(in srgb, var(--accent) 12%, transparent); }
  .grow { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .muted { color: var(--text-3); font-size: 12px; }
  .pad { padding: 0 8px; }
  .canvas { position: relative; flex: 1; min-width: 0; }
  .notes { position: absolute; top: 10px; left: 10px; z-index: 5; margin: 0; padding: 4px 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); font-size: 12px; }
  .frame { position: absolute; padding: 5px 10px; border: 1px solid color-mix(in srgb, var(--c) 45%, transparent); border-radius: 14px; background: color-mix(in srgb, var(--c) 6%, transparent); color: var(--text-2); font-size: 11.5px; pointer-events: none; }
  aside { width: 380px; flex: none; padding: 14px 16px; border-left: 1px solid var(--border); overflow-y: auto; }
  aside p { margin: 2px 0; }
  pre { margin: 0 0 4px; padding: 6px 9px; border-left: 3px solid var(--c); border-radius: 4px; background: color-mix(in srgb, var(--c) 10%, transparent); font-size: 12px; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 220px; overflow-y: auto; }
  .empty :global(.spin) { animation: spin 0.9s linear infinite; vertical-align: -3px; }
  @keyframes spin { to { rotate: 360deg; } }
  @media (max-width: 800px) {
    .body { flex-direction: column; }
    nav, aside { width: auto; max-height: 32%; border: 0; border-block: 1px solid var(--border); }
  }
</style>
