import React, { useState, useEffect } from 'react';
import Table from '@cloudscape-design/components/table';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Box from '@cloudscape-design/components/box';
import Link from '@cloudscape-design/components/link';
import Container from '@cloudscape-design/components/container';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import ProgressBar from '@cloudscape-design/components/progress-bar';
import SplitPanel from '@cloudscape-design/components/split-panel';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import SegmentedControl from '@cloudscape-design/components/segmented-control';
import Button from '@cloudscape-design/components/button';
import type { Campaign, OnboardingConfig } from './types';
import { formatTitle, daysLeft, campaignAccounts } from './types';
import { DeadlineText, campaignDone } from './deadline';
import { ACCOUNT_CSV, CAMPAIGN_CSV, downloadCsv } from './csv';
import { apiFetch } from './api';
import { usePlatformLabels } from './PlatformContext';
import { accountLabel, TicketLink, ticketsSummary } from './uiHelpers';
import { AccountsField, AlertTypeField, FilterTile, HeldBack, Highlight, LONG_TEXT, TypeFilterBar, useTypeFilters, type QuickFilter } from './typeFilters';
import { byDate, byText, useSort } from './useSort';

const atRisk = (c: Campaign) => daysLeft(c.deadline) <= 30 && daysLeft(c.deadline) >= 0;
/** "Show" filter; the summary tiles set it too. */
export const CAMPAIGN_QUICK: QuickFilter<Campaign> = {
  label: 'Show',
  options: [
    { value: 'ticketed', label: 'With tickets' },
    { value: 'closed', label: 'With closed tickets' },
    { value: 'atRisk', label: 'At risk (<30d)' },
    { value: 'heldBack', label: 'Held back by the whitelist' },
    { value: 'archived', label: 'Archived (accounts left the organization)' },
  ],
  test: (c, v) => v === 'ticketed' ? c.ticketedResources > 0
    : v === 'closed' ? (c.ticketsClosedResources || 0) > 0
    : v === 'atRisk' ? atRisk(c)
    : v === 'heldBack' ? !!c.heldBack
    : v === 'archived' ? !!c.archived : true,
  hidden: 'archived',
};
const CAMPAIGN_SORT = {
  title: byText<Campaign>(c => formatTitle(c)),
  service: byText<Campaign>(c => c.service),
  deadline: byDate<Campaign>(c => c.deadline),
};

interface Props { campaigns: Campaign[]; config: OnboardingConfig | null; onRefresh: () => void; notify: (t: string, m: string) => void; onSync?: () => void; onSplitPanelChange: (panel: React.ReactNode) => void; }

