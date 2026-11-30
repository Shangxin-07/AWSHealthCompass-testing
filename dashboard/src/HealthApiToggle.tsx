import React, { useCallback, useEffect, useState } from 'react';
import Container from '@cloudscape-design/components/container';
import Header from '@cloudscape-design/components/header';
import Toggle from '@cloudscape-design/components/toggle';
import Box from '@cloudscape-design/components/box';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Alert from '@cloudscape-design/components/alert';
import { apiFetch } from './api';
import { serverErrorMessage } from './errors';
import { useAuth } from './AuthContext';

interface Setting { enabled: boolean; updatedBy?: string | null; updatedAt?: string | null; }

/** "Read Health API events" switch: lets daily Reconciliation call the AWS Health API. */
export default function HealthApiToggle() {
  const { isAdmin } = useAuth();
  const [setting, setSetting] = useState<Setting | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try { setSetting(await apiFetch('/config/health-api')); setError(null); }
    catch (e: any) { setError(serverErrorMessage(e)); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const change = async (enabled: boolean) => {
    setSaving(true);
    try {
      setSetting(await apiFetch('/config/health-api', { method: 'POST', body: JSON.stringify({ enabled }) }));
      setError(null);
    } catch (e: any) { setError(serverErrorMessage(e)); }
    finally { setSaving(false); }
  };

  return (
    <Container header={<Header variant="h2">AWS Health API</Header>}>
      <SpaceBetween size="s">
        {error && <Alert type="error">{error}</Alert>}
        <Toggle checked={!!setting?.enabled} disabled={!isAdmin || saving || setting === null}
          onChange={({ detail }) => change(detail.checked)}>
          Read Health API events
        </Toggle>
        <Box variant="p" color="text-body-secondary">
          {setting?.enabled
            ? 'On. Daily Reconciliation reads organisation-wide events from the AWS Health API to catch anything EventBridge missed.'
            : 'Off. Reconciliation does not call the AWS Health API. Events still arrive through EventBridge. Turn this on only in the account that is the AWS Health delegated administrator.'}
        </Box>
        {setting?.updatedBy && setting.updatedAt && (
          <Box variant="small">Last changed by {setting.updatedBy}, {new Date(setting.updatedAt).toLocaleString()}</Box>)}
        {!isAdmin && <Box variant="small">Only administrators can change this.</Box>}
      </SpaceBetween>
    </Container>
  );
}
