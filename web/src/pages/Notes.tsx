// Notes tab: simple markdown notes with [[links]] to tickets, files, memories and other notes.
// The AIs read and write the same notes through MCP (note_write / note_read / note_search).
import { Eye, FilePlus2, Link2, NotebookPen, Pencil, Save, Search, Share2, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';

import { useNote, useNoteDelete, useNoteSave, useNotes } from '../api/hooks';
import type { NoteLink } from '../api/types';
import { Markdown, WikiLink } from '../components/Markdown';
import { Card, Empty, Tag, useDebounced, useToast } from '../components/ui';
import { ago } from '../lib/format';
import { go, graphHref, useHashParam } from '../lib/nav';

interface Draft {
    title: string;
    body: string;
    project: string;
    tags: string;
    private: boolean;
}

const EMPTY: Draft = { title: '', body: '', project: '', tags: '', private: false };
const HELP =
    'Link with [[BBPT-1688]] (ticket), [[Highway.BBP.Web/src/App.tsx]] or [[src/App.tsx]] (file), ' +
    '[[memory:63]] (memory), [[Other note]] (note), [[target|label]]. Plain ticket keys link too.';

function LinkRow({ l }: { l: NoteLink }) {
    const raw = l.kind === 'memory' ? `memory:${l.target}` : l.target;
    return (
        <li>
            <WikiLink raw={raw} />{' '}
            <span className="muted small">
                {l.kind}
                {l.status ? ` · ${l.status}` : ''}
                {l.summary ? ` · ${l.summary}` : ''}
                {!l.exists && (l.kind === 'note' ? ' · no such note yet' : l.kind === 'ticket' ? ' · not in the Jira cache' : ' · not found')}
            </span>
        </li>
    );
}

export function NotesPage() {
    const toast = useToast();
    const [text, setText] = useState('');
    const q = useDebounced(text);
    const { data: list } = useNotes(q);
    const idParam = useHashParam('id');
    const titleParam = useHashParam('title');
    const id = idParam ? Number(idParam) : null;
    const { data: note, isFetching } = useNote(id, id ? null : titleParam);
    const save = useNoteSave();
    const del = useNoteDelete();

    const [draft, setDraft] = useState<Draft>(EMPTY);
    const [editing, setEditing] = useState(false);
    const isNew = !note; // nothing open, or a title that has no note yet

    // Load the opened note into the form (or start a new one, e.g. from a [[link]] to a missing note).
    useEffect(() => {
        if (note) {
            setDraft({ title: note.title, body: note.body, project: note.project, tags: note.tags, private: note.private });
            setEditing(false);
        } else if (!isFetching) {
            const creating = !id && titleParam !== null; // "New note", or a [[link]] to a note that doesn't exist yet
            setDraft({ ...EMPTY, title: creating ? titleParam : '' });
            setEditing(creating);
        }
    }, [note?.id, note?.updated_at, id, titleParam, isFetching]); // eslint-disable-line react-hooks/exhaustive-deps

    const dirty = useMemo(
        () =>
            note
                ? draft.title !== note.title || draft.body !== note.body || draft.project !== note.project ||
                  draft.tags !== note.tags || draft.private !== note.private
                : !!(draft.title || draft.body),
        [draft, note],
    );

    const doSave = () => {
        if (!draft.title.trim()) {
            toast('A note needs a title.');
            return;
        }
        save.mutate(
            { ...draft, id: note?.id },
            {
                onSuccess: (r) => {
                    toast(r.message);
                    setEditing(false);
                    go('notes', { id: String(r.id) });
                },
                onError: (e) => toast(`Not saved: ${e.message}`),
            },
        );
    };

    // ⌘S / Ctrl+S saves while editing.
    useEffect(() => {
        const on = (e: KeyboardEvent) => {
            if ((e.metaKey || e.ctrlKey) && e.key === 's' && editing) {
                e.preventDefault();
                doSave();
            }
        };
        addEventListener('keydown', on);
        return () => removeEventListener('keydown', on);
    }); // re-bound every render so it sees the current draft

    const open = id || titleParam;

    return (
        <div className="page">
            <div className="split notes-split">
                <Card
                    title={`${list?.notes.length ?? 0} notes`}
                    icon={<NotebookPen size={14} />}
                    actions={
                        <button className="btn small btn-primary" onClick={() => go('notes', { title: '' })} data-testid="note-new">
                            <FilePlus2 size={13} /> New note
                        </button>
                    }
                >
                    <div className="row" style={{ marginBottom: 8 }}>
                        <Search size={15} className="muted" aria-hidden />
                        <input
                            className="input input-grow"
                            type="search"
                            placeholder="Search notes"
                            value={text}
                            onChange={(e) => setText(e.target.value)}
                            aria-label="Search notes"
                        />
                    </div>
                    <ul className="note-list">
                        {list?.notes.map((n) => (
                            <li key={n.id}>
                                <a href={`#notes?id=${n.id}`} className={`note-item ${note?.id === n.id ? 'selected' : ''}`}>
                                    <b>{n.title}</b>
                                    <span className="muted small">
                                        {ago(n.updated_at)}
                                        {n.links ? ` · ${n.links} link${n.links > 1 ? 's' : ''}` : ''}
                                        {n.source && n.source !== 'dashboard' ? ` · by ${n.source}` : ''}
                                        {n.private ? ' · private' : ''}
                                    </span>
                                    {n.snippet && <span className="muted small note-snip">{n.snippet}</span>}
                                </a>
                            </li>
                        ))}
                    </ul>
                    {!list?.notes.length && <Empty>{q ? 'No matching notes' : 'No notes yet. Click New note.'}</Empty>}
                </Card>

                <Card
                    className="sticky"
                    title={isNew ? (draft.title ? `New note: ${draft.title}` : 'New note') : note.title}
                    icon={<Pencil size={14} />}
                    actions={
                        <div className="row" style={{ gap: 6 }}>
                            {!isNew && (
                                <button className="btn small" onClick={() => setEditing(!editing)} data-testid="note-toggle">
                                    {editing ? <><Eye size={13} /> Preview</> : <><Pencil size={13} /> Edit</>}
                                </button>
                            )}
                            {!isNew && (
                                <a className="btn small" href={graphHref(`note:${note.id}`)} title="Show this note in the graph">
                                    <Share2 size={13} /> Graph
                                </a>
                            )}
                            {editing && (
                                <button className="btn small btn-primary" onClick={doSave} disabled={save.isPending || !dirty} data-testid="note-save">
                                    <Save size={13} /> Save
                                </button>
                            )}
                            {!isNew && (
                                <button
                                    className="btn small"
                                    title="Delete this note"
                                    onClick={() => {
                                        if (!confirm(`Delete the note "${note.title}"? This can't be undone.`)) return;
                                        del.mutate(note.id, {
                                            onSuccess: (r) => {
                                                toast(r.message);
                                                go('notes');
                                            },
                                            onError: (e) => toast(`Not deleted: ${e.message}`),
                                        });
                                    }}
                                    data-testid="note-delete"
                                >
                                    <Trash2 size={13} />
                                </button>
                            )}
                        </div>
                    }
                >
                    {!open && !editing && <Empty>Pick a note, or click New note.</Empty>}
                    {editing ? (
                        <div className="note-form">
                            <input
                                className="input"
                                placeholder="Title"
                                value={draft.title}
                                onChange={(e) => setDraft({ ...draft, title: e.target.value })}
                                aria-label="Note title"
                                data-testid="note-title"
                            />
                            <textarea
                                className="input mono note-body"
                                placeholder={HELP}
                                value={draft.body}
                                onChange={(e) => setDraft({ ...draft, body: e.target.value })}
                                aria-label="Note text"
                                data-testid="note-body"
                            />
                            <div className="row">
                                <input
                                    className="input"
                                    placeholder="Project (repo folder, optional)"
                                    value={draft.project}
                                    onChange={(e) => setDraft({ ...draft, project: e.target.value })}
                                    aria-label="Project"
                                />
                                <input
                                    className="input input-grow"
                                    placeholder="Tags, comma-separated"
                                    value={draft.tags}
                                    onChange={(e) => setDraft({ ...draft, tags: e.target.value })}
                                    aria-label="Tags"
                                />
                                <label className="pill">
                                    <input type="checkbox" checked={draft.private} onChange={(e) => setDraft({ ...draft, private: e.target.checked })} /> private
                                </label>
                            </div>
                            <p className="muted small" style={{ margin: 0 }}>{HELP} ⌘S saves.</p>
                        </div>
                    ) : (
                        note && (
                            <>
                                <div className="row muted small" style={{ marginBottom: 6 }}>
                                    {note.project && <Tag>{note.project}</Tag>}
                                    {note.tags && note.tags.split(',').map((t) => <Tag key={t}>{t}</Tag>)}
                                    {note.private && <Tag>private</Tag>}
                                    <span>
                                        updated {ago(note.updated_at)}
                                        {note.source ? ` · by ${note.source}` : ''}
                                    </span>
                                </div>
                                <div data-testid="note-preview">
                                    {note.body.trim() ? <Markdown source={note.body} /> : <Empty>Empty note. Click Edit.</Empty>}
                                </div>
                            </>
                        )
                    )}
                    {note && (
                        <div className="note-links">
                            <h3><Link2 size={13} /> Links ({note.links.length})</h3>
                            {note.links.length ? (
                                <ul data-testid="note-links">{note.links.map((l) => <LinkRow key={`${l.kind}:${l.target}`} l={l} />)}</ul>
                            ) : (
                                <p className="muted small">None yet.</p>
                            )}
                            <h3>Linked from ({note.backlinks.length})</h3>
                            {note.backlinks.length ? (
                                <ul data-testid="note-backlinks">
                                    {note.backlinks.map((b) => (
                                        <li key={b.id}><a className="tag wikilink wl-note" href={`#notes?id=${b.id}`}>{b.title}</a></li>
                                    ))}
                                </ul>
                            ) : (
                                <p className="muted small">No other note links here.</p>
                            )}
                        </div>
                    )}
                </Card>
            </div>
        </div>
    );
}
