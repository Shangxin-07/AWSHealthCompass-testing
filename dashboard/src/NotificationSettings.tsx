import React, { useCallback, useEffect, useState } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Box from '@cloudscape-design/components/box';
import Button from '@cloudscape-design/components/button';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Alert from '@cloudscape-design/components/alert';
import Toggle from '@cloudscape-design/components/toggle';
import Input from '@cloudscape-design/components/input';
import FormField from '@cloudscape-design/components/form-field';
import Modal from '@cloudscape-design/components/modal';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import Autosuggest from '@cloudscape-design/components/autosuggest';
import Table from '@cloudscape-design/components/table';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { useAuth } from './AuthContext';

interface Settings {
  digestEnabled: boolean;
  deadlineAlertsEnabled: boolean;
  deadlineDays: number[];
  updatedBy?: string | null;
  updatedAt?: string | null;
  configured?: boolean;
  subscribers?: Recipient[] | null;
  suggestions?: { email: string; source: string }[];
  maxRecipients?: number;
  schedule?: { digest: string; deadlines: string };
}
interface Recipient { endpoint: string; confirmed: boolean; managed?: boolean }
interface Preview { kind: string; subject: string | null; text: string | null; counts: Record<string, number> }

/** "14, 3" -> [14, 3]; null when not 1-5 whole numbers 0-180. */
export function parseDays(text: string): number[] | null {
  const parts = text.split(/[\s,]+/).filter(Boolean);
  if (!parts.length || parts.length > 5 || !parts.every(p => /^\d{1,3}$/.test(p))) return null;
  const days = [...new Set(parts.map(Number))].sort((a, b) => b - a);
  return days.every(d => d <= 180) ? days : null;
}

export const looksLikeEmail = (v: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v.trim());

