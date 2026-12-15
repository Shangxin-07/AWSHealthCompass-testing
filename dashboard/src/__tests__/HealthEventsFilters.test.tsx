import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

vi.mock('../api', () => ({ apiFetch: vi.fn().mockResolvedValue({ count: 0, threshold: 50 }) }));
import Dashboard from '../Dashboard';
import type { Campaign } from '../types';

const c = (id: string, service: string, code: string, extra: Partial<Campaign> = {}): Campaign => ({
  campaignId: id, eventArn: id, title: code, service, eventTypeCode: code, description: '',
  deadline: '2027-06-01T00:00:00Z', hasResources: true, status: 'active',
  totalResources: 3, ticketedResources: 0, resolvedResources: 0, ...extra,
} as Campaign);

// 12 EC2 events (more than one 10-row page) plus a few others.
const EVENTS = [
  ...Array.from({ length: 12 }, (_, i) => c(`ec2-${i}`, 'EC2', 'AWS_EC2_PLANNED_LIFECYCLE_EVENT', { deprecatedVersion: `v${i}` })),
  c('acm', 'ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE'),
  c('rds', 'RDS', 'AWS_RDS_PLANNED_LIFECYCLE_EVENT'),
  c('ec', 'ELASTICACHE', 'AWS_ELASTICACHE_UPDATE_AVAILABLE'),
];

const table = () => createWrapper(document.body).findTable()!;
const rows = () => table().findRows().length;

function renderPage() {
  render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
    onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
}

/** A filter dropdown by its form-field label (pages have several selects). */
const selectByLabel = (label: string) => {
  const w = createWrapper(document.body);
  const ff = w.findAllFormFields().find(x => x.findLabel()?.getElement().textContent === label);
  const s = ff?.findControl()?.findSelect();
  if (s) return s;
  // Unlabelled selects (e.g. page size) by aria-label.
  const el = document.querySelector(`[aria-label^="${label}"]`);
  const sel = w.findAllSelects().find(x => el && x.getElement().contains(el));
  if (!sel) throw new Error(`no select labelled ${label}`);
  return sel;
};
const svcSel = () => selectByLabel('Service');
const evtSel = () => selectByLabel('Event');

describe('Health Events filters', () => {
  beforeEach(() => localStorage.clear());

  it('filters by service and event, highlights, and keeps page size beside the text filter', async () => {
    renderPage();
    await waitFor(() => expect(rows()).toBe(10));                 // first page of 15
    expect(screen.getByText('(15)')).toBeTruthy();
    const [svc, evt, size] = [svcSel(), evtSel(), createWrapper(document.body).findAllSelects().find(x => /per page/.test(x.findTrigger().getElement().textContent || ''))!];
    expect(size.findTrigger().getElement().textContent).toMatch(/10 per page/);

    // Go to page 2, then filter: back to page 1.
    table().findPagination()!.findNextPageButton().click();
    await waitFor(() => expect(rows()).toBe(5));

    svc.openDropdown();
    svc.selectOptionByValue('EC2');
    await waitFor(() => expect(rows()).toBe(10));
    expect(table().findPagination()!.findCurrentPage().getElement().textContent).toBe('1');
    expect(screen.getByText('(12 of 15)')).toBeTruthy();

    // Event across services.
    svc.openDropdown();
    svc.selectOptionByValue('');
    evt.openDropdown();
    evt.selectOptionByValue('PLANNED_LIFECYCLE_EVENT');
    await waitFor(() => expect(screen.getByText('(13 of 15)')).toBeTruthy());   // 12 EC2 + RDS
    const marks = Array.from(document.querySelectorAll('mark')).map(m => m.textContent);
    expect(marks).toContain('PLANNED_LIFECYCLE_EVENT');

    fireEvent.click(screen.getByText('Clear filters'));
    await waitFor(() => expect(screen.getByText('(15)')).toBeTruthy());
  });

  it('text filter searches display titles and says when nothing matches', async () => {
    renderPage();
    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('v11');
    await waitFor(() => expect(rows()).toBe(1));
    expect(Array.from(document.querySelectorAll('mark')).map(m => m.textContent)).toContain('v11');
    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('nothing-like-this');
    expect(await screen.findByText('No events match these filters')).toBeTruthy();
  });
});
