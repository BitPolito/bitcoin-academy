/**
 * Requests that meet an expired access token.
 *
 * Only the network is faked. NextAuth's client and the app's own session
 * callbacks are real, and the fake API spends a refresh token on first use, so
 * a second renewal would sign the user out here as it does in production.
 */
import type { Session } from 'next-auth';
import type { JWT } from 'next-auth/jwt';

import { apiFetch, ApiError } from '@/lib/api';
import { fetchDocumentPdf } from '@/lib/api/documents';
import { authOptions } from '@/lib/auth/config';
import { sendChatMessageStream } from '@/lib/services/chat';
import { sendStudyActionStream } from '@/lib/services/study';

const json = (body: unknown, status = 200) =>
  ({ ok: status < 400, status, json: async () => body }) as Response;

let issued = 0;
let validAccess: string | null;
let validRefresh: string | null;
let cookie: JWT;
let refreshStatus: number;
let sessionReadFails: boolean;
/** Requests that reached the API, apart from the refresh, with the token each one carried. */
let requests: { path: string; token?: string; body: unknown }[];
let renewals: number;
let sessionReads: number;
let signedOut: boolean;
let signOutTarget: string | null;
let answer: () => Response;

async function readSession() {
  sessionReads++;
  if (sessionReadFails) throw new TypeError('Failed to fetch');
  cookie = await authOptions.callbacks!.jwt!({ token: cookie } as never);
  const session = { user: {} } as Session;
  return json(await authOptions.callbacks!.session!({ session, token: cookie } as never));
}

function refresh(sent: string) {
  if (refreshStatus !== 200) return json({}, refreshStatus);
  if (sent !== validRefresh) return json({ detail: 'Refresh token reuse detected' }, 401);
  renewals++;
  issued++;
  validAccess = `access-${issued}`;
  validRefresh = `refresh-${issued}`;
  return json({ access_token: validAccess, refresh_token: validRefresh, expires_in: 1800 });
}

global.fetch = jest.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
  const url = String(input);
  if (url === '/api/auth/session') return readSession();
  if (url === '/api/auth/csrf') return json({ csrfToken: 'csrf' });
  if (url === '/api/auth/signout') {
    signedOut = true;
    signOutTarget = new URLSearchParams(String(init.body)).get('callbackUrl');
    return new Promise<Response>(() => {});
  }
  const body = init.body ? JSON.parse(init.body as string) : undefined;
  if (url.endsWith('/auth/refresh')) return refresh(body.refresh_token);
  const token = (init.headers as Record<string, string>)?.Authorization?.replace('Bearer ', '');
  requests.push({ path: new URL(url).pathname, token, body });
  return token === validAccess ? answer() : json({ detail: 'Invalid or expired token' }, 401);
}) as typeof fetch;

/** The access token has run out; the page still holds it. */
function expire() {
  validAccess = null;
  cookie.accessTokenExpires = 0;
}

let pageToken: string;

beforeEach(() => {
  jest.spyOn(console, 'error').mockImplementation(() => {});
  issued++;
  pageToken = `access-${issued}`;
  validRefresh = `refresh-${issued}`;
  cookie = { accessToken: pageToken, refreshToken: validRefresh };
  expire();
  refreshStatus = 200;
  sessionReadFails = false;
  requests = [];
  renewals = 0;
  sessionReads = 0;
  signedOut = false;
  answer = () => json({ id: 'ok' });
});

afterEach(() => jest.restoreAllMocks());

const save = () =>
  apiFetch('/courses', { method: 'POST', body: { title: 'Bitcoin' }, accessToken: pageToken });

function stream(...frames: string[]) {
  const chunks = frames.map((frame) => new TextEncoder().encode(`data: ${frame}\n`));
  return {
    ok: true,
    status: 200,
    body: {
      getReader: () => ({
        read: async () => ({ done: chunks.length === 0, value: chunks.shift() }),
      }),
    },
  } as unknown as Response;
}

