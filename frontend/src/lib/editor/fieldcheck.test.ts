import { describe, expect, it } from 'vitest';
import type { JsonSchemaProp } from '../catalog.svelte';
import backendFields from '../../../../backend/src/wirefly/fields.py?raw';
import vectorJson from '../../../../backend/tests/fixtures/field_checks.json';
import { checkField, fieldHint } from './fieldcheck';
import { fieldtexts } from './fieldtexts';

interface Vector {
  kwargs: Record<string, unknown>;
  schema: JsonSchemaProp;
  value: unknown;
  ok: boolean;
  placeholder?: boolean;
}

// The same 54 cases the backend's test_fields.py runs (backend/tests/fixtures/field_checks.json).
const vectors = vectorJson as Vector[];

describe('shared vectors', () => {
  it.each(vectors)('$kwargs with $value', (c) => {
    const result = checkField(c.schema, c.value);
    expect(result.ok).toBe(c.ok);
    if (c.placeholder) expect(result).toEqual({ ok: true, placeholder: true });
  });
});

describe('messages', () => {
  it('a number under its minimum, and a non-whole number', () => {
    const prop: JsonSchemaProp = { type: 'integer', minimum: 1 };
    expect(checkField(prop, 0)).toEqual({ ok: false, message: 'must be at least 1' });
    expect(checkField(prop, 2.5)).toEqual({ ok: false, message: 'must be a whole number' });
  });

  // Each expected message is what the backend's validate_config returns for the same value.
  const parity: [string, JsonSchemaProp, unknown, string][] = [
    [
      'the empty string fails required, not the lowercase rule that passes it',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[\\d\\D]+)$' }], 'x-check': ['lowercase', 'required'], 'x-hint': 'lowercase letters only; required' },
      '',
      'required',
    ],
    [
      'the first failing shortcut gives its own phrase',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[\\d\\D]+)$' }], 'x-check': ['lowercase', 'required'], 'x-hint': 'lowercase letters only; required' },
      'A',
      'lowercase letters only',
    ],
    [
      'a later shortcut gives its own phrase',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[0-9]+)?$' }], 'x-check': ['lowercase', 'digits'], 'x-hint': 'lowercase letters only; digits only' },
      'a',
      'digits only',
    ],
    [
      'a failing regex without hint= gives the default text',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[A-Z]{2})?$' }], 'x-check': ['lowercase'], 'x-hint': 'lowercase letters only', 'x-regex': '[A-Z]{2}' },
      'ab',
      'does not match the expected format',
    ],
    [
      'a failing shortcut before the regex wins',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[A-Z]{2})?$' }], 'x-check': ['lowercase'], 'x-hint': 'lowercase letters only', 'x-regex': '[A-Z]{2}' },
      'AB',
      'lowercase letters only',
    ],
    [
      'a failing regex with hint= gives the hint',
      { type: 'string', pattern: '^(?:[A-Z]{2})?$', 'x-hint': 'Two caps', 'x-regex': '[A-Z]{2}' },
      'ab',
      'Two caps',
    ],
    [
      'with a check and hint=, the regex gives the hint',
      { type: 'string', allOf: [{ pattern: '^(?:[\\d\\D]+)$' }, { pattern: '^(?:[A-Z]{2})?$' }], 'x-check': ['required'], 'x-hint': 'Two caps', 'x-regex': '[A-Z]{2}' },
      'ab',
      'Two caps',
    ],
    [
      'a too-short value gives the length text before the patterns',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:a.*)?$' }], maxLength: 20, minLength: 3, 'x-check': ['lowercase'], 'x-hint': 'lowercase letters only', 'x-regex': 'a.*' },
      'B',
      'at least 3 characters',
    ],
    [
      'the empty string is too short for min_length',
      { type: 'string', allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:a.*)?$' }], minLength: 3, 'x-check': ['lowercase'], 'x-hint': 'lowercase letters only', 'x-regex': 'a.*' },
      '',
      'at least 3 characters',
    ],
    [
      'a shortcut with a length bound',
      { type: 'string', pattern: '^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$', minLength: 3, maxLength: 20, 'x-check': ['slug'], 'x-hint': 'lowercase letters, digits and dashes (my-name-2)' },
      'ABCD',
      'lowercase letters, digits and dashes (my-name-2)',
    ],
    [
      'an integer above its maximum',
      { type: 'integer', minimum: 1, maximum: 65535 },
      70000,
      'must be at most 65535',
    ],
    [
      'an integer at its exclusive maximum',
      { type: 'integer', exclusiveMinimum: 0, exclusiveMaximum: 10 },
      10,
      'must be less than 10',
    ],
    [
      'a number at its exclusive minimum is shown with a decimal point',
      { type: 'number', exclusiveMinimum: 0, exclusiveMaximum: 10 },
      0,
      'must be more than 0.0',
    ],
    [
      'a number bound that is whole is shown as a float',
      { type: 'number', minimum: 1, maximum: -5 },
      0,
      'must be at most -5.0',
    ],
    [
      'an upper bound is checked before a lower bound',
      { type: 'number', minimum: 0, maximum: 1 },
      1.5,
      'must be at most 1.0',
    ],
    [
      'a fractional lower bound',
      { type: 'number', minimum: 0.5, maximum: 10 },
      0.2,
      'must be at least 0.5',
    ],
  ];

  it.each(parity)('backend parity: %s', (_name, prop, value, message) => {
    expect(checkField(prop, value)).toEqual({ ok: false, message });
  });

  it('a pattern that does not compile is no check', () => {
    expect(checkField({ type: 'string', pattern: '(' }, 'anything')).toEqual({ ok: true });
  });
});

