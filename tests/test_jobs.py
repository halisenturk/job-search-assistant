"""Offline tests, no network and no keys:  python3 -m unittest discover -s tests"""
import contextlib
import email.message
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent.parent / "skills" / "job-search"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SKILL / "scripts"))
import inbox  # noqa: E402
import jobs  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402
from extract import digest  # noqa: E402
from matching import Rules, clean_url, same_job, similar_title  # noqa: E402

RULES = Rules.from_config({"search": {"location": "Leeds"}, "matching": {
    "aliases": [["Example City Council", "ECC"]], "generic_employers": ["Confidential company"], "places": ["Yorkshire"]}})
LONG = "We are a friendly team. " * 30 + "You need 2 years of experience with SQL. " + "Neutral words about the office building. " * 60


def day(n: int) -> str:
    return (date.today() + timedelta(days=n)).isoformat()


class Matching(unittest.TestCase):
    def test_same_job(self):
        job = lambda c, t: {"company": c, "title": t}  # noqa: E731
        for a, b, want in [
            (job("Acme Ltd", "Data Analyst"), job("ACME", "Data analyst (m/f/d)"), True),
            (job("Acme Digital", "Junior Data Analyst - Leeds"), job("Acme", "Junior data analyst"), True),
            (job("ECC", "Reporting Analyst"), job("Example City Council", "Reporting analyst"), True),
            (job("Confidential company", "Reporting analyst, ECC"), job("Example City Council", "Reporting analyst"), True),
            (job("Acme", "Senior Data Analyst"), job("Acme", "Data Analyst"), False),
            (job("Acme", "IT Support N1"), job("Acme", "IT Support N2"), False),
            (job("Acme", "Data Analyst Finance"), job("Acme", "Data Engineer Marketing"), False),
            (job("Indeed", "Data Analyst"), job("LinkedIn", "Data Analyst"), False),
            (job("", "Data Analyst"), job("", "Data Analyst"), False)]:
            self.assertIs(same_job(a, b, RULES), want, (a, b))
        self.assertTrue(similar_title("Technicien réseaux H/F", "Technicien réseaux", RULES))

    def test_clean_url(self):
        self.assertEqual(clean_url("https://www.linkedin.com/comm/jobs/view/data-analyst-4502508167/?trackingId=x"),
                         "https://www.linkedin.com/jobs/view/4502508167")
        public = "https://choisirleservicepublic.gouv.fr/offre-emploi/"      # the same posting on the site and in an alert mail
        for ref in ("2026-1234567", "ABC_2026-12345", "XYZ_AB012CDE-123456"):
            self.assertEqual(clean_url(f"{public}{ref}/?tracking=1&idOrigine=5"), clean_url(f"{public}data-analyst-hf-reference-{ref}/"))
        self.assertNotEqual(clean_url(public + "2026-1234567/"), clean_url(public + "2026-1234568/"))
        self.assertEqual(clean_url(public + "analyst-post-12345/"), public + "analyst-post-12345")      # a title, not a reference
        self.assertEqual(clean_url("https://uk.indeed.com/rc/clk?from=a&jk=ab12cd34"), "https://uk.indeed.com/viewjob?jk=ab12cd34")
        self.assertEqual(clean_url("https://Jobs.example.org/view/?ref=123&utm_source=mail"), "https://jobs.example.org/view?ref=123")
        self.assertNotEqual(clean_url("https://a.example/job?id=1"), clean_url("https://a.example/job?id=2"))
        self.assertEqual(clean_url("javascript:alert(1)"), "")

    def test_digest_keeps_requirements(self):
        self.assertIn("2 years", digest(LONG))
        self.assertLess(len(digest(LONG)), 2100)
        self.assertEqual(digest("short  text"), "short text")
        self.assertIn("5 ans", digest("Bienvenue chez nous. " * 40 + "Expérience de 5 ans exigée. " + "Texte neutre ici. " * 200))


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JOB_SEARCH_HOME": self.tmp.name + "/data"})
        env.start()
        self.addCleanup(env.stop)
        for k in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JOOBLE_API_KEY", "IMAP_USER", "IMAP_PASSWORD"):
            os.environ.pop(k, None)
        self.run_cmd("init")

    def run_cmd(self, *args, stdin=None, code=0) -> str:
        out, err = io.StringIO(), io.StringIO()
        text = stdin if isinstance(stdin, str) or stdin is None else json.dumps(stdin)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin", io.StringIO(text or "")):
            self.assertEqual(jobs.main([str(a) for a in args]), code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def add(self, *items):
        return self.run_cmd("add", "-", stdin=[{"location": "Leeds", **i} for i in items])

    def score_all(self, **by_title) -> dict:
        got = json.loads(self.run_cmd("queue", "--limit", 50))["postings"]
        self.run_cmd("score", "-", stdin=[{"id": o["id"], "score": by_title.get(o["title"].split()[0].lower(), 70), "reason": "test"} for o in got])
        return {o["title"]: o["id"] for o in got}

    def config(self, old, new):
        p = store.home() / "config.toml"
        self.assertIn(old, p.read_text())
        p.write_text(p.read_text().replace(old, new))

    def test_init_is_private_and_never_overwrites(self):
        p = store.home() / "profile.md"
        p.write_text("mine")
        self.assertIn("nothing changed", self.run_cmd("init"))
        self.assertEqual(p.read_text(), "mine")
        if os.name == "posix":
            self.assertEqual(store.home().stat().st_mode & 0o777, 0o700)
            self.assertTrue(all((store.home() / f).stat().st_mode & 0o077 == 0 for f in (".env", "jobs.db", "config.toml")))

    def test_copies_are_merged_but_real_openings_stay(self):
        self.assertIn("1 copies merged", self.add(
            {"title": "Data Analyst", "company": "Acme Ltd", "url": "https://a.example/1"},
            {"title": "Data analyst (m/f)", "company": "ACME", "url": "https://b.example/9", "description": LONG},
            {"title": "Data Analyst Finance", "company": "Acme", "url": "https://a.example/2"}))
        left = json.loads(self.run_cmd("queue"))["postings"]
        self.assertEqual({o["url"] for o in left}, {"https://b.example/9", "https://a.example/2"})  # the full text wins
        gone = store.connect().execute("SELECT id FROM offers WHERE status='duplicate'").fetchone()[0]
        self.run_cmd("reopen", gone)
        self.add({"title": "Other job", "company": "Else", "url": "https://c.example/1"})
        self.assertEqual(json.loads(self.run_cmd("queue"))["waiting"], 4, "a reopened posting must not be merged again")

    def test_hidden_employer_needs_the_same_text(self):
        text, other = (" ".join(f"{w}{i}" for i in range(150)) for w in ("duty", "task"))
        self.add({"title": "Data Analyst", "company": "", "url": "https://a.example/1", "description": text},
                 {"title": "Data Analyst", "company": "Acme", "url": "https://b.example/1", "description": text + " apply now"},
                 {"title": "Data Analyst", "company": "", "url": "https://c.example/1", "description": other})
        self.assertEqual(json.loads(self.run_cmd("queue"))["waiting"], 2)

    def test_order_deadline_and_score_checks(self):
        self.add({"title": "Alpha job", "company": "One", "url": "https://x.example/1"},
                 {"title": "Beta job", "company": "Leeds University", "url": "https://x.example/2"},
                 {"title": "Gamma job", "company": "Two", "url": "https://x.example/3", "deadline": day(2)},
                 {"title": "Delta job", "company": "Three", "url": "https://x.example/4"},
                 {"title": "Closed job", "company": "Four", "url": "https://x.example/5", "deadline": day(-1)},
                 {"title": "Weak job", "company": "Five", "url": "https://x.example/6"})
        self.score_all(alpha=90, beta=65, gamma=70, delta=50, closed=95, weak=20)
        shown = self.run_cmd("today", "--count", 9)
        order = [w for w in shown.split() if w in ("Alpha", "Beta", "Gamma", "Delta", "Closed", "Weak")]
        self.assertEqual(order, ["Beta", "Gamma", "Alpha", "Delta"])
        oid = store.connect().execute("SELECT id FROM offers LIMIT 1").fetchone()[0]
        bad = [{"id": "nope", "score": 50, "reason": "x"}, {"id": oid, "score": 101, "reason": "x"}, {"id": oid, "score": 50, "reason": ""}, {"id": oid, "score": True, "reason": "x"}]
        self.assertIn("0 scored", self.run_cmd("score", "-", stdin=bad))
        self.assertIn("deadline must look like", self.run_cmd("add", "-", stdin=[{"title": "T", "deadline": "31/01/2027"}], code=1))
        self.assertIn("Not valid JSON", self.run_cmd("add", "-", stdin="{oops", code=1))

    def test_fuller_text_is_scored_again(self):
        item = {"title": "Data Analyst", "company": "Acme", "url": "https://a.example/1", "description": "Teaser"}
        self.add(item)
        self.score_all()
        self.assertEqual(json.loads(self.run_cmd("queue"))["waiting"], 0)
        self.add({**item, "url": item["url"] + "?utm_source=x", "description": LONG})
        self.assertEqual(json.loads(self.run_cmd("queue"))["waiting"], 1)

    def test_application_life(self):
        self.add({"title": "Data Analyst", "company": "Acme", "url": "https://a.example/1"})
        oid = self.score_all()["Data Analyst"]
        self.assertIn(day(-1), self.run_cmd("applied", oid, "--date", day(-8)))
        self.assertIn("Already recorded", self.run_cmd("applied", oid))
        self.add({"title": "Data Analyst Reporting", "company": "Acme", "url": "https://a.example/2"})
        self.score_all()
        shown = self.run_cmd("today")
        self.assertIn("maybe already applied: Acme: Data Analyst", shown)
        self.assertIn("FOLLOW-UP DUE (#1)", shown)
        self.assertIn("followup1", self.run_cmd("followed", 1))
        self.assertNotIn("FOLLOW-UP", self.run_cmd("today").split("\n\n")[0])
        self.run_cmd("followed", 1)
        self.assertIn("no further", self.run_cmd("followed", 1, code=1))
        self.assertIn("interview", self.run_cmd("outcome", 1, "interview", "--note", "call"))
        self.assertIn("Next check", self.run_cmd("followed", 1))
        self.assertIn("--force", self.run_cmd("undo", 1, code=1))
        self.run_cmd("outcome", 1, "rejected")
        self.assertIn("0 due", self.run_cmd("followups"))
        self.run_cmd("undo", 1, "--force")
        self.assertIn("open 2", self.run_cmd("stats"))
        self.assertIn("future", self.run_cmd("applied", oid, "--date", day(1), code=1))

    def test_find_is_careful(self):
        for t in ("Data Analyst", "Office Assistant"):
            self.run_cmd("applied", "--company", "Acme Ltd", "--title", t)
        self.assertTrue(self.run_cmd("find", "ACME", "Data analyst").endswith("\ncertain\n"))
        self.assertIn("NOT certain", self.run_cmd("find", "Acme"))
        self.assertIn("no application found", self.run_cmd("find", "Other", "Data Analyst"))

    def test_collect_reports_what_failed(self):
        self.assertIn("ADZUNA_APP_ID, ADZUNA_APP_KEY missing", self.run_cmd("collect"))
        (store.home() / ".env").write_text("ADZUNA_APP_ID=a\nADZUNA_APP_KEY='secret-key'\n")
        calls = []

        def answer(req, timeout):
            calls.append(req)
            if len(calls) == 2:
                raise OSError("network down")
            return io.BytesIO(json.dumps({"results": [{"redirect_url": f"https://z.example/{len(calls)}", "title": "<b>Data</b> Analyst",
                              "company": {"display_name": f"Firm{len(calls)}"}, "location": {"display_name": "Leeds"}, "created": "2026-12-01T00:00:00Z",
                              "description": "Text"}]}).encode())
        with mock.patch.object(sources.urllib.request, "urlopen", answer), mock.patch.object(sources.time, "sleep"):
            out = self.run_cmd("collect")
        self.assertIn("2 new postings", out)
        self.assertIn("network down", out)
        self.assertNotIn("secret-key", out + self.run_cmd("doctor"))
        self.assertIn("/jobs/gb/search/1?", calls[0])
        self.assertIn("had 1 problems", self.run_cmd("today"))
        self.assertEqual(len(list((store.home() / "backups").glob("jobs-*.db"))), 1)

    def test_mail_is_read_only_and_remembered(self):
        self.assertIn("E-mail reading is off", self.run_cmd("mail", "alerts", code=1))
        self.config('[sources.email]                     # your own job-alert mails, read-only over IMAP\nenabled = false',
                    '[sources.email]\nenabled = true')
        (store.home() / ".env").write_text("IMAP_USER=me@example.org\nIMAP_PASSWORD=pw\n")
        m = email.message.EmailMessage()
        m["From"], m["Subject"], m["Message-ID"], m["Date"] = "Alerts <alert@indeed.com>", "New jobs é", "<1@x>", "Thu, 24 Dec 2026 10:00:00 +0000"
        m.set_content("plain")
        m.add_alternative('<style>x{}</style><p>Hello</p><a href="https://uk.indeed.com/rc/clk?jk=ab12&amp;from=m"><b>Data</b> Analyst</a>', subtype="html")
        box = mock.MagicMock()
        box.search.return_value = ("OK", [b"7"])
        box.fetch.side_effect = lambda n, what: ("OK", [(b"", m.as_bytes())])
        with mock.patch.object(inbox.imaplib, "IMAP4_SSL", return_value=box):
            got = json.loads(self.run_cmd("mail", "alerts"))["mails"]
            self.run_cmd("mail-done", "alerts", "<1@x>")
            again = json.loads(self.run_cmd("mail", "alerts"))["mails"]
        self.assertEqual(got[0]["links"], [{"label": "Data Analyst", "url": "https://uk.indeed.com/viewjob?jk=ab12"}])
        self.assertEqual((got[0]["text"], got[0]["subject"], again), ("Hello Data Analyst", "New jobs é", []))
        self.assertTrue(all(c.kwargs == {"readonly": True} for c in box.select.call_args_list))
        self.assertTrue(all("PEEK" in c.args[1] for c in box.fetch.call_args_list))
        self.assertFalse(box.store.called or box.copy.called or box.expunge.called or box.append.called)

    def test_handover_file_is_removed_only_when_stored(self):
        tmp, other = store.home() / "tmp" / "p.json", store.home() / "keep.json"
        for f in (tmp, other):
            f.write_text(json.dumps([{"title": "Data Analyst", "company": "Acme"}]))
            self.run_cmd("add", f)
        self.assertEqual((tmp.exists(), other.exists()), (False, True))
        tmp.write_text(json.dumps([{"id": "nope", "score": 50, "reason": "x"}]))
        self.run_cmd("score", tmp)
        self.assertTrue(tmp.exists())

    def test_no_configuration_is_explained(self):
        with mock.patch.dict(os.environ, {"JOB_SEARCH_HOME": self.tmp.name + "/none"}):
            self.assertIn("jobs.py init", self.run_cmd("today", code=1))


if __name__ == "__main__":
    unittest.main()
