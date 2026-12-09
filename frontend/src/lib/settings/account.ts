// Helpers of Settings › Account and › Users.

export const TOKEN_EXPIRIES = [
  { id: '30d', label: '30 days' },
  { id: '90d', label: '90 days' },
  { id: '1y', label: '1 year' },
  { id: 'never', label: 'Never expires' },
];

/** A TOTP key in groups of four, easier to type: "ABCD EFGH IJKL…". */
export function groupSecret(secret: string): string {
  return secret.replace(/(.{4})/g, '$1 ').trim();
}

/** A first password for a new account: 16 characters, easy to read out (no 0/O, 1/l/I). */
export function firstPassword(random: (n: number) => Uint32Array = (n) => crypto.getRandomValues(new Uint32Array(n))): string {
  const alphabet = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  const r = random(16);
  let out = '';
  for (let i = 0; i < 16; i++) out += alphabet[r[i] % alphabet.length];
  return `${out.slice(0, 4)}-${out.slice(4, 8)}-${out.slice(8, 12)}-${out.slice(12)}`;
}

/** What protects an account, in words. */
export function protection(twoFactor: string[]): string {
  const parts: string[] = [];
  if (twoFactor.includes('totp')) parts.push('authenticator app');
  if (twoFactor.includes('passkey')) parts.push('passkey');
  return parts.length ? `Password + ${parts.join(' or ')}` : 'Password only';
}
