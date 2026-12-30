"""Measures response times of the main screens.  python scripts/measure.py http://localhost:8080 <demo password>  (standard library only)"""
# ruff: noqa: S310 - the address is given by the person who runs the script
import http.cookiejar
import json
import statistics
import sys
import time
import urllib.request as u

base = sys.argv[1].rstrip("/") + "/api/v1"
o = u.build_opener(u.ProxyHandler({}), u.HTTPCookieProcessor(http.cookiejar.CookieJar()))
me = json.load(o.open(u.Request(base + "/auth/login", json.dumps({"email": "owner@demo.example.invalid", "password": sys.argv[2]}).encode(), {"Content-Type": "application/json"})))
head = {"X-Organization-ID": me["organizations"][0]["id"], "X-CSRF-Token": me["csrf_token"]}


def get(path):
    return json.load(o.open(u.Request(base + path, headers=head)))


project = next(p for p in get("/projects")["items"] if p["title"].startswith("Home-textile"))
company = get("/companies?q=load")["items"][0]
paths = ["/overview", "/companies?size=25", "/companies?q=duna&country=HU", f"/companies/{company['id']}", f"/projects/{project['id']}/companies?size=25", "/opportunities?size=25", "/opportunities?size=200", "/analytics", "/search?q=towels", "/duplicates", "/jobs"]
print(f"{'request':52} {'median ms':>10} {'slowest ms':>11}")
for path in paths:
    times = []
    for _ in range(15):
        t = time.perf_counter()
        get(path)
        times.append((time.perf_counter() - t) * 1000)
    label = path.replace(company["id"], "<id>").replace(project["id"], "<id>")
    print(f"{label:52} {statistics.median(times):10.0f} {max(times):11.0f}")
