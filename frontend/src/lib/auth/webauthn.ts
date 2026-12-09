// Passkeys in the browser: the server's JSON options (base64url strings) to what navigator.credentials wants
// (ArrayBuffers), and the browser's answer back to JSON (what py_webauthn reads).

/* eslint-disable @typescript-eslint/no-explicit-any */
type Json = Record<string, any>;

export function toBuffer(b64u: string): ArrayBuffer {
  const b64 = b64u.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (b64u.length % 4)) % 4);
  const raw = atob(b64);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out.buffer;
}

export function toB64u(buf: ArrayBuffer | ArrayBufferView | null | undefined): string | null {
  if (!buf) return null;
  const bytes = buf instanceof ArrayBuffer ? new Uint8Array(buf) : new Uint8Array(buf.buffer, buf.byteOffset, buf.byteLength);
  let raw = '';
  for (const b of bytes) raw += String.fromCharCode(b);
  return btoa(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

const descriptors = (list: Json[] | undefined) => (list ?? []).map((d) => ({ ...d, id: toBuffer(d.id) }));

/** The options of navigator.credentials.create({publicKey}), from the server's JSON. */
export function creationOptions(o: Json): Json {
  return { ...o, challenge: toBuffer(o.challenge), user: { ...o.user, id: toBuffer(o.user.id) }, excludeCredentials: descriptors(o.excludeCredentials) };
}

/** The options of navigator.credentials.get({publicKey}), from the server's JSON. */
export function requestOptions(o: Json): Json {
  return { ...o, challenge: toBuffer(o.challenge), allowCredentials: descriptors(o.allowCredentials) };
}

/** A credential the browser returned, as JSON for the server. */
export function credentialJSON(c: any): Json {
  const r = c.response;
  const response: Json = { clientDataJSON: toB64u(r.clientDataJSON) };
  if (r.attestationObject) {
    response.attestationObject = toB64u(r.attestationObject);
    response.transports = typeof r.getTransports === 'function' ? r.getTransports() : [];
  } else {
    response.authenticatorData = toB64u(r.authenticatorData);
    response.signature = toB64u(r.signature);
    response.userHandle = toB64u(r.userHandle);
  }
  return {
    id: c.id,
    rawId: toB64u(c.rawId),
    type: c.type,
    response,
    authenticatorAttachment: c.authenticatorAttachment ?? null,
    clientExtensionResults: typeof c.getClientExtensionResults === 'function' ? c.getClientExtensionResults() : {},
  };
}

/** Browsers offer passkeys on HTTPS pages and on localhost only. */
export function passkeysPossible(): boolean {
  return typeof window !== 'undefined' && window.isSecureContext && 'PublicKeyCredential' in window;
}

/** Why a passkey attempt stopped, in words ("" when the user cancelled it). */
export function passkeyError(e: unknown): string {
  const name = e instanceof Error ? e.name : '';
  if (name === 'NotAllowedError' || name === 'AbortError') return '';
  if (name === 'InvalidStateError') return 'This device holds a passkey for this account already.';
  if (name === 'SecurityError') return "Passkeys don't work at this address: open Wirefly by its HTTPS name.";
  return e instanceof Error ? e.message : String(e);
}

export async function createPasskey(options: Json): Promise<Json> {
  const c = await navigator.credentials.create({ publicKey: creationOptions(options) as PublicKeyCredentialCreationOptions });
  if (!c) throw new Error('no passkey was made');
  return credentialJSON(c);
}

export async function getPasskey(options: Json): Promise<Json> {
  const c = await navigator.credentials.get({ publicKey: requestOptions(options) as PublicKeyCredentialRequestOptions });
  if (!c) throw new Error('no passkey was given');
  return credentialJSON(c);
}
