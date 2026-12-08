"""Confluence pages (PRDs, user stories, cross reviews) for the product chat and AI tools.

Two ways in:
  - Linked from Jira stories: every page / folder link in a cached story is fetched.
  - Sources added on the dashboard (Jira tab -> Confluence sources): a folder, page or space
    link; every page under it is synced (up to MAX_SOURCE_PAGES).
Fetched with the Jira login (CONFLUENCE_EMAIL / CONFLUENCE_API_TOKEN override it), cached as
plain text, refreshed every CACHE_TTL, searchable. The chat adds the sections of the pages that
match the question; the `confluence_page` tool reads one page.

The login is sent to the site a link points to, so only these sites are ever read:
CONFLUENCE_SITES (default: the Jira site) plus the sites of sources you added yourself on the
dashboard (*.atlassian.net only). A link inside a story never adds a site.
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from html.parser import HTMLParser

import jira

EMAIL = os.environ.get("CONFLUENCE_EMAIL") or jira.JIRA_EMAIL
TOKEN = os.environ.get("CONFLUENCE_API_TOKEN") or jira.JIRA_TOKEN
SITES = {s.strip().lower() for s in (os.environ.get("CONFLUENCE_SITES")
                                     or urllib.parse.urlparse(jira.JIRA_URL).hostname or "").split(",") if s.strip()}
CACHE_TTL = jira.CACHE_TTL
MAX_FOLDER_PAGES = 8      # pages taken from a folder linked in a story
MAX_SOURCE_PAGES = int(os.environ.get("CONFLUENCE_MAX_SOURCE_PAGES", "500"))  # per dashboard source
_extra_sites: set[str] = set()  # sites of dashboard sources (loaded in register)
_syncing: set[int] = set()      # source ids being synced right now

LINK_RE = re.compile(r"https://([\w.-]+)/wiki/spaces/([^/\s\"<>]+)/(pages|folder)/(\d+)")
SOURCE_RE = re.compile(r"^https://([a-z0-9-]+\.atlassian\.net)/wiki/spaces/([^/?#\s]+)(?:/(pages|folder)/(\d+))?", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS confluence_pages(
  site TEXT NOT NULL, id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '', space TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',            -- the page as plain text, "## " before each heading
  fetched_at REAL NOT NULL,
  PRIMARY KEY (site, id)
);
CREATE TABLE IF NOT EXISTS confluence_sources(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL UNIQUE, site TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- folder | page | space
  ref TEXT NOT NULL,                        -- folder / page id, or space key
  title TEXT NOT NULL DEFAULT '',
  pages INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  added_at REAL NOT NULL, synced_at REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS confluence_fts USING fts5(
  title, text, content='confluence_pages', content_rowid='rowid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS confluence_ai AFTER INSERT ON confluence_pages BEGIN
  INSERT INTO confluence_fts(rowid, title, text) VALUES (new.rowid, new.title, new.text);
END;
CREATE TRIGGER IF NOT EXISTS confluence_ad AFTER DELETE ON confluence_pages BEGIN
  INSERT INTO confluence_fts(confluence_fts, rowid, title, text) VALUES ('delete', old.rowid, old.title, old.text);
END;
CREATE TRIGGER IF NOT EXISTS confluence_au AFTER UPDATE ON confluence_pages BEGIN
  INSERT INTO confluence_fts(confluence_fts, rowid, title, text) VALUES ('delete', old.rowid, old.title, old.text);
  INSERT INTO confluence_fts(rowid, title, text) VALUES (new.rowid, new.title, new.text);
END;
"""


def configured() -> bool:
    return bool(EMAIL and TOKEN and (SITES or _extra_sites))


def allowed(site: str) -> bool:
    return site.lower() in SITES or site.lower() in _extra_sites


