import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
vi.mock('../ResourceLifecycleTab', () => ({ default: () => null }));
import { GenerateTestTab, describeTargets, defaultEventType } from '../Testing';

const accounts = { accounts: [{ accountId: '600000000001', name: 'lt-finance-prod', registered: true, jiraProject: '' }] };
const dry = {
  enabledPlatforms: ['servicenow'], accountName: 'lt-finance-prod', resolvedBy: 'account',
  platforms: { servicenow: { assignmentGroupId: 'g1', assignmentGroupName: 'CPO Platforms Operations',
    recordType: 'incident', inheritedFrom: 'ROUTING_DEFAULT' } },
};

describe('Generate Test', () => {
  beforeEach(() => mockApiFetch.mockReset());

  it('defaults to EC2 and a dry run, and shows where the ticket would go', async () => {
    mockApiFetch.mockImplementation((path: string) =>
      Promise.resolve(path === '/test/accounts' ? accounts : dry));
    render(<GenerateTestTab />);
    expect(screen.getByText('EC2')).toBeTruthy();
    expect(await screen.findByText('lt-finance-prod (600000000001)')).toBeTruthy();   // name under the field
    fireEvent.click(screen.getByText('Create ticket (dry run)'));
    expect(await screen.findByText(/incident for CPO Platforms Operations \(from default routing\)/)).toBeTruthy();
    const [path, init] = mockApiFetch.mock.calls.find(c => c[0] === '/test/route')!;
    expect(path).toBe('/test/route');
    expect(JSON.parse(init.body)).toMatchObject({ service: 'EC2', accountId: '600000000001',
      eventTypeCode: 'AWS_EC2_PLANNED_LIFECYCLE_EVENT' });
  });

  it('keeps advanced options folded away until opened, and full pipeline creates a ticket', async () => {
    mockApiFetch.mockImplementation((path: string) =>
      Promise.resolve(path === '/test/accounts' ? accounts : { published: 1 }));
    render(<GenerateTestTab />);
    await screen.findByText('lt-finance-prod (600000000001)');
    fireEvent.click(screen.getByText('Advanced'));
    fireEvent.click(screen.getByText('Full pipeline'));
    fireEvent.click(screen.getByText('Create ticket'));
    await waitFor(() => expect(mockApiFetch.mock.calls.some(c => c[0] === '/generate-events')).toBe(true));
    expect(await screen.findByText(/Sent 1 test event/)).toBeTruthy();
  });
});

describe('describeTargets', () => {
  it('describes each enabled platform, and flags a missing target', () => {
    expect(defaultEventType('RDS')).toBe('AWS_RDS_PLANNED_LIFECYCLE_EVENT');
    const both = describeTargets({ enabledPlatforms: ['jira', 'servicenow'], resolvedBy: 'account',
      platforms: { jira: { project: 'OPS', issueType: 'Task' } } });
    expect(both[0]).toEqual({ platform: 'Jira', ok: true, text: 'Task in project OPS (from account mapping)' });
    expect(both[1].ok).toBe(false);
  });
});
