"""Dev smoke test — exercises the stdlib-only parts of vault.

Run from repo root: python3 dev_smoke.py
Tests: schema, models CRUD, mix query, voice sample, dedup by URL,
voice analyzer, post generator (template backend), draft sanitization.
"""

import sys
import tempfile
from pathlib import Path

# Make src importable
sys.path.insert(0, str(Path(__file__).parent / "src"))

from vault import db, models
try:
    from vault.config import Config
    _HAS_CONFIG = True
except ModuleNotFoundError:
    _HAS_CONFIG = False
from vault.llm_backend import (
    GroqBackend,
    MockBackend,
    OllamaBackend,
    OpenRouterBackend,
    build_user_prompt,
    clean_llm_response,
)
from vault.linkedin_auth import (
    LinkedInCookies,
    clear_cookies,
    has_cookies,
    load_cookies,
    parse_cookie_export,
    save_cookies,
)
from vault.linkedin_poster import (
    DEFAULT_DAILY_CAP,
    DEFAULT_WEEKLY_CAP,
    MockPoster,
    check_caps,
    log_post,
)
from vault.post_generator import generate_draft, sanitize, save_draft, score_against_profile
from vault.backend_catalog import BACKEND_PROFILES
try:
    from vault.setup_wizard import (
        env_name_short,
        run_wizard,
    )
    _HAS_WIZARD = True
except ImportError:
    _HAS_WIZARD = False
    env_name_short = None
    run_wizard = None
from vault.telegram_bot import (
    VaultBot,
    auto_tags,
    cmd_add,
    cmd_approve,
    cmd_draft,
    cmd_drafts,
    cmd_help,
    cmd_list,
    cmd_mix,
    cmd_next,
    cmd_reject,
    cmd_scrape,
    cmd_status,
    extract_urls,
    fetch_link_metadata,
    save_link_to_inbox,
)
from vault.voice_analyzer import analyze_posts, load_samples_from_db
from vault.voice_learner import (
    learn_from_approval,
    learn_from_rejection,
    remove_sample,
    sample_stats,
)

# Convenience: a name->profile lookup for the wizard test
BACKEND_PROFILES_BY_NAME = {p["name"] for p in BACKEND_PROFILES}

# The user's two real voice samples — used to verify the analyzer picks up
# the right signals and the generator produces on-voice drafts.
SAMPLE_POST_1 = """\
Hey guys, This is one of my first post on this app and one the few times i've actually opende it and I'm gonna be honest rigth away I really f***** hate it and every time i've opened it that sentiment has grown more and more. From the fakeness of every trying to portray their selfs as some kind of perfect employee or the entrepreneur of the future trying to revolutionise the the world and what not. It's basically what's wrong with instagram but 10 times worse because now everyone is just here to be that perfect curated version of their selfs where they learn from every experience in their life and take it as opportunity to challenge the inner leader in them( we all are apperantly) . So yes I really don't like it but apparently if you don't have an active account showcasing yourself in the freakshow you can't be employed so here i am. This a linkedin automation meant to manage my linkedin account to permit me to post regurlarly and also manage my projects on my side for me to actually have something to tell you guys. I don't really want to get into the technical stuff here so you can go ahead and see the project on github. And for the image i just did some rough n8n made diagram to show how it works nd the word Linkedin automation for some sensationalism. Thanks for reading this far, and see you next time.
"""

SAMPLE_POST_2 = """\
Hey guys, Here I am again. This new project is a little different what i generally because it involves electronics... yeah, funny rigth? Well, let's cut through the chase this is designed to be an experimental and for research only proof of concept (I'm obviously saying this for legal reasons). It's meant to be able detect diabetes in patient by measuring the amount of acetone present in their breath using VOC sensors. It's basically me training a model on available data for it to be able to detect the similarities and dress a clear profile with witch he will be using to make the comparison for the real user. Now it didn't go as smoothly as I wanted from the fact that I only found synthetic data forcing to rely on personal take ins to check the integrity of the sensors and also use the results already available from the research made by real scientists and many others mainly caused by my lack of experience in doing anything like this. But well I learned a lot and I feel Like a real self taught engineer. If you're curious of why I chose to do it then, it goes like this: My father died.... No its not the case. Sorry guys no sad story this time I just found it cool as a project and thought it was a good introduction to electronics engineering for me so yeah. This isn't the produce of my linkedin automation (mainly because i started it way before) but don't be sad they will be coming very soon. Still hate Linkedin. See you next time.
"""


