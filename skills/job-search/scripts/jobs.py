#!/usr/bin/env python3
"""Job search assistant: collect postings, remove copies, keep scores, list today's tasks, track applications.

Standard library only (Python 3.11+). It never applies, sends, logs in to a job site or clicks anything.
Commands:  jobs.py --help
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is needed.")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import inbox  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402
from extract import digest  # noqa: E402
from matching import Rules, clean_url, plain, same_job, same_posting, shingles  # noqa: E402
from store import UserError, in_days, iso_date  # noqa: E402

OPEN = ("sent", "followup1", "followup2")
OUTCOMES = ("interview", "offer", "rejected", "no_reply")
SNIPPET = 300   # characters: below this only a teaser was read
FULL = 600
MAX_TEXT = 12000


def today() -> str:
    return date.today().isoformat()


def rows(con, sql, *args) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args)]


def read_json(name: str) -> list[dict]:
    text = sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except ValueError as e:
        raise UserError(f"Not valid JSON: {e}")
    data = [data] if isinstance(data, dict) else data
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise UserError("Expected a JSON list of objects.")
    return data


def consumed(name: str):
    """A hand-over file from the data folder's tmp/ is removed once it is stored; any other file is left alone."""
    p = Path(name)
    if name != "-" and p.resolve().parent == (store.home() / "tmp").resolve():
        p.unlink()


# ───────── postings ─────────
def add_offer(con, item: dict, source: str = "manual") -> bool:
    """Insert, or refresh a known posting. A fuller text replaces a teaser and puts the posting back in the scoring queue."""
    title = " ".join(str(item.get("title") or "").split())[:200]
    if not title:
        raise UserError(f"A posting has no title: {str(item)[:120]}")
    company, location = (" ".join(str(item.get(k) or "").split())[:160] for k in ("company", "location"))
    url, text = clean_url(str(item.get("url") or "")), str(item.get("description") or "").strip()[:MAX_TEXT]
    deadline, posted = iso_date(item.get("deadline"), "deadline"), str(item.get("date_posted") or "")[:10]
    oid = store.offer_id(url, title, company)
    old = con.execute("SELECT * FROM offers WHERE id=?", (oid,)).fetchone()
    if not old:
        con.execute("INSERT INTO offers (id, source, url, title, company, location, description, date_posted, deadline, found_at,"
                    " last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (oid, item.get("source") or source, url, title, company, location,
                                                                     text, posted, deadline, store.now(), today()))
        return True
    fuller = len(text) > len(old["description"] or "")
    con.execute("UPDATE offers SET last_seen_at=?, deadline=COALESCE(?, deadline), description=? WHERE id=?",
                (today(), deadline, text if fuller else old["description"], oid))
    if fuller and old["status"] in ("open", "low") and (old["scored_len"] or 0) < SNIPPET and len(text) >= FULL:
        con.execute("UPDATE offers SET status='new' WHERE id=?", (oid,))
    return False


def deduplicate(con, rules: Rules) -> int:
    """Copies of one opening → the best record stays (applied, then fullest text, then first found). Postings that look like
    something already applied to are only marked, never hidden: the rule can be wrong and the user decides."""
    active = rows(con, "SELECT * FROM offers WHERE status IN ('new','open','low','applied','skipped') ORDER BY status='applied' DESC,"
                       " status='skipped' DESC, length(COALESCE(description,''))>=? DESC, found_at", FULL)
    kept, n = [], 0
    for o in active:
        sh = shingles(o["description"])
        twin = None if o["status"] == "applied" or o["keep_apart"] else next((k for k, ks in kept if same_posting(k, o, ks, sh, rules)), None)
        if twin:
            con.execute("UPDATE offers SET status='duplicate', duplicate_of=? WHERE id=?", (twin["id"], o["id"]))
            if o["deadline"] and not twin["deadline"]:
                con.execute("UPDATE offers SET deadline=? WHERE id=?", (o["deadline"], twin["id"]))
            n += 1
        else:
            kept.append((o, sh))
    apps = rows(con, "SELECT * FROM applications WHERE COALESCE(title,'')!=''")
    for o, _ in kept:
        if o["status"] in ("new", "open", "low"):
            hit = next((a for a in apps if same_job(o, a, rules)), None)
            con.execute("UPDATE offers SET applied_note=? WHERE id=?",
                        (f"{hit['company']}: {hit['title']}, {hit['sent_at']}" if hit else None, o["id"]))
    con.commit()
    return n


