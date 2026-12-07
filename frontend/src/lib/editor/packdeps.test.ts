import { describe, expect, it } from 'vitest';
import { depsLabel } from './packdeps';

const pack = (deps: string, requirements: string[] = [], deps_error: string | null = null) =>
  ({ deps, requirements, deps_error }) as Parameters<typeof depsLabel>[0];

describe('depsLabel', () => {
  it('says nothing for a pack without dependencies', () => {
    expect(depsLabel(pack('none'))).toBeNull();
  });

  it('counts the installed dependencies', () => {
    expect(depsLabel(pack('installed', ['a']))).toEqual({ text: '1 dependency installed', tone: 'ok' });
    expect(depsLabel(pack('installed', ['a', 'b']))).toEqual({ text: '2 dependencies installed', tone: 'ok' });
  });

  it('shows the install in progress, the failure and the restart', () => {
    expect(depsLabel(pack('installing', ['a']))).toEqual({ text: 'Installing dependencies…', tone: 'busy' });
    expect(depsLabel(pack('failed', ['a'], 'no network'))).toEqual({ text: 'Dependencies failed: no network', tone: 'error' });
    expect(depsLabel(pack('restart', ['a']))).toEqual({ text: 'Restart Wirefly to finish the update', tone: 'warn' });
  });
});