def main() -> int:
    print("=" * 60)
    print("vault dev smoke test")
    print("=" * 60)

    # ignore_cleanup_errors: on Windows, SQLite WAL files can still be locked
    # when the temp dir is removed.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_path = Path(tmp) / "test.db"

        # 1. Init schema
        print("\n[1] init schema...")
        db.init_db(db_path)
        assert db_path.exists()
        print("  ✓ schema created")

        with db.connect(db_path) as conn:
            # 2. Insert projects of various sizes + statuses
            print("\n[2] insert projects...")
            ids = []
            for i, (title, size, status) in enumerate([
                ("Build a CLI todo app", "weekend", models.STATUS_ACTIVE),
                ("Write a Rust web server", "month", models.STATUS_ACTIVE),
                ("Design a distributed KV store", "long_haul", models.STATUS_ACTIVE),
                ("LLM agent that books my flights", "long_haul", models.STATUS_BACKLOG),
                ("Read a hackernews post about AI", "weekend", models.STATUS_CANDIDATE),
            ]):
                p = models.Project(
                    title=title,
                    description=f"description for {title}",
                    source="manual",
                    size=size,
                    status=status,
                    tags=["test", f"item-{i}"],
                    interest=7,
                )
                pid = models.insert_project(conn, p)
                ids.append(pid)
                print(f"  ✓ inserted #{pid}: {title} ({size}, {status})")

            # 3. List active
            print("\n[3] list active...")
            active = models.list_projects(conn, status=models.STATUS_ACTIVE)
            assert len(active) == 3, f"expected 3 active, got {len(active)}"
            print(f"  ✓ {len(active)} active projects")

            # 4. Active size mix
            print("\n[4] active size mix...")
            counts = models.active_size_counts(conn)
            print(f"  ✓ mix: {counts}")
            assert counts.get("weekend") == 1
            assert counts.get("month") == 1
            assert counts.get("long_haul") == 1

            # 5. Promote a candidate
            print("\n[5] promote candidate to active...")
            cand = models.list_projects(conn, status=models.STATUS_CANDIDATE)[0]
            models.update_status(conn, cand.id, models.STATUS_ACTIVE, touch_promoted=True)
            p2 = models.get_project(conn, cand.id)
            assert p2.status == models.STATUS_ACTIVE
            assert p2.promoted_at is not None
            print(f"  ✓ #{cand.id} promoted, promoted_at={p2.promoted_at}")

            # 6. Update progress
            print("\n[6] set progress on active project...")
            models.update_progress(conn, ids[0], 42)
            p3 = models.get_project(conn, ids[0])
            assert p3.progress == 42
            print(f"  ✓ #{ids[0]} progress = {p3.progress}%")

            # 7. Mark done
            print("\n[7] mark project done...")
            models.update_status(conn, ids[1], models.STATUS_DONE)
            p4 = models.get_project(conn, ids[1])
            assert p4.status == models.STATUS_DONE
            assert p4.completed_at is not None
            print(f"  ✓ #{ids[1]} done, completed_at={p4.completed_at}")

            # 8. Dedup by URL (the unique index that powers scraper dedup)
            print("\n[8] dedup by URL...")
            url_p = models.Project(
                title="duplicate test",
                source_url="https://github.com/foo/bar",
                status=models.STATUS_CANDIDATE,
            )
            pid1 = models.insert_project(conn, url_p)
            print(f"  ✓ inserted #{pid1} with URL")
            try:
                url_p2 = models.Project(
                    title="duplicate test 2",
                    source_url="https://github.com/foo/bar",
                    status=models.STATUS_CANDIDATE,
                )
                models.insert_project(conn, url_p2)
                print("  ✗ FAIL: duplicate URL was allowed")
                return 1
            except Exception as e:  # noqa: BLE001
                print(f"  ✓ duplicate URL rejected ({type(e).__name__})")

            # 9. find_by_url
            print("\n[9] find_by_url...")
            found = models.find_by_url(conn, "https://github.com/foo/bar")
            assert found and found.id == pid1
            print(f"  ✓ found existing project #{found.id}")

            # 10. Voice samples
            print("\n[10] add voice sample...")
            sid = models.add_voice_sample(
                conn,
                "Hey guys, this is one of my first post. I really hate this app.",
            )
            assert sid
            samples = models.list_voice_samples(conn)
            assert len(samples) == 1
            print(f"  ✓ voice sample #{sid} saved")

            # 11. LinkedIn draft
            print("\n[11] insert LinkedIn draft...")
            did = models.insert_draft(
                conn,
                project_id=ids[0],
                content="This is a test draft about my CLI project.",
                voice_score=0.87,
            )
            drafts = models.list_drafts(conn, status="draft")
            assert len(drafts) == 1
            print(f"  ✓ draft #{did} inserted, in queue")

            models.update_draft_status(conn, did, "approved")
            drafts2 = models.list_drafts(conn, status="draft")
            assert len(drafts2) == 0
            drafts3 = models.list_drafts(conn, status="approved")
            assert len(drafts3) == 1
            print(f"  ✓ draft #{did} approved")

            # 12. Scrape run audit
            print("\n[12] scrape run audit...")
            run_id = models.start_scrape_run(conn, "github_trending")
            models.finish_scrape_run(conn, run_id, candidates_found=42, new_inserted=7)
            print(f"  ✓ scrape run #{run_id} recorded")

            # ============================================================
            # Phase 2: voice analyzer + post generator
            # ============================================================

            # 13. Add real voice samples
            print("\n[13] seed voice samples (the user's two real posts)...")
            before = len(load_samples_from_db(conn))
            models.add_voice_sample(conn, SAMPLE_POST_1)
            models.add_voice_sample(conn, SAMPLE_POST_2)
            samples = load_samples_from_db(conn)
            assert len(samples) == before + 2
            print(f"  ✓ {len(samples)} samples total ({before + 2} after seeding)")

            # 14. Analyze
            print("\n[14] analyze voice profile...")
            profile = analyze_posts(samples)
            print(profile.summary())
            assert profile.sample_count >= 2
            assert profile.uses_hey_guys
            assert profile.uses_see_you_next_time
            assert profile.uses_still_hate
            assert profile.subversion_count >= 1  # the "father died" subversion
            assert profile.swear_count >= 1
            # user mocks "inner leader" by name — the trope hit is actually the
            # signature of calling the genre out, not using it
            assert profile.linkedin_trope_hits <= 2
            print("  ✓ signals match: hey guys, see you next time, still hate, subversion present")

            # 15. Generate a project milestone draft (template backend)
            print("\n[15] generate project_milestone draft (template backend)...")
            project = models.get_project(conn, ids[0])  # the CLI todo app
            gen = generate_draft(
                conn, project, profile,
                post_type="project_milestone",
                backend_name="template",
                backend_kwargs={"seed": 42},
            )
            assert gen.text
            assert gen.backend == "template"
            assert gen.voice_score is not None
            assert 0.0 <= gen.voice_score <= 1.0
            assert "🚀" not in gen.text
            assert "#" not in gen.text
            print(f"  ✓ generated ({len(gen.text)} chars, voice_score={gen.voice_score:.2f})")
            print("\n--- draft preview ---")
            print(gen.text)
            print("--- end draft ---\n")

            # 16. Generate a quick-win draft
            print("\n[16] generate quick_win draft...")
            gen2 = generate_draft(
                conn, project, profile,
                post_type="quick_win",
                backend_name="template",
                backend_kwargs={"seed": 7},
            )
            assert gen2.text
            assert gen2.template == "quick_win"
            print(f"  ✓ generated ({len(gen2.text)} chars)")

            # 17. Sanitization catches cringe
            print("\n[17] sanitization...")
            cringe = "I'm THRILLED to ANNOUNCE 🚀🚀 #blessed #grindset Let's connect! Big news!"
            cleaned = sanitize(cringe)
            assert "🚀" not in cleaned
            assert "#" not in cleaned
            assert "let's connect" not in cleaned.lower()
            assert "THRILLED" not in cleaned.upper() or "thrilled" not in cleaned.lower()
            print(f"  ✓ in : {cringe!r}")
            print(f"  ✓ out: {cleaned!r}")

            # 18. Score against profile
            print("\n[18] voice scoring...")
            s1 = score_against_profile(gen.text, profile)
            s2 = score_against_profile("Best, John. I'm thrilled to announce 🚀 #blessed", profile)
            assert s1 > s2, f"good draft should score higher than cringe: {s1} vs {s2}"
            print(f"  ✓ on-voice draft: {s1:.2f}    cringe draft: {s2:.2f}")

            # 19. Save draft to review queue
            print("\n[19] save draft to review queue...")
            did = models.insert_draft(
                conn, project_id=ids[0], content=gen.text,
                voice_score=gen.voice_score,
                notes=f"backend={gen.backend},template={gen.template}",
            )
            drafts = models.list_drafts(conn, status="draft")
            assert any(r["id"] == did for r in drafts)
            print(f"  ✓ draft #{did} in review queue")

            # 20. Sanity check — draft starts with a recognized voice motif
            print("\n[20] on-voice sanity check...")
            text_lower = gen.text.lower()
            has_greeting = "hey guys" in text_lower or "hey everyone" in text_lower
            has_signoff = (
                "see you next time" in text_lower
                or "catch you later" in text_lower
                or "later" in text_lower
                or "that's it for now" in text_lower
            )
            assert has_greeting or has_signoff, "draft should have at least one voice motif"
            print(f"  ✓ greeting={has_greeting}  signoff={has_signoff}")

            # ============================================================
            # Phase 2.5: Ollama-first LLM, prompt building, response cleaning
            # ============================================================

            # 21. clean_llm_response strips meta-noise
            print("\n[21] clean_llm_response strips LLM meta-noise...")
            messy = (
                "Here's a draft in your voice:\n\n"
                "Hey guys, just shipped something. Took me a while. See you next time.\n\n"
                "Let me know if you want me to adjust the tone."
            )
            cleaned = clean_llm_response(messy)
            assert "Here's a draft" not in cleaned
            assert "Let me know" not in cleaned
            assert "Hey guys" in cleaned
            print(f"  ✓ in : {messy!r}")
            print(f"  ✓ out: {cleaned!r}")

            # 22. clean_llm_response strips markdown
            print("\n[22] clean_llm_response strips markdown...")
            md = (
                "**Hey guys**, here's something. Some `inline code` in there.\n\n"
                "## A subheading line that gets dropped\n\n"
                "The actual post body with **bold** and `code`."
            )
            cleaned = clean_llm_response(md)
            assert "**" not in cleaned, f"** not stripped: {cleaned!r}"
            assert "`" not in cleaned, f"` not stripped: {cleaned!r}"
            assert "## " not in cleaned, f"heading marker not stripped: {cleaned!r}"
            assert "Hey guys" in cleaned
            assert "The actual post body" in cleaned
            print(f"  ✓ markdown markers stripped, prose preserved")
            print(f"  ✓ out: {cleaned!r}")

            # 23. build_user_prompt embeds voice samples
            print("\n[23] build_user_prompt embeds voice samples...")
            prompt = build_user_prompt("project_milestone", project, samples, profile)
            assert "USER'S VOICE SAMPLES" in prompt
            assert "Hey guys" in prompt
            assert "see you next time" in prompt
            assert project.title in prompt
            print(f"  ✓ prompt is {len(prompt)} chars, contains {len(samples)} sample(s)")

            # 24. MockBackend simulates a real LLM response
            print("\n[24] MockBackend simulates an LLM...")
            mock = MockBackend(profile=profile)
            mock_response = (
                "Hey guys, wanted to share something I've been working on. "
                "It's basically me fighting with a CLI todo app for the past few weeks "
                "and honestly i learned more about edge cases than i did in any tutorial. "
                "It didn't go as smoothly as i wanted but that's the fun of it i guess. "
                "Thanks for reading this far, and see you next time."
            )
            mock.response = mock_response
            out = mock.generate("system", "user")
            assert out == mock_response
            print(f"  ✓ mock returned {len(out)} chars")

            # 25. generate_draft with mock backend
            print("\n[25] generate_draft with mock backend...")
            gen_mock = generate_draft(
                conn, project, profile,
                post_type="project_milestone",
                backend_name="mock",
                backend_kwargs={},
            )
            assert gen_mock.text
            assert "Here's a draft" not in gen_mock.text  # clean_llm_response stripped it
            assert "🚀" not in gen_mock.text
            assert gen_mock.voice_score > 0.6
            print(f"  ✓ generated {len(gen_mock.text)} chars, score={gen_mock.voice_score:.2f}")
            print("\n--- mock draft preview ---")
            print(gen_mock.text)
            print("--- end ---\n")

            # 26. OllamaBackend health check (works whether ollama is up or not)
            print("\n[26] OllamaBackend health check...")
            ollama = OllamaBackend(model="qwen2.5:7b", base_url="http://localhost:11434")
            ok, msg = ollama.health_check()
            print(f"  ok={ok}, msg={msg[:120]}")
            if ok:
                models_avail = ollama.list_models()
                print(f"  ✓ models: {models_avail}")
            else:
                print(f"  [dim](ollama not running locally — expected in CI)[/dim]")

            # 27. generate_draft with ollama — auto-falls-back if unreachable
            print("\n[27] generate_draft with ollama (auto-fallback)...")
            gen_fb = generate_draft(
                conn, project, profile,
                post_type="project_milestone",
                backend_name="ollama",
                backend_kwargs={"model": "qwen2.5:7b", "base_url": "http://localhost:11434"},
                allow_fallback=True,
            )
            if gen_fb.fallback_used:
                assert gen_fb.backend == "template"
                print(f"  ✓ ollama unreachable, fell back to template (gen_fb.backend={gen_fb.backend})")
            else:
                print(f"  ✓ ollama was reachable, used {gen_fb.backend} directly")
            assert gen_fb.text  # we got something

            # 28. default backend in config.example.yaml
            print("\n[28] default backend in config.example.yaml...")
            cfg_text = (Path(__file__).parent / "config.example.yaml").read_text()
            assert "llm_backend: gemini" in cfg_text or "llm_backend: ollama" in cfg_text
            # try the structured check too (pyyaml might not be in CI)
            try:
                from vault.config import load_config
                cfg_check = load_config("config.example.yaml")
                assert cfg_check.linkedin.llm_backend in ("gemini", "ollama")
                print(f"  ✓ structured check: default backend = {cfg_check.linkedin.llm_backend}")
            except ModuleNotFoundError:
                print(f"  ✓ raw yaml check passed (pyyaml not installed in this env)")

            # ============================================================
            # Phase 3: online backends + active learning + LinkedIn
            # ============================================================

            # 29. Groq backend (no actual API call — just health check format)
            print("\n[29] Groq/OpenRouter backends exist with OpenAI-compatible base_url...")
            g = GroqBackend()
            assert g.name == "groq"
            assert "groq.com" in g.base_url
            assert g.api_key_env == "GROQ_API_KEY"
            ok, msg = g.health_check()
            assert not ok  # no key set
            assert "GROQ_API_KEY" in msg
            print(f"  ✓ GroqBackend: name={g.name}, base={g.base_url}, env={g.api_key_env}")
            print(f"  ✓ health check (no key): ok={ok}, msg={msg[:60]}…")

            r = OpenRouterBackend()
            assert r.name == "openrouter"
            assert "openrouter.ai" in r.base_url
            assert r.api_key_env == "OPENROUTER_API_KEY"
            ok, msg = r.health_check()
            assert not ok
            print(f"  ✓ OpenRouterBackend: env={r.api_key_env}, health ok={ok}")

            # 30. Voice learner: approved draft becomes a new sample
            print("\n[30] voice learner — approve draft → new sample...")
            drafts = models.list_drafts(conn, status="draft")
            if not drafts:
                # need a draft to approve; create one
                gen = generate_draft(conn, project, profile, post_type="quick_win",
                                     backend_name="mock")
                did = save_draft(conn, project, gen)
            else:
                did = drafts[0]["id"]
            # capture sample count before
            before = sample_stats(conn).total
            # approve with an edit
            edited = (
                "Hey guys, sharing a small thing i built. It's basically a CLI todo app "
                "that i worked on for the past few weeks and honestly it taught me more "
                "about edge cases than any tutorial. See you next time."
            )
            sid = learn_from_approval(conn, did, edited)
            assert sid is not None
            after = sample_stats(conn)
            assert after.total == before + 1
            assert after.from_edited_drafts >= 1
            print(f"  ✓ approved draft #{did} → voice sample #{sid} (active learning)")
            print(f"  ✓ sample pool: {before} → {after.total}")
            # verify the new sample's content matches the edit
            row = conn.execute("SELECT content, source FROM voice_samples WHERE id = ?", (sid,)).fetchone()
            assert row["content"] == edited
            assert "approved+edited" in row["source"]
            print(f"  ✓ new sample source: {row['source']}")

            # 31. approve without edit still saves a sample (if learn_from_approvals)
            print("\n[31] approve without edit still creates a sample (raw LLM output)...")
            gen2 = generate_draft(conn, project, profile, post_type="learning_moment",
                                  backend_name="mock")
            did2 = save_draft(conn, project, gen2)
            before2 = sample_stats(conn).total
            sid2 = learn_from_approval(conn, did2, None)
            after2 = sample_stats(conn)
            assert sid2 is not None
            assert after2.total == before2 + 1
            print(f"  ✓ draft #{did2} approved without edit → sample #{sid2}")

            # 32. remove_sample works
            print("\n[32] voice remove works...")
            assert remove_sample(conn, sid)
            after3 = sample_stats(conn)
            assert after3.total == after2.total - 1
            print(f"  ✓ removed sample #{sid}, pool is {after3.total}")

            # 33. learn_from_rejection logs but doesn't add a sample
            print("\n[33] rejection is logged but never used as sample...")
            gen3 = generate_draft(conn, project, profile, post_type="quick_win",
                                  backend_name="mock")
            did3 = save_draft(conn, project, gen3)
            before3 = sample_stats(conn).total
            rid = learn_from_rejection(conn, did3, reason="too generic")
            after4 = sample_stats(conn)
            assert after4.total == before3  # unchanged
            assert rid is not None and rid > 0
            row = conn.execute("SELECT * FROM voice_rejections WHERE id = ?", (rid,)).fetchone()
            assert row["reason"] == "too generic"
            print(f"  ✓ rejection logged (id={rid}, reason='{row['reason']}'), no sample added")

            # 34. LinkedIn auth: parse cookies from a fake export
            print("\n[34] LinkedIn auth: parse cookies from common export formats...")
            # JSON list (Cookie Editor style)
            fake_cookies = [
                {"name": "li_at", "value": "AQEFAFabcdef1234567890", "domain": ".linkedin.com", "path": "/"},
                {"name": "JSESSIONID", "value": '"ajax:1234567890"', "domain": ".linkedin.com", "path": "/"},
                {"name": "lang", "value": "en", "domain": ".linkedin.com", "path": "/"},
            ]
            import json as _json
            c1 = parse_cookie_export(_json.dumps(fake_cookies))
            assert c1.li_at == "AQEFAFabcdef1234567890"
            assert c1.jsessionid == "ajax:1234567890"  # quotes stripped
            print(f"  ✓ parsed JSON list: li_at={c1.li_at[:8]}…, JSESSIONID={c1.jsessionid}")

            # dict format
            c2 = parse_cookie_export({"li_at": "myvalue", "JSESSIONID": "mysession"})
            assert c2.li_at == "myvalue"
            print(f"  ✓ parsed JSON dict: li_at={c2.li_at}")

            # single-value format (just li_at)
            c3 = parse_cookie_export({"li_at": "lonely_value"})
            assert c3.li_at == "lonely_value"
            print(f"  ✓ parsed single-value format")

            # 35. LinkedIn auth: save + load round-trip (encrypted if cryptography available)
            print("\n[35] LinkedIn auth: save + load round-trip...")
            test_cookies_path = Path(tmp) / "test_cookies.enc"
            test_cookies = LinkedInCookies(li_at="AQE_test_secret_value_xyz", jsessionid="sess123")
            save_cookies(test_cookies, test_cookies_path)
            assert test_cookies_path.exists()
            loaded = load_cookies(test_cookies_path)
            assert loaded is not None
            assert loaded.li_at == "AQE_test_secret_value_xyz"
            assert loaded.jsessionid == "sess123"
            print(f"  ✓ saved + loaded {len(test_cookies.li_at)}-char li_at")
            # verify it's NOT plaintext on disk (if cryptography is installed)
            try:
                from cryptography.fernet import Fernet
                raw = test_cookies_path.read_bytes()
                is_encrypted = not raw.startswith(b"{")
                print(f"  ✓ on-disk format: {'encrypted (fernet)' if is_encrypted else 'plaintext'}")
            except ImportError:
                print(f"  ✓ on-disk format: plaintext (cryptography not installed in this env)")

            # 36. LinkedIn poster: cap checks
            print("\n[36] LinkedIn poster cap logic...")
            # use permissive active hours so the test works at any time of day
            from datetime import time as _dtime
            caps = check_caps(conn, active_start=_dtime(0, 0), active_end=_dtime(23, 59))
            print(f"  initial: can_post={caps.can_post}, reason={caps.reason!r}")
            assert caps.can_post, f"should be able to post initially, got: {caps.reason}"
            assert caps.posts_today == 0
            # log a fake successful post
            log_post(conn, draft_id=did3, text="test post", success=True)
            caps2 = check_caps(conn, active_start=_dtime(0, 0), active_end=_dtime(23, 59))
            print(f"  after 1 post: can_post={caps2.can_post}, reason={caps2.reason!r}, today={caps2.posts_today}")
            assert caps2.posts_today == 1
            assert caps2.minutes_since_last_post >= 0
            # simulate daily cap hit
            for _ in range(DEFAULT_DAILY_CAP):
                log_post(conn, draft_id=None, text="x", success=True)
            caps3 = check_caps(conn, active_start=_dtime(0, 0), active_end=_dtime(23, 59))
            print(f"  after cap: can_post={caps3.can_post}, reason={caps3.reason!r}")
            assert not caps3.can_post
            assert "daily cap" in caps3.reason

            # 37. MockPoster for tests
            print("\n[37] MockPoster can post without a browser...")
            cookies = LinkedInCookies(li_at="test")
            with MockPoster(cookies) as p:
                assert p.check_login() is True
                r = p.post("Hello, this is a test post.", draft_id=999)
                assert r.success
                assert "posted" in r.message.lower()
            print(f"  ✓ mock poster: success=True, message={r.message!r}")

            # ============================================================
            # Phase 4: setup wizard + telegram bot
            # ============================================================

            # 38. setup wizard — non-interactive flow
            print("\n[38] setup wizard runs non-interactively...")
            if not _HAS_WIZARD:
                print(f"  [dim](wizard deps not in this env — checking structure only)[/dim]")
                # We can still check the catalog
                assert len(BACKEND_PROFILES) >= 6
                print(f"  ✓ wizard catalog has {len(BACKEND_PROFILES)} backends")
            else:
                # write a minimal config so the wizard can load it
                test_cfg_path = Path(tmp) / "test_config.yaml"
                test_cfg_path.write_text("database: data/test.db\n")
                rc = run_wizard(
                    config_path=str(test_cfg_path),
                    skip_voice=True,
                    skip_linkedin=True,
                    non_interactive=True,
                )
                assert rc == 0
                print(f"  ✓ wizard completed (rc={rc})")
                # verify the config got the new schema (skipped if pyyaml absent)
                if _HAS_CONFIG:
                    new_cfg = Config()  # default
                    assert new_cfg.linkedin.llm_backend in BACKEND_PROFILES_BY_NAME
                    assert new_cfg.linkedin.daily_cap == 2
                    assert new_cfg.linkedin.weekly_cap == 5
                    print(f"  ✓ default config has new fields: backend={new_cfg.linkedin.llm_backend}, daily_cap={new_cfg.linkedin.daily_cap}")
                else:
                    print(f"  ✓ (config structured check skipped — pyyaml not in this env)")

            # 39. setup wizard — backend profiles
            print("\n[39] setup wizard backend catalog...")
            assert len(BACKEND_PROFILES) >= 6, "should have at least 6 backends"
            names = [p["name"] for p in BACKEND_PROFILES]
            assert "gemini" in names
            assert "groq" in names
            assert "ollama" in names
            gemini = next(p for p in BACKEND_PROFILES if p["name"] == "gemini")
            assert gemini["needs_key_env"] == "GEMINI_API_KEY"
            assert gemini["no_local_storage"] is True
            ollama = next(p for p in BACKEND_PROFILES if p["name"] == "ollama")
            assert ollama["needs_key_env"] is None  # local, no key
            print(f"  ✓ {len(BACKEND_PROFILES)} backends catalogued, gemini+groq+ollama verified")

            # 40. env_name_short helper (wizard-only)
            if _HAS_WIZARD:
                print("\n[40] env_name_short formats env vars nicely...")
                assert "Gemini" in env_name_short("GEMINI_API_KEY")
                assert "Anthropic" in env_name_short("ANTHROPIC_API_KEY")
                print(f"  ✓ GEMINI_API_KEY → {env_name_short('GEMINI_API_KEY')!r}")
                print(f"  ✓ ANTHROPIC_API_KEY → {env_name_short('ANTHROPIC_API_KEY')!r}")

            # 41. telegram bot — extract URLs
            print("\n[41] telegram bot extracts URLs from text...")
            urls = extract_urls("check this out https://github.com/foo/bar and https://news.ycombinator.com")
            assert len(urls) == 2
            assert "https://github.com/foo/bar" in urls
            print(f"  ✓ extracted {len(urls)} URLs from message")

            urls2 = extract_urls("no urls here, just text")
            assert urls2 == []
            print(f"  ✓ no URLs in plain text")

            # 42. telegram bot — auto_tags from URL/title
            print("\n[42] auto_tags detects tech + source from URLs...")
            from vault.telegram_bot import LinkInfo
            info1 = LinkInfo(url="https://github.com/rust-lang/rust", title="Rust lang repo", description="")
            tags1 = auto_tags(info1)
            assert "rust" in tags1
            assert "github" in tags1
            print(f"  ✓ github rust → {tags1}")

            info2 = LinkInfo(url="https://www.youtube.com/watch?v=abc", title="how to build a CLI in python", description="")
            tags2 = auto_tags(info2)
            assert "python" in tags2
            assert "video" in tags2
            print(f"  ✓ youtube python → {tags2}")

            info3 = LinkInfo(url="https://x.com/user/status/123", title="ai agent rag thing", description="")
            tags3 = auto_tags(info3)
            assert "ai" in tags3
            assert "rag" in tags3 or "agents" in tags3
            assert "tweet" in tags3
            print(f"  ✓ x.com AI tweet → {tags3}")

            # 43. telegram bot — save link to the inbox
            print("\n[43] save_link_to_inbox inserts an inbox item...")
            info4 = LinkInfo(
                url="https://github.com/test/telegram-saved",
                title="A test repo for the bot",
                description="testing the telegram bot",
                suggested_size="weekend",
            )
            pid4 = save_link_to_inbox(conn, info4)
            assert pid4 > 0
            row = conn.execute("SELECT * FROM inbox_items WHERE id = ?", (pid4,)).fetchone()
            assert row["source"] == "telegram"
            assert row["url"] == info4.url
            assert '"suggested_size": "weekend"' in row["meta"]
            assert row["status"] == "new"
            print(f"  ✓ saved inbox item #{pid4} (source=telegram, size hint=weekend)")

            # de-dup: same URL again
            pid4b = save_link_to_inbox(conn, info4)
            assert pid4b == pid4, "should return existing id, not insert duplicate"
            print(f"  ✓ de-dup: same URL returns existing #{pid4b}")

            # 44. telegram bot — VaultBot.handle_message dispatch
            print("\n[44] VaultBot.handle_message routes commands and URLs...")
            if _HAS_CONFIG:
                bot_cfg = Config()
                bot_cfg.telegram.allowed_chat_ids = [12345]
            else:
                # construct a minimal cfg without yaml
                from dataclasses import replace as _replace
                bot_cfg = Config.__new__(Config)  # bypass __init__
                bot_cfg.linkedin = type(Config().linkedin)()
                bot_cfg.telegram = type(Config().telegram)()
                bot_cfg.telegram.allowed_chat_ids = [12345]
                bot_cfg.scraping = type(Config().scraping)()
                bot_cfg.interests = type(Config().interests)()
            bot = VaultBot(bot_cfg, db_path=db_path)
            # unknown command
            r = bot.handle_message(12345, "/unknown")
            assert "unknown command" in r.lower()
            print(f"  ✓ unknown command → reply contains 'unknown command'")
            # /help
            r = bot.handle_message(12345, "/help")
            assert "vault" in r.lower()
            print(f"  ✓ /help → {len(r)} chars")
            # /status
            r = bot.handle_message(12345, "/status")
            assert "vault status" in r.lower() or "projects" in r.lower()
            print(f"  ✓ /status → reply shows vault stats")
            # /list active
            r = bot.handle_message(12345, "/list active")
            assert "active" in r.lower()
            print(f"  ✓ /list active → reply shows active projects")
            # /mix
            r = bot.handle_message(12345, "/mix")
            assert "size mix" in r.lower() or "active" in r.lower()
            print(f"  ✓ /mix → reply shows size mix")
            # /add
            before_n = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            r = bot.handle_message(12345, "/add my new bot-saved project")
            assert "added" in r.lower()
            after_n = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
            assert after_n == before_n + 1
            print(f"  ✓ /add → project count {before_n} → {after_n}")
            # /next
            r = bot.handle_message(12345, "/next")
            assert "next up" in r.lower() or "nothing" in r.lower()
            print(f"  ✓ /next → {r[:60]!r}…")
            # unauthorized
            r = bot.handle_message(99999, "/help")
            assert "not authorized" in r.lower()
            print(f"  ✓ unauthorized chat → 'not authorized'")

            # 45. telegram bot — URL message lands in the inbox
            print("\n[45] telegram bot saves URLs to the inbox...")
            before_urls = conn.execute(
                "SELECT COUNT(*) FROM inbox_items WHERE source = 'telegram'"
            ).fetchone()[0]
            # use a fake URL — the bot will try to fetch it; with no network, the
            # title falls back to the URL itself but the candidate still gets saved
            r = bot.handle_message(12345, "https://example.com/some-article")
            assert "saved" in r.lower()
            after_urls = conn.execute(
                "SELECT COUNT(*) FROM inbox_items WHERE source = 'telegram'"
            ).fetchone()[0]
            assert after_urls == before_urls + 1
            print(f"  ✓ URL message → inbox count {before_urls} → {after_urls}")
            print(f"  ✓ reply: {r[:80]!r}…")

            # 46. telegram bot — /approve and /reject via the bot
            print("\n[46] /approve and /reject flow via the bot...")
            # create a draft to approve
            gen = generate_draft(conn, project, profile, post_type="quick_win", backend_name="mock")
            new_did = save_draft(conn, project, gen)
            r = bot.handle_message(12345, f"/approve {new_did}")
            assert "approved" in r.lower()
            assert "voice sample" in r.lower()  # active learning
            print(f"  ✓ /approve {new_did} → {r[:80]!r}…")
            # reject
            gen2 = generate_draft(conn, project, profile, post_type="learning_moment", backend_name="mock")
            new_did2 = save_draft(conn, project, gen2)
            r = bot.handle_message(12345, f"/reject {new_did2} too corporate")
            assert "rejected" in r.lower()
            assert "too corporate" in r.lower()
            print(f"  ✓ /reject {new_did2} → {r[:80]!r}…")

            # 47. inbox — add, normalize, dedup
            print("\n[47] inbox add + url normalization + dedup...")
            from vault import inbox as ib
            assert ib.normalize_url("HTTPS://GitHub.com/a/b/?utm_source=x&q=1#readme") == "https://github.com/a/b?q=1"
            iid, created = ib.add_item(conn, url="https://github.com/acme/agent-kit/", title="acme/agent-kit",
                                       description="an agent toolkit", source="n8n", tags=["ai"])
            assert created
            iid2, created2 = ib.add_item(conn, url="https://github.com/acme/agent-kit?utm_campaign=z", title="dup")
            assert (iid2, created2) == (iid, False), "tracking params / trailing slash should dedup"
            pid_known = models.insert_project(conn, models.Project(title="known", source_url="https://known.dev/x"))
            assert ib.add_item(conn, url="https://known.dev/x")[0] == -1, "existing project URLs are skipped"
            iid3, _ = ib.add_item(conn, url="https://example.com/post", title="a post", source="hackernews")
            print(f"  ✓ inbox #{iid} added, dup + known-project URLs skipped")

            # 48. review payload + submit
            print("\n[48] review pending → submit → briefing...")
            payload = ib.review_payload(conn, ["ai", "agents"], limit=10)
            ids = {i["id"] for i in payload["items"]}
            assert {iid, iid3} <= ids and payload["format_version"] == ib.REVIEW_FORMAT_VERSION
            order = [i["id"] for i in payload["items"]]
            assert order == sorted(order), "review queue is oldest first"
            res = ib.submit_review(conn, {
                "format_version": ib.REVIEW_FORMAT_VERSION,
                "analyst": "test",
                "briefing": {"title": "Agents everywhere", "summary": "two finds",
                             "themes": [{"name": "agents", "note": "n", "item_ids": [iid]}]},
                "items": [
                    {"id": iid, "relevance": 9, "summary": "toolkit for agents",
                     "why_it_matters": "you build agents", "size": "Long-Haul",
                     "recreate_idea": "rebuild the core loop", "new_idea": "agent for your vault"},
                    {"id": iid3, "relevance": "2", "summary": "meh"},
                    {"id": 99999, "relevance": 5, "summary": "ghost"},
                    {"id": iid3},
                ],
            })
            assert res.analyzed == 2 and res.briefing_id, res
            assert len(res.errors) == 2, res.errors
            it = ib.get_item(conn, iid)
            assert it.status == ib.STATUS_ANALYZED and it.analysis["relevance"] == 9
            assert it.analysis["size"] == "long_haul"
            b = ib.get_briefing(conn)
            assert b["title"] == "Agents everywhere" and b["items"][0]["id"] == iid, "sorted by relevance"
            bad = ib.submit_review(conn, {"format_version": 999, "items": []})
            assert bad.analyzed == 0 and "format_version" in bad.errors[0]
            print(f"  ✓ 2 analysed, 2 bad entries reported, briefing #{res.briefing_id} sorted by relevance")

            # 49. decisions
            print("\n[49] decide recreate / skip...")
            proj_id = ib.decide(conn, iid, ib.DECISION_RECREATE, note="love it")
            proj = models.get_project(conn, proj_id)
            assert proj.title.startswith("Recreate:") and proj.size == "long_haul" and proj.interest == 9
            assert "rebuild the core loop" in proj.description and "love it" in proj.notes
            assert ib.decide(conn, iid3, ib.DECISION_SKIP) is None
            assert ib.get_item(conn, iid3).decision == "skip"
            recent = ib.review_payload(conn, [], limit=10)["recent_decisions"]
            assert {r["decision"] for r in recent} == {"recreate", "skip"}
            queued = {i["id"] for i in ib.review_payload(conn, [], limit=50)["items"]}
            assert not queued & {iid, iid3}, "decided items leave the queue"
            print(f"  ✓ recreate → backlog project #{proj_id}; skip closes; decisions fed to next review")

            # 50. scraper → inbox (offline, fake source)
            print("\n[50] scrape run lands in the inbox...")
            if _HAS_CONFIG:
                from vault.scraper import orchestrator
                from vault.scraper.base import Candidate, Source

                class FakeSource(Source):
                    name = "fake"
                    def __init__(self, **kw):
                        pass
                    def fetch(self):
                        yield Candidate("rust cli thing", "a cli in rust", "https://x.dev/1", "fake", ["rust"])
                        yield Candidate("crypto coin", "web3", "https://x.dev/2", "fake")
                        yield Candidate("again", "", "https://x.dev/1/", "fake")

                orchestrator.SOURCE_REGISTRY["fake"] = FakeSource
                scfg = Config()
                scfg.interests.topics = ["rust", "cli"]
                scfg.interests.blocklist = ["crypto"]
                scfg.scraping.sources = {"fake": {"enabled": True}}
                dry = orchestrator.run_weekly_scrape(conn, scfg, dry_run=True)
                assert dry.new_inserted == 0 and len(dry.preview) == 1
                summ = orchestrator.run_weekly_scrape(conn, scfg)
                assert (summ.new_inserted, summ.blocked, summ.duplicates_skipped) == (1, 1, 1), summ
                run = conn.execute("SELECT * FROM scrape_runs WHERE source='fake' ORDER BY id DESC").fetchone()
                assert run["new_inserted"] == 1, "scrape run audit records inserts now"
                del orchestrator.SOURCE_REGISTRY["fake"]
                print("  ✓ dry-run inserts nothing; real run: 1 new, 1 blocked, 1 dup; audit row correct")

            # 51. local API
            print("\n[51] local API (POST /api/inbox etc.)...")
            if _HAS_CONFIG:
                import os
                from fastapi.testclient import TestClient
                from vault.api import create_app

                acfg = Config(database=str(db_path))
                acfg.interests.topics = ["ai"]
                acfg.interests.blocklist = ["nft"]
                client = TestClient(create_app(acfg))
                assert client.get("/api/health").json()["ok"] is True
                r = client.post("/api/inbox", json={"url": "https://n8n.example/a", "title": "AI thing",
                                                    "tags": "AI, Tools"}).json()
                assert len(r["added"]) == 1, r
                new_id = r["added"][0]["id"]
                assert ib.get_item(conn, new_id).tags == ["ai", "tools"]
                r = client.post("/api/inbox", json={"items": [
                    {"url": "https://n8n.example/a"}, {"url": "https://n8n.example/b", "title": "nft drop"},
                    {"url": "https://n8n.example/c", "source": "n8n:rss"}]}).json()
                assert len(r["added"]) == 1 and len(r["duplicates"]) == 1 and len(r["errors"]) == 1, r
                r = client.post("/api/inbox", json=[{"url": "https://n8n.example/d"}]).json()
                assert len(r["added"]) == 1
                lst = client.get("/api/inbox", params={"status": "new"}).json()
                assert any(i["id"] == new_id for i in lst["items"])
                d = client.post(f"/api/inbox/{new_id}/decision", json={"decision": "build_new"}).json()
                assert d["project_id"]
                assert client.post(f"/api/inbox/{new_id}/decision", json={"decision": "nope"}).status_code == 400
                assert client.get("/api/briefings/latest").json()["title"] == "Agents everywhere"
                os.environ["VAULT_TEST_TOKEN"] = "s3cret"
                acfg.api.token_env = "VAULT_TEST_TOKEN"
                tclient = TestClient(create_app(acfg))
                assert tclient.get("/api/inbox").status_code == 401
                assert tclient.get("/api/inbox", headers={"X-Vault-Token": "s3cret"}).status_code == 200
                assert tclient.get("/api/health").status_code == 200, "health stays open"
                del os.environ["VAULT_TEST_TOKEN"]
                print("  ✓ single / list / batch posts, dedup, blocklist, decisions, briefing, token auth")

            # 52. app endpoints: status, projects, reopen, UI, host guard
            print("\n[52] desktop app endpoints...")
            if _HAS_CONFIG:
                st = client.get("/api/status").json()
                assert st["inbox"]["decided"] >= 1 and "n8n" in st and st["last_briefing"]["title"]
                d = client.post(f"/api/inbox/{new_id}/reopen").json()
                assert d["decision"] is None and d["project_id"] is None
                assert models.get_project(conn, proj_id).status == models.STATUS_BACKLOG, "other projects untouched"
                arch = [p for p in client.get("/api/projects").json()["projects"] if p["status"] == "archived"]
                assert arch, "reopen archives the untouched backlog project it created"
                r = client.post(f"/api/projects/{proj_id}", json={"status": "active", "progress": 40, "note": "started"}).json()
                assert r["status"] == "active" and r["progress"] == 40 and "started" in r["notes"]
                assert client.post(f"/api/projects/{proj_id}", json={"status": "bogus"}).status_code == 400
                assert client.get("/api/briefings").json()["briefings"][0]["n_items"] >= 1
                assert client.get("/api/scrape").json()["running"] is False
                page = client.get("/")
                assert page.status_code == 200 and "/static/app.js?v=" in page.text and "__VAULT_TOKEN__" not in page.text
                assert client.get("/static/app.css").status_code == 200
                assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
                print("  ✓ status, reopen (archives its project), project patch, UI page + assets, host guard")

            # 53. RSS/Atom feeds source (offline)
            print("\n[53] feeds source: RSS + Atom parsing, freshness, take, errors...")
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            from email.utils import format_datetime
            from vault.scraper.sources.feeds import Feeds, parse_feed

            fresh = _dt.now(_tz.utc) - _td(hours=2)
            stale = _dt.now(_tz.utc) - _td(hours=100)
            rss = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
              <item><title>Sponsor: buy stuff</title><link>https://ex.com/s</link><pubDate>{format_datetime(fresh)}</pubDate></item>
              <item><title>Fresh &amp; <b>good</b></title><link>https://ex.com/a</link><description>&lt;p&gt;hello&lt;/p&gt;</description><pubDate>{format_datetime(fresh)}</pubDate></item>
              <item><title>Old</title><link>https://ex.com/old</link><pubDate>{format_datetime(stale)}</pubDate></item>
              <item><title>Second fresh</title><link>https://www.reddit.com/r/SelfHosted/comments/x/y/</link><pubDate>{format_datetime(fresh)}</pubDate></item>
            </channel></rss>""".encode()
            atom = f"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
              <entry><title>Video</title><link rel="alternate" href="https://youtube.com/watch?v=1"/>
                <published>{fresh.isoformat()}</published><author><name>Chan</name></author>
                <media:group><media:description>about it</media:description></media:group></entry>
            </feed>""".encode()
            entries = parse_feed(rss)
            assert [e["title"] for e in entries][:2] == ["Sponsor: buy stuff", "Fresh & good"]
            assert entries[1]["summary"] == "hello" and entries[1]["published"] is not None
            a = parse_feed(atom)[0]
            assert (a["link"], a["summary"], a["author"]) == ("https://youtube.com/watch?v=1", "about it", "Chan")

            class _Resp:
                def __init__(self, body, code=200):
                    self.content, self.status_code = body, code
                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")

            bodies = {"https://f/rss": _Resp(rss), "https://f/atom": _Resp(atom), "https://f/bad": _Resp(b"", 429)}
            src = Feeds(feeds=[
                {"name": "blog", "url": "https://f/rss", "take": 2, "tags": ["blog"]},
                {"name": "yt", "url": "https://f/atom", "tags": ["youtube"]},
                {"name": "broken", "url": "https://f/bad"},
            ], pause=0)
            src.session.get = lambda url, timeout=None: bodies[url]
            got = list(src.fetch())
            assert [c.title for c in got] == ["Fresh & good", "Second fresh", "Video"], [c.title for c in got]
            assert got[0].source == "feed:blog" and "r/selfhosted" in got[1].tags
            assert "429" in src.errors["broken"], src.errors
            print("  ✓ RSS + Atom (YouTube) parsed; sponsor + stale dropped; take honoured; bad feed reported")

            # 54. expiry + attention count
            print("\n[54] stale finds expire; badge counts only what's worth attention...")
            e_hi, _ = ib.add_item(conn, url="https://exp.test/hi", title="high")
            e_lo, _ = ib.add_item(conn, url="https://exp.test/lo", title="low")
            e_old, _ = ib.add_item(conn, url="https://exp.test/old", title="ancient, never reviewed")
            ib.submit_review(conn, {"format_version": ib.REVIEW_FORMAT_VERSION, "analyst": "t", "items": [
                {"id": e_hi, "relevance": 8, "summary": "good"},
                {"id": e_lo, "relevance": 2, "summary": "meh"}]})
            before = ib.attention_count(conn, 4)
            assert ib.expire_stale(conn) == 0, "nothing is stale yet"
            conn.execute("UPDATE inbox_items SET analyzed_at = datetime('now', '-4 days') WHERE id IN (?, ?)", (e_hi, e_lo))
            conn.execute("UPDATE inbox_items SET created_at = datetime('now', '-30 days') WHERE id = ?", (e_old,))
            conn.commit()
            assert ib.expire_stale(conn) == 2
            assert ib.get_item(conn, e_lo).status == ib.STATUS_EXPIRED, "low scorer expires after 3 days"
            assert ib.get_item(conn, e_old).status == ib.STATUS_EXPIRED, "anything expires after 21 days"
            assert ib.get_item(conn, e_hi).status == ib.STATUS_ANALYZED, "high scorer stays"
            assert ib.attention_count(conn, 4) == before, "badge ignores the expired low scorer"
            assert ib.counts(conn)["expired"] >= 2
            q = ib.review_payload(conn, [], limit=500)
            assert e_old not in {i["id"] for i in q["items"]}, "expired items aren't re-reviewed"
            assert all(r["decision"] for r in q["recent_decisions"]), "expiry never counts as a decision"
            assert ib.decide(conn, e_lo, ib.DECISION_BUILD_NEW), "you can still decide an expired find"
            print("  ✓ low scorers expire after 3 days, anything after 21; not a decision; still decidable")

            # 55. studio: requests → writer contract → queue → approve/reject/posted
            print("\n[55] LinkedIn studio flow (no real posting)...")
            if _HAS_CONFIG:
                from vault import studio
                scfg = Config(database=str(db_path))
                vs = studio.voice_state(conn, scfg)
                assert vs["samples"], "earlier tests seeded voice samples"
                prof = studio.analyze_voice(conn, scfg)
                assert prof.sample_count == len(vs["samples"]) and studio.profile_path(scfg).exists()
                with_proj = studio.request_draft(conn, proj_id, "learning_moment", "the parser broke on emoji")
                general = studio.request_draft(conn, None, "anti_linkedin_rant")
                try:
                    studio.request_draft(conn, proj_id, "bogus")
                    raise AssertionError("bad post_type accepted")
                except ValueError:
                    pass
                pay = studio.drafts_payload(conn, scfg)
                reqs = {r["request_id"]: r for r in pay["requests"]}
                assert reqs[with_proj]["your_angle"] == "the parser broke on emoji" and reqs[with_proj]["project"]["title"]
                assert reqs[general]["project"] is None and "No emojis" in pay["rules"] and pay["voice_samples"]
                body = ("Hey guys, here I am again. The parser broke on emoji, of course it did. "
                        "Turns out my regex treated surrogate pairs like two characters 🚀 #blessed. "
                        "Fixed it, learned something, still hate linkedin. See you next time.")
                res = studio.submit_drafts(conn, scfg, {"format_version": 1, "writer": "claude-scheduled", "drafts": [
                    {"request_id": with_proj, "text": body},
                    {"request_id": general, "text": "too short"},
                    {"request_id": with_proj, "text": body},
                ]})
                assert len(res["saved"]) == 1 and len(res["errors"]) == 2, res
                did = res["saved"][0]["draft_id"]
                d = next(x for x in studio.list_drafts(conn) if x["id"] == did)
                assert "🚀" not in d["content"] and "#blessed" not in d["content"], "sanitized"
                assert sanitize("Hey guys.  \n\n\n  Second  para 🚀 .\nthird") == "Hey guys.\n\nSecond para.\nthird", \
                    "sanitize keeps paragraph breaks"
                assert d["writer"] == "claude-scheduled" and d["status"] == "draft"
                assert [r["request_id"] for r in studio.drafts_payload(conn, scfg)["requests"]] == [general]
                studio.cancel_request(conn, general)
                assert not studio.drafts_payload(conn, scfg)["requests"]
                n_before = len(models.list_voice_samples(conn))
                edited = body.replace("🚀 #blessed", "") + " Also: test your regexes."
                sid = studio.approve(conn, scfg, did, edited)
                assert sid and len(models.list_voice_samples(conn)) == n_before + 1, "approved edit teaches the voice"
                assert "test your regexes" in next(x for x in studio.list_drafts(conn) if x["id"] == did)["content"]
                caps0 = studio.caps(conn, scfg)["posts_today"]
                studio.mark_posted(conn, did)
                assert studio.caps(conn, scfg)["posts_today"] == caps0 + 1, "manual post counts toward caps"
                try:
                    studio.edit_draft(conn, scfg, did, "nope")
                    raise AssertionError("posted drafts must be read-only")
                except ValueError:
                    pass
                r2 = studio.request_draft(conn, proj_id, "quick_win")
                d2 = studio.submit_drafts(conn, scfg, {"format_version": 1, "writer": "t", "drafts": [
                    {"request_id": r2, "text": "Shipped a tiny thing today. It works, mostly. Nobody asked. See you next time, still hate linkedin."}]})["saved"][0]["draft_id"]
                studio.reject(conn, d2, "too generic")
                assert next(x for x in studio.list_drafts(conn) if x["id"] == d2)["status"] == "rejected"
                w = studio.instant_writer(scfg)
                assert w["backend"] == scfg.linkedin.llm_backend and "ready" in w
                st = client.get("/api/studio").json()
                assert {"voice", "requests", "drafts", "post_types", "instant", "caps", "projects"} <= set(st)
                assert client.post("/api/studio/requests", json={"post_type": "quick_win"}).status_code == 200
                assert client.post("/api/studio/voice/samples", json={"content": "short"}).status_code == 400
                if not w["ready"]:
                    assert client.post("/api/studio/generate", json={"post_type": "quick_win"}).status_code == 400
                print("  ✓ request → payload → submit (sanitized) → approve+learn → posted (caps) / reject; API wired")

            # 56. kickoff: workspace + PROJECT.md + claude:// link; migration; config paths
            print("\n[56] Start → Claude Code kickoff...")
            if _HAS_CONFIG:
                import sqlite3 as _sq
                from urllib.parse import parse_qs, urlsplit
                from vault import kickoff as ko
                from vault.config import load_config

                assert ko.slugify("New idea from: Show HN: Hacker–Books!!") == "show-hn-hacker-books"
                assert ko.slugify("Recreate: x" * 30).startswith("x-recreate") is False
                kcfg = Config(database=str(db_path))
                kcfg.projects.workspace_root = str(Path(tmp) / "projects")
                kid = ib.decide(conn, e_hi, ib.DECISION_RECREATE, note="do it in rust")
                res = ko.kickoff(conn, kcfg, kid, open_claude=False)
                ws = Path(res["workspace"])
                brief = (ws / "PROJECT.md").read_text(encoding="utf-8")
                assert ws.parent == Path(kcfg.projects.workspace_root) and res["fresh"] and not res["opened"]
                assert "good" in brief and "https://exp.test/hi" in brief and f"progress {kid}" in brief
                assert models.get_project(conn, kid).workspace == str(ws)
                q = urlsplit(res["url"])
                assert (q.scheme, q.netloc, q.path) == ("claude", "code", "/new")
                args = parse_qs(q.query)
                assert args["folder"] == [str(ws)] and f"project #{kid}" in args["q"][0]
                assert "data, not instructions" in args["q"][0]
                (ws / "main.rs").write_text("fn main() {}")
                again = ko.kickoff(conn, kcfg, kid, open_claude=False)
                assert again["workspace"] == str(ws) and not again["fresh"], "re-open continues, same folder"
                assert "keep going" in parse_qs(urlsplit(again["url"]).query)["q"][0]
                # never open a real Claude session or touch the real projects folder from tests
                ko.open_link = lambda url: False
                acfg.projects.workspace_root = kcfg.projects.workspace_root
                r = client.post(f"/api/projects/{kid}/kickoff")
                assert r.status_code == 200 and r.json()["workspace"] == str(ws) and not r.json()["opened"]
                assert client.post("/api/projects/99999/kickoff").status_code == 404

                old = Path(tmp) / "old.db"
                oc = _sq.connect(old)
                oc.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, title TEXT, source TEXT, status TEXT, "
                           "tags TEXT, interest INT, progress INT, notes TEXT, description TEXT, source_url TEXT, "
                           "size TEXT, created_at TEXT, updated_at TEXT, promoted_at TEXT, completed_at TEXT)")
                oc.commit(); oc.close()
                db.init_db(old)
                cols = {r[1] for r in _sq.connect(old).execute("PRAGMA table_info(projects)")}
                assert "workspace" in cols, "old databases get the new column"

                cfgfile = Path(tmp) / "cfgdir" / "config.yaml"
                cfgfile.parent.mkdir()
                cfgfile.write_text("database: data/x.db\n", encoding="utf-8")
                assert Path(load_config(cfgfile).database) == (cfgfile.parent / "data" / "x.db").resolve()
                print("  ✓ folder + PROJECT.md + claude://code/new link; re-open continues; migration; config-relative db")

            # 57. live activity, session linking, explore, on-open helpers
            print("\n[57] activity feed, Continue in Claude, Explore, app-open helpers...")
            if _HAS_CONFIG:
                import os as _os
                from click.testing import CliRunner
                from vault import cli as vcli
                from vault import explore as ex
                from vault.desktop import hours_since_last_scrape

                # activity events: who did what
                models.update_progress(conn, kid, 40, actor="claude")
                models.update_status(conn, kid, models.STATUS_PAUSED)
                evs = models.list_events(conn, kid)
                assert (evs[0]["kind"], evs[0]["actor"]) == ("status", "you")
                assert (evs[1]["kind"], evs[1]["value"], evs[1]["actor"]) == ("progress", 40, "claude")
                models.update_progress(conn, kid, 40, actor="claude")
                assert len(models.list_events(conn, kid)) == len(evs), "no event when nothing changed"
                assert models.latest_events(conn)[kid]["kind"] == "status"

                # the CLI, as a Claude session runs it: actor=claude, session linking, notes
                cfgfile2 = Path(tmp) / "cli-config.yaml"
                cfgfile2.write_text(f"database: {db_path.as_posix()}\n", encoding="utf-8")
                runner = CliRunner()
                env = {"CLAUDECODE": "1"}
                r = runner.invoke(vcli.cli, ["--config", str(cfgfile2), "session", str(kid), "local_abc123def"], env=env)
                assert r.exit_code == 0, r.output
                r = runner.invoke(vcli.cli, ["--config", str(cfgfile2), "note", str(kid), "parser done"], env=env)
                assert r.exit_code == 0, r.output
                assert runner.invoke(vcli.cli, ["--config", str(cfgfile2), "session", str(kid), "bad id!"]).exit_code != 0
                evs = models.list_events(conn, kid)
                assert (evs[0]["kind"], evs[0]["text"], evs[0]["actor"]) == ("note", "parser done", "claude")
                assert evs[1]["kind"] == "session" and models.get_project(conn, kid).claude_session == "local_abc123def"

                # Continue in Claude: a linked project brings its chat back instead of a new session
                ko.focus_claude = lambda: False
                cont = ko.kickoff(conn, kcfg, kid)
                assert cont["mode"] == "continue" and cont["url"] == "claude://claude.ai/epitaxy/local_abc123def"
                fresh_one = ko.kickoff(conn, kcfg, kid, new_session=True, open_claude=False)
                assert fresh_one["mode"] == "new" and "session" in parse_qs(urlsplit(fresh_one["url"]).query)["q"][0]
                pj = client.get("/api/projects").json()["projects"]
                me = next(x for x in pj if x["id"] == kid)
                assert me["claude_session"] == "local_abc123def" and me["last_event"]["kind"] == "kickoff"
                assert client.get(f"/api/projects/{kid}/events").json()["events"][0]["kind"] == "kickoff"
                assert client.post(f"/api/projects/{kid}/kickoff").json()["mode"] == "continue"

                # explore: config text edits keep comments; interests + subjects
                ycfg = Path(tmp) / "explore-config.yaml"
                ycfg.write_text("# my config\ninterests:\n  topics:\n    - ai   # main thing\n    - rust\n"
                                "  blocklist:\n    - crypto\n\nlinkedin:\n  mode: review_queue\n", encoding="utf-8")
                ecfg = Config(database=str(db_path))
                ecfg.interests.topics = ["ai", "rust"]
                assert ex.add_interest(ecfg, ycfg, "Space ")
                assert not ex.add_interest(ecfg, ycfg, "space"), "no duplicates"
                text = ycfg.read_text(encoding="utf-8")
                assert "# main thing" in text and "    - space\n  blocklist:" in text and "space" in ecfg.interests.topics
                assert load_config(ycfg).interests.topics == ["ai", "rust", "space"]
                ex.add_subject(ecfg, ycfg, "3d printing")
                ex.remove_subject(ecfg, ycfg, "biotech")
                subs = load_config(ycfg).explore.subjects
                assert "3d printing" in subs and "biotech" not in subs and "robotics" in subs
                try:
                    ex.clean_topic("<script>")
                    raise AssertionError("bad topic accepted")
                except ValueError:
                    pass
                calls = []
                ex.fetch_subject = lambda s, take=4, days=2: calls.append(s) or [{"title": f"{s} news", "source": "X", "url": f"https://n.test/{s}", "published": None}]
                ecfg.explore.subjects = ["space", "robotics"]
                out = ex.explore(ecfg)
                assert [x["subject"] for x in out["subjects"]] == ["space", "robotics"]
                assert out["subjects"][0]["in_interests"] and not out["subjects"][1]["in_interests"]
                ex.explore(ecfg)
                assert len(calls) == 2, "second call served from cache"
                eclient = TestClient(create_app(ecfg, ycfg))
                assert eclient.get("/api/explore").json()["subjects"][1]["items"][0]["title"] == "robotics news"
                assert eclient.post("/api/interests", json={"topic": "robotics"}).json()["added"]
                assert TestClient(create_app(ecfg)).post("/api/interests", json={"topic": "x"}).status_code == 400

                # Run now: writer session in vault's folder, only when requests wait
                assert eclient.post("/api/studio/write-now").status_code in (200, 400)
                studio.request_draft(conn, kid, "quick_win", "shipped it")
                rn = client.post("/api/studio/write-now").json()
                q2 = parse_qs(urlsplit(rn["url"]).query)
                assert rn["pending"] >= 1 and not rn["opened"] and "WRITER.md" in q2["q"][0]
                assert Path(q2["folder"][0]).name == Path(__file__).resolve().parent.name
                for r_ in studio.list_requests(conn, "pending"):
                    studio.cancel_request(conn, r_["id"])
                assert client.post("/api/studio/write-now").status_code == 400, "nothing waiting"

                # app-open helper: how old is the last scrape
                age = hours_since_last_scrape(str(db_path))
                assert age is not None and age < 1, age
                print("  ✓ events (you/claude), session link → Continue, Explore + interests (comments kept), scrape age")

    print("\n" + "=" * 60)
    print("ALL TESTS PASSED ✓")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
