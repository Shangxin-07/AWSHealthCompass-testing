/**
 * Service / Event dropdowns + text filter, with matches highlighted.
 * Shared by Alert Approvals and Campaigns.
 */
import React, { useEffect, useState } from 'react';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Select, { type SelectProps } from '@cloudscape-design/components/select';
import FormField from '@cloudscape-design/components/form-field';
import TextFilter from '@cloudscape-design/components/text-filter';
import Button from '@cloudscape-design/components/button';
import Container from '@cloudscape-design/components/container';
import Box from '@cloudscape-design/components/box';
import Link from '@cloudscape-design/components/link';
import Badge from '@cloudscape-design/components/badge';
import { hashParam, setHashParams } from './hashRoute';

export interface Typed { eventTypeCode: string; service: string; }

/** The event part of a type code: AWS_ACM_RENEWAL_STATE_CHANGE -> RENEWAL_STATE_CHANGE. */
export function eventKind(t: Typed): string {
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

/** Long unbroken event codes wrap instead of widening the table. */
export const LONG_TEXT: React.CSSProperties = { overflowWrap: 'anywhere', wordBreak: 'break-word' };

/** Case-insensitive, and "_" matches " " (display titles use spaces). */
const norm = (s: string) => s.toLowerCase().replace(/_/g, ' ');

/** Merged [start, end) ranges of every match of the terms in text. */
export function matchRanges(text: string, terms: string[]): [number, number][] {
  const hay = norm(text);
  const ranges: [number, number][] = [];
  for (const term of terms) {
    const q = norm(term);
    if (!q) continue;
    for (let i = hay.indexOf(q); i !== -1; i = hay.indexOf(q, i + q.length)) ranges.push([i, i + q.length]);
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

/** True when the text filter matches any of the given fields. */
export function textMatches(q: string, ...fields: (string | undefined)[]): boolean {
  const n = norm(q);
  return !n || fields.some(f => !!f && norm(f).includes(n));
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

/** Options with a count, sorted by label, "All" first. */
function optionsOf(values: string[], label: (v: string) => string, noun: string): SelectProps.Option[] {
  const counts = new Map<string, number>();
  values.forEach(v => counts.set(v, (counts.get(v) || 0) + 1));
  const plural = (n: number) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  const opts = [...counts.entries()].sort((a, b) => label(a[0]).localeCompare(label(b[0])))
    .map(([v, n]) => ({ value: v, label: label(v), description: plural(n) }));
  return [{ ...ALL, description: plural(values.length) }, ...opts];
}

export interface AccountRef { id: string; name?: string; }

/** "name (id)", or the id when it has no name. */
export const accountText = (a: AccountRef) => (a.name ? `${a.name} (${a.id})` : a.id);

/** Account filter options: one per account, by name, with a count. */
function accountOptions<T>(all: T[], accountsOf: (t: T) => AccountRef[], noun: string): SelectProps.Option[] {
  const seen = new Map<string, { ref: AccountRef; n: number }>();
  for (const t of all) {
    for (const a of accountsOf(t)) {
      const e = seen.get(a.id);
      if (e) { e.n += 1; if (!e.ref.name && a.name) e.ref = a; } else seen.set(a.id, { ref: a, n: 1 });
    }
  }
  const plural = (n: number) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  const opts = [...seen.values()]
    // Named accounts first (by name), then the rest by ID.
    .sort((x, y) => (!x.ref.name === !y.ref.name
      ? (x.ref.name || x.ref.id).localeCompare(y.ref.name || y.ref.id)
      : x.ref.name ? -1 : 1))
    .map(({ ref, n }) => ({ value: ref.id, label: accountText(ref), description: plural(n) }));
  return [{ ...ALL, description: plural(all.length) }, ...opts];
}

/** Link to a page filtered to one alert type (service + event). */
export function typeHref(page: string, t: Typed): string {
  const q = new URLSearchParams({ service: t.service, event: eventKind(t) });
  return `#/${page}?${q}`;
}

/** "Held back" badge linking to the alert type on Alert Approvals. */
export function HeldBack({ t }: { t: Typed }) {
  return (
    <Link href={typeHref('alert-approvals', t)} variant="secondary" fontSize="body-s"
      ariaLabel={`Held back by the whitelist — open ${t.eventTypeCode} in Alert Approvals`}>
      <Badge color="grey">Held back</Badge>
    </Link>
  );
}

/** A page-specific extra filter ("quick" filter): Status dropdown, summary tiles. */
export interface QuickFilter<T> {
  label: string;
  options: { value: string; label: string }[];
  test: (t: T, value: string) => boolean;
  /** Items hidden unless this option is chosen (e.g. archived accounts). */
  hidden?: string;
}

/**
 * Filter state + filtered items, kept in the URL (service, event, q, show)
 * so filtered views survive a refresh and can be shared as links.
 * `text` returns the fields the text filter searches for an item (beyond
 * service and event type code).
 */
export function useTypeFilters<T extends Typed>(every: T[], text: (t: T) => (string | undefined)[] = () => [],
                                                quickFilter?: QuickFilter<T>,
                                                /** Accounts an item covers; enables the Account filter. */
                                                accountsOf?: (t: T) => AccountRef[]) {
  const [service, setService] = useState(() => hashParam('service'));
  const [kind, setKind] = useState(() => hashParam('event'));
  const [filter, setFilter] = useState(() => hashParam('q'));
  const [account, setAccount] = useState(() => (accountsOf ? hashParam('account') : ''));
  const [quick, setQuick] = useState(() => {
    const v = hashParam('show');
    return quickFilter && quickFilter.options.some(o => o.value === v) ? v : '';
  });
  useEffect(() => { setHashParams({ service, event: kind, q: filter, show: quick, account }); }, [service, kind, filter, quick, account]);

  const hidden = quickFilter?.hidden;
  const isHidden = (t: T) => !!hidden && quickFilter!.test(t, hidden);
  const all = hidden && quick !== hidden ? every.filter(t => !isHidden(t)) : every;

  const quickTest = (t: T) => (!quick || !quickFilter || quickFilter.test(t, quick))
    && (!account || !accountsOf || accountsOf(t).some(a => a.id === account));
  const inService = all.filter(t => !service || t.service === service);
  const items = inService.filter(t => (!kind || eventKind(t) === kind) && quickTest(t)
    && textMatches(filter, t.eventTypeCode, t.service, ...text(t)));
  const active = !!(service || kind || filter || quick || account);
  return {
    all, items, inService, active, service, kind, filter, setFilter, quick, setQuick, quickFilter,
    account, setAccount, accountsOf,
    quickCount: (v: string) => (quickFilter
      ? (v && v === hidden ? every : every.filter(t => !isHidden(t))).filter(t => !v || quickFilter.test(t, v)).length
      : 0),
    /** Items the hidden option keeps out of the default view. */
    hiddenCount: hidden ? every.filter(isHidden).length : 0,
    setService: (v: string) => {
      setService(v);
      // Drop an event choice the new service doesn't have.
      if (kind && !all.some(t => (!v || t.service === v) && eventKind(t) === kind)) setKind('');
    },
    setKind,
    clear: () => { setService(''); setKind(''); setFilter(''); setQuick(''); setAccount(''); },
    /** Highlight terms for event codes / titles, and for the service. */
    codeTerms: [service, kind, filter].filter(Boolean),
    serviceTerms: [service, filter].filter(Boolean),
    /** "(N)" or "(N of M)" for a table header counter. */
    counter: active ? `(${items.length} of ${all.length})` : `(${items.length})`,
  };
}

export type TypeFilters = ReturnType<typeof useTypeFilters<any>>;

/** Service + Event dropdowns above the text filter. */
export function TypeFilterBar({ f, noun, placeholder, extra }: {
  f: TypeFilters; noun: string; placeholder: string;
  /** Controls shown beside the text filter (e.g. a page-size select). */
  extra?: React.ReactNode;
}) {
  const serviceOptions = optionsOf(f.all.map(t => t.service), v => v, noun);
  // Event choices follow the chosen service, so every option has results.
  const kindOptions = optionsOf(f.inService.map(eventKind), humanise, noun);
  const pick = (opts: SelectProps.Option[], v: string) => opts.find(o => o.value === v) || ALL;
  return (
    <SpaceBetween size="s">
      <SpaceBetween direction="horizontal" size="s" alignItems="end">
        <FormField label="Service">
          <Select selectedOption={pick(serviceOptions, f.service)} options={serviceOptions}
            filteringType="auto" ariaLabel="Filter by service"
            onChange={({ detail }) => f.setService(detail.selectedOption.value || '')} />
        </FormField>
        <FormField label="Event">
          <Select selectedOption={pick(kindOptions, f.kind)} options={kindOptions}
            filteringType="auto" ariaLabel="Filter by event"
            onChange={({ detail }) => f.setKind(detail.selectedOption.value || '')} />
        </FormField>
        {f.quickFilter && (() => {
          const qf = f.quickFilter;
          const plural = (n: number) => `${n} ${noun}${n === 1 ? '' : 's'}`;
          const opts: SelectProps.Option[] = [{ ...ALL, description: plural(f.all.length) },
            ...qf.options.map(o => ({ value: o.value, label: o.label, description: plural(f.quickCount(o.value)) }))];
          return (
            <FormField label={qf.label}>
              <Select selectedOption={pick(opts, f.quick)} options={opts} ariaLabel={`Filter by ${qf.label.toLowerCase()}`}
                onChange={({ detail }) => f.setQuick(detail.selectedOption.value || '')} />
            </FormField>
          );
        })()}
        {f.accountsOf && (() => {
          const opts = accountOptions(f.all, f.accountsOf, noun);
          const sel = opts.find(o => o.value === f.account)
            || (f.account ? { value: f.account, label: f.account } : ALL);
          return (
            <FormField label="Account">
              <Select selectedOption={sel} options={opts} filteringType="auto" ariaLabel="Filter by account"
                filteringPlaceholder="Search by name or ID"
                onChange={({ detail }) => f.setAccount(detail.selectedOption.value || '')} />
            </FormField>
          );
        })()}
        {f.active && <Button variant="link" onClick={f.clear}>Clear filters</Button>}
      </SpaceBetween>
      {extra ? (
        <SpaceBetween direction="horizontal" size="xs" alignItems="center">
          <TextFilter filteringText={f.filter} filteringPlaceholder={placeholder}
            onChange={({ detail }) => f.setFilter(detail.filteringText)} />
          {extra}
        </SpaceBetween>
      ) : (
        <TextFilter filteringText={f.filter} filteringPlaceholder={placeholder}
          onChange={({ detail }) => f.setFilter(detail.filteringText)} />
      )}
    </SpaceBetween>
  );
}

/**
 * A summary tile that applies a quick filter when clicked (and shows when
 * it's the active one). Clicking the active tile clears it.
 */
export function FilterTile({ label, value, active, onClick, children }: {
  label: React.ReactNode; value: React.ReactNode; active: boolean; onClick: () => void; children?: React.ReactNode;
}) {
  return (
    <div role="button" tabIndex={0} aria-pressed={active} title={active ? 'Showing these below — click to show all' : 'Show these below'}
      onClick={onClick}
      onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); } }}
      style={{ cursor: 'pointer', borderRadius: 16, outline: active ? '2px solid #0972d3' : 'none', outlineOffset: 2 }}>
      <Container>
        <Box variant="awsui-key-label">{label}</Box>
        <Box variant="awsui-value-large">{value}</Box>
        {children}
      </Container>
    </div>
  );
}

