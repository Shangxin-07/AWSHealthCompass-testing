import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import AppLayout from '@cloudscape-design/components/app-layout';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import Dashboard from '../Dashboard';
import Campaigns from '../Campaigns';
import AlertApprovals, { type AlertType } from '../AlertApprovals';
import { accountsSummary, typeHref } from '../typeFilters';
import { campaignAccounts, type Campaign } from '../types';

const A = '600000000001', B = '600000000003', C = '600000000007';
const c = (id: string, service: string, code: string, extra: Partial<Campaign> = {}): Campaign => ({
  campaignId: id, eventArn: id, title: code, service, eventTypeCode: code, description: '',
  deadline: '2027-06-01T00:00:00Z', hasResources: true, status: 'active',
  totalResources: 3, ticketedResources: 0, resolvedResources: 0, ...extra,
} as Campaign);
const EVENTS = [
  c('acm', 'ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE', { accounts: [A, B], accountNames: { A: 'x', [A]: 'lt-finance-prod', [B]: 'lt-research-hpc' } }),
  c('rds', 'RDS', 'AWS_RDS_ENGINE_UPGRADE', { heldBack: true, accounts: [B], accountNames: { [B]: 'lt-research-hpc' } }),
  c('ec2', 'EC2', 'AWS_EC2_PLANNED_LIFECYCLE_EVENT', { affectedAccount: C }),   // legacy: no accounts list
];

const table = () => createWrapper(document.body).findTable()!;
const rows = () => table().findRows().length;
const select = (label: string) => createWrapper(document.body).findAllFormFields()
  .find(x => x.findLabel()?.getElement().textContent === label)!.findControl()!.findSelect()!;

beforeEach(() => { mockApiFetch.mockReset(); mockApiFetch.mockResolvedValue({ accounts: [] }); localStorage.clear(); });

describe('helpers', () => {
  it('links to a page filtered to one alert type', () => {
    expect(typeHref('alert-approvals', EVENTS[1])).toBe('#/alert-approvals?service=RDS&event=ENGINE_UPGRADE');
    expect(typeHref('dashboard', EVENTS[0])).toBe('#/dashboard?service=ACM&event=RENEWAL_STATE_CHANGE');
  });
  it('lists accounts with names, falling back to affectedAccount', () => {
    expect(campaignAccounts(EVENTS[2])).toEqual([{ id: C, name: undefined }]);
    expect(accountsSummary(campaignAccounts(EVENTS[0]))).toBe(`lt-finance-prod (${A}), lt-research-hpc (${B})`);
    expect(accountsSummary([1, 2, 3, 4, 5].map(i => ({ id: `${i}` })))).toBe('1, 2, 3 +2 more');
    expect(accountsSummary([])).toBe('—');
  });
});

describe('held back', () => {
  it('Health Events shows a Held back badge linking to Alert Approvals, and can filter to them', async () => {
    render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
      onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(3));
    const badges = screen.getAllByText('Held back');
    expect(badges.length).toBe(1);
    expect(badges[0].closest('a')!.getAttribute('href')).toBe('#/alert-approvals?service=RDS&event=ENGINE_UPGRADE');

    select('Show').openDropdown();
    select('Show').selectOptionByValue('heldBack');
    await waitFor(() => expect(rows()).toBe(1));
  });

  it('the campaign detail links its alert type to Alert Approvals and lists its accounts', async () => {
    mockApiFetch.mockImplementation((path: string) =>
      Promise.resolve(path.startsWith('/campaigns/') ? { ...EVENTS[1], accounts: undefined } : {}));
    const panels: React.ReactNode[] = [];
    render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
      onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={p => { if (p) panels.push(p); }} />);
    await waitFor(() => expect(rows()).toBe(3));
    table().findRowSelectionArea(2)!.click();
    await waitFor(() => expect(panels.length).toBeGreaterThan(0));
    render(<AppLayout splitPanel={panels[panels.length - 1]} splitPanelOpen content={null} navigationHide toolsHide />);
    const link = await screen.findByText('Approve in Alert Approvals');
    expect(link.closest('a')!.getAttribute('href')).toBe('#/alert-approvals?service=RDS&event=ENGINE_UPGRADE');
    expect(screen.getByText(`lt-research-hpc (${B})`)).toBeTruthy();   // from the list row, not the detail
  });
});

describe('account filter', () => {
  it('filters Campaigns to one account, by name, and keeps it in the URL', async () => {
    render(<Campaigns campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(3));
    const acct = select('Account');
    acct.openDropdown();
    const labels = acct.findDropdown().findOptions().map(o => o.findLabel().getElement().textContent);
    expect(labels).toEqual(['All', `lt-finance-prod (${A})`, `lt-research-hpc (${B})`, C]);   // named first
    acct.selectOptionByValue(B);
    await waitFor(() => expect(rows()).toBe(2));     // ACM + RDS
    expect(window.location.hash).toMatch(new RegExp(`account=${B}`));
    expect(screen.getByText('(2 of 3)')).toBeTruthy();
  });

  it('restores an account from a shared link', async () => {
    window.history.replaceState(null, '', `/#/dashboard?account=${C}`);
    render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
      onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(1));     // the legacy EC2 campaign via affectedAccount
  });
});

describe('Alert Approvals', () => {
  it('links each alert type to its events on Health Events', async () => {
    const t: AlertType = {
      eventTypeCode: 'AWS_RDS_ENGINE_UPGRADE', eventTypeCategory: 'scheduledChange', service: 'RDS',
      campaigns: 1, heldBack: 1, accounts: 1, resources: 1, ticketableAccounts: 0, lastSeen: '',
      approved: false, approval: null, approvedByOtherRule: false, revoked: null,
    };
    mockApiFetch.mockResolvedValue({ whitelistEnabled: true, mode: 'custom', rulesUsed: 0, ruleLimit: 100, types: [t] });
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    const link = await screen.findByText('View events');
    expect(link.closest('a')!.getAttribute('href')).toBe('#/dashboard?service=RDS&event=ENGINE_UPGRADE');
  });
});
