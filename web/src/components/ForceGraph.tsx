// A small force-directed graph in SVG (no library): nodes push each other apart, links pull like
// springs, a weak pull keeps everything near the middle. Drag a node to move it, drag the
// background to pan, scroll to zoom, click to select, double-click to centre the graph there.
import { useEffect, useMemo, useRef, useState, type PointerEvent as RPointerEvent } from 'react';

import type { GraphData, GraphNode } from '../api/types';

interface P {
    x: number;
    y: number;
    vx: number;
    vy: number;
    fixed: boolean;
}

const W = 1000;
const H = 640;
const RADIUS: Record<string, number> = { note: 9, ticket: 8, page: 8, memory: 7, file: 6 };

export function ForceGraph({ data, selected, onSelect, onCenter }: {
    data: GraphData;
    selected: string | null;
    onSelect: (id: string | null) => void;
    onCenter: (id: string) => void;
}) {
    const svg = useRef<SVGSVGElement>(null);
    const pos = useRef(new Map<string, P>());
    const alpha = useRef(1);
    const raf = useRef(0);
    const lastClick = useRef({ id: '', t: 0 }); // double-click by hand: pointer capture eats dblclick
    const [, setFrame] = useState(0);
    const [view, setView] = useState({ x: 0, y: 0, k: 1 });
    const [hover, setHover] = useState<string | null>(null);
    const drag = useRef<{ kind: 'node'; id: string; moved: boolean } | { kind: 'pan'; cx: number; cy: number; vx: number; vy: number } | null>(null);
    const [dragging, setDragging] = useState(false);

    const degree = useMemo(() => {
        const d = new Map<string, number>();
        for (const e of data.edges) {
            d.set(e.source, (d.get(e.source) ?? 0) + 1);
            d.set(e.target, (d.get(e.target) ?? 0) + 1);
        }
        return d;
    }, [data]);

    const radius = (n: GraphNode) => (n.center ? 12 : RADIUS[n.kind] ?? 6) + Math.min(4, Math.sqrt(degree.get(n.id) ?? 0));

    // ---------------------------------------------------------------- simulation
    /** One physics step (no drawing). */
    const step = () => {
        const nodes = data.nodes;
        const a = alpha.current;
        const ps = nodes.map((n) => pos.current.get(n.id)!);
        for (let i = 0; i < ps.length; i++) {
            for (let j = i + 1; j < ps.length; j++) {
                const p = ps[i];
                const q = ps[j];
                let dx = q.x - p.x;
                let dy = q.y - p.y;
                let d2 = dx * dx + dy * dy;
                if (d2 < 1) {
                    dx = Math.random() - 0.5;
                    dy = Math.random() - 0.5;
                    d2 = 1;
                }
                const f = (7000 / Math.max(d2, 150)) * a;
                const d = Math.sqrt(d2);
                p.vx -= (dx / d) * f;
                p.vy -= (dy / d) * f;
                q.vx += (dx / d) * f;
                q.vy += (dy / d) * f;
            }
        }
        for (const e of data.edges) {
            const p = pos.current.get(e.source);
            const q = pos.current.get(e.target);
            if (!p || !q) continue;
            const dx = q.x - p.x;
            const dy = q.y - p.y;
            const d = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
            const f = (d - 110) * 0.04 * a;
            p.vx += (dx / d) * f;
            p.vy += (dy / d) * f;
            q.vx -= (dx / d) * f;
            q.vy -= (dy / d) * f;
        }
        for (const p of ps) {
            p.vx -= p.x * 0.006 * a;
            p.vy -= p.y * 0.006 * a;
            p.vx *= 0.6;
            p.vy *= 0.6;
            if (!p.fixed) {
                p.x += p.vx;
                p.y += p.vy;
            }
        }
        alpha.current *= 0.982;
    };

    /** Zoom and pan so the whole graph fits the canvas. */
    const fit = () => {
        const ps = [...pos.current.values()];
        if (!ps.length) return;
        const xs = ps.map((p) => p.x);
        const ys = ps.map((p) => p.y);
        const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
        const k = Math.min(2.2, Math.max(0.25, Math.min(W / (x1 - x0 + 180), H / (y1 - y0 + 100))));
        setView({ k, x: -((x0 + x1) / 2) * k, y: -((y0 + y1) / 2) * k });
    };

    /** One animation frame: a step, then draw. */
    const tick = () => {
        step();
        setFrame((f) => f + 1);
        raf.current = alpha.current > 0.015 ? requestAnimationFrame(tick) : 0;
    };

    const heat = (to: number) => {
        alpha.current = Math.max(alpha.current, to);
        if (!raf.current) raf.current = requestAnimationFrame(tick);
    };

    // New data: keep the positions of nodes already on screen, place new ones next to a neighbour.
    useEffect(() => {
        const keep = new Map<string, P>();
        const center = data.nodes.find((n) => n.center);
        for (const n of data.nodes) {
            const old = pos.current.get(n.id);
            if (old) {
                keep.set(n.id, { ...old, fixed: false });
                continue;
            }
            const nb = data.edges.find((e) => e.source === n.id || e.target === n.id);
            const other = nb ? keep.get(nb.source === n.id ? nb.target : nb.source) ?? pos.current.get(nb.source === n.id ? nb.target : nb.source) : undefined;
            const base = n === center ? { x: 0, y: 0 } : other ?? { x: 0, y: 0 };
            const ang = Math.random() * Math.PI * 2;
            const r = n === center ? 0 : 40 + Math.random() * 60;
            keep.set(n.id, { x: base.x + Math.cos(ang) * r, y: base.y + Math.sin(ang) * r, vx: 0, vy: 0, fixed: false });
        }
        pos.current = keep;
        alpha.current = 1;
        // Lay most of it out at once (a few ms), so it looks right at once even when the browser
        // gives few animation frames (background tab); the rest settles while animating.
        for (let i = 0; i < 110 && alpha.current > 0.15; i++) step();
        fit();
        setFrame((f) => f + 1);
        cancelAnimationFrame(raf.current);
        raf.current = requestAnimationFrame(tick);
        return () => {
            cancelAnimationFrame(raf.current);
            raf.current = 0;
        };
    }, [data]); // eslint-disable-line react-hooks/exhaustive-deps

    // ---------------------------------------------------------------- pointer + zoom
    const toGraph = (clientX: number, clientY: number) => {
        const el = svg.current!;
        const pt = el.createSVGPoint();
        pt.x = clientX;
        pt.y = clientY;
        const vb = pt.matrixTransform(el.getScreenCTM()!.inverse()); // viewBox units
        return { vbx: vb.x, vby: vb.y, x: (vb.x - view.x) / view.k, y: (vb.y - view.y) / view.k };
    };

    useEffect(() => {
        const el = svg.current;
        if (!el) return;
        const onWheel = (e: WheelEvent) => {
            e.preventDefault();
            const pt = el.createSVGPoint();
            pt.x = e.clientX;
            pt.y = e.clientY;
            const vb = pt.matrixTransform(el.getScreenCTM()!.inverse());
            setView((v) => {
                const k = Math.min(4, Math.max(0.2, v.k * Math.exp(-e.deltaY * 0.0015)));
                const gx = (vb.x - v.x) / v.k;
                const gy = (vb.y - v.y) / v.k;
                return { k, x: vb.x - gx * k, y: vb.y - gy * k };
            });
        };
        el.addEventListener('wheel', onWheel, { passive: false });
        return () => el.removeEventListener('wheel', onWheel);
    }, []);

    const onPointerMove = (e: RPointerEvent) => {
        const d = drag.current;
        if (!d) return;
        if (d.kind === 'node') {
            const g = toGraph(e.clientX, e.clientY);
            const p = pos.current.get(d.id);
            if (p) {
                p.x = g.x;
                p.y = g.y;
                p.vx = p.vy = 0;
                d.moved = true;
                heat(0.25);
            }
        } else {
            const el = svg.current!;
            const scale = W / el.clientWidth;
            setView((v) => ({ ...v, x: d.vx + (e.clientX - d.cx) * scale, y: d.vy + (e.clientY - d.cy) * scale }));
        }
    };

    const endDrag = () => {
        const d = drag.current;
        if (d?.kind === 'node') {
            const p = pos.current.get(d.id);
            if (p) p.fixed = false;
            if (!d.moved) {
                const now = Date.now();
                if (lastClick.current.id === d.id && now - lastClick.current.t < 350) onCenter(d.id);
                else onSelect(d.id);
                lastClick.current = { id: d.id, t: now };
            }
        }
        drag.current = null;
        setDragging(false);
    };

    // Keep getting pointer moves while dragging outside the canvas (fails harmlessly for odd pointers).
    const capture = (pointerId: number) => {
        try {
            svg.current?.setPointerCapture(pointerId);
        } catch {
            /* no active pointer with that id */
        }
    };

    const showLabel = (n: GraphNode) =>
        n.center || n.id === selected || n.id === hover || data.nodes.length <= 40 || n.kind !== 'file';

    return (
        <svg
            ref={svg}
            className={`graph-canvas${dragging ? ' dragging' : ''}`}
            viewBox={`${-W / 2} ${-H / 2} ${W} ${H}`}
            preserveAspectRatio="xMidYMid meet"
            role="img"
            aria-label={`Graph with ${data.nodes.length} nodes and ${data.edges.length} links`}
            data-testid="graph-canvas"
            onPointerDown={(e) => {
                if (e.target !== svg.current) return; // nodes handle their own
                capture(e.pointerId);
                drag.current = { kind: 'pan', cx: e.clientX, cy: e.clientY, vx: view.x, vy: view.y };
                setDragging(true);
                onSelect(null);
            }}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
        >
            <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
                {data.edges.map((e) => {
                    const p = pos.current.get(e.source);
                    const q = pos.current.get(e.target);
                    if (!p || !q) return null;
                    const lit = selected && (e.source === selected || e.target === selected);
                    return (
                        <line key={`${e.source}|${e.target}`} className="edge" x1={p.x} y1={p.y} x2={q.x} y2={q.y}
                            style={lit ? { strokeOpacity: 0.9, strokeWidth: 2 } : undefined}>
                            <title>{e.rel}</title>
                        </line>
                    );
                })}
                {data.nodes.map((n) => {
                    const p = pos.current.get(n.id);
                    if (!p) return null;
                    const r = radius(n);
                    const label = n.label.length > 30 ? `${n.label.slice(0, 29)}…` : n.label;
                    return (
                        <g
                            key={n.id}
                            className={`node${n.exists ? '' : ' missing'}${n.center ? ' center' : ''}${n.id === selected ? ' selected' : ''}`}
                            transform={`translate(${p.x} ${p.y})`}
                            data-node={n.id}
                            onPointerDown={(e) => {
                                e.stopPropagation();
                                capture(e.pointerId);
                                drag.current = { kind: 'node', id: n.id, moved: false };
                                p.fixed = true;
                                setDragging(true);
                            }}
                            onPointerEnter={() => setHover(n.id)}
                            onPointerLeave={() => setHover((h) => (h === n.id ? null : h))}
                        >
                            <circle r={r} style={{ fill: `var(--k-${n.kind})` }}>
                                <title>{`${n.kind}: ${n.label}${n.summary ? `\n${n.summary}` : ''}`}</title>
                            </circle>
                            {showLabel(n) && <text x={r + 4} y={4}>{label}</text>}
                        </g>
                    );
                })}
            </g>
        </svg>
    );
}
