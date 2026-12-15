import '@testing-library/jest-dom/vitest';

import { beforeEach } from 'vitest';
// Pages keep filters/sort in the URL hash; start every test from a clean URL.
beforeEach(() => { window.history.replaceState(null, '', '/'); });
