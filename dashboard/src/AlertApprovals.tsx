import React, { useCallback, useEffect, useState } from 'react';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Container from '@cloudscape-design/components/container';
import Table from '@cloudscape-design/components/table';
import Button, { type ButtonProps } from '@cloudscape-design/components/button';
import Box from '@cloudscape-design/components/box';
import Alert from '@cloudscape-design/components/alert';
import Toggle from '@cloudscape-design/components/toggle';
import Modal from '@cloudscape-design/components/modal';
import Checkbox from '@cloudscape-design/components/checkbox';
import { Highlight, LONG_TEXT, TypeFilterBar, typeHref, useTypeFilters, type QuickFilter } from './typeFilters';
import Link from '@cloudscape-design/components/link';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { formatAge } from './SystemStatus';
import { downloadCsv, type CsvColumn } from './csv';

export interface AlertType {
  eventTypeCode: string; eventTypeCategory: string; service: string;
  campaigns: number; heldBack: number; accounts: number; resources: number;
  ticketableAccounts: number; lastSeen: string;
  approved: boolean | null;
  approval: { ruleId: string; approvedBy: string; approvedAt: string } | null;
  approvedByOtherRule: boolean;
  revoked: { revokedBy: string; revokedAt: string } | null;
}

interface Props { isAdmin: boolean; notify: (t: string, m: string) => void; }

const CATEGORY: Record<string, string> = { scheduledChange: 'Scheduled change', accountNotification: 'Account notification' };

function ageOf(iso: string): string {
  const t = Date.parse(iso);
  return Number.isNaN(t) ? '—' : formatAge(Math.round((Date.now() - t) / 1000));
}

/** Approval state shown in the table. */
export function approvalLabel(t: AlertType, whitelist: boolean): { type: 'success' | 'pending' | 'info' | 'stopped'; text: string } {
  if (!whitelist) return { type: 'info', text: 'Sent automatically (whitelist off)' };
  if (t.approved && t.approval) return { type: 'success', text: `Approved by ${t.approval.approvedBy}` };
  if (t.approved) return { type: 'success', text: 'Approved (Dispatch Window rule)' };
  if (t.revoked) return { type: 'stopped', text: `Revoked by ${t.revoked.revokedBy}` };
  return { type: 'pending', text: 'Pending approval' };
}

// Filter helpers moved to typeFilters.tsx; re-exported for existing imports.
export { eventKind, humanise, matchRanges, Highlight } from './typeFilters';

/** Status filter, matching the Status column (approvalLabel). */
export function statusFilter(whitelist: boolean): QuickFilter<AlertType> {
  const kind = { pending: 'pending', approved: 'success', revoked: 'stopped', auto: 'info' } as const;
  return {
    label: 'Status',
    options: whitelist
      ? [{ value: 'pending', label: 'Pending approval' }, { value: 'approved', label: 'Approved' },
         { value: 'revoked', label: 'Revoked' }]
      : [{ value: 'auto', label: 'Sent automatically' }],
    test: (t, v) => approvalLabel(t, whitelist).type === kind[v as keyof typeof kind],
  };
}

const typeKey = (t: AlertType) => `${t.eventTypeCode}|${t.eventTypeCategory}`;

/** Alert types that can be approved: whitelist on, not approved yet. */
export const approvable = (t: AlertType, whitelist: boolean) => whitelist && !t.approved;

export function alertCsv(whitelist: boolean): CsvColumn<AlertType>[] {
  return [
    { header: 'Alert type', value: t => t.eventTypeCode },
    { header: 'Service', value: t => t.service },
    { header: 'Category', value: t => CATEGORY[t.eventTypeCategory] || t.eventTypeCategory },
    { header: 'Status', value: t => approvalLabel(t, whitelist).text },
    { header: 'Approved by', value: t => t.approval?.approvedBy },
    { header: 'Approved at', value: t => t.approval?.approvedAt },
    { header: 'Campaigns', value: t => t.campaigns },
    { header: 'Held back', value: t => t.heldBack },
    { header: 'Accounts', value: t => t.accounts },
    { header: 'Resources', value: t => t.resources },
    { header: 'Accounts without ticket', value: t => t.ticketableAccounts },
    { header: 'Last seen', value: t => t.lastSeen },
  ];
}

interface BulkResult { approved: number; approveFailed: string[]; sent: number; sendFailed: string[] }

// Cloudscape has no "danger" button variant, so colour Revoke red by hand
// to set it apart from Approve and Send now.
const REVOKE_STYLE: ButtonProps.Style = {
  root: {
    color: { default: '#d91515', hover: '#a30d0d', active: '#a30d0d' },
    borderColor: { default: '#d91515', hover: '#a30d0d', active: '#a30d0d' },
    background: { default: '#ffffff', hover: '#fff5f5', active: '#ffe5e5' },
    focusRing: { borderColor: '#d91515' },
  },
};

