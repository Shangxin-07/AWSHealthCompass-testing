import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import AlertApprovals, { type AlertType } from '../AlertApprovals';
import Dashboard from '../Dashboard';
import Campaigns from '../Campaigns';
import { deadlineLevel, DeadlineText, campaignDone } from '../deadline';
import { csvCell, csvFilename, toCsv, CAMPAIGN_CSV } from '../csv';
import type { Campaign } from '../types';

const DAY = 86400000;
const inDays = (n: number) => new Date(Date.now() + n * DAY - 60000).toISOString();

describe('deadline colours', () => {
  it('levels: overdue / under 7 days red / under 30 amber / later none / done never', () => {
    expect(deadlineLevel(inDays(-2))).toBe('overdue');
    expect(deadlineLevel(inDays(3))).toBe('red');
    expect(deadlineLevel(inDays(20))).toBe('amber');
    expect(deadlineLevel(inDays(60))).toBe('none');
    expect(deadlineLevel('')).toBe('none');
    expect(deadlineLevel('not a date')).toBe('none');
    expect(deadlineLevel(inDays(3), true)).toBe('none');
  });

  it('renders the days with the level, and the date when asked', () => {
    const { container, rerender } = render(<DeadlineText deadline={inDays(3)} />);
    expect(container.querySelector('[data-deadline="red"]')!.textContent).toBe('3d');
    rerender(<DeadlineText deadline={inDays(-2)} withDate />);
    const el = container.querySelector('[data-deadline="overdue"]')!;
    expect(el.textContent).toMatch(/\(\dd overdue\)$/);
    expect(el.getAttribute('title')).toBe('Deadline passed');
    rerender(<DeadlineText deadline={null} withDate />);
    expect(container.textContent).toBe('None');
  });

  it('a fully resolved campaign is done', () => {
    expect(campaignDone({ totalResources: 3, resolvedResources: 3 })).toBe(true);
    expect(campaignDone({ totalResources: 3, resolvedResources: 1 })).toBe(false);
    expect(campaignDone({ totalResources: 0, resolvedResources: 0, status: 'closed' })).toBe(true);
  });
});

describe('csv', () => {
  it('quotes commas, quotes and newlines, and defuses formulas', () => {
    expect(csvCell('plain')).toBe('plain');
    expect(csvCell('a,b')).toBe('"a,b"');
    expect(csvCell('say "hi"')).toBe('"say ""hi"""');
    expect(csvCell('two\nlines')).toBe('"two\nlines"');
    expect(csvCell('=HYPERLINK("x")')).toBe(`"'=HYPERLINK(""x"")"`);
    expect(csvCell('+1')).toBe("'+1");
    expect(csvCell('@SUM(A1)')).toBe("'@SUM(A1)");
    expect(csvCell(-3)).toBe('-3');                       // numbers are left alone
    expect(csvCell(null)).toBe('');
    expect(csvCell(' padded')).toBe('" padded"');
  });

  it('builds rows from columns, and a dated filename', () => {
    expect(toCsv([{ a: 1, b: 'x,y' }], [{ header: 'A', value: r => r.a }, { header: 'B', value: r => r.b }]))
      .toBe('A,B\r\n1,"x,y"\r\n');
    expect(csvFilename('campaigns', new Date('2026-12-16T05:00:00Z'))).toBe('compass-campaigns-2026-12-16.csv');
  });

  it('campaign columns include accounts with names and days left', () => {
    const c = { campaignId: 'X', eventArn: 'X', title: 'AWS_ACM_RENEWAL', service: 'ACM', eventTypeCode: 'AWS_ACM_RENEWAL',
      description: '', deadline: inDays(10), hasResources: true, status: 'active', totalResources: 4,
      ticketedResources: 1, resolvedResources: 2, accounts: ['600000000001', '600000000002'],
      accountNames: { '600000000001': 'lt-finance-prod' } } as Campaign;
    const [head, row] = toCsv([c], CAMPAIGN_CSV).split('\r\n');
    const cols = head.split(',');
    const cells = row.split(',');
    expect(cells[cols.indexOf('Accounts')]).toBe('lt-finance-prod (600000000001); 600000000002');
    expect(cells[cols.indexOf('Days left')]).toBe('10');
  });
});

