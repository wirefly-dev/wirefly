<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { fade } from 'svelte/transition';
  import { KeyRound, Fingerprint, ShieldCheck, ArrowLeft, UserPlus } from '@lucide/svelte';
  import { ApiError } from '../api';
  import { auth, authApi, type LoginResult } from '../stores/auth.svelte';
  import { getPasskey, passkeyError, passkeysPossible } from './webauthn';

  /**
   * The sign-in screen: the first account (setup), name and password, then the second step when the account
   * has one, or the first password to change. `overlay`: shown over the app when its session ended.
   */
  let { overlay = false, ondone }: { overlay?: boolean; ondone: () => void } = $props();

  type Step = 'setup' | 'login' | 'second' | 'change';

  const fromHash = () => {
    const q = location.hash.split('?')[1] ?? '';
    return new URLSearchParams(q).get('code') ?? '';
  };

  let step = $state<Step>(auth.status?.must_change ? 'change' : auth.status?.setup ? 'setup' : 'login');
  let name = $state('');
  let password = $state('');
  let again = $state('');
  let current = $state('');
  let code = $state(fromHash());
  let remember = $state(true);
  let ticket = $state('');
  let methods = $state<string[]>([]);
  let recovery = $state(false);
  let otp = $state('');
  let busy = $state(false);
  let error = $state('');
  let firstField: HTMLInputElement | undefined = $state();
  const canPasskey = passkeysPossible();

  onMount(() => firstField?.focus());

  const msg = (e: unknown) => (e instanceof ApiError || e instanceof Error ? e.message : String(e));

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

  async function after(r: LoginResult) {
    if (r.done) {
      if (location.hash.startsWith('#/setup')) history.replaceState(null, '', '#/editor');
      const status = await auth.load();
      if (status.must_change) {
        step = 'change';
        current = password;
        return;
      }
      auth.expired = false;
      ondone();
      return;
    }
    ticket = r.ticket ?? '';
    methods = r.methods ?? [];
    step = 'second';
    otp = '';
    recovery = false;
    await tick();
    firstField?.focus();
    if (!methods.includes('totp') && methods.includes('passkey') && canPasskey) await passkey();
  }

  const setup = (e: Event) => {
    e.preventDefault();
    if (password !== again) return void (error = 'The two passwords differ');
    run(async () => after(await authApi.setup(code, name, password)));
  };

  const login = (e: Event) => {
    e.preventDefault();
    run(async () => after(await authApi.login(name, password, remember)));
  };

  const second = (e: Event) => {
    e.preventDefault();
    run(async () => after(await authApi.code(ticket, otp)));
  };

  const change = (e: Event) => {
    e.preventDefault();
    if (password !== again) return void (error = 'The two passwords differ');
    run(async () => {
      await authApi.password(current, password);
      await auth.load();
      auth.expired = false;
      ondone();
    });
  };

  async function passkey() {
    await run(async () => {
      const start = await authApi.passkeyOptions(step === 'second' ? ticket : null, remember);
      let credential;
      try {
        credential = await getPasskey(start.options);
      } catch (e) {
        const text = passkeyError(e);
        if (text) throw new Error(text);
        if (step === 'second') {
          // the ticket of the password went with the passkey's request: start again
          step = 'login';
          password = '';
        }
        return;
      }
      await after(await authApi.passkeyLogin(start.ticket, credential));
    });
  }

  function back() {
    step = 'login';
    error = '';
    password = '';
  }
</script>

