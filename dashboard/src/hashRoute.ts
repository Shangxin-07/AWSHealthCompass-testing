/**
 * Page + view state in the URL hash: #/<page>?service=ACM&event=…&q=…&show=…&sort=…&desc=1
 *
 * Pages are pushed (Back works); filter/sort changes replace the current
 * entry so typing in a filter doesn't flood the history. Links like
 * <Link href="#/alert-approvals"> work too (App listens for hashchange).
 */

export function parseHash(hash: string = window.location.hash): { page: string; params: URLSearchParams } {
  const h = hash.replace(/^#\/?/, '');
  const i = h.indexOf('?');
  const page = decodeURIComponent(i === -1 ? h : h.slice(0, i));
  return { page, params: new URLSearchParams(i === -1 ? '' : h.slice(i + 1)) };
}

function build(page: string, params: URLSearchParams): string {
  const q = params.toString();
  return `#/${page}${q ? `?${q}` : ''}`;
}

/** Go to a page (new history entry), dropping the old page's view state. */
export function navigateTo(page: string): void {
  const target = build(page, new URLSearchParams());
  if (window.location.hash !== target) window.history.pushState(null, '', target);
}

/** Merge view state into the current page's URL; empty values are removed. */
export function setHashParams(updates: Record<string, string | undefined>): void {
  const { page, params } = parseHash();
  for (const [k, v] of Object.entries(updates)) {
    if (v) params.set(k, v); else params.delete(k);
  }
  const target = build(page || 'dashboard', params);
  if (window.location.hash !== target) window.history.replaceState(null, '', target);
}

/** A view-state value from the current URL ('' when absent). */
export function hashParam(key: string): string {
  return parseHash().params.get(key) || '';
}
