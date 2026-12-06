import assert from 'node:assert/strict';
import { test } from 'node:test';

import { {{name}} } from '../src/{{name}}.mjs';

test('{{name}} is ready', () => {
  assert.equal({{name}}().ready, true);
});
