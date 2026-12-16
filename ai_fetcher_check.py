#!/usr/bin/env python3
"""ai-fetcher-check: can AI assistants read your site?

For each site it:
  1. reads robots.txt and works out, bot by bot, whether each AI crawler or
     live fetcher is allowed to fetch the page you name (RFC 9309 rules:
     exact user-agent groups, longest match wins, Allow beats Disallow on a tie);
  2. requests the page, robots.txt, sitemap.xml and llms.txt as itself, with an
     honest, named user agent, and records status, Cloudflare challenge header,
     size and visible text length.

It never sends another company's bot name. Real AI fetchers come from their
own IP ranges and may be treated differently by your CDN, so a 200 here is a
good sign, not proof. Your own server or CDN logs are the proof.

No dependencies. Python 3.8+.
"""
import argparse
import gzip
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

__version__ = "0.1.0"
UA = f"Mozilla/5.0 (compatible; ai-fetcher-check/{__version__}; +https://whichaisent.com)"

# (user-agent token, company, job)
BOTS = [
    ("GPTBot", "OpenAI", "training"),
    ("OAI-SearchBot", "OpenAI", "search index"),
    ("ChatGPT-User", "OpenAI", "live fetch"),
    ("ClaudeBot", "Anthropic", "training"),
    ("Claude-SearchBot", "Anthropic", "search index"),
    ("Claude-User", "Anthropic", "live fetch"),
    ("PerplexityBot", "Perplexity", "search index"),
    ("Perplexity-User", "Perplexity", "live fetch"),
    ("Google-Extended", "Google", "Gemini training/grounding (robots token only)"),
    ("Applebot-Extended", "Apple", "training (robots token only)"),
    ("CCBot", "Common Crawl", "training dataset"),
]


# ---------- robots.txt (RFC 9309) ----------

def parse_robots(text):
    """Return list of groups: (set of lowercased agents, [(allow: bool, path)])."""
    groups, agents, rules, last_was_agent = [], set(), [], False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            if not last_was_agent and (agents or rules):
                groups.append((agents, rules))
                agents, rules = set(), []
            agents.add(val.lower())
            last_was_agent = True
        elif key in ("allow", "disallow"):
            last_was_agent = False
            if agents and val:
                rules.append((key == "allow", val))
            # "Disallow:" with an empty value allows everything: no rule needed
        else:
            last_was_agent = False
    if agents or rules:
        groups.append((agents, rules))
    return groups


def _pattern_matches(pattern, path):
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    regex = "".join(".*" if c == "*" else re.escape(c) for c in pattern)
    return re.match(regex + ("$" if anchored else ""), path) is not None


def robots_verdict(groups, agent, path):
    """'allowed' / 'disallowed' plus which group applied ('named' or '*' or 'none')."""
    a = agent.lower()
    rules = [r for ags, rs in groups if a in ags for r in rs]
    which = "named"
    if not any(a in ags for ags, _ in groups):
        rules = [r for ags, rs in groups if "*" in ags for r in rs]
        which = "*" if any("*" in ags for ags, _ in groups) else "none"
    best = None  # (length, allow)
    for allow, pat in rules:
        if _pattern_matches(pat, path):
            length = len(pat.rstrip("$"))
            if best is None or length > best[0] or (length == best[0] and allow):
                best = (length, allow)
    return ("allowed" if best is None or best[1] else "disallowed"), which


# ---------- fetching ----------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _decode(body, encoding):
    encoding = (encoding or "").lower()
    try:
        if "gzip" in encoding:
            return gzip.decompress(body)
        if "deflate" in encoding:
            return zlib.decompress(body)
    except Exception:
        pass
    return body


