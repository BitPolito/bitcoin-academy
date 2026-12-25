/**
 * Session lifecycle: what the login returns to NextAuth, when the access token
 * is refreshed, and what the browser session exposes.
 */
import type { Account, Session, User } from 'next-auth';
import type { JWT } from 'next-auth/jwt';

import { authOptions } from '@/lib/auth/config';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const respond = (status: number, body: unknown) =>
  mockFetch.mockResolvedValue({ ok: status < 400, status, json: async () => body });

const authorize = (
  authOptions.providers[0] as unknown as {
    options: { authorize: (credentials?: Record<string, string>) => Promise<unknown> };
  }
).options.authorize;
const credentials = { email: 'learner@example.com', password: 'Password123!' };

const NOW = new Date('2026-12-01T10:00:00Z').getTime();
const MINUTE = 60_000;

beforeEach(() => {
  mockFetch.mockReset();
  jest.spyOn(Date, 'now').mockReturnValue(NOW);
});
afterEach(() => jest.restoreAllMocks());

describe('login', () => {
  it('returns the user with both tokens', async () => {
    respond(200, {
      user: { id: 'u1', email: 'learner@example.com', display_name: 'Ada', role: 'instructor' },
      tokens: { access_token: 'access', refresh_token: 'refresh', expires_in: 300 },
    });
    await expect(authorize(credentials)).resolves.toEqual({
      id: 'u1',
      email: 'learner@example.com',
      name: 'Ada',
      displayName: 'Ada',
      role: 'instructor',
      accessToken: 'access',
      refreshToken: 'refresh',
      expiresIn: 300,
    });
  });

  it('gives the least privileged role when the API sends none', async () => {
    respond(200, { user: { id: 'u1' }, tokens: {} });
    await expect(authorize(credentials)).resolves.toMatchObject({ role: 'student' });
  });

  it('reports a wrong password as invalid credentials', async () => {
    // NextAuth turns null into the CredentialsSignin code that the login page explains.
    respond(401, { error: { message: 'Invalid email or password', code: 'UNAUTHORIZED' } });
    await expect(authorize(credentials)).resolves.toBeNull();
  });

  it('does not blame the password for a server failure', async () => {
    respond(500, {});
    await expect(authorize(credentials)).rejects.toThrow('ServiceUnavailable');
  });

  it('does not call the API without a password', async () => {
    await expect(authorize({ email: 'learner@example.com', password: '' })).rejects.toThrow(
      'required'
    );
    expect(mockFetch).not.toHaveBeenCalled();
  });
});

describe('access token refresh', () => {
  const jwt = (token: JWT, user?: Partial<User>) =>
    authOptions.callbacks!.jwt!({ token, user: user as User, account: null as Account | null });

  it('stores the tokens at login for as long as the API says', async () => {
    const token = await jwt(
      { sub: 'u1' },
      { accessToken: 'a', refreshToken: 'r', role: 'student', expiresIn: 300 }
    );
    expect(token).toMatchObject({
      sub: 'u1',
      accessToken: 'a',
      refreshToken: 'r',
      role: 'student',
      accessTokenExpires: NOW + 5 * MINUTE,
    });
  });

  it('keeps a token that is still valid', async () => {
    const token = { accessToken: 'a', refreshToken: 'r', accessTokenExpires: NOW + 2 * MINUTE };
    await expect(jwt(token)).resolves.toBe(token);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('refreshes shortly before the token expires', async () => {
    respond(200, { access_token: 'a2', refresh_token: 'r2', expires_in: 300 });
    const token = await jwt({
      accessToken: 'a',
      refreshToken: 'r',
      accessTokenExpires: NOW + MINUTE / 2,
      error: 'RefreshAccessTokenError',
    });
    expect(JSON.parse(mockFetch.mock.calls[0][1].body)).toEqual({ refresh_token: 'r' });
    expect(token).toMatchObject({
      accessToken: 'a2',
      refreshToken: 'r2',
      accessTokenExpires: NOW + 5 * MINUTE,
      error: undefined,
    });
  });

  it('uses a token that lives no longer than the margin before it renews it', async () => {
    respond(200, { access_token: 'a2', refresh_token: 'r2', expires_in: 60 });
    const signedIn = await jwt({}, { accessToken: 'a', refreshToken: 'r', expiresIn: 60 });
    await expect(jwt(signedIn)).resolves.toBe(signedIn);
    expect(mockFetch).not.toHaveBeenCalled();

    (Date.now as jest.Mock).mockReturnValue(NOW + 31_000);
    const renewed = await jwt(signedIn);
    expect(renewed).toMatchObject({ accessToken: 'a2', accessTokenExpires: NOW + 91_000 });
    await expect(jwt(renewed)).resolves.toBe(renewed);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('marks the session as expired when the refresh is refused', async () => {
    respond(401, { error: { message: 'Refresh token has been revoked' } });
    await expect(jwt({ refreshToken: 'r', accessTokenExpires: NOW })).resolves.toMatchObject({
      error: 'RefreshAccessTokenError',
    });
  });

  it.each([
    ['the API is unreachable', () => mockFetch.mockRejectedValue(new TypeError('fetch failed'))],
    ['the API fails', () => respond(503, { error: { message: 'Unavailable' } })],
    ['there are too many refreshes', () => respond(429, {})],
    [
      'a proxy answers without JSON',
      () =>
        mockFetch.mockResolvedValue({
          ok: true,
          status: 200,
          json: () => Promise.reject(new SyntaxError('Unexpected token <')),
        }),
    ],
  ])('keeps the session when %s, and refreshes it the next time', async (_name, fail) => {
    fail();
    const kept = await jwt({ accessToken: 'a', refreshToken: 'r', accessTokenExpires: NOW });
    expect(kept.error).toBeUndefined();

    respond(200, { access_token: 'a2', refresh_token: 'r2' });
    await expect(jwt(kept)).resolves.toMatchObject({ accessToken: 'a2', refreshToken: 'r2' });
  });

  it('marks the session as expired when there is no refresh token', async () => {
    await expect(jwt({ accessTokenExpires: NOW })).resolves.toMatchObject({
      error: 'RefreshAccessTokenError',
    });
    expect(mockFetch).not.toHaveBeenCalled();
  });
});

it('exposes the access token and the refresh error, never the refresh token', async () => {
  const session = await authOptions.callbacks!.session!({
    session: { user: {}, expires: '' } as Session,
    token: {
      sub: 'u1',
      accessToken: 'a',
      refreshToken: 'secret-refresh',
      role: 'student',
      displayName: 'Ada',
      error: 'RefreshAccessTokenError',
    },
  } as unknown as Parameters<NonNullable<NonNullable<typeof authOptions.callbacks>['session']>>[0]);

  expect(session).toMatchObject({
    user: { id: 'u1', accessToken: 'a', role: 'student', displayName: 'Ada' },
    error: 'RefreshAccessTokenError',
  });
  expect(JSON.stringify(session)).not.toContain('secret-refresh');
});
