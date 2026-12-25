import type { AuthOptions } from 'next-auth';
import type { JWT } from 'next-auth/jwt';
import CredentialsProvider from 'next-auth/providers/credentials';
import { headers } from 'next/headers';

import { API_BASE_URL } from '@/lib/api';

const REFRESH_BUFFER_MS = 60 * 1000; // refresh 1 min before expiry
const refreshFlights = new Map<string, Promise<JWT>>();

/** The client address reported by the proxy: the API limits each client, not this server. */
async function forwardedFor(): Promise<Record<string, string>> {
  try {
    const address = (await headers()).get('x-forwarded-for');
    return address ? { 'X-Forwarded-For': address } : {};
  } catch {
    return {}; // without it the API counts the request against this server
  }
}

/** When an access token that the API issued now ends; *expiresIn* is in seconds. */
function tokenLifetime(expiresIn = 0) {
  const accessTokenLifetime = expiresIn * 1000;
  return { accessTokenLifetime, accessTokenExpires: Date.now() + accessTokenLifetime };
}

async function refreshAccessToken(token: JWT): Promise<JWT> {
  try {
    const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(await forwardedFor()) },
      body: JSON.stringify({ refresh_token: token.refreshToken }),
    });

    if (!res.ok) {
      // Only a refusal ends the session: after an outage the next session read tries again.
      const isTemporary = res.status >= 500 || res.status === 429;
      return isTemporary ? token : { ...token, error: 'RefreshAccessTokenError' };
    }
    const data = await res.json();

    return {
      ...token,
      accessToken: data.access_token,
      refreshToken: data.refresh_token ?? token.refreshToken,
      ...tokenLifetime(data.expires_in),
      error: undefined,
    };
  } catch {
    return token;
  }
}

export function refreshAccessTokenSingleFlight(token: JWT): Promise<JWT> {
  const refreshToken = token.refreshToken;
  if (!refreshToken) {
    return Promise.resolve({ ...token, error: 'RefreshAccessTokenError' });
  }
  const existing = refreshFlights.get(refreshToken);
  if (existing) return existing;

  const flight = refreshAccessToken(token).finally(() => {
    refreshFlights.delete(refreshToken);
  });
  refreshFlights.set(refreshToken, flight);
  return flight;
}

export const authOptions: AuthOptions = {
  providers: [
    CredentialsProvider({
      name: 'credentials',
      credentials: {
        email: { label: 'Email', type: 'email' },
        password: { label: 'Password', type: 'password' },
      },
      async authorize(credentials) {
        if (!credentials?.email || !credentials?.password) {
          throw new Error('Email and password are required');
        }

        try {
          const res = await fetch(`${API_BASE_URL}/auth/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...(await forwardedFor()) },
            body: JSON.stringify({
              email: credentials.email,
              password: credentials.password,
            }),
          });

          if (!res.ok) {
            if (res.status === 429) {
              const error = await res.json().catch(() => ({}));
              throw new Error(
                error.error?.code === 'ACCOUNT_LOCKED' ? 'AccountLocked' : 'TooManyRequests'
              );
            }
            // NextAuth reports null as CredentialsSignin, the code the login page explains.
            if (res.status === 401) return null;
            if (res.status >= 500) throw new Error('ServiceUnavailable');
            throw new Error('Authentication failed');
          }

          const data = await res.json();

          return {
            id: data.user?.id || data.id,
            email: data.user?.email || credentials.email,
            name: data.user?.display_name || null,
            accessToken: data.access_token || data.tokens?.access_token,
            refreshToken: data.refresh_token || data.tokens?.refresh_token,
            expiresIn: data.expires_in || data.tokens?.expires_in,
            role: data.user?.role || 'student',
            displayName: data.user?.display_name || null,
          };
        } catch (error) {
          if (error instanceof Error) throw error;
          throw new Error('Authentication failed');
        }
      },
    }),
  ],
  callbacks: {
    async jwt({ token, user }) {
      if (user) {
        return {
          ...token,
          accessToken: user.accessToken,
          refreshToken: user.refreshToken,
          role: user.role,
          displayName: user.displayName,
          ...tokenLifetime(user.expiresIn),
        };
      }

      // Token still valid
      // A lifetime as short as the buffer would otherwise renew at every session read.
      const buffer = Math.min(REFRESH_BUFFER_MS, (token.accessTokenLifetime ?? Infinity) / 2);
      if (Date.now() < (token.accessTokenExpires ?? 0) - buffer) {
        return token;
      }

      // Token expired — attempt refresh
      return refreshAccessTokenSingleFlight(token);
    },
    async session({ session, token }) {
      session.user.id = token.sub;
      session.user.accessToken = token.accessToken;
      session.user.role = token.role;
      session.user.displayName = token.displayName;
      session.error = token.error;
      session.accessTokenExpires = token.accessTokenExpires;
      return session;
    },
  },
  events: {
    // NextAuth only drops its cookie: the API has to end the session itself.
    async signOut({ token }) {
      const isExpired = Date.now() >= (token.accessTokenExpires ?? 0);
      const { accessToken } = isExpired ? await refreshAccessTokenSingleFlight(token) : token;
      await fetch(`${API_BASE_URL}/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${accessToken}` },
        signal: AbortSignal.timeout(5_000),
      });
    },
  },
  pages: {
    signIn: '/login',
    error: '/login',
  },
  session: {
    strategy: 'jwt',
    maxAge: 7 * 24 * 60 * 60, // 7 days — refresh token lifetime
  },
  secret: process.env.NEXTAUTH_SECRET,
};
