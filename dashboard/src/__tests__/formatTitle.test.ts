import { describe, it, expect } from 'vitest';
import { codeWords, formatTitle, type Campaign } from '../types';

const c = (service: string, code: string, title = `${service} ${code}`, extra: Partial<Campaign> = {}) =>
  ({ service, eventTypeCode: code, title, ...extra } as Campaign);

describe('formatTitle', () => {
  it('turns the stored "SERVICE CODE" title into the kind, in words', () => {
    expect(formatTitle(c('ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE'))).toBe('Renewal state change');
    expect(formatTitle(c('KINESISANALYTICS', 'AWS_KINESISANALYTICS_MANAGED_SERVICE_FOR_APACHE_FLINK_MAINTENANCE_EVENT')))
      .toBe('Managed service for apache flink maintenance event');
    expect(formatTitle(c('STORAGEGATEWAY', 'AWS_STORAGEGATEWAY_GATEWAY_VM_DEPRECATION'))).toBe('Gateway VM deprecation');
    expect(formatTitle(c('IOT_DEVICE_MANAGEMENT', 'AWS_IOT_DEVICE_MANAGEMENT_PLANNED_LIFECYCLE_EVENT'))).toBe('Planned lifecycle event');
  });
  it('handles codes whose service part differs, bare codes, and empty titles', () => {
    expect(formatTitle(c('AMPLIFY', 'AWS_AMPLIFY_CONSOLE_PLANNED_LIFECYCLE_EVENT'))).toBe('Console planned lifecycle event');
    expect(formatTitle(c('ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE', 'AWS_ACM_RENEWAL_STATE_CHANGE'))).toBe('Renewal state change');
    expect(formatTitle(c('ACM', 'AWS_ACM_RENEWAL_STATE_CHANGE', ''))).toBe('Renewal state change');
    expect(formatTitle(c('ACM', '', ''))).toBe('ACM');
  });
  it('keeps real titles and deprecated versions', () => {
    expect(formatTitle(c('LAMBDA', 'AWS_LAMBDA_X', 'Lambda Python 3.9 end of support'))).toBe('Lambda Python 3.9 end of support');
    expect(formatTitle(c('EKS', 'AWS_EKS_PLANNED_LIFECYCLE_EVENT', undefined, { deprecatedVersion: '1.29' }))).toBe('EKS 1.29');
  });
  it('keeps acronyms and versions upper case', () => {
    expect(codeWords('EC2_INSTANCE_RETIREMENT')).toBe('EC2 instance retirement');
    expect(codeWords('PYTHON39_DEPRECATION')).toBe('PYTHON39 deprecation');
    expect(codeWords('')).toBe('');
  });
});
