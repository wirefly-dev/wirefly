<script lang="ts">
  import { onMount } from 'svelte';
  import { Users, UserPlus, Trash2, ShieldOff, Copy, Wand2 } from '@lucide/svelte';
  import { auth, authApi, ROLES, type Role, type UserInfo } from '../stores/auth.svelte';
  import { live } from '../stores/live.svelte';
  import { checkedText } from '../stores/packupdates';
  import { firstPassword, protection } from './account';

  /** Settings › Users: the accounts of this Wirefly and their roles (admin, dashboard, read only). */

  let users = $state<UserInfo[] | null>(null);
  let error = $state('');
  let busy = $state(false);
  let name = $state('');
  let password = $state('');
  let role = $state<Role>('admin');
  let made = $state<{ name: string; password: string } | null>(null);
  /** `remove:<name>` or `reset:<name>`, asking a second click */
  let confirming = $state<string | null>(null);

  const msg = (e: unknown) => (e instanceof Error ? e.message : String(e));

  async function load() {
    try {
      users = await authApi.users();
    } catch (e) {
      error = msg(e);
    }
  }

  onMount(load);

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

  const add = (e: Event) => {
    e.preventDefault();
    run(async () => {
      const r = await authApi.userAdd(name, password, role);
      made = { name: r.name, password };
      name = password = '';
      role = 'admin';
      await load();
    });
  };

  const remove = (n: string) =>
    run(async () => {
      await authApi.userRemove(n);
      confirming = null;
      live.toast(`Account ${n} removed`, 'success', 3);
      await load();
    });

  const admins = $derived(users?.filter((u) => u.role === 'admin').length ?? 0);

  const changeRole = (u: UserInfo, to: Role) =>
    run(async () => {
      try {
        await authApi.userRole(u.name, to);
      } finally {
        await load(); // refused: the select goes back to the role it has
      }
      if (u.name === auth.status?.user && to !== 'admin') location.reload(); // yourself: the app follows
      else live.toast(`${u.name}: ${ROLES.find((r) => r.id === to)?.label}`, 'success', 2.5);
    });

  const reset = (n: string) =>
    run(async () => {
      await authApi.userReset2fa(n);
      confirming = null;
      live.toast(`${n} signs in with the password alone now`, 'warning', 4);
      await load();
    });

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      live.toast('Copied', 'success', 2);
    } catch {
      live.toast('Copy failed: select the text and copy it', 'warning', 3);
    }
  }
</script>

