import { describe, expect, it } from 'vitest';
import { ago, changeMark, overSsh } from './git';

describe('git helpers', () => {
  it('marks each change', () => {
    expect(['added', 'modified', 'deleted', 'renamed'].map((c) => changeMark(c as never))).toEqual(['+', '~', '−', '→']);
  });
  it('says how long ago', () => {
    const now = 1_000_000;
    expect(ago(now, now)).toBe('just now');
    expect(ago(now + 10, now)).toBe('just now'); // a clock a bit ahead
    expect(ago(now - 59, now)).toBe('just now');
    expect(ago(now - 60, now)).toBe('1 min ago');
    expect(ago(now - 3 * 3600, now)).toBe('3 h ago');
    expect(ago(now - 86400, now)).toBe('1 day ago');
    expect(ago(now - 3 * 86400, now)).toBe('3 days ago');
    expect(ago(now - 30 * 86400, now)).toBe(new Date((now - 30 * 86400) * 1000).toLocaleDateString());
  });
});

describe('overSsh', () => {
  it('tells SSH remotes from HTTPS and folders', () => {
    expect(overSsh('git@github.com:me/flows.git')).toBe(true);
    expect(overSsh('ssh://git@host:2222/flows.git')).toBe(true);
    expect(overSsh('https://github.com/me/flows.git')).toBe(false);
    expect(overSsh('file:///srv/flows.git')).toBe(false);
    expect(overSsh('/srv/flows.git')).toBe(false);
    expect(overSsh('')).toBe(false);
  });
});
