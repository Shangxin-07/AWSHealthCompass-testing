import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';

const mockApiFetch = vi.fn();
let admin = true;
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
vi.mock('../AuthContext', () => ({ useAuth: () => ({ isAdmin: admin }) }));
import HealthApiToggle from '../HealthApiToggle';

describe('HealthApiToggle', () => {
  beforeEach(() => { mockApiFetch.mockReset(); admin = true; });

  it('shows off by default and turns on', async () => {
    mockApiFetch.mockResolvedValueOnce({ enabled: false })
      .mockResolvedValueOnce({ enabled: true, updatedBy: 'a@b', updatedAt: '2026-11-30T03:00:00Z' });
    render(<HealthApiToggle />);
    expect(await screen.findByText(/Reconciliation does not call the AWS Health API/)).toBeTruthy();
    const box = screen.getByRole('checkbox') as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    await screen.findByText(/Daily Reconciliation reads organisation-wide events/);
    expect(mockApiFetch.mock.calls[1][0]).toBe('/config/health-api');
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual({ enabled: true });
    expect(screen.getByText(/Last changed by a@b/)).toBeTruthy();
  });

  it('is read-only for viewers', async () => {
    admin = false;
    mockApiFetch.mockResolvedValueOnce({ enabled: false });
    render(<HealthApiToggle />);
    await screen.findByText(/Only administrators/);
    await waitFor(() => expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true));
  });
});
