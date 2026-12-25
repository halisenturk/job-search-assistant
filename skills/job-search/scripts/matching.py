"""Is it the same job? Link clean-up and matching rules.

Two strengths on purpose:
  same_posting()  strict: may hide a copy, so two real openings at one company must stay apart
  same_job()      loose: only adds the note "you probably applied already", nothing is hidden
"""
import html
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Only parameters that never identify a job. 'ref' or 'id' stay: on many career sites they ARE the job number.
TRACKING = re.compile(r"^(utm_.*|trk.*|tracking.*|gclid|fbclid|msclkid|mc_cid|mc_eid|otptoken|midtoken|midsig|lipi)$", re.I)
JOB_LINKS = [  # (pattern, clean link) for sites that wrap the same posting in many links
    (re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d{6,})", re.I), "https://www.linkedin.com/jobs/view/{}"),
    (re.compile(r"https?://((?:[a-z-]+\.)?indeed\.[a-z.]+)/.*?[?&]jk=([0-9a-f]+)", re.I), "https://{}/viewjob?jk={}"),
    # French public service: the site uses '<title>-reference-<number>', its alert mails only '<number>'. No re.I: a lower-case address is a title.
    (re.compile(r"choisirleservicepublic\.gouv\.fr/offre-emploi/(?:[^/?#]*-reference-)([A-Za-z0-9_.-]*\d{4}[A-Za-z0-9_.-]*)"),
     "https://choisirleservicepublic.gouv.fr/offre-emploi/{}/"),
    (re.compile(r"choisirleservicepublic\.gouv\.fr/offre-emploi/([A-Z0-9_.-]*\d{4}[A-Z0-9_.-]*)/?(?:[?#]|$)"),
     "https://choisirleservicepublic.gouv.fr/offre-emploi/{}/"),
]
GENDER = re.compile(r"\(?\b(?:[hfmwdx](?:\s?[/|]\s?[hfmwdx]){1,3}|all genders)\b\)?", re.I)
STOP = set("a an the and or of for in on at to with de des du la le les et en der die das und fur fuer job offer role position "
           "permanent temporary contract full part time hybrid remote onsite".split())
WEAK = set("the group groupe company co ltd limited plc llc inc corp gmbh ag sa sas sarl bv nv and of by services service "
           "solutions consulting technology technologies international recruitment jobs careers".split())
SENIOR = {"senior": "senior", "sr": "senior", "lead": "lead", "principal": "principal", "head": "head", "manager": "manager",
          "director": "director"}
GENERIC = {"", "confidential", "anonymous", "linkedin", "indeed", "adzuna", "jooble", "glassdoor", "monster"}


@dataclass(frozen=True)
class Rules:
    aliases: tuple = ()
    generic: frozenset = frozenset(GENERIC)
    places: frozenset = frozenset()

    @classmethod
    def from_config(cls, cfg: dict) -> "Rules":
        m = cfg.get("matching", {})
        places = {w for p in [cfg.get("search", {}).get("location", ""), *m.get("places", [])] for w in words(p)}
        return cls(tuple(tuple(plain(n) for n in g) for g in m.get("aliases", []) if g),
                   frozenset(GENERIC | {key(x) for x in m.get("generic_employers", [])}), frozenset(places))


def plain(text: str) -> str:
    """Lower case, no accents, no HTML entities."""
    return unicodedata.normalize("NFKD", html.unescape(text or "")).encode("ascii", "ignore").decode().lower()


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", plain(text))


def key(text: str) -> str:
    return "".join(words(text))


def clean_url(url: str) -> str:
    """One posting, one link: known job sites to their short form, elsewhere tracking parameters removed."""
    url = html.unescape((url or "").strip())
    if not re.match(r"https?://", url, re.I):
        return ""
    for rx, target in JOB_LINKS:
        if m := rx.search(url):
            return target.format(*m.groups())
    p = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)])
    fragment = p.fragment if p.fragment.startswith(("/", "!")) else ""  # single-page sites keep the job in '#/…'
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", query, fragment))


# ───────── employer ─────────
def employer(company: str, title: str, rules: Rules) -> str:
    """Key of the real employer. The title is only used when the company field names a job board or nothing."""
    generic = key(company) in rules.generic
    for text in (plain(company), plain(title) if generic else ""):
        for group in rules.aliases:
            if any(re.search(rf"\b{re.escape(n)}\b", text) for n in group):
                return key(group[0])
    return "" if generic else key(company)


def same_company(ca: str, ta: str, cb: str, tb: str, rules: Rules) -> bool:
    a, b = employer(ca, ta, rules), employer(cb, tb, rules)
    if not a or not b:
        return False
    if a == b:
        return True
    x, y = ({w for w in words(c) if w not in WEAK and w not in rules.places and len(w) > 2} for c in (ca, cb))
    return bool(x and y) and (x <= y or y <= x)  # 'Acme' and 'Acme Digital (Leeds)'


# ───────── title ─────────
def level(title: str) -> tuple[set, set]:
    """(seniority words, support levels N1 / L2 / Tier 3 / Level 1): a different level is a different job."""
    t = plain(title)
    return ({SENIOR[w] for w in words(t) if w in SENIOR},
            set(re.findall(r"\b(?:n|l|niv\.?\s*|niveau\s*|level\s*|tier\s*)([1-4])\b", t)))


def tokens(title: str, rules: Rules) -> frozenset:
    t = GENDER.sub(" ", html.unescape(title or ""))
    return frozenset(w for w in words(t) if w not in STOP and w not in rules.places and not re.fullmatch(r"\d{4,}", w))


def similar_title(a: str, b: str, rules: Rules) -> bool:
    x, y, (ra, na), (rb, nb) = tokens(a, rules), tokens(b, rules), level(a), level(b)
    if ra != rb or (na and nb and not na & nb):
        return False  # 'Senior data analyst' is not 'Data analyst', 'Support N1' is not 'Support N2'
    if min(len(x), len(y)) < 2:
        return bool(x) and x == y
    return x <= y or y <= x or len(x & y) / len(x | y) >= 0.75


def same_job(a: dict, b: dict, rules: Rules) -> bool:
    return same_company(a["company"], a["title"], b["company"], b["title"], rules) and similar_title(a["title"], b["title"], rules)


def shingles(text: str) -> frozenset:
    w = words(text)
    return frozenset(" ".join(w[i:i + 5]) for i in range(len(w) - 4))


def overlap(a: frozenset, b: frozenset) -> float:
    return len(a & b) / min(len(a), len(b)) if min(len(a), len(b)) > 40 else 0.0


def city(location: str) -> str:
    return " ".join(words(re.split(r"[,(·|]| - ", location or "")[0]))


def same_posting(a: dict, b: dict, sa: frozenset, sb: frozenset, rules: Rules) -> bool:
    """Same opening on two sites. Text overlap alone is not proof: a company repeats its introduction in every posting."""
    if not similar_title(a["title"], b["title"], rules):
        return False
    ca, cb = city(a["location"]), city(b["location"])
    if ca and cb and ca not in cb and cb not in ca:
        return False
    if not employer(a["company"], a["title"], rules) or not employer(b["company"], b["title"], rules):
        return overlap(sa, sb) >= 0.8  # hidden employer: only the text can prove it
    return same_company(a["company"], a["title"], b["company"], b["title"], rules) and (
        tokens(a["title"], rules) == tokens(b["title"], rules) or overlap(sa, sb) >= 0.8)
