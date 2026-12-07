/**
 * The user-facing strings of the field rules, as the editor shows them.
 *
 * The `check.*`, `hint.joiner`, `regex.default` and `error.*` entries are the backend's `TEXTS`
 * in backend/src/wirefly/fields.py, word for word: a test compares them with that file. The
 * `hint.*` entries (other than `hint.joiner`) exist only here, for the help line under a field.
 */
export const fieldtexts = {
  'check.lowercase': 'lowercase letters only',
  'check.uppercase': 'capital letters only',
  'check.letters': 'letters only',
  'check.digits': 'digits only',
  'check.alphanumeric': 'letters and digits only',
  'check.slug': 'lowercase letters, digits and dashes (my-name-2)',
  'check.identifier': 'a name: letters, digits, _ — not starting with a digit',
  'check.ipv4': 'an IPv4 address (192.168.1.10)',
  'check.hostname': 'a host name or IPv4 address',
  'check.required': 'required',
  'hint.joiner': '; ',
  'regex.default': 'does not match the expected format',
  'error.ge': 'must be at least {ge}',
  'error.le': 'must be at most {le}',
  'error.gt': 'must be more than {gt}',
  'error.lt': 'must be less than {lt}',
  'error.whole': 'must be a whole number',
  'error.min_length': 'at least {min_length} characters',
  'error.max_length': 'at most {max_length} characters',

  'hint.rules': ' · ',
  'hint.characters': '{lo}–{hi} characters',
  'hint.range': '{lo}–{hi}',
  'hint.ge': 'at least {n}',
  'hint.gt': 'more than {n}',
  'hint.le': 'at most {n}',
  'hint.lt': 'less than {n}',
  'hint.whole': 'a whole number',

  'checkedAtStart': 'checked at start, once ${…} is filled in',
  'hidden.shown_when': '(shown when {conditions})',
  'hidden.condition': '{key} = {value}',
  'hidden.and': ' and ',
  'hidden.or': ' or ',
  'instance.in': 'in: {list}',
  'instance.separator': ', ',
  'instance.path': '{tab} ▸ {name}',
  'deploy.config_errors': 'Deployed — {n} node(s) with config errors',
  'deploy.errors': 'Deployed with {n} error(s)',
} as const;

export type FieldTextKey = keyof typeof fieldtexts;

/** `template` with each `{name}` replaced by its value in `vars`. */
export function fill(template: string, vars: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, name: string) => (name in vars ? String(vars[name]) : match));
}
