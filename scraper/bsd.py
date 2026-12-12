"""Bzzoiro Sports Data (BSD) as the data source, shaped like FotMob's API so the rest of the pipeline is unchanged.

FotMob refuses direct requests since 2026-12-02. When BSD_KEY is set, collect.py replaces its `fm()` with `fm()`
from this module, which answers the three FotMob calls the pipeline makes:
  fm("leagues", id=L)            -> {"details", "allAvailableSeasons", "fixtures": {"allMatches"}} for the current season
  fm("matchDetails", matchId=M)  -> {"content": {"stats", "shotmap", "matchFacts", "lineup", "playerStats"}}
  fm("playerData", id=P)         -> None (positions stay as cached)

Ids: the history (2022 to 2026-11-30) uses FotMob ids, so BSD teams and players are mapped to them.
  teams   matched on the matches both sources have (same day, same score, similar names), majority vote;
  players matched by name (and shirt number) against the FotMob squad of the mapped team;
  unmatched ones get "b<BSD id>" (players) or 90 000 000 + BSD id (teams), kept in data/cache/bsd/.
Matches already in the FotMob cache keep their FotMob id; new ones get 900 000 000 + BSD event id, except upcoming
fixtures the robot already knows under a FotMob id (bets, league documents), which keep that id.
API budget: 7 500 requests a day; every response's "ratelimit" header gives what is left, and the module stops
fetching below RESERVE.
"""
import difflib
import glob
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(ROOT, "data", "cache", "bsd")
FOTMOB = os.path.join(ROOT, "data", "cache", "fotmob")
B = "https://sports.bzzoiro.com/api/v2/"
KEY = os.environ.get("BSD_KEY", "")
RESERVE = int(os.environ.get("BSD_RESERVE", "800"))
UPCOMING_DAYS = 8
MATCH_OFFSET = 900_000_000
TEAM_OFFSET = 90_000_000

# FotMob league id -> BSD league ids (Liga MX: Apertura and Clausura are separate BSD leagues)
LMAP = {268: [9], 8814: [34], 47: [1], 87: [3], 55: [4], 54: [5], 53: [6], 48: [12], 57: [10], 61: [2], 40: [14],
        71: [11], 64: [13], 140: [38], 86: [100], 146: [94], 110: [89], 38: [96], 69: [15], 46: [84], 135: [24],
        196: [25], 59: [54], 67: [26], 112: [85], 230: [19, 20], 130: [18], 223: [49]}
# xG calibration against FotMob on the matches both sources have (2026-11, ~12 matches per league): BSD's xG runs
# high in these leagues, so it is scaled down; where FotMob had no xG at all, BSD's xG is left out to keep the
# history consistent.
XG_SCALE = {140: 1 / 1.38, 223: 1 / 1.22}
XG_OFF = {110, 67}
POSN = {"G": 0, "D": 1, "M": 2, "F": 3}
SIT = {"assisted": "RegularPlay", "regular": "RegularPlay", "fast-break": "FastBreak", "corner": "FromCorner",
       "set-piece": "SetPiece", "throw-in-set-piece": "ThrowInSetPiece", "free-kick": "FreeKick", "penalty": "Penalty"}

S = requests.Session()
S.headers["Authorization"] = "Token " + KEY
STATE = {"left": None, "calls": 0}
_mem = {}
IDX = {}        # our match id -> BSD event dict
_events = None  # BSD events in the sync window, by BSD league id
_known = None   # FotMob fixture ids the robot already uses, for upcoming matches


# ------------------------------------------------------------------ http
def api(path, **params):
    if STATE["left"] is not None and STATE["left"] < RESERVE:
        raise RuntimeError(f"BSD: cota diária quase no fim ({STATE['left']} restantes)")
    url = path if path.startswith("http") else B + path
    for i in range(4):
        try:
            r = S.get(url, params=params if not path.startswith("http") else None, timeout=60)
        except requests.RequestException as e:
            if i == 3:
                raise
            time.sleep(3 + 5 * i)
            continue
        STATE["calls"] += 1
        m = re.search(r"r=(\d+)", r.headers.get("ratelimit", ""))
        if m:
            STATE["left"] = int(m.group(1))
        if r.status_code == 404:
            return None
        if r.status_code == 429:
            raise RuntimeError("BSD: cota diária esgotada (HTTP 429)")
        if r.status_code >= 500:
            time.sleep(3 + 5 * i)
            continue
        r.raise_for_status()
        return r.json()
    return None