def cmd_collect(a, con, cfg):
    env, names = store.load_env(), sources.enabled(cfg)
    if a.source:
        if a.source not in names:
            raise UserError(f"{a.source} is not enabled in config.toml.")
        names = [a.source]
    if not names:
        raise UserError("No source is enabled. Enable one under [sources] in config.toml, or add postings by hand.")
    if not cfg["search"].get("queries") or not cfg["search"].get("location"):
        raise UserError("config.toml needs [search] queries and location.")
    started, total, issues = store.now(), 0, []
    store.backup(con)
    for name in names:
        run, need = sources.SOURCES[name]
        if missing := [k for k in need if not env[k]]:
            issues.append(f"{name}: {', '.join(missing)} missing in .env")
            continue
        for query, got in run(cfg, env):
            if isinstance(got, Exception):  # one failing query never stops the others, but it is never silent either
                issues.append(f"{name} '{query}': {type(got).__name__} {str(got)[:120]}")
                continue
            new = 0
            for item in got:
                try:
                    new += add_offer(con, item, name)
                except UserError as e:
                    issues.append(f"{name} '{query}': {e}")
            con.commit()  # no write lock while waiting for the network
            total += new
            print(f"  {name} · {query}: {len(got)} found, {new} new")
    copies = deduplicate(con, Rules.from_config(cfg))
    store.finish_run(con, started, total, issues)
    print(f"{total} new postings, {copies} copies merged, {len(issues)} problems")
    for i in issues:
        print(f"  ! {i}")


def cmd_add(a, con, cfg):
    data = read_json(a.file)
    new = sum(add_offer(con, x) for x in data)
    con.commit()
    consumed(a.file)
    copies = deduplicate(con, Rules.from_config(cfg))
    print(f"{len(data)} read, {new} new, {copies} copies merged")


def cmd_queue(a, con, cfg):
    todo = rows(con, "SELECT * FROM offers WHERE status='new' ORDER BY found_at DESC")
    out = [{"id": o["id"], "title": o["title"], "company": o["company"], "location": o["location"], "deadline": o["deadline"],
            "url": o["url"], "full_text": len(o["description"] or "") >= FULL, "text": digest(o["description"])} for o in todo[:a.limit]]
    print(json.dumps({"waiting": len(todo), "postings": out}, ensure_ascii=False, indent=1))


def cmd_score(a, con, cfg):
    minimum, done, bad = cfg["today"]["min_score"], 0, []
    for x in read_json(a.file):
        o = con.execute("SELECT * FROM offers WHERE id=?", (str(x.get("id")),)).fetchone()
        score, reason = x.get("score"), " ".join(str(x.get("reason") or "").split())[:240]
        if not o or type(score) is not int or not 0 <= score <= 100 or not reason:
            bad.append(str(x.get("id")))
            continue
        status = o["status"] if o["status"] not in ("new", "open", "low") else ("open" if score >= minimum else "low")
        con.execute("UPDATE offers SET score=?, reason=?, status=?, scored_len=? WHERE id=?",
                    (score, reason, status, len(o["description"] or ""), o["id"]))
        done += 1
    con.commit()
    if not bad:
        consumed(a.file)
    left = con.execute("SELECT COUNT(*) FROM offers WHERE status='new'").fetchone()[0]
    print(f"{done} scored, {left} still waiting" + (f"; refused (unknown id, score not 0-100 or no reason): {', '.join(bad)}" if bad else ""))


# ───────── today ─────────
def days_left(o: dict) -> int | None:
    return (date.fromisoformat(o["deadline"]) - date.today()).days if o.get("deadline") else None


