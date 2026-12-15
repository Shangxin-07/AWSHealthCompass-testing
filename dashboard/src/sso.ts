/**
 * Entra ID sign-in through the Cognito hosted endpoints (OAuth code flow + PKCE).
 *
 * The dashboard never sees a password: it redirects to Cognito's /oauth2/authorize
 * with identity_provider=<ssoProvider>, Cognito hands off to Entra (SAML), and Entra
 * returns via Cognito to /auth/callback with a one-time code that is exchanged here.
 */
import { getConfig } from './config';

export const CALLBACK_PATH = '/auth/callback';
const KEY = 'compass.sso.pending';
const RETURN_KEY = 'compass.sso.return';

/** Only an in-app page link (#/page?view-state) — never a full URL. */
const safeReturn = (h: string) => (/^#\/[\w-]+(\?[^#]*)?$/.test(h) ? h : '');

/** The page (and filters) to go back to after the SSO round trip; read once. */
export function takeReturnHash(): string {
  const h = sessionStorage.getItem(RETURN_KEY) || '';
  sessionStorage.removeItem(RETURN_KEY);
  return safeReturn(h);
}

export function ssoEnabled(): boolean {
  const c = getConfig();
  return !!(c.cognitoDomain && c.ssoProvider);
}

const b64url = (bytes: Uint8Array) =>
  btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

function randomString(n = 32): string {
  const a = new Uint8Array(n);
  crypto.getRandomValues(a);
  return b64url(a);
}

export async function pkceChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier));
  return b64url(new Uint8Array(digest));
}

const redirectUri = () => `${window.location.origin}${CALLBACK_PATH}`;

/** Build the authorize URL and remember state + verifier for the callback. */
export async function buildAuthorizeUrl(): Promise<string> {
  const { cognitoDomain, ssoProvider, clientId } = getConfig();
  const state = randomString(16);
  const verifier = randomString(48);
  sessionStorage.setItem(KEY, JSON.stringify({ state, verifier }));
  // Keep a shared link's page and filters across the Entra round trip.
  const back = safeReturn(window.location.hash);
  if (back) sessionStorage.setItem(RETURN_KEY, back); else sessionStorage.removeItem(RETURN_KEY);
  const q = new URLSearchParams({
    identity_provider: ssoProvider!, response_type: 'code', client_id: clientId,
    redirect_uri: redirectUri(), scope: 'openid email profile', state,
    code_challenge: await pkceChallenge(verifier), code_challenge_method: 'S256',
  });
  return `${cognitoDomain}/oauth2/authorize?${q}`;
}

export async function startSso(): Promise<void> {
  window.location.assign(await buildAuthorizeUrl());
}

export interface SsoTokens { idToken: string; accessToken: string; refreshToken: string; }

export function isCallback(): boolean {
  return window.location.pathname === CALLBACK_PATH;
}

/** Finish the sign-in on /auth/callback. Throws an Error with a user-facing message. */
export async function completeSso(): Promise<SsoTokens> {
  const p = new URLSearchParams(window.location.search);
  const pending = (() => { try { return JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch { return null; } })();
  sessionStorage.removeItem(KEY);
  if (p.get('error')) {
    throw new Error(friendlyError(p.get('error_description') || p.get('error') || ''));
  }
  const code = p.get('code');
  if (!code || !pending || p.get('state') !== pending.state) {
    throw new Error('Sign-in could not be completed (it may have been started in another tab). Please try again.');
  }
  const { cognitoDomain, clientId } = getConfig();
  const resp = await fetch(`${cognitoDomain}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'authorization_code', client_id: clientId, code,
      redirect_uri: redirectUri(), code_verifier: pending.verifier,
    }),
  });
  if (!resp.ok) throw new Error('Sign-in could not be completed. Please try again.');
  const t = await resp.json();
  return { idToken: t.id_token, accessToken: t.access_token, refreshToken: t.refresh_token };
}

/** Cognito wraps trigger errors as "PreTokenGeneration failed with error <msg>." */
export function friendlyError(desc: string): string {
  const m = desc.match(/failed with error (.*?)\.?\s*$/);
  return m ? m[1].replace(/\.$/, '') + '.' : desc || 'Sign-in failed.';
}

/** Also end the Cognito hosted session, so the next SSO sign-in isn't silent. */
export function logoutUrl(): string {
  const { cognitoDomain, clientId } = getConfig();
  const q = new URLSearchParams({ client_id: clientId, logout_uri: `${window.location.origin}/` });
  return `${cognitoDomain}/logout?${q}`;
}
