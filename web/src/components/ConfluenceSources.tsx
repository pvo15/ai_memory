// "Confluence sources" card (Jira tab): paste a folder, page or space link and every page under
// it is synced for the product chat and the confluence_page tool. Pages linked from Jira stories
// are picked up on their own; this is for the rest (whole PRD folders, specs, glossaries).
import { BookOpen, ExternalLink, Loader2, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useState } from 'react';

import { useConfluenceSourceAction, useConfluenceSources } from '../api/hooks';
import { ago } from '../lib/format';
import { Card, Empty, Tag, useToast } from './ui';

export function ConfluenceSources() {
    const { data } = useConfluenceSources();
    const act = useConfluenceSourceAction();
    const toast = useToast();
    const [url, setUrl] = useState('');
    const done = { onSuccess: (r: { message: string }) => toast(r.message), onError: (e: Error) => toast(`Failed: ${e.message}`) };

    return (
        <Card
            title={`Confluence sources${data ? ` · ${data.cached_pages} pages cached` : ''}`}
            icon={<BookOpen size={14} />}
            className="confluence-sources"
        >
            <form
                className="row"
                onSubmit={(e) => {
                    e.preventDefault();
                    act.mutate({ action: 'add', url }, { ...done, onSuccess: (r) => { toast(r.message); setUrl(''); } });
                }}
            >
                <input
                    className="input input-grow mono"
                    placeholder="https://<site>.atlassian.net/wiki/spaces/DTO/folder/1627881490  (folder, page or space link)"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    aria-label="Confluence link"
                    data-testid="confluence-url"
                />
                <button className="btn btn-primary" type="submit" disabled={!url.trim() || act.isPending} data-testid="confluence-add">
                    <Plus size={14} /> Add
                </button>
            </form>
            <p className="muted small" style={{ margin: '8px 0 0' }}>
                Every page under the link (sub-folders and child pages too) is synced now and every 6 h, for the <b>Ask</b> chat
                and the <code>confluence_page</code> tool. Pages linked from Jira stories are picked up without adding them here.
                {data && !data.login && <> <b>No Atlassian login</b>: set JIRA_EMAIL / JIRA_API_TOKEN in .env.</>}
            </p>
            {data && !data.sources.length && <Empty>No sources yet.</Empty>}
            {!!data?.sources.length && (
                <table style={{ marginTop: 10 }}>
                    <tbody>
                        {data.sources.map((s) => (
                            <tr key={s.id} data-testid={`confluence-source-${s.id}`}>
                                <td>
                                    <a href={s.url} target="_blank" rel="noopener noreferrer">
                                        {s.title || s.ref} <ExternalLink size={11} aria-hidden />
                                    </a>
                                    <div className="muted small">
                                        {s.site} · {s.syncing ? <><Loader2 size={11} className="spin" /> syncing…</> : `${s.pages} pages · synced ${ago(s.synced_at)}`}
                                        {s.error && <span className="error-text"> · {s.error}</span>}
                                    </div>
                                </td>
                                <td style={{ width: 70 }}><Tag>{s.kind}</Tag></td>
                                <td style={{ width: 170, textAlign: 'right' }}>
                                    <button
                                        className="btn small"
                                        disabled={s.syncing || act.isPending}
                                        onClick={() => act.mutate({ action: 'sync', id: s.id }, done)}
                                        title="Fetch new and changed pages now"
                                    >
                                        <RefreshCw size={13} /> Sync
                                    </button>{' '}
                                    <button
                                        className="btn small btn-danger"
                                        disabled={act.isPending}
                                        onClick={() => {
                                            if (!confirm(`Remove "${s.title || s.url}" and its ${s.pages} cached pages from ai-memory? Nothing changes in Confluence.`)) return;
                                            act.mutate({ action: 'remove', id: s.id }, done);
                                        }}
                                    >
                                        <Trash2 size={13} /> Remove
                                    </button>
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            )}
        </Card>
    );
}
