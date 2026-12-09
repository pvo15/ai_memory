// Small chat window (bottom-right, on every tab) for product questions: task dependencies,
// status, and which frontend / backend code a ticket touches. The server gathers Jira stories
// with their links, recorded decisions, the files each ticket changed (web + API) and matching
// code, then the local model or Claude (through the Claude Code CLI on this Mac) answers.
import { FileCode2, FileText, MessageCircle, NotebookPen, Send, Square, Ticket, Trash2, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { apiStream } from '../api/client';
import { useChatModels, useOverview } from '../api/hooks';
import type { ChatModel, ChatSources } from '../api/types';
import { Markdown } from './Markdown';

interface Turn {
    q: string;
    a: string;
    model: ChatModel;
    sources?: ChatSources;
    state: 'running' | 'done' | 'error';
}

const STORE = 'aimem_chat';
const EXAMPLES = [
    'What does BBPT-1688 depend on, and what is its status?',
    'Which frontend and backend code does BBPT-1537 touch?',
    'How do approvals with first and second signer work?',
];

function load(): Turn[] {
    try {
        return (JSON.parse(sessionStorage.getItem(STORE) ?? '[]') as Turn[]).map((t) =>
            t.state === 'running' ? { ...t, state: 'error' } : t,
        );
    } catch {
        return [];
    }
}

function Sources({ s }: { s: ChatSources }) {
    const files = [...s.files.map((f) => `${f.project}/${f.file}`), ...s.code.map((c) => `${c.project}/${c.file}:${c.start}`)];
    const unique = [...new Set(files)];
    const docs = s.docs ?? []; // answers saved before PRDs were a source have none
    const notes = s.notes ?? [];
    if (!s.stories.length && !unique.length && !docs.length && !notes.length) return null;
    return (
        <div className="chat-sources">
            {s.stories.map((st) => (
                <span key={st.key} className="tag" title={st.summary}>
                    <Ticket size={11} /> {st.key} · {st.status}
                </span>
            ))}
            {docs.map((d) => (
                <a key={d.url} className="tag" href={d.url} target="_blank" rel="noopener noreferrer" title="Open in Confluence">
                    <FileText size={11} /> {d.title}
                </a>
            ))}
            {notes.map((n) => (
                <a key={n.id} className="tag wikilink wl-note" href={`#notes?id=${n.id}`} title="Open the note">
                    <NotebookPen size={11} /> {n.title}
                </a>
            ))}
            {!!unique.length && (
                <details>
                    <summary>
                        <FileCode2 size={11} /> {unique.length} file{unique.length > 1 ? 's' : ''} used
                    </summary>
                    <ul className="mono">
                        {unique.map((f) => <li key={f}>{f}</li>)}
                    </ul>
                </details>
            )}
        </div>
    );
}

export function ChatWidget() {
    const [open, setOpen] = useState(false);
    const [turns, setTurns] = useState<Turn[]>(load);
    const [text, setText] = useState('');
    const [model, setModel] = useState<ChatModel>('local');
    const abort = useRef<AbortController | null>(null);
    const end = useRef<HTMLDivElement>(null);
    const models = useChatModels(open).data;
    // MLX=off (Intel Mac or a server): the local model never exists here, so its button is hidden.
    const mlxOff = useOverview(false).data?.mlx.mode === 'off';
    const shownModels: ChatModel[] = mlxOff ? ['claude'] : ['local', 'claude'];
    // A model counts as usable until the first check says otherwise.
    const usable = (m: ChatModel) => !models || models[m];
    // Neither model answers: MLX=off (Intel Mac or a server) or the Mac helper isn't running.
    const noModel = !!models && !models.local && !models.claude;
    const running = turns.at(-1)?.state === 'running';

    useEffect(() => {
        try {
            sessionStorage.setItem(STORE, JSON.stringify(turns.slice(-20)));
        } catch {
            /* ignore */
        }
        end.current?.scrollIntoView({ block: 'end' });
    }, [turns]);

    // Default to whichever model is available (local first).
    useEffect(() => {
        if (models && !models[model]) {
            if (models.local) setModel('local');
            else if (models.claude) setModel('claude');
        }
    }, [models, model]);

    const update = (patch: Partial<Turn>) => setTurns((ts) => ts.map((t, i) => (i === ts.length - 1 ? { ...t, ...patch } : t)));

    const ask = async (question: string) => {
        const q = question.trim();
        if (!q || running || noModel || !usable(model)) return;
        const history = turns.filter((t) => t.state === 'done').slice(-3).map((t) => ({ q: t.q, a: t.a }));
        setTurns((ts) => [...ts, { q, a: '', model, state: 'running' }]);
        setText('');
        abort.current = new AbortController();
        let buf = '';
        let head: ChatSources | undefined;
        try {
            await apiStream('/api/chat', { question: q, history, model }, (chunk) => {
                buf += chunk;
                if (!head && buf.startsWith('@@sources ')) {
                    const nl = buf.indexOf('\n');
                    if (nl === -1) return; // header not complete yet
                    head = JSON.parse(buf.slice(10, nl)) as ChatSources;
                    buf = buf.slice(nl + 1);
                }
                update({ a: buf, sources: head });
            }, abort.current.signal);
            update({ a: buf, sources: head, state: 'done' });
        } catch (e) {
            const stopped = (e as Error).name === 'AbortError';
            update({ a: buf + (stopped ? '\n\n_Stopped._' : `\n\n_Error: ${(e as Error).message}_`), state: stopped ? 'done' : 'error' });
        }
    };

    if (!open) {
        return (
            <button className="chat-fab btn btn-primary" onClick={() => setOpen(true)} data-testid="chat-open" title="Ask about tasks and code">
                <MessageCircle size={16} /> Ask
            </button>
        );
    }

    return (
        <section className="chat-panel" role="dialog" aria-label="Ask about tasks and code" data-testid="chat-panel">
            <header className="chat-head">
                <MessageCircle size={15} />
                <b>Ask about tasks &amp; code</b>
                <span className="grow" />
                <div className="segmented small" role="tablist" aria-label="Answer model">
                    {shownModels.map((m) => (
                        <button
                            key={m}
                            role="tab"
                            aria-selected={model === m && usable(m)}
                            disabled={!usable(m)}
                            data-testid={`chat-model-${m}`}
                            title={!usable(m)
                                ? m === 'local' ? "Local model off: MLX isn't working (the MLX helper isn't running)" : 'Claude unavailable: update the MLX helper and sign in with `claude auth login`'
                                : m === 'local' ? 'Qwen on this Mac: free, nothing leaves the Mac' : 'Claude via the Claude Code CLI on this Mac (your login)'}
                            onClick={() => setModel(m)}
                        >
                            {m === 'local' ? 'Local' : 'Claude'}
                        </button>
                    ))}
                </div>
                <button className="btn btn-icon" onClick={() => { abort.current?.abort(); setTurns([]); }} title="Clear the conversation" aria-label="Clear the conversation" disabled={!turns.length}>
                    <Trash2 size={14} />
                </button>
                <button className="btn btn-icon" onClick={() => setOpen(false)} title="Close" aria-label="Close" data-testid="chat-close">
                    <X size={14} />
                </button>
            </header>
            <div className="chat-body">
                {noModel && (
                    <p className="error-text small" role="status" data-testid="chat-no-model">
                        No answer model here: chat needs the Mac helper (local model or Claude), and it isn&apos;t
                        running. On a server with MLX=off, chat is turned off.
                    </p>
                )}
                {!turns.length && (
                    <div className="chat-empty">
                        <p className="muted small">
                            Answers come from Jira stories and their links, the PRD and user-story pages they link to in Confluence,
                            recorded decisions, and the web + API code each ticket changed. Try:
                        </p>
                        {EXAMPLES.map((e) => (
                            <button key={e} className="btn small chat-example" onClick={() => void ask(e)} disabled={noModel}>{e}</button>
                        ))}
                    </div>
                )}
                {turns.map((t, i) => (
                    <div key={i} className="chat-turn">
                        <div className="chat-q">{t.q}</div>
                        <div className="chat-a">
                            {t.a ? <Markdown source={t.a} /> : <span className="muted small">{t.sources ? 'Writing…' : 'Gathering stories and code…'}</span>}
                            {t.sources && <Sources s={t.sources} />}
                            <div className="muted small">{t.model === 'local' ? 'Local model' : 'Claude'}</div>
                        </div>
                    </div>
                ))}
                <div ref={end} />
            </div>
            <form className="chat-input" onSubmit={(e) => { e.preventDefault(); void ask(text); }}>
                <textarea
                    className="input"
                    rows={2}
                    placeholder="Ask about a ticket (BBPT-1688), a feature, or the code…"
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void ask(text); } }}
                    aria-label="Question"
                    data-testid="chat-input"
                    disabled={noModel}
                />
                {running ? (
                    <button type="button" className="btn" onClick={() => abort.current?.abort()} aria-label="Stop">
                        <Square size={14} />
                    </button>
                ) : (
                    <button type="submit" className="btn btn-primary" disabled={!text.trim() || noModel} aria-label="Send" data-testid="chat-send">
                        <Send size={14} />
                    </button>
                )}
            </form>
        </section>
    );
}
