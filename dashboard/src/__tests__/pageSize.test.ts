import { describe, it, expect, beforeEach, vi } from 'vitest';
import { PAGE_SIZES, loadPageSize, savePageSize } from '../pageSize';

describe('page size preference', () => {
  beforeEach(() => { localStorage.clear(); vi.restoreAllMocks(); });

  it('offers 10/20/50/100 and defaults to 10', () => {
    expect(PAGE_SIZES).toEqual([10, 20, 50, 100]);
    expect(loadPageSize('k')).toBe(10);
  });

  it('remembers a choice and ignores anything else', () => {
    savePageSize('k', 50);
    expect(loadPageSize('k')).toBe(50);
    localStorage.setItem('k', '37');
    expect(loadPageSize('k')).toBe(10);
  });

  it('works when storage is unavailable', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('blocked'); });
    expect(() => savePageSize('k', 20)).not.toThrow();
    expect(loadPageSize('k')).toBe(10);
  });
});
