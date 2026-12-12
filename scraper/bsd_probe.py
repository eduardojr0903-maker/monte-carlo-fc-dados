"""Probe of the Bzzoiro Sports Data API (prints structures to the log)."""
import json, os, requests
B = "https://sports.bzzoiro.com/api/v2/"
H = {"Authorization": "Token " + os.environ["BSD_KEY"]}
def get(path, **params):
    r = requests.get(B + path, headers=H, params=params, timeout=60)
    print("GET", path, params, r.status_code, len(r.content), {k: v for k, v in r.headers.items() if "limit" in k.lower()}, flush=True)
    return r.json() if r.ok else {}
lg = get("leagues/", limit=200)
print("== LEAGUES"); [print(" ", l["id"], "|", l["name"], "|", l.get("country"), "|", (l.get("current_season") or {}).get("id"), (l.get("current_season") or {}).get("name")) for l in lg.get("results", [])]
st = get("events/656636/stats/")
print("== STATS top keys", list(st)); 
for k, v in st.items():
    if isinstance(v, list): print("  list", k, len(v), json.dumps(v[:2], ensure_ascii=False)[:1500])
    elif isinstance(v, dict) and k != "stats": print("  dict", k, json.dumps(v, ensure_ascii=False)[:1500])
print("  stats keys", list((st.get("stats") or {}).keys()))
ps = get("events/656636/player-stats/")
print("== PLAYER STAT item", json.dumps((ps.get("player_stats") or [{}])[0], ensure_ascii=False))
lu = get("events/656636/lineups/")
print("== LINEUP player", json.dumps(((lu.get("lineups") or {}).get("home") or {}).get("players", [{}])[:2], ensure_ascii=False))
inc = get("events/656636/incidents/")
print("== INCIDENTS", json.dumps(inc.get("incidents", [])[:12], ensure_ascii=False)[:3000])
ev = get("events/656636/")
print("== EVENT keys", list(ev))
# upcoming match in Premier League (lineups predicted?)
up = get("events/", date_from="2026-12-13", date_to="2026-12-14", limit=200)
pl = [e for e in up.get("results", []) if "Premier" in json.dumps(e)][:1] or up.get("results", [])[:1]
if pl:
    e = pl[0]; print("== UPCOMING", e["id"], e["home_team"], e["away_team"], e["league_id"], e["status"])
    lu2 = get(f"events/{e['id']}/lineups/")
    print(json.dumps(lu2, ensure_ascii=False)[:2500])
    av = get(f"events/{e['id']}/availability/")
    print("== AVAIL", json.dumps(av, ensure_ascii=False)[:1500])
# whole season in one call?
s = get("events/", season_id=28, limit=200, status="finished")
print("== SEASON count", s.get("count"), "next", s.get("next"))
