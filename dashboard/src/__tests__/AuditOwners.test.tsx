import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import AuditTrail, { detailsText } from '../AuditTrail';
import Campaigns from '../Campaigns';
import { toCsv, ACCOUNT_CSV } from '../csv';

const ENTRIES = [
  { id: '2026-12-16T03:00:00.000Z#a', at: '2026-12-16T03:00:00.000Z', actor: 'admin@example.org',
    action: 'Archived accounts', target: '600000000002', source: 'dashboard',
    details: { accountIds: ['600000000002'], result: { archived: 1, failed: 0 } } },
  { id: '2026-12-16T02:00:00Z#b', at: '2026-12-16T02:00:00Z', actor: 'daily job', action: 'Archived accounts',
    target: '600000000003', source: 'scheduled', details: { accountIds: ['600000000003'] } },
  { id: '2026-12-01T00:00:00Z#c', at: '2026-12-01T00:00:00Z', actor: 'ann@example.org', action: 'Approved alert type',
    target: 'AWS_ACM_RENEWAL_STATE_CHANGE', source: 'history', details: { fromHistory: true } },
];

beforeEach(() => { mockApiFetch.mockReset(); });

describe('Audit Trail', () => {
  it('formats details in words', () => {
    expect(detailsText(ENTRIES[0].details)).toBe('Accounts: 600000000002; Result: Archived: 1; Failed: 0');
    expect(detailsText({ fromHistory: true })).toBe('');
    expect(detailsText({ digestEnabled: false, deadlineDays: [14, 3] })).toBe('Digest: no; Days: 14, 3');
  });

  it('lists entries with badges, filters, and loads older pages', async () => {
    mockApiFetch.mockResolvedValueOnce({ entries: ENTRIES.slice(0, 2), nextCursor: '2026-12-16T02:00:00Z#b' })
      .mockResolvedValueOnce({ entries: ENTRIES.slice(2), nextCursor: null });
    render(<AuditTrail />);
    expect(await screen.findByText('admin@example.org')).toBeTruthy();
    expect(mockApiFetch.mock.calls[0][0]).toBe('/audit?limit=100');
    expect(screen.getByText('automatic')).toBeTruthy();
    expect(screen.getByText('(2+)')).toBeTruthy();

    fireEvent.click(screen.getByText('Load older'));
    expect(await screen.findByText('from earlier records')).toBeTruthy();
    expect(mockApiFetch.mock.calls[1][0]).toBe('/audit?limit=100&cursor=2026-12-16T02%3A00%3A00Z%23b');
    expect(screen.queryByText('Load older')).toBeNull();

    createWrapper(document.body).findTextFilter()!.findInput().setInputValue('daily');
    await waitFor(() => expect(screen.queryByText('admin@example.org')).toBeNull());
    expect(screen.getByText('daily job')).toBeTruthy();
  });

  it('reloads with a date range', async () => {
    mockApiFetch.mockResolvedValue({ entries: [], nextCursor: null });
    render(<AuditTrail />);
    expect(await screen.findByText('No changes recorded')).toBeTruthy();
    createWrapper(document.body).findDatePicker()!.setInputValue('2026/12/01');
    await waitFor(() => expect(mockApiFetch.mock.calls.some(c => String(c[0]).includes('since=2026-12-01'))).toBe(true));
  });

  it('shows the error when the trail cannot be read', async () => {
    mockApiFetch.mockRejectedValue(new Error('API 500: {"error":{"code":"SYS_INTERNAL_ERROR","message":"Failed to read the audit trail."}}'));
    render(<AuditTrail />);
    expect(await screen.findByText('Failed to read the audit trail.')).toBeTruthy();
  });
});

describe('By Account owners and routes', () => {
  const ACCOUNTS = [
    { accountId: '600000000001', name: 'payments-prod', description: 'Payments app', owner: 'pat@example.org',
      route: 'ServiceNow: Cloud Team', routeSource: 'account', total: 3, pending: 1, resolved: 2,
      campaigns: 1, campaignsWithPending: 1, nearestDeadline: null },
    { accountId: '600000000002', name: 'sandbox', owner: 'Team Rocket', route: 'Jira: OPS', routeSource: 'default',
      total: 1, pending: 0, resolved: 1, campaigns: 1, campaignsWithPending: 0, nearestDeadline: null },
    { accountId: '600000000003', owner: '', route: '', routeSource: 'none',
      total: 1, pending: 1, resolved: 0, campaigns: 1, campaignsWithPending: 1, nearestDeadline: null },
  ];

  it('shows owner (mail link when an address), description and route', async () => {
    mockApiFetch.mockResolvedValue({ accounts: ACCOUNTS });
    render(<Campaigns campaigns={[]} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
    createWrapper(document.body).findSegmentedControl()!.findSegments()[1].click();
    expect(await screen.findByText('payments-prod (600000000001)')).toBeTruthy();
    expect(screen.getByText('Payments app')).toBeTruthy();
    expect(screen.getByText('pat@example.org').closest('a')!.getAttribute('href')).toBe('mailto:pat@example.org');
    expect(screen.getByText('Team Rocket').closest('a')).toBeNull();
    expect(screen.getByText('ServiceNow: Cloud Team')).toBeTruthy();
    expect(screen.getByText('default route')).toBeTruthy();
    expect(screen.getByText('No account or default route')).toBeTruthy();
  });

  it('adds owner and route columns to the end of the CSV', () => {
    const lines = toCsv(ACCOUNTS as any, ACCOUNT_CSV).replace(/^﻿/, '').split('\r\n');
    expect(lines[0]).toMatch(/^Account ID,Account name,Pending,.*,Days left,Owner,Description,Routes to,Route from$/);
    expect(lines[1].endsWith('pat@example.org,Payments app,ServiceNow: Cloud Team,account mapping')).toBe(true);
    expect(lines[2].endsWith('Team Rocket,,Jira: OPS,default route')).toBe(true);
  });
});
