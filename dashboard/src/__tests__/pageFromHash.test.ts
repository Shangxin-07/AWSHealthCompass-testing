import { describe, it, expect } from 'vitest';
import { pageFromHash } from '../App';

describe('pageFromHash', () => {
  it('reads the page from the URL, ignoring view state; unknown pages go to the dashboard', () => {
    window.history.replaceState(null, '', '/#/alert-approvals?show=pending');
    expect(pageFromHash()).toBe('alert-approvals');
    window.history.replaceState(null, '', '/#/campaigns');
    expect(pageFromHash()).toBe('campaigns');
    window.history.replaceState(null, '', '/#/nope');
    expect(pageFromHash()).toBe('dashboard');
    window.history.replaceState(null, '', '/');
    expect(pageFromHash()).toBe('dashboard');
  });
});
