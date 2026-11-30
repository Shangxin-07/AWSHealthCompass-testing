/**
 * saveAll() stops at the first prerequisite failure (connection or platform
 * selection) instead of saving routing/dispatch against the wrong platform
 * and showing misleading follow-on errors.
 *
 * Harness copied from ConfigurationWizardAccountMapping.story120.test.tsx.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';

// ---------------------------------------------------------------------------
// Module mocks
// ---------------------------------------------------------------------------

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}));

vi.mock('../config', () => ({
  getConfig: () => ({
    userPoolId: 'fake-pool',
    clientId: 'fake-client',
    apiUrl: 'http://localhost:3000',
    region: 'us-east-1',
  }),
  loadConfig: vi.fn().mockResolvedValue({
    userPoolId: 'fake-pool',
    clientId: 'fake-client',
    apiUrl: 'http://localhost:3000',
    region: 'us-east-1',
  }),
}));

vi.mock('../PlatformContext', () => ({
  PlatformProvider: ({ children }: any) => <>{children}</>,
  usePlatformLabels: () => ({
    connectionTitle: 'JIRA Connection',
    projectLabel: 'JIRA Project',
    platform: 'jira',
    routingPlaceholder: 'CLOUDOPS',
    routingTarget: 'JIRA Project',
    bulkFormat: 'account_id,jira_project',
  }),
}));

import { apiFetch } from '../api';
import type { OnboardingConfig } from '../types';

const mockApiFetch = vi.mocked(apiFetch);

// Two distinct valid-format ServiceNow sys_ids (32 lowercase hex chars),
// matching the shape enforced backend-side.
const SNOW_SYS_ID_A = 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6';
const SNOW_SYS_ID_B = 'b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6a1';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function installHappyMock() {
  mockApiFetch.mockImplementation(async (path: string) => {
    if (path === '/config/integrations') return { platforms: [] };
    if (path === '/config/setup-timer') return { elapsed: 0, completed: false };
    if (path === '/config/setup-timer/start') return {};
    if (path === '/config/setup-timer/complete') return {};
    if (path === '/config/routing/validate') return { results: [] };
    if (path === '/config/routing/import') return { importId: 'imp-001' };
    if (path === '/config/routing/import/confirm') return {};
    if (path === '/config/dispatch') return {};
    if (path === '/config/activate') return {};
    return {};
  });
}

async function renderWizard(config: OnboardingConfig | null = null) {
  const { default: ConfigurationWizard } = await import('../ConfigurationWizard');
  const onSave = vi.fn();
  const result = render(<ConfigurationWizard config={config} onSave={onSave} />);
  return { ...result, onSave };
}

async function clickNext(user: ReturnType<typeof userEvent.setup>) {
  const next = await screen.findByRole('button', { name: /^Next$/ });
  await user.click(next);
}

/** Step 0 checkboxes: index 0 = JIRA, index 1 = ServiceNow (per
 * ConfigurationWizardPlatformInference.test.tsx's established convention). */
function getPlatformCheckboxes(container: HTMLElement): [HTMLInputElement, HTMLInputElement] {
  const checkboxes = container.querySelectorAll('input[type="checkbox"]');
  return [checkboxes[0] as HTMLInputElement, checkboxes[1] as HTMLInputElement];
}

/** Add one account mapping row via the wizard's manual-entry inputs + Add
 * button (Step 2 — Routing). Leave `proj` as '' to add a ServiceNow-only row.
 */
async function addMappingRow(
  user: ReturnType<typeof userEvent.setup>,
  acct: string,
  proj: string,
  snowGroup: string,
) {
  const acctInput = await screen.findByPlaceholderText('Account ID (12 digits)');
  await user.clear(acctInput);
  await user.type(acctInput, acct);

  if (proj) {
    const projInput = await screen.findByPlaceholderText('CLOUDOPS');
    await user.clear(projInput);
    await user.type(projInput, proj);
  }

  if (snowGroup) {
    const snowInput = await screen.findByPlaceholderText('Assignment Group ID');
    await user.clear(snowInput);
    await user.type(snowInput, snowGroup);
  }

  const addButton = screen.getByRole('button', { name: 'Add' });
  await user.click(addButton);
}

/** Advance from Step 0 to Step 2 (Routing), optionally enabling ServiceNow
 * on Step 0 first. */
async function advanceToRoutingStep(
  user: ReturnType<typeof userEvent.setup>,
  container: HTMLElement,
  { enableServiceNow }: { enableServiceNow: boolean },
) {
  if (enableServiceNow) {
    const [, snowCb] = getPlatformCheckboxes(container);
    await user.click(snowCb);
  }
  await clickNext(user); // 0 -> 1 (Connection)
  await clickNext(user); // 1 -> 2 (Routing)
  await screen.findByText(/Account Mappings/);
}

/** Advance from Routing (Step 2) all the way through Dispatch + Review and
 * submit. Step 2 -> 3 triggers `/config/routing/validate`. */
async function advanceFromRoutingAndSubmit(user: ReturnType<typeof userEvent.setup>) {
  await clickNext(user); // 2 -> 3 (Dispatch) — triggers routing validate
  await screen.findByText('Which Health events should create tickets?');
  await clickNext(user); // 3 -> 4 (Review)
  await screen.findByText('Configuration Summary');
  const submit = await screen.findByRole('button', { name: /Save & Activate/i });
  await user.click(submit);
}

function wasCalled(path: string): boolean {
  return mockApiFetch.mock.calls.some(c => c[0] === path);
}

/** Parse the JSON body sent to POST /config/routing/import into the
 * account-mapping array (the payload's `data` field is itself a JSON
 * string — matches `saveAll()`'s `data: JSON.stringify(validMappings.map(...))`). */
function importedMappings(): any[] {
  const call = mockApiFetch.mock.calls.find(c => c[0] === '/config/routing/import');
  if (!call) throw new Error('POST /config/routing/import was never called');
  const outerBody = JSON.parse((call[1] as any).body);
  expect(outerBody.format).toBe('json');
  return JSON.parse(outerBody.data);
}

function findMapping(mappings: any[], accountId: string): any {
  const m = mappings.find(x => x.accountId === accountId);
  if (!m) throw new Error(`No mapping found for accountId ${accountId} in ${JSON.stringify(mappings)}`);
  return m;
}

describe('ConfigurationWizard saveAll() — prerequisite failures stop the save', () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it('stops after a failed platform selection and shows the server message', async () => {
    mockApiFetch.mockImplementation(async (path: string, opts?: any) => {
      if (path === '/config/integrations' && opts?.method === 'PUT') {
        throw new Error('API 400: {"error": {"code": "CFG_PLATFORM_NOT_VALIDATED", "message": "Connection must be validated: servicenow"}}');
      }
      if (path === '/config/integrations') return { platforms: [] };
      if (path === '/config/setup-timer') return { elapsed: 0, completed: false };
      return {};
    });
    const user = userEvent.setup();
    const { container, onSave } = await renderWizard();
    await advanceToRoutingStep(user, container, { enableServiceNow: true });
    await addMappingRow(user, '111111111111', '', SNOW_SYS_ID_A);
    await advanceFromRoutingAndSubmit(user);

    expect(await screen.findByText(/Platform selection: Connection must be validated: servicenow Nothing else was saved\./)).toBeTruthy();
    expect(screen.queryByText(/API 400/)).toBeNull();
    for (const p of ['/config/routing/default', '/config/routing/import', '/config/routing/strategy', '/config/dispatch', '/config/activate']) {
      expect(wasCalled(p)).toBe(false);
    }
    expect(onSave).not.toHaveBeenCalled();
  });
});
