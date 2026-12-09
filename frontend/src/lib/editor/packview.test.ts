import { describe, expect, it } from 'vitest';
import { importedText, needState, shortSource, sourceHref, testsSummary } from './packview';

describe('shortSource', () => {
  it('keeps host, owner and repo of a web URL', () => {
    expect(shortSource('https://github.com/X99/wirefly-voice')).toBe('github.com/X99/wirefly-voice');
    expect(shortSource('https://github.com/X99/wirefly-voice.git')).toBe('github.com/X99/wirefly-voice');
    expect(shortSource('https://www.gitlab.com/a/b/c/')).toBe('gitlab.com/a/b/c');
  });
  it('reads an ssh URL', () => {
    expect(shortSource('git@github.com:X99/pack.git')).toBe('github.com/X99/pack');
  });
  it('leaves a local path as it is', () => {
    expect(shortSource('/home/me/pack')).toBe('/home/me/pack');
  });
});

describe('sourceHref', () => {
  it('links web URLs only', () => {
    expect(sourceHref('https://github.com/a/b.git')).toBe('https://github.com/a/b');
    expect(sourceHref('git@github.com:a/b.git')).toBeNull();
    expect(sourceHref('/srv/pack')).toBeNull();
  });
});

describe('needState', () => {
  it('names what was looked for', () => {
    expect(needState({ found: true, binary: 'ffmpeg', library: null })).toEqual({ state: 'found', text: 'Found here (ffmpeg command)' });
    expect(needState({ found: false, binary: null, library: 'portaudio' })).toEqual({
      state: 'missing',
      text: 'Not found here (portaudio library)',
    });
    expect(needState({ found: false, binary: 'a', library: 'b' }).text).toBe('Not found here (a command and b library)');
  });
  it('is unknown when nothing is looked for', () => {
    expect(needState({ found: null, binary: null, library: null }).state).toBe('unknown');
  });
});

describe('importedText', () => {
  const test = { label: 'Speak', uses: [{ id: 'h', label: 'Helpers' }, { id: 'x', label: 'Other' }] };
  it('names the used tabs imported with it', () => {
    expect(importedText(test, ['speak', 'h'])).toBe('Imported “Speak” with “Helpers”');
  });
  it('says the tab alone when nothing else came', () => {
    expect(importedText(test, ['speak'])).toBe('Imported “Speak”');
  });
});

describe('testsSummary', () => {
  it('counts the tabs and those in the project', () => {
    expect(testsSummary([{ state: 'new' }])).toBe('1 test tab');
    expect(testsSummary([{ state: 'new' }, { state: 'imported' }, { state: 'taken' }])).toBe('3 test tabs, 1 in this project');
  });
});
