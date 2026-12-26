import { api } from '../api';
import { flows } from '../stores/flows.svelte';
import { live } from '../stores/live.svelte';

/** Download a flow tab or a subflow, as it is in the editor (deployed or not), as a Wirefly flow file with the
 * subflows it uses: code inline, no passwords. */
export async function exportFlow(id: string): Promise<void> {
  const { tabs, subflows } = flows.toApi();
  const tab = tabs.find((t) => t.id === id);
  const sf = subflows.find((s) => s.id === id);
  if (!tab && !sf) return;
  const label = (tab ?? sf)!.label;
  try {
    const body = tab ? { tab, subflows } : { subflow: id, subflows };
    const { filename, text } = await api.post<{ filename: string; text: string }>('/api/export/wirefly', body);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'application/yaml' }));
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
    live.toast(`“${label}” exported as ${filename} — passwords and secret variables left out`, 'success', 5);
  } catch (e) {
    live.toast(`Export failed: ${e instanceof Error ? e.message : String(e)}`, 'error', 6);
  }
}