# ---------------------------------------------------------------- page body -> text
class _Text(HTMLParser):
    """Confluence storage format (XHTML + ac:/ri: macros) -> readable text: "## " headings,
    "- " list items and one line per table row ("| a | b"); paragraphs inside them stay inline."""
    BLOCK = {"p", "div", "br", "ul", "ol", "blockquote", "pre", "table"}
    SKIP = {"ac:parameter", "ri:attachment", "ri:user", "style", "script"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.cell = 0  # inside a table cell: line breaks become spaces

    def _nl(self) -> None:
        if self.cell:
            self.out.append(" ")
        elif not "".join(self.out[-3:]).endswith(("\n", "- ", "## ")):
            self.out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n## ")
        elif tag == "li":
            self.out.append(" ; " if self.cell else "\n- ")
        elif tag in ("td", "th"):
            self.cell += 1
            self.out.append(" | ")
        elif tag == "tr":
            self.out.append("\n")
        elif tag in self.BLOCK:
            self._nl()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in ("td", "th"):
            self.cell = max(0, self.cell - 1)
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n")
        elif tag in self.BLOCK or tag == "tr":
            self._nl()

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def to_text(storage_html: str) -> str:
    p = _Text()
    p.feed(storage_html or "")
    text = re.sub(r"[ \t ]+", " ", "".join(p.out))
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"^ *\|[|; ]*$\n?", "", text, flags=re.M)  # empty table rows
    text = re.sub(r"^- *$\n?", "", text, flags=re.M)  # empty list items
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ---------------------------------------------------------------- fetch + cache
def _get(site: str, path: str) -> dict:
    if not allowed(site):
        raise PermissionError(f"{site} is not in CONFLUENCE_SITES")
    auth = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
    req = urllib.request.Request(f"https://{site}/wiki/api/v2{path}",
                                 headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get_page(db, site: str, page_id: str, refresh: bool = False):
    """Cached row for one page, fetched when missing or older than CACHE_TTL. -> (row, error)."""
    site = site.lower()
    with closing(db()) as con:
        row = con.execute("SELECT rowid, * FROM confluence_pages WHERE site=? AND id=?", (site, page_id)).fetchone()
    if row and not refresh and time.time() - row["fetched_at"] < CACHE_TTL:
        return row, ""
    if not configured() or not allowed(site):
        return row, f"Confluence site {site} is not allowed (CONFLUENCE_SITES)."
    try:
        d = _get(site, f"/pages/{page_id}?body-format=storage")
    except urllib.error.HTTPError as e:
        return row, f"Confluence returned HTTP {e.code} for page {page_id}"
    except Exception as e:  # network down: serve the stale copy if there is one
        return row, f"Could not reach Confluence: {e}"
    text = to_text(((d.get("body") or {}).get("storage") or {}).get("value", ""))
    url = f"https://{site}/wiki{(d.get('_links') or {}).get('webui', f'/pages/{page_id}')}"
    with closing(db()) as con, con:
        con.execute("INSERT INTO confluence_pages(site,id,title,space,url,text,fetched_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(site,id) DO UPDATE SET title=excluded.title, space=excluded.space, url=excluded.url, "
                    "text=excluded.text, fetched_at=excluded.fetched_at",
                    (site, page_id, d.get("title", ""), str(d.get("spaceId", "")), url, text, time.time()))
        return con.execute("SELECT rowid, * FROM confluence_pages WHERE site=? AND id=?", (site, page_id)).fetchone(), ""


def folder_pages(site: str, folder_id: str) -> list[str]:
    try:
        d = _get(site.lower(), f"/folders/{folder_id}/direct-children?limit={MAX_FOLDER_PAGES}")
    except Exception:
        return []
    return [x["id"] for x in d.get("results", []) if x.get("type") == "page"][:MAX_FOLDER_PAGES]


def linked_pages(db, text: str, limit: int = 6) -> list:
    """Pages linked from a story's text (folders expanded to their pages), allowed sites only."""
    rows, seen = [], set()
    for site, _space, kind, pid in LINK_RE.findall(text or ""):
        if not allowed(site):
            continue
        ids = folder_pages(site, pid) if kind == "folder" else [pid]
        for i in ids:
            if (site, i) in seen or len(rows) >= limit:
                continue
            seen.add((site, i))
            row, _ = get_page(db, site, i)
            if row:
                rows.append(row)
    return rows


def sync_linked(db) -> int:
    """Fetch every allowed page linked from the cached Jira stories that is missing or stale,
    so the chat can also find a PRD by its words. Returns how many pages were (re)fetched."""
    with closing(db()) as con:
        links = {m for (t,) in con.execute("SELECT raw || ' ' || text FROM jira_stories") for m in LINK_RE.findall(t)}
        fresh = {(r["site"], r["id"]) for r in con.execute(
            "SELECT site, id FROM confluence_pages WHERE fetched_at > ?", (time.time() - CACHE_TTL,))}
    n = 0
    for site, _space, kind, pid in sorted(links):
        if not allowed(site):
            continue
        for i in (folder_pages(site, pid) if kind == "folder" else [pid]):
            if (site.lower(), i) not in fresh and get_page(db, site, i)[0] is not None:
                fresh.add((site.lower(), i))
                n += 1
    return n


def start_scheduler(db) -> None:
    """Background refresh of the linked pages: shortly after start, then every CACHE_TTL."""
    if not configured():
        print("confluence: off (no Atlassian login / CONFLUENCE_SITES)", flush=True)
        return
    import threading

    def loop():
        time.sleep(int(os.environ.get("CONFLUENCE_SYNC_START_DELAY", "120")))
        while True:
            try:
                n = sync_linked(db)
                if n:
                    print(f"confluence: {n} linked pages fetched", flush=True)
            except Exception as e:  # network down etc.: try again next round
                print(f"confluence sync failed (will retry): {e}", flush=True)
            with closing(db()) as con:
                ids = [r["id"] for r in con.execute("SELECT id FROM confluence_sources ORDER BY id")]
            for sid in ids:
                sync_source(db, sid, "auto")
            time.sleep(CACHE_TTL)

    threading.Thread(target=loop, name="confluence-sync", daemon=True).start()
    print(f"confluence: linked pages from {', '.join(sorted(SITES | _extra_sites))}, "
          f"refreshed every {CACHE_TTL // 3600}h", flush=True)


# ---------------------------------------------------------------- dashboard sources
def parse_source(url: str) -> tuple[str, str, str] | None:
    """Folder / page / space link -> (site, kind, ref)."""
    m = SOURCE_RE.match((url or "").strip())
    if not m:
        return None
    site, space, kind, pid = m.groups()
    if kind == "folder":
        return site.lower(), "folder", pid
    if kind == "pages":
        return site.lower(), "page", pid
    return site.lower(), "space", urllib.parse.unquote(space)


def _paged(site: str, path: str, limit: int) -> list[dict]:
    """All results of a v2 list endpoint, following `_links.next`, up to `limit` items."""
    out: list[dict] = []
    while path and len(out) < limit:
        d = _get(site, path)
        out += d.get("results", [])
        nxt = (d.get("_links") or {}).get("next") or ""
        path = nxt.split("/wiki/api/v2", 1)[-1] if nxt else ""
    return out[:limit]


def source_pages(site: str, kind: str, ref: str) -> tuple[str, list[str]]:
    """(title of the source, ids of every page under it, nested folders and child pages included)."""
    if kind == "folder":
        title = _get(site, f"/folders/{ref}").get("title", "")
        items = _paged(site, f"/folders/{ref}/descendants?limit=250", MAX_SOURCE_PAGES * 3)
        return title, [x["id"] for x in items if x.get("type") == "page"][:MAX_SOURCE_PAGES]
    if kind == "page":
        title = _get(site, f"/pages/{ref}").get("title", "")
        items = _paged(site, f"/pages/{ref}/descendants?limit=250", MAX_SOURCE_PAGES * 3)
        return title, ([ref] + [x["id"] for x in items if x.get("type") == "page"])[:MAX_SOURCE_PAGES]
    spaces = _get(site, f"/spaces?keys={urllib.parse.quote(ref)}").get("results", [])
    if not spaces:
        raise LookupError(f"space {ref} not found")
    items = _paged(site, f"/spaces/{spaces[0]['id']}/pages?limit=250&status=current", MAX_SOURCE_PAGES)
    return spaces[0].get("name", ref), [x["id"] for x in items]


def sync_source(db, source_id: int, source: str = "dashboard") -> str:
    """Fetch every page under one source (stale or missing ones only), drop pages that left it."""
    import jobs
    if source_id in _syncing:
        return "already syncing"
    with closing(db()) as con:
        src = con.execute("SELECT * FROM confluence_sources WHERE id=?", (source_id,)).fetchone()
    if not src:
        return "unknown source"
    _syncing.add(source_id)
    try:
        with jobs.job("confluence", f"Confluence · {src['title'] or src['ref']}", source) as j:
            title, ids = source_pages(src["site"], src["kind"], src["ref"])
            with closing(db()) as con, con:  # show the name while the pages are fetched
                con.execute("UPDATE confluence_sources SET title=? WHERE id=?", (title, source_id))
            errors = 0
            for n, pid in enumerate(ids, 1):
                j.check()
                row, err = get_page(db, src["site"], pid)
                errors += bool(err and not row)
                if row:
                    with closing(db()) as con, con:
                        con.execute("UPDATE confluence_pages SET source_id=? WHERE site=? AND id=? AND source_id IS NULL",
                                    (source_id, src["site"], pid))
                j.progress = f"{n}/{len(ids)} pages"
            with closing(db()) as con, con:
                q = ",".join("?" * len(ids)) or "''"
                con.execute(f"DELETE FROM confluence_pages WHERE source_id=? AND site=? AND id NOT IN ({q})",
                            (source_id, src["site"], *ids))
                con.execute("UPDATE confluence_sources SET title=?, pages=?, error=?, synced_at=? WHERE id=?",
                            (title, len(ids), f"{errors} pages could not be read" if errors else "", time.time(), source_id))
            return f"{len(ids)} pages"
    except jobs.Stopped:
        return "stopped"
    except Exception as e:
        msg = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(e)
        with closing(db()) as con, con:
            con.execute("UPDATE confluence_sources SET error=? WHERE id=?", (msg[:300], source_id))
        print(f"confluence source {source_id} sync failed: {msg}", flush=True)
        return msg
    finally:
        _syncing.discard(source_id)


def list_sources(db) -> dict:
    with closing(db()) as con:
        rows = [dict(r) | {"syncing": r["id"] in _syncing}
                for r in con.execute("SELECT * FROM confluence_sources ORDER BY added_at")]
        total = con.execute("SELECT count(*) FROM confluence_pages").fetchone()[0]
    return {"sources": rows, "sites": sorted(SITES | _extra_sites), "login": bool(EMAIL and TOKEN), "cached_pages": total}


def add_source(db, url: str) -> tuple[bool, str]:
    """Add a folder / page / space link and start syncing it in the background."""
    import threading
    if not (EMAIL and TOKEN):
        return False, "No Atlassian login: set JIRA_EMAIL / JIRA_API_TOKEN (or CONFLUENCE_*) in .env."
    parsed = parse_source(url)
    if not parsed:
        return False, ("Paste a Confluence link like https://<site>.atlassian.net/wiki/spaces/<SPACE>/folder/<id>, "
                       ".../pages/<id> or .../spaces/<SPACE>.")
    site, kind, ref = parsed
    clean = url.strip().split("?")[0].split("#")[0]
    with closing(db()) as con, con:
        if con.execute("SELECT 1 FROM confluence_sources WHERE site=? AND kind=? AND ref=?", (site, kind, ref)).fetchone():
            return False, "This source is already added."
        cur = con.execute("INSERT INTO confluence_sources(url,site,kind,ref,added_at) VALUES (?,?,?,?,?)",
                          (clean, site, kind, ref, time.time()))
        sid = cur.lastrowid
    _extra_sites.add(site)
    threading.Thread(target=sync_source, args=(db, sid), name=f"confluence-source-{sid}", daemon=True).start()
    return True, f"Added. Syncing the {kind}'s pages in the background (see Running jobs)."


def remove_source(db, source_id: int) -> tuple[bool, str]:
    """Remove a source and its cached pages. A page that a Jira story also links to is fetched
    again at the next refresh (every CACHE_TTL)."""
    with closing(db()) as con, con:
        src = con.execute("SELECT * FROM confluence_sources WHERE id=?", (source_id,)).fetchone()
        if not src:
            return False, "Unknown source."
        n = con.execute("DELETE FROM confluence_pages WHERE source_id=?", (source_id,)).rowcount
        con.execute("DELETE FROM confluence_sources WHERE id=?", (source_id,))
        left = {r["site"] for r in con.execute("SELECT DISTINCT site FROM confluence_sources")}
    _extra_sites.intersection_update(left)
    return True, f"Removed {src['title'] or src['url']} and its {n} cached pages."


STOP = {"what", "which", "does", "do", "how", "the", "and", "for", "with", "this", "that", "are", "is", "its",
        "about", "depend", "depends", "touch", "code", "task", "ticket", "status", "work", "works"}


def search(db, query: str, limit: int = 3, title_query: str = "", hint: str = "") -> list:
    """Cached pages that best match the meaningful words of `query`.

    bm25 alone misses spec pages: a word found on more than half of the pages ("application",
    "status", "transfer" in a PRD space) gets almost no weight, so a page titled exactly
    "Application Status Types" lost to long pages with one rare word. So candidates are the top
    40 by bm25 plus the pages whose title matches, ranked by body relevance (bm25, scaled to 0..1)
    plus TITLE_WEIGHT per query word in the title (5-letter prefixes, a crude stemmer).
    title_query: the words whose title matches count fully (default: query); hint: words whose
    title matches count HINT_WEIGHT each. The chat passes the question as title_query and the
    matched stories' titles as hint: those help, but less than the question's own words."""
    words = [w for w in re.findall(r"[a-z0-9]{3,}", (query + " " + hint).lower()) if w not in STOP]
    q = jira.fts_query(" ".join(words))
    if not q:
        return []
    sql = ("SELECT p.rowid AS rid, p.*, bm25(confluence_fts) AS score FROM confluence_fts "
           "JOIN confluence_pages p ON p.rowid = confluence_fts.rowid "
           "WHERE confluence_fts MATCH ? AND length(p.text) >= 50 ")  # skip pages that are empty in Confluence
    with closing(db()) as con:
        rows = {r["rid"]: r for r in con.execute(sql + "ORDER BY score LIMIT 40", (q,))}
        rows.update({r["rid"]: r for r in con.execute(sql + "LIMIT 40", (f"title : ({q})",))})
    if not rows:
        return []
    def stems_of(text: str) -> set[str]:
        return {w[:5] for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in STOP}

    stems, hint_stems = stems_of(title_query or query), stems_of(hint)
    best = max(-r["score"] for r in rows.values()) or 1.0

    def rank(r) -> float:
        title = stems_of(r["title"])
        return (TITLE_WEIGHT * len(stems & title) + HINT_WEIGHT * len((hint_stems - stems) & title)
                + BODY_WEIGHT * (-r["score"]) / best)

    return sorted(rows.values(), key=rank, reverse=True)[:limit]


TITLE_WEIGHT = 0.6
HINT_WEIGHT = 0.3
BODY_WEIGHT = 1.0


def relevant(text: str, words: set[str], budget: int) -> str:
    """The page's sections that share the most words with the question / story, in page order,
    up to `budget` characters. The first section (usually the summary) is always kept."""
    sections = re.split(r"\n(?=## )", text)
    if len(text) <= budget or len(sections) < 2:
        return text[:budget]

    def score(s: str) -> int:
        return len(words & set(re.findall(r"[a-z0-9]{3,}", s.lower())))

    keep, used = {0}, len(sections[0])
    for i in sorted(range(1, len(sections)), key=lambda i: -score(sections[i])):
        if score(sections[i]) == 0 or used + len(sections[i]) > budget:
            continue
        keep.add(i)
        used += len(sections[i])
    return "\n".join(sections[i] for i in sorted(keep))[:budget]


# ---------------------------------------------------------------- wiring
def register(mcp, db) -> None:
    with closing(db()) as con, con:
        con.executescript(SCHEMA)
        cols = {r[1] for r in con.execute("PRAGMA table_info(confluence_pages)")}
        if "source_id" not in cols:  # NULL = linked from a Jira story; else the dashboard source it came from
            con.execute("ALTER TABLE confluence_pages ADD COLUMN source_id INTEGER")
        _extra_sites.update(r["site"] for r in con.execute("SELECT DISTINCT site FROM confluence_sources"))

    @mcp.tool()
    def confluence_page(url: str, query: str = "") -> str:
        """Read a Confluence page (PRD, user stories, cross review) given its link, e.g. from a
        Jira story. query: optional words to keep only the matching sections of a long page.
        Only sites in CONFLUENCE_SITES can be read."""
        m = LINK_RE.search(url or "")
        if not m:
            return "Give a Confluence page link like https://<site>/wiki/spaces/<space>/pages/<id>/..."
        site, _space, kind, pid = m.groups()
        if kind == "folder":
            ids = folder_pages(site, pid)
            if not ids:
                return f"Folder {pid}: no pages found (or {site} is not in CONFLUENCE_SITES)."
            rows = [r for r in (get_page(db, site, i)[0] for i in ids) if r]
            return "Folder pages:\n" + "\n".join(f"- {r['title']}: {r['url']}" for r in rows)
        row, err = get_page(db, site, pid)
        if not row:
            return err or "Page not found."
        words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
        body = relevant(row["text"], words, 12000) if words else row["text"][:12000]
        return f"# {row['title']}\n{row['url']}\n" + (f"_{err}_\n" if err else "") + "\n" + body