/** Configuration card: the weekly digest and approaching-deadline emails. */
export default function NotificationSettings() {
  const { isAdmin } = useAuth();
  const [s, setS] = useState<Settings | null>(null);
  const [days, setDays] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirmSend, setConfirmSend] = useState(false);
  const [newEmail, setNewEmail] = useState('');

  const show = (r: Settings) => { setS(r); setDays(r.deadlineDays.join(', ')); };
  const load = useCallback(async () => {
    try { show(await apiFetch('/notifications')); setError(null); }
    catch (e: any) { setError(serverErrorMessage(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const call = async (key: string, path: string, body: object) => {
    setBusy(key);
    try { const r = await apiFetch(path, { method: 'POST', body: JSON.stringify(body) }); setError(null); return r; }
    catch (e: any) { setError(serverErrorMessage(e)); return null; }
    finally { setBusy(null); }
  };
  const parsed = parseDays(days);
  const save = async (next: Partial<Settings>) => {
    if (!s || !parsed) return;
    const r = await call('save', '/notifications', {
      digestEnabled: next.digestEnabled ?? s.digestEnabled,
      deadlineAlertsEnabled: next.deadlineAlertsEnabled ?? s.deadlineAlertsEnabled,
      deadlineDays: next.deadlineDays ?? parsed,
    });
    if (r) { show(r); setNotice('Saved.'); }
  };
  const doPreview = async (kind: 'digest' | 'deadlines') => {
    const r = await call(`p:${kind}`, '/notifications/preview', { kind });
    if (r) setPreview(r);
  };
  const addRecipient = async () => {
    const email = newEmail.trim();
    const r = await call('add', '/notifications/recipients', { email });
    if (r) { show(r); setNewEmail(''); setNotice(`Added ${email}. SNS has emailed it a confirmation link; nothing arrives until someone clicks it.`); }
  };
  const removeRecipient = async (email: string) => {
    const r = await call(`rm:${email}`, '/notifications/recipients/remove', { email });
    if (r) { show(r); setNotice(`Removed ${email}.`); }
  };
  const sendDigest = async () => {
    setConfirmSend(false);
    const r = await call('send', '/notifications/send', { kind: 'digest' });
    if (r) setNotice(`Digest sent: "${r.subject}".`);
  };

  const subs = s?.subscribers;
  const unconfirmed = subs?.filter(x => !x.confirmed) ?? [];
  const daysChanged = !!s && !!parsed && parsed.join(',') !== s.deadlineDays.join(',');

  return (
    <Container header={
      <Header variant="h2" description="Plain-text emails to the Compass notifications topic.">
        Email notifications</Header>}>
      <SpaceBetween size="m">
        {error && <Alert type="error">{error}</Alert>}
        {notice && <Alert type="success" dismissible onDismiss={() => setNotice(null)}>{notice}</Alert>}
        {s === null && !error && <StatusIndicator type="loading">Loading</StatusIndicator>}
        {s && (<>
          {subs === null || subs === undefined
            ? <StatusIndicator type="warning">Couldn't read who these go to.</StatusIndicator>
            : (
              <Table<Recipient>
                variant="embedded"
                header={<Header variant="h3" counter={`(${subs.length})`}
                  description="Anyone subscribed to the notifications topic, however they were added. A group mailbox works too.">
                  Recipients</Header>}
                items={subs}
                trackBy="endpoint"
                empty={<Box>Nobody is subscribed, so nothing is sent.</Box>}
                columnDefinitions={[
                  { id: 'email', header: 'Address', cell: r => <a href={`mailto:${r.endpoint}`}>{r.endpoint}</a> },
                  { id: 'status', header: 'Status', cell: r => r.confirmed
                    ? <StatusIndicator>Confirmed</StatusIndicator>
                    : <StatusIndicator type="pending">Waiting for confirmation</StatusIndicator> },
                  { id: 'from', header: 'Added by', cell: r => r.managed ? 'Deployment (ops_alert_email)' : 'Dashboard or SNS' },
                  ...(isAdmin ? [{ id: 'remove', header: '', cell: (r: Recipient) => (
                    r.managed || !r.confirmed ? null
                      : <Button variant="inline-link" ariaLabel={`Remove ${r.endpoint}`} loading={busy === `rm:${r.endpoint}`}
                          disabled={!!busy} onClick={() => removeRecipient(r.endpoint)}>Remove</Button>) }] : []),
                ]}
              />)}
          {isAdmin && subs && (
            <FormField label="Add a recipient"
              description="Pick a suggested address (the deployment's ops address or people who use Compass) or type any address."
              errorText={newEmail.trim() && !looksLikeEmail(newEmail) ? 'Enter an email address.' : undefined}>
              <SpaceBetween direction="horizontal" size="xs">
                <div style={{ minWidth: 320 }}>
                  <Autosuggest value={newEmail} ariaLabel="Recipient email" placeholder="name@example.com or a group address"
                    enteredTextLabel={v => `Use: ${v}`} empty="No suggestions"
                    options={(s.suggestions ?? []).map(x => ({ value: x.email, description: x.source }))}
                    onChange={({ detail }) => setNewEmail(detail.value)} />
                </div>
                <Button loading={busy === 'add'} onClick={addRecipient}
                  disabled={!looksLikeEmail(newEmail) || !!busy || subs.length >= (s.maxRecipients ?? 25)}>Add</Button>
              </SpaceBetween>
            </FormField>)}
          {unconfirmed.length > 0 && (
            <Alert type="warning" header="Waiting for confirmation">
              {unconfirmed.map(x => x.endpoint).join(', ')} {unconfirmed.length === 1 ? "hasn't" : "haven't"} confirmed yet. Look for an
              email titled "AWS Notification - Subscription Confirmation" and click Confirm subscription. Nothing arrives until then.
              For a group mailbox, any member can confirm.
            </Alert>)}

          <SpaceBetween size="xs">
            <Toggle checked={s.digestEnabled} disabled={!isAdmin || !!busy}
              onChange={({ detail }) => save({ digestEnabled: detail.checked })}>
              Weekly digest ({s.schedule?.digest ?? 'Mondays'})
            </Toggle>
            <Box variant="small" color="text-body-secondary">
              Alert types waiting for approval, campaigns due in the next 30 days, routing gaps, new campaigns and
              archived accounts.
            </Box>
          </SpaceBetween>

          <SpaceBetween size="xs">
            <Toggle checked={s.deadlineAlertsEnabled} disabled={!isAdmin || !!busy}
              onChange={({ detail }) => save({ deadlineAlertsEnabled: detail.checked })}>
              Deadline alerts ({s.schedule?.deadlines ?? 'daily'})
            </Toggle>
            <Box variant="small" color="text-body-secondary">
              When a campaign with unresolved resources and no ticket gets within these many days of its deadline.
              Each campaign is alerted once per threshold.
            </Box>
            <FormField label="Alert when this many days are left"
              errorText={parsed ? undefined : 'Up to 5 whole numbers of days, 0-180, separated by commas.'}>
              <SpaceBetween direction="horizontal" size="xs">
                <Input value={days} disabled={!isAdmin || !s.deadlineAlertsEnabled} ariaLabel="Deadline alert days"
                  onChange={({ detail }) => setDays(detail.value)} />
                {isAdmin && <Button disabled={!daysChanged || !!busy} loading={busy === 'save'} onClick={() => save({})}>Save</Button>}
              </SpaceBetween>
            </FormField>
          </SpaceBetween>

          <SpaceBetween direction="horizontal" size="xs">
            <Button loading={busy === 'p:digest'} onClick={() => doPreview('digest')}>Preview digest</Button>
            <Button loading={busy === 'p:deadlines'} onClick={() => doPreview('deadlines')}>Preview deadline alert</Button>
            {isAdmin && <Button disabled={!subs?.length} loading={busy === 'send'} onClick={() => setConfirmSend(true)}>Send digest now</Button>}
          </SpaceBetween>
          {s.updatedBy && s.updatedAt && (
            <Box variant="small">Last changed by {s.updatedBy}, {new Date(s.updatedAt).toLocaleString()}</Box>)}
          {!isAdmin && <Box variant="small">Only administrators can change these.</Box>}
        </>)}
      </SpaceBetween>

      {preview && (
        <Modal visible size="large" onDismiss={() => setPreview(null)}
          header={preview.subject || (preview.kind === 'deadlines' ? 'No deadline alert due' : 'Preview')}
          footer={<Box float="right"><Button variant="primary" onClick={() => setPreview(null)}>Close</Button></Box>}>
          {preview.text
            ? <pre style={{ whiteSpace: 'pre-wrap', margin: 0, fontSize: 13 }}>{preview.text}</pre>
            : <Box>Nothing has crossed a threshold since the last alert, so tomorrow's run won't send one.</Box>}
          {preview.kind === 'digest' && (
            <Box variant="small" color="text-body-secondary" margin={{ top: 's' }}>
              The weekly email also counts routing gaps (a full resource scan, so not in this preview).
            </Box>)}
        </Modal>)}
      {confirmSend && (
        <Modal visible onDismiss={() => setConfirmSend(false)} header="Send the digest now?"
          footer={<Box float="right"><SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={() => setConfirmSend(false)}>Cancel</Button>
            <Button variant="primary" onClick={sendDigest}>Send</Button>
          </SpaceBetween></Box>}>
          This emails this week's digest to {subs?.map(x => x.endpoint).join(', ')} now. The Monday email still goes out as usual.
        </Modal>)}
    </Container>
  );
}
