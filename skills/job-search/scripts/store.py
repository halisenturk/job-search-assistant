"""Private data folder, configuration and SQLite storage.

Everything personal (config, profile, keys, database) lives in the data folder, never in the skill folder:
    $JOB_SEARCH_HOME, or ~/job-search by default.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    id TEXT PRIMARY KEY,            -- hash of the cleaned link: the same posting never enters twice
    source TEXT, url TEXT, title TEXT, company TEXT, location TEXT, description TEXT,
    date_posted TEXT, deadline TEXT,
    found_at TEXT, last_seen_at TEXT,
    score INTEGER, reason TEXT,
    scored_len INTEGER,             -- length of the text that was scored: a fuller text triggers a new score
    status TEXT DEFAULT 'new',      -- new / open / low / applied / skipped / closed / duplicate
    duplicate_of TEXT,
    keep_apart INTEGER DEFAULT 0,   -- the user said it is not a copy: never merge it again
    applied_note TEXT,              -- "you probably applied to this already"
    snoozed_until TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id TEXT, company TEXT NOT NULL, title TEXT, contact TEXT,
    sent_at TEXT NOT NULL,
    status TEXT DEFAULT 'sent',     -- sent / followup1 / followup2 / interview / offer / rejected / no_reply
    next_followup_at TEXT, last_followup_at TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS mail_seen (kind TEXT, msgid TEXT, seen_at TEXT, PRIMARY KEY (kind, msgid));
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, ended_at TEXT, new_offers INTEGER, issues TEXT
);
"""


class UserError(Exception):
    """A problem the user can fix; shown without a traceback."""


def home() -> Path:
    return Path(os.environ.get("JOB_SEARCH_HOME") or Path.home() / "job-search").expanduser()


def now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def in_days(days: int, start: str | None = None) -> str:
    return ((date.fromisoformat(start) if start else date.today()) + timedelta(days=days)).isoformat()


def iso_date(value, name: str = "date") -> str | None:
    """'2027-01-31' stays, empty becomes None, anything else is refused (a misread date must not rank offers)."""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise UserError(f"{name} must look like 2027-01-31, got {value!r}")


def init() -> list[str]:
    """Create the data folder with the example files. Existing files are never overwritten."""
    h = home()
    h.mkdir(parents=True, exist_ok=True)
    h.chmod(0o700)
    (h / "tmp").mkdir(exist_ok=True)  # JSON files on their way into the database
    made = []
    for src, dst in (("config.example.toml", "config.toml"), ("profile.example.md", "profile.md"), ("env.example", ".env")):
        if not (h / dst).exists():
            shutil.copyfile(ASSETS / src, h / dst)
            (h / dst).chmod(0o600)
            made.append(str(h / dst))
    connect().close()
    return made


def load_config() -> dict:
    path = home() / "config.toml"
    if not path.exists():
        raise UserError(f"No configuration in {home()}. Run: jobs.py init")
    try:
        user = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise UserError(f"config.toml cannot be read: {e}")
    base = tomllib.loads((ASSETS / "config.example.toml").read_text(encoding="utf-8"))
    for section in ("today", "followups"):  # numbers have safe defaults; personal choices never do
        user[section] = {**base[section], **user.get(section, {})}
    for section in ("search", "ranking", "matching", "sources"):
        user.setdefault(section, {})
    return user


def load_env() -> dict:
    """Keys from the private .env file; real environment variables win."""
    env, path = {}, home() / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                env[key.strip()] = value.strip().strip("'\"")
    names = ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JOOBLE_API_KEY", "IMAP_USER", "IMAP_PASSWORD")
    return {k: os.environ.get(k) or env.get(k, "") for k in names}


def connect() -> sqlite3.Connection:
    path = home() / "jobs.db"
    if not home().exists():
        raise UserError(f"{home()} does not exist yet. Run: jobs.py init")
    con = sqlite3.connect(path, timeout=30)
    path.chmod(0o600)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def backup(con: sqlite3.Connection, keep: int = 14) -> Path:
    """Consistent copy (SQLite backup API), checked before it counts. The newest `keep` copies stay."""
    folder = home() / "backups"
    folder.mkdir(exist_ok=True)
    folder.chmod(0o700)
    tmp, out = folder / "new.tmp", folder / f"jobs-{date.today().isoformat()}.db"
    dst = sqlite3.connect(tmp)
    con.backup(dst)
    ok = dst.execute("PRAGMA quick_check").fetchone()[0]
    dst.close()
    if ok != "ok":
        tmp.unlink()
        raise UserError(f"Backup failed its check: {ok}")
    tmp.chmod(0o600)
    tmp.replace(out)
    for old in sorted(folder.glob("jobs-*.db"))[:-keep]:
        old.unlink()
    return out


def offer_id(url: str, title: str, company: str) -> str:
    return hashlib.sha1((url or f"{title}|{company}").strip().lower().encode()).hexdigest()[:10]


def finish_run(con, started: str, new: int, issues: list[str]):
    con.execute("INSERT INTO runs (started_at, ended_at, new_offers, issues) VALUES (?,?,?,?)",
                (started, now(), new, json.dumps(issues, ensure_ascii=False)))
    con.commit()
