import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["HARNESS_STATE_DIR"] = tempfile.mkdtemp()
spec = importlib.util.spec_from_file_location("harness", os.path.join(HERE, "..", "bin", "harness.py"))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


def run(fn, ev):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(ev)
    out = buf.getvalue().strip()
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def jload(path):
    with open(path) as fh:
        return json.load(fh)


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        for rel in ("src/auth/login_service.py", "src/billing/invoice.py", "package.json", "README.md"):
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write('{"scripts":{"test":"x"}}' if rel == "package.json" else "x")
        self.ev = {"cwd": self.root, "session_id": "s-" + os.path.basename(self.root)}

    def prompt(self, text):
        return run(h.cmd_prompt, dict(self.ev, prompt=text))

    def test_session_emits_protocol_and_map_within_budget(self):
        out = run(h.cmd_session, self.ev)
        self.assertIn("PROTOCOL", out)
        self.assertIn("stack: node", out)
        self.assertLess(len(out), len(h.PROTOCOL) + h.MAP_BUDGET + 10)

    def test_ambiguous_turkish_prompt_triggers_clarify(self):
        run(h.cmd_session, self.ev)
        self.assertIn("CLARIFY FIRST", self.prompt("bunu düzelt"))

    def test_ambiguous_english_prompt_triggers_clarify(self):
        run(h.cmd_session, self.ev)
        self.assertIn("CLARIFY FIRST", self.prompt("make it better"))

    def test_specific_prompt_is_not_interrupted(self):
        run(h.cmd_session, self.ev)
        out = self.prompt("src/auth/login_service.py içindeki validate_token fonksiyonuna süre kontrolü ekle")
        self.assertNotIn("CLARIFY", out)

    def test_relevant_files_found_from_prompt_words(self):
        run(h.cmd_session, self.ev)
        self.assertIn("src/billing/invoice.py", self.prompt("invoice hesaplamasında KDV oranını yüzde yirmiye çıkar lütfen"))

    def test_ack_and_slash_cost_nothing(self):
        run(h.cmd_session, self.ev)
        for p in ("evet", "ok", "devam et", "evet devam et", "yes, go ahead", "/help", "2"):
            self.assertEqual(self.prompt(p), "")

    def test_delta_reported_once(self):
        run(h.cmd_session, self.ev)
        with open(os.path.join(self.root, "src/new_module.py"), "w") as fh:
            fh.write("y")
        specific = "README.md dosyasına kurulum adımlarını anlatan bir bölüm ekle"
        self.assertIn("new: src/new_module.py", self.prompt(specific))
        self.assertNotIn("delta", self.prompt(specific))

    def test_map_sent_when_session_hook_missed(self):
        self.assertIn("PROJECT MAP", self.prompt("README.md dosyasına kurulum adımlarını anlatan bir bölüm ekle"))

    def test_sync_is_idempotent(self):
        with redirect_stdout(io.StringIO()):
            h.cmd_sync(self.root)
            h.cmd_sync(self.root)
        with open(os.path.join(self.root, "AGENTS.md")) as fh:
            body = fh.read()
        self.assertEqual(body.count("harness-worker:start"), 1)

    def big_repo(self):
        for mod, n in (("api", 55), ("core", 12), ("web/pages", 30), ("web/widgets", 30)):
            os.makedirs(os.path.join(self.root, mod), exist_ok=True)
            for i in range(n):
                with open(os.path.join(self.root, mod, "f%02d.py" % i), "w") as fh:
                    fh.write("# handles thing number %d\ndef handler_%d():\n    pass\n" % (i, i))

    def docs(self, **kw):
        with redirect_stdout(io.StringIO()):
            return h.cmd_docs(self.root, **kw)

    def test_small_repo_gets_single_part(self):
        self.assertEqual(self.docs(check=True), 1)
        self.docs()
        names = sorted(os.listdir(os.path.join(self.root, h.DOCS_DIR)))
        self.assertEqual(names, [".manifest.json", "INDEX.md", "overview.md"])
        self.assertEqual(self.docs(check=True), 0)

    def test_large_repo_is_split_and_parts_stay_in_budget(self):
        self.big_repo()
        self.docs()
        ddir = os.path.join(self.root, h.DOCS_DIR)
        names = set(os.listdir(ddir))
        self.assertTrue({"api-1.md", "api-2.md", "core.md", "web-pages.md", "web-widgets.md"} <= names)
        for n in names - {".manifest.json", "INDEX.md"}:
            with open(os.path.join(ddir, n)) as fh:
                self.assertLess(len(fh.read()), h.PART_BUDGET + 600)
        with open(os.path.join(ddir, "core.md")) as fh:
            self.assertIn("`handler_3`", fh.read())

    def test_only_stale_parts_rewritten_and_notes_survive(self):
        self.big_repo()
        self.docs()
        ddir = os.path.join(self.root, h.DOCS_DIR)
        with open(os.path.join(ddir, "core.md"), "a") as fh:
            fh.write("\nKEEP-ME: core must stay dependency free\n")
        before = os.path.getmtime(os.path.join(ddir, "web-pages.md"))
        with open(os.path.join(self.root, "core", "added.py"), "w") as fh:
            fh.write("def brand_new():\n    pass\n")
        buf = io.StringIO()
        with redirect_stdout(buf):
            h.cmd_docs(self.root)
        self.assertIn("wrote core", buf.getvalue())
        self.assertNotIn("wrote web/pages", buf.getvalue())
        self.assertEqual(before, os.path.getmtime(os.path.join(ddir, "web-pages.md")))
        with open(os.path.join(ddir, "core.md")) as fh:
            body = fh.read()
        self.assertIn("KEEP-ME", body)
        self.assertIn("brand_new", body)

    def test_missing_readme_created_existing_never_overwritten(self):
        self.docs()
        with open(os.path.join(self.root, "README.md")) as fh:
            self.assertEqual(fh.read(), "x")
        os.remove(os.path.join(self.root, "README.md"))
        self.docs()
        with open(os.path.join(self.root, "README.md")) as fh:
            self.assertIn("INDEX.md", fh.read())

    def test_hook_reports_gap_then_points_to_parts(self):
        self.assertIn("undocumented or stale", run(h.cmd_session, self.ev))
        self.docs()
        self.assertIn("docs/harness/INDEX.md", run(h.cmd_session, self.ev))
        out = self.prompt("invoice hesaplamasında KDV oranını yüzde yirmiye çıkar lütfen")
        self.assertIn("docs: docs/harness/overview.md", out)

    def cli(self, fn, *args, **kw):
        buf = io.StringIO()
        with redirect_stdout(buf):
            fn(self.root, *args, **kw)
        return buf.getvalue()

    def test_alias_makes_foreign_term_find_code(self):
        run(h.cmd_session, self.ev)
        p = "faturadaki yuvarlama sorununu kuruş hassasiyetinde düzelt"
        self.assertIn("CLARIFY", self.prompt(p))
        self.cli(h.cmd_alias, "Fatura", ["invoice"])
        out = self.prompt(p)
        self.assertIn("src/billing/invoice.py", out)
        self.assertNotIn("CLARIFY", out)

    def test_phrase_alias_and_ungrounded_nudge(self):
        run(h.cmd_session, self.ev)
        p = "Hızlı aç penceresinde en çok kullanılan kayıtlar yukarıda çıksın"
        self.assertIn("harness alias", self.prompt(p))
        self.cli(h.cmd_alias, "hızlı aç", ["src/auth/login_service.py"])
        out = self.prompt(p)
        self.assertIn("src/auth/login_service.py", out)
        self.assertNotIn("harness alias", out)

    def test_short_word_does_not_match_inside_another(self):
        run(h.cmd_session, self.ev)
        self.assertNotIn("package.json", self.prompt("son eklenen kayıtlar listenin en üstünde görünsün istiyorum"))

    def test_decision_is_recalled_instead_of_asking_again(self):
        run(h.cmd_session, self.ev)
        self.assertIn("CLARIFY", self.prompt("performansı iyileştir"))
        self.cli(h.cmd_remember, "Performans = invoice üretiminin p95 süresi, hedef 200 ms")
        out = self.prompt("performansı iyileştir")
        self.assertIn("decisions on record: Performans = invoice", out)
        self.assertNotIn("CLARIFY FIRST", out)
        self.assertNotIn("decisions on record", self.prompt(
            "src/auth/login_service.py içindeki validate_token fonksiyonuna süre kontrolü ekle"))

    def test_stale_memory_not_injected_and_pruned_only_on_request(self):
        run(h.cmd_session, self.ev)
        self.cli(h.cmd_remember, "Kupon indirimi src/billing/invoice.py içinde hesaplanır")
        self.assertIn("decisions on record", self.prompt("kupon indirimi yanlış"))
        os.remove(os.path.join(self.root, "src/billing/invoice.py"))
        self.assertNotIn("decisions on record", self.prompt("kupon indirimi yanlış"))
        self.assertEqual(len(h.load_memory(self.root)), 1)  # still on disk
        self.assertIn("1 stale", self.cli(h.cmd_memory))
        self.assertIn("pruned 1 stale", self.cli(h.cmd_memory, prune=True))
        self.assertEqual(h.load_memory(self.root), [])

    def test_memory_dedupes_merges_and_forgets(self):
        self.cli(h.cmd_remember, "Testler vitest ile yazılır")
        self.cli(h.cmd_remember, "Testler  vitest ile yazılır")
        self.cli(h.cmd_alias, "fatura", ["invoice"])
        self.cli(h.cmd_alias, "fatura", ["billing"])
        mem = h.load_memory(self.root)
        self.assertEqual(len(mem), 2)
        alias = [e for e in mem if e["type"] == "alias"][0]
        self.assertEqual(alias["targets"], ["billing", "invoice"])
        self.cli(h.cmd_forget, alias["id"])
        self.assertEqual(len(h.load_memory(self.root)), 1)

    def test_memory_file_does_not_pollute_index_or_delta(self):
        run(h.cmd_session, self.ev)
        self.cli(h.cmd_remember, "Testler vitest ile yazılır")
        self.assertNotIn("delta", self.prompt("README.md dosyasına kurulum adımlarını anlatan bir bölüm ekle"))

    def raw_prompt(self, text):
        buf = io.StringIO()
        with redirect_stdout(buf):
            h.cmd_prompt(dict(self.ev, prompt=text))
        return json.loads(buf.getvalue()) if buf.getvalue().strip() else {}

    def stop(self):
        with redirect_stdout(io.StringIO()):
            h.cmd_stop(self.ev)

    def write(self, rel, text):
        p = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def test_strict_mode_blocks_locally_in_user_language_and_can_be_forced(self):
        run(h.cmd_session, self.ev)
        self.cli(h.cmd_config, ["strict", "on"])
        out = self.raw_prompt("bunu düzelt")
        self.assertEqual(out["decision"], "block")
        self.assertIn("istek gönderilmedi", out["reason"])
        self.assertIn("src/", out["reason"])
        self.assertIn("not sent", self.raw_prompt("make it better")["reason"])
        forced = self.raw_prompt("bunu düzelt !!")
        self.assertNotIn("decision", forced)
        self.assertNotIn("CLARIFY", json.dumps(forced))
        clear = self.raw_prompt("src/auth/login_service.py içindeki validate_token fonksiyonuna süre kontrolü ekle")
        self.assertNotIn("decision", clear)

    def test_threshold_is_configurable_per_project(self):
        run(h.cmd_session, self.ev)
        self.assertIn("CLARIFY", self.prompt("performansı iyileştir"))
        self.cli(h.cmd_config, ["threshold", "9"])
        self.assertNotIn("CLARIFY", self.prompt("performansı iyileştir"))

    def test_impact_lists_tests_and_dependents(self):
        self.write("src/billing/invoice.py", "def total():\n    pass\n")
        self.write("src/billing/report.py", "from billing.invoice import total\n")
        self.write("src/api/handlers.py", "import billing.invoice\n")
        self.write("tests/test_invoice.py", "from billing import invoice\n")
        run(h.cmd_session, self.ev)
        out = self.prompt("invoice hesaplamasında KDV oranını yüzde yirmiye çıkar lütfen")
        line = [l for l in out.splitlines() if l.startswith("impact:")][0]
        self.assertIn("tests/test_invoice.py", out)  # already listed as relevant, not repeated
        self.assertIn("src/billing/report.py", line)
        self.assertIn("src/api/handlers.py", line)
        self.assertNotIn("login_service", line)

    def test_stop_absorbs_own_edits_and_refreshes_docs(self):
        self.docs()
        run(h.cmd_session, self.ev)
        specific = "README.md dosyasına kurulum adımlarını anlatan bir bölüm ekle"
        self.prompt(specific)
        self.write("src/billing/refund.py", "def refund_order():\n    pass\n")  # the turn's own edit
        self.stop()
        self.assertNotIn("delta", self.prompt(specific))
        with open(os.path.join(self.root, h.DOCS_DIR, "overview.md")) as fh:
            self.assertIn("refund_order", fh.read())

    def test_stop_does_not_create_docs_uninvited(self):
        run(h.cmd_session, self.ev)
        self.prompt("README.md dosyasına kurulum adımlarını anlatan bir bölüm ekle")
        self.stop()
        self.assertFalse(os.path.exists(os.path.join(self.root, h.DOCS_DIR)))

    def test_handoff_reaches_the_next_session_only(self):
        run(h.cmd_session, self.ev)
        self.prompt("src/billing/invoice.py içine iade desteği ekle, tutar negatif olamaz")
        self.write("src/billing/refund.py", "x")
        self.stop()
        resumed = run(h.cmd_session, dict(self.ev, source="resume"))
        self.assertNotIn("previous session", resumed)
        fresh = run(h.cmd_session, dict(self.ev, session_id="another", source="startup"))
        self.assertIn("previous session", fresh)
        self.assertIn("src/billing/refund.py", fresh)
        self.assertIn("iade desteği", fresh)

    def test_stats_reports_verdicts_and_alias_candidates(self):
        run(h.cmd_session, self.ev)
        self.prompt("ödeme ekranında bir şeyler ters gidiyor")
        self.prompt("ödeme adımında zaman aşımı olunca kullanıcıya anlaşılır hata göster")
        self.prompt("src/auth/login_service.py içindeki validate_token fonksiyonuna süre kontrolü ekle")
        out = self.cli(h.cmd_stats)
        self.assertIn("3 prompts evaluated", out)
        self.assertIn("clarify", out)
        self.assertIn("odeme×2", out)

    def as_host(self, host, fn, ev):
        """Run a hook the way `--host <host>` does; returns (stdout, stderr, exit code)."""
        out, err = io.StringIO(), io.StringIO()
        h.HOST, old_err = host, sys.stderr
        sys.stderr = err
        try:
            with redirect_stdout(out):
                code = fn(h.host_event(dict(ev)))
        finally:
            h.HOST, sys.stderr = "claude", old_err
        return out.getvalue().strip(), err.getvalue(), code or 0

    def test_cursor_gets_map_at_session_start_and_blocks_only_in_strict_mode(self):
        ev = {"conversation_id": "c-" + os.path.basename(self.root), "workspace_roots": [self.root]}
        out, _, _ = self.as_host("cursor", h.cmd_session, ev)
        ctx = json.loads(out)["additional_context"]
        self.assertIn("PROTOCOL", ctx)
        self.assertIn("src/", ctx)
        # Cursor's beforeSubmitPrompt cannot add context: stay silent instead of printing unknown JSON
        self.assertEqual(self.as_host("cursor", h.cmd_prompt, dict(ev, prompt="bunu düzelt"))[0], "")
        self.cli(h.cmd_config, ["strict", "on"])
        out, _, code = self.as_host("cursor", h.cmd_prompt, dict(ev, prompt="bunu düzelt"))
        self.assertEqual(code, 0)
        self.assertIs(json.loads(out)["continue"], False)
        self.assertIn("istek gönderilmedi", json.loads(out)["user_message"])

    def test_kiro_gets_plain_text_under_its_limit_and_blocks_by_exit_code(self):
        for i in range(300):  # a project large enough to fill the map budget
            p = os.path.join(self.root, "pkg%02d" % (i % 30), "module_with_a_long_name_%d.py" % i)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").close()
        out, _, _ = self.as_host("kiro", h.cmd_session, self.ev)
        self.assertTrue(out.startswith("[harness-worker] PROTOCOL"))
        self.assertLessEqual(len(out), 3000)
        os.environ["USER_PROMPT"] = "bunu düzelt"  # Kiro passes the prompt in the environment
        try:
            out, _, code = self.as_host("kiro", h.cmd_prompt, self.ev)
            self.assertIn("CLARIFY", out)
            self.assertEqual(code, 0)
            self.cli(h.cmd_config, ["strict", "on"])
            out, err, code = self.as_host("kiro", h.cmd_prompt, self.ev)
            self.assertEqual((out, code), ("", 2))
            self.assertIn("istek gönderilmedi", err)
        finally:
            del os.environ["USER_PROMPT"]

    def test_install_keeps_foreign_hooks_is_idempotent_and_uninstalls_cleanly(self):
        cur = os.path.join(self.root, ".cursor", "hooks.json")
        os.makedirs(os.path.dirname(cur))
        with open(cur, "w") as fh:
            json.dump({"version": 1, "hooks": {"stop": [{"command": "./mine.sh"}]}}, fh)
        for _ in range(2):
            self.cli(lambda root: h.cmd_install("cursor", root))
        data = jload(cur)
        self.assertEqual(len(data["hooks"]["stop"]), 2)
        self.assertEqual(data["hooks"]["stop"][0], {"command": "./mine.sh"})
        self.assertIn("prompt --host cursor", data["hooks"]["beforeSubmitPrompt"][0]["command"])
        self.cli(lambda root: h.cmd_install("cursor", root, remove=True))
        self.assertEqual(jload(cur)["hooks"], {"stop": [{"command": "./mine.sh"}]})

        self.cli(lambda root: h.cmd_install("kiro", root))
        kiro = jload(os.path.join(self.root, ".kiro", "hooks", "harness-worker.json"))
        self.assertEqual([x["trigger"] for x in kiro["hooks"]], ["SessionStart", "UserPromptSubmit", "Stop"])

        cl = os.path.join(self.root, ".claude", "settings.json")
        os.makedirs(os.path.dirname(cl))
        with open(cl, "w") as fh:
            json.dump({"permissions": {"allow": ["Bash(ls:*)"]}}, fh)
        for _ in range(2):
            self.cli(lambda root: h.cmd_install("claude", root))
        data = jload(cl)
        self.assertEqual(data["permissions"], {"allow": ["Bash(ls:*)"]})
        self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 1)
        self.assertNotIn("--host", data["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"])
        self.assertEqual(data["hooks"]["PreToolUse"][0]["matcher"], h.GUARD_MATCHER)
        self.assertIn(" substart", data["hooks"]["SubagentStart"][0]["hooks"][0]["command"])
        self.cli(lambda root: h.cmd_install("claude", root, remove=True))
        self.assertEqual(jload(cl), {"permissions": {"allow": ["Bash(ls:*)"]}, "hooks": {}})
        agent = jload(os.path.join(self.root, ".kiro", "agents", "harness-reviewer.json"))
        self.assertEqual(agent["tools"], ["read", "shell"])
        self.assertIn(h.CLI + " brief reviewer", agent["prompt"])
        self.cli(lambda root: h.cmd_install("kiro", root, remove=True))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".kiro", "agents", "harness-reviewer.json")))

    def test_install_refuses_to_rewrite_a_broken_config(self):
        cur = os.path.join(self.root, ".cursor", "hooks.json")
        os.makedirs(os.path.dirname(cur))
        with open(cur, "w") as fh:
            fh.write("{ not json")
        old, sys.stderr = sys.stderr, io.StringIO()
        try:
            code = h.cmd_install("cursor", self.root)
        finally:
            sys.stderr = old
        self.assertEqual(code, 1)
        with open(cur) as fh:
            self.assertEqual(fh.read(), "{ not json")


    def guard(self, agent, rel):
        buf = io.StringIO()
        ev = dict(self.ev, tool_name="Edit", tool_input={"file_path": os.path.join(self.root, rel)})
        if agent:
            ev["agent_type"] = agent
        with redirect_stdout(buf):
            h.cmd_guard(ev)
        out = buf.getvalue().strip()
        return json.loads(out)["hookSpecificOutput"] if out else {}

    def test_guard_keeps_each_role_in_its_lane_and_leaves_the_main_agent_alone(self):
        code, doc = "src/billing/invoice.py", "docs/guide.md"
        self.assertEqual(self.guard(None, code), {})                       # main agent
        self.assertEqual(self.guard("Explore", code), {})                  # an agent with no role
        self.assertEqual(self.guard("harness-worker:implementer", code), {})
        denied = self.guard("harness-worker:reviewer", code)
        self.assertEqual(denied["permissionDecision"], "deny")
        self.assertIn("read-only", denied["permissionDecisionReason"])
        self.assertEqual(self.guard("harness-worker:doc-writer", doc), {})
        self.assertEqual(self.guard("harness-worker:doc-writer", "README.md"), {})
        self.assertEqual(self.guard("harness-worker:doc-writer", code)["permissionDecision"], "deny")
        # a file outside the project is not the harness's to judge
        self.assertEqual(self.guard("harness-worker:reviewer", "../elsewhere/notes.txt"), {})

    def test_custom_lanes_are_enforced_and_overlaps_reported(self):
        self.cli(h.cmd_lane, ["auth", "src/auth"])
        self.cli(h.cmd_lane, ["billing", "src/billing/**", "src/auth/login_*.py"])
        self.assertEqual(self.guard("auth", "src/auth/login_service.py"), {})
        self.assertEqual(self.guard("auth", "src/billing/invoice.py")["permissionDecision"], "deny")
        self.assertEqual(self.guard("billing", "src/billing/deep/new_file.py"), {})
        out = self.cli(h.cmd_lane, [])
        self.assertIn("overlap     auth / billing: 1 file(s), e.g. src/auth/login_service.py", out)
        self.cli(h.cmd_lane, ["reviewer", "tests/**"])                     # override a built-in
        self.assertEqual(self.guard("harness-worker:reviewer", "tests/test_x.py"), {})
        self.cli(h.cmd_lane, ["reviewer", "--clear"])
        self.assertEqual(self.guard("harness-worker:reviewer", "tests/test_x.py")["permissionDecision"], "deny")
        self.cli(h.cmd_lane, ["auth", "--none"])
        self.assertEqual(self.guard("auth", "src/auth/login_service.py")["permissionDecision"], "deny")
        # lanes live in the same file as the settings and do not disturb them
        self.cli(h.cmd_config, ["strict", "on"])
        self.assertTrue(h.config(self.root)["strict"])
        self.assertIn("billing", h.roles(self.root))

    def test_brief_gives_each_role_what_it_needs_within_budget(self):
        with open(os.path.join(self.root, "src/billing/invoice.py"), "w") as fh:
            fh.write("def total():\n    return 1\n")
        for rel, body in (("src/orders/checkout.py", "from src.billing.invoice import total\n"),
                          ("tests/test_invoice.py", "from src.billing.invoice import total\n")):
            p = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(body)
        self.cli(h.cmd_remember, "invoice totals are rounded half-even", ["invoice"])
        task = "fix rounding in the invoice total"
        impl = h.build_brief(self.root, "implementer", task)
        self.assertIn("src/billing/invoice.py", impl)
        self.assertIn("used by src/orders/checkout.py", impl)
        self.assertIn("rounded half-even", impl)
        self.assertNotIn("PROJECT MAP", impl)
        self.assertIn("PROJECT MAP", h.build_brief(self.root, "planner", task))
        self.assertIn("read-only", h.build_brief(self.root, "reviewer", task))
        self.assertIn("undocumented or stale", h.build_brief(self.root, "doc-writer", task))
        self.cli(h.cmd_lane, ["billing", "src/billing/**"])
        own = h.build_brief(self.root, "billing", task)
        self.assertIn("may edit: src/billing/**", own)
        self.assertIn("outside your lane", own)
        for role in h.roles(self.root):
            self.assertLessEqual(len(h.build_brief(self.root, role, task)), h.BRIEF_BUDGET)
        self.assertIn("role: reviewer", self.cli(h.cmd_brief, "harness-worker:reviewer", task))

    def test_reviewer_brief_lists_uncommitted_changes_and_what_to_check(self):
        import subprocess
        git = lambda *a: subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@t") + a,
                                        cwd=self.root, capture_output=True)
        p = os.path.join(self.root, "tests/test_invoice.py")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write("x")
        git("init", "-q"), git("add", "-A"), git("commit", "-qm", "init")
        with open(os.path.join(self.root, "src/billing/invoice.py"), "w") as fh:
            fh.write("changed")
        out = h.build_brief(self.root, "reviewer", "review the invoice change")
        self.assertIn("changed (uncommitted): src/billing/invoice.py", out)
        self.assertIn("check: invoice.py → tests tests/test_invoice.py", out)

    def test_agent_launch_hands_its_task_to_the_brief_of_the_new_agent(self):
        launch = lambda kind, task: h.cmd_guard(dict(
            self.ev, tool_name="Agent", tool_input={"subagent_type": kind, "prompt": task}))
        launch("harness-worker:implementer", "change the invoice total")
        launch("harness-worker:implementer", "change the login service")
        launch("Explore", "look around")
        start = lambda kind: run(h.cmd_substart, dict(self.ev, agent_type=kind))
        first, second = start("harness-worker:implementer"), start("harness-worker:implementer")
        self.assertIn("src/billing/invoice.py", first)       # tasks are matched in launch order
        self.assertNotIn("login_service", first)
        self.assertIn("src/auth/login_service.py", second)
        self.assertIn("role: implementer", start("harness-worker:implementer"))  # no task: still a brief
        self.assertEqual(start("Explore"), "")               # agents without a role get nothing
        self.assertEqual(h.load(h.briefs_path(self.root)), {})

    def test_shipped_agents_match_the_built_in_roles(self):
        agents = h.role_agents()
        self.assertEqual(sorted(agents), sorted(h.BUILTIN_ROLES))
        for role, (desc, tools, prompt) in agents.items():
            self.assertTrue(desc)
            self.assertIn("harness brief %s" % role, prompt)
            # a read-only lane and an edit tool would contradict each other
            self.assertEqual("Edit" in tools, bool(h.BUILTIN_ROLES[role]["paths"]), role)

    def test_example_cases_all_hold(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(h.cmd_prove(os.path.join(HERE, "..", "examples", "cases.json")), 0)


if __name__ == "__main__":
    unittest.main()
