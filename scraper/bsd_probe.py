"""One-off probe of the Bzzoiro Sports Data API: saves sample responses to probe_out/ (uploaded as a workflow artifact)."""
import json, os, sys, requests
B = "https://sports.bzzoiro.com/api/v2/"
H = {"Authorization": "Token " + os.environ["BSD_KEY"]}
os.makedirs("probe_out", exist_ok=True)
def get(path, name, **params):
    r = requests.get(B + path if not path.startswith("http") else path, headers=H, params=params, timeout=60)
    print(name, r.status_code, len(r.content), r.headers.get("X-RateLimit-Remaining"), flush=True)
    try: d = r.json()
    except Exception: d = {"_text": r.text[:3000]}
    json.dump(d, open(f"probe_out/{name}.json", "w"), ensure_ascii=False, indent=1)
    return d
r = requests.get("https://sports.bzzoiro.com/openapi.json", headers=H, timeout=60); open("probe_out/openapi.json", "wb").write(r.content); print("openapi", r.status_code, len(r.content))
get("leagues/", "leagues", limit=200)
ev = get("events/", "events_day", date_from="2026-12-06", date_to="2026-12-06", limit=200)
res = ev.get("results") if isinstance(ev, dict) else ev
fin = [e for e in (res or []) if str(e.get("status", "")).lower() in ("finished", "ft", "ended", "closed")] or (res or [])
if fin:
    eid = fin[0]["id"]
    get(f"events/{eid}/", "event")
    for sub in ("stats", "lineups", "incidents", "shotmap", "player-stats", "players"):
        get(f"events/{eid}/{sub}/", "event_" + sub)
get("events/", "events_upcoming", date_from="2026-12-13", date_to="2026-12-14", limit=200)
get("coverage/", "coverage")

def skel(x, depth=0, maxd=4):
    if depth > maxd: return "…"
    if isinstance(x, dict): return {k: skel(v, depth + 1) for k, v in list(x.items())[:40]}
    if isinstance(x, list): return [skel(x[0], depth + 1)] + ([f"+{len(x)-1}"] if len(x) > 1 else []) if x else []
    s = repr(x); return s[:60]
for f in sorted(os.listdir("probe_out")):
    if f == "openapi.json":
        o = json.load(open("probe_out/" + f))
        print("== PATHS"); [print(" ", p, list(v)) for p, v in o.get("paths", {}).items() if "/events" in p or "/leagues" in p or "/seasons" in p or "/teams" in p]
        for p in ("/api/v2/events/", "/api/v2/events/{id}/stats/"):
            g = o.get("paths", {}).get(p, {}).get("get", {})
            print("== PARAMS", p, [(q.get("name"), q.get("description", "")[:80]) for q in g.get("parameters", [])])
        continue
    d = json.load(open("probe_out/" + f))
    print("==", f); print(json.dumps(skel(d), ensure_ascii=False)[:6000])
lg = json.load(open("probe_out/leagues.json")); lg = lg.get("results", lg)
print("== LEAGUES"); [print(" ", l.get("id"), l.get("name"), l.get("country"), l.get("current_season")) for l in lg]
