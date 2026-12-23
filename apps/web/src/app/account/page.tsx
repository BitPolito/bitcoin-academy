'use client';

import { signOut, useSession } from 'next-auth/react';

import { AccountForm, Field, NewPasswordFields } from '@/components/account/AccountForm';
import { changePassword, deleteAccount } from '@/lib/services/account';

export default function AccountPage() {
  const { data: session } = useSession();
  const accessToken = session?.user?.accessToken;

  return (
    <main className="max-w-md mx-auto px-6 py-10 space-y-10">
      <div>
        <h1 className="text-xl font-bold font-mono tracking-tight">Your account</h1>
        <p className="mt-1 text-sm opacity-70">{session?.user?.email}</p>
      </div>

      <section className="space-y-4" aria-labelledby="change-password">
        <h2 id="change-password" className="font-bold">
          Change password
        </h2>
        <p className="text-sm">Your other devices are signed out.</p>
        <AccountForm
          submitLabel="Change password"
          onSubmit={async (form) => {
            const current = form.get('currentPassword') as string;
            await changePassword(current, form.get('password') as string, accessToken);
            return 'Password changed.';
          }}
        >
          <Field
            label="Current password"
            name="currentPassword"
            type="password"
            autoComplete="current-password"
          />
          <NewPasswordFields />
        </AccountForm>
      </section>

      <section className="space-y-4 b-thin-t pt-8" aria-labelledby="delete-account">
        <h2 id="delete-account" className="font-bold">
          Delete account
        </h2>
        <p className="text-sm">
          This deletes your progress, quiz results, badges and certificates, and the codes of your
          certificates stop being valid. The courses you created stay online, managed by the
          instructors. It cannot be undone.
        </p>
        <AccountForm
          submitLabel="Delete my account"
          onSubmit={async (form) => {
            await deleteAccount(form.get('deletePassword') as string, accessToken);
            await signOut({ callbackUrl: '/login?message=Your account has been deleted.' });
          }}
        >
          <Field
            label="Your password"
            name="deletePassword"
            type="password"
            autoComplete="current-password"
          />
        </AccountForm>
      </section>
    </main>
  );
}
