import React, { useCallback, useEffect, useMemo, useState } from 'react';
import Table from '@cloudscape-design/components/table';
import Header from '@cloudscape-design/components/header';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import SpaceBetween from '@cloudscape-design/components/space-between';
import TextFilter from '@cloudscape-design/components/text-filter';
import DatePicker from '@cloudscape-design/components/date-picker';
import FormField from '@cloudscape-design/components/form-field';
import Alert from '@cloudscape-design/components/alert';
import Badge from '@cloudscape-design/components/badge';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { downloadCsv, type CsvColumn } from './csv';
import { LONG_TEXT } from './typeFilters';

export interface AuditEntry {
  id: string; at: string; actor: string; action: string; target: string; source: string;
  details: Record<string, unknown>;
}

const LABELS: Record<string, string> = {
  accountIds: 'Accounts', all: 'All', eventTypeCode: 'Alert type', eventTypeCategory: 'Category',
  enabled: 'Enabled', mode: 'Mode', email: 'Email', kind: 'Kind', deadlineDays: 'Days',
  digestEnabled: 'Digest', deadlineAlertsEnabled: 'Deadline alerts', reason: 'Reason',
  archived: 'Archived', restored: 'Restored', failed: 'Failed', created: 'Created', sent: 'Sent',
};

function show(v: unknown): string {
  if (Array.isArray(v)) return v.map(show).join(', ');
  if (v && typeof v === 'object') return Object.entries(v as Record<string, unknown>).map(([k, x]) => `${LABELS[k] ?? k}: ${show(x)}`).join('; ');
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  return String(v ?? '');
}

/** "Accounts: 1, 2; Result: Archived: 2" — fromHistory left out (shown as a badge). */
export function detailsText(d: Record<string, unknown>): string {
  return Object.entries(d || {}).filter(([k]) => k !== 'fromHistory')
    .map(([k, v]) => k === 'result' ? `Result: ${show(v)}` : `${LABELS[k] ?? k}: ${show(v)}`).join('; ');
}

const AUDIT_CSV: CsvColumn<AuditEntry>[] = [
  { header: 'Time (UTC)', value: e => e.at },
  { header: 'Who', value: e => e.actor },
  { header: 'Action', value: e => e.action },
  { header: 'Target', value: e => e.target },
  { header: 'Details', value: e => detailsText(e.details) },
  { header: 'Source', value: e => e.details?.fromHistory ? 'history' : e.source },
];

/** Audit page: admin changes, newest first. */
export default function AuditTrail() {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [filter, setFilter] = useState('');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');

  const fetchPage = useCallback(async (after: string | null) => {
    const q = new URLSearchParams({ limit: '100' });
    if (after) q.set('cursor', after);
    if (since) q.set('since', since);
    if (until) q.set('until', until);
    return apiFetch(`/audit?${q}`) as Promise<{ entries: AuditEntry[]; nextCursor: string | null }>;
  }, [since, until]);

  useEffect(() => {
    let live = true;
    setEntries(null);
    fetchPage(null).then(r => { if (live) { setEntries(r.entries); setCursor(r.nextCursor); setError(null); } })
      .catch(e => { if (live) { setEntries([]); setError(serverErrorMessage(e)); } });
    return () => { live = false; };
  }, [fetchPage]);

  const more = async () => {
    setLoadingMore(true);
    try { const r = await fetchPage(cursor); setEntries(x => [...(x || []), ...r.entries]); setCursor(r.nextCursor); }
    catch (e: any) { setError(serverErrorMessage(e)); }
    finally { setLoadingMore(false); }
  };

  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    if (!f) return entries || [];
    return (entries || []).filter(e =>
      [e.actor, e.action, e.target, detailsText(e.details)].some(x => x.toLowerCase().includes(f)));
  }, [entries, filter]);

  return (
    <SpaceBetween size="m">
      {error && <Alert type="error">{error}</Alert>}
      <Table<AuditEntry>
        loading={entries === null}
        loadingText="Loading the audit trail"
        items={shown}
        trackBy="id"
        wrapLines
        header={
          <Header variant="h1" counter={entries ? `(${shown.length}${cursor ? '+' : ''})` : undefined}
            description="Changes made in Compass: approvals, routing, connections, archiving, notifications and ticket creation. Newest first."
            actions={<Button iconName="download" disabled={!shown.length} onClick={() => downloadCsv('audit-trail', shown, AUDIT_CSV)}>Download CSV</Button>}>
            Audit Trail
          </Header>}
        filter={
          <SpaceBetween direction="horizontal" size="s" alignItems="end">
            <div style={{ minWidth: 280 }}>
              <TextFilter filteringText={filter} filteringPlaceholder="Find by person, action, account or alert type"
                filteringAriaLabel="Filter the audit trail" onChange={({ detail }) => setFilter(detail.filteringText)}
                countText={filter ? `${shown.length} match${shown.length === 1 ? '' : 'es'}` : undefined} />
            </div>
            <FormField label="From">
              <DatePicker value={since} placeholder="YYYY/MM/DD" onChange={({ detail }) => setSince(detail.value)}
                openCalendarAriaLabel={d => 'Choose start date' + (d ? `, selected ${d}` : '')} />
            </FormField>
            <FormField label="To">
              <DatePicker value={until} placeholder="YYYY/MM/DD" onChange={({ detail }) => setUntil(detail.value)}
                openCalendarAriaLabel={d => 'Choose end date' + (d ? `, selected ${d}` : '')} />
            </FormField>
            {(since || until) && <Button variant="link" onClick={() => { setSince(''); setUntil(''); }}>Clear dates</Button>}
          </SpaceBetween>}
        columnDefinitions={[
          { id: 'at', header: 'When', minWidth: 170, cell: e => new Date(e.at).toLocaleString() },
          { id: 'actor', header: 'Who', cell: e => <div style={LONG_TEXT}>{e.actor}</div> },
          { id: 'action', header: 'Action', minWidth: 200, cell: e => (
            <SpaceBetween direction="horizontal" size="xxs">
              <span>{e.action}</span>
              {e.details?.fromHistory ? <Badge>from earlier records</Badge> : null}
              {e.source === 'scheduled' && <Badge color="blue">automatic</Badge>}
              {e.source === 'api-key' && <Badge>API key</Badge>}
            </SpaceBetween>) },
          { id: 'target', header: 'Target', cell: e => <div style={LONG_TEXT}>{e.target || '—'}</div> },
          { id: 'details', header: 'Details', minWidth: 260, cell: e => <div style={LONG_TEXT}>{detailsText(e.details) || '—'}</div> },
        ]}
        empty={<Box textAlign="center"><b>No changes recorded{since || until ? ' in these dates' : ''}</b></Box>}
        footer={cursor ? <Box textAlign="center"><Button loading={loadingMore} onClick={more}>Load older</Button></Box> : undefined}
      />
    </SpaceBetween>
  );
}