def fetch(url, timeout=20, max_redirects=1):
    """GET url as ourselves, following up to max_redirects. Never raises."""
    hops, first_status = 0, None
    while True:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,text/plain,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
        })
        try:
            resp = _opener.open(req, timeout=timeout)
            status, headers, body = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, headers, body = e.code, e.headers, e.read()
        except Exception as e:  # DNS, timeout, TLS ...
            return {"url": url, "status": None, "error": type(e).__name__ + ": " + str(e)[:120]}
        if first_status is None:
            first_status = status
        if status in (301, 302, 303, 307, 308) and hops < max_redirects and headers.get("Location"):
            url = urllib.parse.urljoin(url, headers["Location"])
            hops += 1
            continue
        body = _decode(body, headers.get("Content-Encoding"))
        text = body.decode("utf-8", "replace")
        return {
            "url": url,
            "first_status": first_status,
            "status": status,
            "redirects": hops,
            "cf_mitigated": headers.get("cf-mitigated"),
            "server": headers.get("Server"),
            "content_type": (headers.get("Content-Type") or "").split(";")[0],
            "bytes": len(body),
            "visible_chars": visible_length(text) if "html" in (headers.get("Content-Type") or "") else None,
            "text": text,
        }


def curl_status(url, timeout=20):
    """Same URL, same user agent, but through curl. Some CDNs judge the client's
    connection fingerprint, so two honest non-browser clients can get different
    answers. Returns (status, cf_mitigated) or None if curl isn't installed."""
    import shutil
    import subprocess
    if not shutil.which("curl"):
        return None
    try:
        p = subprocess.run(["curl", "-s", "-o", "/dev/null", "-D", "-", "-m", str(timeout),
                            "-A", UA, "-w", "\n%{http_code}", url],
                           capture_output=True, text=True, timeout=timeout + 5)
    except Exception:
        return None
    lines = p.stdout.strip().splitlines()
    code = lines[-1] if lines else ""
    cf = next((l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("cf-mitigated:")), None)
    return (int(code) if code.isdigit() and code != "000" else None), cf


def client_info():
    """Which client libraries made the requests. A curl or Python update can change
    a CDN's answer with nothing changing on the site, so record them with each run."""
    import platform
    import ssl
    import shutil
    import subprocess
    info = {"python": platform.python_version(), "python_tls": ssl.OPENSSL_VERSION, "curl": None}
    if shutil.which("curl"):
        try:
            first = subprocess.run(["curl", "--version"], capture_output=True, text=True, timeout=5).stdout.splitlines()[0]
            info["curl"] = first.strip()
        except Exception:
            pass
    return info


