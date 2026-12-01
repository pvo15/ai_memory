#!/usr/bin/env bash
# ai-memory — one-command setup for a developer Mac.
#
#   ./setup.sh                    full install / repair / update (the 9 steps below)
#   ./setup.sh --check            check that everything is connected; changes nothing
#   ./setup.sh --hooks            only (re)add the Claude Code hooks (start, end, pre-compact)
#   ./setup.sh --agents <repo>    give the repo's Claude Code subagents (.claude/agents/*.md)
#                                 the ai-memory journal tools and the hand-over instructions
#
# 1. checks prerequisites           6. connects Codex, Qwen Code, Junie
# 2. creates .env (token, Jira, repos)  7. connects GLM / ZCode (if installed)
# 3. installs the MLX GPU server    8. adds usage instructions for the AIs
# 4. builds + starts the container  9. prints what's left to do
# 5. connects Claude Code (+ session hook)
#
# Safe to re-run. Every config file it touches is backed up first (*.bak-aimemory).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
URL="http://localhost:8765/mcp"
INTERACTIVE=0; [ -t 0 ] && INTERACTIVE=1

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
warn() { printf '\033[33m! %s\033[0m\n' "$*"; }
backup() { [ -f "$1" ] && cp "$1" "$1.bak-aimemory" || true; }
env_get() { grep -E "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }
env_set() {  # env_set KEY VALUE  (replace or append, keep file private)
  touch .env; chmod 600 .env
  if grep -qE "^$1=" .env; then
    python3 - "$1" "$2" <<'PY'
import re, sys
k, v = sys.argv[1], sys.argv[2]
t = open(".env").read()
open(".env", "w").write(re.sub(rf"^{re.escape(k)}=.*$", lambda m: f"{k}={v}", t, flags=re.M))
PY
  else
    printf '%s=%s\n' "$1" "$2" >> .env
  fi
}
ask() {  # ask "Question" default  -> echo answer
  local a=""
  if [ "$INTERACTIVE" = 1 ]; then read -r -p "$1 [$2]: " a </dev/tty || true; fi
  echo "${a:-$2}"
}

# Claude Code hooks in ~/.claude/settings.json. SessionStart: briefing + memories; SessionEnd: journal
# note; PreCompact: checkpoint before the context is compacted. All copy Claude's memory files.
# Other tools' hooks in the file are kept; older copies of ours (any path) are replaced.
add_claude_hooks() {
  local settings="$HOME/.claude/settings.json"
  mkdir -p "$HOME/.claude"; [ -f "$settings" ] || echo '{}' > "$settings"
  backup "$settings"
  python3 - "$settings" "$DIR/hooks/session-start.sh" <<'PY'
import json, sys
path, cmd = sys.argv[1], sys.argv[2]
s = json.load(open(path))
for event, command in (("SessionStart", cmd), ("SessionEnd", cmd + " --end"), ("PreCompact", cmd + " --compact")):
    groups = s.setdefault("hooks", {}).setdefault(event, [])
    for g in groups:
        g["hooks"] = [h for h in g.get("hooks", []) if "hooks/session-start.sh" not in h.get("command", "")]
    groups[:] = [g for g in groups if g.get("hooks")]
    target = next((g for g in groups if g.get("matcher", "") == ""), None)
    if target is None:
        target = {"matcher": "", "hooks": []}; groups.append(target)
    target["hooks"].append({"type": "command", "command": command, "timeout": 10})
json.dump(s, open(path, "w"), indent=2); open(path, "a").write("\n")
PY
  echo "session hooks (start, end, pre-compact) added to $settings"
}

# Subagents only see MCP tools listed in their `tools:` line. This adds the journal tools and a short
# "start with task_resume, end with task_log" block, so agents hand work over through the journal.
# Files without a `tools:` line already get every tool; only the block is added there. Re-run safe.
add_agent_tools() {
  local repo="${1:-}"
  [ -n "$repo" ] && [ -d "$repo/.claude/agents" ] || { warn "usage: ./setup.sh --agents <repo folder with .claude/agents/>"; exit 1; }
  python3 - "$repo" <<'PY'
import glob, os, re, sys
repo = os.path.abspath(sys.argv[1]); project = os.path.basename(repo)
TOOLS = ["mcp__ai-memory__task_resume", "mcp__ai-memory__task_log", "mcp__ai-memory__recall",
         "mcp__ai-memory__project_rules", "mcp__ai-memory__jira_story"]
for path in sorted(glob.glob(os.path.join(repo, ".claude", "agents", "*.md"))):
    s = open(path).read(); name = os.path.basename(path)[:-3]
    if "<ai_memory>" in s:
        print(f"  {name}: already set up"); continue
    fm = re.match(r"^---\n(.*?)\n---\n", s, re.S)
    if not fm:
        print(f"  {name}: skipped (no front matter)"); continue
    m = re.search(r"^tools:\s*(.*)$", fm.group(1), re.M)
    if m:
        tools = [t.strip() for t in m.group(1).split(",") if t.strip()]
        tools += [t for t in TOOLS if t not in tools]
        a, b = fm.start(1) + m.start(), fm.start(1) + m.end()
        s = s[:a] + "tools: " + ", ".join(tools) + s[b:]
        fm = re.match(r"^---\n(.*?)\n---\n", s, re.S)
    block = f"""
<ai_memory>
The task journal in ai-memory (MCP) is how agents hand work to each other and how context survives compaction.
- **Start:** call `task_resume` with the current git branch (`git branch --show-current`). Earlier agents' plans, verdicts and findings are under "Decisions" and "Recent activity": build on them. If no task is found, carry on without it.
- **End:** call `task_log` once (key = the task key from the briefing, source = "{name}") with your result in 1–3 sentences: kind=decision for a plan or verdict others must follow, kind=progress for work done, kind=blocker for what stops you. Log results, not every step; never paste code, full reports or secrets.
- When needed: `project_rules(project="{project}", topic=…)` for conventions, `jira_story(key)` for the story, `recall(query, project="{project}")` for saved facts.
- If an ai-memory call fails, say so in one line and continue.
</ai_memory>
"""
    s = s[:fm.end()] + block + s[fm.end():]
    open(path, "w").write(s)
    print(f"  {name}: added")
PY
  echo "Review with: git -C \"$repo\" diff .claude/agents — then commit it so teammates get it."
  echo "Start a new Claude Code session: agents are loaded when a session starts."
}

# Read-only check of everything setup connects.
check_all() {
  local ok=0 bad=0
  pass() { printf '  \033[32m✓\033[0m %s\n' "$1"; ok=$((ok+1)); }
  fail() { printf '  \033[31m✗\033[0m %s\n      fix: %s\n' "$1" "$2"; bad=$((bad+1)); }
  say "Checking ai-memory"
  curl -s -m 3 http://localhost:8765/health | grep -q ok && pass "server is up (http://localhost:8765)" \
    || fail "server is not answering" "docker compose up -d   (or ./setup.sh)"
  if [ "$(env_get MLX)" = "off" ]; then pass "MLX is off (names/keywords search)"
  else curl -s -m 3 http://127.0.0.1:18765/health >/dev/null && pass "MLX GPU server is up" \
    || fail "MLX GPU server is not answering" "scripts/install-mlx.sh   (or MLX=off in .env)"; fi
  if command -v claude >/dev/null; then
    claude mcp get ai-memory >/dev/null 2>&1 && pass "Claude Code has the ai-memory MCP server" \
      || fail "Claude Code has no ai-memory MCP server" "./setup.sh"
    local n
    n=$(python3 -c 'import json,os,sys
p=os.path.expanduser("~/.claude/settings.json")
try: h=json.load(open(p)).get("hooks",{})
except Exception: h={}
print(sum(any("hooks/session-start.sh" in x.get("command","") for g in h.get(e,[]) for x in g.get("hooks",[])) for e in ("SessionStart","SessionEnd","PreCompact")))' 2>/dev/null || echo 0)
    [ "$n" = 3 ] && pass "Claude Code hooks: start, end, pre-compact" \
      || fail "Claude Code hooks: $n of 3 set (another tool may have rewritten ~/.claude/settings.json)" "./setup.sh --hooks"
    grep -q '>>> ai-memory >>>' "$HOME/.claude/CLAUDE.md" 2>/dev/null && pass "usage instructions in ~/.claude/CLAUDE.md" \
      || fail "no usage instructions in ~/.claude/CLAUDE.md" "./setup.sh"
  else
    fail "Claude Code CLI not found" "install Claude Code, then ./setup.sh"
  fi
  [ -n "$(env_get JIRA_API_TOKEN)" ] && pass "Jira configured" || echo "  · Jira off (optional)"
  [ -n "$(env_get SYNC_REPO_URL)" ] && pass "team sync configured" || echo "  · team sync off (optional, README → Team sync)"
  echo; echo "$ok ok, $bad to fix"
  [ "$bad" = 0 ]
}

case "${1:-}" in
  --check) check_all; exit $? ;;
  --hooks) say "Claude Code hooks"; add_claude_hooks; echo "Start a new Claude Code session to use them."; exit 0 ;;
  --agents) say "ai-memory tools for the subagents in ${2:-?}"; add_agent_tools "${2:-}"; exit 0 ;;
  -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  "") ;;
  *) warn "unknown option: $1 (see ./setup.sh --help)"; exit 1 ;;
