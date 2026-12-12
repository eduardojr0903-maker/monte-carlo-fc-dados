"""Compare BSD and FotMob team stats (xG, shots, on target, corners) on the matches both sources have (late November)."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bsd, corners
from collections import defaultdict
LIMIT = int(os.environ.get("CALIB_PER_LEAGUE", "12"))
rows = defaultdict(list)
for lid in bsd.LMAP:
    try:
        bsd.league(lid)
    except Exception as e:
        print("liga", lid, e); continue
    recs = bsd.fotmob_records(lid)
    cor = {}
    for f in __import__("glob").glob(os.path.join(bsd.ROOT, "data/cache/corners", f"{lid}_*.json")):
        cor.update(json.load(open(f)))
    n = 0
    for mid, e in list(bsd.IDX.items()):
        if e["_lid"] != lid or mid not in recs or not recs[mid].get("t") or str(e.get("status")) != "finished":
            continue
        if n >= LIMIT: break
        st = bsd.api(f"events/{e['id']}/stats/")
        if not st: continue
        S = st.get("stats") or {}
        r = recs[mid]
        for i, side in enumerate(("home", "away")):
            b = S.get(side) or {}
            f = r["t"][i]
            c = (cor.get(mid) or {}).get("c") or [-1, -1]
            rows[lid].append((f[2], bsd._num(b.get("expected_goals")), f[0], bsd._num(b.get("total_shots")), f[1], bsd._num(b.get("shots_on_target")), c[i], bsd._num(b.get("corner_kicks"))))
        n += 1
def summ(rs, label):
    import statistics as stt
    out = [label, len(rs) // 2]
    for j, name in ((0, "xG"), (2, "chutes"), (4, "no alvo"), (6, "escanteios")):
        pr = [(a, b) for a, b in ((r[j], r[j + 1]) for r in rs) if a is not None and b is not None and a >= 0]
        if len(pr) < 4: out.append(f"{name}: -"); continue
        fa, fb = [x for x, _ in pr], [y for _, y in pr]
        ratio = sum(fb) / max(1e-9, sum(fa))
        corr = stt.correlation(fa, fb) if len(set(fa)) > 1 and len(set(fb)) > 1 else float("nan")
        mad = sum(abs(x - y) for x, y in pr) / len(pr)
        out.append(f"{name}: BSD/FotMob {ratio:.3f} corr {corr:.3f} dif.média {mad:.2f}")
    print(" | ".join(map(str, out)), flush=True)
allr = []
for lid, rs in rows.items():
    summ(rs, lid); allr += rs
summ(allr, "TOTAL")
print("chamadas", bsd.STATE["calls"], "restantes", bsd.STATE["left"])
