"""Chat for product questions ("what does BBPT-1688 depend on?", "which code does the
transfer form use?"), answered from what ai-memory already holds:

    Jira    the story, its parent, subtasks, child stories and linked issues (cached stories)
    PRDs    the Confluence pages the story links to (PRD, user stories, cross review): the
            sections that match the question; or the cached pages that match it best
    Code    the files each ticket's commits changed, in every linked repo (web + API),
            plus the code chunks that best match the question
    Journal decisions recorded for the ticket

gather() builds that material; the dashboard streams the answer from the local model
(MLX helper /api/generate) or from Claude through the same helper (/api/claude, which runs
the Claude Code CLI with your own login).
"""
import json
import re
import time
import urllib.request
from contextlib import closing

import codesearch
import confluence
import jira
import tasks

KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]+-\d+)\b")

SYSTEM = (
    "You help a product owner understand tasks and the product. Use ONLY the material given "
    "(Jira stories and their links, PRD / user-story pages from Confluence, notes, recorded decisions, the files "
    "each ticket changed, code excerpts). "
    "Write for a non-developer: short paragraphs or bullets, plain words, no code unless asked.\n"
    "- Dependencies: say what the task belongs to (parent), what it is split into (subtasks / child "
    "stories), what it blocks or is blocked by (links), and the status of each.\n"
    "- Code: say which parts of the app are involved, frontend (screens, components) and backend "
    "(endpoints, services), naming the main files briefly.\n"
    "- Cite Jira keys (BBPT-123) for every claim about scope or status, and the PRD page title for "
    "requirements taken from it.\n"
    "- If the material does not answer something, say it is not recorded instead of guessing."
)

# How much material each model gets (characters): the local model is small and slower on long input.
BUDGET = {"local": 9000, "claude": 60000}
DOC_CHARS = {"local": 1800, "claude": 9000}  # per Confluence page
DOC_PAGES = {"local": 2, "claude": 5}
MIN_DOC_CHARS = 50  # skip pages that are empty in Confluence (only a diagram or a blank template)


def _wanted_key(k: str) -> bool:
    return not tasks.AUTO_PREFIXES or k.split("-")[0] in tasks.AUTO_PREFIXES


def keys_in(text: str) -> list[str]:
    out: list[str] = []
    for k in KEY_RE.findall(text or ""):
        k = tasks.norm_key(k)
        if _wanted_key(k) and k not in out:
            out.append(k)
    return out


def _cached(con, key: str):
    return con.execute("SELECT key, summary, status, text, raw FROM jira_stories WHERE key=?", (key,)).fetchone()


def _line(con, key: str, rel: str = "") -> str:
    r = _cached(con, key)
    head = f"{rel} {key}".strip()
    return f"- {head} [{r['status']}] {r['summary']}" if r else f"- {head} (not cached)"


def dependencies(con, key: str) -> list[str]:
    """Parent, subtasks, child stories and issue links of one story, one line each."""
    return [_line(con, k, rel) for k, rel in dependency_keys(con, key)]


def dependency_keys(con, key: str) -> list[tuple[str, str]]:
    """Parent, subtasks, child stories and issue links of one story: [(key, relation)].
    Shared by the chat and the graph view (graph.py)."""
    r = _cached(con, key)
    if not r:
        return []
    try:
        f = json.loads(r["raw"] or "{}").get("fields", {})
    except ValueError:
        f = {}
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(k: str, rel: str) -> None:
        if k and k not in seen:
            seen.add(k)
            rows.append((k, rel))

    if f.get("parent"):
        add(f["parent"]["key"], "parent")
    for s in f.get("subtasks") or []:
        add(s["key"], "subtask")
    for c in con.execute("SELECT key FROM jira_stories WHERE json_extract(raw, '$.fields.parent.key')=? "
                         "ORDER BY key", (key,)).fetchall():
        add(c["key"], "child")  # stories under an epic/story (subtasks are already listed)
    for link in f.get("issuelinks") or []:
        other = link.get("outwardIssue") or link.get("inwardIssue") or {}
        add(other.get("key", ""), link["type"]["outward"] if "outwardIssue" in link else link["type"]["inward"])
    return rows


def _noise(file: str) -> bool:
    """AI tool config, dotfiles (.env, .gitignore) and data files: never what a product question is about."""
    return (file.startswith(".claude/") or file.rsplit("/", 1)[-1].startswith(".")
            or file.endswith((".json", ".lock", ".snap")))


