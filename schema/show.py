import json,sys
d=json.load(open("schema.json"))["data"]["__schema"]; t={x["name"]:x for x in d["types"]}
def ty(x): 
    return x["name"] if x["name"] else ({"NON_NULL":"%s!","LIST":"[%s]"}[x["kind"]]%ty(x["ofType"]))
def show(n,full=True):
    x=t[n]; print("##",n,x["kind"],"poss:",[p["name"] for p in x["possibleTypes"] or []][:12])
    for f in x["fields"] or []:
        print("  ",f["name"]+("(DEP)" if f["isDeprecated"] else ""),"("+", ".join(a["name"]+":"+ty(a["type"]) for a in f["args"])+")" if f["args"] else "",":",ty(f["type"]),"-",(f["description"] or "").replace("\n"," ")[:110])
    for f in x["inputFields"] or []: print("   in",f["name"],ty(f["type"]))
    if x["enumValues"]: print("  ",[e["name"] for e in x["enumValues"]][:60])
def q(names):
    for f in t["Query"]["fields"]:
        if f["name"] in names: print("Q",f["name"],"("+", ".join(a["name"]+":"+ty(a["type"]) for a in f["args"])+")",":",ty(f["type"]),"-",(f["description"] or "").replace("\n"," ")[:400])
if __name__=="__main__":
    if sys.argv[1]=="q": q(sys.argv[2:])
    else: [show(n) if n in t else print("MISSING",n) for n in sys.argv[1:]]
