"""Validate every query against EDF's introspected schema."""
import importlib.util, json, pathlib, sys
from graphql import build_client_schema, parse, validate
root = pathlib.Path(__file__).parent.parent
def load():
    d = json.load(open(root/"schema/schema.json"))["data"]
    d["__schema"].setdefault("directives", []); d["__schema"].setdefault("subscriptionType", None)
    return build_client_schema(d)
def queries():
    s = importlib.util.spec_from_file_location("q", root/"custom_components/edf_energy_plus/queries.py")
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m.ALL
if __name__ == "__main__":
    schema = load(); bad = 0
    for n, q in queries().items():
        errs = validate(schema, parse(q)); bad += len(errs)
        print("ok " if not errs else "BAD", n, *[e.message for e in errs], sep="\n    " if errs else " ")
    sys.exit(bool(bad))
