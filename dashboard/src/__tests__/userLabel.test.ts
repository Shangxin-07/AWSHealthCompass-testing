import { describe, it, expect } from 'vitest';
import { userLabel } from '../AuthContext';

describe('userLabel', () => {
  it('prefers the Entra display name, else the email/UPN', () => {
    expect(userLabel({ email: '123456X@example.edu', name: 'Jane Citizen' })).toBe('Jane Citizen');
    expect(userLabel({ email: 'admin@example.com', name: '' })).toBe('admin@example.com');
    expect(userLabel({ email: 'admin@example.com' })).toBe('admin@example.com');
    expect(userLabel(null)).toBe('');
  });
});
