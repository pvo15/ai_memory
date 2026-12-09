"""
Simple markdown notes with [[links]], written by you (dashboard, Notes tab) or by the AIs (MCP).

A memory is one short fact; a note is a longer write-up: a how-to, meeting notes, an overview of a
feature. Notes link to other things with [[...]]:
    [[BBPT-1688]]                       a Jira ticket (plain ticket keys in the text count too)
    [[Highway.BBP.Web/src/App.tsx]]     a code file ([[src/App.tsx]] also works: the first repo that has it)
    [[memory:63]]                       a memory
    [[Release checklist]]               another note, by title (it may not exist yet)
    [[target|shown text]]               any of the above with another label

The links are stored in note_links (rebuilt on every save), so backlinks ("linked from") and the
graph view (graph.py) are quick. Notes stay in this database: team sync does not copy them yet.
"""
import re
import time
from contextlib import closing

import codesearch
import tasks

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes(
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  title      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  body       TEXT NOT NULL DEFAULT '',
  project    TEXT NOT NULL DEFAULT '',
  tags       TEXT NOT NULL DEFAULT '',
  private    INTEGER NOT NULL DEFAULT 0,
  source     TEXT NOT NULL DEFAULT '',       -- who wrote it: dashboard, claude-code, glm, ...
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
  title, body, tags, content='notes', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN
  INSERT INTO notes_fts(rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN
  INSERT INTO notes_fts(notes_fts, rowid, title, body, tags) VALUES ('delete', old.id, old.title, old.body, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE ON notes BEGIN
  INSERT INTO notes_fts(notes_fts, rowid, title, body, tags) VALUES ('delete', old.id, old.title, old.body, old.tags);
  INSERT INTO notes_fts(rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;
CREATE TABLE IF NOT EXISTS note_links(
  note_id INTEGER NOT NULL,
  kind    TEXT NOT NULL,                     -- ticket | file | memory | note
  target  TEXT NOT NULL,                     -- BBPT-1688 | <repo>/<path> | 63 | note title (as written)
  PRIMARY KEY (note_id, kind, target)
);
CREATE INDEX IF NOT EXISTS note_links_by_target ON note_links(kind, target);
"""

WIKI_RE = re.compile(r"\[\[([^\[\]\n|]{1,200})(?:\|([^\[\]\n]{0,200}))?\]\]")
KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]+-\d+)\b")
FULL_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]+-\d+$")
MAX_TITLE, MAX_BODY = 200, 200_000


def classify(target: str) -> tuple[str, str]:
    """[[target]] -> (kind, raw target). Files are resolved to <repo>/<path> later (needs the DB)."""
    t = target.strip()
    low = t.lower()
    if low.startswith("memory:") and low[7:].strip().isdigit():
        return "memory", low[7:].strip()
    if FULL_KEY_RE.match(t):
        return "ticket", tasks.norm_key(t)
    ext = "." + t.rsplit(".", 1)[-1].lower() if "." in t.rsplit("/", 1)[-1] else ""
    if "/" in t or ext in codesearch.EXTS:
        return "file", t.lstrip("./")
    return "note", t


def parse_links(text: str) -> list[tuple[str, str]]:
    """Every link in a note body, in order, without duplicates: [[...]] plus plain ticket keys."""
    out: list[tuple[str, str]] = []
    for m in WIKI_RE.finditer(text or ""):
        link = classify(m.group(1))
        if link[1] and link not in out:
            out.append(link)
    plain = WIKI_RE.sub(" ", text or "")
    for k in KEY_RE.findall(plain):
        k = tasks.norm_key(k)
        wanted = not tasks.AUTO_PREFIXES or k.split("-")[0] in tasks.AUTO_PREFIXES
        if wanted and ("ticket", k) not in out:
            out.append(("ticket", k))
    return out


def resolve(db, kind: str, target: str) -> str:
    """The stored form of a link target: files as <repo>/<path> when a connected repo has them.
    Note titles stay as written; they are compared case-insensitively."""
    if kind == "file":
        hit = codesearch.resolve_file(db, list(codesearch.CODE_PROJECTS), target)
        return f"{hit[0]}/{hit[1]}" if hit else target
    return target


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()}


def get(db, title: str = "", note_id: int = 0):
    with closing(db()) as con:
        if note_id:
            return con.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        return con.execute("SELECT * FROM notes WHERE title=?", (title.strip(),)).fetchone()


def save(db, title: str, body: str, project: str = "", tags: list[str] | str | None = None,
         private: bool = False, source: str = "", note_id: int = 0) -> tuple[bool, str, int]:
    """Create a note, or update it (by id, else by title). Returns (ok, message, id)."""
    title = " ".join((title or "").split())[:MAX_TITLE]
    body = (body or "")[:MAX_BODY]
    if not title:
        return False, "A note needs a title.", 0
    if "[[" in title or "]]" in title or "|" in title:
        return False, "A title can't contain [[, ]] or |.", 0
    tag_text = ",".join(t.strip() for t in (tags.split(",") if isinstance(tags, str) else tags or []) if t.strip())
    links = [(k, resolve(db, k, t)) for k, t in parse_links(body)]
    now = time.time()
    with closing(db()) as con, con:
        same = con.execute("SELECT id FROM notes WHERE title=?", (title,)).fetchone()
        if note_id:
            if not con.execute("SELECT 1 FROM notes WHERE id=?", (note_id,)).fetchone():
                return False, f"No note {note_id}.", 0
            if same and same["id"] != note_id:
                return False, f'Another note is already called "{title}".', 0
            con.execute("UPDATE notes SET title=?, body=?, project=?, tags=?, private=?, updated_at=?"
                        + (", source=?" if source else "") + " WHERE id=?",
                        (title, body, project.strip(), tag_text, int(bool(private)), now)
                        + ((source,) if source else ()) + (note_id,))
            nid, verb = note_id, "Updated"
        elif same:
            con.execute("UPDATE notes SET body=?, project=?, tags=?, private=?, updated_at=? WHERE id=?",
                        (body, project.strip(), tag_text, int(bool(private)), now, same["id"]))
            nid, verb = same["id"], "Updated"
        else:
            nid = con.execute("INSERT INTO notes(title,body,project,tags,private,source,created_at,updated_at)"
                              " VALUES (?,?,?,?,?,?,?,?)", (title, body, project.strip(), tag_text,
                                                            int(bool(private)), source.strip(), now, now)).lastrowid
            verb = "Created"
        con.execute("DELETE FROM note_links WHERE note_id=?", (nid,))
        con.executemany("INSERT OR IGNORE INTO note_links(note_id,kind,target) VALUES (?,?,?)",
                        [(nid, k, t) for k, t in links])
    return True, f'{verb} note "{title}" ({len(links)} link{"s" * (len(links) != 1)}).', nid


def delete(db, note_id: int) -> tuple[bool, str]:
    with closing(db()) as con, con:
        r = con.execute("SELECT title FROM notes WHERE id=?", (note_id,)).fetchone()
        if not r:
            return False, f"No note {note_id}."
        con.execute("DELETE FROM note_links WHERE note_id=?", (note_id,))
        con.execute("DELETE FROM notes WHERE id=?", (note_id,))
    return True, f'Deleted note "{r["title"]}". Links to it from other notes now point to a missing note.'


def backlinks(db, kind: str, target: str) -> list[dict]:
    """Notes that link to this ticket / file / memory / note."""
    same = " COLLATE NOCASE" if kind == "note" else ""
    with closing(db()) as con:
        return [_row(r) for r in con.execute(
            "SELECT DISTINCT n.id, n.title, n.updated_at FROM note_links l JOIN notes n ON n.id=l.note_id "
            f"WHERE l.kind=? AND l.target=?{same} ORDER BY n.updated_at DESC", (kind, target)).fetchall()]


def outgoing(db, note_id: int) -> list[dict]:
    """A note's links, with whether the target exists (note) and its id."""
    with closing(db()) as con:
        out = []
        for r in con.execute("SELECT kind, target FROM note_links WHERE note_id=? ORDER BY kind, target", (note_id,)):
            item = {"kind": r["kind"], "target": r["target"], "exists": True}
            if r["kind"] == "note":
                n = con.execute("SELECT id, title FROM notes WHERE title=?", (r["target"],)).fetchone()
                item.update(exists=bool(n), id=n["id"] if n else None, target=n["title"] if n else r["target"])
            elif r["kind"] == "ticket":
                s = con.execute("SELECT summary, status FROM jira_stories WHERE key=?", (r["target"],)).fetchone()
                item.update(exists=bool(s), summary=s["summary"] if s else "", status=s["status"] if s else "")
            elif r["kind"] == "memory":
                m = con.execute("SELECT content FROM memories WHERE id=?", (int(r["target"]),)).fetchone()
                item.update(exists=bool(m), summary=(m["content"][:120] if m else ""))
            out.append(item)
        return out


def search(db, query: str, project: str = "", limit: int = 20) -> list[dict]:
    words = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) > 1][:20]
    with closing(db()) as con:
        if words:
            sql = ("SELECT n.*, snippet(notes_fts, 1, '', '', ' … ', 16) AS snip FROM notes_fts "
                   "JOIN notes n ON n.id = notes_fts.rowid WHERE notes_fts MATCH ?")
            args: list = [" OR ".join(f'"{w}"' for w in words)]
        else:
            sql, args = "SELECT n.*, substr(n.body, 1, 160) AS snip FROM notes n WHERE 1=1", []
        if project:
            ps = codesearch.group_of(project)
            sql += f" AND (n.project IN ({','.join('?' * len(ps))}) OR n.project='')"
            args += ps
        sql += (" ORDER BY bm25(notes_fts, 4.0, 1.0, 2.0)" if words else " ORDER BY n.updated_at DESC") + " LIMIT ?"
        rows = con.execute(sql, args + [max(1, min(limit, 200))]).fetchall()
        counts = {r["note_id"]: r["n"] for r in con.execute(
            "SELECT note_id, count(*) AS n FROM note_links GROUP BY note_id")}
    return [{"id": r["id"], "title": r["title"], "project": r["project"], "tags": r["tags"],
             "private": bool(r["private"]), "source": r["source"], "updated_at": r["updated_at"],
             "snippet": " ".join((r["snip"] or "").split()), "links": counts.get(r["id"], 0)} for r in rows]


def detail(db, note_id: int = 0, title: str = "") -> dict | None:
    r = get(db, title, note_id)
    if not r:
        return None
    d = _row(r)
    d["private"] = bool(d["private"])
    d["links"] = outgoing(db, r["id"])
    d["backlinks"] = backlinks(db, "note", r["title"])
    return d


def for_tickets(db, keys: list[str], limit: int = 3) -> list[dict]:
    """Notes that link to any of these tickets, newest first (used by the chat)."""
    if not keys:
        return []
    with closing(db()) as con:
        return [_row(r) for r in con.execute(
            f"SELECT DISTINCT n.* FROM note_links l JOIN notes n ON n.id=l.note_id WHERE l.kind='ticket' "
            f"AND l.target IN ({','.join('?' * len(keys))}) ORDER BY n.updated_at DESC LIMIT ?",
            (*keys, limit)).fetchall()]


def _fmt_links(links: list[dict]) -> str:
    def one(x):
        if x["kind"] == "note":
            return f"[[{x['target']}]]" + ("" if x["exists"] else " (no such note yet)")
        if x["kind"] == "memory":
            return f"memory [{x['target']}]" + (f": {x.get('summary', '')}" if x.get("summary") else "")
        if x["kind"] == "ticket":
            return f"{x['target']}" + (f" [{x['status']}] {x['summary']}" if x.get("status") else " (not cached)")
        return x["target"]
    return "\n".join(f"- {x['kind']}: {one(x)}" for x in links) or "(none)"


def register(mcp, db) -> None:
    with closing(db()) as con, con:
        con.executescript(SCHEMA)

    @mcp.tool()
    def note_write(title: str, body: str, project: str = "", tags: list[str] | None = None,
                   private: bool = False, source: str = "") -> str:
        """Create or update a NOTE (a longer markdown write-up: a how-to, meeting notes, an overview
        of a feature). For one short fact use `remember` instead. Writing an existing title
        replaces its body.

        Link with [[...]]: [[PROJ-123]] a Jira ticket, [[repo/src/file.tsx]] or [[src/file.tsx]] a
        code file, [[memory:63]] a memory, [[Other note title]] another note. Plain ticket keys
        count as links too. The dashboard shows these links as a graph.
        project: repo folder name, or empty for global. source: your tool name.
        Never put secrets, passwords or tokens in a note."""
        import sync
        if sync.SECRET_RE.search(body or "") or sync.SECRET_RE.search(title or ""):
            return "Not saved: this looks like it contains a secret. Write the note without the value."
        ok, msg, _ = save(db, title, body, project, tags, private, source)
        return msg

    @mcp.tool()
    def note_read(title: str) -> str:
        """Read a note by its title: the text, what it links to, and which notes link to it."""
        d = detail(db, title=title)
        if not d:
            hits = search(db, title, limit=5)
            near = "\n".join(f"- {h['title']}" for h in hits)
            return f'No note called "{title}".' + (f" Similar:\n{near}" if near else "")
        back = "\n".join(f"- [[{b['title']}]]" for b in d["backlinks"]) or "(none)"
        meta = ", ".join(x for x in (d["project"] and f"project={d['project']}",
                                     d["tags"] and f"tags={d['tags']}", d["source"] and f"from={d['source']}") if x)
        return (f"# {d['title']}\n" + (f"_{meta}_\n" if meta else "") + f"\n{d['body']}\n\n"
                f"Links:\n{_fmt_links(d['links'])}\n\nLinked from:\n{back}")

    @mcp.tool()
    def note_search(query: str, project: str = "", limit: int = 10) -> str:
        """Search notes by words in their title, text or tags. project: optional repo folder name
        (returns that project's notes plus global ones)."""
        hits = search(db, query, project, limit)
        if not hits:
            return "No matching notes."
        return "\n".join(f"- [[{h['title']}]]" + (f" ({h['project']})" if h["project"] else "")
                         + (f": {h['snippet'][:160]}" if h["snippet"] else "") for h in hits)

    @mcp.tool()
    def note_delete(title: str) -> str:
        """Delete a note by its title (only when the user asks)."""
        r = get(db, title)
        if not r:
            return f'No note called "{title}".'
        return delete(db, r["id"])[1]