def visible_length(html):
    html = re.sub(r"(?is)<(script|style|noscript|svg|template)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return len(re.sub(r"\s+", " ", text).strip())


def verdict(r):
    if r.get("status") is None:
        return "NO RESPONSE"
    s = r["status"]
    if r.get("cf_mitigated") == "challenge":
        return "CHALLENGED"
    if s == 200:
        if r.get("visible_chars") is not None and r["visible_chars"] < 200:
            return "OPEN BUT NEARLY EMPTY"
        return "OPEN"
    if s in (401, 403, 429, 503):
        return f"BLOCKED ({s})"
    if s == 404:
        return "NOT FOUND"
    return f"HTTP {s}"


# ---------- report ----------

def check(page_url, delay=1.0):
    parsed = urllib.parse.urlsplit(page_url if "://" in page_url else "https://" + page_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
    page_url = origin + path

    out = {"page": page_url, "checked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "user_agent": UA, "clients": client_info(), "fetches": {}, "robots": {}}
    for name, url in [("page", page_url), ("robots.txt", origin + "/robots.txt"),
                      ("sitemap.xml", origin + "/sitemap.xml"), ("llms.txt", origin + "/llms.txt")]:
        r = fetch(url)
        out["fetches"][name] = {k: v for k, v in r.items() if k != "text"}
        out["fetches"][name]["verdict"] = verdict(r)
        if name == "robots.txt":
            robots_text = r.get("text", "") if r.get("status") == 200 and "html" not in (r.get("content_type") or "") else None
        time.sleep(delay)

    c = curl_status(page_url)
    if c is not None:
        out["page_via_curl"] = {"status": c[0], "cf_mitigated": c[1]}
        time.sleep(delay)

    if robots_text is None:
        out["robots_note"] = "robots.txt not readable as text (missing, blocked or HTML): every bot is treated as allowed by robots rules"
        groups = []
    else:
        groups = parse_robots(robots_text)
    for token, company, job in BOTS:
        v, which = robots_verdict(groups, token, path)
        out["robots"][token] = {"company": company, "job": job, "robots": v, "rule_group": which}
    return out


def print_report(rep):
    print(f"\n{rep['page']}  ({rep['checked_utc']})")
    cl = rep.get("clients") or {}
    print(f"clients: Python {cl.get('python')} ({cl.get('python_tls')}); {cl.get('curl') or 'curl not found'}")
    print("\nFetched as our own named client (not as any AI bot):")
    for name, f in rep["fetches"].items():
        extra = []
        if f.get("first_status") and f.get("first_status") != f.get("status"):
            extra.append(f"first {f['first_status']}, {f['redirects']} redirect")
        if f.get("cf_mitigated"):
            extra.append(f"cf-mitigated: {f['cf_mitigated']}")
        if f.get("bytes") is not None:
            extra.append(f"{f['bytes']:,} bytes")
        if f.get("visible_chars") is not None:
            extra.append(f"{f['visible_chars']:,} visible chars")
        if f.get("error"):
            extra.append(f["error"])
        print(f"  {name:<12} {f['verdict']:<22} {'; '.join(extra)}")

    pc = rep.get("page_via_curl")
    if pc:
        cf = f"; cf-mitigated: {pc['cf_mitigated']}" if pc.get("cf_mitigated") else ""
        print(f"  {'page (curl)':<12} {'status ' + str(pc['status']):<22} same user agent, different client{cf}")

    print("\nrobots.txt rules for this page, per AI bot:")
    if rep.get("robots_note"):
        print("  note: " + rep["robots_note"])
    for token, r in rep["robots"].items():
        mark = "ok " if r["robots"] == "allowed" else "NO "
        src = "own group" if r["rule_group"] == "named" else ("falls back to *" if r["rule_group"] == "*" else "no rules")
        print(f"  {mark} {token:<18} {r['company']:<12} {r['job']:<45} {r['robots']} ({src})")

    page = rep["fetches"]["page"]
    print("\nReading it:")
    live = [t for t, r in rep["robots"].items() if r["job"] == "live fetch" and r["robots"] == "allowed"]
    if page["verdict"].startswith(("BLOCKED", "CHALLENGED", "NO RESPONSE")):
        if live:
            print(f"  robots.txt allows {', '.join(live)}, but the page itself refused a plainly labelled client.")
            print("  Check your bot protection / WAF rules and your CDN's AI-bot setting; then confirm in your logs")
            print("  whether the real fetchers get through (they come from their own IP ranges).")
        else:
            print("  The page refused a plainly labelled client, and robots.txt does not allow the live fetchers either.")
    elif page["verdict"] == "OPEN":
        print("  The page opens for a named non-browser client. If robots.txt allows the bots you want,")
        print("  the remaining question is what your CDN does with their IP ranges: check your logs.")
    else:
        print(f"  Page verdict: {page['verdict']}.")
    if pc and pc.get("status") is not None and (pc["status"] == 200) != (page.get("status") == 200):
        print(f"  The two clients got different answers (Python {page.get('status')}, curl {pc['status']}) with the")
        print("  same user agent. Your CDN is judging the connection itself, not just the bot's name, so")
        print("  whether a real AI fetcher gets in depends on how its client looks. Check your logs.")
    llms = rep["fetches"]["llms.txt"]
    if llms["verdict"] == "OPEN" and not page["verdict"].startswith("OPEN"):
        print("  Note: llms.txt loads but the page doesn't. The file for AI agents and the pages it")
        print("  points to are answering differently.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check whether AI crawlers and live fetchers can read a page.")
    ap.add_argument("urls", nargs="+", help="page URLs (or bare domains) to check")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1)")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)

    reports = [check(u, delay=args.delay) for u in args.urls]
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for rep in reports:
            print_report(rep)
    blocked = any(not r["fetches"]["page"]["verdict"].startswith("OPEN") for r in reports)
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
