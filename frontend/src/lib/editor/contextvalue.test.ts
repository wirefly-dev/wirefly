import { describe, expect, it } from 'vitest';
import { contextPath, formatValue, parseValue, preview } from './contextvalue';

describe('parseValue', () => {
  it('reads JSON as JSON', () => {
    expect(parseValue('42')).toEqual({ ok: true, value: 42, asText: false });
    expect(parseValue(' true ')).toEqual({ ok: true, value: true, asText: false });
    expect(parseValue('null')).toEqual({ ok: true, value: null, asText: false });
    expect(parseValue('"a"')).toEqual({ ok: true, value: 'a', asText: false });
    expect(parseValue('{"a": [1, {"b": 2}]}')).toEqual({ ok: true, value: { a: [1, { b: 2 }] }, asText: false });
  });
  it('keeps other text as text, untrimmed', () => {
    expect(parseValue('hello world')).toEqual({ ok: true, value: 'hello world', asText: true });
    expect(parseValue(' on ')).toEqual({ ok: true, value: ' on ', asText: true });
    expect(parseValue('{broken')).toEqual({ ok: true, value: '{broken', asText: true });
  });
  it('refuses blank text and numbers JSON cannot hold', () => {
    expect(parseValue('')).toMatchObject({ ok: false });
    expect(parseValue('  \n')).toMatchObject({ ok: false });
    expect(parseValue('1e999')).toMatchObject({ ok: false });
    expect(parseValue('[1, {"a": -1e400}]')).toMatchObject({ ok: false });
  });
});

describe('formatValue', () => {
  it('indents objects and lists, quotes text', () => {
    expect(formatValue({ a: 1 })).toBe('{\n  "a": 1\n}');
    expect(formatValue([1])).toBe('[\n  1\n]');
    expect(formatValue('x')).toBe('"x"');
    expect(formatValue(3)).toBe('3');
    expect(formatValue(null)).toBe('null');
  });
  it('round-trips through parseValue', () => {
    for (const v of [{ a: [1, 'b', null] }, 'text', 0, false, []]) {
      expect(parseValue(formatValue(v))).toEqual({ ok: true, value: v, asText: false });
    }
  });
});

describe('contextPath', () => {
  it('names the scope, the id and the key', () => {
    expect(contextPath('global', 'ignored')).toBe('/api/context/global');
    expect(contextPath('global', '', 'a b')).toBe('/api/context/global?key=a+b');
    expect(contextPath('flow', 'f1')).toBe('/api/context/flow?id=f1');
    expect(contextPath('node', 'n/1', 'k&=?')).toBe('/api/context/node?id=n%2F1&key=k%26%3D%3F');
  });
});

describe('preview', () => {
  it('is one short line', () => {
    expect(preview('a')).toBe('"a"');
    expect(preview({ a: 1 })).toBe('{"a":1}');
    expect(preview('x'.repeat(100), 10)).toBe('"xxxxxxxx…');
  });
});
