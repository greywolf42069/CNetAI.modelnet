#!/usr/bin/env python3
"""Regenerate fs1071.js from the 1071.trade sitemap.

Fetch: https://1071.trade/sitemap.xml  (respects HTTPS_PROXY / http_proxy /
ALL_PROXY / all-caps variants; stdlib only).
Parse: <loc> URLs + optional <lastmod>; exclude the root/homepage.
Emit:  window.MODELNET_FS1071 = { generated, source, count, entries:[[path,date],...] }
path = URL path without leading slash (e.g. "03-HOMUNCLOPEDIA/Lunar/Crescent-Lunar-Knight").
Entries sorted by path. Prints the count. Exits nonzero on fetch failure.
"""
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

SITEMAP = "https://1071.trade/sitemap.xml"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fs1071.js")
SOURCE = "https://1071.trade"

PROXIES = [os.environ.get(k) for k in ("ALL_PROXY", "HTTPS_PROXY", "https_proxy", "http_proxy")]
PROXIES = [p for p in PROXIES if p]


def fetch(url, tries=3):
    """Fetch bytes with proxy-aware retries. Returns None if all attempts fail."""
    last = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": "modelnet-1071-index/1.0"})
        try:
            if PROXIES:
                proxy = PROXIES[attempt % len(PROXIES)]
                parsed = urllib.request.urlparse(proxy)
                if parsed.scheme in ("http", "https"):
                    opener = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                else:
                    opener = urllib.request.ProxyHandler()
            else:
                opener = urllib.request.ProxyHandler()
            with urllib.request.build_opener(opener).open(req, timeout=30) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001 - report, never invent entries
            last = e
            print(f"fetch attempt {attempt + 1}/{tries} failed: {e}", file=sys.stderr)
    print(f"ERROR: could not fetch {url}: {last}", file=sys.stderr)
    return None


def lastmod_dt(text):
    """Parse lastmod (ISO 8601) into YYYY-MM-DD; returns None on failure."""
    if not text:
        return None
    text = text.strip()
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.date().isoformat()
    except ValueError:
        return None


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def main():
    data = fetch(SITEMAP)
    if data is None:
        sys.exit("STOP: sitemap fetch failed; refusing to invent entries.")

    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        sys.exit(f"STOP: sitemap is not valid XML: {e}")

    # sitemapindex -> read each sitemap (respecting <loc>); plain sitemap -> direct.
    sitemaps = []
    if local_name(root.tag) == "sitemapindex":
        for node in root:
            if local_name(node.tag) != "sitemap":
                continue
            loc = None
            lastmod = None
            for child in node:
                name = local_name(child.tag)
                if name == "loc":
                    loc = (child.text or "").strip()
                elif name == "lastmod":
                    lastmod = (child.text or "").strip()
            if loc:
                sitemaps.append((loc, lastmod))
    else:
        sitemaps = [(SITEMAP, None)]

    entries = {}
    for url in ([SITEMAP] + [u for u, _ in sitemaps]):
        try:
            body = fetch(url) if url != SITEMAP else data
        except Exception:  # noqa: BLE001
            body = None
        if body is None:
            continue
        try:
            doc = ET.fromstring(body)
        except ET.ParseError as e:
            print(f"warning: skipping unparseable sitemap {url}: {e}", file=sys.stderr)
            continue
        for node in doc:
            if local_name(node.tag) != "url":
                continue
            loc = None
            lastmod = None
            for child in node:
                name = local_name(child.tag)
                if name == "loc":
                    loc = (child.text or "").strip()
                elif name == "lastmod":
                    lastmod = (child.text or "").strip()
            if not loc:
                continue
            try:
                parsed = urllib.request.urlparse(loc)
            except Exception:  # noqa: BLE001
                continue
            if parsed.scheme not in ("http", "https"):
                continue
            raw_path = parsed.path or "/"
            if raw_path in ("/", ""):
                continue  # exclude root/homepage
            if parsed.netloc == "":
                continue
            path = raw_path.lstrip("/")  # entries are path-without-leading-slash
            entries[path] = lastmod_dt(lastmod) or date.today().isoformat()

    if not entries:
        sys.exit("STOP: sitemap parsed but yielded zero entries; refusing to invent.")

    ordered = [[p, entries[p]] for p in sorted(entries)]
    generated = date.today().isoformat()
    js = (
        "/* AUTO-GENERATED by tools/update-1071-index.py — do not edit by hand. */\n"
        "window.MODELNET_FS1071 = {\n"
        '  generated: "' + generated + '",\n'
        '  source: "' + SOURCE + '",\n'
        '  count: ' + str(len(ordered)) + ",\n"
        "  entries: [\n"
        + ",\n".join('    [%s, %s]' % (_js_str(p), _js_str(d)) for p, d in ordered)
        + "\n  ]\n"
        "};\n"
    )
    # guard: no literal closing script tag inside the generated payload
    if "</script" in js.lower():
        sys.exit("error: generated fs1071.js contains a closing script tag; refusing to emit.")
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(js)
    print(f"fs1071.js written: {len(ordered)} entries")


def _js_str(s):
    return json.dumps(s, ensure_ascii=False)


if __name__ == "__main__":
    import json  # noqa: F401  (used by _js_str)
    main()