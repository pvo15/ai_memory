// Graph tab: how notes, Jira tickets, code files, memories and PRD pages connect.
// No centre: every note and what it links to. With a centre (search, a "Graph" button or a
// double-click): that node's neighbourhood, 1 or 2 steps out.
import { Crosshair, ExternalLink, Network, Search, Share2 } from 'lucide-react';
import { useState } from 'react';

import { useGraph, useGraphFind } from '../api/hooks';
import type { GraphKind, GraphNode } from '../api/types';
import { ForceGraph } from '../components/ForceGraph';
import { Card, Empty, Tag, useDebounced } from '../components/ui';
import { go, hashHref, useHashParam } from '../lib/nav';

const KINDS: { kind: GraphKind; label: string }[] = [
    { kind: 'note', label: 'Notes' },
    { kind: 'ticket', label: 'Tickets' },
    { kind: 'file', label: 'Files' },
    { kind: 'memory', label: 'Memories' },
    { kind: 'page', label: 'PRD pages' },
];

/** Where "Open" takes you for each kind of node. */
function openHref(n: GraphNode): { href: string; external?: boolean } | null {
    const ref = n.id.slice(n.id.indexOf(':') + 1);
    if (n.kind === 'note') return n.exists && n.id.startsWith('note:') ? { href: hashHref('notes', { id: ref }) } : { href: hashHref('notes', { title: n.label }) };
    if (n.kind === 'ticket') return { href: hashHref('jira', { key: ref }) };
    if (n.kind === 'file') return { href: hashHref('code', { file: ref }) };
    if (n.kind === 'page' && n.url) return { href: n.url, external: true };
    return null;
}

export function GraphPage() {
    const center = useHashParam('center') ?? '';
    const [depth, setDepth] = useState(1);
    const [kinds, setKinds] = useState<GraphKind[]>(KINDS.map((k) => k.kind));
    const [selected, setSelected] = useState<string | null>(null);
    const [text, setText] = useState('');
    const q = useDebounced(text, 250);
    const { data, isFetching } = useGraph(center, depth, kinds);
    const { data: found } = useGraphFind(q);
    const node = data?.nodes.find((n) => n.id === selected) ?? null;
    const counts = KINDS.map((k) => ({ ...k, n: data?.nodes.filter((n) => n.kind === k.kind).length ?? 0 }));

    const centreOn = (id: string) => {
        setSelected(null);
        setText('');
        go('graph', { center: id });
    };

    return (
        <div className="page">
            <Card>
                <div className="row">
                    <div className="graph-find input-grow">
                        <div className="row" style={{ flexWrap: 'nowrap' }}>
                            <Search size={15} className="muted" aria-hidden />
                            <input
                                className="input input-grow"
                                type="search"
                                placeholder="Centre on a ticket (BBPT-1688), note or file…"
                                value={text}
                                onChange={(e) => setText(e.target.value)}
                                onKeyDown={(e) => {
                                    if (e.key === 'Enter' && found?.results[0]) centreOn(found.results[0].id);
                                }}
                                aria-label="Find a node"
                                data-testid="graph-search"
                            />
                        </div>
                        {text.trim().length > 1 && !!found?.results.length && (
                            <ul>
                                {found.results.map((r) => (
                                    <li key={r.id}>
                                        <button onClick={() => centreOn(r.id)}>
                                            <span><span className={`tag wl-${r.kind}`}>{r.kind}</span> <b>{r.label}</b></span>
                                            {r.summary && <span className="muted small">{r.summary}</span>}
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        )}
                    </div>
                    <select className="input" value={depth} onChange={(e) => setDepth(Number(e.target.value))} disabled={!center} aria-label="Depth">
                        <option value={1}>1 step</option>
                        <option value={2}>2 steps</option>
                    </select>
                    {center && (
                        <button className="btn" onClick={() => { setSelected(null); go('graph'); }} title="Every note and what it links to">
                            <Network size={14} /> All notes
                        </button>
                    )}
                </div>
                <div className="row graph-legend" style={{ marginTop: 10 }}>
                    {counts.map((k) => (
                        <label key={k.kind} className="pill">
                            <input
                                type="checkbox"
                                checked={kinds.includes(k.kind)}
                                onChange={(e) => setKinds(e.target.checked ? [...kinds, k.kind] : kinds.filter((x) => x !== k.kind))}
                                aria-label={`Show ${k.label}`}
                            />
                            <i style={{ background: `var(--k-${k.kind})` }} /> {k.label} ({k.n})
                        </label>
                    ))}
                    <span className="muted small">
                        {isFetching ? 'loading…' : `${data?.nodes.length ?? 0} nodes · ${data?.edges.length ?? 0} links`}
                        {data?.cut ? ` · cut at ${data.limit} nodes` : ''}
                        {center ? ` · centred on ${center}` : ' · all notes'}
                    </span>
                </div>
            </Card>

            <div className="graph-wrap">
                <Card className="graph-card">
                    {data && data.nodes.length ? (
                        <ForceGraph data={data} selected={selected} onSelect={setSelected} onCenter={centreOn} />
                    ) : (
                        <Empty>
                            {center
                                ? 'Nothing found for this node.'
                                : 'No notes yet. Write a note with [[links]] in the Notes tab, or search a ticket above to start from it.'}
                        </Empty>
                    )}
                    <p className="muted small" style={{ margin: '8px 0 0' }}>
                        Drag nodes or the background, scroll to zoom, click a node for details, double-click to centre on it.
                    </p>
                </Card>
                <Card title={node ? node.label : 'Details'} icon={<Share2 size={14} />} className="sticky">
                    {node ? (
                        <div className="note-form" data-testid="graph-details">
                            <div className="row">
                                <span className={`tag wl-${node.kind}`}>{node.kind}</span>
                                {node.status && <Tag>{node.status}</Tag>}
                                {!node.exists && <Tag>{node.kind === 'note' ? 'no such note yet' : 'not cached'}</Tag>}
                            </div>
                            {node.summary && <p className="small" style={{ margin: 0, wordBreak: 'break-word' }}>{node.summary}</p>}
                            <div className="row">
                                {(() => {
                                    const o = openHref(node);
                                    if (!o) return null;
                                    return (
                                        <a className="btn small btn-primary" href={o.href} target={o.external ? '_blank' : undefined}
                                            rel={o.external ? 'noopener noreferrer' : undefined}>
                                            <ExternalLink size={13} /> {node.kind === 'note' && !node.exists ? 'Create note' : 'Open'}
                                        </a>
                                    );
                                })()}
                                {node.id !== center && !node.id.startsWith('missing:') && (
                                    <button className="btn small" onClick={() => centreOn(node.id)}>
                                        <Crosshair size={13} /> Centre here
                                    </button>
                                )}
                            </div>
                            <p className="muted small" style={{ margin: 0 }}>
                                Links: {data?.edges.filter((e) => e.source === node.id || e.target === node.id)
                                    .map((e) => e.rel).filter((r, i, a) => a.indexOf(r) === i).join(', ') || 'none'}
                            </p>
                        </div>
                    ) : (
                        <Empty>Click a node.</Empty>
                    )}
                </Card>
            </div>
        </div>
    );
}
