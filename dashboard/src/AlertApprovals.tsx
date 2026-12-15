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
import TextFilter from '@cloudscape-design/components/text-filter';
import Select, { type SelectProps } from '@cloudscape-design/components/select';
import FormField from '@cloudscape-design/components/form-field';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { formatAge } from './SystemStatus';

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

/** The event part of a type code: AWS_ACM_RENEWAL_STATE_CHANGE -> RENEWAL_STATE_CHANGE. */
export function eventKind(t: Pick<AlertType, 'eventTypeCode' | 'service'>): string {
  const code = t.eventTypeCode || '';
  const prefix = `AWS_${(t.service || '').toUpperCase()}_`;
  if (t.service && code.startsWith(prefix)) return code.slice(prefix.length);
  return code.replace(/^AWS_/, '');
}

/** PLANNED_LIFECYCLE_EVENT -> "Planned lifecycle event". */
export function humanise(kind: string): string {
  const s = kind.toLowerCase().replace(/_/g, ' ');
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Merged [start, end) ranges of every case-insensitive match of the terms in text. */
export function matchRanges(text: string, terms: string[]): [number, number][] {
  const lower = text.toLowerCase();
  const ranges: [number, number][] = [];
  for (const term of terms) {
    const q = term.toLowerCase();
    if (!q) continue;
    for (let i = lower.indexOf(q); i !== -1; i = lower.indexOf(q, i + q.length)) ranges.push([i, i + q.length]);
  }
  ranges.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const r of ranges) {
    const last = merged[merged.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else merged.push([r[0], r[1]]);
  }
  return merged;
}

const MARK_STYLE: React.CSSProperties = { background: '#fff3b0', color: 'inherit', padding: 0, borderRadius: 2 };

/** Text with the parts matching the active filters highlighted. */
export function Highlight({ text, terms }: { text: string; terms: string[] }) {
  const ranges = matchRanges(text, terms);
  if (!ranges.length) return <>{text}</>;
  const out: React.ReactNode[] = [];
  let at = 0;
  ranges.forEach(([a, b], i) => {
    if (a > at) out.push(text.slice(at, a));
    out.push(<mark key={i} style={MARK_STYLE}>{text.slice(a, b)}</mark>);
    at = b;
  });
  if (at < text.length) out.push(text.slice(at));
  return <>{out}</>;
}

const ALL: SelectProps.Option = { value: '', label: 'All' };

/** Options with a count of matching types, sorted by label, "All" first. */
function optionsOf(values: string[], label: (v: string) => string): SelectProps.Option[] {
  const counts = new Map<string, number>();
  values.forEach(v => counts.set(v, (counts.get(v) || 0) + 1));
  const opts = [...counts.entries()].sort((a, b) => label(a[0]).localeCompare(label(b[0])))
    .map(([v, n]) => ({ value: v, label: label(v), description: `${n} alert type${n === 1 ? '' : 's'}` }));
  return [{ ...ALL, description: `${values.length} alert type${values.length === 1 ? '' : 's'}` }, ...opts];
}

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
  const [filter, setFilter] = useState('');
  const [service, setService] = useState('');
  const [kind, setKind] = useState('');
  const [confirmWhitelist, setConfirmWhitelist] = useState<boolean | null>(null);
  const [sendPreview, setSendPreview] = useState<{ type: AlertType; campaigns: number; tickets: number } | null>(null);

  const load = useCallback(async () => {
    try { setData(await apiFetch('/alerts')); setError(null); }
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

  if (error) return <Alert type="error" header="Couldn't load alert types">{error}</Alert>;
  if (!data) return <StatusIndicator type="loading">Loading alert types…</StatusIndicator>;

  const whitelist: boolean = data.whitelistEnabled;
  const q = filter.toLowerCase();
  const all: AlertType[] = data.types || [];
  const inService = all.filter(t => !service || t.service === service);
  const items: AlertType[] = inService.filter((t: AlertType) =>
    (!kind || eventKind(t) === kind)
    && (!q || t.eventTypeCode.toLowerCase().includes(q) || t.service.toLowerCase().includes(q)));
  const serviceOptions = optionsOf(all.map(t => t.service), v => v);
  // Event choices follow the chosen service, so every option has results.
  const kindOptions = optionsOf(inService.map(eventKind), humanise);
  const pick = (opts: SelectProps.Option[], v: string) => opts.find(o => o.value === v) || ALL;
  const filtered = !!(service || kind || filter);
  const codeTerms = [service, kind, filter].filter(Boolean);
  const serviceTerms = [service, filter].filter(Boolean);
  const pending = (data.types || []).filter((t: AlertType) => whitelist && !t.approved).length;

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
        header={<Header variant="h2" counter={filtered ? `(${items.length} of ${all.length})` : `(${items.length})`}
          actions={<Button iconName="refresh" onClick={load}>Refresh</Button>}
          description="Alert types seen so far. Approving affects new events; use Send now for campaigns already recorded.">
          Alert types</Header>}
        filter={
          <SpaceBetween size="s">
            <SpaceBetween direction="horizontal" size="s" alignItems="end">
              <FormField label="Service">
                <Select selectedOption={pick(serviceOptions, service)} options={serviceOptions}
                  filteringType="auto" ariaLabel="Filter by service"
                  onChange={({ detail }) => {
                    const v = detail.selectedOption.value || '';
                    setService(v);
                    // Drop an event choice the new service doesn't have.
                    if (kind && !all.some(t => (!v || t.service === v) && eventKind(t) === kind)) setKind('');
                  }} />
              </FormField>
              <FormField label="Event">
                <Select selectedOption={pick(kindOptions, kind)} options={kindOptions}
                  filteringType="auto" ariaLabel="Filter by event"
                  onChange={({ detail }) => setKind(detail.selectedOption.value || '')} />
              </FormField>
              {filtered && <Button variant="link" onClick={() => { setService(''); setKind(''); setFilter(''); }}>Clear filters</Button>}
            </SpaceBetween>
            <TextFilter filteringText={filter} filteringPlaceholder="Filter by service or event type"
              onChange={({ detail }) => setFilter(detail.filteringText)} />
          </SpaceBetween>}
        items={items}
        trackBy={t => `${t.eventTypeCode}|${t.eventTypeCategory}`}
        columnDefinitions={[
          { id: 'type', header: 'Alert type', cell: t => <>
            <Box fontWeight="bold"><Highlight text={t.eventTypeCode} terms={codeTerms} /></Box>
            <Box variant="small"><Highlight text={t.service} terms={serviceTerms} /> · {CATEGORY[t.eventTypeCategory] || t.eventTypeCategory}</Box>
          </> },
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
        empty={<Box textAlign="center">{filtered ? 'No alert types match these filters.' : 'No alerts recorded yet.'}</Box>}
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
