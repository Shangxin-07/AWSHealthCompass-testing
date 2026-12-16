import React, { useState, useEffect } from 'react';
import Table from '@cloudscape-design/components/table';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Box from '@cloudscape-design/components/box';
import Pagination from '@cloudscape-design/components/pagination';
import SplitPanel from '@cloudscape-design/components/split-panel';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Container from '@cloudscape-design/components/container';
import Tabs from '@cloudscape-design/components/tabs';
import Badge from '@cloudscape-design/components/badge';
import Button from '@cloudscape-design/components/button';
import Select from '@cloudscape-design/components/select';
import { PAGE_SIZES, loadPageSize, savePageSize } from './pageSize';
import { AccountsField, AlertTypeField, FilterTile, HeldBack, Highlight, LONG_TEXT, TypeFilterBar, useTypeFilters, type QuickFilter } from './typeFilters';
import { byDate, byText, useSort } from './useSort';

const isCritical = (c: Campaign) => daysLeft(c.deadline) <= 30 && daysLeft(c.deadline) >= 0;
/** "Show" filter; the summary tiles set it too. */
export const EVENT_QUICK: QuickFilter<Campaign> = {
  label: 'Show',
  options: [
    { value: 'active', label: 'Active' },
    { value: 'critical', label: 'Critical (<30d)' },
    { value: 'pending', label: 'With pending resources' },
    { value: 'ticketed', label: 'Campaigns with tickets' },
    { value: 'heldBack', label: 'Held back by the whitelist' },
    { value: 'archived', label: 'Archived (accounts left the organization)' },
  ],
  test: (c, v) => v === 'active' ? c.status === 'active'
    : v === 'critical' ? isCritical(c)
    : v === 'pending' ? c.totalResources - c.resolvedResources > 0
    : v === 'ticketed' ? c.ticketedResources > 0
    : v === 'heldBack' ? !!c.heldBack
    : v === 'archived' ? !!c.archived : true,
  hidden: 'archived',
};
const EVENT_SORT = {
  title: byText<Campaign>(c => formatTitle(c)),
  service: byText<Campaign>(c => c.service),
  deadline: byDate<Campaign>(c => c.deadline),
};
import SystemStatus from './SystemStatus';
import { accountLabel, TicketLink, ticketsSummary } from './uiHelpers';
import ProgressBar from '@cloudscape-design/components/progress-bar';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Alert from '@cloudscape-design/components/alert';
import Popover from '@cloudscape-design/components/popover';
import type { Campaign, Resource, GroupData, OnboardingConfig, OrphanStatus } from './types';
import { formatTitle, daysLeft, campaignAccounts } from './types';
import { DeadlineText, campaignDone } from './deadline';
import { CAMPAIGN_CSV, downloadCsv } from './csv';
import { apiFetch } from './api';
import { usePlatformLabels } from './PlatformContext';
import { resolvePlatformContext } from './platformResolver';
import CreateTicketsModal from './CreateTicketsModal';

interface Props { campaigns: Campaign[]; config: OnboardingConfig | null; onRefresh: () => void; notify: (t: string, m: string) => void; onNavigate: (page: string) => void; onSync: () => void; onSplitPanelChange: (panel: React.ReactNode) => void; }

/** /breakdown returns `groups` (one per account, with a resolved name);
 *  shape them for the Account Breakdown tab, labelled "name (id)". */
export function groupsToBreakdown(data: any): Record<string, GroupData> {
  if (data && Array.isArray(data.groups)) {
    const out: Record<string, GroupData> = {};
    for (const g of data.groups) {
      const key = g.groupLabel && g.groupLabel !== g.groupKey ? `${g.groupLabel} (${g.groupKey})` : String(g.groupKey);
      out[key] = { total: g.total ?? 0, resolved: g.resolved ?? 0, pending: g.pending ?? 0 };
    }
    return out;
  }
  return (data && data.breakdown) || {};
}

