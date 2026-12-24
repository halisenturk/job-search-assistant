"""Job sources. Each one yields (query, postings) so that a failing query never loses the others.

adzuna, jooble   official APIs with a free key
jobspy           optional third-party scraper (python-jobspy); off by default, read the README section on site terms first
"""
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

PAUSE = 2  # seconds between two requests to the same service
JOOBLE_RADIUS = (0, 8, 16, 25, 40, 80)  # the only values Jooble accepts


def _json(req) -> dict:
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _text(value) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", str(value or "")).split())


def adzuna(cfg: dict, env: dict):
    s = cfg["search"]
    for query in s["queries"]:
        q = urllib.parse.urlencode({
            "app_id": env["ADZUNA_APP_ID"], "app_key": env["ADZUNA_APP_KEY"], "what": query, "where": s["location"],
            "distance": s.get("radius_km", 30), "max_days_old": s.get("max_age_days", 30), "results_per_page": 50})
        country = urllib.parse.quote(str(s.get("country", "gb")).lower(), safe="")
        try:
            rows = _json(f"https://api.adzuna.com/v1/api/jobs/{country}/search/1?{q}").get("results", [])
        except Exception as e:
            yield query, e
        else:
            yield query, [{"source": "adzuna", "url": r.get("redirect_url"), "title": _text(r.get("title")),
                           "company": (r.get("company") or {}).get("display_name"),
                           "location": (r.get("location") or {}).get("display_name"),
                           "date_posted": (r.get("created") or "")[:10], "description": _text(r.get("description"))} for r in rows]
        time.sleep(PAUSE)


def jooble(cfg: dict, env: dict):
    s = cfg["search"]
    radius = min(JOOBLE_RADIUS, key=lambda x: abs(x - int(s.get("radius_km", 30))))
    for query in s["queries"]:
        body = json.dumps({"keywords": query, "location": s["location"], "radius": str(radius)}).encode()
        try:
            rows = _json(urllib.request.Request(f"https://jooble.org/api/{urllib.parse.quote(env['JOOBLE_API_KEY'], safe='')}",
                                                data=body, headers={"Content-Type": "application/json"})).get("jobs", [])
        except Exception as e:
            yield query, e
        else:
            yield query, [{"source": "jooble", "url": r.get("link"), "title": _text(r.get("title")), "company": r.get("company"),
                           "location": r.get("location"), "date_posted": (r.get("updated") or "")[:10],
                           "description": _text(r.get("snippet"))} for r in rows]
        time.sleep(PAUSE)


def jobspy(cfg: dict, env: dict):
    try:
        from jobspy import scrape_jobs
    except ImportError:
        yield "jobspy", RuntimeError("python-jobspy is not installed (pip install python-jobspy)")
        return
    s, own = cfg["search"], cfg["sources"]["jobspy"]
    cutoff = date.today() - timedelta(days=int(s.get("max_age_days", 30)))
    for query in s["queries"]:
        try:
            table = scrape_jobs(site_name=own.get("sites", ["indeed"]), search_term=query, location=own.get("location") or s["location"],
                                distance=round(s.get("radius_km", 30) / 1.609), results_wanted=own.get("results_per_query", 30),
                                country_indeed=own.get("country_indeed", "uk"))
            rows = table.astype(object).where(table.notna(), None).to_dict("records")
        except Exception as e:
            yield query, e
        else:
            yield query, [{"source": r.get("site"), "url": r.get("job_url"), "title": r.get("title"), "company": r.get("company"),
                           "location": r.get("location"), "date_posted": str(r.get("date_posted") or "")[:10],
                           "description": r.get("description")} for r in rows
                          if not (isinstance(r.get("date_posted"), date) and r["date_posted"] < cutoff)]
        time.sleep(PAUSE * 2)


SOURCES = {"adzuna": (adzuna, ("ADZUNA_APP_ID", "ADZUNA_APP_KEY")), "jooble": (jooble, ("JOOBLE_API_KEY",)), "jobspy": (jobspy, ())}


def enabled(cfg: dict) -> list[str]:
    return [n for n in SOURCES if cfg["sources"].get(n, {}).get("enabled")]
