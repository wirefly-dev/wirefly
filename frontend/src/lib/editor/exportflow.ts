import { api } from '../api';
import { flows } from '../stores/flows.svelte';
import { live } from '../stores/live.svelte';

/** Download a flow tab, as it is in the editor (deployed or not), as a Wirefly flow file: code inline, no passwords. */
export async function exportFlow(tabId: string): Promise<void> {
  const tab = flows.toApi().tabs.find((t) => t.id === tabId);
  if (!tab) return;
  try {
    const { filename, text } = await api.post<{ filename: string; text: string }>('/api/export/wirefly', tab);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
    live.toast(`“${tab.label}” exported as ${filename} — passwords and secret variables left out`, 'success', 5);
  } catch (e) {
    live.toast(`Export failed: ${e instanceof Error ? e.message : String(e)}`, 'error', 6);
  }
}
