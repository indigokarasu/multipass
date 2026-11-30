#!/usr/bin/env python3
"""Search the reponebula map for each capability gap and print candidates ready for scoring.

Run it with the Python of the session venv that has reponebula installed (see
references/surfaces.md, section 3). It loads the map once, dives once per need, drops weak
matches, adds the fields multipass scores on (license, last push, a trust hint) and lists
each repo under the one need it fits best.

    python scripts/reponebula_search.py --data {session_dir}/workspace/reponebula \
        --need "control an android phone over adb" --need "send transactional email"

Output is JSON on stdout. Exit code 2 means the map file is missing or unreadable.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from reponebula.dive import dive

# Below this similarity the dive is returning heavy repos that only share a word or two.
MIN_SIMILARITY = 0.20
# A candidate at or above this similarity is a real match worth reading.
STRONG_SIMILARITY = 0.35
# The map is rebuilt every 3 days. Older than this, treat it as stale.
STALE_DAYS = 10
# "Recent activity" in references/scoring.md: a push in the last six months.
ACTIVE_DAYS = 180
OPEN_LICENSES = {
    "mit", "apache-2.0", "bsd-2-clause", "bsd-3-clause", "isc", "mpl-2.0", "unlicense",
    "gpl-2.0", "gpl-3.0", "lgpl-2.1", "lgpl-3.0", "agpl-3.0", "0bsd", "cc0-1.0",
}


def _days_since(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return round((now - t).total_seconds() / 86400.0, 1)


def trust_hint(item: dict, now: datetime) -> float:
    """Starting trust score on the scoring.md scale. 1.0 (official) is never set here."""
    stars = item.get("stars", 0)
    idle = _days_since(item.get("pushed"), now)
    active = idle is not None and idle <= ACTIVE_DAYS
    licensed = (item.get("license") or "").lower() in OPEN_LICENSES
    if stars >= 500 and active and licensed:
        return 0.8
    if stars >= 50 and active:
        return 0.6
    return 0.4


def resource_id(item: dict) -> str:
    if item["kind"] == "mcp" and item.get("mcp_name"):
        return f"mcp:{item['mcp_name']}"
    return f"gh:{item['id']}"


def search(nebula: dict, needs: list[str], top: int, kinds: set[str] | None,
           min_similarity: float, now: datetime) -> dict:
    items = {it["id"]: it for it in nebula["items"]}
    groups = []
    best: dict[str, tuple[int, float]] = {}
    for n, need in enumerate(needs):
        res = dive(nebula, need, top=top * 3, kinds=kinds)
        picks = [p for p in res["picks"] if p["similarity"] >= min_similarity]
        groups.append((need, res["paths"][:3], picks))
        for p in picks:
            if p["id"] not in best or p["score"] > best[p["id"]][1]:
                best[p["id"]] = (n, p["score"])

    out = []
    for n, (need, paths, picks) in enumerate(groups):
        cands = []
        for p in picks:
            if best[p["id"]][0] != n or len(cands) >= top:
                continue
            it = items[p["id"]]
            if it.get("archived"):
                continue
            also = [needs[m] for m, (nd, _, ps) in enumerate(groups)
                    if m != n and any(q["id"] == p["id"] for q in ps)]
            cands.append({
                "resource_id": resource_id(it),
                "name": it["name"],
                "url": it["url"],
                "kind": it["kind"],
                "skills": it.get("skills", []),
                "summary": p["summary"],
                "language": it.get("language"),
                "license": it.get("license"),
                "stars": it.get("stars", 0),
                "stars_per_week": p["stars_per_week"],
                "days_since_push": _days_since(it.get("pushed"), now),
                "similarity": p["similarity"],
                "map_weight": p["weight"],
                "why": p["why"],
                "trust_hint": trust_hint(it, now),
                **({"also_helps": also} if also else {}),
            })
        strong = sum(1 for c in cands if c["similarity"] >= STRONG_SIMILARITY)
        status = "strong" if strong >= 2 else ("weak" if cands else "empty")
        out.append({"need": need, "status": status, "strong_matches": strong,
                    "branches": paths, "candidates": cands})

    age = _days_since(nebula.get("built"), now)
    return {
        "source": "reponebula",
        "map_built": nebula.get("built"),
        "map_age_days": age,
        "map_stale": age is None or age > STALE_DAYS,
        "map_items": len(nebula["items"]),
        "needs": out,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", required=True, type=Path, help="folder holding nebula.json")
    ap.add_argument("--need", action="append", required=True, help="one capability gap (repeat)")
    ap.add_argument("--top", type=int, default=5, help="candidates kept per need")
    ap.add_argument("--kind", action="append", choices=["repo", "skill", "mcp"])
    ap.add_argument("--min-similarity", type=float, default=MIN_SIMILARITY)
    a = ap.parse_args(argv)

    path = a.data / "nebula.json"
    try:
        nebula = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        print(json.dumps({"source": "reponebula", "error": f"map unreadable: {e}"}))
        return 2
    now = datetime.now(timezone.utc)
    result = search(nebula, a.need, a.top, set(a.kind) if a.kind else None, a.min_similarity, now)
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
