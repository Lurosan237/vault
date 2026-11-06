# vault

Your personal project + content machine. One database for every idea, a weekly drip of fresh inspiration scraped from the web, and a LinkedIn poster that writes in **your** voice.

## What it does

1. **Project vault** — every idea in one place. Track status (candidate → backlog → active → done), size (`weekend` / `month` / `long_haul`), tags, interest, progress, notes.
2. **Weekly scrape** — every run, pulls ~5-10 real projects from GitHub Trending, HackerNews, dev.to. Filtered to your interests. Drops them in as candidates.
3. **Voice samples + analyzer** — paste 3-5 of your posts. The analyzer extracts your style signals (motifs, swear frequency, self-deprecation, subversion patterns) and saves a `VoiceProfile`.
4. **LinkedIn drafts** — generates a post about an active project, in your voice. Default backend is **Gemini (free, online)** with Ollama, Groq, OpenRouter, Together, Mistral, Anthropic, OpenAI all wired up. Your past posts are sent as few-shot examples.
5. **Active learning** — every approved draft (especially with `--edit`) becomes a new voice sample. The system gets better the more you use it. Rejections are logged but never used.
6. **Review queue** — drafts sit in a queue. You 👍 or 👎 before anything goes live. Optional auto-posting is a config flag, not the default.
7. **LinkedIn poster (Phase 3)** — Playwright-based, cookie-authenticated, with anti-spam caps. Default = review queue; toggle `linkedin.mode: auto` to skip manual approval.
8. **Telegram bot** (phase 4) — forward any link → saved + auto-tagged. Also query your backlog from your phone.

## Why the size mix matters

The `vault mix` command shows your active projects grouped by size. The system nudges you to keep at least one of each — a weekend win, a month-long project, a long-haul bet. That stops the "I shipped nothing big in a year" feeling.

## Quickstart

```bash
# 1. Install (Python 3.10+)
git clone <this-repo> vault
cd vault
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 2. Initialize
vault init
# → creates config.yaml (from example) + data/vault.db

# 3. Install Ollama (one-time, free, local LLM)
# macOS:
brew install ollama
# Linux:
# curl -fsSL https://ollama.com/install.sh | sh
ollama serve &                       # runs on localhost:11434
ollama pull qwen2.5:7b               # or any model from ollama.com/library

# Or run it guided: vault setup ollama  (does the above for you on macOS)

# 4. Edit your interests
$EDITOR config.yaml
# Set interests.topics to the things you actually want to build with

# 5. Seed your voice (paste 3-5 posts you've written)
vault voice add "Hey guys, this is one of my first post..."
vault voice add "Another post you wrote..."
# or bulk import: vault voice add-file path/to/posts.txt
vault voice analyze                  # build voice profile from samples

# 6. Add some projects manually
vault add "Build a CLI todo app" --size weekend --tags cli,python
vault add "Write a Rust web server" --size month --tags rust,http
vault add "Design a distributed KV store" --size long_haul --tags rust,db

# 7. Run your first weekly scrape
vault scrape
vault list --status candidate

# 8. Promote the ones that spark joy
vault promote 7
vault mix

# 9. Generate a draft (uses Ollama by default)
vault doctor                        # check everything is wired up
vault draft new 1 --no-save         # preview without saving
vault draft new 1                   # save to review queue
vault drafts show 1
```

## Commands

### Project vault

```bash
vault add "Title" --size weekend --tags ai,cli --interest 8
vault list                              # all projects (latest 30)
vault list --status active
vault list --size long_haul
vault show 5
vault promote 5                         # → active (warns if mix is off)
vault pause 5
vault resume 5
vault done 5                            # → done (sets progress 100%)
vault archive 5
vault note 5 "Hit a wall on the parser, switching to lalrpop"
vault progress 5 50                     # 0-100
vault mix                               # see your active size mix
```

### Weekly scrape

```bash
vault scrape                            # run now
vault scrape --dry-run                  # preview without inserting
```

Sources are configurable in `config.yaml`. Defaults:
- `github_trending` — weekly trending repos
- `hackernews` — HN front-page stories with score ≥ 50 from the last 7 days
- `devto` — top articles in your tag list
- `feeds` — any RSS/Atom feeds: by default a combined Reddit feed (r/selfhosted, LocalLLaMA, SideProject, n8n, Python), Show HN, Lobsters, Simon Willison, TLDR AI/Dev, Console.dev, Fireship / Theo / ThePrimeTime on YouTube, and Product Hunt dev tools. Each feed has a `take` (max per run) and `max_age_hours`; add one with a line under `scraping.sources.feeds.feeds`.

