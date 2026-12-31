"""Send each query without a login: a well-formed one is refused only for lack of authorisation."""
import json, sys, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from check_queries import queries
V={"account":"A-00000000","forecastTo":"2027-06-30","start":"2026-12-28T00:00:00+00:00","end":"2026-12-30T00:00:00+00:00","tz":"Europe/London","property":"1","device":"00-00-00-00-00-00-00-00","filters":[{"electricityFilters":{"readingFrequencyType":"DAY_INTERVAL","readingDirection":"CONSUMPTION"}}]}
import re
def go(i):
    n,q=i
    v={k:V[k] for k in re.findall(r"\$(\w+):",q)}
    r=urllib.request.Request("https://api.edfgb-kraken.energy/v1/graphql/",json.dumps({"query":q,"variables":v}).encode(),{"Content-Type":"application/json"})
    try: b=json.load(urllib.request.urlopen(r,timeout=20))
    except urllib.error.HTTPError as e: return n,e.code,e.read()[:300]
    return n,[(e["message"][:110],e.get("extensions",{}).get("errorCode")) for e in b.get("errors",[])][:2]
with ThreadPoolExecutor(3) as p:
    for r in p.map(go,[(n,q) for n,q in queries().items() if n!="LOGIN"]): print(*r)