def ticket_files(con, key: str, per_repo: int = 8) -> list[dict]:
    """Files changed by commits that mention the ticket, most-changed first, up to per_repo
    per repo (so frontend and backend both show even when one side changed many more files)."""
    rows = con.execute(
        "SELECT f.project, f.file, count(*) AS commits, max(c.date) AS last "
        "FROM git_commits c JOIN git_commit_files f ON f.project=c.project AND f.hash=c.hash "
        "WHERE (',' || c.keys || ',') LIKE ? GROUP BY f.project, f.file "
        "ORDER BY commits DESC, last DESC", (f"%,{key},%",)).fetchall()
    out, count = [], {}
    for r in rows:
        if _noise(r["file"]) or count.get(r["project"], 0) >= per_repo:
            continue
        count[r["project"]] = count.get(r["project"], 0) + 1
        out.append(dict(r))
    return out


def decisions(con, key: str, limit: int = 5) -> list[str]:
    return [r["content"] for r in con.execute(
        "SELECT content FROM task_log WHERE task_key=? AND kind='decision' ORDER BY created_at DESC LIMIT ?",
        (key, limit)).fetchall()]


def matching_stories(con, question: str, limit: int = 3) -> list[str]:
    q = jira.fts_query(question)
    if not q:
        return []
    return [r["key"] for r in con.execute(
        "SELECT s.key FROM jira_fts JOIN jira_stories s ON s.rowid = jira_fts.rowid "
        "WHERE jira_fts MATCH ? ORDER BY bm25(jira_fts) LIMIT ?", (q, limit)).fetchall()]


