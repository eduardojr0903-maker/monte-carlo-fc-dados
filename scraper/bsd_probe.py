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
