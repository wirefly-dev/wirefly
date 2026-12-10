import { describe, expect, it } from 'vitest';
import { BUILTIN, categoriesFor, categoryLabel } from './categories';

const ids = (types: { category: string }[]) => categoriesFor(types).map((c) => c.id);
const builtin = BUILTIN.map((c) => c.id);

describe('categoriesFor', () => {
  it('lists the built-in categories, in order, even without nodes', () => {
    expect(ids([])).toEqual(builtin);
    expect(ids([{ category: 'common' }, { category: 'voice' }])).toEqual(builtin);
  });

  it("adds a pack's category before Servers and Subflows", () => {
    const got = ids([{ category: 'docker' }, { category: 'common' }]);
    expect(got.slice(-3)).toEqual(['docker', 'servers', 'subflows']);
    expect(got.filter((c) => c !== 'docker')).toEqual(builtin);
  });

  it("lists packs' categories once each, alphabetically", () => {
    const got = ids([{ category: 'zigbee' }, { category: 'docker' }, { category: 'zigbee' }, { category: 'docker' }]);
    expect(got.slice(-4)).toEqual(['docker', 'zigbee', 'servers', 'subflows']);
  });

  it('names a pack category after its id', () => {
    expect(categoriesFor([{ category: 'docker' }]).find((c) => c.id === 'docker')?.label).toBe('Docker');
    expect(categoryLabel('home-lab')).toBe('Home lab');
  });

  it('ignores an empty category', () => {
    expect(ids([{ category: '' }])).toEqual(builtin);
  });
});
