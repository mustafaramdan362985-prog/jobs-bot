#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reachability probe: which public job sources answer from a GitHub Actions runner?"""
import re
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CANDIDATES = [
    ("wuzzuf_api", "https://wuzzuf.net/api/search/job?page%5Bsize%5D=5"),
    ("bayt_html", "https://www.bayt.com/en/egypt/jobs/?q=mechanical+engineer"),
    ("bayt_rss", "https://www.bayt.com/en/egypt/jobs/rss/"),
    ("tanqeeb_root", "https://egypt.tanqeeb.com/"),
    ("tanqeeb_jobs", "https://egypt.tanqeeb.com/en/jobs/"),
    ("tanqeeb_ar", "https://egypt.tanqeeb.com/ar/jobs/"),
    ("tanqeeb_rss", "https://egypt.tanqeeb.com/rss"),
    ("jobzella_html", "https://www.jobzella.com/en/jobs"),
    ("jobzella_api", "https://www.jobzella.com/api/jobs?page=1"),
    ("forasna_html", "https://forasna.com/jobs"),
    ("forasna_api", "https://forasna.com/api/jobs"),
    ("gulftalent", "https://www.gulftalent.com/egypt/jobs"),
    ("indeed_eg", "https://eg.indeed.com/jobs?q=mechanical+engineer&l=Egypt"),
    ("careerjet_html", "https://www.careerjet.com.eg/jobs?s=mechanical+engineer"),
    ("careerjet_api", "http://public.api.careerjet.net/search?locale_code=en_EG&keywords=mechanical%20engineer&pagesize=10"),
    ("jooble_html", "https://eg.jooble.org/jobs-mechanical-engineer"),
    ("jooble_api", "https://jooble.org/api/"),
    ("adzuna_eg", "https://api.adzuna.com/v1/api/jobs/eg/search/1?results_per_page=5&what=engineer"),
    ("linkedin_guest", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=mechanical%20engineer&location=Egypt&start=0"),
    ("olx_jobs", "https://www.olx.com.eg/jobs/"),
    ("dubizzle_jobs", "https://www.dubizzle.com.eg/jobs/"),
    ("jobrapido_eg", "https://eg.jobrapido.com/"),
]

LINKISH = re.compile(r'href="[^"]*(?:/jobs?/|/job/|/jdp/|/vacanc|/careers?/)[^"]*"', re.I)
JOBWORD = re.compile(r"engineer|مهندس|maintenance|صيانة", re.I)


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, url, b"", dict(e.headers or {})
    except Exception as e:
        return 0, url, str(e).encode(), {}


def main():
    rows, detail = [], []
    for name, url in CANDIDATES:
        status, final, body, hdrs = fetch(url)
        text = body.decode("utf-8", "replace")
        links = len(LINKISH.findall(text))
        words = len(JOBWORD.findall(text))
        ctype = (hdrs.get("Content-Type") or "")[:40]
        server = (hdrs.get("Server") or "")[:20]
        cf = "cloudflare" if (hdrs.get("cf-ray") or "cloudflare" in server.lower()) else ""
        snippet = re.sub(r"\s+", " ", text)[:160]
        rows.append("| %s | %s | %d | %d | %d | %s | %s | %s |" % (
            name, status, len(text), links, words, ctype, server, cf))
        detail.append("\n### %s -> %s\nstatus=%s final=%s bytes=%d links=%d words=%d\nhead: %s\n"
                      % (name, url, status, final, len(text), links, words, snippet))
    out = ["# source probe", "",
           "| source | status | bytes | job-links | job-words | content-type | server | cf |",
           "|---|---|---|---|---|---|---|---|"] + rows + detail
    text = "\n".join(out)
    with open("probe.md", "w", encoding="utf-8") as f:
        f.write(text)
    print(text)


if __name__ == "__main__":
    main()
