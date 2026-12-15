import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('../config', () => ({
  getConfig: () => ({ userPoolId: 'p', clientId: 'client1', apiUrl: '', region: 'ap-southeast-2',
    cognitoDomain: 'https://healthcompass-curtin.auth.ap-southeast-2.amazoncognito.com', ssoProvider: 'Entra' }),
}));
import { buildAuthorizeUrl, completeSso, friendlyError, pkceChallenge, ssoEnabled, logoutUrl, takeReturnHash } from '../sso';

const setUrl = (path: string) => window.history.replaceState(null, '', path);

describe('sso', () => {
  beforeEach(() => { sessionStorage.clear(); vi.restoreAllMocks(); setUrl('/'); });

  it('is enabled when the domain and provider are configured', () => {
    expect(ssoEnabled()).toBe(true);
  });

  it('computes the RFC 7636 S256 challenge', async () => {
    expect(await pkceChallenge('dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk'))
      .toBe('E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM');
  });

  it('builds the authorize URL for the Entra provider with PKCE', async () => {
    const u = new URL(await buildAuthorizeUrl());
    expect(u.origin + u.pathname).toBe('https://healthcompass-curtin.auth.ap-southeast-2.amazoncognito.com/oauth2/authorize');
    expect(u.searchParams.get('identity_provider')).toBe('Entra');
    expect(u.searchParams.get('redirect_uri')).toBe(`${window.location.origin}/auth/callback`);
    expect(u.searchParams.get('code_challenge_method')).toBe('S256');
    const pending = JSON.parse(sessionStorage.getItem('compass.sso.pending')!);
    expect(u.searchParams.get('state')).toBe(pending.state);
    expect(await pkceChallenge(pending.verifier)).toBe(u.searchParams.get('code_challenge'));
  });

  it('brings a shared link (page + filters) back after the round trip, once', async () => {
    setUrl('/#/campaigns?service=ACM&show=atRisk');
    await buildAuthorizeUrl();
    expect(takeReturnHash()).toBe('#/campaigns?service=ACM&show=atRisk');
    expect(takeReturnHash()).toBe('');
  });

  it('never returns to anything but an in-app page link', async () => {
    setUrl('/#//evil.example.com');
    await buildAuthorizeUrl();
    expect(takeReturnHash()).toBe('');
    sessionStorage.setItem('compass.sso.return', 'https://evil.example.com/');
    expect(takeReturnHash()).toBe('');
  });

  it('exchanges the code with the stored verifier', async () => {
    const u = new URL(await buildAuthorizeUrl());
    const pending = JSON.parse(sessionStorage.getItem('compass.sso.pending')!);
    setUrl(`/auth/callback?code=abc&state=${u.searchParams.get('state')}`);
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ id_token: 'i', access_token: 'a', refresh_token: 'r' }), { status: 200 }));
    expect(await completeSso()).toEqual({ idToken: 'i', accessToken: 'a', refreshToken: 'r' });
    const [url, init] = fetchMock.mock.calls[0] as any;
    expect(url).toMatch(/\/oauth2\/token$/);
    const body = new URLSearchParams(init.body.toString());
    expect(body.get('code')).toBe('abc');
    expect(body.get('code_verifier')).toBe(pending.verifier);
    expect(sessionStorage.getItem('compass.sso.pending')).toBeNull();
  });

  it('rejects a callback whose state does not match', async () => {
    await buildAuthorizeUrl();
    setUrl('/auth/callback?code=abc&state=forged');
    const fetchMock = vi.spyOn(globalThis, 'fetch');
    await expect(completeSso()).rejects.toThrow(/could not be completed/);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the role error from the pre-token trigger', async () => {
    await buildAuthorizeUrl();
    setUrl('/auth/callback?error=invalid_request&error_description=' + encodeURIComponent(
      "PreTokenGeneration failed with error You don't have a Compass role. Ask for Compass Admin or Compass Viewer in Entra ID.."));
    await expect(completeSso()).rejects.toThrow("You don't have a Compass role. Ask for Compass Admin or Compass Viewer in Entra ID.");
    expect(friendlyError('')).toBe('Sign-in failed.');
  });

  it('logs out of the hosted session back to the dashboard', () => {
    const u = new URL(logoutUrl());
    expect(u.pathname).toBe('/logout');
    expect(u.searchParams.get('logout_uri')).toBe(`${window.location.origin}/`);
  });
});
