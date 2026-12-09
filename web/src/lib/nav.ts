// Deep links inside the dashboard, kept in the URL hash: "#jira?key=PROJ-1", "#code?file=repo/src/x.tsx",
// "#notes?title=Release checklist", "#graph?center=ticket:PROJ-1". Plain "#jira" still works.
import { useEffect, useState } from 'react';

export function hashTab(): string {
    return location.hash.slice(1).split('?')[0];
}

function hashParams(): URLSearchParams {
    return new URLSearchParams(location.hash.slice(1).split('?')[1] ?? '');
}

export function hashHref(tab: string, params: Record<string, string> = {}): string {
    const q = new URLSearchParams(params).toString();
    return `#${tab}${q ? `?${q}` : ''}`;
}

export function go(tab: string, params: Record<string, string> = {}) {
    location.hash = hashHref(tab, params).slice(1);
}

/** One hash parameter, updated when the hash changes. */
export function useHashParam(name: string): string | null {
    const [value, setValue] = useState(() => hashParams().get(name));
    useEffect(() => {
        const on = () => setValue(hashParams().get(name));
        addEventListener('hashchange', on);
        return () => removeEventListener('hashchange', on);
    }, [name]);
    return value;
}

// ---------------------------------------------------------------- [[links]] (same rules as notes.py)
export type LinkKind = 'ticket' | 'file' | 'memory' | 'note';
const EXTS = /\.(tsx?|jsx?|mjs|cjs|json|md|s?css|html|ya?ml|cs|java|kt|py|go|sql|graphql|proto)$/i;

export function classifyLink(raw: string): { kind: LinkKind; target: string } {
    const t = raw.trim();
    const mem = t.match(/^memory:\s*(\d+)$/i);
    if (mem) return { kind: 'memory', target: mem[1] };
    if (/^[A-Za-z][A-Za-z0-9]+-\d+$/.test(t)) return { kind: 'ticket', target: t.toUpperCase() };
    const last = t.split('/').pop() ?? '';
    if (t.includes('/') || EXTS.test(last)) return { kind: 'file', target: t.replace(/^\.?\//, '') };
    return { kind: 'note', target: t };
}

/** Where a [[link]] goes in the dashboard. */
export function linkHref(kind: LinkKind | 'page', target: string): string {
    if (kind === 'ticket') return hashHref('jira', { key: target });
    if (kind === 'file') return hashHref('code', { file: target });
    if (kind === 'note') return hashHref('notes', { title: target });
    if (kind === 'memory') return hashHref('graph', { center: `memory:${target}` });
    return hashHref('graph', { center: `page:${target}` });
}

/** The graph view centred on a node id (note:12, ticket:PROJ-1, file:repo/path …). */
export const graphHref = (id: string) => hashHref('graph', { center: id });
