'use client';

import { signIn } from 'next-auth/react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { FormEvent, Suspense, useState } from 'react';

import { localPath, withCallback } from '@/lib/auth/callback';
import { openPage } from '@/lib/openPage';

interface FormErrors {
  email?: string;
  password?: string;
  general?: string;
}

// The address carries a code: anyone can write a link to this page.
const NOTICES = new Map([
  ['registered', 'Registration successful. Please log in.'],
  ['password-changed', 'Password changed. Please sign in.'],
  ['account-deleted', 'Your account has been deleted.'],
]);

const inputBase = 'form-input';
const inputBorder = 'form-input-border';
const inputBorderErr = 'form-input-border-err';
const labelClass = 'form-label';

function LoginForm() {
  const searchParams = useSearchParams();
  const errorParam = searchParams.get('error');
  const notice = NOTICES.get(searchParams.get('message') ?? '');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [errors, setErrors] = useState<FormErrors>({});

  const sessionError =
    errorParam === 'SessionExpired' ? 'Your session has expired. Please log in again.' : null;

  const validateForm = (): boolean => {
    const newErrors: FormErrors = {};
    if (!email) {
      newErrors.email = 'Email is required';
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      newErrors.email = 'Please enter a valid email address';
    }
    if (!password) {
      newErrors.password = 'Password is required';
    }
    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setErrors({});
    if (!validateForm()) return;
    setIsLoading(true);
    const callbackUrl = localPath(searchParams.get('callbackUrl'));
    try {
      const result = await signIn('credentials', {
        email,
        password,
        redirect: false,
        callbackUrl,
      });
      if (result?.error) {
        const friendlyError =
          result.error === 'AccountLocked'
            ? 'Your account is temporarily locked after repeated failed sign-in attempts. Please try again later.'
            : result.error === 'TooManyRequests'
              ? 'Too many sign-in attempts. Please try again later.'
              : result.error === 'ServiceUnavailable'
                ? 'The service is temporarily unavailable. Please try again in a few minutes.'
                : result.error === 'CredentialsSignin'
                  ? 'Invalid email or password. Please try again.'
                  : 'An unexpected error occurred. Please try again.';
        setErrors({ general: friendlyError });
      } else if (result?.ok) {
        openPage(callbackUrl);
      }
    } catch {
      setErrors({ general: 'An unexpected error occurred. Please try again.' });
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="mt-8 auth-card py-8 px-4 b-thin sm:rounded-lg sm:px-10">
      <h2 className="text-center text-xl font-bold ink dark:text-white mb-6 font-mono tracking-tight">
        Sign in
      </h2>

      {notice && (
        <div className="mb-4 form-alert-info">
          <p className="text-sm text-blue-800 dark:text-blue-300">{notice}</p>
        </div>
      )}

      {sessionError && (
        <div className="mb-4 form-alert-warn">
          <p className="text-sm text-amber-800 dark:text-amber-400">{sessionError}</p>
        </div>
      )}

      {errors.general && (
        <div className="mb-4 form-alert-err">
          <p className="text-sm text-red-600 dark:text-red-400">{errors.general}</p>
        </div>
      )}

      <form className="space-y-5" method="post" onSubmit={handleSubmit} noValidate>
        <div>
          <label htmlFor="email" className={labelClass}>
            Email address
          </label>
          <div className="mt-1.5">
            <input
              id="email"
              name="email"
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className={`${inputBase} ${errors.email ? inputBorderErr : inputBorder}`}
              placeholder="you@example.com"
              aria-invalid={errors.email ? 'true' : 'false'}
              aria-describedby={errors.email ? 'email-error' : undefined}
            />
          </div>
          {errors.email && (
            <p
              className="mt-1 font-mono text-[11px] text-err dark:text-red-400"
              id="email-error"
              role="alert"
            >
              {errors.email}
            </p>
          )}
        </div>

        <div>
          <label htmlFor="password" className={labelClass}>
            Password
          </label>
          <div className="mt-1.5">
            <input
              id="password"
              name="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className={`${inputBase} ${errors.password ? inputBorderErr : inputBorder}`}
              placeholder="••••••••"
              aria-invalid={errors.password ? 'true' : 'false'}
              aria-describedby={errors.password ? 'password-error' : undefined}
            />
          </div>
          {errors.password && (
            <p
              className="mt-1 font-mono text-[11px] text-err dark:text-red-400"
              id="password-error"
              role="alert"
            >
              {errors.password}
            </p>
          )}
          <p className="mt-2 text-right text-[13px]">
            <Link
              href={withCallback('/forgot-password', searchParams.get('callbackUrl'))}
              className="underline"
            >
              Forgot password?
            </Link>
          </p>
        </div>

        <div>
          <button type="submit" disabled={isLoading} className="btn-primary w-full justify-center">
            {isLoading ? (
              <>
                <svg
                  className="animate-spin h-4 w-4"
                  xmlns="http://www.w3.org/2000/svg"
                  fill="none"
                  viewBox="0 0 24 24"
                >
                  <circle
                    className="opacity-25"
                    cx="12"
                    cy="12"
                    r="10"
                    stroke="currentColor"
                    strokeWidth="4"
                  />
                  <path
                    className="opacity-75"
                    fill="currentColor"
                    d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                  />
                </svg>
                Signing in...
              </>
            ) : (
              'Sign in'
            )}
          </button>
        </div>
      </form>

      <div className="mt-6">
        <div className="relative">
          <div className="absolute inset-0 flex items-center">
            <div className="w-full border-t form-divider-line" />
          </div>
          <div className="relative flex justify-center text-sm">
            <span className="form-divider-text">Don&apos;t have an account?</span>
          </div>
        </div>

        <div className="mt-4">
          <Link
            href={withCallback('/signup', searchParams.get('callbackUrl'))}
            className="btn-ghost w-full justify-center"
          >
            Create an account
          </Link>
        </div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="mt-8 bg-white dark:bg-[#0f0f0f] py-8 px-4 b-thin sm:rounded-lg sm:px-10 min-h-[320px]" />
      }
    >
      <LoginForm />
    </Suspense>
  );
}
