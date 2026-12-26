<script lang="ts">
  import { onMount } from 'svelte';
  import { Download, Upload, Moon } from '@lucide/svelte';
  import { api, downloadBackup, restoreBackup } from '../api';
  import { projectSettings } from '../stores/updates.svelte';

  /** Settings › Backup: the whole project in a zip, one made every night, and a restoration. */

  interface State {
    last: { name: string; time: number; size: number } | null;
    /** the server has a passphrase for the nightly backups */
    passphrase: boolean;
    waiting: { created: string; private: boolean } | null;
  }

  let info = $state<State | null>(null);
  let error = $state('');
  let failed = $state<'download' | 'restore' | 'settings'>('settings');
  let busy = $state<'' | 'download' | 'restore' | 'settings'>('');
  let phrase = $state('');
  let again = $state('');
  let file = $state<File | null>(null);
  let filePhrase = $state('');
  let withoutPrivate = $state(false);
  let input: HTMLInputElement | undefined = $state();

  const show = (el: HTMLElement) => el.scrollIntoView({ block: 'nearest' });
  const load = async () => (info = await api.get<State>('/api/backup'));
  const when = (t: number | string) => new Date(t).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
  const megabytes = (n: number) => `${(n / 1e6).toFixed(1)} MB`;

  async function run(what: 'download' | 'restore' | 'settings', job: () => Promise<unknown>) {
    busy = what;
    error = '';
    try {
      await job();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
      failed = what;
    } finally {
      busy = '';
    }
  }

  onMount(() => void run('settings', () => Promise.all([load(), projectSettings.load()])));

  const download = () =>
    run('download', async () => {
      if (phrase !== again) throw new Error('The two passphrases differ');
      const { blob, name } = await downloadBackup(phrase);
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      a.click();
      URL.revokeObjectURL(a.href);
      phrase = again = '';
    });

  const restore = () =>
    run('restore', async () => {
      if (!file) return;
      await restoreBackup(file, filePhrase, withoutPrivate);
      file = null;
      filePhrase = '';
      withoutPrivate = false;
      await load();
    });

  const cancel = () => run('restore', async () => (await api.del('/api/backup/restore'), await load()));
</script>

<!-- beside the button it answers: the page scrolls, a message at its top is not seen from its bottom -->
{#snippet problem(where: typeof failed)}
  {#if error && failed === where}<p class="error" role="alert" {@attach show}>{error}</p>{/if}
{/snippet}

<section>
  <div class="where"><Download size={14} /> Download a backup</div>
  <p class="note">
    The whole project in a zip: flows, dashboard, nodes, packs and what the nodes keep. Secrets, accounts and the deploy history go in it
    only with a passphrase, which encrypts them. It cannot be recovered: keep it somewhere else.
  </p>
  <form onsubmit={(e) => (e.preventDefault(), download())}>
    <input class="input" type="password" placeholder="Passphrase (8 characters or more)" aria-label="Passphrase" bind:value={phrase} autocomplete="new-password" minlength="8" />
    {#if phrase}
      <input class="input" type="password" placeholder="Passphrase again" aria-label="Passphrase again" bind:value={again} autocomplete="new-password" required />
    {/if}
    <button class="btn btn-primary" disabled={!!busy}>
      {busy === 'download' ? 'Preparing…' : phrase ? 'Download' : 'Download without secrets'}
    </button>
  </form>
  {@render problem('download')}
</section>

<section>
  <div class="setting">
    <div class="text">
      <label for="nightly-backup"><Moon size={13} /> Back up every night</label>
      <p>
        In the project's <span class="mono">backups</span> folder; the last 7 are kept. Copy them to another machine: a backup on the same
        disk is lost with it.
      </p>
    </div>
    <input
      id="nightly-backup"
      type="checkbox"
      class="toggle"
      disabled={!projectSettings.values || !!busy}
      checked={projectSettings.values?.nightly_backup ?? false}
      onchange={(e) => {
        const on = e.currentTarget.checked;
        void run('settings', () => projectSettings.save({ nightly_backup: on }));
      }}
    />
  </div>
  {#if info}
    <div class="status">
      <span class="muted">
        {info.last ? `Last: ${when(info.last.time * 1000)}, ${megabytes(info.last.size)}` : 'None yet'}
        · {info.passphrase ? 'secrets included, encrypted' : 'without secrets: set WIREFLY_BACKUP_PASSPHRASE on the server to include them'}
      </span>
    </div>
  {/if}
  {@render problem('settings')}
</section>

<section>
  <div class="where"><Upload size={14} /> Restore a backup</div>
  {#if info?.waiting}
    <div class="waiting" role="status" {@attach show}>
      <p>
        <strong>Restart Wirefly to finish the restoration</strong> of the backup of {when(info.waiting.created)}{info.waiting.private
          ? ''
          : ', without its secrets and accounts: those of this project stay'}. What it replaces is kept in the project's folder.
      </p>
      <button class="btn btn-ghost btn-sm" disabled={!!busy} onclick={cancel}>Cancel the restoration</button>
    </div>
  {:else}
    <p class="note">It is checked now, and replaces this project when Wirefly next starts.</p>
    <input type="file" accept=".zip,application/zip" hidden bind:this={input} onchange={(e) => (file = e.currentTarget.files?.[0] ?? null)} />
    <form onsubmit={(e) => (e.preventDefault(), restore())}>
      <button type="button" class="btn" onclick={() => input?.click()}>{file ? file.name : 'Choose a backup…'}</button>
      {#if file}
        {#if !withoutPrivate}
          <input class="input" type="password" placeholder="Its passphrase, if it has one" aria-label="Passphrase of the backup" bind:value={filePhrase} autocomplete="off" />
        {/if}
        <label class="check"><input type="checkbox" bind:checked={withoutPrivate} /> Leave out its secrets and accounts, keep mine (no passphrase needed)</label>
        <button class="btn btn-primary" disabled={!!busy}>{busy === 'restore' ? 'Checking…' : withoutPrivate ? 'Restore without its secrets' : 'Restore'}</button>
      {/if}
    </form>
  {/if}
  {@render problem('restore')}
</section>

<style>
  .toggle {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
    accent-color: var(--accent);
  }
  .note {
    margin: 6px 0 10px;
    font-size: var(--text-sm);
    color: var(--text-2);
  }
  form {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
  }
  form .input {
    width: 100%;
    max-width: 340px;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: var(--text-sm);
  }
  .waiting {
    border: 1px solid var(--accent);
    border-radius: 8px;
    padding: 10px 12px;
  }
  .waiting p {
    margin: 0 0 8px;
    font-size: var(--text-sm);
  }
</style>
