import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';

const mockApiFetch = vi.fn();
let admin = true;
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
vi.mock('../AuthContext', () => ({ useAuth: () => ({ isAdmin: admin }) }));
import SnowTicketFields from '../SnowTicketFields';

const SUGGESTED = { channel: 'Event', category: 'Cloud & Hosting', subcategory: 'AWS' };
const unset = { configured: false, channel: '', category: '', subcategory: '', service: null, caller: null, impact: 2, urgency: 2, suggested: SUGGESTED };

describe('SnowTicketFields', () => {
  beforeEach(() => { mockApiFetch.mockReset(); admin = true; });

  it('pre-fills the suggested values until saved, and saves them', async () => {
    mockApiFetch.mockResolvedValueOnce(unset).mockResolvedValueOnce({ ...unset, ...SUGGESTED, configured: true, updatedBy: 'a@b' });
    render(<SnowTicketFields />);
    expect(await screen.findByDisplayValue('Cloud & Hosting')).toBeTruthy();
    expect(screen.getByText(/Not applied until you save/)).toBeTruthy();
    fireEvent.click(screen.getByText('Save'));
    await screen.findByText(/New incidents will use these fields/);
    const [path, opts] = mockApiFetch.mock.calls[1];
    expect(path).toBe('/config/servicenow/ticket-defaults');
    expect(JSON.parse(opts.body)).toMatchObject({ channel: 'Event', category: 'Cloud & Hosting', subcategory: 'AWS', impact: 2, urgency: 2 });
  });

  it('shows saved references and is read-only for viewers', async () => {
    admin = false;
    mockApiFetch.mockResolvedValueOnce({ ...unset, ...SUGGESTED, configured: true,
      service: { sysId: 'c'.repeat(32), name: 'AWS - Curtin Account' }, caller: { sysId: '3'.repeat(32), name: 'AWS Integration' } });
    render(<SnowTicketFields />);
    expect(await screen.findByDisplayValue('AWS - Curtin Account')).toBeTruthy();
    expect(screen.getByDisplayValue('AWS Integration')).toBeTruthy();
    expect(screen.queryByText('Save')).toBeNull();
    expect(screen.getByText(/Only administrators/)).toBeTruthy();
    await waitFor(() => expect((screen.getByDisplayValue('Event') as HTMLInputElement).disabled).toBe(true));
  });
});
