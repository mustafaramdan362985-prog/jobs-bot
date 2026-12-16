#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mostafa's jobs bot - runs on GitHub Actions only (no server, no secrets, no paid anything).

What one run does (hourly):
  1. reads the newest jobs on Wuzzuf (public JSON the site itself uses, no login)
  2. filters them for his field (mechatronics / electrical / mechanical / maintenance / HVAC /
     site, experience starting 0-2 years, no technician, no government, Egypt only)
  3. writes new matches to data/jobs.json and docs/index.html (GitHub Pages)
  4. opens/updates one issue per day with the new jobs -> GitHub emails him
  5. at 9 AM Cairo it posts the daily report the same way

Modes: run (default) | probe (print what the source returns, change nothing) | daily (force report)
"""
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(ROOT, "state.json")
DOCS_PATH = os.path.join(ROOT, "index.html")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Safari/537.36")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
REPO = os.environ.get("GITHUB_REPOSITORY", "").strip()   # "owner/repo" inside Actions
SERVER_URL = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
OWNER, _, REPO_NAME = REPO.partition("/")
PAGES_URL = (os.environ.get("PAGES_URL", "").strip()
             or ("https://%s.github.io/%s/" % (OWNER.lower(), REPO_NAME)
                 if OWNER and REPO_NAME else
                 "https://mustafaramdan362985-prog.github.io/jobs-bot/"))

try:
    from zoneinfo import ZoneInfo
    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO = timezone(timedelta(hours=2))

FETCH_SIZE = 200     # newest jobs pulled from Wuzzuf per page (2 pages per run)
MAX_STORED = 300     # jobs kept in data/jobs.json
MAX_SEEN = 6000      # ids remembered for dedupe
MAX_IN_ISSUE = 25    # job lines per issue comment

# ---------------------------------------------------------------- filters
GOOD_WORDS = [
    "mechatronic", "ميكاترونكس", "ميكاترونيك",
    "electrical engineer", "electrical engineering", "مهندس كهرباء", "مهندس كهربية",
    "mechanical engineer", "mechanical engineering", "مهندس ميكانيكا",
    "maintenance engineer", "مهندس صيانة", "صيانة كهربائية", "صيانة ميكانيكية",
    "electrical maintenance", "mechanical maintenance",
    "automation", "أتمتة", "اتمتة", "أتمته",
    "instrumentation", "control engineer", "controls engineer", "plc",
    "hvac", "تكييف", "تبريد",
    "site engineer", "مهندس موقع",
    "power engineer", "مهندس قوى",
    "production engineer", "مهندس انتاج", "مهندس إنتاج",
    "reliability engineer", "field service engineer",
]
BAD_WORDS = [
    "technician", "فني", "فنى", "فنية", "فنية",
    "internship", "intern ", "trainee", "متطوع",
    "sales", "مبيعات", "accountant", "محاسب", "audit",
    "call center", "customer service", "كول سنتر", "خدمة العملاء",
    "driver", "سائق", "security guard", "أمن", "امن",
    "teacher", "مدرس", "nurse", "تمريض",
]
GOV_WORDS = ["ministry", "وزارة", "government", "حكومي", "حكومة", "armed forces",
             "police", "شرطة", "جيش", "القوات المسلحة"]


# ---------------------------------------------------------------- helpers
def now_local():
    return datetime.now(CAIRO)


def http_get(url, timeout=40):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def gh(method, path, payload=None):
    """GitHub REST call with the automatic Actions token (no secrets needed)."""
    if not GITHUB_TOKEN or not REPO:
        return None
    url = "https://api.github.com" + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + GITHUB_TOKEN,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "jobs-bot",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        print("github api %s %s -> %s %s" % (method, path, e.code,
                                             e.read().decode("utf-8", "replace")[:200]))
    except Exception as e:
        print("github api %s %s -> %r" % (method, path, e))
    return None


# ---------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("seen", {})
    st.setdefault("jobs", [])
    st.setdefault("last_run", "")
    st.setdefault("last_daily", "")
    st.setdefault("sources", {})
    st.setdefault("issues", {})
    return st


def save_state(st):
    st["seen"] = dict(list(st["seen"].items())[-MAX_SEEN:])
    st["jobs"] = st["jobs"][-MAX_STORED:]
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- source: Wuzzuf
def wuzzuf_jobs(size=FETCH_SIZE):
    """Newest jobs on Wuzzuf, newest first, from the public JSON its own site uses."""
    ids = []
    for page in (1, 2):                     # newest 2 pages = wider hourly coverage
        search = json.loads(http_get(
            "https://wuzzuf.net/api/search/job?page%5Bsize%5D=" + str(size)
            + "&page%5Bnumber%5D=" + str(page)))
        ids.extend([d.get("id") for d in search.get("data", []) if d.get("id")])
    ids = list(dict.fromkeys(ids))
    items = []
    for i in range(0, len(ids), 80):        # keep the query string short (414 otherwise)
        detail = json.loads(http_get(
            "https://wuzzuf.net/api/job?filter%5Bother%5D%5Bids%5D=" + ",".join(ids[i:i + 80])))
        items.extend(detail.get("data", []))
    company_ids = []
    for item in items:
        rel = (item.get("relationships") or {}).get("company") or {}
        cid = (rel.get("data") or {}).get("id")
        if cid and str(cid) not in company_ids:
            company_ids.append(str(cid))
    names = {}
    for i in range(0, len(company_ids), 80):
        try:
            comp = json.loads(http_get(
                "https://wuzzuf.net/api/company?filter%5Bid%5D=" + ",".join(company_ids[i:i + 80])))
            for c in comp.get("data", []):
                names[str(c.get("id"))] = clean((c.get("attributes") or {}).get("name"))
        except Exception as e:
            print("company lookup failed: %r" % e)
    out = []
    for item in items:
        a = item.get("attributes") or {}
        rel = (item.get("relationships") or {}).get("company") or {}
        cid = str((rel.get("data") or {}).get("id") or "")
        loc = a.get("location") or {}
        exp = a.get("workExperienceYears") or {}
        uri = a.get("uri") or ""
        out.append({
            "id": "wz-" + str(item.get("id")),
            "source": "Wuzzuf",
            "title": clean(a.get("title")),
            "company": names.get(cid, ""),
            "city": clean((loc.get("city") or {}).get("name")),
            "country": clean((loc.get("country") or {}).get("name") or "Egypt"),
            "level": clean((a.get("careerLevel") or {}).get("name")),
            "exp_min": exp.get("min"),
            "exp_max": exp.get("max"),
            "posted": a.get("postedAt") or "",
            "url": ("https://wuzzuf.net/" + uri) if uri else "",
            "blob": " ".join([clean(a.get("title")),
                              clean(a.get("requirements"))[:400],
                              " ".join(k.get("name", "") for k in (a.get("keywords") or []))]),
        })
    return out


# ---------------------------------------------------------------- filtering
def matches(job):
    title = (job.get("title") or "").lower()
    blob = ((job.get("title") or "") + " " + (job.get("blob") or "")).lower()
    if not title:
        return False
    if any(w in title for w in BAD_WORDS):
        return False
    if any(w in blob for w in GOV_WORDS):
        return False
    if not any(w in blob for w in GOOD_WORDS):
        return False
    if (job.get("country") or "Egypt").lower() not in ("egypt", "مصر", ""):
        return False
    lo, hi = job.get("exp_min"), job.get("exp_max")
    level = (job.get("level") or "").lower()
    entry = ("entry" in level) or ("fresh" in level) or ("intern" in level)
    if not isinstance(lo, int) or lo <= 0:
        return True                       # ads starting at 0 are always in
    if isinstance(hi, int) and hi >= 3 and lo >= 1:
        return False                      # 1-3, 2-5 ... out
    if lo >= 3:
        return False
    if lo == 2:
        return entry                      # 2 years only when advertised entry level
    if lo == 1:
        return entry or (isinstance(hi, int) and hi <= 2)
    return True


# ---------------------------------------------------------------- rendering
def md_line(job):
    bits = ["**%s**" % (job.get("title") or "")]
    meta = []
    if job.get("company"):
        meta.append(job["company"])
    if job.get("city"):
        meta.append(job["city"])
    if job.get("level"):
        meta.append(job["level"])
    if isinstance(job.get("exp_min"), int):
        meta.append("%d-%s yrs" % (job["exp_min"], job.get("exp_max") or "+"))
    if meta:
        bits.append(" — " + " · ".join(meta))
    if job.get("url"):
        bits.append("  \n[apply / تفاصيل](%s)" % job["url"])
    return "".join(bits)


def render_page(st):
    jobs = list(reversed(st.get("jobs") or []))
    rows = []
    for j in jobs[:120]:
        rows.append(
            '<li class="job"><a href="%s" target="_blank" rel="noopener">%s</a>'
            '<div class="meta">%s</div></li>' % (
                html.escape(j.get("url") or "#"),
                html.escape(j.get("title") or ""),
                html.escape(" · ".join([x for x in [
                    j.get("company"), j.get("city"), j.get("level"),
                    ("%s-%s سنة" % (j.get("exp_min"), j.get("exp_max") or "+"))
                    if isinstance(j.get("exp_min"), int) else ""
                ] if x]))))
    updated = st.get("last_run") or "لسه"
    page = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>وظايف مهندسين — آخر التحديثات</title>
<style>
  body{margin:0;background:#0f1216;color:#e8eef5;font:16px/1.6 -apple-system,"Segoe UI",Tahoma,sans-serif}
  main{max-width:760px;margin:0 auto;padding:32px 20px 64px}
  h1{font-size:24px;margin:0 0 4px}
  .sub{color:#8b9bad;font-size:14px;margin-bottom:24px}
  ul{list-style:none;padding:0;margin:0}
  .job{background:#161b22;border:1px solid #232b36;border-radius:12px;padding:14px 16px;margin-bottom:10px}
  .job a{color:#7cc4ff;text-decoration:none;font-weight:600}
  .meta{color:#93a4b8;font-size:13px;margin-top:4px}
  footer{margin-top:28px;color:#61707f;font-size:12px}
</style>
</head>
<body><main>
<h1>وظايف مهندسين — مصر</h1>
<div class="sub">ميكاترونكس · كهرباء · ميكانيكا · صيانة · تكييف · موقع — خبرة تبدأ من 0 لـ2 سنة<br>
آخر تحديث: %s</div>
<ul>
%s
</ul>
<footer>البوت بيفحص Wuzzuf كل ساعة ويحدّث الصفحة دي لوحده. لو مفيش وظايف جديدة، مفيش تغيير.</footer>
</main></body></html>
""" % (html.escape(updated), "\n".join(rows) or '<li class="job">مفيش نتايج لسه.</li>')
    os.makedirs(os.path.dirname(DOCS_PATH), exist_ok=True)
    with open(DOCS_PATH, "w", encoding="utf-8") as f:
        f.write(page)


