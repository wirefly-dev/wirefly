import { describe, expect, it } from 'vitest';
import { groupResults, summarize, summaryText, type TestResult } from './testresults';

const r = (node: string, tab: string, state: TestResult['state']): TestResult => ({
  node, name: node, state, text: '', received: 0, tab, tab_label: tab.toUpperCase(),
});

describe('test results', () => {
  const rows = [r('a', 'f1', 'pass'), r('b', 'f2', 'fail'), r('c', 'f1', 'waiting'), r('d', 'f2', 'pass')];
  it('counts each state', () => {
    expect(summarize(rows)).toEqual({ pass: 2, fail: 1, running: 0, waiting: 1 });
    expect(summarize([])).toEqual({ pass: 0, fail: 0, running: 0, waiting: 0 });
  });
  it('groups by tab, keeping the order', () => {
    expect(groupResults(rows).map((g) => [g.tab, g.label, g.results.map((x) => x.node)])).toEqual([
      ['f1', 'F1', ['a', 'c']],
      ['f2', 'F2', ['b', 'd']],
    ]);
  });
  it('says the outcome in one line', () => {
    expect(summaryText(summarize(rows))).toBe('2 passed · 1 failed · 1 not run');
    expect(summaryText(summarize([]))).toBe('No Assert node');
    expect(summaryText(summarize([r('x', 't', 'running')]))).toBe('1 running');
  });
});
