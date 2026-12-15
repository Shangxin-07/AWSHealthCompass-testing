import { useEffect, useMemo, useState } from 'react';
import type { TableProps } from '@cloudscape-design/components/table';
import { hashParam, setHashParams } from './hashRoute';

export type Comparators<T> = Record<string, (a: T, b: T) => number>;

/** Compare dates; missing / invalid dates sort last. */
export function byDate<T>(get: (t: T) => string | undefined) {
  return (a: T, b: T) => {
    const x = Date.parse(get(a) || ''), y = Date.parse(get(b) || '');
    if (Number.isNaN(x) && Number.isNaN(y)) return 0;
    if (Number.isNaN(x)) return 1;
    if (Number.isNaN(y)) return -1;
    return x - y;
  };
}

export function byText<T>(get: (t: T) => string | undefined) {
  return (a: T, b: T) => (get(a) || '').localeCompare(get(b) || '', undefined, { numeric: true, sensitivity: 'base' });
}

/**
 * Client-side sorting for a Cloudscape Table, kept in the URL (sort, desc).
 * Columns are sortable when their `sortingField` is a key of `comparators`.
 */
export function useSort<T>(items: T[], comparators: Comparators<T>) {
  const [field, setField] = useState(() => (hashParam('sort') in comparators ? hashParam('sort') : ''));
  const [desc, setDesc] = useState(() => hashParam('desc') === '1');
  useEffect(() => { setHashParams({ sort: field, desc: field && desc ? '1' : '' }); }, [field, desc]);

  const sorted = useMemo(() => {
    const cmp = comparators[field];
    if (!cmp) return items;
    const out = [...items].sort(cmp);   // Array.sort is stable
    return desc ? out.reverse() : out;
  }, [items, field, desc]);  // comparators are static per page

  return {
    sorted,
    tableProps: {
      sortingColumn: field ? { sortingField: field } : undefined,
      sortingDescending: desc,
      onSortingChange: ({ detail }: { detail: TableProps.SortingState<T> }) => {
        setField(detail.sortingColumn.sortingField || '');
        setDesc(detail.isDescending ?? false);
      },
    } as Pick<TableProps<T>, 'sortingColumn' | 'sortingDescending' | 'onSortingChange'>,
  };
}
