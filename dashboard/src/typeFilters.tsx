/**
 * Service / Event dropdowns + text filter, with matches highlighted.
 * Shared by Alert Approvals and Campaigns.
 */
import React, { useState } from 'react';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Select, { type SelectProps } from '@cloudscape-design/components/select';
import FormField from '@cloudscape-design/components/form-field';
import TextFilter from '@cloudscape-design/components/text-filter';
import Button from '@cloudscape-design/components/button';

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

/**
 * Filter state + filtered items. `text` returns the fields the text filter
 * searches for an item (beyond service and event type code).
 */
export function useTypeFilters<T extends Typed>(all: T[], text: (t: T) => (string | undefined)[] = () => []) {
  const [service, setService] = useState('');
  const [kind, setKind] = useState('');
  const [filter, setFilter] = useState('');
  const inService = all.filter(t => !service || t.service === service);
  const items = inService.filter(t => (!kind || eventKind(t) === kind)
    && textMatches(filter, t.eventTypeCode, t.service, ...text(t)));
  const active = !!(service || kind || filter);
  return {
    all, items, inService, active, service, kind, filter, setFilter,
    setService: (v: string) => {
      setService(v);
      // Drop an event choice the new service doesn't have.
      if (kind && !all.some(t => (!v || t.service === v) && eventKind(t) === kind)) setKind('');
    },
    setKind,
    clear: () => { setService(''); setKind(''); setFilter(''); },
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
