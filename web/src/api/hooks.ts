import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiFetch, qs } from './client';
import type {
    ActionName,
    AuthMe,
    AvailableRepo,
    BackupFile,
    ChatModel,
    ConfluenceSources,
    Cleanup,
    CodeSearch,
    Explanation,
    FileHit,
    FileView,
    GraphData,
    GraphNode,
    Health,
    JiraDetail,
    JiraRow,
    Job,
    LogLine,
    Memory,
    NoteDetail,
    NoteHit,
    Overview,
    RuleFileView,
    RuleHit,
    RulesList,
    SyncStatus,
} from './types';

/** Auto-refresh interval for "live" data (ms); `false` when the user turned it off. */
export type Poll = number | false;

export const useOverview = (poll: Poll) =>
    useQuery({ queryKey: ['overview'], queryFn: () => apiFetch<Overview>('/api/overview'), refetchInterval: poll });

/** How this browser is logged in (token, automatic localhost cookie, or single sign-on). */
export const useMe = () =>
    useQuery({ queryKey: ['me'], queryFn: () => apiFetch<AuthMe>('/api/auth/me'), staleTime: 60_000 });

export const useJobs = (poll: Poll) =>
    useQuery({ queryKey: ['jobs'], queryFn: () => apiFetch<Record<string, Job>>('/api/jobs'), refetchInterval: poll });

export const useJira = (q: string, status: string) =>
    useQuery({
        queryKey: ['jira', q, status],
        queryFn: () => apiFetch<JiraRow[]>(`/api/jira?${qs({ q, status })}`),
        placeholderData: keepPreviousData,
    });

export const useJiraStory = (key: string | null) =>
    useQuery({
        queryKey: ['story', key],
        queryFn: () => apiFetch<JiraDetail>(`/api/jira/story?${qs({ key: key ?? '' })}`),
        enabled: !!key,
    });

export const useMemories = (q: string) =>
    useQuery({
        queryKey: ['memories', q],
        queryFn: () => apiFetch<Memory[]>(`/api/memories?${qs({ q })}`),
        placeholderData: keepPreviousData,
    });

export const useCodeSearch = (q: string, path: string) =>
    useQuery({
        queryKey: ['code', q, path],
        queryFn: () => apiFetch<CodeSearch>(`/api/code/search?${qs({ q, path })}`),
        enabled: q.trim().length > 0,
        staleTime: 60_000,
    });

export const useFindFiles = (q: string) =>
    useQuery({
        queryKey: ['files', q],
        queryFn: () => apiFetch<{ results: FileHit[]; total: number; repos: string[]; ms: number }>(`/api/code/files?${qs({ q })}`),
        enabled: q.trim().length > 0,
        placeholderData: keepPreviousData,
        staleTime: 30_000,
    });

export const useFile = (project: string, path: string | null) =>
    useQuery({
        queryKey: ['file', project, path],
        queryFn: () => apiFetch<FileView>(`/api/code/file?${qs({ project, path: path ?? '' })}`),
        enabled: !!path,
    });

export const useBackups = () =>
    useQuery({
        queryKey: ['backups'],
        queryFn: () => apiFetch<{ files: BackupFile[]; dir: string }>('/api/backups'),
    });

export const useLogs = (source: string, level: string, q: string, poll: Poll) =>
    useQuery({
        queryKey: ['logs', source, level, q],
        queryFn: () => apiFetch<LogLine[]>(`/api/logs?${qs({ source, level, q, n: 800 })}`),
        refetchInterval: poll,
        placeholderData: keepPreviousData,
    });

/** Find pasted code in the repo + git blame + stories. */
export const useExplain = () =>
    useMutation({
        mutationFn: (code: string) =>
            apiFetch<Explanation>('/api/explain', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ code }),
            }),
    });

export const useHealth = (poll: Poll) =>
    useQuery({ queryKey: ['health'], queryFn: () => apiFetch<Health>('/api/health'), refetchInterval: poll ? 3000 : false });

