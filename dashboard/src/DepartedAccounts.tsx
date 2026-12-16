import React, { useCallback, useEffect, useState } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Alert from '@cloudscape-design/components/alert';
import Table from '@cloudscape-design/components/table';
import Modal from '@cloudscape-design/components/modal';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { useAuth } from './AuthContext';

interface AccountRow {
  accountId: string;
  name?: string;
  orgStatus?: string;
  campaigns: number;
  resources: number;
}
interface DepartedRow extends AccountRow { restored?: boolean; }
interface ArchivedRow extends AccountRow { archivedAt?: string; archivedBy?: string; reason?: string; }
interface DepartedResponse {
  orgAvailable: boolean;
  orgError?: string | null;
  orgAccounts: number;
  autoCap: number;
  departed: DepartedRow[];
  archived: ArchivedRow[];
}

const STATUS_TEXT: Record<string, string> = {
  NOT_IN_ORGANIZATION: 'Not in organization',
  SUSPENDED: 'Suspended',
  PENDING_CLOSURE: 'Pending closure',
  CLOSED: 'Closed',
};
const statusText = (s?: string) => (s ? STATUS_TEXT[s] || s : '');
const REASON_TEXT: Record<string, string> = { 'left-organization': 'Left the organization' };
const accountLabel = (r: AccountRow) => (r.name ? `${r.name} (${r.accountId})` : r.accountId);
const when = (iso?: string) => (iso ? new Date(iso).toLocaleString() : '');

/**
 * Configuration card: accounts that left the AWS Organization.
 * Archiving hides their events everywhere and stops them being ticketed;
 * the daily job archives newly departed accounts on its own.
 */
export default function DepartedAccounts() {
  const { isAdmin } = useAuth();
  const [data, setData] = useState<DepartedResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);

  const load = useCallback(async () => {
    try { setData(await apiFetch('/accounts/departed')); setError(null); }
    catch (e: any) { setError(serverErrorMessage(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const post = async (path: string, body: object, done: (r: any) => string) => {
    setBusy(true);
    try {
      const r = await apiFetch(path, { method: 'POST', body: JSON.stringify(body) });
      setNotice(done(r)); setError(null);
      await load();
    } catch (e: any) { setError(serverErrorMessage(e)); }
    finally { setBusy(false); setConfirmAll(false); }
  };
  const archiveAll = () => post('/accounts/archive', { all: true },
    r => `Archived ${r.archived} account${r.archived === 1 ? '' : 's'}.`);
  const archiveOne = (id: string) => post('/accounts/archive', { accountIds: [id] },
    () => `Archived ${id}.`);
  const restore = (id: string) => post('/accounts/restore', { accountIds: [id] },
    () => `Restored ${id}. Its events show again, and the daily job won't archive it again.`);

  const departed = data?.departed ?? [];
  const archived = data?.archived ?? [];
  // Archive all leaves restored accounts alone (each has its own Archive).
  const bulk = departed.filter(d => !d.restored);
  const departedResources = bulk.reduce((n, d) => n + d.resources, 0);

  return (
    <Container header={
      <Header variant="h2"
        description="Accounts with Health events that AWS Organizations no longer lists as active. Archived accounts are hidden from every page and never ticketed. The daily job archives newly departed accounts by itself."
        actions={isAdmin && bulk.length > 0 && (
          <Button variant="primary" loading={busy} disabled={!data?.orgAvailable}
            onClick={() => setConfirmAll(true)}>
            Archive all ({bulk.length})
          </Button>)}>
        Accounts that left the organization
      </Header>}>
      <SpaceBetween size="m">
        {error && <Alert type="error">{error}</Alert>}
        {notice && <Alert type="success" dismissible onDismiss={() => setNotice(null)}>{notice}</Alert>}
        {data && !data.orgAvailable && (
          <Alert type="info">
            AWS Organizations can't be listed from this account, so departed accounts can't be found.
            Accounts archived earlier are still listed below.
          </Alert>)}

        <Table<DepartedRow>
          variant="embedded"
          loading={data === null && !error}
          loadingText="Checking AWS Organizations"
          header={<Header variant="h3" counter={`(${departed.length})`}>Departed, not archived</Header>}
          items={departed}
          trackBy="accountId"
          empty={<Box color="text-body-secondary">No departed accounts with events.</Box>}
          columnDefinitions={[
            { id: 'account', header: 'Account', cell: r => accountLabel(r) },
            { id: 'status', header: 'Organization status', cell: r => statusText(r.orgStatus) },
            { id: 'campaigns', header: 'Campaigns', cell: r => r.campaigns },
            { id: 'resources', header: 'Resources', cell: r => r.resources },
            { id: 'note', header: '', cell: r => (r.restored ? 'Restored earlier: kept visible until archived on its own' : '') },
            ...(isAdmin ? [{ id: 'act', header: '', cell: (r: DepartedRow) => (
              <Button variant="inline-link" disabled={busy} ariaLabel={`Archive ${r.accountId}`}
                onClick={() => archiveOne(r.accountId)}>Archive</Button>) }] : []),
          ]}
        />

        <Table<ArchivedRow>
          variant="embedded"
          header={<Header variant="h3" counter={`(${archived.length})`}>Archived accounts</Header>}
          items={archived}
          trackBy="accountId"
          empty={<Box color="text-body-secondary">No archived accounts.</Box>}
          columnDefinitions={[
            { id: 'account', header: 'Account', cell: r => accountLabel(r) },
            { id: 'when', header: 'Archived', cell: r => when(r.archivedAt) },
            { id: 'by', header: 'By', cell: r => r.archivedBy || '' },
            { id: 'reason', header: 'Why', cell: r => [REASON_TEXT[r.reason || ''] || r.reason, statusText(r.orgStatus)].filter(Boolean).join(': ') },
            { id: 'campaigns', header: 'Campaigns', cell: r => r.campaigns },
            { id: 'resources', header: 'Resources', cell: r => r.resources },
            ...(isAdmin ? [{ id: 'act', header: '', cell: (r: ArchivedRow) => (
              <Button variant="inline-link" disabled={busy} ariaLabel={`Restore ${r.accountId}`}
                onClick={() => restore(r.accountId)}>Restore</Button>) }] : []),
          ]}
        />
        {!isAdmin && <Box variant="small">Only administrators can archive or restore accounts.</Box>}
      </SpaceBetween>

      <Modal visible={confirmAll} onDismiss={() => setConfirmAll(false)}
        header={`Archive ${bulk.length} departed account${bulk.length === 1 ? '' : 's'}?`}
        footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
          <Button variant="link" onClick={() => setConfirmAll(false)}>Cancel</Button>
          <Button variant="primary" loading={busy} onClick={archiveAll}>Archive all</Button>
        </SpaceBetween></Box>}>
        Their {departedResources} resource{departedResources === 1 ? '' : 's'} will be hidden from
        every page and never ticketed. Nothing is deleted: any account can be restored from this card.
      </Modal>
    </Container>
  );
}
