import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import React from 'react';

const mockApiFetch = vi.fn();
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
import RoutingHealth from '../RoutingHealth';

describe('Ticket Delivery', () => {
  it('shows held-back resources apart from routing failures', async () => {
    mockApiFetch.mockImplementation((path: string) => Promise.resolve(path.endsWith('/unroutable')
      ? { unroutableCount: 1, heldBackCount: 29, resources: [
          { resourceArn: 'arn:x', accountId: '3', campaignId: 'c', reason: 'No routing rule matched for account 3', service: 'EC2' }] }
      : { coveragePercent: 98.5, totalResources: 96, routedResources: 66, sentResources: 67, heldBackCampaigns: 4,
          breakdown: { resourceTag: 0, accountTag: 0, account: 57, service: 0, default: 9, failed: 1, heldBack: 29 }, message: null }));
    render(<RoutingHealth />);
    expect(await screen.findByText('Ticket Delivery')).toBeTruthy();
    expect(screen.getByText('29 resource(s) held back by Alert Approvals')).toBeTruthy();
    expect(screen.getByText('98.5%')).toBeTruthy();
    expect(screen.getByText(/of sent resources routed \(66\/67\)/)).toBeTruthy();
    expect(screen.getByText('Routing failures (1)')).toBeTruthy();
    expect(screen.queryByText(/Over 10% of sent resources failed routing/)).toBeNull();
  });
});

describe('Re-check routing', () => {
  it('re-checks for admins, reports the result and reloads', async () => {
    let failed = 3;
    mockApiFetch.mockReset().mockImplementation((path: string) => {
      if (path === '/routing/coverage/recheck') { failed = 0; return Promise.resolve({ checked: 3, rerouted: 3, stillFailing: 0, partial: false }); }
      return Promise.resolve(path.endsWith('/unroutable')
        ? { unroutableCount: failed, heldBackCount: 0, resources: failed ? [{ resourceArn: 'a', accountId: '1', campaignId: 'c', reason: 'r', service: 'EC2' }] : [] }
        : { coveragePercent: failed ? 0 : 100, totalResources: 3, routedResources: 3 - failed, sentResources: 3,
            breakdown: { resourceTag: 0, accountTag: 0, account: 0, default: 3 - failed, failed, heldBack: 0 }, message: null });
    });
    const { fireEvent } = await import('@testing-library/react');
    render(<RoutingHealth isAdmin />);
    fireEvent.click(await screen.findByText('Re-check routing'));
    expect(await screen.findByText(/3 of 3 resource\(s\) now route with the current configuration/)).toBeTruthy();
    expect(await screen.findByText('100%')).toBeTruthy();
  });

  it('hides the button from viewers', async () => {
    mockApiFetch.mockReset().mockImplementation((path: string) => Promise.resolve(path.endsWith('/unroutable')
      ? { unroutableCount: 1, heldBackCount: 0, resources: [{ resourceArn: 'a', accountId: '1', campaignId: 'c', reason: 'r', service: 'EC2' }] }
      : { coveragePercent: 0, totalResources: 1, routedResources: 0, sentResources: 1,
          breakdown: { resourceTag: 0, accountTag: 0, account: 0, default: 0, failed: 1, heldBack: 0 }, message: null }));
    render(<RoutingHealth />);
    await screen.findByText('Routing failures (1)');
    expect(screen.queryByText('Re-check routing')).toBeNull();
  });
});
