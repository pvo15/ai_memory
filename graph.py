"""
Graph view data: how notes, Jira tickets, code files, memories and PRD pages connect.

Node ids:  note:<id> · ticket:<KEY> · file:<repo>/<path> · memory:<id> · page:<site>/<page id>
           (a [[link]] to a note that doesn't exist yet: missing:<title>)
Edges come from what ai-memory already knows:
    note    -> anything it [[links]] to (notes.py, note_links)
    ticket <-> ticket: parent, subtasks, child stories, issue links (chat.dependency_keys)
    ticket  -> files its commits changed (chat.ticket_files)
    memory  -> tickets it mentions
    ticket  -> PRD / Confluence pages linked in the story (cached pages only)
build() walks out from one node (1-2 steps) or, with no centre, from every note; at most `limit`
nodes, and the reply says when it was cut.
"""
import re
from contextlib import closing

import chat
import confluence
import tasks

KINDS = ("note", "ticket", "file", "memory", "page")
KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]+-\d+)\b")
MAX_TICKET_FILES = 8      # per repo, as in the chat
MAX_MEMORIES = 8          # memories shown per ticket
MAX_FILE_TICKETS = 10     # tickets shown per file


def _kind(node: str) -> str:
    return node.split(":", 1)[0]


def _keys_in(text: str) -> list[str]:
    out = []
    for k in KEY_RE.findall(text or ""):
        k = tasks.norm_key(k)
        if (not tasks.AUTO_PREFIXES or k.split("-")[0] in tasks.AUTO_PREFIXES) and k not in out:
            out.append(k)
    return out


def neighbours(con, node: str) -> list[tuple[str, str]]:
    """[(other node, relation)] for one node."""
    kind, _, ref = node.partition(":")
    out: list[tuple[str, str]] = []
    if kind == "note":
        for r in con.execute("SELECT kind, target FROM note_links WHERE note_id=?", (int(ref),)):
            if r["kind"] == "note":
                n = con.execute("SELECT id FROM notes WHERE title=?", (r["target"],)).fetchone()
                out.append((f"note:{n['id']}" if n else f"missing:{r['target']}", "links"))
            else:
                out.append((f"{r['kind']}:{r['target']}", "links"))
        t = con.execute("SELECT title FROM notes WHERE id=?", (int(ref),)).fetchone()
        if t:
            for r in con.execute("SELECT note_id FROM note_links WHERE kind='note' AND target=? COLLATE NOCASE",
                                 (t["title"],)):
                out.append((f"note:{r['note_id']}", "links"))
    elif kind == "ticket":
        for k, rel in chat.dependency_keys(con, ref):
            out.append((f"ticket:{k}", rel))
        for f in chat.ticket_files(con, ref, MAX_TICKET_FILES):
            out.append((f"file:{f['project']}/{f['file']}", "changed"))
        for r in con.execute("SELECT note_id FROM note_links WHERE kind='ticket' AND target=?", (ref,)):
            out.append((f"note:{r['note_id']}", "links"))
        n = 0
        for r in con.execute("SELECT id, content FROM memories WHERE content LIKE ? ORDER BY updated_at DESC",
                             (f"%{ref}%",)):
            if ref in _keys_in(r["content"]):
                out.append((f"memory:{r['id']}", "mentions"))
                n += 1
                if n >= MAX_MEMORIES:
                    break
        s = con.execute("SELECT text FROM jira_stories WHERE key=?", (ref,)).fetchone()
        for site, _space, pkind, pid in confluence.LINK_RE.findall(s["text"] if s else ""):
            if pkind == "pages" and con.execute("SELECT 1 FROM confluence_pages WHERE site=? AND id=?",
                                                (site, pid)).fetchone():
                out.append((f"page:{site}/{pid}", "PRD"))
    elif kind == "file":
        project, _, path = ref.partition("/")
        for r in con.execute(
                "SELECT c.keys, count(*) AS n FROM git_commit_files f JOIN git_commits c "
                "ON c.project=f.project AND c.hash=f.hash WHERE f.project=? AND f.file=? AND c.keys!='' "
                "GROUP BY c.keys ORDER BY n DESC", (project, path)):
            for k in r["keys"].split(","):
                if k and (f"ticket:{k}", "changed") not in out:
                    out.append((f"ticket:{k}", "changed"))
            if len(out) >= MAX_FILE_TICKETS:
                break
        for r in con.execute("SELECT note_id FROM note_links WHERE kind='file' AND target=?", (ref,)):
            out.append((f"note:{r['note_id']}", "links"))
    elif kind == "memory":
        m = con.execute("SELECT content FROM memories WHERE id=?", (int(ref),)).fetchone()
        for k in _keys_in(m["content"] if m else ""):
            out.append((f"ticket:{k}", "mentions"))
        for r in con.execute("SELECT note_id FROM note_links WHERE kind='memory' AND target=?", (ref,)):
            out.append((f"note:{r['note_id']}", "links"))
    elif kind == "page":
        site, _, pid = ref.partition("/")
        for r in con.execute("SELECT key FROM jira_stories WHERE text LIKE ? LIMIT 20", (f"%{site}/wiki/%/pages/{pid}%",)):
            out.append((f"ticket:{r['key']}", "PRD"))
    return out


