/** Page-size choice for long tables, remembered per browser (a convenience only). */
export const PAGE_SIZES = [10, 20, 50, 100];

export function loadPageSize(key: string, fallback = PAGE_SIZES[0]): number {
  try {
    const n = Number(localStorage.getItem(key));
    return PAGE_SIZES.includes(n) ? n : fallback;
  } catch {
    return fallback;
  }
}

export function savePageSize(key: string, n: number): void {
  try { localStorage.setItem(key, String(n)); } catch { /* storage unavailable: just not remembered */ }
}
