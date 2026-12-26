<script lang="ts">
  import { onMount } from 'svelte';
  import { fade, scale } from 'svelte/transition';
  import { Settings, X, SlidersHorizontal, UserRound, Users as UsersIcon, BellRing, Archive } from '@lucide/svelte';
  import { ui } from './stores/ui.svelte';
  import { auth } from './stores/auth.svelte';
  import General from './settings/General.svelte';
  import Account from './settings/Account.svelte';
  import Users from './settings/Users.svelte';
  import Notifications from './settings/Notifications.svelte';
  import Backup from './settings/Backup.svelte';

  let { onclose }: { onclose: () => void } = $props();

  let dialogEl: HTMLDivElement | undefined = $state();
  const all = [
    { id: 'general', label: 'General', icon: SlidersHorizontal },
    { id: 'account', label: 'Account', icon: UserRound },
    { id: 'notifications', label: 'Notifications', icon: BellRing },
    { id: 'users', label: 'Users', icon: UsersIcon },
    { id: 'backup', label: 'Backup', icon: Archive },
  ] as const;
  // a dashboard account: its own account only
  const sections = auth.admin ? all : all.filter((s) => s.id === 'account' || s.id === 'notifications');
  if (!auth.admin) ui.settingsSection = 'account';

  onMount(() => dialogEl?.focus());

  function close() {
    ui.settingsSection = 'general';
    onclose();
  }
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && close()} />

<div class="overlay" transition:fade={{ duration: 120 }} onclick={close} role="presentation"></div>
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
    <button class="btn btn-ghost btn-icon" aria-label="Close" onclick={close}><X size={16} /></button>
  </header>

  <div class="main">
    <nav aria-label="Settings sections">
      {#each sections as s (s.id)}
        <button class:active={ui.settingsSection === s.id} aria-current={ui.settingsSection === s.id ? 'page' : undefined} onclick={() => (ui.settingsSection = s.id)}>
          <s.icon size={15} />
          {s.label}
        </button>
      {/each}
    </nav>
    <div class="content">
      {#if ui.settingsSection === 'general'}
        <General onclose={close} />
      {:else if ui.settingsSection === 'account'}
        <Account />
      {:else if ui.settingsSection === 'notifications'}
        <Notifications />
      {:else if ui.settingsSection === 'backup'}
        <Backup />
      {:else}
        <Users />
      {/if}
    </div>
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
    top: 8vh;
    left: 50%;
    translate: -50% 0;
    width: min(780px, calc(100vw - 32px));
    height: min(640px, 84vh);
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
  .main {
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 170px 1fr;
  }
  nav {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--space-3) var(--space-2);
    border-right: 1px solid var(--border);
    background: var(--surface-2);
    border-bottom-left-radius: var(--radius-lg);
  }
  nav button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 7px 10px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
    text-align: left;
    cursor: pointer;
  }
  nav button:hover {
    background: var(--surface-hover);
    color: var(--text);
  }
  nav button.active {
    background: var(--surface);
    color: var(--text);
    font-weight: 550;
    box-shadow: var(--shadow-sm);
  }
  nav button.active :global(svg) {
    color: var(--accent);
  }
  .content {
    overflow-y: auto;
    padding: var(--space-4) var(--space-5);
    display: flex;
    flex-direction: column;
    gap: var(--space-5);
  }

  /* shared by the sections */
  .content :global(.error) {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-sm);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    color: var(--danger);
    font-size: var(--text-sm);
  }
  .content :global(section) {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
  .content :global(.where) {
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
  .content :global(.where .muted) {
    text-transform: none;
    letter-spacing: 0;
    font-weight: 400;
    color: var(--text-3);
  }
  .content :global(.setting) {
    display: flex;
    align-items: flex-start;
    gap: var(--space-4);
  }
  .content :global(.setting .text) {
    flex: 1;
    min-width: 0;
  }
  .content :global(.setting label),
  .content :global(.setting .name) {
    font-size: var(--text-sm);
    font-weight: 500;
  }
  .content :global(.setting .text p) {
    margin: 4px 0 0;
    color: var(--text-2);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  .content :global(.setting select) {
    flex: none;
    width: 160px;
  }
  .content :global(.status) {
    display: flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    font-size: var(--text-xs);
  }
  .content :global(.status .muted) {
    flex: 1;
    color: var(--text-3);
  }
  .content :global(.avail) {
    color: var(--accent);
  }
  .content :global(.seg) {
    display: inline-flex;
    flex: none;
    padding: 2px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
  }
  .content :global(.seg button) {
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
  .content :global(.seg button.active) {
    background: var(--surface);
    color: var(--text);
    box-shadow: var(--shadow-sm);
  }
  @media (max-width: 640px) {
    .main {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: auto 1fr;
    }
    /* a tab bar: the sections share the width, the icon above the label */
    nav {
      flex-direction: row;
      padding: var(--space-2);
      border-right: 0;
      border-bottom: 1px solid var(--border);
      border-radius: 0;
      overflow-x: auto;
    }
    nav button {
      flex: 1 1 0;
      min-width: 0;
      flex-direction: column;
      justify-content: center;
      gap: 3px;
      padding: 6px 4px;
      font-size: 11px;
      text-align: center;
    }
    .content {
      padding: var(--space-4);
    }
  }
</style>
