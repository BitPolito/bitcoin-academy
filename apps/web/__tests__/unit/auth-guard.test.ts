/** @jest-environment node */
/** Which pages need a session, and where a signed-out visitor is sent. */
import { NextRequest } from 'next/server';
import { getToken } from 'next-auth/jwt';

import { config, proxy } from '@/proxy';

jest.mock('next-auth/jwt', () => ({ getToken: jest.fn() }));
const mockGetToken = getToken as jest.Mock;

const visit = (path: string) => proxy(new NextRequest(`http://localhost:3000${path}`));

beforeEach(() => mockGetToken.mockReset().mockResolvedValue(null));

it.each(['/', '/courses', '/courses/c1/study', '/dashboard', '/loginx', '/api/other'])(
  'sends a signed-out visitor from %s to the login page',
  async (path) => {
    const location = new URL((await visit(path)).headers.get('location')!);
    expect(location.pathname).toBe('/login');
    expect(location.searchParams.get('callbackUrl')).toBe(path);
  }
);

it('keeps the query of the requested page, so a cited page opens after login', async () => {
  const path = '/courses/c1/documents/d1/preview?page=5';
  const location = new URL((await visit(path)).headers.get('location')!);
  expect(location.searchParams.get('callbackUrl')).toBe(path);
});

it.each(['/login', '/signup', '/forgot-password', '/reset-password', '/api/auth/session', '/_next/webpack-hmr'])(
  'lets a signed-out visitor open %s',
  async (path) => {
    expect((await visit(path)).headers.get('location')).toBeNull();
  }
);

it('lets a signed-in user through', async () => {
  mockGetToken.mockResolvedValue({ sub: 'u1' });
  expect((await visit('/courses')).headers.get('location')).toBeNull();
});

it('runs on pages but not on static assets', () => {
  const matcher = new RegExp(`^${config.matcher[0]}$`);
  expect(matcher.test('/courses/c1')).toBe(true);
  expect(matcher.test('/_next/static/chunk.js')).toBe(false);
  expect(matcher.test('/icon.svg')).toBe(false);
  expect(matcher.test('/favicon.ico')).toBe(false);
});
