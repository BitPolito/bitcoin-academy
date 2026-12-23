'use client';

import { useRouter } from 'next/navigation';

import { AccountForm, NewPasswordFields } from '@/components/account/AccountForm';
import { resetPassword } from '@/lib/services/account';

export default function ResetPasswordPage() {
  const router = useRouter();

  return (
    <div className="mt-8 auth-card py-8 px-4 b-thin sm:rounded-lg sm:px-10 space-y-6">
      <h2 className="text-center text-xl font-bold ink dark:text-white font-mono tracking-tight">
        Choose a new password
      </h2>
      <AccountForm
        submitLabel="Save the password"
        onSubmit={async (form) => {
          // The emailed link carries the token after the #, which browsers send to no server.
          await resetPassword(window.location.hash.slice(1), form.get('password') as string);
          router.replace('/login?message=Password changed. Please sign in.');
        }}
      >
        <NewPasswordFields />
      </AccountForm>
    </div>
  );
}
