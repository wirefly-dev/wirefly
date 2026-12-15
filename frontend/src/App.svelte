<script lang="ts">
  import { Workflow, LayoutDashboard, Moon, Sun, Search, Rocket, Check, Code2, Settings, LogOut } from '@lucide/svelte';
  import { untrack } from 'svelte';
  import { ApiError } from './lib/api';
  import { ui } from './lib/stores/ui.svelte';
  import { flows } from './lib/stores/flows.svelte';
  import { live } from './lib/stores/live.svelte';
  import Editor from './lib/editor/Editor.svelte';
  import Dashboard from './lib/dashboard/Dashboard.svelte';
  import Studio from './lib/studio/Studio.svelte';
  import CommandPalette from './lib/editor/CommandPalette.svelte';
  import ImportDialog from './lib/editor/ImportDialog.svelte';
  import HistoryDialog from './lib/editor/HistoryDialog.svelte';
  import GitDialog from './lib/editor/GitDialog.svelte';
  import TemplatesDialog from './lib/editor/TemplatesDialog.svelte';
  import ManagePalette from './lib/editor/ManagePalette.svelte';
  import SettingsDialog from './lib/SettingsDialog.svelte';
  import { packUpdates } from './lib/stores/updates.svelte';
  import { auth } from './lib/stores/auth.svelte';
  import SignIn from './lib/auth/SignIn.svelte';
  import Toasts from './lib/Toasts.svelte';
  import { preloadMonaco } from './lib/editor/monaco';
  import { api } from './lib/api';
  import { fieldtexts, fill } from './lib/editor/fieldtexts';
  import { onlyConfigFailures } from './lib/stores/configerrors';

  $effect(() => {
    document.documentElement.dataset.theme = ui.theme;
    // the phone's status bar takes the top bar's colour
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', ui.theme === 'dark' ? '#141925' : '#ffffff');
  });

  preloadMonaco();

  // updates found while no editor was open: announced once, then followed on the live connection
  if (auth.admin) packUpdates.load().then((fresh) => live.announceUpdates(fresh)).catch(() => {});

  let accountOpen = $state(false);

  // an iPhone turned back from landscape may leave the document scrolled: put it back
  function unscroll() {
    if (window.scrollY || window.scrollX) window.scrollTo(0, 0);
  }
  $effect(() => {
    window.addEventListener('orientationchange', unscroll);
    window.visualViewport?.addEventListener('resize', unscroll);
    return () => {
      window.removeEventListener('orientationchange', unscroll);
      window.visualViewport?.removeEventListener('resize', unscroll);
    };
  });

  let project = $state('');
  let version = $state('');
  api
    .get<{ name: string; version: string }>('/api/info')
    .then((i) => {
      project = i.name;
      version = i.version;
    })
    .catch(() => {});

  let deployed = $state(false);
  async function deploy() {
    if (!flows.dirty || flows.deploying) return;
    try {
      const res = await flows.deploy();
      const errors = Object.entries(res.errors);
      const configNodes = Object.keys(res.field_errors).length;
      if (errors.length) {
        const [id, err] = errors[0];
        const name = flows.findNode(id)?.data.config.name || id;
        // "config errors" only when every failed node failed on its config: another failure is named as such
        const head = onlyConfigFailures(res.errors, res.field_errors)
          ? fill(fieldtexts['deploy.config_errors'], { n: configNodes })
          : fill(fieldtexts['deploy.errors'], { n: errors.length });
        live.toast(`${head} — ${name}: ${err}`, 'warning');
      } else {
        const n = res.started;
        live.toast(n ? `Deployed — ${n} node${n > 1 ? 's' : ''} (re)started` : 'Deployed — wiring updated', 'success');
      }
      deployed = true;
      setTimeout(() => (deployed = false), 1600);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        flows.outOfDate = true;
        live.toast('Not deployed: the flows were deployed from another window meanwhile. Reload the page to get them (your changes here would overwrite theirs).', 'error', 12);
      } else live.toast(`Deploy failed: ${e instanceof Error ? e.message : e}`, 'error');
    }
  }

  // another editor deployed: say it once, while there is still time to avoid a conflict
  $effect(() => {
    if (flows.outOfDate)
      untrack(() => live.toast('The flows were deployed from another window. Reload to get them before deploying from here.', 'warning', 10));
  });

  function onkeydown(e: KeyboardEvent) {
    if (e.key === 'Escape' && ui.kiosk && !ui.paletteOpen) {
      ui.setView('dashboard'); // leave the full screen
      return;
    }
    if (!auth.admin) return; // a dashboard account: no command palette, no deploy
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      ui.paletteOpen = !ui.paletteOpen;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd' && ui.view === 'editor') {
      e.preventDefault();
      deploy();
    }
  }
