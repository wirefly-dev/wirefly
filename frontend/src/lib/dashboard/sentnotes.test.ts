import { describe, expect, it } from 'vitest';
import { ago, answerText, unread, type SentNote } from './sentnotes';

const note = (time: number): SentNote => ({ id: String(time), time, title: 't', body: '', devices: [], actions: [], answers: [] });

describe('sent notifications', () => {
  it('counts those after the last look', () => {
    expect(unread([note(30), note(20), note(10)], 15)).toBe(2);
    expect(unread([], 0)).toBe(0);
  });

  it('says who tapped which button', () => {
    expect(answerText({ action: 'Open', by: 'bob', device: 'Pixel', time: 0 })).toBe('Open — bob on Pixel');
    expect(answerText({ action: 'Open', by: null, device: 'Pixel', time: 0 })).toBe('Open — Pixel');
    expect(answerText({ action: 'Open', by: 'bob', device: '', time: 0 })).toBe('Open — bob');
    expect(answerText({ action: 'Open', by: null, device: '', time: 0 })).toBe('Open');
  });

  it('says how long ago', () => {
    expect(ago(1000, 1030)).toBe('now');
    expect(ago(1000, 1000 + 5 * 60)).toBe('5 min');
    expect(ago(1000, 1000 + 3 * 3600)).toBe('3 h');
  });
});
