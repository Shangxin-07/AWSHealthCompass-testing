import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';

const mockApiFetch = vi.fn();
let admin = true;
vi.mock('../api', () => ({ apiFetch: (...a: any[]) => mockApiFetch(...a) }));
vi.mock('../AuthContext', () => ({ useAuth: () => ({ isAdmin: admin }) }));
import NotificationSettings, { parseDays, looksLikeEmail } from '../NotificationSettings';

const OPS = 'ops-team@example.org';
const SETTINGS = {
  digestEnabled: true, deadlineAlertsEnabled: true, deadlineDays: [14, 3], configured: true,
  updatedBy: null, updatedAt: null, maxRecipients: 25,
  subscribers: [{ endpoint: OPS, confirmed: true, managed: true },
                { endpoint: 'pending@example.org', confirmed: false, managed: false },
                { endpoint: 'group@example.org', confirmed: true, managed: false }],
  suggestions: [{ email: 'person.one@example.org', source: 'Compass user' }],
  schedule: { digest: 'Mondays 08:00 Perth', deadlines: 'Daily 08:30 Perth' },
};

beforeEach(() => { mockApiFetch.mockReset(); admin = true; });

const card = () => createWrapper(document.body);

describe('parseDays / looksLikeEmail', () => {
  it('parses, dedupes and sorts days; rejects junk', () => {
    expect(parseDays('3, 14 3')).toEqual([14, 3]);
    expect(parseDays('')).toBeNull();
    expect(parseDays('1,2,3,4,5,6')).toBeNull();
    expect(parseDays('200')).toBeNull();
    expect(parseDays('2.5')).toBeNull();
  });
  it('accepts addresses, rejects other text', () => {
    expect(looksLikeEmail(' team@example.org ')).toBe(true);
    expect(looksLikeEmail('team@')).toBe(false);
    expect(looksLikeEmail('two words@example.org')).toBe(false);
  });
});

describe('NotificationSettings card', () => {
  it('shows recipients with status, and only lets confirmed dashboard-added ones be removed', async () => {
    mockApiFetch.mockResolvedValue(SETTINGS);
    render(<NotificationSettings />);
    expect(await screen.findByText(OPS)).toBeTruthy();
    expect(screen.getByText('Deployment (ops_alert_email)')).toBeTruthy();
    expect(screen.getAllByText('Waiting for confirmation').length).toBeGreaterThan(0);
    expect(screen.getByText(/pending@example.org hasn't confirmed yet/)).toBeTruthy();
    expect(screen.queryByLabelText(`Remove ${OPS}`)).toBeNull();
    expect(screen.queryByLabelText('Remove pending@example.org')).toBeNull();

    fireEvent.click(screen.getByLabelText('Remove group@example.org'));
    await waitFor(() => expect(mockApiFetch.mock.calls[1][0]).toBe('/notifications/recipients/remove'));
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual({ email: 'group@example.org' });
  });

  it('adds a typed group address', async () => {
    mockApiFetch.mockResolvedValue(SETTINGS);
    render(<NotificationSettings />);
    await screen.findByText(OPS);
    const auto = card().findAutosuggest()!;
    auto.setInputValue('cloud-team@example.org');
    fireEvent.click(screen.getByText('Add'));
    await waitFor(() => expect(mockApiFetch.mock.calls[1][0]).toBe('/notifications/recipients'));
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual({ email: 'cloud-team@example.org' });
    expect(await screen.findByText(/Added cloud-team@example.org/)).toBeTruthy();
  });

  it('offers discovered addresses as suggestions', async () => {
    mockApiFetch.mockResolvedValue(SETTINGS);
    render(<NotificationSettings />);
    await screen.findByText(OPS);
    const auto = card().findAutosuggest()!;
    auto.focus();
    auto.setInputValue('person');
    await waitFor(() => expect(auto.findDropdown().findOptions().length).toBeGreaterThan(0));
    const text = auto.findDropdown().getElement().textContent;
    expect(text).toContain('person.one@example.org');
    expect(text).toContain('Compass user');
  });

  it('saves deadline days and switches', async () => {
    mockApiFetch.mockResolvedValue(SETTINGS);
    render(<NotificationSettings />);
    await screen.findByText(OPS);
    card().findAllInputs().find(i => i.findNativeInput().getElement().getAttribute('aria-label') === 'Deadline alert days')!
      .setInputValue('30, 7');
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => expect(mockApiFetch.mock.calls[1][0]).toBe('/notifications'));
    expect(JSON.parse(mockApiFetch.mock.calls[1][1].body)).toEqual(
      { digestEnabled: true, deadlineAlertsEnabled: true, deadlineDays: [30, 7] });

    card().findToggle()!.findNativeInput().click();
    await waitFor(() => expect(mockApiFetch.mock.calls.length).toBe(3));
    expect(JSON.parse(mockApiFetch.mock.calls[2][1].body).digestEnabled).toBe(false);
  });

  it('previews the digest and sends it after confirming', async () => {
    mockApiFetch.mockResolvedValueOnce(SETTINGS)
      .mockResolvedValueOnce({ kind: 'digest', subject: 'Compass weekly summary: 2 due soon', text: 'NEEDS ATTENTION\n', counts: {} })
      .mockResolvedValueOnce({ sent: true, subject: 'Compass weekly summary: 2 due soon' });
    render(<NotificationSettings />);
    await screen.findByText(OPS);
    fireEvent.click(screen.getByText('Preview digest'));
    expect(await screen.findByText('Compass weekly summary: 2 due soon')).toBeTruthy();
    expect(screen.getByText(/NEEDS ATTENTION/)).toBeTruthy();
    fireEvent.click(within(card().findModal()!.findFooter()!.getElement()).getByText('Close'));

    fireEvent.click(screen.getByText('Send digest now'));
    const modal = card().findAllModals().find(m => m.isVisible())!;
    fireEvent.click(within(modal.findFooter()!.getElement()).getByText('Send'));
    expect(await screen.findByText(/Digest sent/)).toBeTruthy();
    expect(mockApiFetch.mock.calls[2][0]).toBe('/notifications/send');
  });

  it('is read-only for viewers', async () => {
    admin = false;
    mockApiFetch.mockResolvedValue(SETTINGS);
    render(<NotificationSettings />);
    await screen.findByText(OPS);
    expect(screen.queryByText('Add a recipient')).toBeNull();
    expect(screen.queryByText('Send digest now')).toBeNull();
    expect(screen.queryByLabelText('Remove group@example.org')).toBeNull();
    expect(screen.getByText('Preview digest')).toBeTruthy();
    expect(screen.getByText('Only administrators can change these.')).toBeTruthy();
  });
});
