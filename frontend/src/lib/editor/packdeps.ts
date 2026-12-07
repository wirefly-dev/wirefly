import type { Pack } from './paletteactions';

export type DepsTone = 'ok' | 'busy' | 'error' | 'warn';

/** What the Packs tab says about a pack's Python dependencies (null: it has none). */
export function depsLabel(p: Pick<Pack, 'deps' | 'deps_error' | 'requirements'>): { text: string; tone: DepsTone } | null {
  switch (p.deps) {
    case 'installed': {
      const n = p.requirements.length;
      return { text: `${n} ${n === 1 ? 'dependency' : 'dependencies'} installed`, tone: 'ok' };
    }
    case 'installing':
      return { text: 'Installing dependencies…', tone: 'busy' };
    case 'failed':
      return { text: `Dependencies failed: ${p.deps_error ?? 'unknown error'}`, tone: 'error' };
    case 'restart':
      return { text: 'Restart Wirefly to finish the update', tone: 'warn' };
    default:
      return null;
  }
}
