// Pack updates found by the server, and the project's settings (Settings dialog). Both follow the live
// connection (`pack-updates`, `settings`); live.svelte.ts announces new updates with a toast.
import { api } from '../api';
import { freshUpdates, type ProjectSettings, type UpdatesSnapshot } from './packupdates';

const ANNOUNCED = 'bn-updates-announced';

function readAnnounced(): Record<string, string> {
  try {
    const v: unknown = JSON.parse(localStorage.getItem(ANNOUNCED) ?? '{}');
    return v && typeof v === 'object' ? (v as Record<string, string>) : {};
  } catch {
    return {};
  }
}

class PackUpdates {
  snap = $state<UpdatesSnapshot | null>(null);
  /** the packs with a newer commit on their repository */
  available = $derived(Object.entries(this.snap?.packs ?? {}).filter(([, u]) => u.available).map(([p]) => p));

  /** Take a snapshot; returns the packs whose update this browser has not announced yet. */
  set(snap: UpdatesSnapshot): string[] {
    this.snap = snap;
    if (snap.checking) return [];
    const { fresh, announced } = freshUpdates(snap, readAnnounced());
    try {
      localStorage.setItem(ANNOUNCED, JSON.stringify(announced));
    } catch {}
    return fresh;
  }

  async load(): Promise<string[]> {
    return this.set(await api.get<UpdatesSnapshot>('/api/palette/updates'));
  }

  async check(): Promise<string[]> {
    return this.set(await api.post<UpdatesSnapshot>('/api/palette/updates/check'));
  }
}

class Settings {
  values = $state<ProjectSettings | null>(null);

  async load() {
    this.values = await api.get<ProjectSettings>('/api/settings');
  }

  async save(change: Partial<ProjectSettings>) {
    this.values = await api.put<ProjectSettings>('/api/settings', change);
  }
}

export const packUpdates = new PackUpdates();
export const projectSettings = new Settings();