# ---------------------------------------------------------------- issues
def ensure_daily_issue(st, day):
    """One issue per day; new jobs are added as comments so he gets one notification per batch."""
    key = day
    num = st.get("issues", {}).get(key)
    if num:
        chk = gh("GET", "/repos/%s/issues/%s" % (REPO, num))
        if chk and not chk.get("pull_request"):
            return num
    body = ("الوظايف المطابقة اللي نزلت النهاردة (%s).\n\n" % day
            + "الفلتر: مهندس ميكاترونكس/كهرباء/ميكانيكا/صيانة/تكييف/موقع — خبرة 0-2 — "
              "من غير فني أو حكومي — مصر.\n\n"
              "الصفحة: %s" % PAGES_URL)
    created = gh("POST", "/repos/%s/issues" % REPO, {
        "title": "وظايف جديدة — %s" % day,
        "body": body,
        "labels": ["jobs"],
    })
    if created and created.get("number"):
        st.setdefault("issues", {})[key] = created["number"]
        return created["number"]
    return None


def comment_jobs(st, jobs, day, daily=False):
    if not jobs and not daily:
        return
    num = ensure_daily_issue(st, day)
    if not num:
        return
    head = ("**تقرير الصبح** — %d وظيفة في آخر 24 ساعة" % len(jobs)) if daily \
        else ("**%d وظيفة جديدة** (%s)" % (len(jobs), now_local().strftime("%H:%M")))
    body = head + "\n\n"
    if jobs:
        body += "\n\n".join(md_line(j) for j in jobs[:MAX_IN_ISSUE])
        if len(jobs) > MAX_IN_ISSUE:
            body += "\n\n_و%s وظيفة كمان في الصفحة._" % (len(jobs) - MAX_IN_ISSUE)
    else:
        body += "_مفيش وظايف جديدة مطابقة في آخر 24 ساعة._"
    body += "\n\nالصفحة: %s" % PAGES_URL
    if daily:
        # @mention so GitHub always emails him, even on a thread he is not subscribed to
        body += "\n\n@%s" % OWNER
    gh("POST", "/repos/%s/issues/%s/comments" % (REPO, num), {"body": body})