/** Stop one running job (id) or all of them ('all'). */
export function useStopJob() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (id: number | 'all') =>
            apiFetch<{ ok: boolean; message: string }>(`/api/jobs/stop/${id}`, { method: 'POST' }),
        onSettled: () => {
            for (const key of ['health', 'jobs', 'overview']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

export const useSyncStatus = (poll: Poll) =>
    useQuery({ queryKey: ['sync'], queryFn: () => apiFetch<SyncStatus>('/api/sync'), refetchInterval: poll });

/** Mark one of my memories private (stays here) or shared (goes to the team). */
export function useSetMemoryPrivate() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: ({ id, private: priv }: { id: number; private: boolean }) =>
            apiFetch<{ ok: boolean; message: string }>('/api/memory/private', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id, private: priv }),
            }),
        onSettled: () => {
            for (const key of ['memories', 'sync']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

/** Start a background job; refresh the views that show its effect. */
export function useAction() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (name: ActionName) =>
            apiFetch<{ ok: boolean; message: string }>(`/api/action/${name}`, { method: 'POST' }),
        onSettled: () => {
            for (const key of ['jobs', 'overview', 'backups', 'health', 'sync', 'memories']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

export const useRules = (project: string) =>
    useQuery({
        queryKey: ['rules', project],
        queryFn: () => apiFetch<RulesList>(`/api/rules?${qs({ project })}`),
        enabled: !!project,
    });

export const useRuleFile = (project: string, file: string | null) =>
    useQuery({
        queryKey: ['rule-file', project, file],
        queryFn: () => apiFetch<RuleFileView>(`/api/rules/file?${qs({ project, file: file ?? '' })}`),
        enabled: !!project && !!file,
    });

export const useRuleSearch = (project: string, q: string) =>
    useQuery({
        queryKey: ['rule-search', project, q],
        queryFn: () => apiFetch<{ project: string; results: RuleHit[]; error?: string }>(`/api/rules/search?${qs({ project, q })}`),
        enabled: !!project && q.trim().length > 0,
        placeholderData: keepPreviousData,
    });

// ---------------------------------------------------------------- clean-up + connecting repos
type Result = { ok: boolean; message: string };
const postJson = <T,>(path: string, body: unknown) =>
    apiFetch<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export const useCleanup = () =>
    useQuery({ queryKey: ['cleanup'], queryFn: () => apiFetch<Cleanup>('/api/cleanup') });

/** Delete one of my memories (same rules as the `forget` tool). */
export function useDeleteMemory() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (id: number) => postJson<Result>('/api/memory/delete', { id }),
        onSettled: () => {
            for (const key of ['cleanup', 'memories', 'overview', 'sync']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

export function useSetTaskStatus() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (v: { key: string; status: 'active' | 'paused' | 'done' }) => postJson<Result>('/api/task/status', v),
        onSettled: () => {
            for (const key of ['cleanup', 'overview']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

export const useAvailableRepos = (enabled: boolean) =>
    useQuery({
        queryKey: ['repos-available'],
        queryFn: () => apiFetch<AvailableRepo[]>('/api/projects/available'),
        enabled,
    });

/** Connect a repo folder (no restart) or disconnect one that was connected here. */
export function useConnectRepo() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (v: { name: string; linked_to?: string; disconnect?: boolean }) =>
            postJson<Result>(v.disconnect ? '/api/projects/disconnect' : '/api/projects/connect', {
                name: v.name,
                linked_to: v.linked_to ?? '',
            }),
        onSettled: () => {
            for (const key of ['overview', 'repos-available', 'health', 'rules']) void qc.invalidateQueries({ queryKey: [key] });
        },
    });
}

/** Which chat answer models the Mac helper offers right now. Re-checked every 15 s while the chat
 *  is open, so Local turns off as soon as MLX stops working (and back on when it returns). */
export const useChatModels = (enabled: boolean) =>
    useQuery({
        queryKey: ['chat-models'],
        queryFn: () => apiFetch<Record<ChatModel, boolean>>('/api/chat/models'),
        enabled,
        staleTime: 15_000,
        refetchInterval: enabled ? 15_000 : false,
    });

/** Confluence folders / pages / spaces synced for the chat (polls while one is syncing). */
export const useConfluenceSources = () =>
    useQuery({
        queryKey: ['confluence-sources'],
        queryFn: () => apiFetch<ConfluenceSources>('/api/confluence/sources'),
        refetchInterval: (q) => (q.state.data?.sources.some((s) => s.syncing) ? 2000 : false),
    });

export function useConfluenceSourceAction() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (v: { action: 'add'; url: string } | { action: 'remove' | 'sync'; id: number }) =>
            postJson<Result>(`/api/confluence/sources/${v.action}`, v.action === 'add' ? { url: v.url } : { id: v.id }),
        onSettled: () => {
            // the sync starts in a thread: look again shortly so the "syncing" state shows
            void qc.invalidateQueries({ queryKey: ['confluence-sources'] });
            setTimeout(() => void qc.invalidateQueries({ queryKey: ['confluence-sources'] }), 800);
        },
    });
}

// ---------------------------------------------------------------- notes + graph
export const useNotes = (q: string) =>
    useQuery({
        queryKey: ['notes', q],
        queryFn: () => apiFetch<{ notes: NoteHit[] }>(`/api/notes?${qs({ q })}`),
        placeholderData: keepPreviousData,
    });

export const useNote = (id: number | null, title: string | null) =>
    useQuery({
        queryKey: ['note', id, title],
        queryFn: async () => {
            try {
                return await apiFetch<NoteDetail>(`/api/note?${qs({ id: id ?? undefined, title: title ?? undefined })}`);
            } catch (e) {
                if ((e as Error).message === 'no such note') return null;
                throw e;
            }
        },
        enabled: !!id || !!title,
    });

export function useNoteSave() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (v: { id?: number; title: string; body: string; project: string; tags: string; private: boolean }) =>
            postJson<Result & { id: number }>('/api/note/save', v),
        onSettled: () => {
            void qc.invalidateQueries({ queryKey: ['notes'] });
            void qc.invalidateQueries({ queryKey: ['note'] });
            void qc.invalidateQueries({ queryKey: ['graph'] });
        },
    });
}

export function useNoteDelete() {
    const qc = useQueryClient();
    return useMutation({
        mutationFn: (id: number) => postJson<Result>('/api/note/delete', { id }),
        onSettled: () => {
            void qc.invalidateQueries({ queryKey: ['notes'] });
            void qc.invalidateQueries({ queryKey: ['note'] });
            void qc.invalidateQueries({ queryKey: ['graph'] });
        },
    });
}

export const useGraph = (center: string, depth: number, kinds: string[]) =>
    useQuery({
        queryKey: ['graph', center, depth, kinds.join(',')],
        queryFn: () => apiFetch<GraphData>(`/api/graph?${qs({ center, depth, kinds: kinds.join(',') })}`),
        placeholderData: keepPreviousData,
    });

export const useGraphFind = (q: string) =>
    useQuery({
        queryKey: ['graph-find', q],
        queryFn: () => apiFetch<{ results: Pick<GraphNode, 'id' | 'kind' | 'label' | 'summary'>[] }>(`/api/graph/find?${qs({ q })}`),
        enabled: q.trim().length > 1,
    });
