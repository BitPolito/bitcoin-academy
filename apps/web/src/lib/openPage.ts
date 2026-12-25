/**
 * Load a page anew after sign-in. The router may hold the redirect to the sign-in page that it
 * got when it prefetched the link before.
 */
export function openPage(path: string): void {
  window.location.assign(path);
}
