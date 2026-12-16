<script lang="ts">
  import { onMount } from 'svelte';
  import { RefreshCw, Sun, Moon, FolderGit2, Monitor } from '@lucide/svelte';
  import { ui } from '../stores/ui.svelte';
  import { live } from '../stores/live.svelte';
  import { packUpdates, projectSettings } from '../stores/updates.svelte';
  import { checkedText, EVERY_CHOICES, type PackUpdatesEvery } from '../stores/packupdates';

  /** Settings › General: the project's settings (wirefly.yaml) and this browser's. */
  let { onclose }: { onclose: () => void } = $props();

  let error = $state('');
  let saving = $state(false);
  let checking = $state(false);

  onMount(() => {
    projectSettings.load().catch((e) => (error = msg(e)));
    packUpdates.load().catch(() => {});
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

  async function setAutocommit(value: boolean) {
    saving = true;
    error = '';
    try {
      await projectSettings.save({ git_autocommit: value });
    } catch (e) {
      error = msg(e);
    } finally {
      saving = false;
    }
  }

  function setTheme(theme: 'light' | 'dark') {
    if (ui.theme !== theme) ui.toggleTheme();
  }

  const packCount = $derived(Object.keys(packUpdates.snap?.packs ?? {}).length);
</script>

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
    <div class="setting">
      <div class="text">
        <label for="git-autocommit">Commit at every deploy</label>
        <p>
          When the project is in a git repository, each deploy becomes a commit (Version control, in Ctrl+K). Pushing stays
          yours to do.
        </p>
      </div>
      <input
        id="git-autocommit"
        type="checkbox"
        class="toggle"
        disabled={!projectSettings.values || saving}
        checked={projectSettings.values?.git_autocommit ?? false}
        onchange={(e) => setAutocommit(e.currentTarget.checked)}
      />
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

<style>
  .toggle {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
    accent-color: var(--accent);
  }
</style>
