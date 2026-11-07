"""vault scout: research queued from Telegram, fulfilled by the scheduled Claude task."""

import json

import pytest

from vault import config as cfgmod
from vault import db as dbmod
from vault import inbox, scout
from vault.telegram_bot import VaultBot

GOOD = {
    "summary": "Local-first sync is mostly CRDTs now. Automerge and Yjs lead the field.",
    "report_markdown": "## Findings\n\n- Yjs is the fastest and most used CRDT library.\n"
                       "- Automerge has the nicest JSON-like API_ish and good docs.\n" * 2,
    "sources": [
        {"url": "https://github.com/yjs/yjs", "title": "Yjs", "why": "most used CRDT lib"},
        {"url": "https://automerge.org", "title": "Automerge", "why": "JSON-like CRDT"},
        {"url": "https://github.com/yjs/yjs", "title": "dup", "why": "duplicate is dropped"},
        {"url": "javascript:alert(1)", "title": "bad", "why": "not http, dropped"},
    ],
}


@pytest.fixture
def cfg(tmp_path):
    c = cfgmod.Config()
    c.database = str(tmp_path / "vault.db")
    dbmod.init_db(c.database)
    return c


@pytest.fixture
def conn(cfg):
    c = dbmod.connect(cfg.database)
    yield c
    c.close()


def submit(conn, cfg, *results):
    return scout.submit_research(conn, cfg, {
        "format_version": scout.FORMAT_VERSION, "researcher": "claude-scheduled",
        "results": list(results)})


def test_parse_topic():
    assert scout.parse_topic("research local-first sync") == "local-first sync"
    assert scout.parse_topic("/research rust async") == "rust async"
    assert scout.parse_topic("/research@vault_bot rust") == "rust"
    assert scout.parse_topic("Research: CRDTs") == "CRDTs"
    assert scout.parse_topic("research") == ""
    assert scout.parse_topic("researchers say hi") is None
    assert scout.parse_topic("https://example.com") is None


def test_pending_payload_is_oldest_first(conn):
    a = scout.request_research(conn, "first", chat_id=1)
    b = scout.request_research(conn, "second")
    p = scout.research_payload(conn)
    assert [r["request_id"] for r in p["requests"]] == [a, b]
    assert p["requests"][0]["topic"] == "first"
    assert p["submit_format"]["format_version"] == p["format_version"] == scout.FORMAT_VERSION
    assert p["instructions"].endswith("SCOUT.md")


def test_request_validation(conn):
    with pytest.raises(ValueError):
        scout.request_research(conn, "   ")
    with pytest.raises(ValueError):
        scout.request_research(conn, "x" * 501)


def test_submit_writes_report_and_inbox(conn, cfg):
    rid = scout.request_research(conn, "local-first sync", chat_id=42)
    res = submit(conn, cfg, {"request_id": rid, **GOOD})
    assert res["errors"] == [] and res["saved"][0]["request_id"] == rid

    report = (scout.jobs_dir(cfg) / f"{rid:04d}-local-first-sync" / "report.md")
    text = report.read_text(encoding="utf-8")
    assert "# Research: local-first sync" in text and "Yjs is the fastest" in text
    assert "claude-scheduled" in text

    items = {i.url: i for i in inbox.list_items(conn)}
    assert report.resolve().as_uri() in items
    assert items[report.resolve().as_uri()].title == "Research: local-first sync"
    assert "https://github.com/yjs/yjs" in items and "https://automerge.org" in items
    assert not any(u.startswith("javascript") for u in items)
    assert all(i.source == "scout" for i in items.values())

    row = scout.list_requests(conn, "done")[0]
    assert len(json.loads(row["sources"])) == 2 and row["researcher"] == "claude-scheduled"


def test_submit_rejects_bad_entries(conn, cfg):
    rid = scout.request_research(conn, "x")
    assert submit(conn, cfg, {"request_id": rid, "summary": "short", "report_markdown": "tiny"})["errors"]
    assert scout.list_requests(conn, "pending")  # still pending, can be resubmitted
    assert submit(conn, cfg, {"request_id": 999, **GOOD})["errors"] == ["request 999: not pending"]
    assert submit(conn, cfg, {"oops": 1})["errors"]
    bad_version = scout.submit_research(conn, cfg, {"format_version": 99, "results": []})
    assert "format_version" in bad_version["errors"][0]
    # a done request can't be submitted twice
    submit(conn, cfg, {"request_id": rid, **GOOD})
    assert submit(conn, cfg, {"request_id": rid, **GOOD})["errors"] == [f"request {rid}: not pending"]


def test_submit_error_marks_failed(conn, cfg):
    rid = scout.request_research(conn, "asdfgh", chat_id=1)
    res = submit(conn, cfg, {"request_id": rid, "error": "not a real topic"})
    assert res["failed"] == [rid]
    [row] = scout.unnotified(conn)
    assert scout.format_result(row) == f"research #{rid} failed: asdfgh\nnot a real topic"


def test_cancel(conn):
    rid = scout.request_research(conn, "x")
    assert scout.cancel_request(conn, rid) and not scout.cancel_request(conn, rid)
    assert scout.research_payload(conn)["requests"] == []


def test_bot_queue_then_deliver(cfg):
    bot = VaultBot(cfg)
    reply = bot.handle_message(42, "research local-first sync https://example.com")
    assert reply.startswith("queued research #1") and "scout task" in reply
    assert "1 ahead" in bot.handle_message(42, "/research crdts")
    listing = bot.handle_message(42, "research")
    assert "2 research request(s) waiting" in listing and "#1 local-first sync" in listing

    assert bot.pending_results() == []  # nothing done yet
    conn = dbmod.connect(cfg.database)
    submit(conn, cfg, {"request_id": 1, **GOOD})
    conn.close()

    [(rid, chat_id, text)] = bot.pending_results()
    assert (rid, chat_id) == (1, 42)
    assert text.startswith("Research #1 done: local-first sync https://example.com")
    assert "Yjs\n  https://github.com/yjs/yjs" in text
    assert "In your vault inbox: report #" in text and "+ 2 source(s)" in text
    bot.mark_sent(rid)
    assert bot.pending_results() == []


def test_cli_requests_are_not_sent_to_telegram(conn, cfg):
    rid = scout.request_research(conn, "from the cli")  # no chat id
    submit(conn, cfg, {"request_id": rid, **GOOD})
    assert scout.unnotified(conn) == []


def test_bot_other_messages_unchanged(cfg):
    bot = VaultBot(cfg)
    assert "no URL found" in bot.handle_message(1, "hello there")
    assert "/research" in bot.handle_message(1, "/help")
