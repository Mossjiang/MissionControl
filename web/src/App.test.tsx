import { render, screen } from '@testing-library/react';

import App from './App';

test('renders the mission control shell', () => {
  window.history.pushState({}, '', '/sessions');

  render(<App />);

  expect(screen.getByText('Task Mission Control')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /看板/ })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /任务/ })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /知识库/ })).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /评估/ })).toBeInTheDocument();
});
