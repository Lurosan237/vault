# n8n for vault

n8n runs locally and can post finds to the vault inbox from anything you wire up.

> **The default feeds now live in vault itself** (`scraping.sources.feeds` in
> `config.yaml`), so the daily review collects them with nothing else running. The
> collector workflow below covers the same feeds, so it's optional: vault drops the
> duplicates. Keep n8n for sources that aren't plain feeds (APIs, email, webhooks).

## Install (done once)

n8n is installed with npm in `D:\n8n-local` and runs on its own portable Node 24 in
`D:\n8n-local\node` (n8n 2.x needs Node 24; the system Node is left alone). Its data,
including the owner account and workflows, lives in `D:\n8n-local\data`. There's no
Docker involved; [docker-compose.yml](docker-compose.yml) is only an alternative.

## Start and stop

- From the vault tray icon: **Start / open n8n**.
- Or double-click [start-n8n-hidden.vbs](start-n8n-hidden.vbs) (no window) or
  [start-n8n.cmd](start-n8n.cmd) (console). To stop it, run [stop-n8n.cmd](stop-n8n.cmd).
- The editor is at http://localhost:5678, local only. The log is `D:\n8n-local\n8n.log`.
- The first start after a reboot takes a few minutes on this machine (antivirus scans
  the npm packages). Adding a Defender exclusion for `D:\n8n-local` speeds it up.

## The collector workflow

[vault-collector.workflow.json](vault-collector.workflow.json) is imported as
**"vault — collector"** and published.

```
Twice a day (07:30, 19:30) ─┐
Run by hand ────────────────┴─▶ Feeds ─▶ Read feeds ─▶ Pick & map ─▶ Send to vault inbox
```

- **Feeds**: the list of RSS/Atom feeds, edited in one place:
  - Reddit, as one combined feed (r/selfhosted, LocalLLaMA, SideProject, n8n, Python).
    It's combined because Reddit rate-limits back-to-back requests.
  - Show HN (100+ points), Lobsters, Simon Willison.
  - Newsletters: TLDR AI, TLDR Dev, Console.dev.
  - YouTube: Fireship, Theo, ThePrimeTime.
  - Product Hunt developer tools.
- **Read feeds**: a broken feed is skipped, and the run carries on.
- **Pick & map**: keeps items newer than the feed's `maxAge` (default 30 hours), the top
  `take` items per feed, and drops sponsor posts. The source shows up in vault as
  `n8n:<feed name>`, and Reddit posts are tagged with their subreddit.
- **Send to vault inbox**: `POST http://127.0.0.1:8765/api/inbox` with up to 3 tries.
  vault drops duplicates and blocklisted items.

vault has to be running (tray icon) when the workflow fires. That's why it runs twice a
day: if vault was closed at 07:30, the 19:30 run catches up, because the freshness window
covers the gap.

### Adding a source

Open the workflow, edit the `feeds` array in **Feeds**, and add a line like:

```js
{ name: 'my-feed', take: 3, maxAge: 48, tags: ['blog'], url: 'https://example.com/feed.xml' },
```

YouTube channels use `https://www.youtube.com/feeds/videos.xml?channel_id=<channel id>`.
Subreddits go into the combined Reddit URL (`r/a+b+c`). Anything that isn't a feed
(an API, email, a webhook) can be a separate branch that ends in the same
**Send to vault inbox** node, as long as it produces `{ items: [{ url, title, description, source, tags }] }`.

### Re-importing from this file

The file has a fixed workflow id, so re-importing it replaces the workflow instead of
duplicating it:

```bash
set N8N_USER_FOLDER=D:\n8n-local\data
set N8N_RUNNERS_BROKER_PORT=5690
D:\n8n-local\node\node.exe D:\n8n-local\node_modules\n8n\bin\n8n import:workflow --input=n8n\vault-collector.workflow.json
D:\n8n-local\node\node.exe D:\n8n-local\node_modules\n8n\bin\n8n publish:workflow --id=tCDfdLQoMepFDUBW
```

`N8N_RUNNERS_BROKER_PORT` only matters while n8n is also running; it stops the command-line
copy from fighting over port 5679. Restart n8n after publishing from the command line.
