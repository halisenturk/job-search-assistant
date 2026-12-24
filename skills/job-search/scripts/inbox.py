"""Read job e-mails over IMAP. Strictly read-only: the folder is opened read-only and messages are fetched with PEEK,
so nothing is marked as read, moved, deleted or sent. Only messages matching the configured senders (alerts) or subject
words (replies) are opened."""
import email
import hashlib
import imaplib
import re
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from matching import clean_url
from store import UserError

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()  # IMAP wants English names whatever the locale
INVISIBLE = re.compile(r"[\u034f\u00ad\u200b-\u200f\u2060\ufeff]")


class _Html(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.links, self.href, self.label, self.skip = [], [], None, [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
        elif tag == "a":
            self.href, self.label = dict(attrs).get("href"), []

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.href:
            label = " ".join(" ".join(self.label).split())
            if label and (url := clean_url(self.href)):
                self.links.append({"label": label[:160], "url": url})
            self.href = None

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)
            if self.href:
                self.label.append(data)


def _header(value) -> str:
    try:
        return " ".join(str(make_header(decode_header(value or ""))).split())
    except (LookupError, UnicodeError):
        return " ".join(str(value or "").split())


def _date(msg) -> str:
    try:
        return parsedate_to_datetime(msg["Date"]).astimezone().date().isoformat()
    except (TypeError, ValueError):
        return date.today().isoformat()


def body(msg) -> tuple[str, list[dict]]:
    """Readable text and the links with their labels (the HTML part wins: alert mails put the postings there)."""
    texts, links = {"text/plain": "", "text/html": ""}, []
    for part in msg.walk():
        kind = part.get_content_type()
        if kind not in texts or part.get_filename():
            continue
        raw = part.get_payload(decode=True) or b""
        try:
            content = raw.decode(part.get_content_charset() or "utf-8", "replace")
        except LookupError:
            content = raw.decode("utf-8", "replace")
        if kind == "text/html":
            h = _Html()
            h.feed(content)
            content = " ".join(h.text)
            links += [x for x in h.links if x not in links]
        texts[kind] += " " + re.sub(r"https?://\S+", "", content)
    text = texts["text/html"] if texts["text/html"].strip() else texts["text/plain"]
    return " ".join(INVISIBLE.sub("", text).split()), links


def fetch(cfg: dict, env: dict, kind: str, seen, limit: int = 15) -> tuple[list[dict], int]:
    """(oldest unseen messages first, how many more are waiting). kind: 'alerts' or 'replies'."""
    own = cfg["sources"].get("email", {})
    if not own.get("enabled"):
        raise UserError("E-mail reading is off. Set enabled = true under [sources.email] in config.toml.")
    if not env["IMAP_USER"] or not env["IMAP_PASSWORD"]:
        raise UserError("IMAP_USER / IMAP_PASSWORD are missing in the private .env file.")
    field, terms = ("FROM", own.get("alert_senders", [])) if kind == "alerts" else ("SUBJECT", own.get("reply_subjects", []))
    since = date.today() - timedelta(days=int(own.get("days", 7)))
    since = f"{since.day:02d}-{MONTHS[since.month - 1]}-{since.year}"
    box = imaplib.IMAP4_SSL(own.get("host", "imap.gmail.com"), timeout=40)
    try:
        try:
            box.login(env["IMAP_USER"], env["IMAP_PASSWORD"])
        except imaplib.IMAP4.error:
            raise UserError("The mail server refused the login. Gmail needs an app password, not the account password.")
        box.select(own.get("folder", "INBOX"), readonly=True)
        numbers = set()
        for term in terms:
            term = re.sub(r'[^\x20-\x7e]|["\\]', "", str(term))
            if term:
                numbers |= set(box.search(None, f'({field} "{term}" SINCE "{since}")')[1][0].split())
        out, waiting = [], 0
        for n in sorted(numbers, key=int):
            head = email.message_from_bytes(box.fetch(n, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE)])")[1][0][1])
            msgid = (head["Message-ID"] or hashlib.sha1(head.as_bytes()).hexdigest()).strip()
            sender = _header(head["From"])
            if seen(msgid) or env["IMAP_USER"].lower() in sender.lower():
                continue
            if len(out) >= limit:
                waiting += 1
                continue
            text, links = body(email.message_from_bytes(box.fetch(n, "(BODY.PEEK[])")[1][0][1]))
            out.append({"msgid": msgid, "date": _date(head), "from": sender, "subject": _header(head["Subject"]),
                        "text": text[:6000], **({"links": links[:80]} if kind == "alerts" else {})})
        return out, waiting
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
