import { authMiddleware } from '@/lib/middleware/auth-guard';

// Next.js 16 looks for a named 'proxy' export
export { authMiddleware as proxy };

// Next.js requires config to be a static object in this file
export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon.ico|icon.svg|public/).*)'],
};