// Anyone can craft the callbackUrl parameter, so follow it only within this site.
export function localPath(callbackUrl: string | null): string {
  try {
    const url = new URL(callbackUrl || '/courses', window.location.origin);
    // A path that starts with two slashes would be read as another host.
    if (url.origin === window.location.origin && !url.pathname.startsWith('//')) {
      return url.pathname + url.search + url.hash;
    }
  } catch {
    /* not a URL: use the default page */
  }
  return '/courses';
}

/** The sign-in or sign-up page, which then goes on to the page the visitor asked for. */
export function withCallback(page: string, callbackUrl: string | null): string {
  if (!callbackUrl) return page;
  return `${page}${page.includes('?') ? '&' : '?'}callbackUrl=${encodeURIComponent(callbackUrl)}`;
}
