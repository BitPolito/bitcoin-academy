import { getSession, signOut } from 'next-auth/react';
import { loginFromHere } from '@/lib/auth/callback';

// In Docker, API_BASE_URL points to the container-internal URL for SSR;
// browsers fall back to the NEXT_PUBLIC_ value baked in at build time.
export const API_BASE_URL =
  process.env.API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (process.env.NEXT_PUBLIC_API_URL
    ? `${process.env.NEXT_PUBLIC_API_URL}/api`
    : 'http://localhost:8000/api');

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public details?: Record<string, unknown>
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

interface FetchOptions extends Omit<RequestInit, 'body'> {
  body?: unknown;
  accessToken?: string;
}

/**
 * Extracts a user-facing message from any backend error body: FastAPI's
 * `{ detail: string }`, its validation list `{ detail: [{ msg }] }`, and the
 * app's `{ error: { message } }` envelope.
 */
export function errorMessageFromBody(body: unknown): string | null {
  const b = (body ?? {}) as {
    detail?: unknown;
    message?: unknown;
    error?: { message?: unknown };
  };
  if (typeof b.detail === 'string' && b.detail) return b.detail;
  if (Array.isArray(b.detail)) {
    const msgs = b.detail
      .map((d) => (d && typeof d === 'object' ? (d as { msg?: unknown }).msg : undefined))
      .filter((m): m is string => typeof m === 'string' && m.length > 0);
    if (msgs.length > 0) return msgs.map((m) => m.replace(/^Value error, /, '')).join('; ');
  }
  if (typeof b.error?.message === 'string' && b.error.message) return b.error.message;
  if (typeof b.message === 'string' && b.message) return b.message;
  return null;
}

/**
 * For an answer without a message: 502, 503 and 504 come from the proxy when the API is down,
 * 0 means no answer at all.
 */
export function messageForStatus(status: number): string {
  return [0, 502, 503, 504].includes(status)
    ? 'The service cannot be reached. Please try again in a few minutes.'
    : 'Something went wrong. Please try again.';
}

export async function handleResponse<T>(response: Response): Promise<T> {
  if (response.status === 429) {
    throw new ApiError(429, 'Too many requests. Please try again in a few seconds.');
  }
  if (!response.ok) {
    const errorBody = await response.json().catch(() => ({}));
    throw new ApiError(
      response.status,
      errorMessageFromBody(errorBody) ?? messageForStatus(response.status),
      errorBody
    );
  }
  return response.json();
}

/** Access token held by the page -> the one that replaced it. */
const renewedTokens = new Map<string, string>();
let renewal: Promise<string | undefined> | undefined;

async function renewAccessToken(refused?: string): Promise<string | undefined> {
  // NextAuth renews an expired token while it reads the session. Read it outside
  // SessionProvider: a new session there makes pages reload and drop what the user typed.
  const session = await getSession({ broadcast: false });
  // Refused before it expired: the session was ended elsewhere, for example by a password change.
  const wasRevoked =
    session?.user.accessToken === refused && Date.now() < (session?.accessTokenExpires ?? 0);
  if (wasRevoked || session?.error === 'RefreshAccessTokenError') {
    void signOut({ callbackUrl: loginFromHere() });
  }
  return session?.user.accessToken;
}

/**
 * Sends a request and, if the API refuses its access token, sends it once more
 * with a renewed one. The API checks the token before it acts, so a refused
 * request had no effect.
 */
export async function withRenewal<R extends { status: number }>(
  accessToken: string | undefined,
  send: (token?: string) => Promise<R>
): Promise<R> {
  if (!accessToken) return send();
  const token = renewedTokens.get(accessToken) ?? accessToken;
  const response = await send(token);
  if (response.status !== 401) return response;

  // The refresh token works only once: requests that expire together share one renewal.
  renewal ??= renewAccessToken(token).finally(() => {
    renewal = undefined;
  });
  const renewed = await renewal;
  if (!renewed || renewed === token) return response;
  renewedTokens.set(accessToken, renewed);
  return send(renewed);
}

export function authorizedFetch(
  url: string,
  accessToken: string | undefined,
  init: RequestInit & { headers?: Record<string, string> }
): Promise<Response> {
  return withRenewal(accessToken, (token) =>
    fetch(
      url,
      token ? { ...init, headers: { ...init.headers, Authorization: `Bearer ${token}` } } : init
    ).catch((err) => {
      // The browser reports a failed connection as a TypeError, with a text of its own.
      throw err instanceof TypeError ? new ApiError(0, messageForStatus(0)) : err;
    })
  );
}

export async function apiFetch<T>(endpoint: string, options: FetchOptions = {}): Promise<T> {
  const { body, accessToken, headers: customHeaders, ...rest } = options;

  const headers: Record<string, string> = {
    ...(customHeaders as Record<string, string>),
  };

  if (body !== undefined && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
  }

  const response = await authorizedFetch(`${API_BASE_URL}${endpoint}`, accessToken, {
    ...rest,
    headers,
    body: body instanceof FormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
  });

  return handleResponse<T>(response);
}
