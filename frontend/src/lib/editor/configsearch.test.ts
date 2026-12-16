import { describe, expect, test } from 'vitest';
import { searchConfigs, snippetOf } from './configsearch';

const tabs = [
  {
    id: 'f1',
    label: 'Living room',
    nodes: [
      { id: 'm', type: 'mqtt-in', config: { name: 'Salon temp', topic: 'home/salon/temp', qos: 1 } },
      { id: 'fn', type: 'function', config: { code: 'x = 1\n\n# read home/salon/temp here\nreturn msg' } },
      { id: 'ch', type: 'change', config: { rules: [{ to: 'home/salon/temp' }], enabled: true } },
    ],
  },
  { id: 'sf', label: 'Sub', nodes: [{ id: 'o', type: 'mqtt-out', config: { topic: 'HOME/kitchen' } }] },
];

describe('search in the nodes settings', () => {
  test('a text is found in strings, code and nested values, every tab, case ignored', () => {
    const hits = searchConfigs(tabs, 'home/');
    expect(hits.map((h) => `${h.tab.id}/${h.node.id}.${h.field}`)).toEqual(['f1/m.topic', 'f1/fn.code', 'f1/ch.rules', 'sf/o.topic']);
  });

  test('names are left to "Go to node"; booleans and numbers only as JSON in objects', () => {
    expect(searchConfigs(tabs, 'salon temp')).toEqual([]);
    expect(searchConfigs(tabs, 'true')).toEqual([]);
  });

  test('one character finds nothing; the limit holds', () => {
    expect(searchConfigs(tabs, 'h')).toEqual([]);
    expect(searchConfigs(tabs, 'home', 2)).toHaveLength(2);
  });

  test('the snippet is the match with some context, on one line', () => {
    const [, code] = searchConfigs(tabs, 'salon');
    expect(code.snippet).toBe('x = 1 # read home/salon/temp here return msg');
    expect(snippetOf('a'.repeat(100), 50, 2)).toMatch(/^…a+…$/);
  });
});
