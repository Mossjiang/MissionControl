import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  BookOpen,
  ChartNoAxesCombined,
  LayoutDashboard,
  MessagesSquare,
  Workflow,
} from 'lucide-react';
import { BrowserRouter, NavLink, Route, Routes } from 'react-router-dom';

import { cn } from './lib/utils';
import Board from './pages/Board';
import Evaluation from './pages/Evaluation';
import Knowledge from './pages/Knowledge';
import RunDetail from './pages/RunDetail';
import Sessions from './pages/Sessions';

const queryClient = new QueryClient();

const navItems = [
  { to: '/', label: 'Board', icon: LayoutDashboard, end: true },
  { to: '/sessions', label: 'Sessions', icon: MessagesSquare },
  { to: '/knowledge', label: 'Knowledge', icon: BookOpen },
  { to: '/evaluation', label: 'Evaluation', icon: ChartNoAxesCombined },
];

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <div className="flex min-h-screen">
          <aside className="flex w-60 shrink-0 flex-col border-r border-[var(--border)] bg-[var(--panel)] px-3 py-4">
            <div className="mb-6 flex items-center gap-2 px-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-[var(--accent)] text-white">
                <Workflow size={17} />
              </div>
              <div>
                <div className="text-sm font-semibold leading-tight">
                  Jira Mission Control
                </div>
                <div className="text-[11px] text-[var(--muted)]">local pilot</div>
              </div>
            </div>
            <nav className="space-y-1">
              {navItems.map(({ to, label, icon: Icon, end }) => (
                <NavLink
                  key={to}
                  to={to}
                  end={end}
                  className={({ isActive }) =>
                    cn(
                      'flex items-center gap-2 rounded-lg px-2.5 py-2 text-sm text-[var(--muted)] hover:bg-[var(--accent-soft)] hover:text-[var(--foreground)]',
                      isActive &&
                        'bg-[var(--accent-soft)] font-medium text-[var(--accent)]',
                    )
                  }
                >
                  <Icon size={16} />
                  {label}
                </NavLink>
              ))}
            </nav>
            <div className="mt-auto px-2 text-[11px] leading-5 text-[var(--muted)]">
              Board → Run → Chat
              <br />
              human gates stay human.
            </div>
          </aside>
          <main className="min-w-0 flex-1 px-6 py-5">
            <Routes>
              <Route path="/" element={<Board />} />
              <Route path="/runs/:runId" element={<RunDetail />} />
              <Route path="/sessions" element={<Sessions />} />
              <Route path="/knowledge" element={<Knowledge />} />
              <Route path="/evaluation" element={<Evaluation />} />
            </Routes>
          </main>
        </div>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