New finds go to the **inbox**, not straight into your projects. Because the daily review runs `vault scrape` itself, all of this is collected with nothing else running.

### Inbox housekeeping

So the briefing is all you need to read, undecided finds **expire** (config `inbox:`): ones the reviewer scored 3 or lower after 3 days, anything after 21 days. Expiring isn't a decision — it never feeds back into reviews — and you can still decide an expired find. The app's badge only counts reviewed finds scored 4+, and the briefing opens on its top 5. `vault inbox expire` runs it by hand; it also runs with every scrape.

### Inbox, review, briefing

Everything found — scrapers, n8n, Telegram links, `vault inbox add` — lands in the inbox. A reviewer (a Claude scheduled task, or any LLM) reads each item and writes an analysis: what it is, why it matters to you, relevance 0-10, size, how you'd recreate it, and a new idea it inspires, plus a briefing that groups the batch into themes. Then you decide.

```bash
vault inbox list                        # newest, analysed ones by relevance
vault inbox show 12                     # one item with its analysis
vault inbox add https://... --title "..."
vault inbox decide 12 recreate          # → backlog project "Recreate: ..."
vault inbox decide 12 build_new --note "but for my vault"
vault inbox decide 12 skip --note "seen 10 of these"

vault review pending --out pending.json # JSON for the reviewer: items, interests, past decisions, format
vault review submit analyses.json       # store the reviewer's analyses + briefing
vault briefing                          # show the latest briefing
```

Your decisions (and notes) are included in the next `review pending`, so the reviewer learns what you actually pick.

### Desktop app (Windows)

```bash
vault-app                               # tray icon + app window (no console)
vault app                               # same, from a terminal
vault shortcut                          # add "vault" to the Start Menu (--remove to undo)
```

The app runs the local API in the tray and opens the UI in its own Edge app window. **When it opens**, it also starts n8n if it isn't running and runs a catch-up scrape if the last one is more than 12 hours old (`app:` in `config.yaml`); on Quit it stops n8n again if it started it. Closing the window keeps the API up for n8n; **Quit vault** in the tray menu stops it. The tray menu can also start a scrape or start/open n8n. Pages:

- **Briefing**: the latest review as a front page: headline, summary, themes, and a card per find with relevance, what it is, why it matters to you, and recreate / new-idea suggestions. Decide with the buttons or the keyboard (`J`/`K` move, `R` recreate, `N` build new, `S` skip, `E` note, `U` undo).
- **Inbox**: everything found, with filters and search; drop a link to add it to the next review.
- **Explore**: fresh headlines (Google News, last 2 days) on subjects outside your interests (`explore.subjects`): space, robotics, electronics, biotech and more. **+ Add to interests** adds a subject to `interests.topics` (your comments in the file are kept); **→ Inbox** sends one headline to the next review. Add or remove subjects from the page.
- **Projects**: backlog / active / paused / done, plus the weekend · month · long-haul mix. **Start** hands the project to Claude Code (see below).
- **Studio**: LinkedIn posts in your voice (see below).
- **Desk**: review status, scrape now, n8n status and the endpoint to post to, sources, interests.

### Start → Claude Code

Clicking **Start** on a project (or running `vault kickoff <id>`):

1. creates its folder under `projects.workspace_root` (default `D:\vault-projects\<name>`);
2. writes `PROJECT.md` there with what vault knows about it: the find it came from, why it matters to you, the reviewer's recreate and new-idea plans, and your notes;
3. opens a new Claude Code session in that folder (a `claude://code/new` link). The Claude app asks you to confirm the folder. The prompt is filled in but not sent, so you can adjust it first.

The session is told to plan first and ask before building. It keeps vault in sync from the project folder: `vault progress`, `vault note`, `vault drafts request` at milestones (so the Studio gets a post to write), and `vault done`. The session's first step links itself to the project (`vault session <id> <session>`). From then on the card shows **Continue in Claude**, which opens *that* chat again (the app's `claude://claude.ai/epitaxy/<session>` link), plus **New chat** if you really want a fresh one.

**Live activity:** every progress change, status change, note, kickoff and post request is logged with who did it (Claude or you). Each project card shows the latest one (pulsing while Claude has been active in the last 10 minutes); click the title for the full timeline. The Projects page refreshes itself every 8 seconds. Set `projects.kickoff_on_start: false` to make Start only change the status.

