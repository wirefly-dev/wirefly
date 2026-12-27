import { expect, test } from 'vitest';
import { ms, pct, rate, share, statOf, type NodeStat } from './profile';

const stat = (more: Partial<NodeStat>): NodeStat => ({ name: 'n', count: 1, sent: 0, errors: 0, total: 0, busy: 0, longest: 0, block: 0, queue: 0, waiting: 0, ...more });

test('a node, its copies in the instances, and an instance', () => {
  const nodes = { a: stat({ busy: 1 }), 'i~a2': stat({ busy: 2, block: 5 }), 'j~a2': stat({ busy: 3, block: 4 }), 'o~i~x': stat({ busy: 7 }) };
  expect(statOf(nodes, 'a', false)).toMatchObject({ busy: 1, count: 1 });
  expect(statOf(nodes, 'a2', false)).toMatchObject({ busy: 5, block: 5, count: 2 }); // the subflow's canvas
  expect(statOf(nodes, 'j', true)).toMatchObject({ busy: 3 });
  expect(statOf(nodes, 'o', true)).toMatchObject({ busy: 7 });
  expect(statOf(nodes, 'i', false)).toBeNull();
  expect(statOf(nodes, '2', false)).toBeNull();
});

test('times and rates are short', () => {
  expect([0.004, 0.04, 3.24, 42.4, 999.4, 999.6, 2540, 61000].map(ms)).toEqual(['0.00 ms', '0.04 ms', '3.2 ms', '42 ms', '999 ms', '1.0 s', '2.5 s', '61 s']);
  expect([rate(0, 10), rate(5, 0), rate(100, 10), rate(15, 10), rate(1, 60), rate(1, 1800)]).toEqual(['0/min', '0/min', '10/s', '1.5/s', '1/min', '2/h']);
  expect([share(500, 10), share(1, 60), share(5, 0), share(9e9, 1)].map(pct)).toEqual(['5.0%', '<0.1%', '0.0%', '100%']);
});