export default function Dashboard({ campaigns, config, onRefresh, notify, onNavigate, onSync, onSplitPanelChange }: Props) {
  const labels = usePlatformLabels();
  const [page, setPage] = useState(1);
  // Same Service / Event / text filters as Alert Approvals and Campaigns.
  const f = useTypeFilters<Campaign>(campaigns, c => [formatTitle(c), c.title, c.deprecatedVersion], EVENT_QUICK, campaignAccounts);
  const sort = useSort(f.items, EVENT_SORT);
  useEffect(() => { setPage(1); }, [f.service, f.kind, f.filter, f.quick, sort.tableProps.sortingColumn?.sortingField, sort.tableProps.sortingDescending]);
  const tile = (v: string) => ({ active: f.quick === v, onClick: () => f.setQuick(f.quick === v ? '' : v) });
  const [selected, setSelected] = useState<Campaign | null>(null);
  const [detail, setDetail] = useState<Campaign | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [resources, setResources] = useState<Resource[] | null>(null);
  const [breakdown, setBreakdown] = useState<Record<string, GroupData> | null>(null);
  const [resourcesLoading, setResourcesLoading] = useState(false);
  const [breakdownLoading, setBreakdownLoading] = useState(false);
  const [resourcesError, setResourcesError] = useState<string | null>(null);
  const [breakdownError, setBreakdownError] = useState<string | null>(null);
  // Resources are paged server-side: nextToken for "Load more", totalCount for the tab label.
  const [resourcesNext, setResourcesNext] = useState<string | null>(null);
  const [resourcesTotal, setResourcesTotal] = useState<number | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // Headline orphan signal is the TICKET count from the sync-backed
  // orphan-status contract, gated by the backend-owned thresholdExceeded boolean.
  const [orphanStatus, setOrphanStatus] = useState<OrphanStatus>({
    orphanCount: 0,
    thresholdExceeded: false,
    threshold: 10,
  });
  const PAGE_SIZE_KEY = 'compass.healthEvents.pageSize';
  const [pageSize, setPageSize] = useState(() => loadPageSize(PAGE_SIZE_KEY));

  useEffect(() => {
    // Read the sync-backed TICKET count (O(1) ConfigTable
    // get_item) — not the ResourcesTable /routing/orphans resource scan. The
    // banner/card gate on the backend thresholdExceeded (>10 tickets),
    // never a hardcoded frontend threshold.
    apiFetch('/config/routing/orphan-status')
      .then((data: OrphanStatus) => setOrphanStatus({
        orphanCount: data.orphanCount ?? 0,
        thresholdExceeded: data.thresholdExceeded ?? false,
        threshold: data.threshold ?? 10,
      }))
      .catch(() => {});
  }, [campaigns]);

  useEffect(() => {
    if (selected && detail) {
      const resourcesTab = (() => {
        if (resourcesLoading) return <StatusIndicator type="loading">Loading resources…</StatusIndicator>;
        if (resourcesError) return <Alert type="error">Failed to load resources. {resourcesError}</Alert>;
        if (!resources || resources.length === 0) return <Box textAlign="center">No resources — this is an account-level event.</Box>;
        return (
          <Table items={resources} columnDefinitions={[
            { id: 'arn', header: 'Resource ARN', cell: (r: Resource) => <Box variant="code">{r.resourceArn}</Box> },
            { id: 'account', header: 'Account', cell: (r: Resource) => accountLabel(r.accountId, r.accountName) },
            { id: 'health', header: 'Health Status', cell: (r: Resource) =>
              r.healthStatus === 'RESOLVED' ? <StatusIndicator type="success">Resolved</StatusIndicator>
              : <StatusIndicator type="pending">Pending</StatusIndicator> },
            { id: 'ticket', header: labels.ticketColumn, cell: (r: Resource) => <TicketLink id={r.ticketId || r.jiraTicketKey} url={r.ticketUrl} /> },
            { id: 'ticketStatus', header: labels.statusColumn, cell: (r: Resource) => r.ticketStatus === 'none' ? '—' : r.jiraStatusName || r.ticketStatus },
          ]} empty={<Box>No resources</Box>}
          footer={resourcesNext ? (
            <Box textAlign="center">
              <SpaceBetween size="xs" direction="horizontal">
                <Box variant="small">Showing {resources.length}{resourcesTotal != null ? ` of ${resourcesTotal}` : ''}</Box>
                <Button onClick={loadMoreResources} loading={loadingMore}>Load more</Button>
              </SpaceBetween>
            </Box>
          ) : undefined} />
        );
      })();

      const breakdownTab = (() => {
        if (breakdownLoading) return <StatusIndicator type="loading">Loading breakdown…</StatusIndicator>;
        if (breakdownError) return <Alert type="error">Failed to load breakdown. {breakdownError}</Alert>;
        if (!breakdown || Object.keys(breakdown).length === 0) return <Box textAlign="center">No breakdown data available.</Box>;
        return (
          <SpaceBetween size="s">
            {Object.entries(breakdown).map(([acct, data]) => (
              <div key={acct}>
                <Box variant="awsui-key-label">{acct}</Box>
                <ProgressBar value={data.total > 0 ? (data.resolved / data.total) * 100 : 0}
                  additionalInfo={`${data.resolved}/${data.total} resolved`} />
              </div>
            ))}
          </SpaceBetween>
        );
      })();

      onSplitPanelChange(
        <SplitPanel header={formatTitle(detail)} closeBehavior="hide">
          <Tabs tabs={[
            { label: 'Event Details', id: 'details', content: (
              <SpaceBetween size="s">
                <ColumnLayout columns={2}>
                  <div><Box variant="awsui-key-label">Service</Box>{detail.service}</div>
                  <div><Box variant="awsui-key-label">Deadline</Box><DeadlineText deadline={detail.deadline} done={campaignDone(detail)} withDate /></div>
                  <div><Box variant="awsui-key-label">Actionability</Box>{detail.actionability}</div>
                  <div><Box variant="awsui-key-label">Scope</Box>{detail.hasResources ? 'Resource-level' : 'Account-level'}</div>
                  <div><Box variant="awsui-key-label">Event ARN</Box><Box variant="code">{detail.eventArn}</Box></div>
                  <AccountsField accounts={campaignAccounts(selected && selected.campaignId === detail.campaignId ? selected : detail)}
                    archived={detail.archivedAccounts ?? selected?.archivedAccounts} />
                  <AlertTypeField t={detail} heldBack={detail.heldBack ?? selected?.heldBack} />
                </ColumnLayout>
                <Box variant="awsui-key-label">Description</Box>
                <Box variant="p">{detail.description}</Box>
                {detail.ticketedResources === 0 && (
                  <Button variant="primary" onClick={() => setShowCreate(true)}>Create Tickets</Button>
                )}
              </SpaceBetween>
            )},
            { label: `Resources${resources ? ` (${resourcesTotal ?? resources.length})` : ''}`, id: 'resources', content: resourcesTab },
            { label: 'Account Breakdown', id: 'breakdown', content: breakdownTab },
          ]} />
        </SplitPanel>
      );
    } else {
      onSplitPanelChange(null);
    }
  }, [selected, detail, resources, breakdown, resourcesLoading, breakdownLoading, resourcesError, breakdownError, resourcesNext, resourcesTotal, loadingMore]);

  const filtered = sort.sorted;
  const paged = filtered.slice((page - 1) * pageSize, page * pageSize);

  const loadDetail = async (c: Campaign) => {
    setSelected(c);
    setResources(null); setBreakdown(null);
    setResourcesNext(null); setResourcesTotal(null);
    setResourcesError(null); setBreakdownError(null);
    setResourcesLoading(true); setBreakdownLoading(true);

    const id = encodeURIComponent(c.campaignId);

    // Fetch campaign detail
    try { setDetail(await apiFetch(`/campaigns/${id}`)); }
    catch { setDetail(c); }

    // Fetch resources (parallel)
    apiFetch(`/campaigns/${id}/resources`)
      .then(data => {
        setResources(data.resources || []);
        setResourcesNext(data.nextToken || null);
        setResourcesTotal(typeof data.totalCount === 'number' ? data.totalCount : null);
      })
      .catch(e => setResourcesError(e.message))
      .finally(() => setResourcesLoading(false));

    // Fetch breakdown (parallel)
    apiFetch(`/campaigns/${id}/breakdown`)
      .then(data => setBreakdown(groupsToBreakdown(data)))
      .catch(e => setBreakdownError(e.message))
      .finally(() => setBreakdownLoading(false));
  };

  const loadMoreResources = async () => {
    if (!selected || !resourcesNext) return;
    setLoadingMore(true);
    try {
      const id = encodeURIComponent(selected.campaignId);
      const data = await apiFetch(`/campaigns/${id}/resources?limit=200&nextToken=${encodeURIComponent(resourcesNext)}`);
      setResources(prev => [...(prev || []), ...(data.resources || [])]);
      setResourcesNext(data.nextToken || null);
    } catch (e: any) { setResourcesError(e.message); }
    finally { setLoadingMore(false); }
  };

  // Tiles count what's shown by default: campaigns of archived accounts are hidden.
  const live = campaigns.filter(c => !c.archived);
  const active = live.filter(c => c.status === 'active').length;
  const critical = live.filter(isCritical).length;
  const pendingRes = live.reduce((s, c) => s + c.totalResources - c.resolvedResources, 0);
  // Campaigns that have at least one ticket (any status), not campaign state.
  const withTickets = live.filter(c => c.ticketedResources > 0).length;

  // Platform-aware setup-alert readiness, driven by the resolved
  // platforms array (not the JIRA-only scalar). For a SNOW-only deployment,
  // readiness keys off the ServiceNow connection/routing signals so a fully
  // configured SNOW-only customer is not perpetually told to "configure JIRA".
  // For JIRA/dual, the legs reduce byte-identical to pre-epic
  // (no-regression).
  const { labelPlatform } = resolvePlatformContext(config);
  const connectionReady =
    labelPlatform === 'servicenow'
      ? config?.servicenow?.validated === true
      : config?.jira?.credentialsConfigured === true;
  const routingReady =
    labelPlatform === 'servicenow'
      // Prefer a discrete SNOW default-group signal if the summary exposes it;
      // otherwise use the platform-neutral accountMappingCount fallback.
      ? !!(config?.routing as any)?.snowAssignmentGroupId ||
        (config?.routing?.accountMappingCount ?? 0) > 0
      : !!config?.routing?.defaultProject;

  return (
    <SpaceBetween size="l">
      <Header variant="h1" actions={<Button onClick={onSync} iconName="refresh">Sync</Button>}>Health Events Dashboard</Header>
      <SystemStatus />

      {config && !connectionReady && (
        <Alert type="warning" action={<Button onClick={() => onNavigate('configuration')}>Go to Configuration</Button>}>
          Setup incomplete — {labels.setupAlert}.
        </Alert>
      )}
      {config && connectionReady && !routingReady && (
        <Alert type="info" action={<Button onClick={() => onNavigate('configuration')}>Configure Routing</Button>}>
          {labels.connectedAlert}
        </Alert>
      )}
      {orphanStatus.thresholdExceeded && (
        <Alert
          type="warning"
          header={`More than ${orphanStatus.threshold} tickets in the default project`}
          action={<Button onClick={() => onNavigate('configuration')}>Add Mappings</Button>}
        >
          {orphanStatus.orphanCount} tickets have been routed to the default project because their AWS accounts aren't mapped to a specific project yet. These events are still routed (they count toward Routing Coverage) — add account mappings to route them to the right teams.
        </Alert>
      )}

      <ColumnLayout columns={4} variant="text-grid">
        <FilterTile label="Active Events" value={active} {...tile('active')} />
        <FilterTile label="Critical (<30d)" value={critical} {...tile('critical')} />
        <FilterTile label="Pending Resources" value={pendingRes} {...tile('pending')} />
        <FilterTile label="Campaigns with Tickets" value={withTickets} {...tile('ticketed')} />
        {orphanStatus.orphanCount > 0 && (
          <Container>
            <Box variant="awsui-key-label" color={orphanStatus.thresholdExceeded ? 'text-status-error' : undefined}>
              <Popover
                dismissButton={false}
                position="top"
                size="medium"
                triggerType="text"
                content="Tickets routed to the default project because their account has no specific mapping. This is not a routing failure — these events are counted as routed in Routing Coverage. Reduce this number by adding account → project mappings in Configuration."
              >
                Default-Project Tickets
              </Popover>
            </Box>
            <Box variant="awsui-value-large">{orphanStatus.orphanCount}</Box>
            <Box fontSize="body-s" color="text-body-secondary">Routed to default — accounts not yet mapped</Box>
          </Container>
        )}
      </ColumnLayout>

      <Table
        header={<Header counter={f.counter} actions={
          <Button iconName="download" disabled={!filtered.length} onClick={() => downloadCsv('health-events', filtered, CAMPAIGN_CSV)}>
            Download CSV</Button>}>Health Events</Header>}
        items={paged}
        wrapLines
        {...sort.tableProps}
        onSelectionChange={({ detail: d }) => d.selectedItems[0] && loadDetail(d.selectedItems[0])}
        selectionType="single"
        selectedItems={selected ? [selected] : []}
        filter={
          <TypeFilterBar f={f} noun="event" placeholder="Filter by event, service or event type" extra={
            <Select
              ariaLabel="Events per page"
              selectedOption={{ value: String(pageSize), label: `${pageSize} per page` }}
              options={PAGE_SIZES.map(n => ({ value: String(n), label: `${n} per page` }))}
              onChange={({ detail: d }) => {
                const n = Number(d.selectedOption.value);
                setPageSize(n); savePageSize(PAGE_SIZE_KEY, n); setPage(1);
              }}
            />} />
        }
        pagination={<Pagination currentPageIndex={page} pagesCount={Math.ceil(filtered.length / pageSize)} onChange={({ detail: d }) => setPage(d.currentPageIndex)} />}
        columnDefinitions={[
          { id: 'title', header: 'Event', sortingField: 'title', minWidth: 260, cell: c => <div style={LONG_TEXT}>
            <Box><Highlight text={formatTitle(c)} terms={f.codeTerms} /> {c.ticketedResources > 0 && <Badge color="blue">Campaign</Badge>} {c.heldBack && <HeldBack t={c} />}</Box>
            {c.eventTypeCode && <Box variant="small" color="text-body-secondary"><Highlight text={c.eventTypeCode} terms={f.codeTerms} /></Box>}
          </div> },
          { id: 'service', header: 'Service', cell: c => <Highlight text={c.service} terms={f.serviceTerms} />, sortingField: 'service' },
          { id: 'type', header: 'Type', cell: c => c.hasResources ? 'Resource-level' : 'Account-level' },
          // Resources (AWS Health) and tickets (ITSM) progress separately: a campaign can be
          // complete in the ITSM while Health still reports its resources pending.
          { id: 'resources', header: 'Resources resolved', cell: c => c.hasResources ? `${c.resolvedResources}/${c.totalResources}` : '—' },
          { id: 'tickets', header: 'Tickets', cell: c => ticketsSummary(c.ticketsClosed ?? c.ticketsClosedResources, c.ticketsCreated ?? c.ticketedResources) },
          { id: 'deadline', header: 'Deadline', cell: c => <DeadlineText deadline={c.deadline} done={campaignDone(c)} />, sortingField: 'deadline' },
          { id: 'actionability', header: 'Action', cell: c => c.actionability === 'ACTION_REQUIRED'
            ? <StatusIndicator type="warning">Required</StatusIndicator>
            : <StatusIndicator type="info">May be required</StatusIndicator> },
        ]}
        empty={f.active ? <Box textAlign="center" color="inherit"><b>No events match these filters</b></Box> : <Box textAlign="center" color="inherit"><b>No events</b><Box padding={{bottom:'s'}}>No Health events ingested yet.</Box><Button onClick={onSync}>Sync Now</Button></Box>}
      />

      {showCreate && detail && (
        <CreateTicketsModal campaign={detail} onDismiss={() => setShowCreate(false)}
          onCreated={() => { setShowCreate(false); onRefresh(); notify('success', 'Tickets created'); }} notify={notify} />
      )}
    </SpaceBetween>
  );
}