export default function AlertApprovals({ isAdmin, notify }: Props) {
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirmWhitelist, setConfirmWhitelist] = useState<boolean | null>(null);
  const [sendPreview, setSendPreview] = useState<{ type: AlertType; campaigns: number; tickets: number } | null>(null);
  const [selected, setSelected] = useState<AlertType[]>([]);
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkSend, setBulkSend] = useState(false);
  const [bulkProgress, setBulkProgress] = useState<string | null>(null);

  const f = useTypeFilters<AlertType>(data?.types || [], () => [], statusFilter(data ? !!data.whitelistEnabled : true));

  const load = useCallback(async () => {
    try { setData(await apiFetch('/alerts')); setError(null); setSelected([]); }
    catch (e: any) { setError(serverErrorMessage(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const post = async (key: string, path: string, body: any) => {
    setBusy(key);
    try { return await apiFetch(path, { method: 'POST', body: JSON.stringify(body) }); }
    catch (e: any) { notify('error', serverErrorMessage(e)); return null; }
    finally { setBusy(null); }
  };

  const setWhitelist = async (enabled: boolean) => {
    setConfirmWhitelist(null);
    if (await post('whitelist', '/alerts/whitelist', { enabled })) {
      notify('success', enabled ? 'Whitelist on: only approved alert types will be sent.' : 'Whitelist off: all actionable alerts will be sent.');
      load();
    }
  };

  const typeBody = (t: AlertType) => ({ eventTypeCode: t.eventTypeCode, eventTypeCategory: t.eventTypeCategory });

  const approve = async (t: AlertType) => {
    if (await post(`a:${t.eventTypeCode}:${t.eventTypeCategory}`, '/alerts/approve', typeBody(t))) {
      notify('success', `Approved ${t.eventTypeCode}. New events of this type will be sent (within about 5 minutes).`);
      load();
    }
  };
  const revoke = async (t: AlertType) => {
    if (await post(`r:${t.eventTypeCode}:${t.eventTypeCategory}`, '/alerts/revoke', typeBody(t))) {
      notify('success', `Revoked ${t.eventTypeCode}. New events of this type will be held back.`);
      load();
    }
  };
  const previewSend = async (t: AlertType) => {
    const r = await post(`s:${t.eventTypeCode}:${t.eventTypeCategory}`, '/alerts/send', { ...typeBody(t), dryRun: true });
    if (r) setSendPreview({ type: t, campaigns: r.campaigns, tickets: r.tickets });
  };
  const send = async () => {
    if (!sendPreview) return;
    const t = sendPreview.type;
    const r = await post('send', '/alerts/send', { ...typeBody(t), dryRun: false });
    setSendPreview(null);
    if (r) {
      notify(r.failed?.length ? 'warning' : 'success',
        `Sent ${r.sent} campaign(s) of ${t.eventTypeCode}${r.failed?.length ? `; ${r.failed.length} failed: ${r.failed[0].error}` : ''}.`);
      load();
    }
  };

  /** Approve every chosen type, then (optionally) send each one's recorded campaigns. */
  const bulkApprove = async (types: AlertType[], sendToo: boolean) => {
    const r: BulkResult = { approved: 0, approveFailed: [], sent: 0, sendFailed: [] };
    const ok: AlertType[] = [];
    for (const [i, t] of types.entries()) {
      setBulkProgress(`Approving ${i + 1} of ${types.length}: ${t.eventTypeCode}`);
      try { await apiFetch('/alerts/approve', { method: 'POST', body: JSON.stringify(typeBody(t)) }); r.approved++; ok.push(t); }
      catch (e: any) { r.approveFailed.push(`${t.eventTypeCode}: ${serverErrorMessage(e)}`); }
    }
    // Send only after every approval is saved.
    const toSend = sendToo ? ok.filter(t => t.ticketableAccounts > 0) : [];
    for (const [i, t] of toSend.entries()) {
      setBulkProgress(`Sending ${i + 1} of ${toSend.length}: ${t.eventTypeCode}`);
      try {
        const s = await apiFetch('/alerts/send', { method: 'POST', body: JSON.stringify({ ...typeBody(t), dryRun: false }) });
        r.sent += s.sent || 0;
        for (const f of s.failed || []) r.sendFailed.push(`${t.eventTypeCode}: ${f.error}`);
      } catch (e: any) { r.sendFailed.push(`${t.eventTypeCode}: ${serverErrorMessage(e)}`); }
    }
    setBulkProgress(null); setBulkOpen(false); setBulkSend(false);
    const failed = [...r.approveFailed, ...r.sendFailed];
    notify(failed.length ? 'warning' : 'success',
      `Approved ${r.approved} alert type${r.approved === 1 ? '' : 's'}`
      + (sendToo ? `, sent ${r.sent} campaign${r.sent === 1 ? '' : 's'}` : '')
      + (failed.length ? `. ${failed.length} failed: ${failed[0]}${failed.length > 1 ? ' …' : ''}` : '.'));
    load();
  };

  if (error) return <Alert type="error" header="Couldn't load alert types">{error}</Alert>;
  if (!data) return <StatusIndicator type="loading">Loading alert types…</StatusIndicator>;

  const whitelist: boolean = data.whitelistEnabled;
  const items = f.items;
  const pending = (data.types || []).filter((t: AlertType) => whitelist && !t.approved).length;
  // Only what's selected and still shown (filters can hide a selected row).
  const shown = new Set(items.map(typeKey));
  const chosen = selected.filter(t => shown.has(typeKey(t)) && approvable(t, whitelist));
  const rulesLeft = Math.max(0, (data.ruleLimit ?? 100) - (data.rulesUsed ?? 0));
  const chosenTickets = chosen.reduce((n, t) => n + (t.ticketableAccounts || 0), 0);
  const canBulk = isAdmin && whitelist;

  return (
    <SpaceBetween size="l">
      <Header variant="h1" description="Choose which AWS Health alert types are sent to your ITSM automatically.">
        Alert Approvals
      </Header>

      <Container header={<Header variant="h2">Whitelist</Header>}>
        <SpaceBetween size="s">
          <Toggle checked={whitelist} disabled={!isAdmin || busy === 'whitelist'}
            onChange={({ detail }) => setConfirmWhitelist(detail.checked)}>
            Only send approved alert types
          </Toggle>
          <Box variant="p">
            {whitelist
              ? `On. Alert types are held back until approved: ${pending} pending, ${data.rulesUsed} of ${data.ruleLimit} approval rules used. Held-back alerts are still recorded and visible in Compass.`
              : 'Off. Every actionable alert type is sent to the ITSM as it arrives.'}
          </Box>
          {!isAdmin && <Box variant="small">Only administrators can change approvals.</Box>}
        </SpaceBetween>
      </Container>

      <Table
        header={<Header variant="h2" counter={f.counter}
          actions={<SpaceBetween direction="horizontal" size="xs">
            {canBulk && (
              <Button variant="primary" disabled={!chosen.length} onClick={() => setBulkOpen(true)}>
                Approve selected ({chosen.length})</Button>)}
            <Button iconName="download" disabled={!items.length}
              onClick={() => downloadCsv('alert-types', items, alertCsv(whitelist))}>Download CSV</Button>
            <Button iconName="refresh" onClick={load}>Refresh</Button>
          </SpaceBetween>}
          description="Alert types seen so far. Approving affects new events; use Send now for campaigns already recorded.">
          Alert types</Header>}
        filter={<TypeFilterBar f={f} noun="alert type" placeholder="Filter by service or event type" />}
        items={items}
        wrapLines
        trackBy={typeKey}
        {...(canBulk ? {
          selectionType: 'multi' as const,
          selectedItems: chosen,
          onSelectionChange: ({ detail: d }: any) => setSelected(d.selectedItems),
          isItemDisabled: (t: AlertType) => !approvable(t, whitelist),
          ariaLabels: {
            selectionGroupLabel: 'Alert types to approve',
            allItemsSelectionLabel: () => 'Select all pending alert types shown',
            itemSelectionLabel: (_: any, t: AlertType) => `Select ${t.eventTypeCode}`,
          },
        } : {})}
        columnDefinitions={[
          { id: 'type', header: 'Alert type', minWidth: 260, cell: t => <div style={LONG_TEXT}>
            <Box fontWeight="bold"><Highlight text={t.eventTypeCode} terms={f.codeTerms} /></Box>
            <Box variant="small"><Highlight text={t.service} terms={f.serviceTerms} /> · {CATEGORY[t.eventTypeCategory] || t.eventTypeCategory}
              {' · '}<Link href={typeHref('dashboard', t)} fontSize="body-s" ariaLabel={`View ${t.eventTypeCode} in Health Events`}>View events</Link></Box>
          </div> },
          { id: 'status', header: 'Status', cell: t => { const s = approvalLabel(t, whitelist); return <StatusIndicator type={s.type}>{s.text}</StatusIndicator>; } },
          { id: 'campaigns', header: 'Campaigns', cell: t => t.heldBack ? `${t.campaigns} (${t.heldBack} held back)` : t.campaigns },
          { id: 'accounts', header: 'Accounts', cell: t => t.accounts },
          { id: 'resources', header: 'Resources', cell: t => t.resources },
          { id: 'unticketed', header: 'Without ticket', cell: t => t.ticketableAccounts ? `${t.ticketableAccounts} account(s)` : '—' },
          { id: 'seen', header: 'Last seen', cell: t => ageOf(t.lastSeen) },
          { id: 'actions', header: 'Actions', minWidth: 240, cell: t => !isAdmin ? null : (
            // Never break a label mid-word ("Appro / ve"), but let the buttons
            // themselves wrap onto a second line rather than overflow the
            // column (Revoke + Send now was clipped at the table edge).
            <div style={{ whiteSpace: 'nowrap' }}>
            <SpaceBetween direction="horizontal" size="xs">
              {whitelist && !t.approved && (
                <Button loading={busy === `a:${t.eventTypeCode}:${t.eventTypeCategory}`} onClick={() => approve(t)}>Approve</Button>)}
              {whitelist && t.approved && t.approval && (
                <Button loading={busy === `r:${t.eventTypeCode}:${t.eventTypeCategory}`} style={REVOKE_STYLE} onClick={() => revoke(t)}>Revoke</Button>)}
              {(!whitelist || t.approved) && t.ticketableAccounts > 0 && (
                <Button variant="primary" loading={busy === `s:${t.eventTypeCode}:${t.eventTypeCategory}`} onClick={() => previewSend(t)}>Send now</Button>)}
            </SpaceBetween>
            </div>) },
        ]}
        empty={<Box textAlign="center">{f.active ? 'No alert types match these filters.' : 'No alerts recorded yet.'}</Box>}
      />

      <Modal visible={confirmWhitelist !== null} onDismiss={() => setConfirmWhitelist(null)}
        header={confirmWhitelist ? 'Turn the whitelist on?' : 'Turn the whitelist off?'}
        footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
          <Button onClick={() => setConfirmWhitelist(null)}>Cancel</Button>
          <Button variant="primary" onClick={() => setWhitelist(!!confirmWhitelist)}>{confirmWhitelist ? 'Turn on' : 'Turn off'}</Button>
        </SpaceBetween></Box>}>
        {confirmWhitelist
          ? 'Only approved alert types will be sent to the ITSM. Everything else is recorded and held back until approved.'
          : 'Every actionable alert type will be sent to the ITSM as it arrives, including types nobody has approved.'}
      </Modal>

      {canBulk && bulkOpen && (
      <Modal visible onDismiss={() => { if (!bulkProgress) setBulkOpen(false); }}
        header={`Approve ${chosen.length} alert type${chosen.length === 1 ? '' : 's'}?`}
        footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
          <Button disabled={!!bulkProgress} onClick={() => setBulkOpen(false)}>Cancel</Button>
          <Button variant="primary" loading={!!bulkProgress} disabled={!chosen.length || chosen.length > rulesLeft}
            onClick={() => bulkApprove(chosen, bulkSend)}>
            {bulkSend ? 'Approve and send' : 'Approve'}</Button>
        </SpaceBetween></Box>}>
        <SpaceBetween size="s">
          <Box>New events of these types will be sent to the ITSM:</Box>
          <ul style={{ margin: 0 }}>
            {chosen.slice(0, 10).map(t => <li key={typeKey(t)}><Box variant="code">{t.eventTypeCode}</Box></li>)}
            {chosen.length > 10 && <li>and {chosen.length - 10} more</li>}
          </ul>
          {chosen.length > rulesLeft && (
            <Alert type="error">Only {rulesLeft} approval rule{rulesLeft === 1 ? '' : 's'} left
              (limit {data.ruleLimit}). Select fewer alert types.</Alert>)}
          <Checkbox checked={bulkSend} disabled={!chosenTickets || !!bulkProgress}
            onChange={({ detail: d }) => setBulkSend(d.checked)}>
            Also send their already-recorded campaigns now
            {chosenTickets ? ` (about ${chosenTickets} ticket${chosenTickets === 1 ? '' : 's'}, one per account without a ticket)` : ' (none waiting)'}
          </Checkbox>
          {bulkProgress && <StatusIndicator type="loading">{bulkProgress}</StatusIndicator>}
        </SpaceBetween>
      </Modal>
      )}

      <Modal visible={sendPreview !== null} onDismiss={() => setSendPreview(null)}
        header="Send held-back campaigns?"
        footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
          <Button onClick={() => setSendPreview(null)}>Cancel</Button>
          <Button variant="primary" loading={busy === 'send'} disabled={!sendPreview?.tickets} onClick={send}>Send now</Button>
        </SpaceBetween></Box>}>
        {sendPreview && (
          <SpaceBetween size="s">
            <Box>This sends <b>{sendPreview.campaigns}</b> campaign(s) of <b>{sendPreview.type.eventTypeCode}</b> to the ITSM,
              creating about <b>{sendPreview.tickets}</b> ticket(s) (one per account without a ticket).</Box>
            <Box variant="small">Accounts that already have a ticket are skipped.</Box>
          </SpaceBetween>
        )}
      </Modal>
    </SpaceBetween>
  );
}