def ranked(con, cfg) -> list[dict]:
    """Preferred employers with a good score, then good scores, then the middle. Inside a group: closing soon, score, newest.
    Probable repeats go last. Closed deadlines are left out."""
    good, soon = cfg["today"]["good_score"], cfg["today"]["urgent_days"]
    prefer = [plain(p) for p in cfg["ranking"].get("preferred_employers", []) if plain(p).strip()]
    out = []
    for o in rows(con, "SELECT * FROM offers WHERE status='open' AND COALESCE(snoozed_until,'')<=?", today()):
        n = days_left(o)
        if n is not None and n < 0:
            continue
        o["preferred"] = any(p in plain(f"{o['company']} {o['title']}") for p in prefer)
        o["group"] = 3 if o["applied_note"] else 2 if o["score"] < good else 0 if o["preferred"] else 1
        o["urgent"] = n is not None and n <= soon
        out.append(o)
    out.sort(key=lambda o: o["found_at"], reverse=True)
    return sorted(out, key=lambda o: (o["group"], not o["urgent"], -o["score"]))


def due(con, statuses=OPEN) -> list[dict]:
    marks = ",".join("?" * len(statuses))
    return rows(con, f"SELECT * FROM applications WHERE status IN ({marks}) AND next_followup_at<=? ORDER BY next_followup_at, id",
                *statuses, today())


def line_offer(o: dict) -> str:
    n = days_left(o)
    when = "" if n is None else " · closes TODAY" if n == 0 else f" · closes {o['deadline']} ({n} d)"
    extra = (" · preferred" if o.get("preferred") else "") + (f"\n      maybe already applied: {o['applied_note']}" if o["applied_note"] else "")
    return f"[{o['id']}] {o['score'] if o['score'] is not None else '--':>3} {o['title']} @ {o['company'] or 'employer not shown'} · {o['location'] or '?'}{when}{extra}\n      {o['reason'] or 'not scored'}\n      {o['url'] or 'no link'}"


def line_app(p: dict) -> str:
    return f"(#{p['id']}) {p['title'] or 'application'} @ {p['company']} · {p['status']} · sent {p['sent_at']}" + (f" · contact {p['contact']}" if p["contact"] else "")


def cmd_today(a, con, cfg):
    t = cfg["today"]
    talks, offers = due(con, ("interview",)), ranked(con, cfg)
    done = con.execute("SELECT COUNT(*) FROM applications WHERE last_followup_at=? AND status!='interview'", (today(),)).fetchone()[0]
    follow = due(con)[:max(0, t["followups_per_day"] - done)]
    tasks = [("INTERVIEW CHECK", line_app(p)) for p in talks] + [("POSTING", line_offer(o)) for o in offers]
    for p in reversed(follow):  # one or two follow-ups in the middle, so that they never bury new postings
        tasks.insert(min(len(talks) + 2, len(tasks)), ("FOLLOW-UP DUE", line_app(p)))
    count = a.count or t["tasks"]
    for kind, text in tasks[:count]:
        print(f"{kind} {text}")
    if not tasks:
        print("Nothing scored and open. Collect or add postings, then score the queue.")
    waiting = con.execute("SELECT COUNT(*) FROM offers WHERE status='new'").fetchone()[0]
    print(f"\n{max(0, len(tasks) - count)} more tasks · {len(due(con))} follow-ups due in total · {waiting} postings to score")
    last = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if last and (problems := json.loads(last["issues"])):
        print(f"! Last collection ({last['ended_at'][:16]}) had {len(problems)} problems: " + " | ".join(problems[:3]))


def cmd_list(a, con, cfg):
    found = rows(con, "SELECT * FROM offers WHERE status=? ORDER BY score DESC, found_at DESC", a.status)
    need = plain(a.search).split()
    found = [o for o in found if (o["score"] or 0) >= a.min_score and all(w in plain(f"{o['title']} {o['company']} {o['location']}") for w in need)]
    for o in found[:a.limit]:
        print(line_offer(o))
    print(f"{len(found)} postings with status '{a.status}'")


def cmd_show(a, con, cfg):
    print(json.dumps(get_offer(con, a.id), ensure_ascii=False, indent=1))