// ---------------------------------------------------------------- bulk approve

const t = (code: string, extra: Partial<AlertType> = {}): AlertType => ({
  eventTypeCode: code, eventTypeCategory: 'scheduledChange', service: code.split('_')[1],
  campaigns: 1, heldBack: 1, accounts: 2, resources: 4, ticketableAccounts: 2, lastSeen: '2026-12-01T00:00:00Z',
  approved: false, approval: null, approvedByOtherRule: false, revoked: null, ...extra,
});
const A = t('AWS_RDS_ENGINE_UPGRADE'), B = t('AWS_EC2_RETIREMENT', { ticketableAccounts: 0 }),
  C = t('AWS_ACM_RENEWAL', { approved: true, approval: { ruleId: 'r', approvedBy: 'x', approvedAt: '' } });
const list = (types: AlertType[], rulesUsed = 0) =>
  ({ whitelistEnabled: true, mode: 'custom', rulesUsed, ruleLimit: 100, types });
const table = () => createWrapper(document.body).findTable()!;
/** The open modal (the page also renders hidden ones). */
const openModal = () => createWrapper(document.body).findAllModals().find(m => m.isVisible())!;

describe('bulk approve', () => {
  beforeEach(() => { mockApiFetch.mockReset(); });

  const route = (types: AlertType[], rulesUsed = 0) => mockApiFetch.mockImplementation(async (path: string, opts?: any) => {
    if (path === '/alerts') return list(types, rulesUsed);
    if (path === '/alerts/approve') return { approved: true };
    if (path === '/alerts/send') return { sent: 1, failed: [] };
    throw new Error(path);
  });

  it('approves the selected types, then sends their recorded campaigns', async () => {
    route([A, B, C]);
    const notify = vi.fn();
    render(<AlertApprovals isAdmin notify={notify} />);
    await screen.findByText('Approve selected (0)');
    // The approved type can't be selected.
    expect(table().findRowSelectionArea(3)!.findCheckbox()!.getElement().querySelector('input')!.disabled).toBe(true);
    table().findRowSelectionArea(1)!.click();
    table().findRowSelectionArea(2)!.click();
    fireEvent.click(screen.getByText('Approve selected (2)'));
    const modal = openModal();
    expect(modal.getElement().textContent).toContain('Approve 2 alert types?');
    expect(modal.getElement().textContent).toContain('about 2 tickets');
    modal.findContent().findCheckbox()!.findNativeInput().click();
    fireEvent.click(within(modal.findFooter()!.getElement()).getByText('Approve and send'));
    await waitFor(() => expect(notify).toHaveBeenCalledWith('success', 'Approved 2 alert types, sent 1 campaign.'));
    const posts = mockApiFetch.mock.calls.filter(c => c[1]?.method === 'POST').map(c => [c[0], JSON.parse(c[1].body).eventTypeCode]);
    // Every approval before any send; B has nothing waiting, so isn't sent.
    expect(posts).toEqual([['/alerts/approve', A.eventTypeCode], ['/alerts/approve', B.eventTypeCode],
                           ['/alerts/send', A.eventTypeCode]]);
    expect(JSON.parse(mockApiFetch.mock.calls.find(c => c[0] === '/alerts/send')![1].body).dryRun).toBe(false);
  });

  it('approves only by default, and reports failures', async () => {
    route([A, B]);
    mockApiFetch.mockImplementation(async (path: string, opts?: any) => {
      if (path === '/alerts') return list([A, B]);
      if (JSON.parse(opts.body).eventTypeCode === B.eventTypeCode) throw new Error('Rule limit reached');
      return { approved: true };
    });
    const notify = vi.fn();
    render(<AlertApprovals isAdmin notify={notify} />);
    await screen.findByText('Approve selected (0)');
    table().findSelectAllTrigger()!.click();
    fireEvent.click(screen.getByText('Approve selected (2)'));
    fireEvent.click(within(openModal().findFooter()!.getElement()).getByText('Approve'));
    await waitFor(() => expect(notify).toHaveBeenCalledWith('warning', expect.stringMatching(/^Approved 1 alert type\. 1 failed: AWS_EC2_RETIREMENT/)));
    expect(mockApiFetch.mock.calls.some(c => c[0] === '/alerts/send')).toBe(false);
  });

  it('blocks more types than approval rules left', async () => {
    route([A, B], 99);
    render(<AlertApprovals isAdmin notify={vi.fn()} />);
    await screen.findByText('Approve selected (0)');
    table().findSelectAllTrigger()!.click();
    fireEvent.click(screen.getByText('Approve selected (2)'));
    expect(await screen.findByText(/Only 1 approval rule left/)).toBeTruthy();
    const ok = within(openModal().findFooter()!.getElement()).getByText('Approve').closest('button')!;
    expect(ok.disabled).toBe(true);
  });

  it('has no selection for viewers', async () => {
    route([A]);
    render(<AlertApprovals isAdmin={false} notify={vi.fn()} />);
    await screen.findByText('AWS_RDS_ENGINE_UPGRADE');
    expect(screen.queryByText(/Approve selected/)).toBeNull();
    expect(table().findRowSelectionArea(1)).toBeNull();
  });
});

