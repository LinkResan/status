#!/usr/bin/env python3
"""LinkResan uptime checker — runs every 5 minutes on GitHub Actions.

Checks (from the runner + Iranian vantage points via check-host.org):
  1. website      https://linkresan.ir/            → 200 + brand marker
  2. english      https://linkresan.ir/en          → 200
  3. api          https://linkresan-api.onrender.com/api/health → 200 JSON
  4. redirect     https://linkresan.ir/<probe>     → 404 proves the backend
                  redirect path is alive (503 = backend down)
  5. links        https://linkresan.ir/<real-code>  → 302 proves the
                  visitor-facing redirect path works (backend when up,
                  edge cache while Render is suspended)
  6. iran         check-host.org HTTP check from 5 Iranian nodes

Records results into data/uptime.json (5-min detail for 48h) and
data/uptime.json's "daily" map (per-day aggregates, 90 days), then opens /
updates / closes a GitHub issue labeled "incident" so the status page (GitHub
Pages) shows a clean incident timeline. The status page keeps working even
when linkresan.ir itself is unreachable because it is hosted on GitHub Pages.
"""
import json
import os
import sys
import time
import urllib.request
import urllib.error

RUNNING_IN_CI = bool(os.environ.get("CI"))


def http_get(url, timeout=25):
    started = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": "linkresan-status/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(64 * 1024)
            return True, response.status, int((time.time() - started) * 1000), body
    except urllib.error.HTTPError as error:
        return False, error.code, int((time.time() - started) * 1000), error.read(64 * 1024) if error.fp else b""
    except Exception as error:  # timeout, DNS, connection reset
        return False, 0, int((time.time() - started) * 1000), str(error).encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_get_manual(url, timeout=25):
    """GET without following redirects (a 302 is a success signal here)."""
    started = time.time()
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "linkresan-status/1.0"})
    try:
        with opener.open(req, timeout=timeout) as response:
            location = response.headers.get("Location", "")
            return True, response.status, int((time.time() - started) * 1000), location
    except urllib.error.HTTPError as error:
        location = error.headers.get("Location", "") if error.headers else ""
        return False, error.code, int((time.time() - started) * 1000), location
    except Exception as error:
        return False, 0, int((time.time() - started) * 1000), ""


def api_json(url, data=None, headers=None, timeout=30):
    if data is not None:
        body = json.dumps(data).encode()
    else:
        body = None
    merged = {"User-Agent": "linkresan-status/1.0 (uptime monitor; github.com/LinkResan/status)"}
    merged.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=merged)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode())


def check_website():
    ok, status, ms, body = http_get("https://linkresan.ir/")
    brand = b"LinkResan" in body or "لینک".encode() in body
    return {"ok": ok and status == 200 and brand, "code": status, "ms": ms}


def check_english():
    ok, status, ms, body = http_get("https://linkresan.ir/en")
    return {"ok": ok and status == 200 and b"LinkResan" in body, "code": status, "ms": ms}


def check_api():
    ok, status, ms, body = http_get("https://linkresan-api.onrender.com/api/health")
    healthy = False
    try:
        healthy = status == 200 and json.loads(body).get("status") == "success"
    except Exception:
        healthy = False
    return {"ok": healthy, "code": status, "ms": ms}


def check_redirect_engine():
    # An unknown code must return the backend's real 404. A 503 means the
    # redirect path / backend is down (this is exactly how the 2026-11-29
    # backend suspension showed up).
    ok, status, ms, body = http_get("https://linkresan.ir/linkresan-status-probe")
    return {"ok": status == 404, "code": status, "ms": ms}


# A real, active short code (present in the edge link map) used to verify the
# visitor-facing redirect path. 302 = healthy, whether served by the backend
# (normal) or by the edge cache (while Render is suspended). If this link is
# ever deleted, replace the code from the latest Edge Link Map Sync output.
LIVE_LINK_PROBE_CODE = "MKGi9M"