esac

# ---------------------------------------------------------------- 1. prerequisites
say "1/9 Checking prerequisites"
missing=0
if [[ "$(uname -s)" != "Darwin" ]]; then warn "This setup is written for macOS."; fi
if [[ "$(uname -m)" != "arm64" ]]; then warn "Not Apple Silicon: MLX is skipped — code search by names/keywords, no Explain AI."; fi
for t in git python3 curl openssl; do
  command -v "$t" >/dev/null || { warn "missing: $t"; missing=1; }
done
DOCKER="$(command -v docker || true)"
if [ -z "$DOCKER" ] || ! docker info >/dev/null 2>&1; then
  warn "Docker is not installed or not running. Install one, start it, re-run ./setup.sh:"
  echo "    brew install --cask orbstack     # light and fast (recommended)"
  echo "    brew install --cask docker       # Docker Desktop"
  missing=1
fi
command -v claude >/dev/null || warn "Claude Code CLI not found — it will be skipped (install it and re-run)."
[ "$missing" = 0 ] || exit 1
echo "ok: docker, git, python3, curl, openssl"

# ---------------------------------------------------------------- 2. .env
say "2/9 Configuration (.env — private, never committed)"
[ -n "$(env_get MEMORY_TOKEN)" ] || env_set MEMORY_TOKEN "$(openssl rand -hex 24)"
TOKEN="$(env_get MEMORY_TOKEN)"

