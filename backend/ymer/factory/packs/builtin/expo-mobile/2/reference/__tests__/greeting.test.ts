import { greeting } from '../src/lib/greeting';

test('greets with the app name', () => {
  expect(greeting('{{app}}')).toBe('Welcome to {{app}}');
  expect(greeting('  ')).toBe('Welcome to the app');
});
