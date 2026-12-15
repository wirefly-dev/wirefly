// Tests written as flows: the Asserts' verdicts, kept up to date by the live connection.
import { SvelteMap } from 'svelte/reactivity';
import { api } from '../api';
import { groupResults, summarize, type TestResult } from './testresults';

export type { TestResult } from './testresults';

const FRESH = 'bn-tests-fresh';

function readFresh(): boolean {
  try {
    return localStorage.getItem(FRESH) !== '0'; // on unless turned off
  } catch {
    return true;
  }
}

interface Report {
  running: boolean;
  inputs: number;
  results: TestResult[];
}

class Tests {
  /** node id → its last verdict */
  results = new SvelteMap<string, TestResult>();
  running = $state(false);
  /** the Injects marked Test input */
  inputs = $state(0);
  loaded = $state(false);
  /** start the nodes of the tabs under test again before a run, as a deploy leaves them (remembered) */
  #fresh = $state(readFresh());
  get fresh() {
    return this.#fresh;
  }
  set fresh(v: boolean) {
    this.#fresh = v;
    try {
      localStorage.setItem(FRESH, v ? '1' : '0');
    } catch {}
  }

  list = $derived([...this.results.values()]);
  summary = $derived(summarize(this.list));
  groups = $derived(groupResults(this.list));

  async load() {
    this.apply(await api.get<Report>('/api/tests'));
  }

  async run(tab?: string) {
    this.running = true;
    try {
      // the verdicts come one by one on the live connection; the answer has them all
      const report = await api.post<Report>('/api/tests/run', { ...(tab ? { tab } : {}), fresh: this.fresh });
      if (tab) for (const r of report.results) this.results.set(r.node, r);
      else this.apply(report);
    } finally {
      this.running = false;
    }
  }

  private apply(report: Report) {
    this.results.clear();
    for (const r of report.results) this.results.set(r.node, r);
    this.inputs = report.inputs;
    this.running = report.running;
    this.loaded = true;
  }

  /** a live event: one Assert changed */
  changed(r: TestResult) {
    this.results.set(r.node, r);
  }

  /** a deploy: Asserts may have come or gone */
  deployed() {
    if (this.loaded) this.load().catch(() => {});
  }
}

export const tests = new Tests();