it('signs out when the API refuses a token that has not expired', async () => {
  window.history.pushState({}, '', '/join/abc');
  cookie.accessTokenExpires = Date.now() + 10 * 60 * 1000;
  await expect(save()).rejects.toMatchObject({ status: 401 });
  await new Promise((resolve) => setTimeout(resolve));
  expect(signedOut).toBe(true);
  // The user comes back to the page after signing in.
  expect(signOutTarget).toBe('/login?callbackUrl=%2Fjoin%2Fabc');
  expect(requests).toHaveLength(1);
});

describe('a request refused because the access token expired', () => {
  it('is sent again, unchanged, with the renewed token', async () => {
    await expect(save()).resolves.toEqual({ id: 'ok' });
    expect(requests).toEqual([
      { path: '/api/courses', token: pageToken, body: { title: 'Bitcoin' } },
      { path: '/api/courses', token: validAccess, body: { title: 'Bitcoin' } },
    ]);
    expect(signedOut).toBe(false);
  });

  it.each([
    [
      'chat',
      (onToken: (t: string) => void) =>
        sendChatMessageStream('c1', 'What is a UTXO?', onToken, jest.fn(), pageToken),
    ],
    [
      'study',
      (onToken: (t: string) => void) =>
        sendStudyActionStream('c1', 'explain', 'What is a UTXO?', onToken, jest.fn(), pageToken),
    ],
  ])('streams the %s answer once', async (_name, send) => {
    answer = () => stream('"Bit"', '"coin"', '[DONE]');
    const onToken = jest.fn();
    await send(onToken);
    expect(onToken.mock.calls).toEqual([['Bit'], ['coin']]);
    expect(requests).toHaveLength(2);
    expect(requests[1].body).toEqual(requests[0].body);
  });

  it('downloads the PDF', async () => {
    const pdf = new Blob(['%PDF-1.7'], { type: 'application/pdf' });
    answer = () => ({ ok: true, status: 200, blob: async () => pdf }) as Response;
    await expect(fetchDocumentPdf('d1', pageToken)).resolves.toBe(pdf);
  });

  it('shares one renewal with the others that expired', async () => {
    await expect(Promise.all([save(), save(), save()])).resolves.toHaveLength(3);
    expect(sessionReads).toBe(1);
    expect(renewals).toBe(1);
    expect(signedOut).toBe(false);
  });

  it('spares the next requests of the page the refusal, until the new token expires', async () => {
    await save();
    await save();
    expect(requests.map((r) => r.token)).toEqual([pageToken, validAccess, validAccess]);

    expire();
    await expect(save()).resolves.toEqual({ id: 'ok' });
    expect(renewals).toBe(2);
  });
});

it('signs the user out when the refresh token is refused', async () => {
  validRefresh = null;
  await expect(save()).rejects.toMatchObject({ status: 401 });
  await new Promise((resolve) => setTimeout(resolve));
  expect(signedOut).toBe(true);
  expect(requests).toHaveLength(1);
});

it.each([
  ['the API cannot renew the token', () => (refreshStatus = 503), () => (refreshStatus = 200)],
  ['the session cannot be read', () => (sessionReadFails = true), () => (sessionReadFails = false)],
])('keeps the user signed in while %s, and recovers', async (_name, fail, recover) => {
  fail();
  await expect(save()).rejects.toThrow(new ApiError(401, 'Invalid or expired token'));
  expect(signedOut).toBe(false);
  expect(requests).toHaveLength(1);

  recover();
  await expect(save()).resolves.toEqual({ id: 'ok' });
});

it('does not send again a request that failed for another reason', async () => {
  validAccess = pageToken;
  answer = () => json({ detail: 'Broken' }, 500);
  await expect(save()).rejects.toThrow('Broken');
  expect(requests).toHaveLength(1);
  expect(renewals).toBe(0);
});

it('stops when the renewed token is refused too', async () => {
  answer = () => json({ detail: 'Token has been revoked' }, 401);
  await expect(save()).rejects.toThrow('Token has been revoked');
  expect(requests).toHaveLength(2);
});
