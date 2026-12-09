<script lang="ts">
  import { onMount } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import { Settings, X, RefreshCw, Sun, Moon, FolderGit2, Monitor } from '@lucide/svelte';
  import { ui } from './stores/ui.svelte';
  import { live } from './stores/live.svelte';
  import { packUpdates, projectSettings } from './stores/updates.svelte';
  import { checkedText, EVERY_CHOICES, type PackUpdatesEvery } from './stores/packupdates';

  let { onclose }: { onclose: () => void } = $props();

  let dialogEl: HTMLDivElement | undefined = $state();
  let error = $state('');
  let saving = $state(false);
  let checking = $state(false);

  onMount(() => {
    projectSettings.load().catch((e) => (error = msg(e)));
    packUpdates.load().catch(() => {});
    dialogEl?.focus();
  });

  const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

  async function setEvery(value: PackUpdatesEvery) {
    saving = true;
    error = '';
    try {
      await projectSettings.save({ pack_updates: value });
      await packUpdates.load();
    } catch (e) {
      error = msg(e);
    } finally {
      saving = false;
    }
  }

  async function checkNow() {
    checking = true;
    error = '';
    try {
      live.announceUpdates(await packUpdates.check());
      if (!packUpdates.available.length) live.toast('Every pack is up to date', 'success', 3);
    } catch (e) {
      error = msg(e);
    } finally {
      checking = false;
    }
  }

  function setTheme(theme: 'light' | 'dark') {
    if (ui.theme !== theme) ui.toggleTheme();
  }

  const packCount = $derived(Object.keys(packUpdates.snap?.packs ?? {}).length);
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={onclose} role="presentation"></div>
<div
  class="dialog"
  role="dialog"
  aria-modal="true"
  aria-label="Settings"
  tabindex="-1"
  bind:this={dialogEl}
  transition:scale={{ start: 0.97, duration: 150 }}
>
  <header>
    <Settings size={18} />
    <h2>Settings</h2>
    <button class="btn btn-ghost btn-icon" aria-label="Close" onclick={onclose}><X size={16} /></button>
  </header>

  <div class="body">
    {#if error}<p class="error" role="alert">{error}</p>{/if}

    <section>
      <div class="where"><FolderGit2 size={14} /> This project <span class="muted">saved in wirefly.yaml</span></div>

      <div class="setting">
        <div class="text">
          <label for="pack-updates">Check for pack updates</label>
          <p>
            Wirefly asks each pack's repository whether its branch has a newer commit: at start, then at this interval. Nothing is
            downloaded or installed; an update waits for you in Manage palette › Packs.
          </p>
        </div>
        <select
          id="pack-updates"
          class="input"
          disabled={!projectSettings.values || saving}
          value={projectSettings.values?.pack_updates ?? '1d'}
          onchange={(e) => setEvery(e.currentTarget.value as PackUpdatesEvery)}
        >
          {#each EVERY_CHOICES as c (c.id)}<option value={c.id}>{c.label}</option>{/each}
        </select>
      </div>
      <div class="status">
        <span class="muted">
          {#if packUpdates.snap?.checking || checking}
            Checking…
          {:else if packCount}
            {packCount} pack{packCount === 1 ? '' : 's'} · last checked {checkedText(packUpdates.snap?.checked ?? null)}
            {#if packUpdates.available.length}· <strong class="avail">{packUpdates.available.length} update{packUpdates.available.length === 1 ? '' : 's'}</strong>{/if}
          {:else}
            No pack installed
          {/if}
        </span>
        {#if packUpdates.available.length}
          <button class="btn btn-ghost btn-sm" onclick={() => { ui.manageTab = 'packs'; onclose(); }}>Show</button>
        {/if}
        <button class="btn btn-ghost btn-sm" disabled={checking || !packCount} onclick={checkNow}><RefreshCw size={13} /> Check now</button>
      </div>
    </section>

    <section>
      <div class="where"><Monitor size={14} /> This browser <span class="muted">kept here only</span></div>
      <div class="setting">
        <div class="text">
          <span class="name">Theme</span>
        </div>
        <div class="seg" role="radiogroup" aria-label="Theme">
          <button role="radio" aria-checked={ui.theme === 'light'} class:active={ui.theme === 'light'} onclick={() => setTheme('light')}
            ><Sun size={13} /> Light</button
          >
          <button role="radio" aria-checked={ui.theme === 'dark'} class:active={ui.theme === 'dark'} onclick={() => setTheme('dark')}
            ><Moon size={13} /> Dark</button
          >
        </div>
      </div>
    </section>
  </div>
</div>

<style>
  .overlay {
    position: fixed;
    inset: 0;
    background: var(--overlay);
    backdrop-filter: blur(2px);
    z-index: 50;
  }
  .dialog {
    position: fixed;
    top: 12vh;
    left: 50%;
    translate: -50% 0;
    width: min(600px, calc(100vw - 32px));
    max-height: 76vh;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    z-index: 51;
    outline: 0;
  }
  header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-3) var(--space-3) var(--space-4);
    border-bottom: 1px solid var(--border);
  }
  header :global(svg:first-child) {
    color: var(--accent);
  }
  h2 {
    flex: 1;
    margin: 0;
    font-size: var(--text-md);
  }
  .body {
    overflow-y: auto;
    padding: var(--space-4);
    display: flex;
    flex-direction: column;
    gap: var(--space-5);
  }
  .error {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-sm);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    color: var(--danger);
    font-size: var(--text-sm);
  }
  section {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
  .where {
    display: flex;
    align-items: center;
    gap: 6px;
    padding-bottom: var(--space-2);
    border-bottom: 1px solid var(--border);
    font-size: var(--text-xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-2);
  }
  .where .muted {
    text-transform: none;
    letter-spacing: 0;
    font-weight: 400;
  }
  .setting {
    display: flex;
    align-items: flex-start;
    gap: var(--space-4);
  }
  .text {
    flex: 1;
    min-width: 0;
  }
  label,
  .name {
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .text p {
    margin: 4px 0 0;
    color: var(--text-2);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  select {
    flex: none;
    width: 160px;
  }
  .status {
    display: flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    font-size: var(--text-xs);
  }
  .status .muted {
    flex: 1;
  }
  .muted {
    color: var(--text-3);
  }
  .avail {
    color: var(--accent);
  }
  .seg {
    display: inline-flex;
    flex: none;
    padding: 2px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
  }
  .seg button {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 4px 10px;
    border: 0;
    border-radius: calc(var(--radius-sm) - 2px);
    background: none;
    color: var(--text-2);
    font-size: var(--text-xs);
    cursor: pointer;
  }
  .seg button.active {
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-sm);
  }
</style>