// ---------------------------------------------------------------- download buttons

describe('Download CSV', () => {
  let blobs: Blob[] = [];
  beforeEach(() => {
    blobs = [];
    mockApiFetch.mockReset();
    mockApiFetch.mockResolvedValue({ accounts: [{ accountId: '600000000001', name: 'lt-finance-prod', total: 3,
      pending: 1, resolved: 2, campaigns: 1, campaignsWithPending: 1, nearestDeadline: inDays(5) }] });
    (URL as any).createObjectURL = vi.fn((b: Blob) => { blobs.push(b); return 'blob:x'; });
    (URL as any).revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  const camp = (id: string, extra: Partial<Campaign> = {}) => ({
    campaignId: id, eventArn: id, title: id, service: 'ACM', eventTypeCode: 'AWS_ACM_RENEWAL_STATE_CHANGE',
    description: '', deadline: inDays(5), hasResources: true, status: 'active', totalResources: 3,
    ticketedResources: 0, resolvedResources: 0, ...extra,
  } as Campaign);

  it('Health Events downloads the filtered list, coloured deadlines in the table', async () => {
    const events = [camp('soon'), camp('later', { service: 'RDS', eventTypeCode: 'AWS_RDS_X', deadline: inDays(90) })];
    const { container } = render(<Dashboard campaigns={events} config={null} onRefresh={vi.fn()} notify={vi.fn()}
      onNavigate={vi.fn()} onSync={vi.fn()} onSplitPanelChange={vi.fn()} />);
    await waitFor(() => expect(table().findRows().length).toBe(2));
    expect(container.querySelectorAll('[data-deadline="red"]').length).toBe(1);
    fireEvent.click(screen.getByText('Download CSV'));
    const text = await blobs[0].text();
    const bytes = new Uint8Array(await blobs[0].arrayBuffer());
    expect([...bytes.slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);   // UTF-8 BOM for Excel
    expect(text.replace(/^\uFEFF/, '').slice(0, 40)).toBe('Event,Event type,Category,Service,Scope,');
    expect(text.split('\r\n').filter(Boolean).length).toBe(3);   // header + 2
  });

  it('Campaigns → By Account downloads the account rows', async () => {
    render(<Campaigns campaigns={[camp('c1')]} config={null} onRefresh={vi.fn()} notify={vi.fn()} onSplitPanelChange={vi.fn()} />);
    createWrapper(document.body).findSegmentedControl()!.findSegments()[1].click();
    await screen.findByText('lt-finance-prod (600000000001)');
    const buttons = screen.getAllByText('Download CSV');
    fireEvent.click(buttons[buttons.length - 1]);
    const text = await blobs[0].text();
    expect(text).toContain('Account ID,Account name,Pending');
    expect(text).toContain('600000000001,lt-finance-prod,1,2,3,1,1,');
  });
});
