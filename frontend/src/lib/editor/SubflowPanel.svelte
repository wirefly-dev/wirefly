<script lang="ts">
  import { Plus, Trash2, X, Crosshair, LogIn, LogOut, FileDown } from '@lucide/svelte';
  import { exportFlow } from './exportflow';
  import { flows, type FlowTab } from '../stores/flows.svelte';
  import { live } from '../stores/live.svelte';
  import { canvas } from './canvas';
  import type { ApiParam } from '../types';

  let { sf }: { sf: FlowTab } = $props();

  const instances = $derived(flows.instancesOf(sf.id));
  const inputs = $derived(sf.nodes.some((n) => n.data.type === 'subflow-in') ? 1 : 0);
  const outputs = $derived(
    Math.max(0, ...sf.nodes.filter((n) => n.data.type === 'subflow-out').map((n) => Number(n.data.config.port) || 1)),
  );
  const NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

  function setParams(params: ApiParam[]) {
    flows.updateSubflow(sf.id, { params });
  }
  function editParam(i: number, patch: Partial<ApiParam>) {
    setParams(sf.params.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  }
  function addParam() {
    let n = sf.params.length + 1;
    while (sf.params.some((p) => p.name === `param${n}`)) n++;
    setParams([...sf.params, { name: `param${n}`, label: '', type: 'str', default: '' }]);
  }
  function paramError(p: ApiParam, i: number): string {
    if (!NAME.test(p.name)) return 'letters, digits and _ — not starting with a digit';
    if (p.name === 'name') return '“name” is reserved';
    if (sf.params.some((q, j) => j !== i && q.name === p.name)) return 'already used';
    return '';
  }
  function remove() {
    if (!flows.deleteSubflow(sf.id)) {
      live.toast(`“${sf.label}” is used ${instances.length}× — delete its instances first`, 'warning', 4);
      return;
    }
    live.toast(`Subflow “${sf.label}” deleted — deploy to apply`, 'info', 3);
  }
</script>

{#if sf}
  <div class="head">
    <div class="icon"><sf.iconComponent size={18} /></div>
    <div class="meta">
      <div class="title">{sf.label || sf.id}</div>
      <div class="sub">
        Subflow · <LogIn size={11} /> {inputs} · <LogOut size={11} /> {outputs} · used {instances.length}×
      </div>
    </div>
    <div class="tools">
      <button class="btn btn-ghost btn-icon" title="Export subflow (Wirefly file)" aria-label="Export subflow" onclick={() => exportFlow(sf.id)}>
        <FileDown size={15} />
      </button>
      <button class="btn btn-ghost btn-icon danger" title="Delete subflow" onclick={remove}><Trash2 size={15} /></button>
      <button class="btn btn-ghost btn-icon" title="Close" onclick={() => flows.closeSubflow(sf.id)}><X size={15} /></button>
    </div>
  </div>
  <p class="desc">
    Drop an <b>input</b> and <b>output</b> port from the palette to give the subflow an input and outputs.
    Parameters are used inside as <code>${'{'}name{'}'}</code> in any text field, and as <code>env["name"]</code> in
    Function code.
  </p>

  <label class="field">
    <span>Name</span>
    <input value={sf.label} oninput={(e) => flows.updateSubflow(sf.id, { label: e.currentTarget.value })} />
  </label>
  <label class="field">
    <span>Icon <small>a <a href="https://lucide.dev/icons" target="_blank" rel="noreferrer">lucide</a> icon name</small></span>
    <input value={sf.icon} placeholder="boxes" oninput={(e) => flows.updateSubflow(sf.id, { icon: e.currentTarget.value.trim() || 'boxes' })} />
  </label>
  <label class="field">
    <span>Description <small>Markdown — the instance's help; first line = palette summary</small></span>
    <textarea rows="5" value={sf.description} oninput={(e) => flows.updateSubflow(sf.id, { description: e.currentTarget.value })}></textarea>
  </label>

  <div class="section">
    <span>Parameters</span>
    <button class="btn btn-ghost btn-sm" onclick={addParam}><Plus size={13} /> Add</button>
  </div>
  {#if sf.params.length === 0}
    <p class="hint">No parameter. Each instance gets a form with the parameters you add here.</p>
  {/if}
  {#each sf.params as p, i (i)}
    {@const err = paramError(p, i)}
    <div class="param" class:bad={err}>
      <div class="row">
        <input class="mono" title="Name, used as ${'{'}name{'}'}" value={p.name} oninput={(e) => editParam(i, { name: e.currentTarget.value })} />
        <select
          value={p.type}
          onchange={(e) => {
            const type = e.currentTarget.value as ApiParam['type'];
            editParam(i, { type, default: type === 'num' ? 0 : type === 'bool' ? false : '' });
          }}
        >
          <option value="str">text</option>
          <option value="num">number</option>
          <option value="bool">yes/no</option>
        </select>
        <button class="btn btn-ghost btn-icon danger" title="Remove" onclick={() => setParams(sf.params.filter((_, j) => j !== i))}>
          <Trash2 size={13} />
        </button>
      </div>
      <div class="row">
        <input placeholder="Label" value={p.label} oninput={(e) => editParam(i, { label: e.currentTarget.value })} />
        {#if p.type === 'bool'}
          <label class="check"><input type="checkbox" checked={p.default === true} onchange={(e) => editParam(i, { default: e.currentTarget.checked })} /> default</label>
        {:else if p.type === 'num'}
          <input type="number" placeholder="Default" value={p.default} oninput={(e) => editParam(i, { default: Number(e.currentTarget.value) })} />
        {:else}
          <input placeholder="Default" value={p.default} oninput={(e) => editParam(i, { default: e.currentTarget.value })} />
        {/if}
      </div>
      {#if err}<div class="err">{err}</div>{/if}
    </div>
  {/each}

  {#if instances.length}
    <div class="section"><span>Instances</span></div>
    {#each instances as { tab, node } (node.id)}
      <button class="instance" onclick={() => canvas.focusNode(node.id)}>
        <Crosshair size={12} />
        <span>{node.data.config.name || sf.label}</span>
        <span class="where">{tab.label}</span>
      </button>
    {/each}
  {/if}
{/if}

<style>
  .head {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }
  .icon {
    display: grid;
    place-items: center;
    width: 40px;
    height: 40px;
    border-radius: 11px;
    color: var(--cat-subflows);
    background: color-mix(in srgb, var(--cat-subflows) 14%, transparent);
  }
  .meta {
    flex: 1;
    min-width: 0;
  }
  .title {
    font-weight: 650;
    font-size: var(--text-lg);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sub {
    display: flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-xs);
    color: var(--text-3);
  }
  .tools {
    display: flex;
  }
  .danger:hover {
    color: var(--danger);
  }
  .desc {
    margin: var(--space-3) 0 var(--space-4);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .desc code {
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-bottom: var(--space-3);
    font-size: var(--text-sm);
    font-weight: 550;
  }
  .field small {
    color: var(--text-3);
    font-weight: 400;
  }
  .field small a {
    color: var(--accent);
  }
  input:not([type='checkbox']),
  select,
  textarea {
    width: 100%;
    min-width: 0;
    padding: 7px 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text);
    font: inherit;
    font-weight: 400;
  }
  textarea {
    resize: vertical;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }
  input:focus,
  select:focus,
  textarea:focus {
    outline: 0;
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .mono {
    font-family: var(--font-mono);
  }
  .section {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: var(--space-4) 0 var(--space-2);
    font-size: var(--text-xs);
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-3);
  }
  .hint {
    margin: 0;
    color: var(--text-3);
    font-size: var(--text-sm);
  }
  .param {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-bottom: var(--space-2);
    padding: 8px;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
  }
  .param.bad {
    border-color: color-mix(in srgb, var(--danger) 50%, var(--border));
  }
  .row {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .row select {
    width: 96px;
    flex: none;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    font-size: var(--text-sm);
    color: var(--text-2);
  }
  .err {
    color: var(--danger);
    font-size: var(--text-xs);
  }
  .instance {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 7px 8px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text);
    font-size: var(--text-sm);
    text-align: left;
  }
  .instance:hover {
    background: var(--surface-hover);
  }
  .instance :global(svg) {
    color: var(--text-3);
  }
  .where {
    margin-left: auto;
    color: var(--text-3);
    font-size: var(--text-xs);
  }
</style>
