import { expect, test } from 'vitest';
import { {{name}} } from '../lib/{{name}}';

test('{{name}} is ready', () => {
  expect({{name}}().ready).toBe(true);
});
