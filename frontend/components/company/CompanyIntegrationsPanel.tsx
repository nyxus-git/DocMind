'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { ApiClient, ConnectorDTO, ConnectorSyncJobDTO, KnowledgeSpaceDTO } from '../../lib/api';
import { timeAgo } from '../../lib/format';
import { Button, inputClass, Spinner } from '../ui/Button';
import { Icon } from '../ui/Icon';
import { useToast } from '../ui/Toast';

export function CompanyIntegrationsPanel({
  spaces,
  onDocumentsSynced,
}: {
  spaces: KnowledgeSpaceDTO[];
  onDocumentsSynced?: () => void;
}) {
  const toast = useToast();
  const [connectors, setConnectors] = useState<ConnectorDTO[]>([]);
  const [loading, setLoading] = useState(true);
  const [showForm, setShowForm] = useState(false);

  // Create form state
  const [connectorType, setConnectorType] = useState<'S3' | 'R2'>('S3');
  const [authMode, setAuthMode] = useState<'keys' | 'iam'>('keys');
  const [displayName, setDisplayName] = useState('');
  const [bucket, setBucket] = useState('');
  const [prefix, setPrefix] = useState('');
  const [region, setRegion] = useState('us-east-1');
  const [endpointUrl, setEndpointUrl] = useState('');
  const [spaceId, setSpaceId] = useState('');
  const [accessKeyId, setAccessKeyId] = useState('');
  const [secretAccessKey, setSecretAccessKey] = useState('');
  const [roleArn, setRoleArn] = useState('');
  const [creating, setCreating] = useState(false);

  // Sync + history state
  const [syncingId, setSyncingId] = useState<string | null>(null);
  const [expandedJobsId, setExpandedJobsId] = useState<string | null>(null);
  const [jobsMap, setJobsMap] = useState<Record<string, ConnectorSyncJobDTO[]>>({});
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const list = await ApiClient.listConnectors();
      setConnectors(list);
    } catch (err) {
      toast(err instanceof Error ? err.message : 'Could not load integrations.', 'error');
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    let cancelled = false;
    ApiClient.listConnectors()
      .then(list => {
        if (!cancelled) setConnectors(list);
      })
      .catch(err => {
        if (!cancelled) toast(err instanceof Error ? err.message : 'Could not load integrations.', 'error');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [toast]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim() || !bucket.trim()) return;
    setCreating(true);
    try {
      const created = await ApiClient.createConnector({
        connector_type: connectorType,
        display_name: displayName.trim(),
        bucket: bucket.trim(),
        prefix: prefix.trim() || undefined,
        region: region.trim() || (connectorType === 'R2' ? 'auto' : 'us-east-1'),
        endpoint_url: connectorType === 'R2' ? endpointUrl.trim() || undefined : undefined,
        space_id: spaceId || undefined,
        ...(authMode === 'iam' && connectorType === 'S3'
          ? { role_arn: roleArn.trim() }
          : { access_key_id: accessKeyId.trim(), secret_access_key: secretAccessKey.trim() }),
      });
      setConnectors(prev => [created, ...prev]);
      setShowForm(false);
      setDisplayName('');
      setBucket('');
      setPrefix('');
      setAccessKeyId('');
      setSecretAccessKey('');
      setRoleArn('');
      toast('Cloud storage connector verified & added!', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : 'Connection verification failed.', 'error');
    } finally {
      setCreating(false);
    }
  };

  const handleSync = async (connectorId: string) => {
    setSyncingId(connectorId);
    try {
      const job = await ApiClient.syncConnector(connectorId);
      setJobsMap(prev => ({ ...prev, [connectorId]: [job, ...(prev[connectorId] ?? [])] }));
      setExpandedJobsId(connectorId);
      await load();
      if (job.files_synced > 0) {
        onDocumentsSynced?.();
      }
      toast(
        `Sync ${job.status.toLowerCase()}: ${job.files_synced} new, ${job.files_skipped} skipped, ${job.files_failed} failed.`,
        job.files_failed > 0 ? 'error' : 'success',
      );
    } catch (err) {
      toast(err instanceof Error ? err.message : 'Sync failed.', 'error');
    } finally {
      setSyncingId(null);
    }
  };

  const toggleHistory = async (connectorId: string) => {
    if (expandedJobsId === connectorId) {
      setExpandedJobsId(null);
      return;
    }
    setExpandedJobsId(connectorId);
    try {
      const jobs = await ApiClient.listConnectorJobs(connectorId);
      setJobsMap(prev => ({ ...prev, [connectorId]: jobs }));
    } catch {
      // ignore
    }
  };

  const handleDelete = async (connectorId: string) => {
    setDeletingId(connectorId);
    try {
      await ApiClient.deleteConnector(connectorId);
      setConnectors(prev => prev.filter(c => c.id !== connectorId));
      toast('Connector disconnected.', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : 'Could not delete connector.', 'error');
    } finally {
      setDeletingId(null);
    }
  };

  const handleToggleAutoSync = async (conn: ConnectorDTO) => {
    try {
      const updated = await ApiClient.updateConnector(conn.id, { auto_sync: !conn.auto_sync });
      setConnectors(prev => prev.map(item => (item.id === conn.id ? updated : item)));
      toast(updated.auto_sync ? 'Hourly auto-sync enabled.' : 'Auto-sync paused.', 'success');
    } catch (err) {
      toast(err instanceof Error ? err.message : 'Could not update auto-sync.', 'error');
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">Cloud Storage Integrations</h2>
          <p className="text-sm text-muted">
            Connect AWS S3 or Cloudflare R2 buckets to automatically discover, index, and search company documents.
          </p>
        </div>
        <Button onClick={() => setShowForm(v => !v)}>
          <Icon name={showForm ? 'x' : 'plus'} className="size-4" />
          {showForm ? 'Close' : 'Add Connector'}
        </Button>
      </div>

      {/* Add Connector Form */}
      {showForm && (
        <form onSubmit={handleCreate} className="rounded-2xl border border-line bg-surface p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3">
            <h3 className="text-sm font-semibold">Connect Cloud Storage Bucket</h3>
            <div className="inline-flex rounded-lg border border-line bg-bg p-0.5">
              {(['S3', 'R2'] as const).map(t => (
                <button
                  key={t}
                  type="button"
                  onClick={() => {
                    setConnectorType(t);
                    setRegion(t === 'R2' ? 'auto' : 'us-east-1');
                    if (t === 'R2') setAuthMode('keys');
                  }}
                  className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${
                    connectorType === t ? 'bg-brand text-brand-fg' : 'text-muted hover:text-fg'
                  }`}
                >
                  {t === 'S3' ? 'AWS S3' : 'Cloudflare R2 / S3-Compatible'}
                </button>
              ))}
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">Display Name</label>
              <input
                type="text"
                required
                placeholder="e.g. Engineering Specs Bucket"
                value={displayName}
                onChange={e => setDisplayName(e.target.value)}
                className={inputClass}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">Bucket Name</label>
              <input
                type="text"
                required
                placeholder="e.g. acme-company-docs"
                value={bucket}
                onChange={e => setBucket(e.target.value)}
                className={inputClass}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">Folder Prefix (Optional)</label>
              <input
                type="text"
                placeholder="e.g. policies/2026/"
                value={prefix}
                onChange={e => setPrefix(e.target.value)}
                className={inputClass}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">Target Department Space</label>
              <select
                value={spaceId}
                onChange={e => setSpaceId(e.target.value)}
                className={inputClass}
              >
                <option value="">General Company Access (All Members)</option>
                {spaces.map(sp => (
                  <option key={sp.id} value={sp.id}>
                    {sp.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">Region</label>
              <input
                type="text"
                value={region}
                onChange={e => setRegion(e.target.value)}
                placeholder={connectorType === 'R2' ? 'auto' : 'us-east-1'}
                className={inputClass}
              />
            </div>
            {connectorType === 'R2' && (
              <div>
                <label className="mb-1 block text-xs font-medium text-muted">Endpoint URL</label>
                <input
                  type="url"
                  required
                  placeholder="https://<account_id>.r2.cloudflarestorage.com"
                  value={endpointUrl}
                  onChange={e => setEndpointUrl(e.target.value)}
                  className={inputClass}
                />
              </div>
            )}
          </div>

          {connectorType === 'S3' && (
            <div className="flex items-center gap-3 text-xs">
              <span className="font-medium text-muted">Authentication:</span>
              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <input type="radio" checked={authMode === 'keys'} onChange={() => setAuthMode('keys')} />
                Access Key + Secret
              </label>
              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <input type="radio" checked={authMode === 'iam'} onChange={() => setAuthMode('iam')} />
                Cross-Account IAM Role ARN
              </label>
            </div>
          )}

          {authMode === 'iam' && connectorType === 'S3' ? (
            <div>
              <label className="mb-1 block text-xs font-medium text-muted">IAM Role ARN (Read-Only)</label>
              <input
                type="text"
                required
                placeholder="arn:aws:iam::123456789012:role/DocMindReadOnly"
                value={roleArn}
                onChange={e => setRoleArn(e.target.value)}
                className={inputClass}
              />
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs font-medium text-muted">Access Key ID</label>
                <input
                  type="text"
                  required
                  placeholder="AKIA..."
                  value={accessKeyId}
                  onChange={e => setAccessKeyId(e.target.value)}
                  className={inputClass}
                />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-muted">Secret Access Key</label>
                <input
                  type="password"
                  required
                  placeholder="••••••••••••"
                  value={secretAccessKey}
                  onChange={e => setSecretAccessKey(e.target.value)}
                  className={inputClass}
                />
              </div>
            </div>
          )}

          <div className="flex items-center justify-between border-t border-line pt-3 text-xs text-muted">
            <span className="inline-flex items-center gap-1.5">
              <Icon name="lock" className="size-3.5 text-ok" />
              Credentials are encrypted at rest before saving. Connection is tested live.
            </span>
            <Button type="submit" disabled={creating}>
              {creating && <Spinner />}
              {creating ? 'Testing Connection...' : 'Verify & Connect'}
            </Button>
          </div>
        </form>
      )}

      {/* Connected Sources List */}
      {loading ? (
        <div className="flex justify-center py-16">
          <Spinner className="size-6 text-muted" />
        </div>
      ) : connectors.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-line-strong bg-surface p-10 text-center">
          <Icon name="layers" className="mx-auto size-8 text-muted" />
          <p className="mt-3 text-sm font-semibold">No cloud storage connected yet</p>
          <p className="mt-1 text-xs text-muted">
            Connect an AWS S3 or Cloudflare R2 bucket to auto-import PDFs, DOCX, CSV, and Markdown files into DocMind.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {connectors.map(c => {
            const jobs = jobsMap[c.id] ?? [];
            const expanded = expandedJobsId === c.id;
            return (
              <div key={c.id} className="rounded-xl border border-line bg-surface p-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="rounded bg-brand/10 px-2 py-0.5 text-[11px] font-bold text-brand">
                        {c.connector_type}
                      </span>
                      <h3 className="truncate text-sm font-semibold">{c.display_name}</h3>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                          c.sync_status === 'ERROR'
                            ? 'bg-danger-soft text-danger'
                            : c.sync_status === 'SYNCING'
                              ? 'bg-warn-soft text-warn'
                              : 'bg-ok-soft text-ok'
                        }`}
                      >
                        {c.sync_status}
                      </span>
                    </div>
                    <p className="text-xs text-muted font-mono">
                      s3://{c.bucket}/{c.prefix || ''} · {c.credential_hint} · {c.files_synced_total} synced
                      {c.last_synced_at ? ` · Last sync ${timeAgo(c.last_synced_at)}` : ''}
                    </p>
                    {c.last_error && (
                      <p className="text-xs text-danger">Last error: {c.last_error}</p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => void handleToggleAutoSync(c)}
                      title="Toggle hourly background auto-sync"
                      className={`rounded-full px-2.5 py-1 text-[11px] font-medium border transition-colors ${
                        c.auto_sync
                          ? 'border-ok/40 bg-ok-soft text-ok'
                          : 'border-line bg-surface-2 text-muted hover:text-fg'
                      }`}
                    >
                      {c.auto_sync ? `Auto-sync (${c.sync_interval_minutes}m)` : 'Auto-sync off'}
                    </button>
                    <Button
                      size="sm"
                      onClick={() => void handleSync(c.id)}
                      disabled={syncingId === c.id}
                    >
                      <Icon name="retry" className={`size-3.5 ${syncingId === c.id ? 'animate-spin' : ''}`} />
                      {syncingId === c.id ? 'Syncing...' : 'Sync Now'}
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => void toggleHistory(c.id)}
                    >
                      <Icon name="history" className="size-3.5" />
                      History
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={deletingId === c.id}
                      onClick={() => void handleDelete(c.id)}
                      aria-label="Disconnect connector"
                    >
                      <Icon name="trash" className="size-3.5 text-danger" />
                    </Button>
                  </div>
                </div>

                {expanded && (
                  <div className="mt-4 border-t border-line pt-3">
                    <p className="mb-2 text-xs font-semibold text-muted">Recent Sync Jobs</p>
                    {jobs.length === 0 ? (
                      <p className="text-xs text-faint">No sync runs recorded yet. Click Sync Now to import files.</p>
                    ) : (
                      <div className="overflow-x-auto">
                        <table className="w-full text-left text-xs">
                          <thead>
                            <tr className="border-b border-line text-muted">
                              <th className="py-1.5 pr-3">Status</th>
                              <th className="py-1.5 pr-3">Discovered</th>
                              <th className="py-1.5 pr-3">Synced</th>
                              <th className="py-1.5 pr-3">Skipped</th>
                              <th className="py-1.5 pr-3">Failed</th>
                              <th className="py-1.5">Started</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-line">
                            {jobs.map(j => (
                              <tr key={j.id}>
                                <td className="py-1.5 pr-3 font-medium">{j.status}</td>
                                <td className="tabular py-1.5 pr-3">{j.files_discovered}</td>
                                <td className="tabular py-1.5 pr-3 text-ok">{j.files_synced}</td>
                                <td className="tabular py-1.5 pr-3 text-muted">{j.files_skipped}</td>
                                <td className="tabular py-1.5 pr-3 text-danger">{j.files_failed}</td>
                                <td className="py-1.5 text-muted">{timeAgo(j.started_at)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