def get_offer(con, oid: str) -> dict:
    o = con.execute("SELECT * FROM offers WHERE id=?", (oid,)).fetchone()
    if not o:
        raise UserError(f"No posting with id {oid}")
    return dict(o)


def cmd_mark(a, con, cfg):
    o = get_offer(con, a.id)
    if a.command == "snooze":
        con.execute("UPDATE offers SET snoozed_until=? WHERE id=?", (in_days(a.days), a.id))
    else:
        if o["status"] == "applied":
            raise UserError("Already applied. Use: undo <application number>")
        status = {"skip": "skipped", "close": "closed"}.get(a.command) or ("new" if o["score"] is None else "open" if o["score"] >= cfg["today"]["min_score"] else "low")
        con.execute("UPDATE offers SET status=?, snoozed_until=NULL, duplicate_of=NULL, keep_apart=MAX(keep_apart, ?) WHERE id=?",
                    (status, int(o["status"] == "duplicate"), a.id))
    con.commit()
    print(f"{a.command}: {o['title']} @ {o['company']}")


# ───────── applications ─────────
def cmd_applied(a, con, cfg):
    sent = iso_date(a.date, "date") or today()
    if sent > today():
        raise UserError("The date is in the future.")
    if a.id:
        o = get_offer(con, a.id)
        if have := con.execute("SELECT id FROM applications WHERE offer_id=?", (a.id,)).fetchone():
            print(f"Already recorded as application #{have['id']}")
            return
        company, title = a.company or o["company"] or "employer not shown", a.title or o["title"]
        con.execute("UPDATE offers SET status='applied' WHERE id=?", (a.id,))
    elif a.company:
        company, title = a.company, a.title or ""
    else:
        raise UserError("Give a posting id, or --company and --title.")
    nxt = in_days(cfg["followups"]["first_after_days"], sent)
    cur = con.execute("INSERT INTO applications (offer_id, company, title, contact, sent_at, next_followup_at, notes) VALUES (?,?,?,?,?,?,?)",
                      (a.id, company, title, a.contact, sent, nxt, a.note))
    con.commit()
    deduplicate(con, Rules.from_config(cfg))
    print(f"Application #{cur.lastrowid} recorded: {title} @ {company}. First follow-up on {nxt}.")


def get_app(con, number: int) -> dict:
    p = con.execute("SELECT * FROM applications WHERE id=?", (number,)).fetchone()
    if not p:
        raise UserError(f"No application #{number}")
    return dict(p)


def cmd_followups(a, con, cfg):
    waiting = due(con, OPEN + ("interview",))
    for p in waiting:
        print(line_app(p))
    print(f"{len(waiting)} due")


def cmd_followed(a, con, cfg):
    p, f = get_app(con, a.app), cfg["followups"]
    steps = {"sent": ("followup1", f["second_after_days"]), "followup1": ("followup2", f["give_up_after_days"]),
             "interview": ("interview", f["second_after_days"])}
    if p["status"] not in steps:
        raise UserError(f"#{a.app} is '{p['status']}': no further follow-up planned.")
    status, days = steps[p["status"]]
    con.execute("UPDATE applications SET status=?, next_followup_at=?, last_followup_at=? WHERE id=?", (status, in_days(days), today(), a.app))
    con.commit()
    print(f"#{a.app} is now '{status}'. Next check on {in_days(days)}.")


def cmd_postpone(a, con, cfg):
    get_app(con, a.app)
    con.execute("UPDATE applications SET next_followup_at=? WHERE id=?", (in_days(a.days), a.app))
    con.commit()
    print(f"#{a.app} comes back on {in_days(a.days)}")


def cmd_outcome(a, con, cfg):
    p = get_app(con, a.app)
    nxt = in_days(cfg["followups"]["after_interview_days"]) if a.status == "interview" else None
    con.execute("UPDATE applications SET status=?, next_followup_at=?, notes=trim(COALESCE(notes,'') || ' ' || ?) WHERE id=?",
                (a.status, nxt, f"[{today()} {a.status}] {a.note}".strip(), a.app))
    con.commit()
    print(f"#{a.app} {p['title']} @ {p['company']}: {p['status']} → {a.status}")