/** Up to `max` accounts as "name (id)", then "+N more". */
export function accountsSummary(accts: AccountRef[], max = 3): string {
  if (!accts.length) return '—';
  const shown = accts.slice(0, max).map(accountText).join(', ');
  return accts.length > max ? `${shown} +${accts.length - max} more` : shown;
}

/** Split-panel field: the campaign's accounts, noting archived ones hidden. */
export function AccountsField({ accounts, archived }: { accounts: AccountRef[]; archived?: string[] }) {
  const n = archived?.length || 0;
  return (
    <div>
      <Box variant="awsui-key-label">Accounts</Box>
      {accountsSummary(accounts)}
      {n > 0 && (
        <Box variant="small" color="text-body-secondary">
          {n} archived account{n === 1 ? '' : 's'} hidden (left the organization)
        </Box>)}
    </div>
  );
}

/** Split-panel field: the campaign's alert type, linked to Alert Approvals. */
export function AlertTypeField({ t, heldBack }: { t: Typed; heldBack?: boolean }) {
  return (
    <div>
      <Box variant="awsui-key-label">Alert type</Box>
      <Box variant="code">{t.eventTypeCode}</Box>
      <Box variant="small">
        {heldBack ? 'Held back by the whitelist. ' : ''}
        <Link href={typeHref('alert-approvals', t)} fontSize="body-s">
          {heldBack ? 'Approve in Alert Approvals' : 'View in Alert Approvals'}
        </Link>
      </Box>
    </div>
  );
}
