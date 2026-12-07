import React, { useState, useEffect } from 'react';
import Header from '@cloudscape-design/components/header';
import SpaceBetween from '@cloudscape-design/components/space-between';
import Container from '@cloudscape-design/components/container';
import Box from '@cloudscape-design/components/box';
import Table from '@cloudscape-design/components/table';
import Alert from '@cloudscape-design/components/alert';
import Spinner from '@cloudscape-design/components/spinner';
import BarChart from '@cloudscape-design/components/bar-chart';
import ColumnLayout from '@cloudscape-design/components/column-layout';
import Link from '@cloudscape-design/components/link';
import Button from '@cloudscape-design/components/button';
import { apiFetch } from './api';

interface CoverageData {
  coveragePercent: number;
  totalResources: number;
  routedResources: number;
  /** Resources actually sent for ticketing (total minus held back). */
  sentResources?: number;
  heldBackCampaigns?: number;
  breakdown: { resourceTag: number; accountTag: number; account: number; service?: number; default: number;
    failed: number; heldBack?: number };
  message: string;
}

interface UnroutableResource {
  resourceArn: string;
  accountId: string;
  campaignId: string;
  reason: string;
  service: string;
}

interface UnroutableData {
  unroutableCount: number;
  heldBackCount?: number;
  resources: UnroutableResource[];
}

interface RecheckResult { checked: number; rerouted: number; stillFailing: number; partial: boolean; }

