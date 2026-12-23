'use client';

import { useSession, signOut } from 'next-auth/react';
import { useEffect } from 'react';
import { loginFromHere } from '@/lib/auth/callback';

export function SessionErrorGuard() {
  const { data: session } = useSession();

  useEffect(() => {
    // The page of a reset link needs no session, and leaving it would lose the token of the link.
    if (window.location.pathname === '/reset-password') return;
    if (session?.error === 'RefreshAccessTokenError') {
      signOut({ callbackUrl: loginFromHere() });
    }
  }, [session?.error]);

  return null;
}
