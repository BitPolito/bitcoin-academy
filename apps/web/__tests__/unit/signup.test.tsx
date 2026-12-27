/**
 * Unit tests for signup page component
 */
import '@testing-library/jest-dom';
import * as React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { signIn } from 'next-auth/react';
import { useRouter, useSearchParams } from 'next/navigation';
import { openPage } from '@/lib/openPage';

// eslint-disable-next-line @typescript-eslint/no-var-requires
const SignupPage = require('../../src/app/(auth)/signup/page').default;

// Mock next-auth
jest.mock('next-auth/react', () => ({
  signIn: jest.fn(),
}));

// Mock next/navigation
jest.mock('@/lib/openPage', () => ({ openPage: jest.fn() }));
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
  useSearchParams: jest.fn(),
}));

// Mock fetch
global.fetch = jest.fn();

describe('SignupPage', () => {
  const mockRouter = {
    push: jest.fn(),
    refresh: jest.fn(),
  };

  beforeEach(() => {
    jest.clearAllMocks();
    (useRouter as jest.Mock).mockReturnValue(mockRouter);
    (useSearchParams as jest.Mock).mockReturnValue(new URLSearchParams());
    (global.fetch as jest.Mock).mockReset();
  });

  describe('Rendering', () => {
    it('renders signup form with all elements', () => {
      render(<SignupPage />);

      expect(screen.getByRole('heading', { name: /create account/i })).toBeInTheDocument();
      expect(screen.getByLabelText(/display name/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/email/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/^password$/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/confirm password/i)).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /create account/i })).toBeInTheDocument();
      expect(screen.getByRole('link', { name: /sign in instead/i })).toBeInTheDocument();
    });

    it('shows password requirements hint', () => {
      render(<SignupPage />);

      expect(screen.getByText(/min 12/i)).toBeInTheDocument();
    });
  });

  it('sends the form with POST', () => {
    render(<SignupPage />);
    expect(document.forms[0].method).toBe('post');
  });

  describe('Validation', () => {
    it('shows error when email is empty', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/email is required/i)).toBeInTheDocument();
      });
    });

    it('shows error when email format is invalid', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'invalid-email');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/valid email/i)).toBeInTheDocument();
      });
    });

    it('shows error when password is too short', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'Short1');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'Short1');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/at least 12 characters/i)).toBeInTheDocument();
      });
    });

    it('shows error when password has no uppercase', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'nouppercase123');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'nouppercase123');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/uppercase letter/i)).toBeInTheDocument();
      });
    });

    it('shows error when password has no lowercase', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'NOLOWERCASE123');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'NOLOWERCASE123');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/lowercase letter/i)).toBeInTheDocument();
      });
    });

    it('shows error when password has no digit', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'NoDigitsHere');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'NoDigitsHere');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/one digit/i)).toBeInTheDocument();
      });
    });

    it('shows error when passwords do not match', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'DifferentPass456');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/do not match/i)).toBeInTheDocument();
      });
    });

    it('shows error when confirm password is empty', async () => {
      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/confirm your password/i)).toBeInTheDocument();
      });
    });

    it('accepts empty display name (optional field)', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          user: { id: '1', email: 'test@example.com', display_name: null, role: 'student' },
          tokens: { access_token: 'token', refresh_token: 'refresh', expires_in: 1800 },
        }),
      });
      (signIn as jest.Mock).mockResolvedValue({ ok: true });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(global.fetch).toHaveBeenCalled();
      });
    });
  });

  describe('Form Submission', () => {
    it('calls API with correct data on valid submission', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          user: { id: '1', email: 'test@example.com', display_name: 'Test User', role: 'student' },
          tokens: { access_token: 'token', refresh_token: 'refresh', expires_in: 1800 },
        }),
      });
      (signIn as jest.Mock).mockResolvedValue({ ok: true });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/display name/i), 'Test User');
      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(global.fetch).toHaveBeenCalledWith(
          expect.stringContaining('/api/auth/register'),
          expect.objectContaining({
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              email: 'test@example.com',
              password: 'ValidPass123!',
              display_name: 'Test User',
            }),
          })
        );
      });
    });

    async function signUpFrom(callbackUrl: string) {
      (useSearchParams as jest.Mock).mockReturnValue(new URLSearchParams({ callbackUrl }));
      (global.fetch as jest.Mock).mockResolvedValueOnce({ ok: true, json: async () => ({}) });
      render(<SignupPage />);
      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');
      fireEvent.click(screen.getByRole('button', { name: /create account/i }));
    }

    it.each([
      ['/join/abc', '/join/abc'],
      ['https://evil.example/join/abc', '/courses'],
      ['//evil.example', '/courses'],
    ])('after registration, callbackUrl %j leads to %s', async (callbackUrl, target) => {
      (signIn as jest.Mock).mockResolvedValue({ ok: true });
      await signUpFrom(callbackUrl);
      await waitFor(() => expect(openPage).toHaveBeenCalledWith(target));
    });

    it('keeps the requested page when the first sign-in fails', async () => {
      (signIn as jest.Mock).mockResolvedValue({ error: 'CredentialsSignin' });
      await signUpFrom('/join/abc');
      await waitFor(() =>
        expect(mockRouter.push).toHaveBeenCalledWith(
          '/login?message=registered&callbackUrl=%2Fjoin%2Fabc'
        )
      );
    });

    it('auto-logs in after successful registration', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          user: { id: '1', email: 'test@example.com', display_name: null, role: 'student' },
          tokens: { access_token: 'token', refresh_token: 'refresh', expires_in: 1800 },
        }),
      });
      (signIn as jest.Mock).mockResolvedValue({ ok: true });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(signIn).toHaveBeenCalledWith(
          'credentials',
          expect.objectContaining({
            email: 'test@example.com',
            password: 'ValidPass123!',
          })
        );
      });
    });

    it('redirects to dashboard after successful registration', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          user: { id: '1', email: 'test@example.com', display_name: null, role: 'student' },
          tokens: { access_token: 'token', refresh_token: 'refresh', expires_in: 1800 },
        }),
      });
      (signIn as jest.Mock).mockResolvedValue({ ok: true });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(openPage).toHaveBeenCalledWith('/courses');
      });
    });

    it('registers at the API address of the build, like the other pages', async () => {
      const originalEnv = { ...process.env };
      process.env.NEXT_PUBLIC_API_BASE_URL = 'https://academy.example.com/api';
      let Page = SignupPage;
      jest.isolateModules(() => {
        jest.doMock('react', () => React);
        Page = require('../../src/app/(auth)/signup/page').default;
      });
      process.env = originalEnv;
      (global.fetch as jest.Mock).mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({}),
      });

      render(<Page />);
      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');
      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() =>
        expect(global.fetch).toHaveBeenCalledWith(
          'https://academy.example.com/api/auth/register',
          expect.anything()
        )
      );
    });

    it('asks to wait after too many requests', async () => {
      (global.fetch as jest.Mock).mockResolvedValue({
        ok: false,
        status: 429,
        json: async () => ({}),
      });
      render(<SignupPage />);
      await userEvent.type(screen.getByLabelText(/email address/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'SecurePass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'SecurePass123!');
      await userEvent.click(screen.getByRole('button', { name: /create account/i }));
      expect(
        await screen.findByText('Too many requests. Please try again in a few seconds.')
      ).toBeInTheDocument();
    });

    it('says that the server cannot be reached', async () => {
      (global.fetch as jest.Mock).mockRejectedValue(new TypeError('Failed to fetch'));
      render(<SignupPage />);
      await userEvent.type(screen.getByLabelText(/email address/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'SecurePass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'SecurePass123!');
      await userEvent.click(screen.getByRole('button', { name: /create account/i }));
      expect(await screen.findByRole('alert')).toHaveTextContent('The service cannot be reached.');
    });

    it('shows error when email already exists (409)', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
        status: 409,
        json: async () => ({ detail: 'A user with this email already exists' }),
      });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'existing@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByText(/already exists/i)).toBeInTheDocument();
      });
    });

    it('shows error on server error', async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
        status: 500,
        json: async () => ({ detail: 'Internal server error' }),
      });

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      await waitFor(() => {
        expect(screen.getByRole('alert')).toBeInTheDocument();
      });
    });

    it('shows loading state while submitting', async () => {
      (global.fetch as jest.Mock).mockImplementation(
        () => new Promise((resolve) => setTimeout(resolve, 100))
      );

      render(<SignupPage />);

      await userEvent.type(screen.getByLabelText(/email/i), 'test@example.com');
      await userEvent.type(screen.getByLabelText(/^password$/i), 'ValidPass123!');
      await userEvent.type(screen.getByLabelText(/confirm password/i), 'ValidPass123!');

      fireEvent.click(screen.getByRole('button', { name: /create account/i }));

      expect(screen.getByText(/creating account/i)).toBeInTheDocument();
    });
  });

  describe('Accessibility', () => {
    it('has accessible form labels', () => {
      render(<SignupPage />);

      expect(screen.getByLabelText(/email/i)).toHaveAccessibleName();
      expect(screen.getByLabelText(/^password$/i)).toHaveAccessibleName();
      expect(screen.getByLabelText(/confirm password/i)).toHaveAccessibleName();
    });

    it('has password hint for screen readers', () => {
      render(<SignupPage />);

      const passwordInput = screen.getByLabelText(/^password$/i);
      expect(passwordInput).toHaveAttribute('aria-describedby');
    });
  });
});
