import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
let admin = true;
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
vi.mock('../AuthContext', () => ({ useAuth: () => ({ isAdmin: admin }) }));
import DepartedAccounts from '../DepartedAccounts';
import Dashboard from '../Dashboard';
import Campaigns from '../Campaigns';
import type { Campaign } from '../types';

const GONE = '600000000002', SUSP = '600000000003', OLD = '600000000009', LIVE = '600000000001';
const PREVIEW = {
  orgAvailable: true, orgAccounts: 400, autoCap: 40,
  departed: [
    { accountId: GONE, name: 'old-sandbox', orgStatus: 'NOT_IN_ORGANIZATION', campaigns: 2, resources: 6 },
    { accountId: SUSP, orgStatus: 'SUSPENDED', campaigns: 1, resources: 1, restored: true },
  ],
  archived: [{ accountId: OLD, name: 'retired-app', archivedAt: '2026-12-15T02:00:00Z', archivedBy: 'daily job',
               reason: 'left-organization', orgStatus: 'NOT_IN_ORGANIZATION', campaigns: 1, resources: 3 }],
};
const AFTER = { ...PREVIEW, departed: [], archived: [...PREVIEW.archived] };

beforeEach(() => { mockApiFetch.mockReset(); admin = true; });

describe('DepartedAccounts card', () => {
  it('lists departed and archived accounts, and archives all (not restored ones) after confirming', async () => {
    mockApiFetch.mockResolvedValueOnce(PREVIEW).mockResolvedValueOnce({ archived: 1 }).mockResolvedValueOnce(AFTER);
    render(<DepartedAccounts />);
    expect(await screen.findByText(`old-sandbox (${GONE})`)).toBeTruthy();
    expect(screen.getByText('Not in organization')).toBeTruthy();
    expect(screen.getByText(/Restored earlier/)).toBeTruthy();
    expect(screen.getByText(`retired-app (${OLD})`)).toBeTruthy();
    expect(screen.getByText('Left the organization: Not in organization')).toBeTruthy();
    expect(screen.getByText('daily job')).toBeTruthy();

    fireEvent.click(screen.getByText('Archive all (1)'));   // the restored account isn't included
    const modal = createWrapper(document.body).findModal()!;
    expect(modal.getElement().textContent).toContain('Their 6 resources will be hidden');
    fireEvent.click(within(modal.findFooter()!.getElement()).getByText('Archive all'));
    expect(await screen.findByText('Archived 1 account.')).toBeTruthy();
    expect(mockApiFetch.mock.calls[1][0]).toBe('/accounts/archive');
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual({ all: true });
    expect(mockApiFetch.mock.calls[2][0]).toBe('/accounts/departed');
  });

  it('archives and restores one account', async () => {
    mockApiFetch.mockResolvedValue(PREVIEW);
    render(<DepartedAccounts />);
    await screen.findByText(`old-sandbox (${GONE})`);
    fireEvent.click(screen.getByLabelText(`Archive ${GONE}`));
    await waitFor(() => expect(mockApiFetch.mock.calls[1][0]).toBe('/accounts/archive'));
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual({ accountIds: [GONE] });
    fireEvent.click(await screen.findByLabelText(`Restore ${OLD}`));
    await waitFor(() => expect(mockApiFetch.mock.calls.some(c => c[0] === '/accounts/restore')).toBe(true));
    const call = mockApiFetch.mock.calls.find(c => c[0] === '/accounts/restore')!;
    expect(JSON.parse(call[1].body)).toEqual({ accountIds: [OLD] });
  });

  it('is read-only for viewers, and explains when Organizations is unavailable', async () => {
    admin = false;
    mockApiFetch.mockResolvedValueOnce({ ...PREVIEW, orgAvailable: false, departed: [] });
    render(<DepartedAccounts />);
    expect(await screen.findByText(/can't be listed from this account/)).toBeTruthy();
    expect(screen.queryByText(/Archive all \(/)).toBeNull();
    expect(screen.queryByLabelText(`Restore ${OLD}`)).toBeNull();
    expect(screen.getByText(/Only administrators/)).toBeTruthy();
  });
});

const c = (id: string, extra: Partial<Campaign> = {}): Campaign => ({
  campaignId: id, eventArn: id, title: id, service: 'ACM', eventTypeCode: 'AWS_ACM_RENEWAL_STATE_CHANGE',
  description: '', deadline: '2027-06-01T00:00:00Z', hasResources: true, status: 'active',
  totalResources: 3, ticketedResources: 0, resolvedResources: 0, ...extra,
} as Campaign);
const EVENTS = [
  c('live', { accounts: [LIVE], archivedAccounts: [GONE] }),
  c('gone', { accounts: [], archivedAccounts: [GONE], archived: true, affectedAccount: GONE }),
];
const rows = () => createWrapper(document.body).findTable()!.findRows().length;
const select = (label: string) => createWrapper(document.body).findAllFormFields()
  .find(x => x.findLabel()?.getElement().textContent === label)!.findControl()!.findSelect()!;

describe('archived campaigns', () => {
  beforeEach(() => mockApiFetch.mockResolvedValue({ accounts: [] }));

  it('Health Events hides them by default and shows them with Show: Archived', async () => {
    render(<Dashboard campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()}
      onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(1));
    select('Show').openDropdown();
    select('Show').selectOptionByValue('archived');
    await waitFor(() => expect(rows()).toBe(1));
    expect(screen.getAllByText('gone').length).toBeGreaterThan(0);
  });

  it('Campaigns hides them by default', async () => {
    render(<Campaigns campaigns={EVENTS} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(rows()).toBe(1));
  });
});
