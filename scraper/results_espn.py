"""Backup results from ESPN for the robot's bets, used when FotMob has no record of the match.

Since 2026-12-02 FotMob refuses direct requests to its data endpoints (HTTP 401), so finished matches stopped
arriving in data/cache/fotmob/ and bets could not be settled. For every pending bet whose match kicked off more
than 2.5 h ago, this finds the match on ESPN (same day, team names compared) and stores the final score, corners
and shots in data/cache/espn_results.json = {FotMob match id: {"ts", "h", "a", "hg", "ag", "c": [ch, ca, -1, -1],
"t": [[sh, sot], [sh, sot]] or null, "espn": event id}}. results_doc.py merges these into the results document.
"""
import difflib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

try:
    from curl_cffi import requests as http
    SESSION = http.Session(impersonate="chrome")
except Exception:  # pragma: no cover
    import requests as http
    SESSION = http.Session()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BETS = os.path.join(ROOT, "data", "autobets", "bets.json")
OUT = os.path.join(ROOT, "data", "cache", "espn_results.json")
API = "https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/{what}"

# app league name -> ESPN league code
CODES = {
    "Brasileirão Série A": "bra.1", "Brasileirão Série B": "bra.2", "Premier League": "eng.1", "Championship": "eng.2",
    "La Liga": "esp.1", "LaLiga 2": "esp.2", "Serie A (Itália)": "ita.1", "Serie B (Itália)": "ita.2",
    "Bundesliga": "ger.1", "2. Bundesliga": "ger.2", "Ligue 1": "fra.1", "Ligue 2": "fra.2", "Eredivisie": "ned.1",
    "Liga Portugal": "por.1", "Pro League (Bélgica)": "bel.1", "Süper Lig (Turquia)": "tur.1",
    "Premiership (Escócia)": "sco.1", "Bundesliga (Áustria)": "aut.1", "Super League (Suíça)": "sui.1",
    "Superliga (Dinamarca)": "den.1", "Super League (Grécia)": "gre.1", "Ekstraklasa (Polônia)": "pol.1",
    "Eliteserien (Noruega)": "nor.1", "Allsvenskan (Suécia)": "swe.1", "Liga Profesional (Argentina)": "arg.1",
    "Liga MX (México)": "mex.1", "MLS (EUA)": "usa.1", "J1 League (Japão)": "jpn.1",
}
STOP = {"fc", "cf", "sc", "ac", "afc", "cd", "ec", "se", "ca", "club", "de", "da", "do", "and", "the", "fk", "sk", "if",
        "bk", "aik", "ss", "us", "as", "rc", "1"}
ALIAS = {"mg": "mineiro", "pr": "paranaense", "go": "goianiense", "nottm": "nottingham", "utd": "united", "man": "manchester", "wolves": "wolverhampton", "spurs": "tottenham"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return [ALIAS.get(w, w) for w in re.sub(r"[^a-z0-9 ]", " ", s).split() if w not in STOP] or [s]


def sim(a, b):
    wa, wb = set(norm(a)), set(norm(b))
    jac = len(wa & wb) / len(wa | wb)
    return max(jac, difflib.SequenceMatcher(None, " ".join(sorted(wa)), " ".join(sorted(wb))).ratio())


def get(url):
    for i in range(3):
        try:
            r = SESSION.get(url, timeout=30)
            if r.status_code == 200:
                return r.json()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2 + 3 * i)
    return None


def scoreboard(code, day, memo):
    key = (code, day)
    if key not in memo:
        d = get(API.format(code=code, what="scoreboard") + f"?dates={day}") or {}
        memo[key] = d.get("events") or []
    return memo[key]


def stat(team, name):
    for s in team.get("statistics") or []:
        if s.get("name") == name:
            try:
                return int(float(s.get("displayValue") or 0))
            except ValueError:
                return None
    return None


def main():
    if not os.path.exists(BETS):
        return
    bets = json.load(open(BETS))
    out = json.load(open(OUT)) if os.path.exists(OUT) else {}
    now = time.time()
    fixtures = {}
    for b in bets.values():
        if b.get("fx") and now - 14 * 86400 < b.get("ts", 0) < now - 2.5 * 3600:
            fixtures[b["fx"]] = b
    memo = {}
    found = miss = 0
    for fx, b in fixtures.items():
        if fx in out:
            continue
        code = CODES.get(b.get("league"))
        if not code:
            continue
        ko = datetime.fromtimestamp(b["ts"], timezone.utc)
        best = None
        for day in {(ko + timedelta(days=d)).strftime("%Y%m%d") for d in (-1, 0)}:
            for ev in scoreboard(code, day, memo):
                comp = (ev.get("competitions") or [{}])[0]
                if not ((comp.get("status") or ev.get("status") or {}).get("type") or {}).get("completed"):
                    continue
                try:
                    et = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).timestamp()
                except (KeyError, ValueError):
                    continue
                if abs(et - b["ts"]) > 3 * 3600:
                    continue
                cs = {c.get("homeAway"): c for c in comp.get("competitors") or []}
                if "home" not in cs or "away" not in cs:
                    continue
                s1 = sim(b["hn"], cs["home"]["team"].get("displayName", ""))
                s2 = sim(b["an"], cs["away"]["team"].get("displayName", ""))
                score = s1 + s2 - abs(et - b["ts"]) / 86400
                if min(s1, s2) >= 0.35 and max(s1, s2) >= 0.6 and (best is None or score > best[0]):
                    best = (score, ev, cs)
        if not best:
            miss += 1
            print("  ESPN sem jogo:", b["league"], b["hn"], "x", b["an"], ko.isoformat(), flush=True)
            continue
        _, ev, cs = best
        try:
            hg, ag = int(cs["home"]["score"]), int(cs["away"]["score"])
        except (KeyError, ValueError, TypeError):
            continue
        summ = get(API.format(code=code, what="summary") + f"?event={ev['id']}") or {}
        teams = {t.get("homeAway"): t for t in (summ.get("boxscore") or {}).get("teams") or []}
        c = t = None
        if "home" in teams and "away" in teams:
            ch, ca = stat(teams["home"], "wonCorners"), stat(teams["away"], "wonCorners")
            if ch is not None and ca is not None and ch + ca > 0:  # 0-0 corners on ESPN usually means "no data"
                c = [ch, ca, -1, -1]
            sh = [stat(teams[s], "totalShots") for s in ("home", "away")]
            so = [stat(teams[s], "shotsOnTarget") for s in ("home", "away")]
            if None not in sh and None not in so:
                t = [[sh[0], so[0]], [sh[1], so[1]]]
        out[fx] = {"ts": b["ts"], "h": b["h"], "a": b["a"], "hg": hg, "ag": ag, "c": c, "t": t, "espn": ev["id"],
                   "names": [cs["home"]["team"].get("displayName"), cs["away"]["team"].get("displayName")]}
        found += 1
        time.sleep(0.3)
    out = {k: v for k, v in out.items() if v.get("ts", 0) > now - 30 * 86400}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w"), ensure_ascii=False, separators=(",", ":"))
    print(f"ESPN: {found} resultados novos, {miss} jogos não encontrados, {len(out)} no total", flush=True)


if __name__ == "__main__":
    sys.exit(main())
