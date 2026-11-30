import React, { useEffect, useRef, useState } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import FormField from '@cloudscape-design/components/form-field';
import Input from '@cloudscape-design/components/input';
import Autosuggest from '@cloudscape-design/components/autosuggest';
import Select from '@cloudscape-design/components/select';
import Button from '@cloudscape-design/components/button';
import Alert from '@cloudscape-design/components/alert';
import Box from '@cloudscape-design/components/box';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import SpaceBetween from '@cloudscape-design/components/space-between';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { useAuth } from './AuthContext';

type Ref = { sysId: string; name: string } | null;
interface Fields { channel: string; category: string; subcategory: string; service: Ref; caller: Ref; impact: number; urgency: number; }

const LEVELS = [{ value: '1', label: '1 - High' }, { value: '2', label: '2 - Medium' }, { value: '3', label: '3 - Low' }];

/** Search-as-you-type picker for a ServiceNow service or user. */
function RefPicker({ kind, value, onChange, disabled }: { kind: 'service' | 'user'; value: Ref; onChange: (r: Ref) => void; disabled: boolean }) {
  const [text, setText] = useState(value?.name || '');
  const [options, setOptions] = useState<{ value: string; label: string; description?: string }[]>([]);
  const [status, setStatus] = useState<'finished' | 'loading' | 'error'>('finished');
  const [error, setError] = useState('');
  const seq = useRef(0);
  useEffect(() => { setText(value?.name || ''); }, [value?.sysId]);

  const load = async (q: string) => {
    if (q.trim().length < 2) { setOptions([]); return; }
    const n = ++seq.current;
    setStatus('loading');
    try {
      const r = await apiFetch(`/config/servicenow/lookup?type=${kind}&q=${encodeURIComponent(q)}`);
      if (n !== seq.current) return;
      setOptions((r.results || []).map((x: any) => ({ value: x.sysId, label: x.name, description: x.detail || undefined })));
      setStatus('finished');
    } catch (e: any) { if (n === seq.current) { setStatus('error'); setError(serverErrorMessage(e)); } }
  };

  return (
    <Autosuggest
      value={text}
      disabled={disabled}
      placeholder={kind === 'service' ? 'Search services, e.g. AWS' : 'Search users, e.g. AWS Integration'}
      options={options}
      filteringType="manual"
      statusType={status}
      loadingText="Searching ServiceNow…"
      errorText={error}
      empty={text.trim().length < 2 ? 'Type at least 2 characters' : 'No matches'}
      onChange={({ detail }) => { setText(detail.value); if (!detail.value) onChange(null); }}
      onLoadItems={({ detail }) => load(detail.filteringText)}
      onSelect={({ detail }) => {
        const o = options.find(x => x.value === detail.value);
        if (o) { onChange({ sysId: o.value, name: o.label }); setText(o.label); }
      }}
      enteredTextLabel={v => `Search for "${v}"`}
    />
  );
}

/** Configuration card: fields set on every ServiceNow incident Compass creates. */
export default function SnowTicketFields() {
  const { isAdmin } = useAuth();
  const [f, setF] = useState<Fields | null>(null);
  const [meta, setMeta] = useState<{ configured: boolean; updatedBy?: string; updatedAt?: string }>({ configured: false });
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    apiFetch('/config/servicenow/ticket-defaults').then((v: any) => {
      const s = v.configured ? {} : (v.suggested || {});   // pre-fill suggestions until first save
      setF({ channel: v.channel || s.channel || '', category: v.category || s.category || '', subcategory: v.subcategory || s.subcategory || '',
             service: v.service, caller: v.caller, impact: v.impact || 2, urgency: v.urgency || 2 });
      setMeta(v);
    }).catch(e => setError(serverErrorMessage(e)));
  }, []);

  const set = (patch: Partial<Fields>) => { setF(prev => prev && { ...prev, ...patch }); setSaved(false); };
  const save = async () => {
    if (!f) return;
    setSaving(true); setError(null);
    try {
      const v = await apiFetch('/config/servicenow/ticket-defaults', { method: 'POST', body: JSON.stringify(f) });
      setMeta(v); setSaved(true);
    } catch (e: any) { setError(serverErrorMessage(e)); }
    finally { setSaving(false); }
  };

  const ro = !isAdmin || !f;
  return (
    <Container header={<Header variant="h2" description="Set on every ServiceNow incident Compass creates. Leave a field empty to leave it unset."
      actions={isAdmin && <Button variant="primary" loading={saving} disabled={!f} onClick={save}>Save</Button>}>
      ServiceNow ticket fields</Header>}>
      <SpaceBetween size="m">
        {error && <Alert type="error">{error}</Alert>}
        {saved && <Alert type="success">Saved. New incidents will use these fields.</Alert>}
        {!meta.configured && f && <Box variant="small">Pre-filled with the values Curtin's existing AWS incidents use. Not applied until you save.</Box>}
        <ColumnLayout columns={2}>
          <FormField label="Caller" description="Service account the incident is raised for.">
            <RefPicker kind="user" value={f?.caller || null} disabled={ro} onChange={caller => set({ caller })} />
          </FormField>
          <FormField label="Service" description="Business service (CMDB).">
            <RefPicker kind="service" value={f?.service || null} disabled={ro} onChange={service => set({ service })} />
          </FormField>
          <FormField label="Channel" description="Choice value, e.g. Event.">
            <Input value={f?.channel || ''} disabled={ro} onChange={({ detail }) => set({ channel: detail.value })} />
          </FormField>
          <FormField label="Category" description="Choice value, e.g. Cloud & Hosting.">
            <Input value={f?.category || ''} disabled={ro} onChange={({ detail }) => set({ category: detail.value })} />
          </FormField>
          <FormField label="Subcategory" description="Choice value, e.g. AWS.">
            <Input value={f?.subcategory || ''} disabled={ro} onChange={({ detail }) => set({ subcategory: detail.value })} />
          </FormField>
          <SpaceBetween size="s" direction="horizontal">
            <FormField label="Impact">
              <Select disabled={ro} options={LEVELS} selectedOption={LEVELS.find(l => l.value === String(f?.impact || 2)) || null}
                onChange={({ detail }) => set({ impact: Number(detail.selectedOption.value) })} />
            </FormField>
            <FormField label="Urgency">
              <Select disabled={ro} options={LEVELS} selectedOption={LEVELS.find(l => l.value === String(f?.urgency || 2)) || null}
                onChange={({ detail }) => set({ urgency: Number(detail.selectedOption.value) })} />
            </FormField>
          </SpaceBetween>
        </ColumnLayout>
        {meta.configured && meta.updatedBy && <Box variant="small">Last saved by {meta.updatedBy}{meta.updatedAt ? `, ${new Date(meta.updatedAt).toLocaleString()}` : ''}.</Box>}
        {!isAdmin && <Box variant="small">Only administrators can change these.</Box>}
        <Box variant="small" color="text-body-secondary">Applies to incidents only. Change requests keep their own fields.</Box>
      </SpaceBetween>
    </Container>
  );
}
