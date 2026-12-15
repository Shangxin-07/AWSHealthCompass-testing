import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

vi.mock('../api', () => ({ apiFetch: vi.fn().mockResolvedValue({ accounts: [] }) }));
import Campaigns from '../Campaigns';
import { matchRanges } from '../typeFilters';
import type { Campaign } from '../types';

const c = (id: string, service: string, code: string, title = code, extra: Partial<Campaign> = {}): Campaign => ({
  campaignId: id, eventArn: id, title, service, eventTypeCode: code, description: '',
  deadline: '2027-06-01T00:00:00Z', hasResources: true, status: 'active',
  totalResources: 3, ticketedResources: 0, resolvedResources: 0, ...extra,
} as Campaign);

const CAMPAIGNS = [
  c('1', 'ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE'),
  c('2', 'ACM', 'AWS_ACM_PLANNED_LIFECYCLE_EVENT'),
  c('3', 'EKS', 'AWS_EKS_PLANNED_LIFECYCLE_EVENT', 'AWS_EKS_PLANNED_LIFECYCLE_EVENT', { deprecatedVersion: '1.29' }),
  c('4', 'ELASTICACHE', 'AWS_ELASTICACHE_UPDATE_AVAILABLE'),
];

// The Campaigns / By Account toggle renders a select too (narrow test viewport): skip it.
const filterSelects = () => createWrapper(document.body).findAllSelects().slice(-2);
const rows = () => createWrapper(document.body).findTable()!.findRows().length;
const marks = () => Array.from(document.querySelectorAll('mark')).map(m => m.textContent);

function renderPage() {
  render(<Campaigns campaigns={CAMPAIGNS} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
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

describe('Campaigns filters', () => {
  it('underscores in a term match spaces in display titles', () => {
    expect(matchRanges('ACM RENEWAL STATE CHANGE', ['RENEWAL_STATE_CHANGE'])).toEqual([[4, 24]]);
  });

  it('shows everything, then filters by service and event with highlights', async () => {
    renderPage();
    await waitFor(() => expect(rows()).toBe(4));
    expect(screen.getByText('(4)')).toBeTruthy();
    const [svc, evt] = [svcSel(), evtSel()];

    svc.openDropdown();
    svc.selectOptionByValue('ACM');
    await waitFor(() => expect(rows()).toBe(2));
    expect(screen.getByText('(2 of 4)')).toBeTruthy();

    evt.openDropdown();
    evt.selectOptionByValue('RENEWAL_STATE_CHANGE');
    await waitFor(() => expect(rows()).toBe(1));
    // Highlighted in the display title (spaces) and the code (underscores).
    expect(marks()).toEqual(expect.arrayContaining(['RENEWAL STATE CHANGE', 'RENEWAL_STATE_CHANGE', 'ACM']));

    fireEvent.click(screen.getByText('Clear filters'));
    await waitFor(() => expect(rows()).toBe(4));
  });

  it('event works across services; text filter matches the display title', async () => {
    renderPage();
    await waitFor(() => expect(rows()).toBe(4));
    const evt = evtSel();
    evt.openDropdown();
    evt.selectOptionByValue('PLANNED_LIFECYCLE_EVENT');
    await waitFor(() => expect(rows()).toBe(2));     // ACM + EKS

    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('1.29');
    await waitFor(() => expect(rows()).toBe(1));     // EKS 1.29 (display title only)
    expect(marks()).toContain('1.29');
  });

  it('says when nothing matches', async () => {
    renderPage();
    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('nothing-like-this');
    expect(await screen.findByText('No campaigns match these filters')).toBeTruthy();
  });
});
