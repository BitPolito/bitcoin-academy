const { PHASE_PRODUCTION_SERVER } = require('next/constants');

if (process.env.NODE_ENV === 'production' && !process.env.NEXT_PUBLIC_API_BASE_URL) {
  throw new Error('NEXT_PUBLIC_API_BASE_URL must be set for production builds');
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // transpilePackages: needed by webpack (next build) for ESM-only react-markdown deps.
  // Turbopack (next dev --turbopack) handles ESM natively and ignores this list.
  transpilePackages: [
    'react-markdown',
    'unified',
    'bail',
    'is-plain-obj',
    'trough',
    'vfile',
    'vfile-message',
    'unist-util-stringify-position',
    'unist-util-is',
    'unist-util-visit',
    'unist-util-visit-parents',
    'unist-util-position',
    'unist-util-generated',
    'unist-builder',
    'mdast-util-from-markdown',
    'mdast-util-to-string',
    'mdast-util-to-hast',
    'mdast-util-definitions',
    'micromark',
    'micromark-core-commonmark',
    'micromark-factory-destination',
    'micromark-factory-label',
    'micromark-factory-space',
    'micromark-factory-title',
    'micromark-factory-whitespace',
    'micromark-util-character',
    'micromark-util-chunked',
    'micromark-util-classify-character',
    'micromark-util-combine-extensions',
    'micromark-util-decode-numeric-character-reference',
    'micromark-util-decode-string',
    'micromark-util-encode',
    'micromark-util-html-tag-name',
    'micromark-util-normalize-identifier',
    'micromark-util-resolve-all',
    'micromark-util-sanitize-uri',
    'micromark-util-subtokenize',
    'micromark-util-symbol',
    'micromark-util-types',
    'remark-parse',
    'remark-rehype',
    'hast-util-whitespace',
    'property-information',
    'space-separated-tokens',
    'comma-separated-tokens',
    'decode-named-character-reference',
    'character-entities',
    // Added with remark-gfm: GFM tables, strikethrough, task lists and
    // footnotes pull in their own ESM-only chain. next/jest derives Jest's
    // transformIgnorePatterns from this list, so anything missing here fails
    // the test run with "Cannot use import statement outside a module".
    'ccount',
    'longest-streak',
    'markdown-table',
    'mdast-util-find-and-replace',
    'mdast-util-gfm',
    'mdast-util-gfm-autolink-literal',
    'mdast-util-gfm-footnote',
    'mdast-util-gfm-strikethrough',
    'mdast-util-gfm-table',
    'mdast-util-gfm-task-list-item',
    'mdast-util-phrasing',
    'mdast-util-to-markdown',
    'micromark-extension-gfm',
    'micromark-extension-gfm-autolink-literal',
    'micromark-extension-gfm-footnote',
    'micromark-extension-gfm-strikethrough',
    'micromark-extension-gfm-table',
    'micromark-extension-gfm-tagfilter',
    'micromark-extension-gfm-task-list-item',
    'remark-gfm',
    'zwitch',
    'devlop',
    'estree-util-is-identifier-name',
    'hast-util-to-jsx-runtime',
    'html-url-attributes',
    'micromark-util-edit-map',
    'trim-lines',
    // Nested under mdast-util-find-and-replace as an ESM-only v5.
    'escape-string-regexp',
  ],
  env: {
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL || 'http://localhost:8000/api',
  },
  headers: async () => [
    {
      source: '/:path*',
      headers: [
        // No other site can show these pages in a frame.
        { key: 'Content-Security-Policy', value: "frame-ancestors 'self'" },
        { key: 'X-Content-Type-Options', value: 'nosniff' },
      ],
    },
  ],
};

module.exports = (phase) => {
  const secret = process.env.NEXTAUTH_SECRET;
  if (phase === PHASE_PRODUCTION_SERVER && (!secret || /change-me/i.test(secret))) {
    throw new Error(
      'Set NEXTAUTH_SECRET to a random value of your own (openssl rand -base64 32), with Docker Compose in the root .env: it is missing or a published example value.',
    );
  }
  return nextConfig;
};
