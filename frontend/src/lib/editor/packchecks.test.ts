import { describe, expect, it } from 'vitest';
import { blockedLabel, CHECK_WORDS, CHECKS_DOCS, checkHelp, detailLines, packHeading, updateChanges } from './packchecks';
import type { PackManifest } from './paletteactions';

const manifest = (version = '1.1.0', license = 'MIT', title = 'Voice') =>
  ({ pack: { name: 'voice', title, version, license } }) as unknown as PackManifest;

describe('packHeading', () => {
  it('shows the title, version and licence of the manifest', () => {
    expect(packHeading('voice', manifest())).toEqual({ title: 'Voice', version: '1.1.0', license: 'MIT' });
  });
  it('falls back to the folder name without a manifest', () => {
    expect(packHeading('old-pack', null)).toEqual({ title: 'old-pack', version: null, license: null });
  });
});

describe('updateChanges', () => {
  it('shows the version change and a licence change', () => {
    expect(updateChanges({ previous: { version: '1.0.0', license: 'MIT' }, manifest: manifest('1.1.0', 'GPL-3.0-or-later') })).toEqual([
      'Version 1.0.0 → 1.1.0',
      'Licence changes: MIT → GPL-3.0-or-later',
    ]);
  });
  it('says when the version is the same', () => {
    expect(updateChanges({ previous: { version: '1.1.0', license: 'MIT' }, manifest: manifest() })).toEqual(['Version 1.1.0 (unchanged)']);
  });
  it('a pack installed before manifests', () => {
    expect(updateChanges({ previous: null, manifest: manifest() })).toEqual(['Version 1.1.0 (installed before manifests)']);
  });
  it('nothing when the new manifest is refused', () => {
    expect(updateChanges({ previous: { version: '1', license: 'MIT' }, manifest: null })).toEqual([]);
  });
});

describe('details and states', () => {
  it('splits the detail into lines', () => {
    expect(detailLines('')).toEqual([]);
    expect(detailLines('a\nb')).toEqual(['a', 'b']);
  });
  it('names every state', () => {
    expect(Object.keys(CHECK_WORDS).sort()).toEqual(['error', 'ok', 'skipped', 'warning']);
  });
  it('says why a pack is not loaded', () => {
    expect(blockedLabel({ blocked: null })).toBeNull();
    expect(blockedLabel({ blocked: 'needs Wirefly >=0.8, this is 0.7.0' })).toBe('Not loaded: needs Wirefly >=0.8, this is 0.7.0');
  });
});

describe('checkHelp', () => {
  it('links a failed or warned check to its section of the rules', () => {
    expect(checkHelp({ id: 'nodes', state: 'error' })).toBe(`${CHECKS_DOCS}#nodes`);
    expect(checkHelp({ id: 'system', state: 'warning' })).toBe(`${CHECKS_DOCS}#system`);
  });

  it('says nothing for a check that passed or was skipped', () => {
    expect(checkHelp({ id: 'nodes', state: 'ok' })).toBeNull();
    expect(checkHelp({ id: 'name', state: 'skipped' })).toBeNull();
  });
});
