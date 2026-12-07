import React, { useEffect, useState } from 'react';
import Tabs from '@cloudscape-design/components/tabs';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import FormField from '@cloudscape-design/components/form-field';
import Input from '@cloudscape-design/components/input';
import Button from '@cloudscape-design/components/button';
import AttributeEditor from '@cloudscape-design/components/attribute-editor';
import RadioGroup from '@cloudscape-design/components/radio-group';
import Alert from '@cloudscape-design/components/alert';
import StatusIndicator from '@cloudscape-design/components/status-indicator';
import { apiFetch } from './api';
import ResourceLifecycleTab from './ResourceLifecycleTab';
import Autosuggest from '@cloudscape-design/components/autosuggest';
import Select from '@cloudscape-design/components/select';
import ExpandableSection from '@cloudscape-design/components/expandable-section';
import Box from '@cloudscape-design/components/box';

interface TestAccount { accountId: string; name: string; registered: boolean; jiraProject: string; }

/** Named synthetic accounts (GET /api/test/accounts). */
function useTestAccounts(): TestAccount[] {
  const [accounts, setAccounts] = useState<TestAccount[]>([]);
  useEffect(() => {
    apiFetch('/test/accounts').then((d: any) => setAccounts(d.accounts || [])).catch(() => {});
  }, []);
  return accounts;
}

type Tag = { key: string; value: string };

/** Services the event generator builds realistic resource ARNs for. */
export const TEST_SERVICES = ['EC2', 'RDS', 'EKS', 'LAMBDA', 'ELASTICACHE', 'S3'];

export const defaultEventType = (service: string) => `AWS_${service}_PLANNED_LIFECYCLE_EVENT`;

const PLATFORM_NAMES: Record<string, string> = { jira: 'Jira', servicenow: 'ServiceNow' };
const RECORD_TYPES: Record<string, string> = { incident: 'incident', change_request: 'change request' };
const SOURCE_NAMES: Record<string, string> = {
  ROUTING_DEFAULT: 'default routing', account: 'account mapping', tag: 'tag mapping',
  default: 'default routing', service: 'service routing',
};

function sourceName(key?: string): string {
  if (!key) return '';
  if (SOURCE_NAMES[key]) return SOURCE_NAMES[key];
  if (key.startsWith('ROUTING#')) return 'account mapping';
  if (key.startsWith('SERVICE_ROUTING#')) return 'service routing';
  if (key.startsWith('TAG_ROUTING#')) return 'tag mapping';
  return key;
}

/** One line per enabled platform: where a ticket for this test would go. */
export function describeTargets(result: any): { platform: string; text: string; ok: boolean }[] {
  const enabled: string[] = result?.enabledPlatforms?.length ? result.enabledPlatforms : Object.keys(result?.platforms || {});
  return enabled.map(p => {
    const t = result?.platforms?.[p];
    const name = PLATFORM_NAMES[p] || p;
    if (!t) return { platform: name, ok: false, text: 'no routing target configured, so no ticket would be created' };
    const via = sourceName(t.inheritedFrom || result.resolvedBy);
    if (p === 'servicenow') {
      const group = t.assignmentGroupName || `assignment group ${t.assignmentGroupId}`;
      return { platform: name, ok: true, text: `${RECORD_TYPES[t.recordType] || t.recordType || 'record'} for ${group}${via ? ` (from ${via})` : ''}` };
    }
    return { platform: name, ok: true, text: `${t.issueType || 'issue'} in project ${t.project}${via ? ` (from ${via})` : ''}` };
  });
}

function TagEditor({ items, onChange, empty, keyHint, valueHint }:
  { items: Tag[]; onChange: (t: Tag[]) => void; empty: string; keyHint: string; valueHint: string }) {
  const set = (idx: number, patch: Partial<Tag>) => onChange(items.map((t, i) => (i === idx ? { ...t, ...patch } : t)));
  return (
    <AttributeEditor
      items={items}
      onAddButtonClick={() => onChange([...items, { key: '', value: '' }])}
      onRemoveButtonClick={({ detail: { itemIndex } }) => onChange(items.filter((_, i) => i !== itemIndex))}
      addButtonText="Add tag"
      removeButtonText="Remove"
      empty={empty}
      definition={[
        { label: 'Key', control: (item, idx) => <Input value={item.key} onChange={({ detail }) => set(idx, { key: detail.value })} placeholder={keyHint} /> },
        { label: 'Value', control: (item, idx) => <Input value={item.value} onChange={({ detail }) => set(idx, { value: detail.value })} placeholder={valueHint} /> },
      ]}
    />
  );
}