def pages(path, **params):
    out = []
    d = api(path, limit=200, **params)
    while d:
        out += d.get("results") or []
        nxt = d.get("next")
        d = api(nxt) if nxt else None
    return out


# ------------------------------------------------------------------ state
def _load(name, default):
    p = os.path.join(DIR, name)
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _save(name, data):
    os.makedirs(DIR, exist_ok=True)
    with open(os.path.join(DIR, name), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))


TEAMS = _load("teams.json", {})      # str(fotmob lid) -> {bsd team id: fotmob team id}
PLAYERS = _load("players.json", {})  # bsd player id -> our player id
SEASONS = _load("seasons.json", {})  # str(fotmob lid) -> {"bsd": bsd season id, "fotmob": season string}


def save_state():
    _save("teams.json", TEAMS)
    _save("players.json", PLAYERS)
    _save("seasons.json", SEASONS)


# ------------------------------------------------------------------ names
def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return [w for w in re.sub(r"[^a-z0-9 ]", " ", s).split() if w not in {"fc", "cf", "sc", "ac", "afc", "cd", "ec", "club", "de", "da", "do", "fk", "sk", "if", "bk"}]


def sim(a, b):
    wa, wb = set(norm(a)), set(norm(b))
    if not wa or not wb:
        return 0.0
    jac = len(wa & wb) / len(wa | wb)
    return max(jac, difflib.SequenceMatcher(None, " ".join(sorted(wa)), " ".join(sorted(wb))).ratio())


def ts_of(iso):
    return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp())


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ FotMob cache helpers
def fotmob_season_file(lid):
    fs = sorted(glob.glob(os.path.join(FOTMOB, f"{lid}_*.json")), key=os.path.getmtime)
    return fs[-1] if fs else None


def season_from_file(path):
    s = os.path.basename(path)[:-5].split("_", 1)[1]
    return re.sub(r"^(\d{4})-(\d{4})", r"\1/\2", s)


