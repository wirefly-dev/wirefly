import { expect, test } from 'vitest';
import { healthRows, since, type NodeHealth } from './health';

const n = (name: string, more: Partial<NodeHealth> = {}): NodeHealth => ({ name, type: 'function', running: true, received: null, sent: null, error: null, status: null, ...more });
const error = (last: number) => ({ count: 1, first: 1, last, text: 'x' });

test('what is wrong, and the quietest nodes first', () => {
  const h = {
    now: 100,
    since: 0,
    nodes: {
      a: n('Never'),
      b: n('Old', { received: 10, sent: 11 }),
      c: n('Fresh', { sent: 90, error: error(50) }),
      d: n('Broken', { running: false, error: error(60), type: 'mqtt-in' }),
      e: n('Silent', { received: 20, status: { color: 'red', text: 'silent: x' } }),
      f: n('Note', { type: 'comment' }),
    },
  };
  const { wrong, all } = healthRows(h);
  expect(wrong.map((r) => r.name)).toEqual(['Broken', 'Fresh', 'Silent']);
  expect(all.map((r) => [r.name, r.last])).toEqual([['Old', 11], ['Silent', 20], ['Fresh', 90], ['Never', null]]);
  expect(healthRows(h, ' MQTT').wrong.map((r) => r.id)).toEqual(['d']);
});

test('durations are short', () => {
  expect([-3, 0.4, 12.9, 60, 7300, 200000].map(since)).toEqual(['now', 'now', '12 s', '1 min', '2 h', '2 d']);
});
