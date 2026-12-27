import type { JWT } from 'next-auth/jwt';

import { authOptions, refreshAccessTokenSingleFlight } from '@/lib/auth/config';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

describe('refresh token single-flight', () => {
  beforeEach(() => mockFetch.mockReset());

  it('shares one rotation request between concurrent callers', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ access_token: 'access-2', refresh_token: 'refresh-2' }),
    });
    const token = {
      accessToken: 'access-1',
      refreshToken: 'refresh-1',
      accessTokenExpires: 0,
    } as JWT;

    const [first, second] = await Promise.all([
      refreshAccessTokenSingleFlight(token),
      refreshAccessTokenSingleFlight(token),
    ]);

    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(first.refreshToken).toBe('refresh-2');
    expect(second).toEqual(first);
  });
});

describe('sign-out', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    AbortSignal.timeout ??= () => new AbortController().signal; // missing in jsdom
  });

  const signOut = (accessTokenExpires: number) =>
    authOptions.events!.signOut!({
      token: { accessToken: 'access-1', refreshToken: 'refresh-1', accessTokenExpires } as JWT,
    } as Parameters<NonNullable<NonNullable<typeof authOptions.events>['signOut']>>[0]);

  const expectLogoutWith = (accessToken: string) =>
    expect(mockFetch).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/auth\/logout$/),
      expect.objectContaining({
        method: 'POST',
        headers: { Authorization: `Bearer ${accessToken}` },
      })
    );

  it('ends the session at the API too', async () => {
    mockFetch.mockResolvedValue({ ok: true });
    await signOut(Date.now() + 60_000);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    expectLogoutWith('access-1');
  });

  it('renews an expired access token first, or the API would refuse the sign-out', async () => {
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ access_token: 'access-2', refresh_token: 'refresh-2' }),
    });
    await signOut(0);
    expectLogoutWith('access-2');
  });

  it('renews first when the lifetime set in the API has passed since the sign-in', async () => {
    const now = jest.spyOn(Date, 'now').mockReturnValue(0);
    const token = await authOptions.callbacks!.jwt!({
      token: {},
      user: { accessToken: 'access-1', refreshToken: 'refresh-1', expiresIn: 300 },
    } as never);
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ access_token: 'access-2', refresh_token: 'refresh-2', expires_in: 300 }),
    });
    now.mockReturnValue(6 * 60_000);
    await signOut(token.accessTokenExpires!);
    now.mockRestore();
    expectLogoutWith('access-2');
  });
});

describe('login rate-limit feedback', () => {
  const authorize = (
    authOptions.providers[0] as unknown as {
      options: {
        authorize: (credentials: { email: string; password: string }) => Promise<unknown>;
      };
    }
  ).options.authorize;

  beforeEach(() => mockFetch.mockReset());

  it.each([
    [{ error: { code: 'ACCOUNT_LOCKED', message: 'Private diagnostic' } }, 'AccountLocked'],
    [{ error: { code: 'RATE_LIMIT_EXCEEDED' } }, 'TooManyRequests'],
  ])('maps the backend error to safe login feedback', async (body, expected) => {
    mockFetch.mockResolvedValue({ ok: false, status: 429, json: async () => body });
    await expect(
      authorize({ email: 'learner@example.com', password: 'Password123!' })
    ).rejects.toThrow(expected);
  });
});
