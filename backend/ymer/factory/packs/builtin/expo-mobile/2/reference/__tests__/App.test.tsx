import { render, screen } from '@testing-library/react-native';

import App from '../App';

test('the home screen shows the greeting', async () => {
  await render(<App />);
  expect(screen.getByRole('header')).toHaveTextContent('Welcome to {{app}}');
});