def check_short_links():
    ok, status, ms, location = http_get_manual(f"https://linkresan.ir/{LIVE_LINK_PROBE_CODE}")
    healthy = status >= 300 and status < 400 and bool(location)
    return {"ok": healthy, "code": status, "ms": ms}


IRAN_NODES = [
    "ir2.node.check-host.net",
    "ir4.node.check-host.net",
    "ir5.node.check-host.net",
    "ir7.node.check-host.net",
    "ir8.node.check-host.net",
]


def check_iran():
    """HTTP check of https://linkresan.ir/ from Iranian nodes via check-host.org."""
    if not RUNNING_IN_CI:
        # local manual runs skip the multi-vantage check to stay fast
        return {"ok": None, "code": 0, "ms": 0, "nodes": {}, "note": "skipped (local run)"}
    headers = {"Accept": "application/json"}
    try:
        api_url = "https://check-host.net/check-http?host=https%3A%2F%2Flinkresan.ir%2F"
        for node in IRAN_NODES:
            api_url += f"&node={node}"
        started = time.time()
        created = api_json(api_url, headers=headers)
        check_id = created.get("request_id")
        if not check_id:
            return {"ok": False, "code": 0, "ms": 0, "nodes": {}, "error": "no request_id"}
        nodes_result = {}
        for _ in range(7):
            time.sleep(4)
            result = api_json(f"https://check-host.net/check-result/{check_id}", headers=headers)
            for node, value in result.items():
                if value:
                    nodes_result[node] = value
            if len(nodes_result) >= len(IRAN_NODES):
                break
        ok_nodes = {}
        for node, value in nodes_result.items():
            try:
                entry = value[0]
                ok = bool(entry[0])
                latency_ms = int(float(entry[1]) * 1000) if ok else None
                ok_nodes[node] = {"ok": ok, "ms": latency_ms, "code": entry[2] if len(entry) > 2 else None}
            except Exception:
                ok_nodes[node] = {"ok": False, "ms": None, "code": None}
        ok_count = sum(1 for entry in ok_nodes.values() if entry["ok"])
        return {
            "ok": ok_count > 0 if ok_nodes else False,
            "code": 0,
            "ms": int((time.time() - started) * 1000),
            "nodes": ok_nodes,
            "okCount": ok_count,
            "total": len(IRAN_NODES),
        }
    except Exception as error:
        return {"ok": None, "code": 0, "ms": 0, "nodes": {}, "error": str(error)[:120]}


DETAIL_KEEP = 576  # 48h of 5-minute checks
DAY_KEEP = 90


