import type { PackTest, SystemNeed } from './paletteactions';

/** A pack's source in a few words: host/owner/repo for a web git URL, the URL itself otherwise. */
export function shortSource(url: string): string {
  const m = /^(?:https?:\/\/|git@)([^/:]+)[/:](.+?)(?:\.git)?\/?$/.exec(url.trim());
  return m ? `${m[1].replace(/^www\./, '')}/${m[2]}` : url;
}

/** The link to a pack's source, when its URL is a web one. */
export function sourceHref(url: string): string | null {
  return /^https?:\/\//.test(url) ? url.replace(/\.git$/, '') : null;
}

export type NeedState = 'found' | 'missing' | 'unknown';

/** Whether a system need was found on the server, and what was looked for. */
export function needState(n: Pick<SystemNeed, 'found' | 'binary' | 'library'>): { state: NeedState; text: string } {
  const what = [n.binary && `${n.binary} command`, n.library && `${n.library} library`].filter(Boolean).join(' and ');
  if (n.found === null) return { state: 'unknown', text: 'Not checked: the pack names nothing to look for' };
  return n.found ? { state: 'found', text: `Found here (${what})` } : { state: 'missing', text: `Not found here (${what})` };
}

/** The toast after a test tab was imported: its label, and the tabs imported with it. */
export function importedText(test: Pick<PackTest, 'label' | 'uses'>, tabs: string[]): string {
  const with_ = test.uses.filter((u) => tabs.includes(u.id)).map((u) => `“${u.label}”`);
  return with_.length ? `Imported “${test.label}” with ${with_.join(', ')}` : `Imported “${test.label}”`;
}

/** The line under the Test flows heading: how many tabs, and how many are in the project. */
export function testsSummary(tests: Pick<PackTest, 'state'>[]): string {
  const n = tests.length;
  const imported = tests.filter((t) => t.state === 'imported').length;
  const tabs = `${n} test tab${n === 1 ? '' : 's'}`;
  return imported ? `${tabs}, ${imported} in this project` : tabs;
}
