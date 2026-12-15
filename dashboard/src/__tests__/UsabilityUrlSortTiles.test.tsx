import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import Dashboard from '../Dashboard';
import Campaigns from '../Campaigns';
import AlertApprovals, { type AlertType } from '../AlertApprovals';
import { navigateTo, parseHash, setHashParams } from '../hashRoute';
import type { Campaign } from '../types';

const inDays = (n: number) => new Date(Date.now() + n * 86400_000).toISOString();
const c = (id: string, service: string, code: string, days: number, extra: Partial<Campaign> = {}): Campaign => ({
  campaignId: id, eventArn: id, title: code, service, eventTypeCode: code, description: '',
  deadline: inDays(days), hasResources: true, status: 'active',
  totalResources: 3, ticketedResources: 0, resolvedResources: 0, ...extra,
} as Campaign);
const EVENTS = [
  c('b', 'EC2', 'AWS_EC2_B_EVENT', 90),
  c('a', 'ACM', 'AWS_ACM_A_EVENT', 10, { ticketedResources: 3 }),
  c('c', 'RDS', 'AWS_RDS_C_EVENT', 200, { resolvedResources: 3 }),
];

const table = () => createWrapper(document.body).findTable()!;
const firstColumn = () => table().findRows().map((_, i) =>
  table().findBodyCell(i + 1, 2)!.getElement().textContent);   // col 1 is the selection radio

function renderEvents() {
  render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
    onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
}

beforeEach(() => { mockApiFetch.mockReset(); mockApiFetch.mockResolvedValue({}); localStorage.clear(); });

describe('hashRoute', () => {
  it('parses, merges view state and navigates', () => {
    window.history.replaceState(null, '', '/#/campaigns?service=ACM');
    expect(parseHash().page).toBe('campaigns');
    expect(parseHash().params.get('service')).toBe('ACM');
    setHashParams({ q: 'x y', service: '' });
    expect(window.location.hash).toBe('#/campaigns?q=x+y');
    navigateTo('alert-approvals');
    expect(window.location.hash).toBe('#/alert-approvals');
  });
});

describe('sorting', () => {
  it('sorts Health Events by deadline and remembers it in the URL', async () => {
    renderEvents();
    await waitFor(() => expect(table().findRows().length).toBe(3));
    const deadlineHeader = table().findColumnSortingArea(7)!;     // radio, Event, Service, Type, Resources, Tickets, Deadline
    deadlineHeader.click();
    await waitFor(() => expect(firstColumn()[0]).toMatch(/ACM/));    // soonest first
    expect(window.location.hash).toMatch(/sort=deadline/);
    deadlineHeader.click();
    await waitFor(() => expect(firstColumn()[0]).toMatch(/RDS/));    // latest first
    expect(window.location.hash).toMatch(/desc=1/);
  });
});

describe('filters in the URL', () => {
  it('restores filters from a shared link', async () => {
    window.history.replaceState(null, '', '/#/dashboard?service=ACM');
    renderEvents();
    await waitFor(() => expect(table().findRows().length).toBe(1));
    expect(screen.getByText('(1 of 3)')).toBeTruthy();
  });

  it('writes filter changes to the URL', async () => {
    window.history.replaceState(null, '', '/#/dashboard');
    renderEvents();
    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('rds');
    await waitFor(() => expect(window.location.hash).toBe('#/dashboard?q=rds'));
  });
});

describe('summary tiles', () => {
  it('Health Events tiles filter the table and toggle off', async () => {
    renderEvents();
    const critical = screen.getByText('Critical (<30d)').closest('[role="button"]')! as HTMLElement;
    fireEvent.click(critical);
    await waitFor(() => expect(table().findRows().length).toBe(1));   // ACM, 10 days
    expect(critical.getAttribute('aria-pressed')).toBe('true');
    expect(window.location.hash).toMatch(/show=critical/);
    fireEvent.click(critical);
    await waitFor(() => expect(table().findRows().length).toBe(3));

    fireEvent.click(screen.getByText('Pending Resources').closest('[role="button"]')!);
    await waitFor(() => expect(table().findRows().length).toBe(2));   // RDS fully resolved
  });

  it('Campaigns tiles filter and switch back to the Campaigns view', async () => {
    mockApiFetch.mockResolvedValue({ accounts: [] });
    render(<Campaigns campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
    fireEvent.click(screen.getByText('By Account'));
    fireEvent.click(screen.getByText('At Risk (<30d)').closest('[role="button"]')!);
    await waitFor(() => expect(table().findRows().length).toBe(1));
    expect(screen.getByText('(1 of 3)')).toBeTruthy();
    fireEvent.click(screen.getByText('Active Campaigns').closest('[role="button"]')!);
    await waitFor(() => expect(table().findRows().length).toBe(3));
  });
});

describe('Alert Approvals Status filter', () => {
  const t = (code: string, extra: Partial<AlertType>): AlertType => ({
    eventTypeCode: code, eventTypeCategory: 'scheduledChange', service: 'EC2',
    campaigns: 1, heldBack: 1, accounts: 1, resources: 1, ticketableAccounts: 0, lastSeen: '',
    approved: false, approval: null, approvedByOtherRule: false, revoked: null, ...extra,
  });
  it('shows only the chosen status', async () => {
    mockApiFetch.mockResolvedValue({ whitelistEnabled: true, mode: 'custom', rulesUsed: 1, ruleLimit: 100, types: [
      t('AWS_EC2_A', {}), t('AWS_EC2_B', {}),
      t('AWS_EC2_C', { approved: true, approval: { ruleId: 'r', approvedBy: 'x@y', approvedAt: '' } }),
      t('AWS_EC2_D', { revoked: { revokedBy: 'x@y', revokedAt: '' } }),
    ] });
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    await waitFor(() => expect(table().findRows().length).toBe(4));
    const ff = createWrapper(document.body).findAllFormFields().find(x => x.findLabel()?.getElement().textContent === 'Status')!;
    const status = ff.findControl()!.findSelect()!;
    status.openDropdown();
    status.selectOptionByValue('pending');
    await waitFor(() => expect(table().findRows().length).toBe(2));
    status.openDropdown();
    status.selectOptionByValue('revoked');
    await waitFor(() => expect(table().findRows().length).toBe(1));
    expect(window.location.hash).toMatch(/show=revoked/);
  });
});
