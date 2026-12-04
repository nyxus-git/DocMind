'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { ApiClient, CompanyAnalyticsDTO } from '../../lib/api';
import { formatBytes } from '../../lib/format';
import { Button, Spinner } from '../ui/Button';
import { Icon } from '../ui/Icon';

export function CompanyAnalyticsPanel({ onOpenGaps }: { onOpenGaps?: () => void }) {
  const [days, setDays] = useState<7 | 14 | 30>(14);
  const [data, setData] = useState<CompanyAnalyticsDTO | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const load = useCallback(async (range: 7 | 14 | 30) => {
    setLoading(true);
    setError(null);
    try {
      const res = await ApiClient.getCompanyAnalytics(range);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load analytics.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    ApiClient.getCompanyAnalytics(days)
      .then(res => {
        if (!cancelled) {
          setData(res);
          setError(null);
        }
      })
      .catch(err => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Could not load analytics.');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [days]);

  if (loading && !data) {
    return (
      <div className="flex items-center justify-center py-20">
        <Spinner className="size-6 text-muted" />
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="rounded-xl border border-danger/30 bg-danger-soft p-5 text-sm text-danger">
        {error}
      </div>
    );
  }

  if (!data) return null;

  const maxDailyVal = Math.max(
    1,
    ...data.daily_activity.map(d => Math.max(d.questions, d.documents)),
  );
  const helpfulTotal = data.ai_quality.total_feedback;
  const helpfulPct = data.ai_quality.helpful_rate_pct;
  const needsPct = helpfulTotal > 0 ? Math.round((data.ai_quality.needs_info_count / helpfulTotal) * 100) : 0;
  const maxSpaceDocs = Math.max(1, ...data.space_breakdown.map(s => s.document_count));
  const hoveredPoint = hoveredIdx !== null ? data.daily_activity[hoveredIdx] : null;

  return (
    <div className="space-y-6">
      {/* Header + Range Controls */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">Workspace Analytics</h2>
          <p className="text-sm text-muted">
            Real-time usage, AI answer quality, and knowledge distribution across your company.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-lg border border-line bg-surface p-0.5">
            {([7, 14, 30] as const).map(d => (
              <button
                key={d}
                type="button"
                onClick={() => setDays(d)}
                className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                  days === d ? 'bg-brand text-brand-fg' : 'text-muted hover:text-fg'
                }`}
              >
                {d}d
              </button>
            ))}
          </div>
          <Button variant="secondary" size="sm" onClick={() => void load(days)} disabled={loading}>
            <Icon name="retry" className={`size-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
        </div>
      </div>

      {/* Top KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs font-medium text-muted">Questions ({days}d)</p>
          <p className="tabular mt-2 text-2xl font-semibold tracking-tight">{data.total_questions_period}</p>
          <p className="mt-1 text-xs text-faint">User queries answered by AI</p>
        </div>
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs font-medium text-muted">Docs Uploaded ({days}d)</p>
          <p className="tabular mt-2 text-2xl font-semibold tracking-tight">{data.total_documents_period}</p>
          <p className="mt-1 text-xs text-faint">New files indexed in period</p>
        </div>
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs font-medium text-muted">AI Helpfulness</p>
          <p className="tabular mt-2 text-2xl font-semibold tracking-tight">
            {helpfulPct !== null ? `${helpfulPct}%` : '—'}
          </p>
          <p className="mt-1 text-xs text-faint">
            {helpfulTotal > 0 ? `${data.ai_quality.helpful_count}/${helpfulTotal} positive ratings` : 'No ratings yet'}
          </p>
        </div>
        <div className="rounded-xl border border-line bg-surface p-4">
          <p className="text-xs font-medium text-muted">Avg Response Time</p>
          <p className="tabular mt-2 text-2xl font-semibold tracking-tight">
            {data.ai_quality.avg_latency_ms > 0 ? `${(data.ai_quality.avg_latency_ms / 1000).toFixed(2)}s` : '—'}
          </p>
          <p className="mt-1 text-xs text-faint">
            Est. AI spend: ${data.total_cost_usd_period.toFixed(4)}
          </p>
        </div>
      </div>

      {/* Daily Activity Bar Chart + AI Quality */}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <section className="rounded-xl border border-line bg-surface p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold">Daily Activity</h3>
              <p className="text-xs text-muted">
                {hoveredPoint
                  ? `${hoveredPoint.date}: ${hoveredPoint.questions} questions, ${hoveredPoint.documents} docs`
                  : `Questions & document uploads over the last ${days} days`}
              </p>
            </div>
            <div className="flex items-center gap-3 text-xs text-muted">
              <span className="inline-flex items-center gap-1.5">
                <span className="size-2.5 rounded-sm bg-brand" /> Questions
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="size-2.5 rounded-sm bg-ok" /> Documents
              </span>
            </div>
          </div>

          <div className="relative h-48 w-full pt-4">
            <div className="flex h-full items-end gap-1.5">
              {data.daily_activity.map((pt, idx) => {
                const qH = Math.round((pt.questions / maxDailyVal) * 100);
                const dH = Math.round((pt.documents / maxDailyVal) * 100);
                return (
                  <div
                    key={pt.date}
                    onMouseEnter={() => setHoveredIdx(idx)}
                    onMouseLeave={() => setHoveredIdx(null)}
                    className={`flex h-full flex-1 flex-col items-center justify-end gap-1 rounded-md px-0.5 py-1 transition-colors ${
                      hoveredIdx === idx ? 'bg-surface-2' : ''
                    }`}
                  >
                    <div className="flex h-full w-full items-end justify-center gap-0.5">
                      <div
                        className="w-full max-w-[10px] rounded-t bg-brand transition-all"
                        style={{ height: `${Math.max(pt.questions > 0 ? 6 : 2, qH)}%`, opacity: pt.questions > 0 ? 1 : 0.15 }}
                        title={`${pt.date}: ${pt.questions} questions`}
                      />
                      <div
                        className="w-full max-w-[10px] rounded-t bg-ok transition-all"
                        style={{ height: `${Math.max(pt.documents > 0 ? 6 : 2, dH)}%`, opacity: pt.documents > 0 ? 1 : 0.15 }}
                        title={`${pt.date}: ${pt.documents} documents`}
                      />
                    </div>
                    {(idx === 0 || idx === data.daily_activity.length - 1 || idx % Math.ceil(data.daily_activity.length / 5) === 0) && (
                      <span className="text-[10px] text-faint tabular">{pt.date.slice(5)}</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        {/* AI Quality & Doc Health */}
        <section className="flex flex-col justify-between rounded-xl border border-line bg-surface p-5 space-y-4">
          <div>
            <h3 className="text-sm font-semibold">AI Answer Quality</h3>
            <p className="text-xs text-muted">Employee feedback &amp; evidence coverage</p>

            <div className="mt-4 space-y-2">
              <div className="flex justify-between text-xs">
                <span className="text-ok font-medium">Helpful ({data.ai_quality.helpful_count})</span>
                <span className="text-danger font-medium">Needs Info ({data.ai_quality.needs_info_count})</span>
              </div>
              <div className="flex h-2.5 overflow-hidden rounded-full bg-surface-2">
                {helpfulTotal > 0 ? (
                  <>
                    <div className="bg-ok transition-all" style={{ width: `${helpfulPct ?? 0}%` }} />
                    <div className="bg-danger transition-all" style={{ width: `${needsPct}%` }} />
                  </>
                ) : (
                  <div className="w-full bg-line" />
                )}
              </div>
            </div>

            <div className="mt-4 flex items-center justify-between rounded-lg border border-line bg-bg px-3 py-2.5 text-xs">
              <span className="text-muted">Insufficient evidence answers</span>
              <div className="flex items-center gap-2">
                <span className="tabular font-semibold">{data.ai_quality.insufficient_evidence_count}</span>
                {onOpenGaps && data.ai_quality.insufficient_evidence_count > 0 && (
                  <button type="button" onClick={onOpenGaps} className="font-medium text-brand hover:underline">
                    Review
                  </button>
                )}
              </div>
            </div>
          </div>

          <div className="border-t border-line pt-3">
            <p className="mb-2 text-xs font-medium text-muted">Document Processing Status</p>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(data.document_status_breakdown).length === 0 ? (
                <span className="text-xs text-faint">No documents uploaded yet.</span>
              ) : (
                Object.entries(data.document_status_breakdown).map(([statusKey, count]) => (
                  <span
                    key={statusKey}
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                      statusKey === 'READY'
                        ? 'bg-ok-soft text-ok'
                        : statusKey === 'FAILED'
                          ? 'bg-danger-soft text-danger'
                          : 'bg-surface-2 text-muted'
                    }`}
                  >
                    {statusKey}: {count}
                  </span>
                ))
              )}
            </div>
          </div>
        </section>
      </div>

      {/* Bottom Row: Top Questions, Department Distribution, Active Users */}
      <div className="grid gap-4 lg:grid-cols-3">
        <section className="rounded-xl border border-line bg-surface p-5">
          <h3 className="text-sm font-semibold">Most Asked Questions</h3>
          <p className="mb-3 text-xs text-muted">Top queries in the last {days} days</p>
          {data.top_questions.length === 0 ? (
            <p className="py-6 text-center text-xs text-faint">No questions asked in this period.</p>
          ) : (
            <ul className="space-y-2.5">
              {data.top_questions.map((q, i) => (
                <li key={i} className="flex items-start justify-between gap-2 text-xs">
                  <span className="line-clamp-2 text-fg">{q.question}</span>
                  <span className="tabular shrink-0 rounded-full bg-surface-2 px-2 py-0.5 font-semibold text-muted">
                    {q.count}×
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-xl border border-line bg-surface p-5">
          <h3 className="text-sm font-semibold">Department Knowledge</h3>
          <p className="mb-3 text-xs text-muted">Documents &amp; storage per space</p>
          {data.space_breakdown.length === 0 ? (
            <p className="py-6 text-center text-xs text-faint">No documents indexed yet.</p>
          ) : (
            <ul className="space-y-3">
              {data.space_breakdown.map(sp => (
                <li key={sp.space_name} className="space-y-1">
                  <div className="flex items-center justify-between text-xs">
                    <span className="truncate font-medium text-fg">{sp.space_name}</span>
                    <span className="tabular shrink-0 text-muted">
                      {sp.document_count} docs ({formatBytes(sp.storage_bytes)})
                    </span>
                  </div>
                  <div className="h-1.5 overflow-hidden rounded-full bg-surface-2">
                    <div
                      className="h-full rounded-full bg-brand"
                      style={{ width: `${Math.max(6, Math.round((sp.document_count / maxSpaceDocs) * 100))}%` }}
                    />
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-xl border border-line bg-surface p-5">
          <h3 className="text-sm font-semibold">Top Active Members</h3>
          <p className="mb-3 text-xs text-muted">Employees asking the most questions</p>
          {data.top_active_users.length === 0 ? (
            <p className="py-6 text-center text-xs text-faint">No member activity in this period.</p>
          ) : (
            <ul className="space-y-2.5">
              {data.top_active_users.map(u => (
                <li key={u.email} className="flex items-center justify-between gap-2 text-xs">
                  <span className="truncate text-fg">{u.email}</span>
                  <span className="tabular shrink-0 rounded-full bg-brand/10 px-2 py-0.5 font-semibold text-brand">
                    {u.questions_count} Qs
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}

