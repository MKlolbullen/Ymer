// Written by Ymer Factory: render the app's root component once.
const { render } = require('@testing-library/react-native');

test('the app renders', async () => {
  const errors = [];
  const original = console.error;
  console.error = (...args) => {
    errors.push(args.map(String).join(' '));
    original(...args);
  };
  try {
    const App = require('../App').default;
    const view = await render(require('react').createElement(App));
    expect(view.toJSON()).toBeTruthy();
  } finally {
    console.error = original;
  }
  expect(errors).toEqual([]);
});