def cmd_undo(a, con, cfg):
    p = get_app(con, a.app)
    if p["status"] != "sent" and not a.force:
        raise UserError(f"#{a.app} already moved to '{p['status']}'. Add --force to delete it with its history.")
    con.execute("DELETE FROM applications WHERE id=?", (a.app,))
    if p["offer_id"]:
        o = get_offer(con, p["offer_id"])
        status = "new" if o["score"] is None else "open" if o["score"] >= cfg["today"]["min_score"] else "low"
        con.execute("UPDATE offers SET status=? WHERE id=?", (status, o["id"]))
    con.commit()
    deduplicate(con, Rules.from_config(cfg))
    print(f"Removed application #{a.app}: {p['title']} @ {p['company']}")


def cmd_find(a, con, cfg):
    """Which application does this e-mail belong to? Same company and title first, then the company alone."""
    rules, asked = Rules.from_config(cfg), {"company": a.company, "title": a.title}
    apps = rows(con, "SELECT * FROM applications ORDER BY sent_at DESC")
    exact = [p for p in apps if a.title and p["title"] and same_job(asked, p, rules)]
    near = [p for p in apps if p not in exact and plain(a.company).strip() and same_job({**asked, "title": p["title"] or "-"}, {**p, "title": p["title"] or "-"}, rules)]
    for name, group in (("same company and job", exact), ("same company", near)):
        for p in group:
            print(f"{name}: {line_app(p)}")
    print("certain" if len(exact) == 1 else "NOT certain: ask the user which one" if exact or near else "no application found")


def cmd_stats(a, con, cfg):
    for name, sql in (("Postings", "SELECT status, COUNT(*) n FROM offers GROUP BY 1 ORDER BY 2 DESC"),
                      ("Applications", "SELECT status, COUNT(*) n FROM applications GROUP BY 1 ORDER BY 2 DESC")):
        print(f"{name}: " + (", ".join(f"{r['status']} {r['n']}" for r in con.execute(sql)) or "none"))
    week = con.execute("SELECT COUNT(*) FROM applications WHERE sent_at>=?", (in_days(-6),)).fetchone()[0]
    print(f"Applications in the last 7 days: {week}")


# ───────── mail ─────────
def cmd_mail(a, con, cfg):
    seen = lambda m: con.execute("SELECT 1 FROM mail_seen WHERE kind=? AND msgid=?", (a.kind, m)).fetchone()  # noqa: E731
    mails, waiting = inbox.fetch(cfg, store.load_env(), a.kind, seen, a.limit)
    print(json.dumps({"kind": a.kind, "more_waiting": waiting, "mails": mails}, ensure_ascii=False, indent=1))


def cmd_mail_done(a, con, cfg):
    con.executemany("INSERT OR IGNORE INTO mail_seen VALUES (?,?,?)", [(a.kind, m.strip(), store.now()) for m in a.msgid])
    con.commit()
    print(f"{len(a.msgid)} messages marked as handled (only here, the mailbox is untouched)")


# ───────── setup ─────────
def cmd_init(a):
    made = store.init()
    print("\n".join(f"created {m}" for m in made) or f"{store.home()} is already set up, nothing changed")