describe('hint text', () => {
  it('shortcut phrases and length, without repeating the phrases when x-hint is there', () => {
    expect(
      fieldHint({ type: 'string', 'x-check': ['lowercase'], minLength: 3, maxLength: 20, pattern: '^(?:[a-z]+)?$' }),
    ).toBe('lowercase letters only · 3–20 characters');
    expect(
      fieldHint({
        type: 'string',
        allOf: [{ pattern: '^(?:[a-z]+)?$' }, { pattern: '^(?:[\\d\\D]+)$' }],
        'x-check': ['lowercase', 'required'],
        'x-hint': 'lowercase letters only; required',
      }),
    ).toBe('lowercase letters only; required');
  });

  it('a closed integer range, and a whole number alone', () => {
    expect(fieldHint({ type: 'integer', minimum: 1, maximum: 65535 })).toBe('1–65535');
    expect(fieldHint({ type: 'integer' })).toBe('a whole number');
    expect(fieldHint({ type: 'integer', minimum: 1 })).toBe('at least 1 · a whole number');
  });

  it('mixed bounds, and length alone', () => {
    expect(fieldHint({ type: 'number', exclusiveMinimum: 0, maximum: 10 })).toBe('more than 0 and at most 10');
    expect(fieldHint({ type: 'string', minLength: 3 })).toBe('at least 3 characters');
  });

  it('the description when there is no x-hint, and nothing for a bare prop', () => {
    expect(fieldHint({ type: 'string', description: 'Host name' })).toBe('Host name');
    expect(fieldHint({})).toBe('');
  });
});

describe('texts', () => {
  // Read the backend's TEXTS: every entry the editor copies must be the same English.
  const block = backendFields.slice(backendFields.indexOf('TEXTS: dict[str, str] = {'));
  const backendTexts = new Map<string, string>();
  for (const m of block.slice(0, block.indexOf('\n}')).matchAll(/^\s+"([\w.]+)":\s*"([^"]*)",?\s*$/gm)) {
    backendTexts.set(m[1], m[2]);
  }

  it('match the backend TEXTS word for word', () => {
    const shared = Object.entries(fieldtexts).filter(([key]) => backendTexts.has(key));
    expect(shared.length).toBeGreaterThanOrEqual(19);
    for (const [key, text] of shared) expect(text, key).toBe(backendTexts.get(key));
  });
});
