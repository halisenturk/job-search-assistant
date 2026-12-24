"""Pick the useful part of a long posting.

Reading only the first lines shows the company introduction and misses what decides the score: years of experience,
degree, contract, on-site days. digest() keeps the opening plus the passages that carry those facts, in original order.
"""
import re

KEYS = [re.compile(p, re.I) for p in (  # English and French wording
    r"experience|exp[ée]rience|\d\+?\s*(years|yrs|ans)\b|entry[- ]level|graduate|junior|d[ée]butant",
    r"degree|diploma|bachelor|master|qualification|certificat|dipl[ôo]me|\bbac\b|licence",
    r"permanent|fixed[- ]term|contract|internship|apprentice|freelance|temporary|\bcdi\b|\bcdd\b|alternance|int[ée]rim",
    r"responsibilit|you will|duties|your role|day[- ]to[- ]day|missions?\b|vous (serez|aurez|assure)",
    r"requirements|skills|must have|essential|desirable|you have|profil|comp[ée]tences|ma[îi]tris",
    r"remote|hybrid|on[- ]site|office|travel|driving|shift|on[- ]call|weekend|t[ée]l[ée]travail|d[ée]placement|astreinte",
    r"english|french|german|spanish|bilingual|fluent|anglais|allemand",
    r"salary|£|€|\$|per (year|annum|hour)|benefits|salaire|r[ée]mun[ée]ration",
    r"apply by|closing date|deadline|date limite|contact")]
STEP = 180


def digest(text: str, size: int = 1800) -> str:
    t = " ".join((text or "").split())
    if len(t) <= size:
        return t
    head = 350
    parts = [t[i:i + STEP] for i in range(head, len(t), STEP)]
    left = [({k for k, rx in enumerate(KEYS) if rx.search(p)}, i) for i, p in enumerate(parts)]
    seen, keep = set(), []
    while left and (len(keep) + 1) * STEP <= size - head:  # each time: the passage that adds the most unseen kinds of facts
        best = max(left, key=lambda x: (len(x[0] - seen) * 3 + len(x[0]), -x[1]))
        if not best[0]:
            break
        left.remove(best)
        seen |= best[0]
        keep.append(best[1])
    out, last = t[:head], -1
    for i in sorted(keep):
        out += ("" if i == last + 1 else " … ") + parts[i]
        last = i
    return out
