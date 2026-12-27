'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useSyncExternalStore } from 'react';

import { AccountForm, NewPasswordFields } from '@/components/account/AccountForm';
import { takeAfterRecovery, withCallback } from '@/lib/auth/callback';
import { resetPassword } from '@/lib/services/account';

// The emailed link carries the token after the #, which browsers send to no server.
const readToken = () => window.location.hash.slice(1);

function onTokenChange(notify: () => void) {
  window.addEventListener('hashchange', notify);
  return () => window.removeEventListener('hashchange', notify);
}

export default function ResetPasswordPage() {
  const router = useRouter();
  // null on the server, which cannot know the token.
  const token = useSyncExternalStore(onTokenChange, readToken, () => null);

  return (
    <div className="mt-8 auth-card py-8 px-4 b-thin sm:rounded-lg sm:px-10 space-y-6">
      <h2 className="text-center text-xl font-bold ink dark:text-white font-mono tracking-tight">
        Choose a new password
      </h2>
      {token === '' ? (
        <>
          <p className="text-sm" role="alert">
            This link is not complete. Open the link in the email again, or ask for a new one.
          </p>
          <Link href="/forgot-password" className="btn-primary w-full justify-center">
            Ask for a new link
          </Link>
        </>
      ) : (
        <AccountForm
          submitLabel="Save the password"
          onSubmit={async (form) => {
            await resetPassword(readToken(), form.get('password') as string);
            router.replace(
              withCallback('/login?message=Password changed. Please sign in.', takeAfterRecovery())
            );
          }}
        >
          <NewPasswordFields />
        </AccountForm>
      )}
    </div>
  );
}