export default function Campaigns({ campaigns, config, onRefresh, notify, onSync, onSplitPanelChange }: Props) {
  const labels = usePlatformLabels();
  const [view, setView] = useState('campaigns');
  const [selected, setSelected] = useState<Campaign | null>(null);
  const [detail, setDetail] = useState<Campaign | null>(null);
  // Same Service / Event / text filters as Alert Approvals (Campaigns view).
  const f = useTypeFilters<Campaign>(campaigns, c => [formatTitle(c), c.title, c.deprecatedVersion], CAMPAIGN_QUICK, campaignAccounts);
  const sort = useSort(f.items, CAMPAIGN_SORT);
  const tile = (v: string) => ({ active: f.quick === v, onClick: () => f.setQuick(f.quick === v ? '' : v) });

  const loadDetail = async (c: Campaign) => {
    setSelected(c);
    try { setDetail(await apiFetch(`/campaigns/${encodeURIComponent(c.campaignId)}`)); }
    catch { setDetail(c); }
  };

  useEffect(() => {
    if (selected && detail) {
      onSplitPanelChange(
        <SplitPanel header={formatTitle(detail)} closeBehavior="hide">
          <SpaceBetween size="m">
            <ColumnLayout columns={4}>
              <div><Box variant="awsui-key-label">Service</Box>{detail.service}</div>
              <div><Box variant="awsui-key-label">Deadline</Box><DeadlineText deadline={detail.deadline} done={campaignDone(detail)} withDate /></div>
              <div><Box variant="awsui-key-label">Resources resolved</Box>{detail.totalResources > 0 ? `${detail.resolvedResources}/${detail.totalResources} (${Math.round((detail.resolvedResources / detail.totalResources) * 100)}%)` : '—'}</div>
              <div><Box variant="awsui-key-label">Tickets</Box>{ticketsSummary(detail.ticketsClosed ?? detail.ticketsClosedResources, detail.ticketsCreated ?? detail.ticketedResources)}</div>
              <AccountsField accounts={campaignAccounts(selected && selected.campaignId === detail.campaignId ? selected : detail)}
                archived={detail.archivedAccounts ?? selected?.archivedAccounts} />
              <AlertTypeField t={detail} heldBack={detail.heldBack ?? selected?.heldBack} />
            </ColumnLayout>
            {detail.resources && detail.resources.length > 0 && (
              <Table items={detail.resources} columnDefinitions={[
                { id: 'arn', header: 'Resource', cell: (r: any) => r.resourceArn },
                { id: 'account', header: 'Account', cell: (r: any) => accountLabel(r.accountId, r.accountName) },
                { id: 'health', header: 'Health', cell: (r: any) =>
                  r.healthStatus === 'RESOLVED' ? <StatusIndicator type="success">Resolved</StatusIndicator>
                  : <StatusIndicator type="pending">Pending</StatusIndicator> },
                { id: 'ticket', header: labels.ticketColumn, cell: (r: any) => <TicketLink id={r.ticketId || r.jiraTicketKey} url={r.ticketUrl} /> },
                { id: 'status', header: labels.statusColumn, cell: (r: any) => r.jiraStatusName || r.ticketStatus || '—' },
              ]} />
            )}
            {detail.resourcesTruncated && (
              <Box variant="small">Showing the first {detail.resources?.length ?? 0} of {detail.totalResources} resources.</Box>
            )}
          </SpaceBetween>
        </SplitPanel>
      );
    } else {
      onSplitPanelChange(null);
    }
  }, [selected, detail]);

  // Tiles count what's shown by default: campaigns of archived accounts are hidden.
  const live = campaigns.filter(c => !c.archived);
  const totalTicketed = live.reduce((s, c) => s + c.ticketedResources, 0);
  const totalClosed = live.reduce((s, c) => s + (c.ticketsClosedResources || 0), 0);
  const atRiskCount = live.filter(atRisk).length;

  // Per-account totals across active campaigns, from the per-account stats
  // (the campaign list has no per-account data; using affectedAccount
  // credited a whole org-wide campaign to its first account).
  const [accounts, setAccounts] = useState<any[] | null>(null);
  const [accountsError, setAccountsError] = useState<string | null>(null);
  useEffect(() => {
    if (view !== 'account') return;
    apiFetch('/accounts?scope=active')
      .then((d: any) => { setAccounts(d.accounts || []); setAccountsError(null); })
      .catch((e: any) => setAccountsError(e.message));
  }, [view, campaigns]);

  return (
    <SpaceBetween size="l">
      <Header variant="h1" actions={onSync && <Button onClick={onSync} iconName="refresh">Sync</Button>}>Campaigns</Header>

      <ColumnLayout columns={4} variant="text-grid">
        {/* Tiles filter the Campaigns view (switching to it if needed). */}
        <FilterTile label="Active Campaigns" value={live.length} active={view === 'campaigns' && !f.quick}
          onClick={() => { setView('campaigns'); f.setQuick(''); }} />
        <FilterTile label="Tickets" value={totalTicketed} {...tile('ticketed')}
          onClick={() => { setView('campaigns'); tile('ticketed').onClick(); }} />
        <FilterTile label="Tickets Closed" value={totalClosed} {...tile('closed')}
          onClick={() => { setView('campaigns'); tile('closed').onClick(); }} />
        <FilterTile label="At Risk (<30d)" value={atRiskCount} {...tile('atRisk')}
          onClick={() => { setView('campaigns'); tile('atRisk').onClick(); }} />
      </ColumnLayout>

      <SegmentedControl
        selectedId={view}
        onChange={({ detail: d }) => { setView(d.selectedId); setSelected(null); setDetail(null); }}
        options={[
          { text: 'Campaigns', id: 'campaigns' },
          { text: 'By Account', id: 'account' },
        ]}
      />

      {view === 'campaigns' && (
        <Table
          items={sort.sorted}
          wrapLines
          {...sort.tableProps}
          header={<Header variant="h2" counter={f.counter} actions={
            <Button iconName="download" disabled={!sort.sorted.length} onClick={() => downloadCsv('campaigns', sort.sorted, CAMPAIGN_CSV)}>
              Download CSV</Button>}>Campaigns</Header>}
          filter={<TypeFilterBar f={f} noun="campaign" placeholder="Filter by campaign, service or event type" />}
          onSelectionChange={({ detail: d }) => d.selectedItems[0] && loadDetail(d.selectedItems[0])}
          selectionType="single" selectedItems={selected ? [selected] : []}
          columnDefinitions={[
            { id: 'title', header: 'Campaign', sortingField: 'title', minWidth: 260, cell: c => <div style={LONG_TEXT}>
              <Box><Highlight text={formatTitle(c)} terms={f.codeTerms} /> {c.heldBack && <HeldBack t={c} />}</Box>
              {c.eventTypeCode && <Box variant="small" color="text-body-secondary"><Highlight text={c.eventTypeCode} terms={f.codeTerms} /></Box>}
            </div> },
            { id: 'service', header: 'Service', sortingField: 'service', cell: c => <Highlight text={c.service} terms={f.serviceTerms} /> },
            { id: 'progress', header: 'Resources resolved', cell: c => c.hasResources
              ? <ProgressBar value={c.totalResources > 0 ? (c.resolvedResources / c.totalResources) * 100 : 0}
                  additionalInfo={`${c.resolvedResources}/${c.totalResources}`} />
              : <StatusIndicator type={c.ticketedResources > 0 ? 'success' : 'pending'}>{c.ticketedResources > 0 ? 'Ticketed' : 'Pending'}</StatusIndicator>
            },
            { id: 'tickets', header: 'Tickets', cell: c => ticketsSummary(c.ticketsClosed ?? c.ticketsClosedResources, c.ticketsCreated ?? c.ticketedResources) },
            { id: 'deadline', header: 'Deadline', cell: c => <DeadlineText deadline={c.deadline} done={campaignDone(c)} />, sortingField: 'deadline' },
          ]}
          empty={f.active
            ? <Box textAlign="center"><b>No campaigns match these filters</b></Box>
            : <Box textAlign="center"><b>No campaigns</b><Box>Create tickets from the Health Events dashboard</Box></Box>}
        />
      )}

      {view === 'account' && (
        <Table
          loading={accounts === null && !accountsError}
          loadingText="Loading accounts"
          items={accounts || []}
          header={<Header variant="h2" counter={accounts ? `(${accounts.length})` : undefined} actions={
            <Button iconName="download" disabled={!accounts?.length} onClick={() => downloadCsv('accounts', accounts || [], ACCOUNT_CSV)}>
              Download CSV</Button>}>
            {accountsError ? <StatusIndicator type="error">{accountsError}</StatusIndicator> : 'By Account'}</Header>}
          columnDefinitions={[
            { id: 'acct', header: 'Account', minWidth: 220, cell: (r: any) => (
              <div style={LONG_TEXT}>
                {r.name ? `${r.name} (${r.accountId})` : r.accountId}
                {r.description && <Box variant="small" color="text-body-secondary">{r.description}</Box>}
              </div>) },
            { id: 'owner', header: 'Owner', cell: (r: any) => r.owner
              ? <div style={LONG_TEXT}>{/^[^\s@]+@[^\s@]+$/.test(r.owner) ? <Link href={`mailto:${r.owner}`}>{r.owner}</Link> : r.owner}</div>
              : '—' },
            { id: 'route', header: 'Routes to', cell: (r: any) => r.route
              ? <div style={LONG_TEXT}>{r.route}{r.routeSource === 'default' && <Box variant="small" color="text-body-secondary">default route</Box>}</div>
              : <StatusIndicator type="warning">No account or default route</StatusIndicator> },
            { id: 'pending', header: 'Pending', cell: (r: any) => r.pending },
            { id: 'progress', header: 'Resolved', cell: (r: any) =>
              <ProgressBar value={r.total > 0 ? (r.resolved / r.total) * 100 : 0} additionalInfo={`${r.resolved}/${r.total}`} /> },
            { id: 'campaigns', header: 'Campaigns', cell: (r: any) => r.campaignsWithPending === r.campaigns
              ? r.campaigns : `${r.campaignsWithPending} of ${r.campaigns} with pending` },
            { id: 'deadline', header: 'Nearest Deadline', cell: (r: any) => r.nearestDeadline ? <DeadlineText deadline={r.nearestDeadline} done={!r.pending} /> : '—' },
          ]}
          empty={<Box textAlign="center"><b>No account data</b></Box>}
        />
      )}

    </SpaceBetween>
  );
}
