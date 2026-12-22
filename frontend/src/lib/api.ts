// Thin REST client for the Wirefly runtime.

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Called when the API says the session is gone (401 "sign in first"): the sign-in screen comes back. */
export const signedOut = { handler: (_setup: boolean) => {} };

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const res = await fetch(path, {
    method,
    signal,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw failure(res.status, res.statusText, await res.text());
  return (await res.json()) as T;
}

function failure(status: number, statusText: string, body: string): ApiError {
  let detail = statusText;
  try {
    const j = JSON.parse(body);
    detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail ?? j);
    if (status === 401 && j.signed_in === false) signedOut.handler(!!j.setup);
  } catch {}
  return new ApiError(status, detail);
}

/** Sends a file as it is. XMLHttpRequest: fetch does not tell how much is sent. */
export function upload(path: string, file: File, onprogress: (sent: number) => void, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path);
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.setRequestHeader('X-Filename', encodeURIComponent(file.name));
    xhr.upload.onprogress = (e) => onprogress(e.total ? e.loaded / e.total : 1);
    xhr.onload = () =>
      xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(failure(xhr.status, xhr.statusText, xhr.responseText));
    xhr.onerror = () => reject(new ApiError(0, 'the connection was cut'));
    xhr.onabort = () => reject(new ApiError(0, 'cancelled'));
    signal.addEventListener('abort', () => xhr.abort());
    xhr.send(file);
  });
}

export const api = {
  get: <T>(path: string) => request<T>('GET', path),
  put: <T>(path: string, body: unknown) => request<T>('PUT', path, body),
  post: <T>(path: string, body?: unknown, signal?: AbortSignal) => request<T>('POST', path, body ?? {}, signal),
  del: <T>(path: string) => request<T>('DELETE', path),
};
