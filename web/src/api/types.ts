// Shapes returned by the Python API in ../dashboard.py

export interface Bar {
    label: string;
    n: number;
    summary?: string | null;
}

export interface CodeIndexStatus {
    state?: 'indexing' | 'ready' | 'error';
    done?: number;
    total?: number;
    finished?: number;
    changed?: number;
    error?: string;
}

/** A repo folder ai-memory reads (CODE_PROJECTS), read-only. */
export interface ConnectedRepo {
    name: string;
    /** Folder on the Mac. */
    path: string;
    /** false: in CODE_PROJECTS but no such folder. */
    found: boolean;
    branch: string;
    files: number;
    chunks: number;
    /** chunks with a meaning vector (MLX) */
    vectors: number;
    commits: number;
    last_commit: number | null;
    rules_files: number;
    /** repos searched together with this one (PROJECT_GROUPS) */
    linked: string[];
    /** 'env': from CODE_PROJECTS (remove it there); 'dashboard': connected here, can be disconnected. */
    origin: 'env' | 'dashboard';
    index: CodeIndexStatus;
}

/** A git repo inside the projects folder that can be connected. */
export interface AvailableRepo {
    name: string;
    connected: boolean;
}

export interface Overview {
    counts: {
        memories: number;
        tasks_active: number;
        tasks_total: number;
        jira: number;
        code_files: number;
        code_chunks: number;
        commits: number;
        commits_keyed: number;
    };
    server: { uptime_s: number; db_bytes: number };
    /** state: 'up' | 'down' (worked before, not answering) | 'off' (MLX=off or not installed: keyword search). */
    mlx: { up: boolean; state: 'up' | 'down' | 'off'; mode: 'auto' | 'off'; url: string };
    jira: { configured: boolean; last_sync: number | null; last_result: string; next_sync: number | null };
    backup: { next: number; tz: string; count: number };
    code: {
        projects: string[];
        /** repos that code search covers together (default repo + linked ones) */
        group: string[];
        status: Record<string, CodeIndexStatus>;
    };
    repos: ConnectedRepo[];
    charts: {
        jira_status: Bar[];
        jira_type: Bar[];
        commits_week: Bar[];
        code_folders: Bar[];
        top_tickets: Bar[];
    };
}

export interface JiraRow {
    key: string;
    summary: string;
    status: string;
    type: string | null;
    updated: string | null;
    fetched_at: number;
}

export interface JiraDetail {
    story: { key: string; summary: string; status: string; text: string; fetched_at: number } | null;
    commits: { hash: string; date: number; author: string; subject: string }[];
}

export interface Memory {
    id: number;
    content: string;
    tags: string;
    project: string;
    source: string;
    updated_at: number;
    /** 1 = stays on this Mac; 0 = shared with the team at the next sync. */
    private: number;
    /** '' = written here; otherwise the teammate it was synced from (read-only). */
    author: string;
    /** Looks like it contains a credential: never exported by team sync. */
    looks_secret?: boolean;
}

export interface SyncStatus {
    configured: boolean;
    problem: string;
    author: string;
    repo: string;
    branch: string;
    interval_min: number;
    grace_min: number;
    last_at: number | null;
    last_result: string;
    error: string;
    error_at: number | null;
    shared: number;
    private: number;
    team: number;
    teammates: number;
}

export interface CodeResult {
    id: number;
    /** repo the result is from (web + API are searched together) */
    project: string;
    file: string;
    start: number;
    end: number;
    text: string;
    sim: number | null;
    rrf: number;
    why: string;
}

export interface CodeSearch {
    results: CodeResult[];
    note: string;
    /** repos searched: the project and the ones linked to it */
    repos: string[];
    ms: number;
}

export interface BackupFile {
    file: string;
    bytes: number;
    mtime: number;
}

export type LogLevel = 'info' | 'warn' | 'error';

export interface LogLine {
    t: number | null;
    src: string;
    line: string;
    level: LogLevel;
}

export interface Job {
    state: 'running' | 'done' | 'error';
    started?: number;
    finished?: number;
    result?: string;
}

export type ActionName = 'jira_sync' | 'code_index' | 'backup_now' | 'memory_sync';

export interface BlameCommit {
    hash: string;
    lines: number[];
    author: string;
    date: number;
    subject: string;
    keys: string[];
    uncommitted: boolean;
}

export interface Explanation {
    project: string;
    location: {
        file: string;
        start: number;
        end: number;
        matched: number;
        total: number;
        method: 'exact' | 'similar';
        score: number;
    } | null;
    code?: string;
    commits: BlameCommit[];
    stories: { key: string; summary: string; status: string; text: string; lines: number }[];
    decisions: { key: string; content: string; source: string; created_at: number }[];
    ms: number;
}

export interface FileHit {
    project: string;
    file: string;
    score: number;
    chunks: number;
    spans: [number, number][];
    why: string;
}