const asObject = (tags: Tag[]) => Object.fromEntries(tags.filter(t => t.key).map(t => [t.key, t.value]));

export function GenerateTestTab() {
  const [service, setService] = useState('EC2');
  const [accountId, setAccountId] = useState('');
  const testAccounts = useTestAccounts();
  useEffect(() => {
    if (!accountId && testAccounts.length) setAccountId(testAccounts[0].accountId);
  }, [testAccounts]);
  const [resourceTags, setResourceTags] = useState<Tag[]>([]);
  const [accountTags, setAccountTags] = useState<Tag[]>([]);
  const [eventTypeCode, setEventTypeCode] = useState('');
  const [mode, setMode] = useState<'dry' | 'pipeline'>('dry');
  const [result, setResult] = useState<{ mode: 'dry' | 'pipeline'; data: any } | null>(null);
  const [loading, setLoading] = useState(false);

  const accountName = testAccounts.find(a => a.accountId === accountId)?.name;
  const accountValid = /^\d{12}$/.test(accountId);

  const run = async () => {
    setLoading(true);
    setResult(null);
    const payload = { service, accountId, resourceTags: asObject(resourceTags), accountTags: asObject(accountTags),
      eventTypeCode: eventTypeCode.trim() || defaultEventType(service) };
    try {
      const data = mode === 'dry'
        ? await apiFetch('/test/route', { method: 'POST', body: JSON.stringify(payload) })
        : await apiFetch('/generate-events', { method: 'POST', body: JSON.stringify({ singleEvent: payload }) });
      setResult({ mode, data });
    } catch (e: any) {
      setResult({ mode, data: { error: e.message } });
    } finally {
      setLoading(false);
    }
  };

  return (
    <SpaceBetween size="l">
      <Container header={<Header variant="h2" description="Send a synthetic AWS Health event for a test account and see where its ticket goes.">Generate Test</Header>}>
        <SpaceBetween size="m">
          <FormField label="Service">
            <Select
              selectedOption={{ value: service, label: service }}
              options={TEST_SERVICES.map(v => ({ value: v, label: v }))}
              onChange={({ detail }) => setService(detail.selectedOption.value!)}
            />
          </FormField>
          <FormField label="Account" description="Search by name or number, or type any 12-digit account ID."
            constraintText={accountName ? `${accountName} (${accountId})` : undefined}
            errorText={accountId && !accountValid ? 'Account IDs are 12 digits.' : undefined}>
            <Autosuggest
              value={accountId}
              onChange={({ detail }) => setAccountId(detail.value)}
              options={testAccounts.map(a => ({ value: a.accountId, label: `${a.name} (${a.accountId})`, filteringTags: [a.name] }))}
              filteringType="auto"
              placeholder="Search accounts"
              enteredTextLabel={v => `Use "${v}"`}
              empty="No test accounts"
            />
          </FormField>
          <ExpandableSection headerText="Advanced">
            <SpaceBetween size="m">
              <FormField label="Event type code" description="Leave blank for the service's planned lifecycle event.">
                <Input value={eventTypeCode} onChange={({ detail }) => setEventTypeCode(detail.value)} placeholder={defaultEventType(service)} />
              </FormField>
              <FormField label="Account tags">
                <TagEditor items={accountTags} onChange={setAccountTags} empty="No account tags" keyHint="Owner" valueHint="cloud-platform" />
              </FormField>
              <FormField label="Resource tags">
                <TagEditor items={resourceTags} onChange={setResourceTags} empty="No resource tags" keyHint="Team" valueHint="platform" />
              </FormField>
              <FormField label="Type of run">
                <RadioGroup
                  value={mode}
                  onChange={({ detail }) => setMode(detail.value as 'dry' | 'pipeline')}
                  items={[
                    { value: 'dry', label: 'Dry run', description: 'Show where the ticket would go. Nothing is created.' },
                    { value: 'pipeline', label: 'Full pipeline', description: 'Send the event through Compass and create a real ticket in the ITSM.' },
                  ]}
                />
              </FormField>
            </SpaceBetween>
          </ExpandableSection>
          <Button variant="primary" onClick={run} loading={loading} disabled={!accountValid}>
            {mode === 'dry' ? 'Create ticket (dry run)' : 'Create ticket'}
          </Button>
        </SpaceBetween>
      </Container>

      {result && (
        <Container header={<Header variant="h2">{result.mode === 'dry' ? 'Dry run result' : 'Test event sent'}</Header>}>
          {result.data.error ? (
            <Alert type="error">{result.data.error}</Alert>
          ) : result.mode === 'dry' ? (
            <SpaceBetween size="s">
              <Box>For {result.data.accountName || accountName || accountId}, a ticket would be created in:</Box>
              {describeTargets(result.data).map(t => (
                <StatusIndicator key={t.platform} type={t.ok ? 'success' : 'warning'}>
                  <b>{t.platform}:</b> {t.text}
                </StatusIndicator>
              ))}
              <Box variant="small">Nothing was created. Choose Full pipeline under Advanced to create a real ticket.</Box>
            </SpaceBetween>
          ) : (
            <SpaceBetween size="s">
              <StatusIndicator type="success">Sent {result.data.published} test event(s). The ticket appears within a minute or so.</StatusIndicator>
              <Box variant="small">Click Sync on Health Events to see it. If the Alert Approvals whitelist is on and this alert type isn't approved, the event is recorded but held back, and no ticket is created.</Box>
            </SpaceBetween>
          )}
        </Container>
      )}
    </SpaceBetween>
  );
}

