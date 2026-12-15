// Pure helpers for the Tests tab (unit tested).

export type TestState = 'pass' | 'fail' | 'running' | 'waiting';

export interface TestResult {
  node: string;
  name: string;
  state: TestState;
  text: string;
  received: number;
  tab: string;
  tab_label: string;
}

export function summarize(results: TestResult[]): Record<TestState, number> {
  const out: Record<TestState, number> = { pass: 0, fail: 0, running: 0, waiting: 0 };
  for (const r of results) out[r.state]++;
  return out;
}

/** The results by flow tab, in the order they came (the server sorts them by tab, then top to bottom). */
export function groupResults(results: TestResult[]): { tab: string; label: string; results: TestResult[] }[] {
  const groups = new Map<string, { tab: string; label: string; results: TestResult[] }>();
  for (const r of results) {
    let g = groups.get(r.tab);
    if (!g) groups.set(r.tab, (g = { tab: r.tab, label: r.tab_label, results: [] }));
    g.results.push(r);
  }
  return [...groups.values()];
}

/** One line for a run's outcome: "3 passed · 1 failed". */
export function summaryText(s: Record<TestState, number>): string {
  const parts = [];
  if (s.pass) parts.push(`${s.pass} passed`);
  if (s.fail) parts.push(`${s.fail} failed`);
  if (s.running) parts.push(`${s.running} running`);
  if (s.waiting) parts.push(`${s.waiting} not run`);
  return parts.join(' · ') || 'No Assert node';
}