export interface FileView {
    project?: string;
    file: string;
    text: string;
    lines: number;
    why: string;
    commits: { hash: string; date: number; author: string; subject: string }[];
    error?: string;
}

export type HealthStatus = 'good' | 'warning' | 'critical' | 'off';

export interface RunningJob {
    id: number;
    kind: 'code_index' | 'jira_sync' | 'backup' | 'explain' | string;
    label: string;
    source: string;
    state: 'running' | 'stopping' | 'done' | 'stopped' | 'error';
    started: number;
    finished?: number;
    progress: string;
    error?: string;
}

export interface Health {
    overall: HealthStatus;
    checks: { name: string; status: HealthStatus; detail: string }[];
    jobs: { running: RunningJob[]; recent: RunningJob[] };
    at: number;
}

/* ---------------------------------------------------------------- Rules tab */
export interface RuleFileRow {
    file: string;
    /** folder inside the repo, "(top)" for the root */
    folder: string;
    sections: number;
    headings: string[];
    mtime: number;
}

export interface RulesList {
    project: string;
    globs: string[];
    files: RuleFileRow[];
    error?: string;
}

export interface RuleFileView {
    project: string;
    file: string;
    text: string;
    mtime: number;
    error?: string;
}

export interface RuleHit {
    file: string;
    heading: string;
    snip: string;
}

// ---------------------------------------------------------------- clean-up view
export interface CleanupMemory {
    id: number;
    content: string;
    project: string;
    source: string;
    author: string;
    private: number;
    created_at: number;
    updated_at: number;
    /** Copied from a Claude Code memory file: delete the file, not the copy. */
    from_file: boolean;
}

export interface StaleTask {
    key: string;
    title: string;
    project: string;
    branch: string;
    updated_at: number;
    last: { kind: string; content: string; created_at: number } | null;
}

export interface Cleanup {
    tracking_since: number;
    /** false until recalls were counted long enough for "never recalled" to mean something */
    tracking_ready: boolean;
    never_recalled: CleanupMemory[];
    never_recalled_total: number;
    never_recalled_days: number;
    duplicates: { score: number; a: CleanupMemory; b: CleanupMemory }[];
    stale_tasks: StaleTask[];
    stale_task_days: number;
    total_memories: number;
}

/** How this browser is logged in: saved token, the automatic localhost cookie, or single sign-on. */
export interface AuthMe {
    via: 'token' | 'local' | 'sso';
    label: string; // the SSO provider's name, e.g. "WSO2"
    user?: string;
    name?: string;
    email?: string;
    groups?: string[];
    expires_at?: number;
}

export type ChatModel = 'local' | 'claude';

/** What the chat answer was built from (first line of the /api/chat stream). */
export interface ChatSources {
    model: ChatModel;
    ms: number;
    stories: { key: string; summary: string; status: string }[];
    files: { project: string; file: string }[];
    code: { project: string; file: string; start: number; end: number }[];
    /** Confluence pages (PRDs, user stories) the answer used */
    docs: { title: string; url: string }[];
    /** Notes (Notes tab) the answer used */
    notes?: { id: number; title: string }[];
}

/** A Confluence folder / page / space added on the dashboard; every page under it is synced. */
export interface ConfluenceSource {
    id: number;
    url: string;
    site: string;
    kind: 'folder' | 'page' | 'space';
    ref: string;
    title: string;
    pages: number;
    error: string;
    added_at: number;
    synced_at: number | null;
    syncing: boolean;
}

export interface ConfluenceSources {
    sources: ConfluenceSource[];
    /** sites that may be read: CONFLUENCE_SITES + the sites of added sources */
    sites: string[];
    login: boolean;
    cached_pages: number;
}

// ---------------------------------------------------------------- notes + graph
export interface NoteHit {
    id: number;
    title: string;
    project: string;
    tags: string;
    private: boolean;
    source: string;
    updated_at: number;
    snippet: string;
    links: number;
}

export interface NoteLink {
    kind: 'ticket' | 'file' | 'memory' | 'note';
    target: string;
    exists: boolean;
    id?: number | null;
    summary?: string;
    status?: string;
}

export interface NoteDetail {
    id: number;
    title: string;
    body: string;
    project: string;
    tags: string;
    private: boolean;
    source: string;
    created_at: number;
    updated_at: number;
    links: NoteLink[];
    backlinks: { id: number; title: string; updated_at: number }[];
}

export type GraphKind = 'note' | 'ticket' | 'file' | 'memory' | 'page';

export interface GraphNode {
    id: string;
    kind: GraphKind;
    label: string;
    summary: string;
    exists: boolean;
    status?: string;
    url?: string;
    project?: string;
    center?: boolean;
}

export interface GraphData {
    nodes: GraphNode[];
    edges: { source: string; target: string; rel: string }[];
    cut: boolean;
    limit: number;
    center: string;
    depth: number;
    kinds: GraphKind[];
}