function BulkGenerationTab() {
  const [count, setCount] = useState('10');
  const [generating, setGenerating] = useState(false);
  const [result, setResult] = useState<{ type: 'success' | 'error'; msg: string } | null>(null);

  const generate = async () => {
    setGenerating(true);
    setResult(null);
    try {
      const r = await apiFetch('/generate-events', {
        method: 'POST',
        body: JSON.stringify({ count: parseInt(count) }),
      });
      setResult({ type: 'success', msg: `${r.published || r.count} events triggered across ${r.accounts ?? 10} named test accounts${r.namesRegistered ? ` (${r.namesRegistered} account names registered)` : ''}. Click Sync to see them.` });
    } catch (e: any) {
      setResult({ type: 'error', msg: e.message });
    } finally {
      setGenerating(false);
    }
  };

  return (
    <Container header={<Header variant="h2">Bulk Event Generation</Header>}>
      <SpaceBetween size="m">
        <Alert type="info">Inject synthetic Health events into the pipeline, spread across the named test accounts (lt-finance-prod, lt-research-hpc, …). Their account names are registered automatically if not already mapped.</Alert>
        <RadioGroup
          value={count}
          onChange={({ detail }) => setCount(detail.value)}
          items={[
            { value: '10', label: '10 events' },
            { value: '100', label: '100 events' },
            { value: '1000', label: '1000 events' },
          ]}
        />
        <Button variant="primary" loading={generating} onClick={generate}>Generate Events</Button>
        {result && (
          <StatusIndicator type={result.type}>{result.msg}</StatusIndicator>
        )}
      </SpaceBetween>
    </Container>
  );
}

export default function Testing() {
  return (
    <SpaceBetween size="l">
      <Header variant="h1">Testing</Header>
      <Tabs
        tabs={[
          { label: 'Generate Test', id: 'generate-test', content: <GenerateTestTab /> },
          { label: 'Bulk Generation', id: 'bulk-generation', content: <BulkGenerationTab /> },
          { label: 'Resource Lifecycle', id: 'resource-lifecycle', content: <ResourceLifecycleTab /> },
        ]}
      />
    </SpaceBetween>
  );
}
