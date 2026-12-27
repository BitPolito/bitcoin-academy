/** Changing and recovering the password, and deleting the account. */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { signOut, useSession } from 'next-auth/react';

import AccountPage from '@/app/account/page';
import ForgotPasswordPage from '@/app/(auth)/forgot-password/page';
import ResetPasswordPage from '@/app/(auth)/reset-password/page';

const replace = jest.fn();
let searchParams = new URLSearchParams();
jest.mock('next/navigation', () => ({
  useRouter: () => ({ replace }),
  useSearchParams: () => searchParams,
}));
jest.mock('next-auth/react', () => ({
  getSession: jest.fn(),
  signOut: jest.fn(),
  useSession: jest.fn(),
}));

const mockFetch = jest.fn();
const answer = (status: number, body: unknown) =>
  mockFetch.mockResolvedValue({ ok: status < 400, status, json: async () => body });
const sent = () => {
  const [url, init] = mockFetch.mock.calls[0];
  return [init.method, new URL(url).pathname, JSON.parse(init.body)];
};
const type = (label: string, text: string) => userEvent.type(screen.getByLabelText(label), text);
const click = (name: string) => userEvent.click(screen.getByRole('button', { name }));
const NEW = 'An0ther-Harbour!';

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
  searchParams = new URLSearchParams();
  global.fetch = mockFetch;
  (useSession as jest.Mock).mockReturnValue({
    data: { user: { email: 'learner@example.com', accessToken: 'token-1' } },
  });
});

describe('account page', () => {
  it('changes the password and empties the form', async () => {
    answer(200, { message: 'Password changed' });
    render(<AccountPage />);
    await type('Current password', 'old');
    await type('New password', NEW);
    await type('Confirm new password', NEW);
    await click('Change password');

    expect(await screen.findByRole('status')).toHaveTextContent('Password changed.');
    expect(sent()).toEqual([
      'POST',
      '/api/auth/password',
      { current_password: 'old', password: NEW },
    ]);
    expect(screen.getByLabelText('Current password')).toHaveValue('');
  });

  it('does not send two different new passwords', async () => {
    render(<AccountPage />);
    await type('Current password', 'old');
    await type('New password', NEW);
    await type('Confirm new password', `${NEW}x`);
    await click('Change password');

    expect(screen.getByRole('alert')).toHaveTextContent('Passwords do not match');
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it.each([
    [403, { error: { message: 'The current password is not correct' } }, /not correct/],
    [422, { detail: [{ msg: 'Value error, Password is too weak' }] }, /^Password is too weak$/],
    [429, {}, /try again later/],
  ])('explains a %s answer', async (status, body, message) => {
    answer(status, body);
    render(<AccountPage />);
    await type('Your password', 'x');
    await click('Delete my account');
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(signOut).not.toHaveBeenCalled();
  });

  it('deletes the account and signs out', async () => {
    answer(200, { message: 'Account deleted' });
    render(<AccountPage />);
    await type('Your password', 'old');
    await click('Delete my account');
    await waitFor(() => expect(signOut).toHaveBeenCalled());
    expect(sent()).toEqual(['DELETE', '/api/auth/me', { password: 'old' }]);
  });
});

it('asks for the recovery email and shows the answer', async () => {
  answer(200, { message: 'If an account has this address, it will receive a link.' });
  render(<ForgotPasswordPage />);
  await type('Email address', 'learner@example.com');
  await click('Send the link');
  expect(await screen.findByRole('status')).toHaveTextContent(/will receive a link/);
  expect(sent()).toEqual(['POST', '/api/auth/password/forgot', { email: 'learner@example.com' }]);
});

it('sets the new password with the token of the link', async () => {
  window.location.hash = '#emailed.token';
  answer(200, { message: 'Password changed' });
  render(<ResetPasswordPage />);
  await type('New password', NEW);
  await type('Confirm new password', NEW);
  await click('Save the password');
  await waitFor(() => expect(replace).toHaveBeenCalledWith(expect.stringMatching(/^\/login\?/)));
  expect(sent()).toEqual([
    'POST',
    '/api/auth/password/reset',
    { token: 'emailed.token', password: NEW },
  ]);
});

it('returns to the page asked for at sign-in, also from the tab of the emailed link', async () => {
  searchParams = new URLSearchParams({ callbackUrl: '/join/abc' });
  answer(200, { message: 'If an account has this address, it will receive a link.' });
  const { unmount } = render(<ForgotPasswordPage />);
  expect(screen.getByRole('link', { name: 'Back to sign in' })).toHaveAttribute(
    'href',
    '/login?callbackUrl=%2Fjoin%2Fabc'
  );
  await type('Email address', 'learner@example.com');
  await click('Send the link');
  await screen.findByRole('status');
  unmount();

  window.location.hash = '#emailed.token';
  answer(200, { message: 'Password changed' });
  render(<ResetPasswordPage />);
  await type('New password', NEW);
  await type('Confirm new password', NEW);
  await click('Save the password');
  await waitFor(() =>
    expect(replace).toHaveBeenCalledWith(expect.stringMatching(/callbackUrl=%2Fjoin%2Fabc$/))
  );
});

it('asks for a new link instead of a password when the link has no token', () => {
  window.location.hash = '';
  render(<ResetPasswordPage />);
  expect(screen.getByRole('alert')).toHaveTextContent(/link is not complete/);
  expect(screen.queryByLabelText('New password')).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Ask for a new link' })).toHaveAttribute(
    'href',
    '/forgot-password'
  );
});

it.each([
  ['account', AccountPage, 2],
  ['forgot password', ForgotPasswordPage, 1],
])('sends the %s forms with POST', (_name, Page, count) => {
  render(<Page />);
  const forms = [...document.forms];
  expect(forms.map((form) => form.method)).toEqual(Array(count).fill('post'));
});
