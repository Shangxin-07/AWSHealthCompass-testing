import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import React from 'react';

const start = vi.fn().mockResolvedValue(undefined);
let ssoState: any;
vi.mock('../AuthContext', () => ({
  useAuth: () => ({ signIn: vi.fn(), completeNewPassword: vi.fn(), sso: ssoState }),
}));
import Login from '../Login';

describe('Login with Entra ID', () => {
  it('offers the SSO button and still the password form', () => {
    ssoState = { enabled: true, label: 'Sign in with Curtin', start, error: null };
    render(<Login />);
    fireEvent.click(screen.getByText('Sign in with Curtin'));
    expect(start).toHaveBeenCalled();
    expect(screen.getByText('Email')).toBeTruthy();
    expect(screen.getByText(/or sign in with a Compass password/)).toBeTruthy();
  });

  it('shows an SSO error, and no button when SSO is off', () => {
    ssoState = { enabled: false, label: '', start, error: "You don't have a Compass role." };
    render(<Login />);
    expect(screen.getByText("You don't have a Compass role.")).toBeTruthy();
    expect(screen.queryByText(/or sign in with a Compass password/)).toBeNull();
  });
});