<div class="page" class:overlay transition:fade={{ duration: 150 }}>
  <div class="card" role="dialog" aria-modal={overlay} aria-labelledby="signin-title">
    <div class="brand">
      <img src="/logo.svg" alt="" width="34" height="34" />
      <span>Wirefly</span>
    </div>

    {#if step === 'setup'}
      <h1 id="signin-title"><UserPlus size={18} /> Create the first account</h1>
      <p class="lead">
        Wirefly now asks who you are. The setup code is in Wirefly's console output (<code>docker logs</code> for a container): it
        changes at each start.
      </p>
      <form onsubmit={setup}>
        <label>Setup code<input class="input mono" bind:value={code} autocomplete="off" spellcheck="false" placeholder="ABCD-EFGH-JKLM" required /></label>
        <label>Name<input class="input" bind:this={firstField} bind:value={name} autocomplete="username" autocapitalize="none" spellcheck="false" required /></label>
        <label>Password<input class="input" type="password" bind:value={password} autocomplete="new-password" minlength="10" required /></label>
        <label>Password again<input class="input" type="password" bind:value={again} autocomplete="new-password" minlength="10" required /></label>
        <p class="hint">10 characters or more. You can add two-factor authentication and passkeys in Settings afterwards.</p>
        {#if error}<p class="error" role="alert">{error}</p>{/if}
        <button class="btn btn-primary wide" disabled={busy}>{busy ? 'Creating…' : 'Create the account'}</button>
      </form>
    {:else if step === 'login'}
      <h1 id="signin-title">{overlay ? 'Your session ended' : 'Sign in'}</h1>
      {#if overlay}<p class="lead">Sign in again: what you were editing is still here.</p>{/if}
      <form onsubmit={login}>
        <label>Name<input class="input" bind:this={firstField} bind:value={name} autocomplete="username webauthn" autocapitalize="none" spellcheck="false" required /></label>
        <label>Password<input class="input" type="password" bind:value={password} autocomplete="current-password" required /></label>
        <label class="check"><input type="checkbox" bind:checked={remember} /> Stay signed in on this device</label>
        {#if error}<p class="error" role="alert">{error}</p>{/if}
        <button class="btn btn-primary wide" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
      {#if canPasskey}
        <div class="or"><span>or</span></div>
        <button class="btn wide" disabled={busy} onclick={passkey}><Fingerprint size={15} /> Sign in with a passkey</button>
      {/if}
    {:else if step === 'second'}
      <h1 id="signin-title"><ShieldCheck size={18} /> Two-factor authentication</h1>
      {#if methods.includes('totp')}
        <form onsubmit={second}>
          <label>
            {recovery ? 'A recovery code' : 'The code from your authenticator app'}
            <input
              class="input mono code"
              bind:this={firstField}
              bind:value={otp}
              autocomplete="one-time-code"
              inputmode={recovery ? 'text' : 'numeric'}
              placeholder={recovery ? 'abcd-efgh' : '123 456'}
              spellcheck="false"
              required
            />
          </label>
          {#if error}<p class="error" role="alert">{error}</p>{/if}
          <button class="btn btn-primary wide" disabled={busy}>{busy ? 'Checking…' : 'Continue'}</button>
        </form>
        {#if methods.includes('recovery')}
          <button class="link" onclick={() => ((recovery = !recovery), (otp = ''))}>
            {recovery ? 'Use the authenticator app' : 'Lost your phone? Use a recovery code'}
          </button>
        {/if}
      {:else if error}
        <p class="error" role="alert">{error}</p>
      {/if}
      {#if methods.includes('passkey')}
        {#if canPasskey}
          {#if methods.includes('totp')}<div class="or"><span>or</span></div>{/if}
          <button class="btn wide" class:btn-primary={!methods.includes('totp')} disabled={busy} onclick={passkey}
            ><Fingerprint size={15} /> Use a passkey</button
          >
        {:else if !methods.includes('totp')}
          <p class="hint">This account's second step is a passkey, and passkeys work on HTTPS pages only: open Wirefly by its HTTPS address.</p>
        {/if}
      {/if}
      <button class="link back" onclick={back}><ArrowLeft size={13} /> Another account</button>
    {:else}
      <h1 id="signin-title"><KeyRound size={18} /> Choose your password</h1>
      <p class="lead">Your account was made with a first password: replace it with one only you know.</p>
      <form onsubmit={change}>
        <label>First password<input class="input" type="password" bind:value={current} autocomplete="current-password" required /></label>
        <label>New password<input class="input" type="password" bind:this={firstField} bind:value={password} autocomplete="new-password" minlength="10" required /></label>
        <label>New password again<input class="input" type="password" bind:value={again} autocomplete="new-password" minlength="10" required /></label>
        {#if error}<p class="error" role="alert">{error}</p>{/if}
        <button class="btn btn-primary wide" disabled={busy}>{busy ? 'Saving…' : 'Save and continue'}</button>
      </form>
    {/if}
  </div>
</div>

<style>
  .page {
    position: fixed;
    inset: 0;
    display: grid;
    place-items: center;
    padding: var(--space-4);
    background:
      radial-gradient(circle at 20% 10%, var(--accent-soft), transparent 45%),
      var(--bg);
    z-index: 100;
    overflow-y: auto;
  }
  .page.overlay {
    background: color-mix(in srgb, var(--bg) 70%, transparent);
    backdrop-filter: blur(6px);
  }
  .card {
    width: min(380px, 100%);
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-6) var(--space-5) var(--space-5);
    border: 1px solid var(--border);
    border-radius: var(--radius-xl);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
  }
  .brand {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    margin-bottom: var(--space-2);
    font-size: var(--text-lg);
    font-weight: 650;
  }
  h1 {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    margin: 0;
    font-size: var(--text-lg);
    text-align: center;
  }
  h1 :global(svg) {
    color: var(--accent);
  }
  .lead {
    margin: 0;
    color: var(--text-2);
    font-size: var(--text-sm);
    line-height: 1.5;
    text-align: center;
  }
  form {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 5px;
    font-size: var(--text-sm);
    font-weight: 500;
  }
  label.check {
    flex-direction: row;
    align-items: center;
    gap: var(--space-2);
    font-weight: 400;
    color: var(--text-2);
  }
  .input.code {
    height: 42px;
    font-size: var(--text-lg);
    letter-spacing: 0.15em;
    text-align: center;
  }
  .wide {
    width: 100%;
    justify-content: center;
    height: 38px;
  }
  .hint {
    margin: 0;
    color: var(--text-3);
    font-size: var(--text-xs);
    line-height: 1.5;
  }
  .error {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-sm);
    background: color-mix(in srgb, var(--danger) 10%, transparent);
    color: var(--danger);
    font-size: var(--text-sm);
  }
  .or {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-3);
    font-size: var(--text-xs);
  }
  .or::before,
  .or::after {
    content: '';
    flex: 1;
    border-top: 1px solid var(--border);
  }
  .link {
    align-self: center;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    border: 0;
    background: none;
    color: var(--accent);
    font-size: var(--text-xs);
    cursor: pointer;
  }
  .link:hover {
    text-decoration: underline;
  }
  .back {
    color: var(--text-3);
  }
  code {
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
</style>