### Studio (LinkedIn)

1. **Voice**: paste 2-5 of your real posts and click *Analyse voice*. Every post you approve (with your edits) is added automatically, so the voice keeps improving.
2. **Write**: pick a project (or none, for a general post or a LinkedIn rant), the kind of post, and your angle (what happened, what broke).
   - **Ask Claude to write it** queues a request. The daily review writes it, following [review/WRITER.md](review/WRITER.md) with your voice samples. You don't need an API key. For a draft right away, *Run now* the daily review in the Claude app.
   - **Write now** appears when an API key is set for `linkedin.llm_backend` (for example `GEMINI_API_KEY`). It drafts instantly, with no template fallback.
3. **Review**: edit the text in place, then *Approve* or *Reject* (a reason is kept for analytics; the text never becomes a voice sample).
4. **Post**: *Copy & open LinkedIn*, paste it, post it yourself, then *Mark as posted* so the daily and weekly caps stay right. There's no bot on your account by default. The Playwright auto-poster (`vault linkedin login`, `vault post`) is still available from the CLI.

All drafts, from any writer, are cleaned up before they reach you: emoji, hashtags and corporate phrases are removed, and paragraph breaks are kept.

```bash
vault drafts request 3 --type learning_moment --notes "the parser broke on emoji"
vault drafts pending --out pending.json   # what the writer gets: rules, voice samples, requests
vault drafts submit written.json          # the writer's posts -> review queue
```

Logs go to `data/vault-app.log`.

### Local API (for n8n)

```bash
vault serve                             # http://127.0.0.1:8765
```

- `POST /api/inbox` — one item, a list, or `{"items": [...]}`. Each item: `url` (required), `title`, `description`, `source` (default `n8n`), `tags` (list or `"a, b"`), `meta` (object). Returns `added`, `duplicates`, `errors`.
- `GET /api/inbox?status=new|analyzed|decided`, `GET /api/inbox/{id}`, `POST /api/inbox/{id}/decision` (`{"decision": "recreate|build_new|skip", "note": "..."}`)
- `GET /api/briefings/latest`, `GET /api/health`

Localhost only by default. Set `VAULT_API_TOKEN` to require an `X-Vault-Token` header.

A ready-made n8n workflow, **vault — collector**, pulls Reddit, Show HN, Lobsters, newsletters, YouTube channels and Product Hunt into the inbox twice a day. Setup, start/stop and how to add feeds: [n8n/README.md](n8n/README.md).

### Voice + active learning

```bash
vault voice add "Paste a real post here..."           # one at a time
vault voice add-file path/to/posts.txt               # bulk import, split on blank lines
vault voice list
vault voice samples                                  # show all samples with source breakdown
vault voice samples --source approved                # just the learned-from-approvals ones
vault voice analyze                                  # extract style signals → voice_profile.json
vault voice profile                                  # show the saved profile
vault voice remove 5                                 # remove a sample that's hurting the voice
vault voice rejections                               # show recent rejections (analytics only)
```

**Active learning** is on by default. When you approve a draft (especially with `--edit`), the final text becomes a new voice sample. The next draft generation uses the updated sample pool — the system gets better the more you use it. To opt out: set `linkedin.learn_from_approvals: false` in config.

`vault voice analyze` produces a `VoiceProfile` with signals like:
- recurring motifs (`hey guys`, `see you next time`, `still hate linkedin`)
- punctuation habits (em-dashes, ellipses, lowercase `i`)
- swear frequency, self-deprecation count, subversion count
- most common openers + signoffs

The profile is saved to `data/voice_profile.json`. The actual samples are kept in the DB and sent to the LLM as few-shot examples.

### LinkedIn drafts

```bash
vault doctor                                        # check db + voice + backend
vault setup ollama                                  # guided install (local ollama only)

vault draft new 5                                    # generate draft for project #5
vault draft new 5 --type quick_win                   # pick a type
vault draft new 5 --type anti_linkedin_rant          # genre satire
vault draft new 5 --type learning_moment
vault draft new 5 --no-save                          # preview only
vault draft new 5 --backend gemini                   # override backend
vault draft new 5 --no-fallback                      # fail if backend is down
vault draft regenerate 7 --seed 99                   # re-roll (template backend)

vault drafts list
vault drafts list --status approved
vault drafts show 7                                  # show full draft
vault drafts approve 7                               # → approved (no edit, no learning)
vault drafts approve 7 --edit "my final version"     # approved + saves your edit as a voice sample
vault drafts reject 7                                # → rejected
vault drafts reject 7 --reason "too corporate"       # rejected + logs why
```

