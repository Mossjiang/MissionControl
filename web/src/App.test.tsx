import { render, screen } from '@testing-library/react';

import App from './App';

test('renders the mission control shell', () => {
  window.history.pushState({}, '', '/sessions');

  render(<App />);

  expect(screen.getByText('Jira Mission Control')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /Board/ })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /Sessions/ })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /Knowledge/ })).toBeInTheDocument();
});
