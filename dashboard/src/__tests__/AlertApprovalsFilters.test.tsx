import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import AlertApprovals, { eventKind, humanise, matchRanges, AlertType } from '../AlertApprovals';

const t = (code: string, service: string, category = 'scheduledChange'): AlertType => ({
  eventTypeCode: code, eventTypeCategory: category, service,
  campaigns: 1, heldBack: 1, accounts: 1, resources: 1, ticketableAccounts: 0, lastSeen: '',
  approved: false, approval: null, approvedByOtherRule: false, revoked: null,
});
const TYPES = [
  t('AWS_ACM_RENEWAL_STATE_CHANGE', 'ACM'),
  t('AWS_ACM_PLANNED_LIFECYCLE_EVENT', 'ACM'),
  t('AWS_LAMBDA_PLANNED_LIFECYCLE_EVENT', 'LAMBDA'),
  t('AWS_ELASTICACHE_UPDATE_AVAILABLE', 'ELASTICACHE', 'accountNotification'),
];
const list = { whitelistEnabled: true, mode: 'custom', rulesUsed: 0, ruleLimit: 100, types: TYPES };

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

describe('alert type helpers', () => {
  it('takes the event part of the code', () => {
    expect(eventKind(TYPES[0])).toBe('RENEWAL_STATE_CHANGE');
    expect(eventKind(TYPES[3])).toBe('UPDATE_AVAILABLE');
    expect(eventKind({ eventTypeCode: 'AWS_OTHER_THING', service: 'X' })).toBe('OTHER_THING');
    expect(humanise('PLANNED_LIFECYCLE_EVENT')).toBe('Planned lifecycle event');
  });

  it('merges overlapping, case-insensitive matches', () => {
    expect(matchRanges('AWS_ACM_PLANNED', ['acm'])).toEqual([[4, 7]]);
    expect(matchRanges('AWS_ACM_PLANNED', ['ACM_P', 'PLANNED'])).toEqual([[4, 15]]);
    expect(matchRanges('abc', ['', 'z'])).toEqual([]);
  });
});

describe('AlertApprovals filters', () => {
  beforeEach(() => { mockApiFetch.mockReset(); mockApiFetch.mockResolvedValue(list); });

  const rows = () => createWrapper(document.body).findTable()!.findRows().length;

  it('shows everything by default, then filters by service and event', async () => {
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    await screen.findByText('Alert types');
    await waitFor(() => expect(rows()).toBe(4));

    const [svc, evt] = [svcSel(), evtSel()];

    svc.openDropdown();
    svc.selectOptionByValue('ACM');
    await waitFor(() => expect(rows()).toBe(2));

    // Event choices follow the service: only ACM's two events (+ All).
    evt.openDropdown();
    expect(evt.findDropdown().findOptions().length).toBe(3);
    evt.selectOptionByValue('PLANNED_LIFECYCLE_EVENT');
    await waitFor(() => expect(rows()).toBe(1));

    // The selection is highlighted in the row.
    const marks = Array.from(document.querySelectorAll('mark')).map(m => m.textContent);
    expect(marks).toContain('PLANNED_LIFECYCLE_EVENT');
    expect(marks).toContain('ACM');
    // The chosen service is highlighted in the code as well as the service line.
    expect(marks.filter(m => m === 'ACM').length).toBe(2);
    expect(screen.getByText('(1 of 4)')).toBeTruthy();

    fireEvent.click(screen.getByText('Clear filters'));
    await waitFor(() => expect(rows()).toBe(4));
    expect(document.querySelectorAll('mark').length).toBe(0);
  });

  it('event filter works across services and keeps the text filter', async () => {
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(4));
    const evt = evtSel();
    evt.openDropdown();
    evt.selectOptionByValue('PLANNED_LIFECYCLE_EVENT');
    await waitFor(() => expect(rows()).toBe(2));            // ACM + LAMBDA

    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('lambda');
    await waitFor(() => expect(rows()).toBe(1));
    const marks = Array.from(document.querySelectorAll('mark')).map(m => m.textContent);
    expect(marks).toContain('LAMBDA');
  });

  it('drops an event choice the new service does not have', async () => {
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(4));
    const [svc, evt] = [svcSel(), evtSel()];
    evt.openDropdown();
    evt.selectOptionByValue('RENEWAL_STATE_CHANGE');
    await waitFor(() => expect(rows()).toBe(1));
    svc.openDropdown();
    svc.selectOptionByValue('LAMBDA');
    await waitFor(() => expect(rows()).toBe(1));            // LAMBDA's one type, event reset to All
    expect(evt.findTrigger().getElement().textContent).toMatch(/All/);
  });
});
