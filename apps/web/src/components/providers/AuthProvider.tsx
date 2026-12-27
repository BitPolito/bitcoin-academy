'use client';

/**
 * Session provider wrapper for NextAuth.js
 * Wraps the application with the SessionProvider to enable authentication
 */
import { SessionProvider } from 'next-auth/react';
import { ReactNode } from 'react';

interface AuthProviderProps {
  children: ReactNode;
}

/**
 * Authentication provider component
 * Wraps children with NextAuth SessionProvider
 */
export function AuthProvider({ children }: AuthProviderProps) {
  // One failed request at a return to the tab would sign the user out on the page and lose
  // what they typed. An expired token is renewed at the first refused request (withRenewal).
  return <SessionProvider refetchOnWindowFocus={false}>{children}</SessionProvider>;
}

export default AuthProvider;