</script>

<svelte:window {onkeydown} onclick={(e) => accountOpen && !(e.target as Element).closest?.('.account') && (accountOpen = false)} />

<div class="shell" class:kiosk={ui.kiosk && ui.view === 'dashboard'}>
  {#if !(ui.kiosk && ui.view === 'dashboard')}
  <header class="topbar">
    <div class="brand">
      <img src="/logo.svg" alt="" width="26" height="26" />
      <span class="name">Wirefly</span>
      {#if version}<span class="version" title="Wirefly {version}">v{version}</span>{/if}
      {#if project}<span class="project">{project}</span>{/if}
    </div>

    {#if auth.admin}
    <nav class="seg" aria-label="View">
      <button class:active={ui.view === 'editor'} onclick={() => ui.setView('editor')} title="Flows">
        <Workflow size={15} /> <span class="seg-label">Flows</span>
      </button>
      <button class:active={ui.view === 'dashboard'} onclick={() => ui.setView('dashboard')} title="Dashboard">
        <LayoutDashboard size={15} /> <span class="seg-label">Dashboard</span>
      </button>
      <button class:active={ui.view === 'studio'} onclick={() => ui.setView('studio')} title="Studio">
        <Code2 size={15} /> <span class="seg-label">Studio</span>
      </button>
      <span class="seg-thumb" style="--i: {['editor', 'dashboard', 'studio'].indexOf(ui.view)}"></span>
    </nav>
    {:else if !auth.canAct}
      <span class="readonly" title="This account looks at the dashboard; its controls do nothing">Read only</span>
    {:else}
      <span></span>
    {/if}

    <div class="actions">
      {#if auth.admin}
        <button class="search" onclick={() => (ui.paletteOpen = true)} aria-label="Search or run a command">
          <Search size={14} />
          <span>Search or run a command…</span>
          <span class="kbd">Ctrl K</span>
        </button>
      {/if}
      <span class="runtime" class:off={!live.connected} title={live.connected ? 'Runtime connected' : 'Reconnecting to the runtime…'}>
        <span class="live"></span> {live.connected ? 'Running' : 'Offline'}
      </span>
      <button class="btn btn-ghost btn-icon" onclick={() => ui.toggleTheme()} aria-label="Toggle theme">
        {#if ui.theme === 'dark'}<Sun size={16} />{:else}<Moon size={16} />{/if}
      </button>
      {#if auth.admin}
        <button class="btn btn-ghost btn-icon" onclick={() => (ui.settingsOpen = true)} aria-label="Settings" title="Settings">
          <Settings size={16} />
        </button>
      {/if}
      {#if auth.status?.user}
        <div class="account">
          <button class="avatar" aria-label="Account: {auth.status.user}" title={auth.status.user} aria-expanded={accountOpen} onclick={() => (accountOpen = !accountOpen)}>
            {auth.status.user.slice(0, 1).toUpperCase()}
          </button>
          {#if accountOpen}
            <div class="account-menu" role="menu">
              <div class="who">Signed in as <strong>{auth.status.user}</strong></div>
              <button role="menuitem" onclick={() => ((accountOpen = false), (ui.settingsSection = 'account'), (ui.settingsOpen = true))}
                ><Settings size={14} /> Account settings</button
              >
              <button role="menuitem" onclick={() => auth.signOut()}><LogOut size={14} /> Sign out</button>
            </div>
          {/if}
        </div>
      {/if}
      {#if auth.admin}
      <button
        class="btn deploy"
        class:btn-primary={flows.dirty}
        disabled={(!flows.dirty && !deployed) || flows.deploying}
        onclick={deploy}
        title="Deploy (Ctrl+D)"
      >
        {#if deployed}
          <Check size={15} /> <span class="deploy-label">Deployed</span>
        {:else}
          <Rocket size={15} /> <span class="deploy-label">Deploy</span>
          {#if flows.dirty}<span class="badge">{Math.max(flows.changed.size, 1)}</span>{/if}
        {/if}
      </button>
      {/if}
    </div>
  </header>
  {/if}

  <main>
    {#if !auth.admin}
      <Dashboard />
    {:else if ui.view === 'editor'}
      <Editor />
    {:else if ui.view === 'dashboard'}
      <Dashboard />
    {:else}
      <Studio />
    {/if}
  </main>
</div>

{#if ui.paletteOpen}
  <CommandPalette onclose={() => (ui.paletteOpen = false)} ondeploy={deploy} />
{/if}
{#if ui.importOpen}
  <ImportDialog onclose={() => (ui.importOpen = false)} />
{/if}
{#if ui.historyOpen}
  <HistoryDialog onclose={() => (ui.historyOpen = false)} />
{/if}
{#if ui.gitOpen}
  <GitDialog onclose={() => (ui.gitOpen = false)} />
{/if}
{#if ui.templatesOpen}
  <TemplatesDialog onclose={() => (ui.templatesOpen = false)} />
{/if}
{#if ui.manageTab}
  <ManagePalette initial={ui.manageTab} onclose={() => (ui.manageTab = null)} />
{/if}
{#if auth.expired}
  <SignIn overlay ondone={() => {}} />
{/if}
{#if ui.settingsOpen}
  <SettingsDialog onclose={() => (ui.settingsOpen = false)} />
{/if}
<Toasts />

<style>
  .shell {
    display: grid;
    /* a phone's notch or status bar above the top bar (0 elsewhere) */
    grid-template-rows: calc(52px + env(safe-area-inset-top)) 1fr;
    grid-template-columns: minmax(0, 1fr); /* the page never grows wider than the screen */
    height: 100%;
  }
  .shell.kiosk {
    grid-template-rows: 1fr;
  }
  main {
    min-height: 0;
    position: relative;
  }

  .topbar {
    /* sticky, opaque and full width at the top: what iOS 26 looks for to give the status bar the bar's
       colour instead of its frosted blur (Home Screen web apps) */
    position: sticky;
    top: 0;
    display: grid;
    grid-template-columns: 1fr auto 1fr;
    align-items: center;
    gap: var(--space-4);
    padding: env(safe-area-inset-top) calc(var(--space-3) + env(safe-area-inset-right)) 0
      calc(var(--space-4) + env(safe-area-inset-left));
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    z-index: 10;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
  }
  .name {
    font-weight: 700;
    font-size: 15px;
    letter-spacing: -0.01em;
  }
  .version {
    align-self: flex-end;
    margin-bottom: 3px;
    color: var(--text-3);
    font-size: var(--text-xs);
    font-family: var(--font-mono);
    white-space: nowrap;
  }
  .project {
    margin-left: var(--space-2);
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    font-size: var(--text-xs);
    font-family: var(--font-mono);
    white-space: nowrap;
  }

  .readonly {
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-2);
    font-size: var(--text-xs);
    font-weight: 500;
  }
  .seg {
    position: relative;
    display: flex;
    padding: 3px;
    border-radius: 10px;
    background: var(--surface-3);
  }
  .seg button {
    position: relative;
    z-index: 1;
    display: flex;
    align-items: center;
    gap: 6px;
    width: 124px;
    justify-content: center;
    height: 30px;
    border: 0;
    background: none;
    color: var(--text-2);
    font-size: var(--text-sm);
    font-weight: 550;
    transition: color var(--dur) var(--ease);
  }
  .seg button.active {
    color: var(--text);
  }
  .seg-thumb {
    position: absolute;
    top: 3px;
    left: 3px;
    width: 124px;
    height: 30px;
    border-radius: 8px;
    background: var(--surface);
    box-shadow: var(--shadow-sm);
    transform: translateX(calc(var(--i) * 124px));
    transition: transform 260ms var(--ease);
  }

  .actions {
    display: flex;
    align-items: center;
    justify-content: flex-end;
    gap: var(--space-2);
  }
  .search {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    height: 32px;
    width: 280px;
    flex-shrink: 1;
    min-width: 0;
    padding: 0 6px 0 10px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    color: var(--text-3);
    font-size: var(--text-sm);
    transition: border-color var(--dur-fast) var(--ease);
  }
  .search:hover {
    border-color: var(--border-strong);
  }
  .search span:nth-child(2) {
    flex: 1;
    text-align: left;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .runtime {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 0 var(--space-2);
    color: var(--text-2);
    font-size: var(--text-sm);
  }
  .live {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--ok);
    box-shadow: 0 0 0 0 var(--ok);
    animation: live 2s infinite;
  }
  @keyframes live {
    0% {
      box-shadow: 0 0 0 0 rgba(18, 184, 134, 0.5);
    }
    70% {
      box-shadow: 0 0 0 7px rgba(18, 184, 134, 0);
    }
    100% {
      box-shadow: 0 0 0 0 rgba(18, 184, 134, 0);
    }
  }
  .runtime.off .live {
    background: var(--danger);
    animation: none;
  }
  .runtime.off {
    color: var(--danger);
  }
  .deploy {
    min-width: 108px;
    justify-content: center;
  }
  .deploy:disabled {
    opacity: 0.55;
    cursor: default;
  }
  .badge {
    display: inline-grid;
    place-items: center;
    min-width: 18px;
    height: 18px;
    padding: 0 5px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.25);
    font-size: 11px;
    font-weight: 700;
  }

  @media (max-width: 1100px) {
    .search span:nth-child(2),
    .project,
    .runtime {
      display: none;
    }
    .search {
      width: auto;
    }
  }
  @media (max-width: 720px) {
    .topbar {
      grid-template-columns: auto 1fr auto;
    }
    .name {
      display: none;
    }
    .seg button,
    .seg-thumb {
      width: 96px;
    }
    .seg-thumb {
      transform: translateX(calc(var(--i) * 96px));
    }
  }
  /* a phone: icons only, and nothing that needs a keyboard */
  @media (max-width: 560px) {
    .topbar {
      gap: var(--space-2);
      padding: env(safe-area-inset-top) calc(var(--space-2) + env(safe-area-inset-right)) 0
        calc(var(--space-3) + env(safe-area-inset-left));
    }
    .version,
    .search,
    .seg-label,
    .deploy-label {
      display: none;
    }
    .seg button,
    .seg-thumb {
      width: 44px;
    }
    .seg-thumb {
      transform: translateX(calc(var(--i) * 44px));
    }
    .actions {
      gap: 2px;
    }
    .deploy {
      min-width: 0;
    }
  }
  .account {
    position: relative;
  }
  .avatar {
    display: grid;
    place-items: center;
    width: 28px;
    height: 28px;
    border: 0;
    border-radius: 50%;
    background: var(--accent);
    color: var(--accent-contrast);
    font-size: var(--text-sm);
    font-weight: 650;
    cursor: pointer;
  }
  .avatar:hover {
    box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .account-menu {
    position: absolute;
    top: calc(100% + 6px);
    right: 0;
    z-index: 60;
    min-width: 200px;
    padding: var(--space-1);
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    box-shadow: var(--shadow-md);
  }
  .account-menu .who {
    padding: 6px 10px 8px;
    border-bottom: 1px solid var(--border);
    margin-bottom: var(--space-1);
    color: var(--text-2);
    font-size: var(--text-xs);
  }
  .account-menu button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: 6px 10px;
    border: 0;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text);
    font-size: var(--text-sm);
    text-align: left;
    cursor: pointer;
  }
  .account-menu button:hover {
    background: var(--surface-hover);
  }
</style>
