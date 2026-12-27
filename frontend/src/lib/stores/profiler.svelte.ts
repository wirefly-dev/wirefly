// The profiling that runs in Wirefly, read every second while the editor shows it.
import { api } from '../api';
import type { Report } from '../editor/profile';

class Profiler {
  report = $state.raw<Report | null>(null);
  /** closed here: the numbers are hidden, a profiling started elsewhere is not shown */
  shown = $state(false);
  private timer: ReturnType<typeof setTimeout> | undefined;

  async toggle() {
    if (this.shown) return this.close();
    const now = await api.get<Report>('/api/profile');
    this.take(now.running ? now : await api.post<Report>('/api/profile/start'));
    this.shown = true;
  }
  async restart() {
    this.take(await api.post<Report>('/api/profile/start'));
  }
  async stop() {
    this.take(await api.post<Report>('/api/profile/stop'));
  }
  async close() {
    this.shown = false;
    await this.stop();
  }

  /** started or stopped, maybe by another window */
  changed() {
    if (this.shown) void this.read();
  }

  private async read() {
    try {
      this.take(await api.get<Report>('/api/profile'));
    } catch {
      this.next(); // disconnected: try again
    }
  }
  private take(r: Report) {
    this.report = r;
    this.next();
  }
  private next() {
    clearTimeout(this.timer);
    if (this.report?.running) this.timer = setTimeout(() => (this.shown ? void this.read() : undefined), 1000);
  }
}

export const profiler = new Profiler();