export default function RoutingHealth({ isAdmin = false }: { isAdmin?: boolean }) {
  const [coverage, setCoverage] = useState<CoverageData | null>(null);
  const [rechecking, setRechecking] = useState(false);
  const [recheck, setRecheck] = useState<RecheckResult | { error: string } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [unroutable, setUnroutable] = useState<UnroutableData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const [cov, unr] = await Promise.all([
          apiFetch('/routing/coverage'),
          apiFetch('/routing/coverage/unroutable'),
        ]);
        setCoverage(cov);
        setUnroutable(unr);
      } catch (e: any) {
        setError(e.message);
      } finally {
        setLoading(false);
      }
    }
    load();
  }, [reloadKey]);

  const runRecheck = async () => {
    setRechecking(true);
    setRecheck(null);
    try {
      setRecheck(await apiFetch('/routing/coverage/recheck', { method: 'POST', body: '{}' }));
      setReloadKey(k => k + 1);
    } catch (e: any) {
      setRecheck({ error: e.message });
    } finally {
      setRechecking(false);
    }
  };

  if (loading && !coverage) return <Box textAlign="center" margin={{ top: 'xxxl' }}><Spinner size="large" /></Box>;
  if (error) return <Alert type="error">{error}</Alert>;
  if (!coverage) return null;

  const { coveragePercent, totalResources, breakdown, message } = coverage;
  const coverageColor = coveragePercent >= 80 ? 'text-status-success' : coveragePercent >= 50 ? 'text-status-warning' : 'text-status-error';
  const heldBack = breakdown.heldBack ?? 0;
  const sent = coverage.sentResources ?? totalResources;
  const showSuggestion = sent > 0 && (breakdown.failed / sent) > 0.1;

  return (
    <SpaceBetween size="l">
      <Header variant="h1" description="What happened to each affected resource: routed to a ticket target, held back by Alert Approvals, or failed routing.">
        Ticket Delivery
      </Header>

      {/* Coverage Metric */}
      <Container header={<Header variant="h2">Coverage</Header>}>
        {totalResources === 0 ? (
          <Alert type="info">{message || 'No routing data available yet.'}</Alert>
        ) : (
          <SpaceBetween size="m">
            <Box fontSize="display-l" fontWeight="bold" color={sent ? coverageColor : 'text-body-secondary'}>
              {sent ? `${coveragePercent}%` : '—'}
              <Box variant="small" color="text-body-secondary"> of sent resources routed ({coverage.routedResources}/{sent})</Box>
            </Box>
            <ColumnLayout columns={3} variant="text-grid">
              <div><Box variant="awsui-key-label">Routed</Box><Box variant="awsui-value-large">{coverage.routedResources}</Box></div>
              <div><Box variant="awsui-key-label">Held back (not approved)</Box><Box variant="awsui-value-large">{heldBack}</Box></div>
              <div><Box variant="awsui-key-label">Failed routing</Box><Box variant="awsui-value-large">{breakdown.failed}</Box></div>
            </ColumnLayout>
          </SpaceBetween>
        )}
      </Container>

      {heldBack > 0 && (
        <Alert type="info" header={`${heldBack} resource(s) held back by Alert Approvals`}>
          {coverage.heldBackCampaigns ? `${coverage.heldBackCampaigns} event(s) ` : 'Some events '}
          weren't sent because their alert type isn't approved (or another dispatch rule filtered them). They're recorded in Compass but no
          ticket was created, and they don't count as routing failures. Approve the alert type, or use Send now,
          in <Link href="#/alert-approvals">Alert Approvals</Link>.
        </Alert>
      )}

      {/* Breakdown Bar Chart */}
      {totalResources > 0 && (
        <Container header={<Header variant="h2">Routing Breakdown</Header>}>
          <BarChart
            series={[
              { title: 'Resource Tag', type: 'bar', data: [{ x: 'Routing', y: breakdown.resourceTag }], color: '#1b8a37' },
              { title: 'Account Tag', type: 'bar', data: [{ x: 'Routing', y: breakdown.accountTag }], color: '#0972d3' },
              { title: 'Account', type: 'bar', data: [{ x: 'Routing', y: breakdown.account }], color: '#007d8a' },
              { title: 'Service', type: 'bar', data: [{ x: 'Routing', y: breakdown.service ?? 0 }], color: '#7d4dcc' },
              { title: 'Default', type: 'bar', data: [{ x: 'Routing', y: breakdown.default }], color: '#d97706' },
              { title: 'Failed', type: 'bar', data: [{ x: 'Routing', y: breakdown.failed }], color: '#d91515' },
              { title: 'Held back', type: 'bar', data: [{ x: 'Routing', y: heldBack }], color: '#8c8c94' },
            ]}
            stackedBars
            horizontalBars
            hideFilter
            height={80}
            xScaleType="categorical"
            empty={<Box>No data</Box>}
            noMatch={<Box>No data</Box>}
          />
        </Container>
      )}

      {/* Suggestion Alert */}
      {/* Failures recorded before routing was set up stay until re-checked or re-sent. */}
      {showSuggestion && (
        <Alert type="warning">
          Over 10% of sent resources failed routing. Review your routing configuration — consider adding account mappings or tag routing rules.
        </Alert>
      )}

      {recheck && ('error' in recheck ? (
        <Alert type="error" header="Re-check failed" dismissible onDismiss={() => setRecheck(null)}>{recheck.error}</Alert>
      ) : (
        <Alert type={recheck.stillFailing ? 'warning' : 'success'} header="Routing re-checked" dismissible onDismiss={() => setRecheck(null)}>
          {recheck.checked === 0 ? 'Nothing to re-check.' : (
            <>{recheck.rerouted} of {recheck.checked} resource(s) now route with the current configuration
              {recheck.stillFailing ? `; ${recheck.stillFailing} still have no routing target` : ''}.</>
          )}
          {recheck.partial ? ' Not everything was checked in time; run it again for the rest.' : ''} No tickets were created.
        </Alert>
      ))}

      {/* Unroutable Resources Table */}
      {unroutable && unroutable.resources.length > 0 && (
        <Container header={<Header variant="h2" description="Sent, but no routing rule gave a ticket target when the event was processed."
          actions={isAdmin ? (
            <Button onClick={runRecheck} loading={rechecking} iconName="refresh">Re-check routing</Button>
          ) : undefined}>Routing failures ({unroutable.unroutableCount})</Header>}>
          <Table
            items={unroutable.resources}
            columnDefinitions={[
              { id: 'arn', header: 'Resource ARN', cell: (r) => <Box variant="code">{r.resourceArn}</Box> },
              { id: 'account', header: 'Account ID', cell: (r) => r.accountId },
              { id: 'service', header: 'Service', cell: (r) => r.service },
              { id: 'campaign', header: 'Campaign', cell: (r) => r.campaignId },
              { id: 'reason', header: 'Reason', cell: (r) => r.reason },
            ]}
            empty={<Box textAlign="center">No unroutable resources</Box>}
          />
        </Container>
      )}
    </SpaceBetween>
  );
}
