'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';

import { AccountForm, Field } from '@/components/account/AccountForm';
import { keepForRecovery, withCallback } from '@/lib/auth/callback';
import { requestPasswordReset } from '@/lib/services/account';

function ForgotPasswordForm() {
  const requestedPage = useSearchParams().get('callbackUrl');
  return (
    <div className="mt-8 auth-card py-8 px-4 b-thin sm:rounded-lg sm:px-10 space-y-6">
      <h2 className="text-center text-xl font-bold ink dark:text-white font-mono tracking-tight">
        Forgot password
      </h2>
      <p className="text-sm">We email you a link to choose a new one. It works for 30 minutes.</p>
      <AccountForm
        submitLabel="Send the link"
        onSubmit={async (form) => {
          keepForRecovery(requestedPage);
          return (await requestPasswordReset(form.get('email') as string)).message;
        }}
      >
        <Field label="Email address" name="email" type="email" autoComplete="email" />
      </AccountForm>
      <Link href={withCallback('/login', requestedPage)} className="btn-ghost w-full justify-center">
        Back to sign in
      </Link>
    </div>
  );
}

export default function ForgotPasswordPage() {
  return (
    <Suspense>
      <ForgotPasswordForm />
    </Suspense>
  );
}
