<script lang="ts">
  import { onMount } from 'svelte';
  import { BellRing, BellOff, Send, Smartphone, Trash2 } from '@lucide/svelte';
  import { auth } from '../stores/auth.svelte';
  import { live } from '../stores/live.svelte';
  import { deviceName, pushApi, subscribe, thisDevice, unsubscribe, unsupported, type PushDevice } from '../push';

  /** Settings › Notifications: this device's push notifications, and the subscribed devices. */

  let key = $state('');
  let devices = $state<PushDevice[]>([]);
  let mine = $state<string | null>(thisDevice());
  let name = $state(deviceName());
  let error = $state('');
  let busy = $state(false);
  const why = unsupported();
  const here = $derived(devices.find((d) => d.id === mine) ?? null);

  const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

  async function load() {
    try {
      const got = await pushApi.list();
      key = got.key;
      devices = got.devices;
    } catch (e) {
      error = msg(e);
    }
  }
  onMount(load);

  async function run(work: () => Promise<unknown>) {
    busy = true;
    error = '';
    try {
      await work();
    } catch (e) {
      error = msg(e);
    } finally {
      busy = false;
      mine = thisDevice();
      await load();
    }
  }

  const enable = () => run(() => subscribe(key, name.trim() || deviceName()));
  const disable = () => run(unsubscribe);
  const test = (id: string) =>
    run(async () => {
      await pushApi.test(id);
      live.toast('Test notification sent', 'success', 2);
    });
  const remove = (id: string) => run(() => (id === mine ? unsubscribe() : pushApi.remove(id)));
</script>

{#if error}<p class="error" role="alert">{error}</p>{/if}

<section>
  <div class="where"><BellRing size={14} /> This device</div>
  {#if why}
    <p class="muted">{why}</p>
  {:else if here}
    <div class="setting">
      <div class="text">
        <span class="name">Notifications are on for <strong>{here.name || 'this device'}</strong></span>
        <span class="muted small">Notify nodes reach it, even with Wirefly closed.</span>
      </div>
      <button class="btn btn-sm" disabled={busy} onclick={() => test(here.id)}><Send size={13} /> Test</button>
      <button class="btn btn-sm" disabled={busy} onclick={disable}><BellOff size={13} /> Turn off</button>
    </div>
  {:else}
    <div class="row">
      <input class="input" aria-label="Device name" placeholder="Device name" maxlength="80" bind:value={name} />
      <button class="btn btn-primary btn-sm" disabled={busy || !key} onclick={enable}><BellRing size={13} /> Turn on notifications</button>
    </div>
    <p class="muted small">The browser asks for the permission. Notify nodes can send to this device by its name{auth.status?.user ? ' or your account' : ''}.</p>
  {/if}
</section>

<section>
  <div class="where"><Smartphone size={14} /> {auth.admin ? 'Subscribed devices' : 'Your devices'}</div>
  {#if devices.length}
    <ul class="list">
      {#each devices as d (d.id)}
        <li>
          <div class="grow">
            <div class="name">{d.name || 'Unnamed device'}{#if d.id === mine}<span class="pill on">this one</span>{/if}</div>
            <div class="muted small">
              {#if d.user}{d.user} · {/if}{d.service} · since {new Date(d.created * 1000).toLocaleDateString()}
            </div>
          </div>
          <button class="btn btn-ghost btn-icon" title="Send a test notification" aria-label="Test" disabled={busy} onclick={() => test(d.id)}><Send size={14} /></button>
          <button class="btn btn-ghost btn-icon danger" title="Remove" aria-label="Remove" disabled={busy} onclick={() => remove(d.id)}><Trash2 size={14} /></button>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="muted">No device yet.</p>
  {/if}
</section>

<style>
  .row {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .row .input {
    flex: 1;
    min-width: 160px;
  }
  .small {
    font-size: var(--text-xs);
  }
  .muted {
    color: var(--text-3);
    margin: 0;
  }
  .danger {
    color: var(--danger);
  }
  .error {
    margin: 0 0 var(--space-3);
    color: var(--danger);
  }
  .pill {
    margin-left: 6px;
    padding: 1px 8px;
    border-radius: 999px;
    border: 1px solid color-mix(in srgb, var(--ok) 40%, var(--border));
    color: var(--ok);
    font-size: 10.5px;
    font-weight: 500;
  }
  .list {
    margin: 0;
    padding: 0;
    list-style: none;
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
  }
  .list li {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    color: var(--text-2);
  }
  .list li + li {
    border-top: 1px solid var(--border);
  }
  .grow {
    flex: 1;
    min-width: 0;
  }
  .grow .name {
    color: var(--text);
    font-size: var(--text-sm);
  }
  .setting {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .setting .text {
    flex: 1;
    min-width: 180px;
    display: flex;
    flex-direction: column;
    gap: 2px;
    font-size: var(--text-sm);
  }
</style>