if [ -z "$(env_get PROJECTS_DIR)" ]; then
  env_set PROJECTS_DIR "$(ask 'Folder that contains your repos' "$HOME/Desktop/projects")"
fi
PROJECTS_DIR="$(env_get PROJECTS_DIR)"
if [ -z "$(env_get TZ)" ]; then  # logs and the backup schedule use the Mac's time zone
  MAC_TZ="$(readlink /etc/localtime 2>/dev/null | sed 's#.*/zoneinfo/##')"
  env_set TZ "${MAC_TZ:-UTC}"
  env_set BACKUP_TZ "${MAC_TZ:-UTC}"
fi
if [ -z "$(env_get CODE_PROJECTS)" ]; then
  env_set CODE_PROJECTS "$(ask 'Repo folder(s) to index for code search, comma-separated' 'my-app')"
fi
for p in $(env_get CODE_PROJECTS | tr ',' ' '); do
  [ -d "$PROJECTS_DIR/$p/.git" ] || warn "$PROJECTS_DIR/$p is not a git repo (clone it first, or fix CODE_PROJECTS in .env)"
done

if [ -z "$(env_get JIRA_API_TOKEN)" ]; then
  echo "Jira (optional): stories, daily sync, 'why' links. Create a token at"
  echo "  https://id.atlassian.com/manage-profile/security/api-tokens"
  if [ "$INTERACTIVE" = 1 ]; then
    JE="$(ask 'Your Jira e-mail (empty = skip Jira)' '')"
    if [ -n "$JE" ]; then
      read -r -s -p "Jira API token (input hidden): " JT </dev/tty; echo
      env_set JIRA_URL "$(ask 'Jira URL' 'https://your-company.atlassian.net')"
      env_set JIRA_EMAIL "$JE"
      env_set JIRA_SYNC_PROJECT "$(ask 'Jira project key to sync daily, e.g. PROJ (empty = no daily sync)' '')"
      [ -n "${JT:-}" ] && env_set JIRA_API_TOKEN "$JT"
    fi
  fi