The post generator scores every draft 0-1 against your `VoiceProfile`. Drafts ≥ 0.7 are on-voice; below that you'll see the cringe in the output.

### LinkedIn posting (Phase 3)

Cookie-based auth (no password needed), Playwright under the hood, anti-spam caps built in.

```bash
# One-time: export your LinkedIn session
vault linkedin login --cookies-file ~/Downloads/linkedin.com_cookies.json
# (use the "Cookie Editor" browser extension → Export as JSON)
# cookies are encrypted with Fernet and stored in data/linkedin_cookies.enc

vault linkedin status                                # check session is valid
vault linkedin logout                                # clear cookies

# Post approved drafts
vault post caps                                      # see how many posts you've done today/this week
vault post queue                                     # list approved drafts ready to go
vault post next                                      # post the next one in queue
vault post 5                                         # post a specific draft
vault post 5 --dry-run                               # simulate without actually posting
```

**Anti-spam caps** (all configurable in config.yaml):
- 2 posts per day (default)
- 5 posts per week
- 4-hour cooldown between posts
- Only post between 09:00 and 21:00 local time
- Random 3-7 second delay before clicking Post

Override caps with `--force` (not recommended).

### Telegram bot

```bash
pip install 'vault[telegram]'           # one-time
# 1. message @BotFather on Telegram, /newbot, copy the token
export TELEGRAM_BOT_TOKEN=123456:ABC...
# 2. add your chat id to config.yaml → telegram.allowed_chat_ids
#    (leave empty to allow any chat — fine for solo use, less safe otherwise)
# 3. start the bot
vault telegram start
```

Then in Telegram:

- `/start`, `/help`     — command list
- `/status`              — show project / draft / sample counts
- `/list active`         — list active projects (any status works)
- `/mix`                 — show your active size mix
- `/next`                — show the next project to work on
- `/add my project`      — add a project manually
- `/draft 5`             — generate a LinkedIn draft for project #5
- `/drafts`              — list pending drafts
- `/approve 7`           — approve a draft (feeds back into voice learning)
- `/reject 7 too corporate` — reject with a reason
- `/scrape`              — run the weekly scrape now

**Or just send any URL** — the bot fetches Open Graph metadata, auto-tags it (tech keywords + source: github / video / hn / tweet / etc.), and saves it as a candidate project. Perfect for forwarding articles from any app.

Test the bot logic without Telegram: `vault telegram test --chat-id 12345 "/help"`.

### LLM backends

Default is **Gemini** (best free tier of any online option). The post generator builds a prompt that includes your actual past posts as few-shot examples — this is what makes a 7-8B model actually mimic the voice.

| Backend | Setup | Quality | Cost | Storage |
|---------|-------|---------|------|---------|
| `gemini` (default) | `export GEMINI_API_KEY=...` (free at aistudio.google.com) | great | free (1500/day) | none (online) |
| `groq` | `export GROQ_API_KEY=...` | great | free (rate-limited) | none (online) |
| `openrouter` | `export OPENROUTER_API_KEY=...` | varies | free models available | none (online) |
| `ollama-cloud` | `export OLLAMA_API_KEY=...` (cloud.ollama.com) | great | credits + pay | none (online) |
| `together` | `export TOGETHER_API_KEY=...` ($5 free credits) | great | cheap | none (online) |
| `mistral` | `export MISTRAL_API_KEY=...` | good | free tier | none (online) |
| `ollama` (local) | `vault setup ollama` | great | free | ~5 GB per model |
| `anthropic` | `export ANTHROPIC_API_KEY=...` | excellent | paid | none (online) |
| `openai` | `export OPENAI_API_KEY=...` | great | paid | none (online) |
| `template` (fallback) | nothing | so-so (collage-y) | free | none |

**No storage? Use Gemini or Groq.** They're both free, both online, both work with the same code as Ollama. Sign-up takes 2 minutes.

```bash
# Gemini (recommended for new users — best free tier)
export GEMINI_API_KEY=...     # get one at aistudio.google.com/apikey
vault config set llm_backend gemini

# Groq (fast, generous free tier)
export GROQ_API_KEY=...       # get one at console.groq.com/keys
vault config set llm_backend groq
```

