import React from 'react';
import Box from '@cloudscape-design/components/box';
import { daysLeft, formatDays } from './types';

/** Days below which a deadline is shown red / amber. */
export const DEADLINE_RED_DAYS = 7;
export const DEADLINE_AMBER_DAYS = 30;

export type DeadlineLevel = 'overdue' | 'red' | 'amber' | 'none';

/** How urgent a deadline is. Finished work (done) is never urgent. */
export function deadlineLevel(deadline: string | undefined | null, done = false): DeadlineLevel {
  if (done || !deadline) return 'none';
  const d = daysLeft(deadline);
  if (d === Infinity) return 'none';
  if (d < 0) return 'overdue';
  if (d < DEADLINE_RED_DAYS) return 'red';
  if (d < DEADLINE_AMBER_DAYS) return 'amber';
  return 'none';
}

const COLOR = { overdue: 'text-status-error', red: 'text-status-error', amber: 'text-status-warning', none: 'inherit' } as const;
const TITLE = {
  overdue: 'Deadline passed',
  red: `Under ${DEADLINE_RED_DAYS} days left`,
  amber: `Under ${DEADLINE_AMBER_DAYS} days left`,
  none: '',
} as const;

/** "12d" / "3d overdue", coloured red under 7 days (and overdue), amber under 30. */
export function DeadlineText({ deadline, done = false, withDate = false }:
  { deadline?: string | null; done?: boolean; withDate?: boolean }) {
  if (!deadline) return <>{withDate ? 'None' : 'No date'}</>;
  const level = deadlineLevel(deadline, done);
  const days = formatDays(deadline);
  const when = new Date(deadline);
  const date = isNaN(when.getTime()) ? deadline : when.toLocaleDateString();
  const text = withDate ? `${date} (${days})` : days;
  return (
    <span title={TITLE[level] || undefined} data-deadline={level}>
      <Box variant="span" color={COLOR[level]} fontWeight={level === 'none' || level === 'amber' ? 'normal' : 'bold'}>
        {text}
      </Box>
    </span>
  );
}

/** A campaign whose resources are all resolved isn't urgent, whatever its deadline. */
export function campaignDone(c: { totalResources: number; resolvedResources: number; status?: string }): boolean {
  return (c.totalResources > 0 && c.resolvedResources >= c.totalResources) || c.status === 'closed';
}