{#if !auth.status?.enabled}
  <p class="note">Sign-in is off on this Wirefly (<code>WIREFLY_AUTH=off</code>): accounts are not used.</p>
{:else}
  {#if error}<p class="error" role="alert">{error}</p>{/if}
  <section>
    <div class="where"><Users size={14} /> Accounts</div>
    {#if users}
      <ul class="list">
        {#each users as u (u.name)}
          <li>
            <span class="initial">{u.name.slice(0, 1).toUpperCase()}</span>
            <div class="grow">
              <div class="name">
                {u.name}
                {#if u.name === auth.status.user}<span class="pill on">You</span>{/if}
                {#if u.must_change}<span class="pill">First password</span>{/if}
              </div>
              <div class="muted small">{protection(u.two_factor)} · active {u.last_seen ? checkedText(u.last_seen) : 'never'}</div>
            </div>
            {#if confirming === `remove:${u.name}`}
              <span class="small">Remove {u.name}?</span>
              <button class="btn btn-danger btn-sm" disabled={busy} onclick={() => remove(u.name)}>Remove</button>
              <button class="btn btn-ghost btn-sm" onclick={() => (confirming = null)}>Cancel</button>
            {:else if confirming === `reset:${u.name}`}
              <span class="small">Remove its codes and passkeys?</span>
              <button class="btn btn-danger btn-sm" disabled={busy} onclick={() => reset(u.name)}>Reset</button>
              <button class="btn btn-ghost btn-sm" onclick={() => (confirming = null)}>Cancel</button>
            {:else}
              <select
                class="input role"
                aria-label="Role of {u.name}"
                value={u.role}
                disabled={busy || (u.role === 'admin' && admins === 1)}
                title={u.role === 'admin' && admins === 1 ? 'The last admin stays admin' : ROLES.find((r) => r.id === u.role)?.hint}
                onchange={(e) => changeRole(u, (e.currentTarget as HTMLSelectElement).value as Role)}
              >
                {#each ROLES as r (r.id)}<option value={r.id}>{r.label}</option>{/each}
              </select>
              {#if u.two_factor.length}
                <button class="btn btn-ghost btn-sm" title="For an account that lost its phone and its recovery codes" onclick={() => (confirming = `reset:${u.name}`)}
                  ><ShieldOff size={13} /> Reset 2FA</button
                >
              {/if}
              <button
                class="btn btn-ghost btn-sm"
                disabled={users.length === 1 || (u.role === 'admin' && admins === 1)}
                title={users.length === 1 ? 'The last account cannot be removed' : u.role === 'admin' && admins === 1 ? 'The last admin cannot be removed' : `Remove ${u.name}`}
                onclick={() => (confirming = `remove:${u.name}`)}><Trash2 size={13} /></button
              >
            {/if}
          </li>
        {/each}
      </ul>
    {:else}
      <p class="muted">Loading…</p>
    {/if}
  </section>

  <section>
    <div class="where"><UserPlus size={14} /> Add an account</div>
    {#if made}
      <div class="made">
        <p>
          Account <strong>{made.name}</strong> is ready. Give its first password to its owner, who chooses their own at the first
          sign-in:
        </p>
        <div class="row">
          <button class="secret mono" onclick={() => copy(made!.password)}>{made.password}</button>
          <button class="btn btn-sm" onclick={() => copy(made!.password)}><Copy size={13} /> Copy</button>
          <button class="btn btn-primary btn-sm push" onclick={() => (made = null)}>Done</button>
        </div>
      </div>
    {:else}
      <form class="row" onsubmit={add}>
        <input class="input" placeholder="Name" bind:value={name} autocapitalize="none" spellcheck="false" maxlength="32" required />
        <input class="input mono" placeholder="First password" bind:value={password} minlength="10" required />
        <select class="input role" bind:value={role} aria-label="Role" title={ROLES.find((r) => r.id === role)?.hint}>
          {#each ROLES as r (r.id)}<option value={r.id}>{r.label}</option>{/each}
        </select>
        <button type="button" class="btn btn-ghost btn-sm" title="Make one up" onclick={() => (password = firstPassword())}><Wand2 size={13} /></button>
        <button class="btn btn-sm" disabled={busy}><UserPlus size={13} /> Add</button>
      </form>
      <p class="muted small">Names: lowercase letters, digits, '.', '_' or '-'. The new account replaces its first password at its first sign-in.</p>
      <ul class="roles muted small">
        {#each ROLES as r (r.id)}<li><strong>{r.label}</strong>: {r.hint}.</li>{/each}
      </ul>
    {/if}
  </section>
{/if}

<style>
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
  }
  .list li + li {
    border-top: 1px solid var(--border);
  }
  .initial {
    display: grid;
    place-items: center;
    flex: none;
    width: 28px;
    height: 28px;
    margin-right: var(--space-1);
    border-radius: 50%;
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 650;
    font-size: var(--text-sm);
  }
  .grow {
    flex: 1;
    min-width: 0;
  }
  .name {
    font-size: var(--text-sm);
  }
  .pill {
    margin-left: 6px;
    padding: 1px 8px;
    border-radius: 999px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: 10.5px;
  }
  .pill.on {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 40%, var(--border));
  }
  .row {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
  }
  .row .input {
    flex: 1;
    min-width: 140px;
  }
  .push {
    margin-left: auto;
  }
  .input.role,
  .row .input.role {
    flex: none;
    width: auto;
    min-width: 0;
    height: 30px;
    padding: 0 var(--space-2);
    font-size: var(--text-xs);
  }
  .roles {
    margin: var(--space-2) 0 0;
    padding-left: var(--space-4);
  }
  .small {
    font-size: var(--text-xs);
  }
  .muted {
    margin: 0;
    color: var(--text-3);
  }
  .made {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-3);
    border: 1px solid color-mix(in srgb, var(--accent) 40%, var(--border));
    border-radius: var(--radius-md);
    background: color-mix(in srgb, var(--accent) 6%, transparent);
    font-size: var(--text-sm);
  }
  .made p {
    margin: 0;
    line-height: 1.5;
  }
  .secret {
    padding: 6px 10px;
    border: 1px dashed var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text);
    cursor: copy;
    user-select: all;
  }
  .note {
    margin: 0;
    padding: var(--space-3);
    border-radius: var(--radius-md);
    background: var(--surface-2);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  code {
    font-family: var(--font-mono);
    font-size: 0.92em;
  }
</style>
