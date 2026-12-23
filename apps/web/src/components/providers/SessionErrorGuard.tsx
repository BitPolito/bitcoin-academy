'use client';

import { useSession, signOut } from 'next-auth/react';
import { useEffect } from 'react';
import { loginFromHere } from '@/lib/auth/callback';

export function SessionErrorGuard() {
  const { data: session } = useSession();

  useEffect(() => {
    if (session?.error === 'RefreshAccessTokenError') {
      signOut({ callbackUrl: loginFromHere() });
    }
  }, [session?.error]);

  return null;
}
