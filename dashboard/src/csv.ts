/** CSV export of what a table currently shows (its filters and sort). */
import { campaignAccounts, daysLeft, formatTitle, type Campaign } from './types';
import { accountText } from './typeFilters';

export interface CsvColumn<T> {
  header: string;
  value: (row: T) => string | number | boolean | null | undefined;
}

// Spreadsheets run cells that start with these as formulas ("CSV injection").
const FORMULA_START = /^[=+\-@\t\r]/;

export function csvCell(v: string | number | boolean | null | undefined): string {
  if (v === null || v === undefined) return '';
  let s = String(v);
  if (typeof v === 'string' && FORMULA_START.test(s)) s = `'${s}`;
  return /[",\r\n]/.test(s) || s !== s.trim() ? `"${s.replace(/"/g, '""')}"` : s;
}

export function toCsv<T>(rows: T[], columns: CsvColumn<T>[]): string {
  const lines = [columns.map(c => csvCell(c.header)).join(',')];
  for (const r of rows) lines.push(columns.map(c => csvCell(c.value(r))).join(','));
  return lines.join('\r\n') + '\r\n';
}

/** "compass-<name>-YYYY-MM-DD.csv" */
export function csvFilename(name: string, now = new Date()): string {
  return `compass-${name}-${now.toISOString().slice(0, 10)}.csv`;
}

export function downloadCsv<T>(name: string, rows: T[], columns: CsvColumn<T>[]): void {
  // BOM so Excel reads UTF-8 (account names, em dashes) correctly.
  const blob = new Blob(['﻿' + toCsv(rows, columns)], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = csvFilename(name);
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

// ---------------------------------------------------------------- shared columns

const daysValue = (deadline?: string | null) => {
  const d = deadline ? daysLeft(deadline) : Infinity;
  return d === Infinity ? '' : d;
};

/** Health Events and Campaigns: one row per campaign. */
export const CAMPAIGN_CSV: CsvColumn<Campaign>[] = [
  { header: 'Event', value: c => formatTitle(c) },
  { header: 'Event type', value: c => c.eventTypeCode },
  { header: 'Category', value: c => c.eventTypeCategory },
  { header: 'Service', value: c => c.service },
  { header: 'Scope', value: c => (c.hasResources ? 'Resource-level' : 'Account-level') },
  { header: 'Status', value: c => c.status },
  { header: 'Held back', value: c => (c.heldBack ? 'yes' : 'no') },
  { header: 'Accounts', value: c => campaignAccounts(c).map(accountText).join('; ') },
  { header: 'Resources', value: c => c.totalResources },
  { header: 'Resources resolved', value: c => c.resolvedResources },
  { header: 'Tickets created', value: c => c.ticketsCreated ?? c.ticketedResources },
  { header: 'Tickets closed', value: c => c.ticketsClosed ?? c.ticketsClosedResources ?? 0 },
  { header: 'Deadline', value: c => c.deadline },
  { header: 'Days left', value: c => daysValue(c.deadline) },
  { header: 'Action', value: c => c.actionability },
  { header: 'Campaign ID', value: c => c.campaignId },
];

export interface AccountSummaryRow {
  accountId: string; name?: string; total: number; pending: number; resolved: number;
  campaigns: number; campaignsWithPending: number; nearestDeadline?: string | null;
  owner?: string; description?: string; route?: string; routeSource?: 'account' | 'default' | 'none';
}

/** Campaigns → By Account. */
export const ACCOUNT_CSV: CsvColumn<AccountSummaryRow>[] = [
  { header: 'Account ID', value: r => r.accountId },
  { header: 'Account name', value: r => r.name },
  { header: 'Pending', value: r => r.pending },
  { header: 'Resolved', value: r => r.resolved },
  { header: 'Total', value: r => r.total },
  { header: 'Campaigns', value: r => r.campaigns },
  { header: 'Campaigns with pending', value: r => r.campaignsWithPending },
  { header: 'Nearest deadline', value: r => r.nearestDeadline },
  { header: 'Days left', value: r => daysValue(r.nearestDeadline) },
  { header: 'Owner', value: r => r.owner },
  { header: 'Description', value: r => r.description },
  { header: 'Routes to', value: r => r.route },
  { header: 'Route from', value: r => r.routeSource === 'account' ? 'account mapping' : r.routeSource === 'default' ? 'default route' : '' },
];
