<script lang="ts">
  import { onMount } from 'svelte';
  import qrcode from 'qrcode-generator';
  import { KeyRound, ShieldCheck, Fingerprint, MonitorSmartphone, KeySquare, Trash2, Plus, Copy, Download, Monitor } from '@lucide/svelte';
  import { auth, authApi, type AccountInfo } from '../stores/auth.svelte';
  import { live } from '../stores/live.svelte';
  import { checkedText } from '../stores/packupdates';
  import { createPasskey, passkeyError, passkeysPossible } from '../auth/webauthn';
  import { groupSecret, TOKEN_EXPIRIES } from './account';

  /** Settings › Account: the signed-in account's password, two-factor authentication, passkeys, sessions and tokens. */

  let account = $state<AccountInfo | null>(null);
  let error = $state('');
  let busy = $state(false);

  // password
  let changing = $state(false);
  let current = $state('');
  let next = $state('');
  let again = $state('');

  // two-factor
  let setup = $state<{ secret: string; uri: string; svg: string } | null>(null);
  let otp = $state('');
  let codes = $state<string[] | null>(null);
  /** an action that asks the password again */
  let confirming = $state<'off' | 'codes' | null>(null);
  let confirmPassword = $state('');

  // passkeys
  let passkeyName = $state('');
  const canPasskey = passkeysPossible();

  // tokens
  let tokenName = $state('');
  let tokenExpires = $state('90d');
  let newToken = $state<string | null>(null);

  const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));
  const date = (s: number | null) => (s ? new Date(s * 1000).toLocaleDateString() : '—');
  const ago = (s: number | null) => (s ? checkedText(s) : 'never');

  async function load() {
    try {
      account = await authApi.account();
    } catch (e) {
      error = msg(e);
    }
  }

  onMount(() => {
    if (auth.status?.user) load();
  });

  async function run(work: () => Promise<void>) {
    busy = true;
    error = '';
    try {
      await work();
    } catch (e) {
      error = msg(e);
    } finally {
      busy = false;
    }
  }

  const savePassword = (e: Event) => {
    e.preventDefault();
    if (next !== again) return void (error = 'The two passwords differ');
    run(async () => {
      await authApi.password(current, next);
      changing = false;
      current = next = again = '';
      live.toast('Password changed: your other sessions were signed out', 'success', 4);
      await load();
    });
  };

  const startTotp = () =>
    run(async () => {
      const s = await authApi.totpStart();
      const qr = qrcode(0, 'M');
      qr.addData(s.uri);
      qr.make();
      setup = { ...s, svg: qr.createSvgTag({ cellSize: 4, margin: 2, scalable: true }) };
      otp = '';
    });

  const confirmTotp = (e: Event) => {
    e.preventDefault();
    run(async () => {
      codes = (await authApi.totpConfirm(otp)).recovery_codes;
      setup = null;
      await load();
    });
  };

  const confirmAction = (e: Event) => {
    e.preventDefault();
    run(async () => {
      if (confirming === 'off') {
        await authApi.totpOff(confirmPassword);
        live.toast('Two-factor authentication is off', 'warning', 4);
      } else if (confirming === 'codes') {
        codes = (await authApi.recoveryCodes(confirmPassword)).recovery_codes;
      }
      confirming = null;
      confirmPassword = '';
      await load();
    });
  };

  function downloadCodes() {
    const text = `Wirefly recovery codes for ${account?.name} (${location.host})\nEach works once.\n\n${codes?.join('\n')}\n`;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
    a.download = `wirefly-recovery-codes-${account?.name}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function copy(text: string, what: string) {
    try {
      await navigator.clipboard.writeText(text);
      live.toast(`${what} copied`, 'success', 2);
    } catch {
      live.toast('Copy failed: select the text and copy it', 'warning', 3);
    }
  }

  const addPasskey = () =>
    run(async () => {
      const options = await authApi.passkeyRegisterOptions();
      let credential;
      try {
        credential = await createPasskey(options);
      } catch (e) {
        const text = passkeyError(e);
        if (text) throw new Error(text);
        return;
      }
      await authApi.passkeyAdd(passkeyName.trim() || 'Passkey', credential);
      passkeyName = '';
      live.toast('Passkey added', 'success', 3);
      await load();
    });

  const removePasskey = (id: string) =>
    run(async () => {
      await authApi.passkeyRemove(id);
      await load();
    });

  const endSession = (id: string) =>
    run(async () => {
      await authApi.sessionEnd(id);
      await load();
    });

  const endOthers = () =>
    run(async () => {
      const r = await authApi.sessionsOthersEnd();
      live.toast(`${r.ended} session${r.ended === 1 ? '' : 's'} signed out`, 'success', 3);
      await load();
    });

  const addToken = (e: Event) => {
    e.preventDefault();
    run(async () => {
      newToken = (await authApi.tokenAdd(tokenName, tokenExpires)).token;
      tokenName = '';
      await load();
    });
  };

  const removeToken = (id: string) =>
    run(async () => {
      await authApi.tokenRemove(id);
      await load();
    });

  /** turning the codes off leaves the password alone */
  const lastFactor = $derived(!!account && account.totp && account.passkeys.length === 0);
</script>

{#if !auth.status?.enabled}
  <p class="note">Sign-in is off on this Wirefly (<code>WIREFLY_AUTH=off</code>): whoever reaches it can use it.</p>
{:else if auth.status.local}
  <div class="note">
    <Monitor size={16} />
    <p>
      This window runs on this computer: it needs no sign-in. Accounts are for other devices, when the desktop app serves the local
      network (<code>--lan</code>): add them in <strong>Users</strong>, then sign in from those devices to set up two-factor
      authentication or passkeys.
    </p>
  </div>
{:else if account}
  {#if error}<p class="error" role="alert">{error}</p>{/if}

  <section>
    <div class="where"><KeyRound size={14} /> Password</div>
    {#if changing}
      <form class="stack" onsubmit={savePassword}>
        <input class="input" type="password" placeholder="Current password" bind:value={current} autocomplete="current-password" required />
        <input class="input" type="password" placeholder="New password (10 characters or more)" bind:value={next} autocomplete="new-password" minlength="10" required />
        <input class="input" type="password" placeholder="New password again" bind:value={again} autocomplete="new-password" minlength="10" required />
        <div class="row">
          <button class="btn btn-primary btn-sm" disabled={busy}>Save</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick={() => (changing = false)}>Cancel</button>
          <span class="muted small">Your other sessions will be signed out.</span>
        </div>
      </form>
    {:else}
      <div class="setting">
        <div class="text"><span class="name">Signed in as <strong>{account.name}</strong></span></div>
        <button class="btn btn-sm" onclick={() => (changing = true)}>Change password</button>
      </div>
    {/if}
  </section>

  <section>
    <div class="where">
      <ShieldCheck size={14} /> Two-factor authentication
      <span class="pill" class:on={account.totp}>{account.totp ? 'On' : 'Off'}</span>
    </div>
    {#if codes}
      <div class="codes-box">
        <p><strong>Your recovery codes.</strong> Each works once, when your phone is not at hand. Keep them somewhere safe: they are not shown again.</p>
        <ol class="codes">{#each codes as c (c)}<li>{c}</li>{/each}</ol>
        <div class="row">
          <button class="btn btn-sm" onclick={() => copy(codes!.join('\n'), 'Recovery codes')}><Copy size={13} /> Copy</button>
          <button class="btn btn-sm" onclick={downloadCodes}><Download size={13} /> Download</button>
          <button class="btn btn-primary btn-sm push" onclick={() => (codes = null)}>I saved them</button>
        </div>
      </div>
    {:else if setup}
      <div class="totp-setup">
        <div class="qr" aria-label="QR code to scan">{@html setup.svg}</div>
        <div class="stack">
          <p>Scan this code with an authenticator app (Google Authenticator, 1Password, Aegis, Bitwarden…), or type this key:</p>
          <button class="secret mono" title="Copy" onclick={() => copy(setup!.secret, 'Key')}>{groupSecret(setup.secret)}</button>
          <form class="row" onsubmit={confirmTotp}>
            <input class="input mono otp" placeholder="123 456" bind:value={otp} inputmode="numeric" autocomplete="one-time-code" required />
            <button class="btn btn-primary btn-sm" disabled={busy}>Turn on</button>
            <button type="button" class="btn btn-ghost btn-sm" onclick={() => (setup = null)}>Cancel</button>
          </form>
        </div>
      </div>
    {:else if account.totp}
      <div class="setting">
        <div class="text">
          <span class="name">Codes from an authenticator app</span>
          <p>{account.recovery_left} recovery code{account.recovery_left === 1 ? '' : 's'} left.</p>
        </div>
        <div class="row">
          <button class="btn btn-sm" onclick={() => (confirming = 'codes')}>New recovery codes</button>
          <button class="btn btn-ghost btn-sm danger" onclick={() => (confirming = 'off')}>Turn off</button>
        </div>
      </div>
    {:else}
      <div class="setting">
        <div class="text">
          <span class="name">Codes from an authenticator app</span>
          <p>After your password, Wirefly asks a 6-digit code from your phone. A passkey can serve instead.</p>
        </div>
        <button class="btn btn-primary btn-sm" disabled={busy} onclick={startTotp}>Set up</button>
      </div>
    {/if}
    {#if confirming}
      <form class="row confirm" onsubmit={confirmAction}>
        <input class="input" type="password" placeholder="Your password" bind:value={confirmPassword} autocomplete="current-password" required />
        <button class="btn btn-sm" class:btn-danger={confirming === 'off'} class:btn-primary={confirming === 'codes'} disabled={busy}>
          {confirming === 'off' ? 'Turn off' : 'Make new codes'}
        </button>
        <button type="button" class="btn btn-ghost btn-sm" onclick={() => (confirming = null)}>Cancel</button>
      </form>
      {#if confirming === 'off' && lastFactor}<p class="warn small">Your account will be protected by its password alone.</p>{/if}
    {/if}
  </section>

  <section>
    <div class="where"><Fingerprint size={14} /> Passkeys</div>
    <p class="muted small">
      Sign in with your fingerprint, face or device PIN, without a password; a passkey also serves as the second step. A passkey works
      at the address it was made on.
    </p>
    {#if account.passkeys.length}
      <ul class="list">
        {#each account.passkeys as p (p.id)}
          <li>
            <Fingerprint size={15} />
            <div class="grow">
              <div class="name">{p.name}</div>
              <div class="muted small">for {p.rp_id} · added {date(p.created)} · used {ago(p.last_used)}</div>
            </div>
            <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => removePasskey(p.id)} aria-label="Remove {p.name}"><Trash2 size={13} /></button>
          </li>
        {/each}
      </ul>
      {#if account.passkeys.length === 1 && !account.totp}<p class="muted small">Removing it leaves your account with its password alone.</p>{/if}
    {/if}
    {#if canPasskey}
      <div class="row">
        <input class="input" placeholder="Name (e.g. MacBook, iPhone)" bind:value={passkeyName} maxlength="60" />
        <button class="btn btn-sm" disabled={busy} onclick={addPasskey}><Plus size={13} /> Add a passkey</button>
      </div>
    {:else}
      <p class="note small">Browsers offer passkeys on HTTPS pages only (and on localhost): open Wirefly by its HTTPS address to add one.</p>
    {/if}
  </section>

  <section>
    <div class="where"><MonitorSmartphone size={14} /> Sessions</div>
    <ul class="list">
      {#each account.sessions as s (s.id)}
        <li>
          <MonitorSmartphone size={15} />
          <div class="grow">
            <div class="name">{s.agent} {#if s.current}<span class="pill on">This browser</span>{/if}</div>
            <div class="muted small">{s.address} · signed in {date(s.created)} · active {ago(s.last_seen)}{s.remember ? '' : ' · ends with the browser'}</div>
          </div>
          {#if !s.current}<button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => endSession(s.id)}>Sign out</button>{/if}
        </li>
      {/each}
    </ul>
    {#if account.sessions.length > 1}
      <div class="row"><button class="btn btn-sm" disabled={busy} onclick={endOthers}>Sign out of all other sessions</button></div>
    {/if}
  </section>

  {#if account.role === 'admin'}
  <section>
    <div class="where"><KeySquare size={14} /> Access tokens</div>
    <p class="muted small">
      For scripts and AI clients: send <code>Authorization: Bearer wfy_…</code> to the API or to <code>/mcp</code>. A token acts as your
      account, without second step.
    </p>
    {#if newToken}
      <div class="codes-box">
        <p><strong>Your new token.</strong> Copy it now: it is not shown again.</p>
        <button class="secret mono wrap" onclick={() => copy(newToken!, 'Token')}>{newToken}</button>
        <div class="row"><button class="btn btn-sm" onclick={() => copy(newToken!, 'Token')}><Copy size={13} /> Copy</button><button class="btn btn-primary btn-sm push" onclick={() => (newToken = null)}>Done</button></div>
      </div>
    {/if}
    {#if account.tokens.length}
      <ul class="list">
        {#each account.tokens as t (t.id)}
          <li>
            <KeySquare size={15} />
            <div class="grow">
              <div class="name">{t.name}</div>
              <div class="muted small">made {date(t.created)} · {t.expires ? `expires ${date(t.expires)}` : 'never expires'} · used {ago(t.last_used)}</div>
            </div>
            <button class="btn btn-ghost btn-sm" disabled={busy} onclick={() => removeToken(t.id)}>Revoke</button>
          </li>
        {/each}
      </ul>
    {/if}
    <form class="row" onsubmit={addToken}>
      <input class="input" placeholder="Name (e.g. backup script)" bind:value={tokenName} maxlength="60" required />
      <select class="input narrow" bind:value={tokenExpires} aria-label="Expires">
        {#each TOKEN_EXPIRIES as x (x.id)}<option value={x.id}>{x.label}</option>{/each}
      </select>
      <button class="btn btn-sm" disabled={busy}><Plus size={13} /> Create</button>
    </form>
  </section>
  {/if}
{:else if error}
  <p class="error" role="alert">{error}</p>
{:else}
  <p class="muted">Loading…</p>
{/if}

<style>
  .stack {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }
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
  .row .input.narrow {
    flex: none;
    width: 130px;
    min-width: 0;
  }
  .push {
    margin-left: auto;
  }
  .small {
    font-size: var(--text-xs);
  }
  .muted {
    color: var(--text-3);
    margin: 0;
  }
  .warn {
    margin: 0;
    color: var(--warn);
  }
  .danger {
    color: var(--danger);
  }
  .pill {
    margin-left: auto;
    padding: 1px 8px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: 10.5px;
    text-transform: none;
    letter-spacing: 0;
    font-weight: 500;
  }
  .name .pill {
    margin-left: 6px;
  }
  .pill.on {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 40%, var(--border));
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
    gap: var(--space-3);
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
  .totp-setup {
    display: flex;
    gap: var(--space-4);
    align-items: flex-start;
    font-size: var(--text-sm);
  }
  .totp-setup p {
    margin: 0;
    color: var(--text-2);
    line-height: 1.5;
  }
  .qr {
    flex: none;
    width: 168px;
    padding: 6px;
    border-radius: var(--radius-md);
    background: #fff;
  }
  .qr :global(svg) {
    display: block;
    width: 100%;
    height: auto;
  }
  .secret {
    align-self: flex-start;
    padding: 6px 10px;
    border: 1px dashed var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text);
    font-size: var(--text-sm);
    letter-spacing: 0.05em;
    cursor: copy;
    user-select: all;
  }
  .secret.wrap {
    align-self: stretch;
    word-break: break-all;
    text-align: left;
  }
  .otp {
    max-width: 130px;
    letter-spacing: 0.12em;
  }
  .codes-box {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-3);
    border: 1px solid color-mix(in srgb, var(--accent) 40%, var(--border));
    border-radius: var(--radius-md);
    background: color-mix(in srgb, var(--accent) 6%, transparent);
    font-size: var(--text-sm);
  }
  .codes-box p {
    margin: 0;
    line-height: 1.5;
  }
  .codes {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 4px var(--space-5);
    margin: 0;
    padding-left: 1.6em;
    font-family: var(--font-mono);
  }
  .confirm {
    margin-top: var(--space-1);
  }
  .note {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    margin: 0;
    padding: var(--space-3);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.5;
  }
  .note p {
    margin: 0;
  }
  code {
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
</style>