# ---------------------------------------------------------------- run
def scan(st):
    jobs, sources = [], {}
    for name, fn in (("Wuzzuf", wuzzuf_jobs),):
        try:
            got = fn()
            jobs.extend(got)
            sources[name] = "تمام (%d وظيفة)" % len(got)
        except Exception as e:
            sources[name] = "فشل: %s" % str(e)[:120]
    stamp = now_local().isoformat(timespec="minutes")
    new = []
    for j in jobs:
        jid = j.get("id")
        if not jid or jid in st["seen"]:
            continue
        st["seen"][jid] = stamp
        if matches(j):
            j["added"] = stamp
            new.append(j)
            st["jobs"].append(j)
    st["last_run"] = now_local().strftime("%Y-%m-%d %H:%M") + " (القاهرة)"
    st["sources"] = sources
    if new:
        comment_jobs(st, new, now_local().strftime("%Y-%m-%d"))
    return new


def send_daily(st):
    since = (now_local() - timedelta(hours=24)).isoformat(timespec="minutes")
    recent = [j for j in (st.get("jobs") or []) if (j.get("added") or "") >= since]
    comment_jobs(st, recent, now_local().strftime("%Y-%m-%d"), daily=True)
    return len(recent)


def probe():
    try:
        got = wuzzuf_jobs()
    except Exception as e:
        print("[Wuzzuf] FAILED: %r" % e)
        return
    ok = [j for j in got if matches(j)]
    print("[Wuzzuf] fetched=%d matched=%d" % (len(got), len(ok)))
    for j in ok[:8]:
        print("   - %s | %s | %s | %s | exp=%s-%s | %s"
              % (j.get("title"), j.get("company"), j.get("city"), j.get("level"),
                 j.get("exp_min"), j.get("exp_max"), j.get("url")))
    if got:
        print("   first unfiltered: %s" % got[0].get("title"))


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "run").strip().lower()
    if mode == "probe":
        probe()
        return
    st = load_state()
    if mode == "daily":
        print("daily jobs:", send_daily(st))
        save_state(st)
        render_page(st)
        return
    new = scan(st)
    print("new jobs:", len(new))
    today = now_local().strftime("%Y-%m-%d")
    if now_local().hour >= 9 and st.get("last_daily") != today:   # catch up when GitHub delays the 09:00 run
        print("daily jobs:", send_daily(st))
        st["last_daily"] = today
    save_state(st)
    render_page(st)


if __name__ == "__main__":
    main()
