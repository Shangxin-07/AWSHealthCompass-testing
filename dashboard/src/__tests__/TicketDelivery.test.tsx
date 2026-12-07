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