def record_results(results):
    now = time.time()
    entry = {
        "t": int(now),
        "iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "site": results["site"],
        "en": results["en"],
        "api": results["api"],
        "redirect": results["redirect"],
        "links": results["links"],
        "iran": results["iran"],
    }
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uptime.json")
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception:
        data = {"checks": [], "daily": {}}
    checks = data.get("checks", [])
    checks.append(entry)
    checks = checks[-DETAIL_KEEP:]

    day = entry["iso"][:10]
    daily = data.get("daily", {})
    day_stats = daily.get(day) or {
        "n": 0, "ms": 0,
        "site_ok": 0, "site_fail": 0,
        "en_ok": 0, "en_fail": 0,
        "api_ok": 0, "api_fail": 0,
        "redirect_ok": 0, "redirect_fail": 0,
        "links_ok": 0, "links_fail": 0,
        "iran_ok": 0, "iran_fail": 0,
    }
    day_stats["n"] += 1
    day_stats["ms"] = (day_stats["ms"] * (day_stats["n"] - 1) + entry["site"]["ms"]) // day_stats["n"]
    # per-component daily tallies (the header cards show WEBSITE uptime; the
    # API/redirect state stays visible in the component list + incidents)
    for key in ("site", "en", "api", "redirect", "links"):
        ok = entry[key].get("ok") is True
        # setdefault: a day created before this component existed must not
        # crash the tally (KeyError) when the new key first appears.
        day_stats.setdefault(f"{key}_ok", 0)
        day_stats.setdefault(f"{key}_fail", 0)
        day_stats[f"{key}_ok" if ok else f"{key}_fail"] += 1
    iran_ok = entry["iran"].get("okCount", 0) > 0
    day_stats["iran_ok" if iran_ok else "iran_fail"] += 1
    daily[day] = day_stats
    # prune days
    for stale in list(daily.keys())[:-DAY_KEEP]:
        daily.pop(stale, None)

    data["checks"] = checks
    data["daily"] = daily
    json.dump(data, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return entry, path


def failed_components(entry):
    failed = []
    labels = {"site": "Website (linkresan.ir)", "en": "English site (/en)", "api": "API (api.linkresan.ir)", "redirect": "Backend redirect path (404 probe)", "links": "Real short links (edge-served)"}
    for key, label in labels.items():
        if entry[key].get("ok") is False:
            failed.append(label)
    if entry["iran"].get("okCount") == 0 and entry["iran"].get("ok") is False:
        failed.append("Iran reachability (all 5 Iranian nodes failing)")
    return failed


def sync_incident_issue(entry):
    """Open/update/close the incident issue using the workflow GITHUB_TOKEN."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY", "LinkResan/status")
    if not token or not RUNNING_IN_CI:
        return
    api = f"https://api.github.com/repos/{repo}/issues"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        open_issues = api_json(f"{api}?labels=incident&state=open&per_page=5", headers=headers)
        failed = failed_components(entry)
        stamp = entry["iso"]
        if failed:
            body_lines = [
                f"**Status at {stamp} (UTC)** — components down:",
                "",
                *[f"- {name}" for name in failed],
                "",
                f"- Website HTTP: {entry['site']['code']} in {entry['site']['ms']} ms",
                f"- API health: {entry['api']['code']} in {entry['api']['ms']} ms",
                f"- Redirect probe: HTTP {entry['redirect']['code']} (expect 404)",
                f"- Real short link probe: HTTP {entry['links']['code']} (expect 302)",
                f"- Iran nodes OK: {entry['iran'].get('okCount', 0)}/{entry['iran'].get('total', 5)}",
                "",
                "_This issue is managed automatically by the uptime checker and will be closed when all checks pass again._",
            ]
            if open_issues:
                number = open_issues[0]["number"]
                comment_url = f"{api}/{number}/comments"
                req = urllib.request.Request(comment_url, data=json.dumps({"body": "\n".join(body_lines)}).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=30).read()
            else:
                title = f"Incident {stamp[:10]}: " + ", ".join(failed[:3])
                payload = {"title": title, "body": "\n".join(body_lines), "labels": ["incident", "auto"]}
                req = urllib.request.Request(api, data=json.dumps(payload).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=30).read()
        elif open_issues:
            number = open_issues[0]["number"]
            comment = {"body": f"**Recovered at {stamp} (UTC)** — all checks green. Closing automatically."}
            req = urllib.request.Request(f"{api}/{number}/comments", data=json.dumps(comment).encode(), headers={**headers, "Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=30).read()
            req = urllib.request.Request(f"{api}/{number}", data=json.dumps({"state": "closed"}).encode(), headers={**headers, "Content-Type": "application/json"}, method="PATCH")
            urllib.request.urlopen(req, timeout=30).read()
    except Exception as error:
        print(f"incident sync failed (non-fatal): {error}")


def main():
    results = {
        "site": check_website(),
        "en": check_english(),
        "api": check_api(),
        "redirect": check_redirect_engine(),
        "links": check_short_links(),
        "iran": check_iran(),
    }
    entry, path = record_results(results)
    sync_incident_issue(entry)

    print("=== LinkResan uptime check ===")
    for key, value in results.items():
        ok = value.get("ok")
        print(f"  {key:8s} {'OK ' if ok else 'FAIL'} code={value.get('code')} {value.get('ms')}ms")
    if results["iran"].get("nodes"):
        print(f"  iran nodes ok: {results['iran'].get('okCount')}/{results['iran'].get('total')}")
    failed = failed_components(entry)
    print(f"failed components: {failed or 'none'}")
    print(f"recorded → {path}")


if __name__ == "__main__":
    sys.exit(main())