def describe(con, node: str) -> dict:
    """Label, summary and existence of a node, for drawing and the side panel."""
    kind, _, ref = node.partition(":")
    d = {"id": node, "kind": kind, "label": ref, "summary": "", "exists": True}
    if kind == "note":
        r = con.execute("SELECT title, body FROM notes WHERE id=?", (int(ref),)).fetchone()
        if r:
            d.update(label=r["title"], summary=" ".join(r["body"].split())[:200])
        else:
            d.update(exists=False)
    elif kind == "missing":
        d.update(kind="note", label=ref, summary="No such note yet", exists=False)
    elif kind == "ticket":
        r = con.execute("SELECT summary, status FROM jira_stories WHERE key=?", (ref,)).fetchone()
        if r:
            d.update(summary=r["summary"], status=r["status"])
        else:
            d.update(summary="Not in the Jira cache", exists=False)
    elif kind == "file":
        d.update(label=ref.rsplit("/", 1)[-1], summary=ref, project=ref.split("/", 1)[0])
    elif kind == "memory":
        r = con.execute("SELECT content FROM memories WHERE id=?", (int(ref),)).fetchone()
        if r:
            text = " ".join(r["content"].split())
            d.update(label=f"memory {ref}", summary=text[:240])
        else:
            d.update(exists=False, label=f"memory {ref}")
    elif kind == "page":
        site, _, pid = ref.partition("/")
        r = con.execute("SELECT title, url FROM confluence_pages WHERE site=? AND id=?", (site, pid)).fetchone()
        if r:
            d.update(label=r["title"], summary=r["url"], url=r["url"])
        else:
            d.update(exists=False)
    return d


def _wanted(node: str, kinds: set[str]) -> bool:
    k = _kind(node)
    return (k if k != "missing" else "note") in kinds


def build(db, center: str = "", depth: int = 1, kinds: set[str] | None = None, limit: int = 150) -> dict:
    kinds = (kinds or set(KINDS)) & set(KINDS) or set(KINDS)
    depth = max(1, min(int(depth or 1), 3))
    limit = max(10, min(int(limit or 150), 400))
    with closing(db()) as con:
        if center:
            if center.startswith("ticket:"):
                center = "ticket:" + tasks.norm_key(center[7:])
            start = [center]
        else:
            start = [f"note:{r['id']}" for r in con.execute("SELECT id FROM notes ORDER BY updated_at DESC")]
            depth = 1
        nodes: list[str] = []
        seen: set[str] = set()
        edges: dict[tuple[str, str], str] = {}
        cut = False
        frontier = []
        for s in start:
            if len(nodes) >= limit:
                cut = True
                break
            if s not in seen:
                seen.add(s)
                nodes.append(s)
                frontier.append(s)
        for _ in range(depth):
            nxt = []
            for n in frontier:
                for other, rel in neighbours(con, n):
                    if other == n or not (_wanted(other, kinds) or other in seen):
                        continue
                    if other not in seen:
                        if len(nodes) >= limit:
                            cut = True
                            continue
                        seen.add(other)
                        nodes.append(other)
                        nxt.append(other)
                    a, b = sorted((n, other))
                    edges.setdefault((a, b), rel)
            frontier = nxt
        # Links between nodes already on screen (e.g. two files of the same ticket's sibling).
        for n in nodes:
            if _kind(n) in ("note", "memory"):
                for other, rel in neighbours(con, n):
                    if other in seen and other != n:
                        a, b = sorted((n, other))
                        edges.setdefault((a, b), rel)
        out_nodes = [describe(con, n) for n in nodes]
    if center and out_nodes:
        out_nodes[0]["center"] = True
    return {"nodes": out_nodes, "edges": [{"source": a, "target": b, "rel": r} for (a, b), r in edges.items()],
            "cut": cut, "limit": limit, "center": center, "depth": depth, "kinds": sorted(kinds)}


def find(db, query: str, limit: int = 12) -> list[dict]:
    """Things to centre the graph on: tickets (key or words), notes, files."""
    import notes
    q = (query or "").strip()
    if not q:
        return []
    out: list[dict] = []
    with closing(db()) as con:
        if re.match(r"^[A-Za-z][A-Za-z0-9]+-\d*$", q):
            for r in con.execute("SELECT key, summary, status FROM jira_stories WHERE key LIKE ? ORDER BY key LIMIT 6",
                                 (tasks.norm_key(q) + "%",)):
                out.append({"id": f"ticket:{r['key']}", "kind": "ticket", "label": r["key"], "summary": r["summary"]})
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 1]
        if words and len(out) < 6:
            try:
                for r in con.execute(
                        "SELECT s.key, s.summary FROM jira_fts JOIN jira_stories s ON s.rowid=jira_fts.rowid "
                        "WHERE jira_fts MATCH ? ORDER BY bm25(jira_fts) LIMIT 5",
                        (" OR ".join(f'"{w}"' for w in words),)):
                    if not any(o["id"] == f"ticket:{r['key']}" for o in out):
                        out.append({"id": f"ticket:{r['key']}", "kind": "ticket", "label": r["key"], "summary": r["summary"]})
            except Exception:
                pass
        for r in con.execute("SELECT project, file FROM code_files WHERE file LIKE ? ORDER BY length(file) LIMIT 4",
                             (f"%{q}%",)):
            out.append({"id": f"file:{r['project']}/{r['file']}", "kind": "file",
                        "label": r["file"].rsplit("/", 1)[-1], "summary": f"{r['project']}/{r['file']}"})
    found = [{"id": f"note:{n['id']}", "kind": "note", "label": n["title"], "summary": n["snippet"][:120]}
             for n in notes.search(db, q, limit=4)]
    return (found + out)[:limit]  # notes first, best match first
