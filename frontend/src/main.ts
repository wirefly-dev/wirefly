import { mount } from 'svelte';
import '@fontsource-variable/inter';
import '@fontsource-variable/jetbrains-mono';
import '@xyflow/svelte/dist/base.css';
import './app.css';
import App from './App.svelte';
import Offline from './lib/Offline.svelte';
import { ui } from './lib/stores/ui.svelte';
import { loadCatalog } from './lib/catalog.svelte';
import { flows } from './lib/stores/flows.svelte';
import { dashboard } from './lib/stores/dashboard.svelte';
import { live } from './lib/stores/live.svelte';
import { auth } from './lib/stores/auth.svelte';
import SignIn from './lib/auth/SignIn.svelte';

document.documentElement.dataset.theme = ui.theme;
const target = document.getElementById('app')!;

async function bootstrap() {
  try {
    const status = await auth.load();
    if (!status.signed_in || status.must_change) {
      // nothing else is loaded before the account is known: the page starts again once signed in
      mount(SignIn, { target, props: { ondone: () => location.reload() } });
      return;
    }
    if (!auth.admin) ui.keepToDashboard();
  } catch (e) {
    mount(Offline, { target, props: { error: e instanceof Error ? e.message : String(e) } });
    return;
  }
  try {
    // the catalog must be known before flows are loaded (defaults, outputs…)
    await loadCatalog();
    await Promise.all([flows.load(), dashboard.load()]);
  } catch (e) {
    mount(Offline, { target, props: { error: e instanceof Error ? e.message : String(e) } });
    return;
  }
  live.connect();
  mount(App, { target });
}

bootstrap();
