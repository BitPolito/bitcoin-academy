import '@testing-library/jest-dom';
import { act, render, screen } from '@testing-library/react';
import { useSession } from 'next-auth/react';
import { AuthProvider } from '@/components/providers/AuthProvider';

function Page() {
  const { status } = useSession();
  return <p>{status}</p>;
}

test('a return to the tab without a network keeps the user signed in', async () => {
  const session = { user: { id: 'u1' }, expires: '2099-01-01' };
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => session });
  render(<AuthProvider><Page /></AuthProvider>);
  expect(await screen.findByText('authenticated')).toBeInTheDocument();

  jest.spyOn(console, 'error').mockImplementation(() => {});
  (global.fetch as jest.Mock).mockRejectedValue(new TypeError('Failed to fetch'));
  // NextAuth does not ask twice in the same second.
  const now = Date.now();
  jest.spyOn(Date, 'now').mockReturnValue(now + 60_000);
  await act(async () => {
    document.dispatchEvent(new Event('visibilitychange'));
    await new Promise((resolve) => setTimeout(resolve, 20));
  });

  expect(screen.getByText('authenticated')).toBeInTheDocument();
});