def fotmob_records(lid):
    recs = {}
    for f in glob.glob(os.path.join(FOTMOB, f"{lid}_*.json")):
        try:
            recs.update(json.load(open(f, encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    return recs


def squads(lid):
    """FotMob team id -> {player id: {name, shirt, last}} from the cached matches (latest name and shirt)."""
    out = {}
    for r in sorted(fotmob_records(lid).values(), key=lambda r: r["ts"]):
        for p in r.get("p") or []:
            tid = r["h"] if p[2] == 0 else r["a"]
            out.setdefault(tid, {})[str(p[0])] = {"name": p[1], "shirt": str(p[10] if len(p) > 10 else ""), "last": r["ts"]}
    return out


# ------------------------------------------------------------------ events window
def known_fixtures():
    global _known
    if _known is not None:
        return _known
    _known = []
    bp = os.path.join(ROOT, "data", "autobets", "bets.json")
    if os.path.exists(bp):
        for b in json.load(open(bp, encoding="utf-8")).values():
            if b.get("fx") and b.get("h") and b.get("a"):
                _known.append((str(b["fx"]), str(b["h"]), str(b["a"]), int(b.get("ts") or 0)))
    for f in glob.glob(os.path.join(ROOT, "data", "db", "s*.json")):
        try:
            pack = json.loads(json.load(open(f, encoding="utf-8"))["pack"])
        except Exception:  # noqa: BLE001
            continue
        teams = pack.get("teams") or []
        for n in pack.get("next") or []:
            try:
                _known.append((str(n[0]), str(teams[n[2]][0]), str(teams[n[3]][0]), int(n[1])))
            except (IndexError, TypeError, ValueError):
                pass
    return _known


def window():
    """All BSD events from a few days before the oldest gap to UPCOMING_DAYS ahead, grouped by BSD league."""
    global _events
    if _events is not None:
        return _events
    now = time.time()
    last = []
    for lid in LMAP:
        f = fotmob_season_file(lid)
        if f:
            try:
                last.append(max(r["ts"] for r in json.load(open(f, encoding="utf-8")).values()))
            except ValueError:
                pass
    start = max(min(last or [now]) - 2 * 86400, now - 20 * 86400) if last else now - 4 * 86400
    start = min(start, now - 4 * 86400)
    evs = pages("events/", date_from=datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%d"),
                date_to=datetime.fromtimestamp(now + (UPCOMING_DAYS + 1) * 86400, timezone.utc).strftime("%Y-%m-%d"))
    _events = {}
    for e in evs:
        _events.setdefault(e.get("league_id"), []).append(e)
    print(f"BSD: {len(evs)} jogos na janela desde {utc(start)[:10]} ({STATE['calls']} chamadas, {STATE['left']} restantes hoje)", flush=True)
    return _events


# ------------------------------------------------------------------ team mapping
def map_teams(lid, bsd_events):
    """Map BSD team ids to FotMob ids for one league; new teams are mapped by name or given a synthetic id."""
    tm = TEAMS.setdefault(str(lid), {})
    need = {str(e[k]) for e in bsd_events for k in ("home_team_id", "away_team_id")} - set(tm)
    if not need:
        return tm
    recs = list(fotmob_records(lid).values())
    names = {}
    for r in recs:
        names[r["h"]] = r["hn"]
        names[r["a"]] = r["an"]
    votes = {}
    # matches both sources have: this season's finished BSD events (one paged call per season)
    seasons = {e.get("season_id") for e in bsd_events if e.get("season_id")}
    finished = []
    for sid in seasons:
        finished += [e for e in pages("events/", season_id=sid, status="finished")]
    by_day = {}
    for r in recs:
        by_day.setdefault(datetime.fromtimestamp(r["ts"], timezone.utc).date(), []).append(r)
    for e in finished:
        try:
            et, hs, as_ = ts_of(e["event_date"]), int(e["home_score"]), int(e["away_score"])
        except (TypeError, ValueError, KeyError):
            continue
        d0 = datetime.fromtimestamp(et, timezone.utc).date()
        for d in (d0, d0 - timedelta(days=1), d0 + timedelta(days=1)):
            for r in by_day.get(d, []):
                if (r["hg"], r["ag"]) != (hs, as_) or abs(r["ts"] - et) > 30 * 3600:
                    continue
                s1, s2 = sim(e["home_team"], r["hn"]), sim(e["away_team"], r["an"])
                if s1 + s2 >= 0.9 or max(s1, s2) >= 0.85:
                    votes.setdefault(str(e["home_team_id"]), {}).setdefault(r["h"], 0)
                    votes[str(e["home_team_id"])][r["h"]] += 1
                    votes.setdefault(str(e["away_team_id"]), {}).setdefault(r["a"], 0)
                    votes[str(e["away_team_id"])][r["a"]] += 1
    used = set(tm.values())
    bsd_names = {str(e[k + "_team_id"]): e[k + "_team"] for e in bsd_events + finished for k in ("home", "away")}
    for bt in sorted(votes, key=lambda x: -max(votes[x].values())):
        if bt in tm:
            continue
        ft, n = max(votes[bt].items(), key=lambda x: x[1])
        if n >= 2 and ft not in used:
            tm[bt] = ft
            used.add(ft)
    for bt in sorted(need - set(tm)):
        nm = bsd_names.get(bt, "")
        cands = sorted(((sim(nm, fn), ft) for ft, fn in names.items() if ft not in used), reverse=True)
        if cands and cands[0][0] >= 0.75:
            tm[bt] = cands[0][1]
        else:
            tm[bt] = str(TEAM_OFFSET + int(bt))
            print(f"  BSD: time novo sem par no FotMob: {nm} ({bt})", flush=True)
        used.add(tm[bt])
    save_state()
    return tm


# ------------------------------------------------------------------ player mapping
def map_player(bpid, name, shirt, ftid, squad_cache):
    bpid = str(bpid)
    if bpid in PLAYERS:
        return PLAYERS[bpid]
    sq = squad_cache.get(ftid) or {}
    taken = set(PLAYERS.values())
    best, score = None, 0.0
    for pid, info in sq.items():
        if pid in taken:
            continue
        s = sim(name, info["name"])
        if shirt and info.get("shirt") and str(shirt) == str(info["shirt"]):
            s += 0.15
        if s > score:
            best, score = pid, s
    PLAYERS[bpid] = best if best and score >= 0.8 else "b" + bpid
    return PLAYERS[bpid]


# ------------------------------------------------------------------ FotMob-shaped league
def season_name(lid, e):
    """FotMob-style season string for the BSD season of event e."""
    st = SEASONS.setdefault(str(lid), {})
    sid = str(e.get("season_id"))
    if sid in st:
        return st[sid]
    f = fotmob_season_file(lid)
    cur = season_from_file(f) if f else ""
    if not st and cur:   # first BSD season seen = FotMob's current season
        st[sid] = cur
    else:
        y = int(str(e.get("event_date"))[:4])
        cross = "/" in cur
        base = f"{y}/{y + 1}" if cross and int(str(e.get("event_date"))[5:7]) >= 7 else (f"{y - 1}/{y}" if cross else str(y))
        suf = cur.split(" - ", 1)[1] if " - " in cur else ""
        if lid == 230:
            suf = "Apertura" if int(str(e.get("event_date"))[5:7]) >= 7 else "Clausura"
        st[sid] = base + (" - " + suf if suf else "")
    save_state()
    return st[sid]


def league(lid):
    evs = []
    for bl in LMAP.get(lid, []):
        evs += window().get(bl, [])
    tm = map_teams(lid, evs) if evs else TEAMS.get(str(lid), {})
    recs = fotmob_records(lid)
    have = {}
    for mid, r in recs.items():
        have.setdefault((r["h"], r["a"]), []).append((r["ts"], mid))
    known = known_fixtures()
    f = fotmob_season_file(lid)
    cur = season_from_file(f) if f else ""
    seasons_seen = {}
    allm = []
    names = {}
    for r in recs.values():
        names[r["h"]], names[r["a"]] = r["hn"], r["an"]
    for e in evs:
        h, a = tm.get(str(e["home_team_id"])), tm.get(str(e["away_team_id"]))
        if not h or not a:
            continue
        et = ts_of(e["event_date"])
        stt = str(e.get("status") or "").lower()
        fin = stt == "finished" and e.get("home_score") is not None
        canc = stt in ("canceled", "cancelled", "postponed", "abandoned", "interrupted", "suspended")
        mid = None
        for ts, fm_id in have.get((h, a), []):
            if abs(ts - et) < 36 * 3600:
                mid = fm_id
        if not mid:
            for fx, kh, ka, kts in known:
                if (kh, ka) == (h, a) and abs(kts - et) < 36 * 3600:
                    mid = fx
                    break
        mid = mid or str(MATCH_OFFSET + int(e["id"]))
        IDX[mid] = dict(e, _lid=lid)
        sname = season_name(lid, e)
        seasons_seen[sname] = seasons_seen.get(sname, 0) + 1
        allm.append({"id": mid, "status": {"finished": fin, "cancelled": canc, "started": stt not in ("notstarted", "") and not fin,
                                           "utcTime": utc(et), "scoreStr": f"{e['home_score']} - {e['away_score']}" if fin else ""},
                     "home": {"id": h, "name": names.get(h) or e["home_team"], "shortName": names.get(h) or e["home_team"]},
                     "away": {"id": a, "name": names.get(a) or e["away_team"], "shortName": names.get(a) or e["away_team"]},
                     "_season": sname})
    season = max(seasons_seen, key=seasons_seen.get) if seasons_seen else cur
    hist = sorted({re.sub(r"^(\d{4})-(\d{4})", r"\1/\2", os.path.basename(p)[len(str(lid)) + 1:-5])
                   for p in glob.glob(os.path.join(ROOT, "data", "cache", "history", f"{lid}_*.json"))})
    return {"details": {"selectedSeason": season, "name": "BSD", "country": ""},
            "allAvailableSeasons": sorted(set(hist) | {season, cur} - {""}),
            "fixtures": {"allMatches": [m for m in allm if m["_season"] == season]}}


# ------------------------------------------------------------------ FotMob-shaped match details
def _num(x):
    if isinstance(x, dict):
        x = x.get("value")
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


TEAM_KEYS = {"total_shots": "total_shots", "ShotsOnTarget": "shots_on_target", "expected_goals": "expected_goals",
             "corners": "corner_kicks", "BallPossesion": "ball_possession", "passes": "passes", "accurate_passes": "accurate_passes",
             "long_balls_accurate": "long_balls", "accurate_crosses": "crosses", "aerials_won": "aerial_duels",
             "matchstats.headers.tackles": "total_tackles", "interceptions": "interceptions", "fouls": "fouls",
             "clearances": "clearances", "dribbles_succeeded": "dribbles", "Offsides": "offsides", "big_chance": "big_chances",
             "keeper_saves": "goalkeeper_saves", "yellow_cards": "yellow_cards"}


def _period(h, a, extra=None):
    st = []
    for k, bk in TEAM_KEYS.items():
        vh, va = _num((h or {}).get(bk)), _num((a or {}).get(bk))
        if vh is not None and va is not None:
            st.append({"key": k, "title": k, "rawStats": [{"value": vh}, {"value": va}]})
    for k, (vh, va) in (extra or {}).items():
        st.append({"key": k, "title": k, "rawStats": [{"value": vh}, {"value": va}]})
    return {"stats": [{"stats": st}]}


def details(mid):
    if mid in _mem:
        return _mem[mid]
    e = IDX.get(str(mid))
    if not e:
        return None
    eid = e["id"]
    lid = e["_lid"]
    tm = TEAMS.get(str(lid), {})
    hid, aid = int(tm[str(e["home_team_id"])]), int(tm[str(e["away_team_id"])])
    fin = str(e.get("status")).lower() == "finished"
    xs = 0.0 if lid in XG_OFF else XG_SCALE.get(lid, 1.0)
    cpath = os.path.join(DIR, "events", f"{eid}.json")
    if os.path.exists(cpath):
        c = json.load(open(cpath, encoding="utf-8"))
        fresh = c.get("fin") or (time.time() - c.get("at", 0) < (2 * 3600 if ts_of(e["event_date"]) - time.time() < 36 * 3600 else 20 * 3600))
        if fresh and (c.get("fin") or not fin):
            _mem[mid] = c["d"]
            return c["d"]
    lu = api(f"events/{eid}/lineups/") or {}
    stats = api(f"events/{eid}/stats/") if fin else None
    pst = api(f"events/{eid}/player-stats/") if fin else None
    inc = api(f"events/{eid}/incidents/") if fin else None
    sq = squads(lid)
    content = {}
    # lineup
    info = {}
    lineup = {"lineupType": "standard" if (lu.get("lineup_status") == "confirmed") else "predicted"}
    for side_key, side, ftid in (("home", "homeTeam", str(hid)), ("away", "awayTeam", str(aid))):
        L = (lu.get("lineups") or {}).get(side_key) or {}
        grp = {"formation": L.get("formation"), "starters": [], "subs": [], "unavailable": []}
        for g, key in (("players", "starters"), ("substitutes", "subs")):
            for p in L.get(g) or []:
                pid = map_player(p["id"], p.get("name"), p.get("jersey_number"), ftid, sq)
                pos = POSN.get(p.get("position"), 2)
                info[str(p["id"])] = (pid, p.get("name"), side_key, pos, key == "starters", p.get("jersey_number"))
                grp[key].append({"id": pid, "name": p.get("name"), "shirtNumber": p.get("jersey_number"),
                                 "usualPlayingPositionId": pos, "positionId": 11 if pos == 0 else None})
        for p in ((lu.get("unavailable_players") or {}).get(side_key) or []):
            pid = map_player(p["id"], p.get("name"), None, ftid, sq)
            grp["unavailable"].append({"id": pid, "name": p.get("name"),
                                       "unavailability": {"type": "injury" if p.get("status") == "injured" else (p.get("status") or ""),
                                                          "expectedReturn": p.get("reason") or ""}})
        lineup[side] = grp
    content["lineup"] = lineup
    if fin and stats:
        sst = stats.get("stats") or {}
        # opposition / own half passes per team, summed from the players
        half = {"opposition_half_passes": [0, 0], "own_half_passes": [0, 0]}
        for p in (pst or {}).get("player_stats") or []:
            i = 0 if p.get("team_id") == e["home_team_id"] else 1
            half["opposition_half_passes"][i] += p.get("total_opposition_half_passes") or 0
            half["own_half_passes"][i] += p.get("total_own_half_passes") or 0
        for side in ("home", "away"):
            v = _num((sst.get(side) or {}).get("expected_goals"))
            if v is not None:
                if xs:
                    sst[side]["expected_goals"] = round(v * xs, 3)
                else:
                    sst[side].pop("expected_goals", None)
        fh = sst.get("first_half") or {}
        content["stats"] = {"Periods": {"All": _period(sst.get("home"), sst.get("away"), half if any(half["opposition_half_passes"]) else None),
                                        "FirstHalf": _period(fh.get("home"), fh.get("away"))}}
        shots = []
        for s in stats.get("shotmap") or []:
            pid = info.get(str(s.get("player_id")), (None,))[0] or PLAYERS.get(str(s.get("player_id"))) or ("b" + str(s.get("player_id")))
            shots.append({"teamId": hid if s.get("home") else aid, "min": s.get("min"), "minAdded": s.get("added"),
                          "expectedGoals": round((s.get("xg") or 0) * xs, 4), "isOnTarget": s.get("type") in ("goal", "save"),
                          "eventType": "Goal" if s.get("type") == "goal" else "Miss", "isOwnGoal": False,
                          "situation": SIT.get(s.get("sit"), "RegularPlay"), "playerId": pid})
        content["shotmap"] = {"shots": shots}
    if fin:
        evs = []
        for x in reversed((inc or {}).get("incidents") or []):
            if x.get("type") == "goal" and x.get("home_score") is not None:
                evs.append({"type": "Goal", "time": x.get("minute"), "overloadTime": x.get("added_time"),
                            "newScore": [x.get("home_score"), x.get("away_score")], "isHome": x.get("is_home")})
            elif x.get("type") == "card" and str(x.get("card_type", "")).lower().replace("-", "").replace("_", "") in ("red", "yellowred"):
                evs.append({"type": "Card", "card": "Red", "time": x.get("minute"), "overloadTime": x.get("added_time"), "isHome": x.get("is_home")})
        content["matchFacts"] = {"events": {"events": evs}}
        ps = {}
        for p in (pst or {}).get("player_stats") or []:
            mins = p.get("minutes_played") or 0
            if not mins:
                continue
            ftid = str(hid) if p.get("team_id") == e["home_team_id"] else str(aid)
            meta = info.get(str(p["player_id"]))
            pid = meta[0] if meta else map_player(p["player_id"], "", None, ftid, sq)
            vals = {"minutes_played": mins, "total_shots": p.get("total_shots") or 0, "ShotsOnTarget": p.get("shots_on_target") or 0,
                    "expected_goals": round((p.get("expected_goals") or 0) * xs, 4), "expected_assists": p.get("expected_assists") or 0, "goals": p.get("goals") or 0}
            ps[pid] = {"name": meta[1] if meta else None, "teamId": int(ftid), "isGoalkeeper": bool(meta and meta[3] == 0),
                       "stats": [{"stats": {k: {"key": k, "stat": {"value": v}} for k, v in vals.items()}}]}
        content["playerStats"] = ps
    d = {"content": content}
    os.makedirs(os.path.dirname(cpath), exist_ok=True)
    json.dump({"at": time.time(), "fin": bool(fin and stats), "d": d}, open(cpath, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    _mem[mid] = d
    return d


def prune(days=12):
    for p in glob.glob(os.path.join(DIR, "events", "*.json")):
        if time.time() - os.path.getmtime(p) > days * 86400:
            os.remove(p)


# ------------------------------------------------------------------ entry point used by collect.py
def fm(path, **params):
    if path == "leagues":
        if params.get("season"):
            return None
        return league(int(params["id"]))
    if path == "matchDetails":
        try:
            return details(str(params["matchId"]))
        finally:
            save_state()
    return None


if __name__ == "__main__":
    # quick check: python scraper/bsd.py 268
    lid = int(sys.argv[1]) if len(sys.argv) > 1 else 268
    lg = league(lid)
    ms = lg["fixtures"]["allMatches"]
    print(lg["details"], len(ms), "jogos;", sum(m["status"]["finished"] for m in ms), "terminados")
    print("times mapeados:", len(TEAMS.get(str(lid), {})), "chamadas:", STATE["calls"], "restantes:", STATE["left"])
