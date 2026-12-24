'use client';

import { FormEvent, ReactNode, useId, useState } from 'react';

import { accountErrorMessage } from '@/lib/services/account';

export const NEW_PASSWORD_HINT = 'Min 12 chars · uppercase · lowercase · digit · special char';

interface FieldProps extends React.InputHTMLAttributes<HTMLInputElement> {
  label: string;
  hint?: string;
}

export function Field({ label, hint, ...input }: FieldProps) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="form-label">
        {label}
      </label>
      <input
        id={id}
        required
        className="form-input form-input-border mt-1.5"
        aria-describedby={hint ? `${id}-hint` : undefined}
        {...input}
      />
      {hint && (
        <p id={`${id}-hint`} className="mt-1 font-mono text-[11px] opacity-60">
          {hint}
        </p>
      )}
    </div>
  );
}

interface AccountFormProps {
  submitLabel: string;
  /** Sends the form; the message it returns is shown to the user. */
  onSubmit: (form: FormData) => Promise<string | void>;
  children: ReactNode;
}

/** A form that shows its own result or error. It empties itself when the request succeeds. */
export function AccountForm({ submitLabel, onSubmit, children }: AccountFormProps) {
  const [isSending, setIsSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setError(null);
    setSuccess(null);
    if (data.has('confirmPassword') && data.get('password') !== data.get('confirmPassword')) {
      setError('Passwords do not match');
      return;
    }
    setIsSending(true);
    try {
      setSuccess((await onSubmit(data)) ?? null);
      form.reset();
    } catch (err) {
      setError(accountErrorMessage(err));
    } finally {
      setIsSending(false);
    }
  };

  return (
    // POST keeps the fields out of the address if the form is sent before the page is ready.
    <form className="space-y-5" method="post" onSubmit={handleSubmit}>
      {error && (
        <p className="form-alert-err text-sm text-red-600 dark:text-red-400" role="alert">
          {error}
        </p>
      )}
      {success && (
        <p className="form-alert-info text-sm text-blue-800 dark:text-blue-300" role="status">
          {success}
        </p>
      )}
      {children}
      <button type="submit" disabled={isSending} className="btn-primary w-full justify-center">
        {submitLabel}
      </button>
    </form>
  );
}

export function NewPasswordFields() {
  return (
    <>
      <Field
        label="New password"
        name="password"
        type="password"
        autoComplete="new-password"
        minLength={12}
        maxLength={128}
        hint={NEW_PASSWORD_HINT}
      />
      <Field
        label="Confirm new password"
        name="confirmPassword"
        type="password"
        autoComplete="new-password"
      />
    </>
  );
}
