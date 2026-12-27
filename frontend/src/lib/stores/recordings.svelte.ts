// The messages recorded at some nodes, and their replay, kept up to date by the live connection.
import { api } from '../api';
import type { ClipboardData } from './flows.svelte';
import type { Msg } from './live.svelte';

export interface About {
  created: string;
  nodes: Record<string, { name: string; type: string }>;
  count: number;
  /** too big to be kept */
  skipped: number;
  /** it stopped by itself, at the limit */
  full: boolean;
}
export interface Recording extends About {
  id: string;
  size: number;
}
export interface Recorded {
  /** seconds since the recording began */
  at: number;
  node: string;
  msg: Msg;
  /** what could not be kept as it was */
  lost?: string[];
}
export interface Step {
  kind: 'sent' | 'held' | 'error' | 'missing';
  node: string;
  name: string;
  type: string;
  msg: Msg | null;
  output?: number;
  text?: string;
}
export interface ReplayState {
  recording: string;
  running: boolean;
  hold: boolean;
  sent: number;
  total: number;
  ending: string;
  step_count: number;
}
export type ReplayReport = ReplayState & { steps: Step[] };

class Recordings {
  /** what is being recorded now */
  current = $state<About | null>(null);
  list = $state.raw<Recording[]>([]);
  loaded = $state(false);
  replay = $state.raw<ReplayReport | null>(null);
  /** held back by default, every time the page opens: a replay for real is asked for */
  hold = $state(true);

  async load() {
    const [s, replay] = await Promise.all([
      api.get<{ recording: About | null; recordings: Recording[] }>('/api/recordings'),
      api.get<ReplayReport | null>('/api/replay'),
    ]);
    this.current = s.recording;
    this.list = s.recordings;
    this.replay = replay;
    this.loaded = true;
  }

  async start(nodes: string[]) {
    this.current = (await api.post<{ recording: About }>('/api/recordings', { nodes })).recording;
  }

  /** the recording kept, null when no message came */
  async stop(): Promise<string | null> {
    const { id } = await api.post<{ id: string | null }>('/api/recordings/stop');
    await this.load();
    return id;
  }

  messages(id: string): Promise<{ messages: Recorded[] }> {
    return api.get(`/api/recordings/${id}`);
  }

  async remove(id: string) {
    await api.del(`/api/recordings/${id}`);
    await this.load();
  }

  async play(id: string, opts: { index?: number; pace?: 'fast' | 'recorded' } = {}) {
    this.replay = await api.post<ReplayReport>(`/api/recordings/${id}/replay`, { ...opts, hold: this.hold });
  }

  /** a tab that tests the node with this message; `loose`: its checks that look at the type only */
  makeTest(id: string, index: number): Promise<{ title: string; tab: ClipboardData; loose: string[] }> {
    return api.post(`/api/recordings/${id}/test`, { index });
  }

  async stopReplay() {
    this.replay = await api.post<ReplayReport>('/api/replay/stop');
  }

  /** a live event: a message was recorded, or the recording ended */
  recordingChanged(current: About | null) {
    this.current = current;
    if (!current && this.loaded) this.load().catch(() => {});
  }

  /** a live event: the replay advances. Its steps are read once it is over. */
  async replayChanged(s: ReplayState) {
    if (!this.loaded) return;
    if (s.running) this.replay = { ...s, steps: [] };
    else this.replay = await api.get<ReplayReport>('/api/replay');
  }
}

export const recordings = new Recordings();