fi
[ -n "$(env_get JIRA_API_TOKEN)" ] && echo "Jira: configured" || echo "Jira: off (add JIRA_URL / JIRA_EMAIL / JIRA_API_TOKEN to .env later)"

# ---------------------------------------------------------------- 3. MLX (GPU, outside Docker)
say "3/9 MLX server (Mac GPU: code-search meaning + local 'explain' model)"
mkdir -p "$HOME/Library/Logs"; touch "$HOME/Library/Logs/mlx-embed.log"   # Docker mounts this file
if [[ "$(uname -m)" != "arm64" ]] || [ "$(env_get MLX)" = "off" ]; then
  # No Apple GPU (or turned off): skip it. Everything works; code search uses names/keywords, no Explain AI.
  [ -n "$(env_get MLX)" ] || env_set MLX off
  echo "MLX: off — code search by names/keywords, Explain AI hidden (set MLX=auto in .env to use it)"
else
  "$DIR/scripts/install-mlx.sh" || warn "MLX not running — code search uses names/keywords until it runs. Re-run scripts/install-mlx.sh later, or set MLX=off in .env."
fi

# ---------------------------------------------------------------- 4. container
say "4/9 Building and starting ai-memory (Docker)"
mkdir -p data backups
docker compose up -d --build
for _ in $(seq 1 60); do curl -s http://localhost:8765/health | grep -q ok && break; sleep 1; done
curl -s http://localhost:8765/health | grep -q ok || { echo "Server did not start — see: docker compose logs"; exit 1; }
echo "Server is up: $URL · dashboard: http://localhost:8765/ui"

STDIO_ARGS='["exec","-i","ai-memory","python","/app/memory_server.py","--stdio"]'

# ---------------------------------------------------------------- 5. Claude Code (+ session hook)
say "5/9 Claude Code"
if command -v claude >/dev/null; then
  claude mcp remove ai-memory --scope user >/dev/null 2>&1 || true
  claude mcp add --transport http --scope user ai-memory "$URL" --header "Authorization: Bearer $TOKEN"
  add_claude_hooks
  echo "connected"
else
  echo "claude CLI not found — skipped"
fi

