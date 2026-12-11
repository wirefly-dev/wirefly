<script lang="ts">
  import { fly } from 'svelte/transition';
  import { Bell, Reply } from '@lucide/svelte';
  import { api } from '../api';
  import { live } from '../stores/live.svelte';
  import { ui } from '../stores/ui.svelte';
  import { ago, answerText, readSeen, unread, writeSeen, type SentNote } from './sentnotes';

  let notes = $state<SentNote[]>([]);
  let seen = $state(readSeen());
  // the last look before this one: what came after it stays marked while the list is open
  let before = $state(readSeen());
  let open = $state(false);
  let root: HTMLElement | undefined = $state();

  const count = $derived(open ? 0 : unread(notes, seen));

  // the list, and again each time a Notify node sends (or a button is tapped)
  $effect(() => {
    void live.notified;
    api
      .get<{ notifications: SentNote[] }>('/api/account/push/sent')
      .then((r) => (notes = r.notifications))
      .catch(() => {});
  });

  function toggle() {
    open = !open;
    if (open && notes.length) {
      before = seen;
      seen = notes[0].time;
      writeSeen(seen);
    }
  }

  function go(n: SentNote) {
    if (!n.url) return;
    const url = new URL(n.url, location.origin);
    if (url.origin !== location.origin) {
      window.open(url.href, '_blank', 'noopener');
      return;
    }
    open = false;
    location.assign(url.href);
  }

  function outside(e: PointerEvent) {
    if (open && root && !root.contains(e.target as Node)) open = false;
  }
</script>

<svelte:window onpointerdown={outside} onkeydown={(e) => e.key === 'Escape' && (open = false)} />

<div class="bell" bind:this={root}>
  <button
    class="btn btn-ghost btn-icon"
    title="Notifications sent"
    aria-label={count ? `Notifications, ${count} new` : 'Notifications'}
    aria-expanded={open}
    onclick={toggle}
  >
    <Bell size={15} />
    {#if count}<span class="badge">{count > 9 ? '9+' : count}</span>{/if}
  </button>
  {#if open}
    <div class="panel" class:phone={ui.phone} role="dialog" aria-label="Notifications sent" transition:fly={{ y: -6, duration: 140 }}>
      <h3>Notifications</h3>
      {#if !notes.length}
        <p class="empty">None yet. A Notify node sends them to the devices subscribed in Settings › Notifications.</p>
      {:else}
        <ul>
          {#each notes as n (n.id)}
            <li class:new={n.time > before}>
              <button class="note" onclick={() => go(n)} disabled={!n.url}>
                <span class="top">
                  <b>{n.title}</b>
                  <time>{ago(n.time)}</time>
                </span>
                {#if n.body}<span class="body">{n.body}</span>{/if}
                {#each n.answers as a, i (i)}
                  <span class="answer"><Reply size={12} /> {answerText(a)}</span>
                {/each}
                {#if n.actions.length && !n.answers.length}
                  <span class="waiting">{n.actions.join(' · ')}</span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}
</div>

<style>
  .bell {
    position: relative;
  }
  .badge {
    position: absolute;
    top: 1px;
    right: 1px;
    min-width: 15px;
    height: 15px;
    padding: 0 4px;
    border-radius: 8px;
    background: var(--danger);
    color: #fff;
    font-size: 10px;
    font-weight: 700;
    line-height: 15px;
    text-align: center;
    pointer-events: none;
  }
  .panel {
    position: absolute;
    top: calc(100% + 6px);
    right: 0;
    width: min(360px, calc(100vw - 24px));
    max-height: min(480px, 70vh);
    overflow: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    z-index: 40;
  }
  .panel.phone {
    position: fixed;
    top: calc(100px + env(safe-area-inset-top));
    right: 12px;
  }
  h3 {
    margin: 0;
    padding: var(--space-3) var(--space-4) var(--space-2);
    font-size: var(--text-sm);
    font-weight: 600;
  }
  .empty {
    margin: 0;
    padding: 0 var(--space-4) var(--space-4);
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.5;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0 var(--space-2) var(--space-2);
  }
  .note {
    display: flex;
    flex-direction: column;
    gap: 3px;
    width: 100%;
    padding: var(--space-2) var(--space-3);
    border: 0;
    border-radius: var(--radius-md);
    background: none;
    color: var(--text);
    text-align: left;
    font-size: var(--text-sm);
    cursor: pointer;
  }
  .note:disabled {
    cursor: default;
  }
  .note:hover:not(:disabled) {
    background: var(--surface-hover);
  }
  li.new .note {
    background: var(--accent-soft);
  }
  .top {
    display: flex;
    justify-content: space-between;
    gap: var(--space-2);
  }
  .top b {
    font-weight: 600;
    overflow-wrap: anywhere;
  }
  time,
  .waiting {
    flex: none;
    color: var(--text-3);
    font-size: 12px;
  }
  .body {
    color: var(--text-2);
    overflow-wrap: anywhere;
    white-space: pre-line;
  }
  .answer {
    display: flex;
    align-items: center;
    gap: 4px;
    color: var(--accent);
    font-size: 12px;
  }
</style>
