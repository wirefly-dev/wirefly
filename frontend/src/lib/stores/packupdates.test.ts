import { describe, expect, it } from 'vitest';
import { checkedText, freshUpdates, updatesText, type UpdatesSnapshot } from './packupdates';

const snap = (packs: UpdatesSnapshot['packs']): UpdatesSnapshot => ({ checked: 1, checking: false, every: 86400, packs });
const up = (latest: string | null, available = true) => ({ installed: 'old', latest, error: null, available });

describe('freshUpdates', () => {
  it('announces an update once per commit', () => {
    const first = freshUpdates(snap({ voice: up('c1') }), {});
    expect(first).toEqual({ fresh: ['voice'], announced: { voice: 'c1' } });
    expect(freshUpdates(snap({ voice: up('c1') }), first.announced).fresh).toEqual([]);
    expect(freshUpdates(snap({ voice: up('c2') }), first.announced).fresh).toEqual(['voice']);
  });
  it('forgets packs without an update', () => {
    expect(freshUpdates(snap({ voice: up('c1', false), apple: up(null) }), { voice: 'c1' })).toEqual({ fresh: [], announced: {} });
  });
});

describe('updatesText', () => {
  it('names the packs', () => {
    expect(updatesText(['voice'])).toBe('Update available for pack “voice”');
    expect(updatesText(['voice', 'apple-home'])).toBe('Updates available for 2 packs: voice, apple-home');
  });
});

describe('checkedText', () => {
  it('says how long ago', () => {
    expect(checkedText(null)).toBe('never');
    expect(checkedText(1000, 1030)).toBe('just now');
    expect(checkedText(1000, 1000 + 300)).toBe('5 min ago');
    expect(checkedText(1000, 1000 + 3 * 3600)).toBe('3 h ago');
    expect(checkedText(1000, 1000 + 86400)).toBe('1 day ago');
    expect(checkedText(1000, 1000 + 2 * 86400 + 5)).toBe('2 days ago');
  });
});