def gather(db, question: str, history: list[dict] | None = None, model: str = "local") -> dict:
    """-> {"context": markdown for the model, "sources": what the window shows under the answer}."""
    t0 = time.time()
    budget = BUDGET.get(model, BUDGET["local"])
    story_chars = 1500 if model == "local" else 5000
    earlier = " ".join(h.get("q", "") for h in (history or [])[-3:])
    last_answer = (history or [{}])[-1].get("a", "") if history else ""
    # Follow-ups ("and which of those have backend subtasks?") reuse the tickets of the earlier
    # questions, or else the first tickets the last answer named.
    keys = keys_in(question) or keys_in(earlier) or keys_in(last_answer)[:3]
    matched = False
    with closing(db()) as con:
        if not keys:
            keys, matched = matching_stories(con, question), True
        keys = keys[:4]
    for k in keys:  # fetch stories that aren't cached yet (only for keys named in the question)
        if not matched:
            jira.get_story(db, k)

    parts: list[str] = []
    sources = {"stories": [], "files": [], "code": [], "docs": [], "notes": []}
    words = set(re.findall(r"[a-z0-9]{3,}", question.lower()))
    pages: list = []
    with closing(db()) as con:
        for k in keys:
            r = _cached(con, k)
            if not r:
                parts.append(f"## {k}\nNot found in the Jira cache.")
                continue
            sources["stories"].append({"key": k, "summary": r["summary"], "status": r["status"]})
            sec = [f"## Story {k} [{r['status']}] {r['summary']}" + (" (matched by words)" if matched else ""),
                   (r["text"] or "")[:story_chars]]
            deps = dependencies(con, k)
            if deps:
                sec.append("### Dependencies\n" + "\n".join(deps))
            ds = decisions(con, k)
            if ds:
                sec.append("### Decisions recorded\n" + "\n".join(f"- {d[:400]}" for d in ds))
            files = ticket_files(con, k)
            if files:
                sec.append("### Files changed by this ticket's commits\n" + "\n".join(
                    f"- {f['project']}/{f['file']} ({f['commits']} commits)" for f in files))
                for f in files:
                    item = {"project": f["project"], "file": f["file"]}
                    if item not in sources["files"]:
                        sources["files"].append(item)
            parts.append("\n\n".join(sec))
            for pg in confluence.linked_pages(db, (r["text"] or "") + " " + (r["raw"] or "")):
                if all(pg["url"] != x["url"] for x in pages) and len(pg["text"]) >= MIN_DOC_CHARS:
                    pages.append(pg)
                    words |= set(re.findall(r"[a-z0-9]{3,}", (r["summary"] or "").lower()))

    # The cached pages (Jira-linked or from dashboard sources) that match best, searched by the
    # question's words and the stories' titles (not by ticket keys). When the tickets were only
    # guessed from words, the search is the better guess, so its pages go first; when a ticket
    # was named, its own linked pages go first and the search fills the free slots.
    found = [pg for pg in confluence.search(db, KEY_RE.sub(" ", question), DOC_PAGES.get(model, 2) + len(pages),
                                            hint=" ".join(s["summary"] for s in sources["stories"]))
             if len(pg["text"]) >= MIN_DOC_CHARS]
    linked, pages = pages, []
    for pg in (found + linked if matched else linked + found):
        if all(pg["url"] != x["url"] for x in pages):
            pages.append(pg)
    docs = []
    for pg in pages[:DOC_PAGES.get(model, 2)]:
        docs.append(f"## Confluence: {pg['title']}\n{pg['url']}\n\n"
                    + confluence.relevant(pg["text"], words, DOC_CHARS.get(model, 1800)))
        sources["docs"].append({"title": pg["title"], "url": pg["url"]})
    if docs:
        parts.append("# Product documents (Confluence)\n\n" + "\n\n".join(docs))

    # Notes (notes.py): the ones that link to these tickets first, then the ones matching the words.
    import notes
    note_chars = 1200 if model == "local" else 4000
    picked: list[dict] = []
    note_query = " ".join(w for w in re.findall(r"[a-z0-9]{3,}", KEY_RE.sub(" ", question).lower())
                          if w not in confluence.STOP)
    found_notes = [dict(r) for r in (notes.get(db, note_id=h["id"]) for h in
                                     (notes.search(db, note_query, limit=3) if note_query else [])) if r]
    for n in notes.for_tickets(db, keys, 2) + found_notes:
        if n and all(n["id"] != p["id"] for p in picked) and len(picked) < (2 if model == "local" else 4):
            picked.append(n)
    if picked:
        parts.append("# Notes\n\n" + "\n\n".join(
            f"## Note: {n['title']}\n{confluence.relevant(n['body'], words, note_chars)}" for n in picked))
        sources["notes"] = [{"id": n["id"], "title": n["title"]} for n in picked]

    # Search code by what the tickets are about, not by their keys: keys mostly match agent
    # instructions and docs that mention tickets.
    n = 4 if model == "local" else 8
    query = " ".join([KEY_RE.sub(" ", question)] + [s["summary"] for s in sources["stories"]]).strip()
    try:
        hits, _ = codesearch.search(db, query or question, codesearch.group_of(""), "", n * 3)
    except Exception:
        hits = []
    hits = [h for h in hits if not _noise(h["file"])][:n]
    code = []
    for h in hits:
        code.append(f"### {h['project']}/{h['file']}:{h['start']}-{h['end']}\n```\n{h['text'][:900]}\n```")
        sources["code"].append({"project": h["project"], "file": h["file"], "start": h["start"], "end": h["end"]})
    if code:
        parts.append("## Code that matches the question\n" + "\n\n".join(code))

    context = "\n\n".join(parts)
    if len(context) > budget:
        context = context[:budget] + "\n…(material cut to fit)"
    return {"context": context or "No stories or code matched the question.",
            "sources": sources, "ms": int((time.time() - t0) * 1000)}


def prompt(question: str, context: str, history: list[dict] | None = None) -> str:
    past = "".join(f"Earlier question: {h.get('q', '')}\nEarlier answer: {h.get('a', '')[:800]}\n\n"
                   for h in (history or [])[-3:])
    return f"# Material\n\n{context}\n\n# Conversation so far\n\n{past or '(none)'}\n# Question\n\n{question}"


_health = {"at": 0.0, "data": {}}


def models(force: bool = False) -> dict:
    """Which answer models the Mac helper offers right now (cached 10 s)."""
    if force or time.time() - _health["at"] > 10:
        try:
            with urllib.request.urlopen(f"{codesearch.EMBED_URL}/health", timeout=3) as r:
                data = json.load(r)
        except Exception:
            data = {}
        _health.update(at=time.time(), data=data)
    d = _health["data"]
    return {"local": bool(d.get("ok")) and codesearch.MLX_MODE != "off", "claude": bool(d.get("claude"))}
