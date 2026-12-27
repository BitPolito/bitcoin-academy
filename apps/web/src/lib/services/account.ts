import { apiFetch, ApiError } from '@/lib/api';

type Message = { message: string };

export function changePassword(currentPassword: string, password: string, accessToken?: string) {
  return apiFetch<Message>('/auth/password', {
    method: 'POST',
    body: { current_password: currentPassword, password },
    accessToken,
  });
}

export function requestPasswordReset(email: string) {
  return apiFetch<Message>('/auth/password/forgot', { method: 'POST', body: { email } });
}

export function resetPassword(token: string, password: string) {
  return apiFetch<Message>('/auth/password/reset', { method: 'POST', body: { token, password } });
}

export function deleteAccount(password: string, accessToken?: string) {
  return apiFetch<Message>('/auth/me', { method: 'DELETE', body: { password }, accessToken });
}

/** What to tell the user when one of these requests fails. */
export function accountErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return 'An unexpected error occurred. Please try again.';
  // Here it is almost always the lockout after repeated wrong passwords.
  if (error.status === 429) return 'Too many attempts. Please try again later.';
  return error.message;
}
