import { render, screen } from '@testing-library/react';

import { Markdown } from './Markdown';

test('renders markdown structure and strips unsafe html', () => {
  const { container } = render(
    <Markdown content={'# Plan\n\n- first item\n\n<script>alert(1)</script>'} />,
  );

  expect(screen.getByRole('heading', { name: 'Plan' })).toBeInTheDocument();
  expect(screen.getByText('first item')).toBeInTheDocument();
  expect(container.querySelector('script')).toBeNull();
});
