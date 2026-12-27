/** @jest-environment node */
// eslint-disable-next-line @typescript-eslint/no-require-imports
const configFor = require('../../next.config.js');

const original = process.env.NEXTAUTH_SECRET;
afterEach(() => {
  if (original === undefined) delete process.env.NEXTAUTH_SECRET;
  else process.env.NEXTAUTH_SECRET = original;
});

// The values published in docker-compose.yml and in the two .env.example files.
const PUBLISHED = [
  'CHANGE-ME-INSECURE-DEFAULT',
  'change-me-too-generate-a-random-value',
  'change-me-must-be-at-least-32-chars-long',
];

it.each(['', ...PUBLISHED])('does not start in production with the secret "%s"', (secret) => {
  process.env.NEXTAUTH_SECRET = secret;
  expect(() => configFor('phase-production-server')).toThrow(/set NEXTAUTH_SECRET/i);
});

it('starts in production with its own secret', () => {
  process.env.NEXTAUTH_SECRET = 'k3Vq9-Zt7Lw2_Xb8Nf5Rj1Hc6Yp4Gm0Us';
  expect(() => configFor('phase-production-server')).not.toThrow();
});

it.each(['phase-development-server', 'phase-production-build'])('needs no secret in %s', (phase) => {
  process.env.NEXTAUTH_SECRET = PUBLISHED[0];
  expect(() => configFor(phase)).not.toThrow();
});