# ---------------------------------------------------------------- 6. Codex / Qwen Code / Junie
say "6/9 Codex, Qwen Code, Junie"
mkdir -p "$HOME/.codex"; CODEX="$HOME/.codex/config.toml"; touch "$CODEX"; backup "$CODEX"
python3 - "$CODEX" "$DOCKER" <<'PY'
import re, sys
path, docker = sys.argv[1], sys.argv[2]
text = open(path).read()
text = re.sub(r"\n?# >>> ai-memory >>>.*?# <<< ai-memory <<<\n?", "\n", text, flags=re.S)
block = f'''
# >>> ai-memory >>>
[mcp_servers.ai-memory]
command = "{docker}"
args = ["exec", "-i", "ai-memory", "python", "/app/memory_server.py", "--stdio"]
# <<< ai-memory <<<
'''
open(path, "w").write(text.rstrip() + "\n" + block)
PY
mkdir -p "$HOME/.qwen"; QWEN="$HOME/.qwen/settings.json"; backup "$QWEN"
python3 - "$QWEN" "$URL" "$TOKEN" <<'PY'
import json, sys
path, url, token = sys.argv[1:]
try: s = json.load(open(path))
except Exception: s = {}
s.setdefault("mcpServers", {})["ai-memory"] = {"httpUrl": url, "headers": {"Authorization": f"Bearer {token}"}, "timeout": 30000}
json.dump(s, open(path, "w"), indent=2)
PY
mkdir -p "$HOME/.junie/mcp"; JUNIE="$HOME/.junie/mcp/mcp.json"; backup "$JUNIE"
python3 - "$JUNIE" "$DOCKER" "$STDIO_ARGS" <<'PY'
import json, sys
path, docker, args = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
try: s = json.load(open(path))
except Exception: s = {}
s.setdefault("mcpServers", {})["ai-memory"] = {"command": docker, "args": args}
json.dump(s, open(path, "w"), indent=2)
PY
echo "updated $CODEX, $QWEN, $JUNIE"

# ---------------------------------------------------------------- 7. GLM / ZCode
say "7/9 GLM (ZCode)"
ZC="$HOME/.zcode/cli/config.json"
if [ -f "$ZC" ]; then
  backup "$ZC"
  python3 - "$ZC" "$TOKEN" <<'PY'
import json, sys
path, token = sys.argv[1], sys.argv[2]
s = json.load(open(path))
servers = s.setdefault("mcp", {}).setdefault("servers", {})
if "ai-memory" not in servers:  # keep an existing (working) entry untouched
    servers["ai-memory"] = {"command": "npx", "args": ["-y", "mcp-remote", "http://127.0.0.1:8765/mcp",
                                                       "--header", f"Authorization: Bearer {token}"]}
    json.dump(s, open(path, "w"), indent=2); print("added ai-memory to", path)
else:
    print("ai-memory already configured in", path)
PY
  echo "Auto-briefing for GLM is set per repo (only where .zcode/ is gitignored), then approve it in ZCode once:"
  echo "  mkdir -p <repo>/.zcode && sed \"s#\\\$HOME/Documents/ai-memory#$DIR#\" $DIR/hooks/zcode-config.example.json > <repo>/.zcode/config.json"
else
  echo "ZCode not installed — skipped"
fi

# ---------------------------------------------------------------- 8. instructions for the AIs
say "8/9 Usage instructions for the AIs"
for f in "$HOME/.claude/CLAUDE.md" "$HOME/.codex/AGENTS.md" "$HOME/.qwen/QWEN.md"; do
  mkdir -p "$(dirname "$f")"; touch "$f"; backup "$f"
  python3 - "$f" "$DIR/MEMORY_INSTRUCTIONS.md" <<'PY'
import re, sys
path, src = sys.argv[1], sys.argv[2]
text = open(path).read()
text = re.sub(r"\n?<!-- >>> ai-memory >>> -->.*?<!-- <<< ai-memory <<< -->\n?", "\n", text, flags=re.S)
block = "<!-- >>> ai-memory >>> -->\n" + open(src).read().strip() + "\n<!-- <<< ai-memory <<< -->\n"
open(path, "w").write((text.rstrip() + "\n\n" + block).lstrip())
PY
  echo "updated $f"
done

# ---------------------------------------------------------------- 9. done
say "9/9 Done"
cat <<EOF
  Dashboard:     http://localhost:8765/ui   (logs you in automatically)
  Health check:  curl -s http://localhost:8765/health
  Next:
   - Restart Claude Code / Codex / your JetBrains IDE / ZCode so they load the server.
   - Code index builds by itself within ~10 min (first time ~7 min on the GPU).
   - Jira stories sync within a few minutes if Jira is configured.
   - Junie: paste MEMORY_INSTRUCTIONS.md into each project's .junie/guidelines.md.
  Guide: GUIDE.md · Setup notes: SETUP.md
EOF
