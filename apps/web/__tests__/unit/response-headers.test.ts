/** @jest-environment node */
import { getPathMatch } from 'next/dist/shared/lib/router/utils/path-match';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const config = require('../../next.config.js')('phase-production-build');

type Rule = { source: string; headers: { key: string; value: string }[] };

async function headersOf(path: string): Promise<Record<string, string>> {
  const rules: Rule[] = await config.headers();
  return Object.fromEntries(
    rules
      .filter((rule) => getPathMatch(rule.source)(path))
      .flatMap((rule) => rule.headers.map(({ key, value }) => [key.toLowerCase(), value])),
  );
}

it.each(['/', '/login', '/courses/c1/study', '/api/auth/session'])('protects %s', async (path) => {
  const headers = await headersOf(path);

  expect(headers['content-security-policy']).toBe("frame-ancestors 'self'");
  expect(headers['x-content-type-options']).toBe('nosniff');
  expect(headers).not.toHaveProperty('access-control-allow-origin');
  expect(headers).not.toHaveProperty('access-control-allow-credentials');
});
