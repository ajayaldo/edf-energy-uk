"""Download EDF's published GraphQL schema to schema/schema.json. No login is needed."""
import json, pathlib, urllib.request
from graphql import get_introspection_query
URL = "https://api.edfgb-kraken.energy/v1/graphql/"
request = urllib.request.Request(URL, json.dumps({"query": get_introspection_query()}).encode(), {"Content-Type": "application/json"})
with urllib.request.urlopen(request, timeout=90) as response:
    body = json.load(response)
if not body.get("data"):
    raise SystemExit(f"EDF returned no schema: {body.get('errors')}")
path = pathlib.Path(__file__).with_name("schema.json")
path.write_text(json.dumps(body))
print("types:", len(body["data"]["__schema"]["types"]))
