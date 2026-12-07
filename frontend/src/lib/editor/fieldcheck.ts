/**
 * The field rules of a node config, checked in the browser from the JSON schema alone.
 *
 * The schema is what the backend emits for `Field(check=, regex=, hint=)` (wirefly/fields.py).
 * The rules and their order mirror the backend's: a string's length first, then its patterns in
 * schema order (the shortcuts, then the regex); a number's bounds as le, lt, ge, gt. The shared
 * vectors (backend/tests/fixtures/field_checks.json) and the parity cases in fieldcheck.test.ts
 * keep the two in step.
 */
import type { JsonSchemaProp } from '../catalog.svelte';
import { fieldtexts, fill } from './fieldtexts';

export type FieldCheck = { ok: true; placeholder?: boolean } | { ok: false; message: string };

const texts: Record<string, string> = fieldtexts;

/** The help line under a field: its hint, then the rules that are not patterns. */
export function fieldHint(p: JsonSchemaProp): string {
  const parts = [baseHint(p), lengthHint(p), rangeHint(p), wholeHint(p)];
  return parts.filter((part): part is string => part !== undefined).join(texts['hint.rules']);
}

/** Why `value` breaks the rules of `p`, or that it passes. A `${` placeholder is not checked. */
export function checkField(p: JsonSchemaProp, value: unknown): FieldCheck {
  if (typeof value === 'string' && value.includes('${')) return { ok: true, placeholder: true };
  const message =
    typeof value === 'string'
      ? textFailure(p, value)
      : typeof value === 'number'
        ? numberFailure(p, value)
        : undefined;
  return message === undefined ? { ok: true } : { ok: false, message };
}

function shortcutText(names: string[]): string | undefined {
  const phrases = names.map((name) => texts[`check.${name}`]).filter((phrase) => phrase !== undefined);
  return phrases.length > 0 ? phrases.join(texts['hint.joiner']) : undefined;
}

function baseHint(p: JsonSchemaProp): string | undefined {
  return p['x-hint'] ?? shortcutText(p['x-check'] ?? []) ?? p.description;
}

function lengthHint(p: JsonSchemaProp): string | undefined {
  const { minLength: lo, maxLength: hi } = p;
  if (lo !== undefined && hi !== undefined) return fill(texts['hint.characters'], { lo, hi });
  if (lo !== undefined) return fill(texts['error.min_length'], { min_length: lo });
  if (hi !== undefined) return fill(texts['error.max_length'], { max_length: hi });
  return undefined;
}

function rangeHint(p: JsonSchemaProp): string | undefined {
  if (p.minimum !== undefined && p.maximum !== undefined) {
    return fill(texts['hint.range'], { lo: p.minimum, hi: p.maximum });
  }
  const phrases: string[] = [];
  if (p.minimum !== undefined) phrases.push(fill(texts['hint.ge'], { n: p.minimum }));
  if (p.exclusiveMinimum !== undefined) phrases.push(fill(texts['hint.gt'], { n: p.exclusiveMinimum }));
  if (p.maximum !== undefined) phrases.push(fill(texts['hint.le'], { n: p.maximum }));
  if (p.exclusiveMaximum !== undefined) phrases.push(fill(texts['hint.lt'], { n: p.exclusiveMaximum }));
  return phrases.length > 0 ? phrases.join(' and ') : undefined;
}

/** An integer is "a whole number" unless a closed range already says so. */
function wholeHint(p: JsonSchemaProp): string | undefined {
  const bounded = (p.minimum ?? p.exclusiveMinimum) !== undefined && (p.maximum ?? p.exclusiveMaximum) !== undefined;
  return p.type === 'integer' && !bounded ? texts['hint.whole'] : undefined;
}

/** The first failing rule's message, as the backend gives it: length, then patterns in order. */
function textFailure(p: JsonSchemaProp, value: string): string | undefined {
  const length = Array.from(value).length; // code points, as Python's len()
  if (p.minLength !== undefined && length < p.minLength) {
    return fill(texts['error.min_length'], { min_length: p.minLength });
  }
  if (p.maxLength !== undefined && length > p.maxLength) {
    return fill(texts['error.max_length'], { max_length: p.maxLength });
  }
  const patterns = p.allOf ? p.allOf.map((rule) => rule.pattern) : [p.pattern];
  const checks = p['x-check'] ?? [];
  for (const [i, pattern] of patterns.entries()) {
    if (pattern === undefined || matches(pattern, value)) continue;
    if (i < checks.length) return texts[`check.${checks[i]}`] ?? texts['regex.default'];
    return regexMessage(p);
  }
  return undefined;
}

/** A failing regex= gives the author's hint=; with no hint= the schema's x-hint is the shortcut phrases. */
function regexMessage(p: JsonSchemaProp): string {
  const checks = p['x-check'] ?? [];
  const hint = p['x-hint'];
  const isAuthorHint = hint !== undefined && (checks.length === 0 || hint !== shortcutText(checks));
  return isAuthorHint ? hint : texts['regex.default'];
}

function numberFailure(p: JsonSchemaProp, n: number): string | undefined {
  if (p.type === 'integer' && !Number.isInteger(n)) return texts['error.whole'];
  if (p.maximum !== undefined && n > p.maximum) return fill(texts['error.le'], { le: bound(p, p.maximum) });
  if (p.exclusiveMaximum !== undefined && n >= p.exclusiveMaximum) {
    return fill(texts['error.lt'], { lt: bound(p, p.exclusiveMaximum) });
  }
  if (p.minimum !== undefined && n < p.minimum) return fill(texts['error.ge'], { ge: bound(p, p.minimum) });
  if (p.exclusiveMinimum !== undefined && n <= p.exclusiveMinimum) {
    return fill(texts['error.gt'], { gt: bound(p, p.exclusiveMinimum) });
  }
  return undefined;
}

/** A bound as the backend prints it: a number field's bound is a Python float, so a whole one has ".0". */
function bound(p: JsonSchemaProp, n: number): string {
  return p.type === 'number' && Number.isInteger(n) ? `${n}.0` : String(n);
}

/** `pattern` fully matches `value` (dot-all, no `u` flag, as the backend's ASCII re.fullmatch). A pattern that does not compile is no check. */
function matches(pattern: string, value: string): boolean {
  try {
    return new RegExp(pattern, 's').test(value);
  } catch {
    return true;
  }
}