The post generator automatically sends your actual voice samples to whichever backend is configured. Switching backends is a single config change.

**What happens if the backend is down:** `vault draft new` tries the configured backend, fails, and falls back to the template backend with a yellow warning. Use `--no-fallback` to fail loudly instead.

### Config

```bash
vault config show                       # current effective config
vault config path                       # path to config.yaml
```

## How scraping + interest filtering works

Each `Candidate` from a source gets a score = count of your interest topics that appear in its title/description/tags. Blocklist keywords subtract 10 (blocked items are dropped). Candidates with score < your `min_interest_match` (default 0) are dropped. URLs already in the inbox or your projects are skipped (tracking params, fragments and trailing slashes are ignored). Up to `max_candidates_per_week` (default 25) go to the inbox, best score first but taken in turns across sources so one source can't crowd out the rest. The keyword score is only a pre-sort — the review step does the real judging.

## File layout

```
vault/
├── config.example.yaml        # copy → config.yaml
├── data/                      # SQLite DB + encrypted cookies (gitignored)
├── docs/
│   └── voice_profile.md       # the voice we're cloning
├── src/vault/
│   ├── __main__.py            # entry point
│   ├── cli.py                 # all commands
│   ├── config.py              # config loader
│   ├── db.py                  # schema + connection
│   ├── models.py              # Project, Draft, etc.
│   ├── backend_catalog.py     # 10 LLM backends with descriptions (no deps)
│   ├── setup_wizard.py        # interactive setup flow
│   ├── voice_analyzer.py      # extracts style signals from samples
│   ├── voice_learner.py       # active learning from approved drafts
│   ├── templates.py           # rule-based post templates (fallback)
│   ├── llm_backend.py         # 11 backends: gemini, groq, openrouter, ollama, ...
│   ├── post_generator.py      # orchestrator + sanitization + scoring
│   ├── linkedin_auth.py       # cookie import, Fernet encryption
│   ├── linkedin_poster.py     # Playwright posting + cap logic
│   ├── telegram_bot.py        # Telegram bot: commands + URL save
│   └── scraper/
│       ├── base.py            # Source abstract + interest filter
│       ├── orchestrator.py    # runs all sources, dedupes, inserts
│       └── sources/
│           ├── github_trending.py
│           ├── hackernews.py
│           └── devto.py
├── dev_smoke.py               # 46 tests covering the whole flow
├── pyproject.toml
└── requirements.txt
```

## Roadmap

| Phase | Status | What |
|-------|--------|------|
| 1 — Foundation | ✅ done | Vault, scraper, CLI |
| 2 — LinkedIn voice + drafts | ✅ done | Voice analyzer, post generator (10 backends: Gemini, Groq, OpenRouter, Ollama Cloud, Together, Mistral, Anthropic, OpenAI, Ollama, Template, Mock) |
| 2.5 — Active learning | ✅ done | Approved drafts become new voice samples. System improves with use. |
| 3 — LinkedIn poster | ✅ done | Playwright + cookie auth + anti-spam caps. Review queue by default. |
| 4 — Setup wizard + Telegram bot | ✅ done | `vault setup` walks you through everything. Telegram bot saves links + queries vault. |
| 5 — Cron / scheduling | ⏳ | Weekly scrape + draft generation on a schedule |
| 6 — Notion mirror (optional) | ⏳ | Read-only mirror of the vault in Notion |

## Running on a schedule

Once you're happy with `vault scrape`, schedule it weekly:

**macOS** (launchd) — `~/Library/LaunchAgents/com.you.vault.scrape.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.you.vault.scrape</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/vault/.venv/bin/vault</string>
    <string>scrape</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>9</integer></dict>
</dict>
</plist>
```

**Linux** — crontab:

```cron
0 9 * * 1 cd /path/to/vault && .venv/bin/vault scrape >> data/scrape.log 2>&1
```

## LinkedIn — honest disclaimer

LinkedIn's TOS doesn't love third-party automation. The realistic path for a personal account is browser automation (Playwright) on your own machine, with reasonable delays and posting caps. The default in this tool is **review queue** — nothing posts without your 👍. Toggle to auto-post only after the voice clone is solid and you're OK with the small risk.

## Contributing (future you)

```bash
pip install -e ".[dev]"
ruff check .
python dev_smoke.py
```

## License

MIT.
