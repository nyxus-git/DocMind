'use client';

import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ApiClient, ApiError, CitationDTO, MessageDTO } from '../../../lib/api';
import { timeAgo } from '../../../lib/format';
import { Button, Spinner } from '../../ui/Button';
import { Icon } from '../../ui/Icon';
import { useToast } from '../../ui/Toast';
import { RichText } from '../RichText';
import { useWorkspace } from '../WorkspaceContext';

interface ChatMessage extends MessageDTO {
  insufficient?: boolean;
  followups?: string[];
  error?: boolean;
  streaming?: boolean;   // true while tokens are still arriving
}

const SUGGESTIONS = [
  'Summarize the main obligations and deadlines.',
  'What are the termination and renewal terms?',
  'List any numbers, limits or caps and where they appear.',
];

function SourceList({ citations, onOpen }: { citations: CitationDTO[]; onOpen: (c: CitationDTO) => void }) {
  if (!citations.length) return null;
  return (
    <div className="mt-4 border-t border-line pt-3">
      <p className="mb-2 text-[13px] font-medium text-muted">Sources</p>
      <ul className="space-y-1">
        {citations.map(c => (
          <li key={c.citation_id || c.source_label}>
            <button
              type="button"
              onClick={() => onOpen(c)}
              className="group flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left hover:bg-surface-2"
            >
              <span className="inline-flex min-w-[1.3rem] justify-center rounded-[5px] bg-brand px-1 text-[11px] font-semibold leading-[1.3rem] text-brand-fg group-hover:bg-mark group-hover:text-[#1a1400]">
                {c.source_label.replace(/^S/i, '')}
              </span>
              <span className="min-w-0 flex-1 truncate text-sm">{c.filename}</span>
              {c.page_start && <span className="tabular shrink-0 text-[13px] text-muted">p. {c.page_start}</span>}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ChatView() {
  const { session, documents, conversations, starterPrompts, refreshConversations, refreshUsage, chatScope, setChatScope, openCitation, canAsk, usage, handleApiError } =
    useWorkspace();
  const toast = useToast();

  const [convId, setConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [loadingConv, setLoadingConv] = useState(false);
  const [focusMode, setFocusMode] = useState<'general' | 'compliance' | 'executive' | 'technical'>('general');
  const [responseLanguage, setResponseLanguage] = useState<string>('auto');
  const [historySearch, setHistorySearch] = useState('');
  const [deletingConvId, setDeletingConvId] = useState<string | null>(null);
  const [listening, setListening] = useState(false);
  const speechSupported = useSyncExternalStore(
    () => () => {},
    () => {
      if (typeof window === 'undefined') return false;
      const w = window as unknown as { SpeechRecognition?: unknown; webkitSpeechRecognition?: unknown };
      return Boolean(w.SpeechRecognition || w.webkitSpeechRecognition);
    },
    () => false,
  );
  const [savingInsightId, setSavingInsightId] = useState<string | null>(null);
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const recognitionRef = useRef<{ stop: () => void } | null>(null);
  const idCounter = useRef(0);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      recognitionRef.current?.stop();
    };
  }, []);

  const ready = documents.filter(d => d.status === 'READY');
  const limitReached = !!usage && usage.questions_used >= usage.questions_limit;
  const activeSuggestions = starterPrompts.length > 0 ? starterPrompts : SUGGESTIONS;

  const giveFeedback = async (msgId: string, rating: 1 | -1) => {
    if (!convId) return;
    setMessages(prev => prev.map(m => (m.id === msgId ? { ...m, user_feedback: rating } : m)));
    try {
      await ApiClient.submitMessageFeedback(convId, msgId, rating);
      toast(rating === 1 ? 'Marked as helpful.' : 'Feedback recorded for company admins.', 'success');
    } catch (err) {
      if (!handleApiError(err)) toast('Could not save feedback.', 'error');
    }
  };

  const openConversation = useCallback(
    async (id: string) => {
      setLoadingConv(true);
      try {
        const conv = await ApiClient.getConversation(id);
        setConvId(conv.id);
        setMessages((conv.messages ?? []) as ChatMessage[]);
      } catch (err) {
        if (!handleApiError(err)) toast(err instanceof Error ? err.message : 'Could not open that conversation.', 'error');
      } finally {
        setLoadingConv(false);
      }
    },
    [handleApiError, toast],
  );

  // Open a conversation chosen on the overview page.
  useEffect(() => {
    try {
      const pending = window.sessionStorage.getItem('docmind_open_conv');
      if (pending) {
        window.sessionStorage.removeItem('docmind_open_conv');
        // eslint-disable-next-line react-hooks/set-state-in-effect
        void openConversation(pending);
      }
    } catch {
      // ignore
    }
  }, [openConversation]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages, sending]);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [input]);

  const newChat = () => {
    abortRef.current?.abort();
    setConvId(null);
    setMessages([]);
    setInput('');
    inputRef.current?.focus();
  };

  const stopStreaming = () => {
    abortRef.current?.abort();
  };

  const deleteConv = async (e: React.MouseEvent, id: string) => {
    e.stopPropagation();
    if (deletingConvId) return;
    setDeletingConvId(id);
    try {
      await ApiClient.deleteConversation(id);
      if (convId === id) {
        setConvId(null);
        setMessages([]);
      }
      await refreshConversations();
      toast('Conversation deleted.', 'success');
    } catch (err) {
      if (!handleApiError(err)) toast('Could not delete conversation.', 'error');
    } finally {
      setDeletingConvId(null);
    }
  };

  const toggleVoiceInput = () => {
    if (listening) {
      recognitionRef.current?.stop();
      setListening(false);
      return;
    }
    const w = window as unknown as {
      SpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        continuous: boolean;
        onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
        stop: () => void;
      };
      webkitSpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        continuous: boolean;
        onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
        stop: () => void;
      };
    };
    const SpeechRec = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!SpeechRec) {
      toast('Voice input is not supported in this browser.', 'error');
      return;
    }
    const rec = new SpeechRec();
    rec.lang = responseLanguage === 'Hindi' ? 'hi-IN' : responseLanguage === 'Marathi' ? 'mr-IN' : responseLanguage === 'Tamil' ? 'ta-IN' : 'en-US';
    rec.interimResults = false;
    rec.continuous = false;
    rec.onresult = ev => {
      const transcript = ev.results?.[0]?.[0]?.transcript ?? '';
      if (transcript) {
        setInput(prev => (prev ? `${prev.trim()} ${transcript}` : transcript));
      }
    };
    rec.onerror = () => {
      setListening(false);
      toast('Could not capture voice input.', 'error');
    };
    rec.onend = () => {
      setListening(false);
      recognitionRef.current = null;
    };
    recognitionRef.current = rec;
    setListening(true);
    rec.start();
  };

  const send = async (text?: string) => {
    const question = (text ?? input).trim();
    if (!question || sending || !canAsk) return;
    setInput('');
    setSending(true);

    const now = new Date().toISOString();
    const tempId = `u-${++idCounter.current}`;
    const streamTempId = `s-${++idCounter.current}`;

    // Add user bubble immediately
    setMessages(prev => [
      ...prev,
      { id: tempId, conversation_id: convId ?? '', role: 'user', content: question, status: 'completed', citations: [], created_at: now },
    ]);

    // Add an empty streaming assistant bubble
    setMessages(prev => [
      ...prev,
      { id: streamTempId, conversation_id: convId ?? '', role: 'assistant', content: '', status: 'pending', citations: [], created_at: new Date().toISOString(), streaming: true },
    ]);

    const abortController = new AbortController();
    abortRef.current = abortController;

    try {
      let id = convId;
      // If no conv yet, start streaming (streamMessage creates one internally)
      const { convId: resolvedConvId, stream } = await ApiClient.streamMessage(
        id ?? '',
        question,
        chatScope.length ? chatScope : undefined,
        undefined,
        focusMode,
        abortController.signal,
        responseLanguage,
      );

      if (!id) {
        id = resolvedConvId;
        setConvId(id);
      }

      let accText = '';

      for await (const event of stream) {
        if (event.type === 'token') {
          accText += (event.text as string) ?? '';
          // Update the streaming bubble content in-place
          setMessages(prev =>
            prev.map(m =>
              m.id === streamTempId ? { ...m, content: accText } : m,
            ),
          );
        } else if (event.type === 'meta') {
          // Replace temp bubble with final message
          setMessages(prev =>
            prev.map(m =>
              m.id === streamTempId
                ? {
                    ...m,
                    id: (event.message_id as string) ?? streamTempId,
                    conversation_id: id as string,
                    content: accText,
                    status: 'completed',
                    citations: (event.citations as CitationDTO[]) ?? [],
                    insufficient: !!(event.insufficient_evidence),
                    followups: (event.suggested_followups as string[]) ?? [],
                    streaming: false,
                  }
                : m,
            ),
          );
          void refreshConversations();
          void refreshUsage();
        } else if (event.type === 'error') {
          setMessages(prev =>
            prev.map(m =>
              m.id === streamTempId
                ? { ...m, content: (event.message as string) ?? 'Something went wrong.', status: 'failed', error: true, streaming: false }
                : m,
            ),
          );
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        // User stopped generation — preserve partial streamed text cleanly
        setMessages(prev =>
          prev
            .map(m => (m.id === streamTempId ? { ...m, streaming: false, status: 'completed' } : m))
            .filter(m => !(m.id === streamTempId && !m.content.trim())),
        );
        return;
      }
      if (handleApiError(err)) {
        setMessages(prev => prev.filter(m => m.id !== streamTempId));
        return;
      }
      let message = err instanceof Error ? err.message : 'Something went wrong.';
      if (err instanceof ApiError && (err.status === 402 || err.status === 429)) {
        message = `${err.message} You can upgrade your plan in Settings.`;
      }
      setMessages(prev =>
        prev.map(m =>
          m.id === streamTempId
            ? { ...m, id: `e-${++idCounter.current}`, content: message, status: 'failed', error: true, streaming: false }
            : m,
        ),
      );
    } finally {
      abortRef.current = null;
      setSending(false);
    }
  };

  const exportMarkdown = async () => {
    let md = '';
    if (convId && ApiClient.isUUID(convId)) {
      try {
        const exported = await ApiClient.exportConversation(convId);
        md = exported.markdown_export;
      } catch {
        md = messages.map(m => `### ${m.role === 'user' ? 'You' : 'DocMind'}\n\n${m.content}\n`).join('\n');
      }
    } else {
      md = messages.map(m => `### ${m.role === 'user' ? 'You' : 'DocMind'}\n\n${m.content}\n`).join('\n');
    }
    const url = URL.createObjectURL(new Blob([md], { type: 'text/markdown' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `docmind-research-report-${new Date().toISOString().slice(0, 10)}.md`;
    a.click();
    URL.revokeObjectURL(url);
    toast('Conversation exported as Markdown report.', 'success');
  };

  const saveToNotebook = async (msg: ChatMessage) => {
    if (!session.workspaceId) return;
    const userMsg = messages.slice(0, messages.findIndex(x => x.id === msg.id)).reverse().find(x => x.role === 'user');
    const questionText = userMsg ? userMsg.content : 'Document Research Finding';
    setSavingInsightId(msg.id);
    try {
      await ApiClient.createSavedInsight(session.workspaceId, {
        title: questionText.slice(0, 75),
        question: questionText,
        answer: msg.content,
        citations: msg.citations,
        tags: [focusMode],
      });
      toast('Saved to Research Notebook.', 'success');
    } catch (err) {
      if (!handleApiError(err)) toast('Could not save insight.', 'error');
    } finally {
      setSavingInsightId(null);
    }
  };

  const copyFormattedMessage = async (msg: ChatMessage) => {
    let text = msg.content;
    if (msg.citations && msg.citations.length > 0) {
      text += '\n\n**Sources:**\n' + msg.citations.map(c => `- [${c.source_label}] ${c.filename} (p. ${c.page_start || 1})`).join('\n');
    }
    try {
      await navigator.clipboard.writeText(text);
      setCopiedMsgId(msg.id);
      setTimeout(() => setCopiedMsgId(null), 2000);
      toast('Copied message with source citations.', 'success');
    } catch {
      toast('Copy failed.', 'error');
    }
  };

  const toggleScope = (id: string) => setChatScope(chatScope.includes(id) ? chatScope.filter(x => x !== id) : [...chatScope, id]);

  return (
    <div className="flex h-[calc(100vh-9.5rem)] min-h-[28rem] gap-6 lg:h-[calc(100vh-6.5rem)]">
      {/* History rail */}
      <aside className="hidden w-60 shrink-0 flex-col md:flex" aria-label="Conversations">
        <Button variant="secondary" onClick={newChat} className="w-full justify-start">
          <Icon name="plus" /> New conversation
        </Button>
        {conversations.length > 0 && (
          <div className="relative mt-3">
            <Icon name="search" className="pointer-events-none absolute left-2.5 top-2.5 size-3.5 text-faint" />
            <input
              type="search"
              value={historySearch}
              onChange={e => setHistorySearch(e.target.value)}
              placeholder="Filter history…"
              aria-label="Filter conversation history"
              className="h-8 w-full rounded-lg border border-line bg-bg pl-8 pr-2.5 text-xs placeholder:text-faint focus:border-fg focus:outline-none"
            />
          </div>
        )}
        <p className="mb-1.5 mt-4 px-1 text-[13px] font-medium text-muted">History</p>
        <ul className="scroll-thin -mx-1 flex-1 space-y-0.5 overflow-y-auto px-1">
          {conversations.length === 0 && <li className="px-2 py-2 text-sm text-faint">Your conversations will appear here.</li>}
          {conversations
            .filter(c => !historySearch.trim() || (c.title || 'Untitled conversation').toLowerCase().includes(historySearch.trim().toLowerCase()))
            .map(c => (
              <li key={c.id} className="group relative flex items-center">
                <button
                  type="button"
                  onClick={() => openConversation(c.id)}
                  aria-current={c.id === convId ? 'true' : undefined}
                  className={`w-full rounded-lg px-2.5 py-2 pr-8 text-left transition-colors ${c.id === convId ? 'bg-surface-2' : 'hover:bg-surface-2/70'}`}
                >
                  <span className="block truncate text-sm font-medium">{c.title || 'Untitled conversation'}</span>
                  <span className="block text-xs text-faint">{timeAgo(c.updated_at || c.created_at)}</span>
                </button>
                <button
                  type="button"
                  onClick={e => void deleteConv(e, c.id)}
                  disabled={deletingConvId === c.id}
                  aria-label={`Delete conversation ${c.title || 'Untitled'}`}
                  title="Delete conversation"
                  className="absolute right-1.5 inline-flex size-6 items-center justify-center rounded-md text-faint opacity-0 transition-opacity hover:bg-danger-soft hover:text-danger group-hover:opacity-100 focus:opacity-100 disabled:opacity-40"
                >
                  <Icon name="trash" className="size-3.5" />
                </button>
              </li>
            ))}
        </ul>
      </aside>

      {/* Conversation */}
      <section className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line bg-surface" aria-label="Conversation">
        {/* Scope + actions */}
        <div className="flex items-center gap-2 border-b border-line px-3 py-2.5 sm:px-4">
          <div className="scroll-thin flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto" role="group" aria-label="Documents to search">
            <button
              type="button"
              onClick={() => setChatScope([])}
              aria-pressed={chatScope.length === 0}
              className={`whitespace-nowrap rounded-full px-3 py-1 text-[13px] font-medium transition-colors ${
                chatScope.length === 0 ? 'bg-brand text-brand-fg' : 'bg-surface-2 text-muted hover:text-fg'
              }`}
            >
              All documents ({ready.length})
            </button>
            {ready.map(d => (
              <button
                key={d.id}
                type="button"
                onClick={() => toggleScope(d.id)}
                aria-pressed={chatScope.includes(d.id)}
                title={d.filename}
                className={`max-w-[12rem] truncate whitespace-nowrap rounded-full px-3 py-1 text-[13px] font-medium transition-colors ${
                  chatScope.includes(d.id) ? 'bg-brand text-brand-fg' : 'bg-surface-2 text-muted hover:text-fg'
                }`}
              >
                {d.filename}
              </button>
            ))}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <select
              value={focusMode}
              onChange={e => setFocusMode(e.target.value as 'general' | 'compliance' | 'executive' | 'technical')}
              className="h-7 rounded-md border border-line bg-surface-2 px-2 text-xs font-medium text-fg focus:outline-none"
              aria-label="Research Focus Mode"
            >
              <option value="general">💬 General</option>
              <option value="compliance">🛡️ Compliance</option>
              <option value="executive">⚡ Executive</option>
              <option value="technical">🔍 Technical</option>
            </select>
            <select
              value={responseLanguage}
              onChange={e => setResponseLanguage(e.target.value)}
              className="h-7 rounded-md border border-line bg-surface-2 px-2 text-xs font-medium text-fg focus:outline-none"
              aria-label="Response Language"
              title="AI Response Language"
            >
              <option value="auto">🌐 Auto</option>
              <option value="English">English</option>
              <option value="Hindi">हिन्दी (Hindi)</option>
              <option value="Marathi">मराठी (Marathi)</option>
              <option value="Tamil">தமிழ் (Tamil)</option>
              <option value="Spanish">Español</option>
              <option value="French">Français</option>
            </select>
            <button
              type="button"
              onClick={newChat}
              aria-label="New conversation"
              title="New conversation"
              className="inline-flex size-8 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-fg md:hidden"
            >
              <Icon name="plus" />
            </button>
            {messages.length > 0 && (
              <button
                type="button"
                onClick={exportMarkdown}
                aria-label="Export conversation as Markdown"
                title="Export as Markdown Report"
                className="inline-flex size-8 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-fg"
              >
                <Icon name="download" />
              </button>
            )}
          </div>
        </div>

        {/* Messages */}
        <div className="scroll-thin flex-1 overflow-y-auto px-4 py-6 sm:px-8">
          {loadingConv && (
            <div className="flex justify-center py-16">
              <Spinner className="size-5 text-muted" />
            </div>
          )}

          {!loadingConv && messages.length === 0 && (
            <div className="mx-auto flex h-full max-w-xl flex-col justify-center">
              <h2 className="text-2xl font-semibold tracking-[-0.02em]">
                {ready.length === 0 ? 'Upload a document to start' : 'Ask your documents'}
              </h2>
              <p className="mt-2 text-[15px] leading-7 text-muted">
                {ready.length === 0
                  ? 'Once a document is Ready, you can ask questions and every answer will cite its page.'
                  : chatScope.length
                    ? `Searching ${chatScope.length} selected ${chatScope.length === 1 ? 'document' : 'documents'}.`
                    : `Searching all ${ready.length} ready ${ready.length === 1 ? 'document' : 'documents'}. Pick documents above to narrow the search.`}
              </p>
              {ready.length > 0 && canAsk && (
                <ul className="mt-6 space-y-2">
                  {activeSuggestions.map(s => (
                    <li key={s}>
                      <button
                        type="button"
                        onClick={() => void send(s)}
                        disabled={limitReached}
                        className="w-full rounded-xl border border-line px-4 py-3 text-left text-[15px] transition-colors hover:border-line-strong hover:bg-surface-2 disabled:opacity-50"
                      >
                        {s}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <div className="mx-auto max-w-3xl space-y-7">
            {messages.map(m =>
              m.role === 'user' ? (
                <div key={m.id} className="flex justify-end">
                  <p className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-md bg-surface-2 px-4 py-2.5 text-[15px] leading-7">{m.content}</p>
                </div>
              ) : m.error ? (
                <div key={m.id} role="alert" className="flex items-start gap-2.5 rounded-xl bg-danger-soft px-4 py-3 text-sm text-danger">
                  <Icon name="alert" className="mt-0.5 size-4" />
                  <span>{m.content}</span>
                </div>
              ) : (
                <article key={m.id}>
                  <p className="mb-1.5 text-[13px] font-semibold text-muted">DocMind</p>
                  {m.insufficient && (
                    <p className="mb-2 inline-flex items-center gap-1.5 rounded-full bg-warn-soft px-2.5 py-0.5 text-xs font-medium text-warn">
                      <Icon name="alert" className="size-3.5" /> Not found in your documents
                    </p>
                  )}
                  <RichText content={m.content} citations={m.citations} onCite={openCitation} />
                  {/* Blinking cursor while tokens are still arriving */}
                  {m.streaming && (
                    <span className="ml-0.5 inline-block h-4 w-0.5 animate-pulse bg-fg opacity-80 align-middle" aria-hidden="true" />
                  )}
                  {!m.streaming && <SourceList citations={m.citations} onOpen={openCitation} />}
                  {!m.streaming && convId && ApiClient.isUUID(m.id) && canAsk && (
                    <div className="mt-3 flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => void giveFeedback(m.id, 1)}
                        aria-label="Helpful answer"
                        aria-pressed={m.user_feedback === 1}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors ${
                          m.user_feedback === 1 ? 'bg-ok-soft text-ok font-medium' : 'text-faint hover:bg-surface-2 hover:text-fg'
                        }`}
                      >
                        <Icon name="thumbUp" className="size-3.5" /> Helpful
                      </button>
                      <button
                        type="button"
                        onClick={() => void giveFeedback(m.id, -1)}
                        aria-label="Not helpful"
                        aria-pressed={m.user_feedback === -1}
                        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors ${
                          m.user_feedback === -1 ? 'bg-danger-soft text-danger font-medium' : 'text-faint hover:bg-surface-2 hover:text-fg'
                        }`}
                      >
                        <Icon name="thumbDown" className="size-3.5" /> Needs info
                      </button>
                      <button
                        type="button"
                        onClick={() => void copyFormattedMessage(m)}
                        title="Copy answer with citations"
                        className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-faint transition-colors hover:bg-surface-2 hover:text-fg"
                      >
                        <Icon name={copiedMsgId === m.id ? 'check' : 'copy'} className="size-3.5" />
                        {copiedMsgId === m.id ? 'Copied' : 'Copy'}
                      </button>
                      {session.workspaceId && (
                        <button
                          type="button"
                          disabled={savingInsightId === m.id}
                          onClick={() => void saveToNotebook(m)}
                          title="Save to Research Notebook"
                          className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-faint transition-colors hover:bg-surface-2 hover:text-fg disabled:opacity-50"
                        >
                          <Icon name="sparkles" className="size-3.5" />
                          {savingInsightId === m.id ? 'Saving...' : 'Save to Notebook'}
                        </button>
                      )}
                    </div>
                  )}
                  {m.followups && m.followups.length > 0 && m.id === messages[messages.length - 1]?.id && canAsk && (
                    <div className="mt-4 flex flex-wrap gap-2">
                      {m.followups.slice(0, 3).map(f => (
                        <button
                          key={f}
                          type="button"
                          onClick={() => void send(f)}
                          disabled={sending || limitReached}
                          className="rounded-full border border-line px-3 py-1.5 text-left text-[13px] text-muted transition-colors hover:border-line-strong hover:text-fg disabled:opacity-50"
                        >
                          {f}
                        </button>
                      ))}
                    </div>
                  )}
                </article>
              ),
            )}

            {sending && !messages.some(m => m.streaming) && (
              <div className="flex items-center gap-2.5 text-sm text-muted" role="status">
                <Spinner className="size-4" /> Finding passages and writing a cited answer&hellip;
              </div>
            )}
            <div ref={endRef} />
          </div>
        </div>

        {/* Composer */}
        <div className="border-t border-line px-3 py-3 sm:px-5">
          {!canAsk ? (
            <p className="py-2 text-center text-sm text-muted">Viewers can read conversations but cannot ask new questions.</p>
          ) : limitReached ? (
            <p className="py-2 text-center text-sm text-warn">You have used all {usage?.questions_limit.toLocaleString('en-US')} questions for this month. Upgrade in Settings or wait for the reset.</p>
          ) : (
            <div className="mx-auto max-w-3xl space-y-2">
              {chatScope.length > 0 && (
                <div className="flex items-center justify-between rounded-lg bg-surface-2 px-3 py-1.5 text-xs">
                  <span className="flex items-center gap-1.5 text-muted">
                    <span className="font-semibold text-fg">Scoped search:</span>
                    <span>{chatScope.length} {chatScope.length === 1 ? 'document' : 'documents'} selected</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setChatScope([])}
                    className="font-medium text-brand hover:underline"
                  >
                    Clear scope (search all)
                  </button>
                </div>
              )}
              <form
                onSubmit={e => {
                  e.preventDefault();
                  void send();
                }}
                className="flex items-end gap-2"
              >
              <label htmlFor="chat-input" className="sr-only">
                Ask a question about your documents
              </label>
              <textarea
                id="chat-input"
                ref={inputRef}
                rows={1}
                value={input}
                onChange={e => setInput(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void send();
                  }
                }}
                placeholder={listening ? 'Listening… speak your question' : ready.length ? 'Ask a question about your documents' : 'Upload a document first'}
                disabled={ready.length === 0}
                className="max-h-40 min-h-[2.75rem] flex-1 resize-none rounded-xl border border-line-strong bg-bg px-4 py-2.5 text-[15px] leading-6 placeholder:text-faint focus:border-fg focus:outline-none focus:ring-2 focus:ring-fg/15 disabled:opacity-60"
              />
              {speechSupported && !sending && (
                <Button
                  type="button"
                  variant="secondary"
                  size="md"
                  onClick={toggleVoiceInput}
                  disabled={ready.length === 0}
                  aria-label={listening ? 'Stop voice input' : 'Speak question'}
                  title={listening ? 'Stop listening' : 'Voice search'}
                  className={`h-11 w-11 shrink-0 px-0 ${listening ? 'border-danger text-danger animate-pulse' : ''}`}
                >
                  <Icon name="mic" className="size-[18px]" />
                </Button>
              )}
              {sending ? (
                <Button
                  type="button"
                  variant="secondary"
                  size="md"
                  onClick={stopStreaming}
                  aria-label="Stop generating"
                  title="Stop generating"
                  className="h-11 w-11 shrink-0 border-danger/40 px-0 text-danger hover:bg-danger-soft"
                >
                  <Icon name="stop" className="size-4" />
                </Button>
              ) : (
                <Button type="submit" size="md" className="h-11 w-11 shrink-0 px-0" disabled={!input.trim() || ready.length === 0} aria-label="Send question">
                  <Icon name="send" className="size-[18px]" />
                </Button>
              )}
            </form>
          </div>
          )}
        </div>
      </section>
    </div>
  );
}
