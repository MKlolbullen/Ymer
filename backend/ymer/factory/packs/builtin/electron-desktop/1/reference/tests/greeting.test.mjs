import assert from 'node:assert/strict';
import { test } from 'node:test';

import { greeting } from '../src/greeting.mjs';

test('greets with the app name', () => {
  assert.equal(greeting('{{app}}'), 'Welcome to {{app}}');
  assert.equal(greeting('  '), 'Welcome to the app');
});