def cmd_doctor(a, con, cfg):
    env, problems = store.load_env(), []
    example = store.ASSETS
    if (store.home() / "profile.md").read_text() == (example / "profile.example.md").read_text():
        problems.append("profile.md is still the example")
    if (store.home() / "config.toml").read_text() == (example / "config.example.toml").read_text():
        problems.append("config.toml is still the example")
    if not cfg["search"].get("queries") or not cfg["search"].get("location"):
        problems.append("[search] queries and location are needed")
    names = sources.enabled(cfg)
    for n in names:
        problems += [f"{n} is enabled but {k} is missing in .env" for k in sources.SOURCES[n][1] if not env[k]]
    mail = cfg["sources"].get("email", {}).get("enabled")
    if mail and not (env["IMAP_USER"] and env["IMAP_PASSWORD"]):
        problems.append("e-mail reading is enabled but IMAP_USER / IMAP_PASSWORD are missing in .env")
    if not names and not mail:
        problems.append("no source is enabled: postings can only be added by hand")
    print(f"Data folder: {store.home()}\nSources: {', '.join(names) or 'none'} · e-mail: {'on' if mail else 'off'}")
    print("\n".join(f"! {p}" for p in problems) or "Everything is ready.")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="jobs.py", description="Collect, de-duplicate, rank and track job postings. Nothing is ever sent.")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")

    def cmd(name, fn, text, *args):
        c = sub.add_parser(name, help=text, description=text)
        for names, kw in args:
            c.add_argument(*names, **kw)
        c.set_defaults(fn=fn)

    oid, app = (("id",), {"help": "posting id"}), (("app",), {"type": int, "help": "application number"})
    file = (("file",), {"nargs": "?", "default": "-", "help": "JSON file, or - for standard input"})
    opt = lambda name, default, text, **kw: ((name,), {"default": default, "help": text, **kw})  # noqa: E731
    cmd("init", None, "create the private data folder with example files")
    cmd("doctor", cmd_doctor, "check the configuration (never prints keys)")
    cmd("collect", cmd_collect, "fetch new postings from the enabled sources", opt("--source", None, "only this source"))
    cmd("add", cmd_add, "add postings from JSON: title, company, location, url, description, deadline", file)
    cmd("queue", cmd_queue, "postings waiting for a score, as JSON", opt("--limit", 20, "how many", type=int))
    cmd("score", cmd_score, 'save scores from JSON: [{"id": "...", "score": 0-100, "reason": "..."}]', file)
    cmd("today", cmd_today, "today's short task list", opt("--count", 0, "how many tasks", type=int))
    cmd("list", cmd_list, "browse postings", opt("--status", "open", "new, open, low, applied, skipped, closed, duplicate"),
        opt("--min-score", 0, "lowest score", type=int), opt("--search", "", "words"), opt("--limit", 20, "how many", type=int))
    cmd("show", cmd_show, "one posting with its full text", oid)
    cmd("skip", cmd_mark, "not interested", oid)
    cmd("close", cmd_mark, "the posting is no longer online", oid)
    cmd("reopen", cmd_mark, "bring back a skipped, closed or merged posting", oid)
    cmd("snooze", cmd_mark, "hide for some days", oid, opt("--days", 1, "days", type=int))
    cmd("applied", cmd_applied, "record an application the user has sent", (("id",), {"nargs": "?", "help": "posting id"}),
        opt("--company", "", "employer"), opt("--title", "", "job title"), opt("--contact", "", "address or name"),
        opt("--date", "", "YYYY-MM-DD, default today"), opt("--note", "", "note"))
    cmd("followups", cmd_followups, "every follow-up that is due")
    cmd("followed", cmd_followed, "the user has followed up: plan the next step", app)
    cmd("postpone", cmd_postpone, "move a follow-up", app, opt("--days", 3, "days", type=int))
    cmd("outcome", cmd_outcome, "record an answer", app, (("status",), {"choices": OUTCOMES}), opt("--note", "", "note"))
    cmd("undo", cmd_undo, "remove an application recorded by mistake", app, (("--force",), {"action": "store_true"}))
    cmd("find", cmd_find, "find the application an e-mail belongs to", (("company",), {}), (("title",), {"nargs": "?", "default": ""}))
    cmd("stats", cmd_stats, "totals")
    kind = (("kind",), {"choices": ("alerts", "replies")})
    cmd("mail", cmd_mail, "read job alerts or replies over IMAP, read-only, as JSON", kind, opt("--limit", 15, "how many", type=int))
    cmd("mail-done", cmd_mail_done, "remember handled messages", kind, (("msgid",), {"nargs": "+"}))
    cmd("backup", lambda a, con, cfg: print(f"Backup: {store.backup(con)}"), "copy the database (also done before every collect)")
    return p


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    try:
        if a.command == "init":
            cmd_init(a)
        else:
            cfg = store.load_config()
            con = store.connect()
            try:
                a.fn(a, con, cfg)
            finally:
                con.close()
    except (UserError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
