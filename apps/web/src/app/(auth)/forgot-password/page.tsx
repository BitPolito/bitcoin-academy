'use client';

import Link from 'next/link';

import { AccountForm, Field } from '@/components/account/AccountForm';
import { requestPasswordReset } from '@/lib/services/account';

export default function ForgotPasswordPage() {
  return (
    <div className="mt-8 auth-card py-8 px-4 b-thin sm:rounded-lg sm:px-10 space-y-6">
      <h2 className="text-center text-xl font-bold ink dark:text-white font-mono tracking-tight">
        Forgot password
      </h2>
      <p className="text-sm">We email you a link to choose a new one. It works for 30 minutes.</p>
      <AccountForm
        submitLabel="Send the link"
        onSubmit={async (form) => (await requestPasswordReset(form.get('email') as string)).message}
      >
        <Field label="Email address" name="email" type="email" autoComplete="email" />
      </AccountForm>
      <Link href="/login" className="btn-ghost w-full justify-center">
        Back to sign in
      </Link>
    </div>
  );
}
