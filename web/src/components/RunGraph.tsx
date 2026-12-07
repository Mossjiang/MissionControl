import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import type { RunEvent, RunSummary } from '../lib/api';
import { buildRunGraph, type GraphAction } from '../lib/runGraph';

export function RunGraph({
  events,
  summary,
}: {
  events: RunEvent[];
  summary: RunSummary;
}) {
  const navigate = useNavigate();
  const model = useMemo(
    () => buildRunGraph(events, summary),
    [events, summary],
  );
  const [svg, setSvg] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const generation = useRef(0);

  useEffect(() => {
    const current = ++generation.current;
    if (!model.known) {
      setSvg('');
      setError(null);
      return;
    }
    const timer = setTimeout(async () => {
      try {
        const mermaid = (await import('mermaid')).default;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: 'base',
          flowchart: {
            htmlLabels: false,
            curve: 'basis',
            nodeSpacing: 20,
            rankSpacing: 30,
          },
        });
        const rendered = await mermaid.render(
          `run-graph-${current}`,
          model.source,
        );
        if (generation.current !== current) return;
        const root = containerRef.current;
        const scrollTop = root?.scrollTop ?? 0;
        const scrollLeft = root?.scrollLeft ?? 0;
        setSvg(rendered.svg);
        setError(null);
        requestAnimationFrame(() => {
          if (!root) return;
          root.scrollTop = scrollTop;
          root.scrollLeft = scrollLeft;
        });
      } catch (err) {
        if (generation.current !== current) return;
        setSvg('');
        setError((err as Error).message);
      }
    }, 250);
    return () => clearTimeout(timer);
  }, [model.signature, model.source, model.known]);

  useEffect(() => {
    const root = containerRef.current;
    if (!root || !svg) return;
    const cleanups: Array<() => void> = [];
    const groups = root.querySelectorAll<SVGGElement>('g.node');
    groups.forEach((group) => {
      const match = group.id.match(/flowchart-(N_[A-Za-z0-9_]+)-\d+$/);
      if (!match) return;
      const action = model.actions[match[1]] as GraphAction | undefined;
      if (!action) return;
      const activate = () => {
        if (action.kind === 'navigate') {
          navigate(action.to);
          return;
        }
        document
          .getElementById(action.target.replace(/^#/, ''))
          ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      };
      const onKey = (event: KeyboardEvent) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        activate();
      };
      group.setAttribute('role', 'button');
      group.setAttribute('tabindex', '0');
      group.style.cursor = 'pointer';
      group.addEventListener('click', activate);
      group.addEventListener('keydown', onKey);
      cleanups.push(() => {
        group.removeEventListener('click', activate);
        group.removeEventListener('keydown', onKey);
      });
    });
    return () => cleanups.forEach((cleanup) => cleanup());
  }, [svg, model.actions, navigate]);

  async function copySource() {
    try {
      await navigator.clipboard.writeText(model.source);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-[var(--muted)]">
          实线为事件路径，虚线为历史推断；点击节点跳到证据或 Session。
        </p>
        <div className="flex items-center gap-2">
          <span className="text-[11px] text-[var(--muted)]">
            {model.nodes.length} nodes · {model.edges.length} edges
          </span>
          {model.known ? (
            <button
              type="button"
              className="rounded-lg border border-[var(--border)] px-2 py-1 text-[11px] hover:bg-[var(--accent-soft)]"
              onClick={() => setExpanded((value) => !value)}
            >
              {expanded ? '收起图' : '展开全图'}
            </button>
          ) : null}
        </div>
      </div>
      {!model.known ? (
        <p className="rounded-lg border border-dashed border-[var(--border)] px-3 py-6 text-center text-sm text-[var(--muted)]">
          这个 run 还没有可绘制的执行事件。等 Jira 读取和 plan 开始后，图会自动出现。
        </p>
      ) : (
        <div
          ref={containerRef}
          aria-label="Run execution graph"
          className={`overflow-auto rounded-lg border border-[var(--border)] bg-[#fcfcfa] p-2 ${
            expanded ? 'max-h-none' : 'max-h-[32rem]'
          }`}
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      )}
      {model.known && !svg && !error ? (
        <p className="text-xs text-[var(--muted)]">Rendering execution graph…</p>
      ) : null}
      {error ? (
        <p className="text-xs text-[var(--danger)]">
          图渲染失败，已回退到源码视图：{error}
        </p>
      ) : null}
      <details className="rounded-lg border border-[var(--border)] px-3 py-2">
        <summary className="cursor-pointer text-xs text-[var(--muted)]">
          查看 Mermaid 源码
        </summary>
        <div className="mt-2 space-y-2">
          <button
            type="button"
            className="rounded-lg border border-[var(--border)] px-2 py-1 text-xs hover:bg-[var(--accent-soft)]"
            onClick={() => void copySource()}
          >
            {copied ? '已复制' : '复制源码'}
          </button>
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-[#fafaf7] p-3 text-[11px] leading-5">
            {model.source}
          </pre>
        </div>
      </details>
    </div>
  );
}
