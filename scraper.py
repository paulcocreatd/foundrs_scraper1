#!/usr/bin/env python3
"""
UK Business Reddit Scraper
Scrapes, collates, and categorises questions from UK business subreddits,
producing a self-contained HTML dashboard and a CSV export.

Usage:
    pip install -r requirements.txt
    python scraper.py
"""

from __future__ import annotations

import csv
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

import requests

# ==============================================================
# SECTION 1: CONFIGURATION
# ==============================================================

SUBREDDITS = [
    "smallbusinessuk",
    "selfemployeduk",
    "EntrepreneurUK",
    "freelanceuk",
]

SORT_MODES = ["hot", "new", "top"]

# Target per (subreddit × sort) combination — total ≈ 1,500 before dedup
TARGET_PER_SORT = 170

POSTS_PER_REQUEST = 100  # Reddit API max

RATE_LIMIT_DELAY = 1.5   # seconds between requests
RETRY_DELAY = 10.0       # seconds to wait after a 429

OUTPUT_DIR = "output"

USER_AGENT = "UKBusinessScraper/1.0 (open-source research tool)"
HEADERS = {"User-Agent": USER_AGENT}

# Reddit OAuth — used automatically when env vars are set (required for cloud/CI)
REDDIT_CLIENT_ID = os.environ.get("REDDIT_CLIENT_ID", "")
REDDIT_CLIENT_SECRET = os.environ.get("REDDIT_CLIENT_SECRET", "")


def get_headers() -> dict:
    """Return headers, using OAuth bearer token if credentials are available."""
    if REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET:
        try:
            auth = requests.auth.HTTPBasicAuth(REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET)
            resp = requests.post(
                "https://www.reddit.com/api/v1/access_token",
                auth=auth,
                data={"grant_type": "client_credentials"},
                headers={"User-Agent": USER_AGENT},
                timeout=15,
            )
            resp.raise_for_status()
            token = resp.json()["access_token"]
            print("  OAuth: authenticated successfully")
            return {"Authorization": f"bearer {token}", "User-Agent": USER_AGENT}
        except Exception as exc:
            print(f"  [WARN] OAuth failed ({exc}), falling back to unauthenticated")
    return HEADERS

CATEGORIES = {
    "Company Formation & Registration": [
        "sole trader", "limited company", " ltd ", "companies house",
        "incorporate", "incorporation", "register a business", "company formation",
        "llp", "partnership", "articles of association", "share capital",
        "dormant company", "dissolve", "strike off", "confirmation statement",
        "registered address", "set up a business", "start a company",
        "company structure", "business structure",
    ],
    "Tax & VAT": [
        "vat", "hmrc", "corporation tax", "self assessment", "self-assessment",
        "national insurance", "income tax", "tax return", "making tax digital",
        "mtd", "tax relief", "r&d tax", "capital gains", "dividend tax",
        "utr", "tax bill", "annual return", "tax code", "tax deduction",
        "paye tax", "small profits rate",
    ],
    "Accounting & Bookkeeping": [
        "accountant", "bookkeeping", "bookkeeper", "xero", "quickbooks",
        "sage ", "freeagent", "annual accounts", "year end accounts",
        "profit and loss", "p&l", "balance sheet", "cash flow statement",
        "invoicing", "invoice software", "payroll software",
        "management accounts", "retained earnings",
    ],
    "Legal & Compliance": [
        "gdpr", "ico ", "data protection", "terms and conditions",
        "trademark", "intellectual property", "copyright", "solicitor",
        "lawyer", "legal advice", "contract ", "nda", "non-disclosure",
        "small claims", "tribunal", "compliance", "regulation",
        "licence", "permit", "planning permission", "indemnity",
        "professional indemnity", "public liability",
    ],
    "Employment & HR": [
        "employee", "employer", "hiring", "staff", "redundancy",
        "dismissal", "employment contract", "minimum wage", "living wage",
        "holiday pay", "sick pay", "maternity", "paternity",
        "auto-enrolment", "workplace pension", "payroll", "paye",
        "disciplinary", "grievance", "settlement agreement",
        "zero hours", "apprentice",
    ],
    "Funding & Finance": [
        "funding", "startup loan", "business loan", "grant",
        "investment", "investor", "crowdfunding", "bounce back loan",
        "cbils", "seed enterprise", "seis", "eis ", "angel investor",
        "venture capital", " vc ", "equity", "overdraft",
        "british business bank", "innovate uk", "bootstrap",
    ],
    "Banking & Payments": [
        "business bank account", "business account", "banking",
        "stripe", "paypal", "square ", "sumup", "merchant services",
        "card reader", "starling", "monzo business", "tide bank",
        "revolut business", "direct debit", "standing order",
        "transaction fees", "payment processing",
    ],
    "Marketing & Sales": [
        "marketing", "social media", "instagram", "tiktok",
        "google ads", "facebook ads", "seo ", "content marketing",
        "email marketing", "mailchimp", "branding", "brand identity",
        "lead generation", "customer acquisition", "sales strategy",
        "cold outreach", "networking", "referral",
    ],
    "E-commerce & Technology": [
        "shopify", "woocommerce", "amazon seller", "ebay", "etsy",
        "e-commerce", "ecommerce", "online store", "dropshipping",
        "fulfilment", "inventory management", "pos system",
        "point of sale", "saas", "automation", "crm ",
    ],
    "Premises & Workspace": [
        "office space", "commercial premises", "coworking", "co-working",
        "commercial lease", "business rates", "rates relief",
        "planning permission", "retail space", "warehouse",
        "working from home", "home office", "serviced office",
    ],
    "Freelancing & Contracting": [
        "freelance", "contractor", "ir35", "outside ir35", "inside ir35",
        "personal service company", "umbrella company", "day rate",
        "statement of work", "consulting fee", "client contract",
        "portfolio career", "locum",
    ],
    "Importing & Exporting": [
        "import", "export", "customs duty", "tariff", "hmrc import",
        "eori number", "incoterms", "country of origin",
        "trade agreement", "supplier", "manufacturer",
        "dropship supplier", "freight", "international shipping",
        "brexit trade",
    ],
}

FALLBACK_CATEGORY = "General Business"


# ==============================================================
# SECTION 2: SCRAPING LAYER
# ==============================================================

def fetch_page(subreddit: str, sort: str, after: str | None = None, _retry: int = 0,
               headers: dict | None = None) -> dict | None:
    """Fetch one page of posts from Reddit JSON API. Returns parsed JSON or None on error."""
    # Use oauth.reddit.com when authenticated, otherwise www.reddit.com
    base = "https://oauth.reddit.com" if (headers and "Authorization" in headers) else "https://www.reddit.com"
    url = f"{base}/r/{subreddit}/{sort}.json"
    params: dict = {"limit": POSTS_PER_REQUEST}
    if after:
        params["after"] = after
    h = headers or HEADERS

    try:
        resp = requests.get(url, headers=h, params=params, timeout=15)
    except requests.RequestException as exc:
        print(f"  [ERROR] Network error fetching {url}: {exc}")
        return None

    if resp.status_code == 200:
        try:
            return resp.json()
        except (ValueError, KeyError) as exc:
            print(f"  [ERROR] JSON parse error from {url}: {exc}")
            return None
    elif resp.status_code == 429:
        if _retry == 0:
            print(f"  [WARN] Rate limited (429) — waiting {RETRY_DELAY}s then retrying...")
            time.sleep(RETRY_DELAY)
            return fetch_page(subreddit, sort, after, _retry=1, headers=headers)
        else:
            print(f"  [WARN] Rate limited again on {url} — skipping page")
            return None
    elif resp.status_code == 403:
        print(f"  [WARN] 403 Forbidden on r/{subreddit} — subreddit may be private")
        return None
    elif resp.status_code == 404:
        print(f"  [WARN] 404 Not Found on r/{subreddit} — subreddit may not exist")
        return None
    else:
        print(f"  [WARN] HTTP {resp.status_code} from {url}")
        return None


def scrape_subreddit(subreddit: str, sort: str, target: int, headers: dict | None = None) -> list[dict]:
    """Paginate through one subreddit/sort combination until target is reached."""
    posts: list[dict] = []
    after: str | None = None

    while len(posts) < target:
        data = fetch_page(subreddit, sort, after, headers=headers)
        time.sleep(RATE_LIMIT_DELAY)

        if data is None:
            break

        try:
            children = data["data"]["children"]
            after = data["data"]["after"]
        except (KeyError, TypeError):
            break

        if not children:
            break

        for child in children:
            p = child.get("data", {})
            if not p or child.get("kind") != "t3":
                continue
            if p.get("stickied"):
                continue

            posts.append({
                "id": p.get("id", ""),
                "title": p.get("title", ""),
                "body": (p.get("selftext") or "")[:800],
                "score": p.get("score", 0),
                "num_comments": p.get("num_comments", 0),
                "created_utc": p.get("created_utc", 0),
                "permalink": "https://www.reddit.com" + p.get("permalink", ""),
                "subreddit": p.get("subreddit", subreddit),
                "author": p.get("author", "[unknown]"),
                "flair": p.get("link_flair_text") or "",
                "upvote_ratio": round((p.get("upvote_ratio") or 0) * 100),
            })

        if not after:
            break

    return posts


def scrape_all() -> list[dict]:
    """Scrape all configured subreddits × sort modes and return combined raw posts."""
    all_posts: list[dict] = []
    headers = get_headers()

    for subreddit in SUBREDDITS:
        for sort in SORT_MODES:
            print(f"  Fetching r/{subreddit}/{sort}...", end=" ", flush=True)
            posts = scrape_subreddit(subreddit, sort, TARGET_PER_SORT, headers=headers)
            print(f"{len(posts)} posts")
            all_posts.extend(posts)

    return all_posts


# ==============================================================
# SECTION 3: PROCESSING LAYER
# ==============================================================

def deduplicate(posts: list[dict]) -> list[dict]:
    """Remove posts with duplicate IDs (same post scraped from multiple sort modes)."""
    seen: set[str] = set()
    unique: list[dict] = []
    for post in posts:
        pid = post["id"]
        if pid and pid not in seen:
            seen.add(pid)
            unique.append(post)
    removed = len(posts) - len(unique)
    print(f"  Deduplication: {len(posts)} → {len(unique)} posts ({removed} duplicates removed)")
    return unique


def categorize_post(post: dict) -> str:
    """Assign the first matching category by keyword scan of title + body."""
    text = (post["title"] + " " + post["body"]).lower()
    for category, keywords in CATEGORIES.items():
        if any(kw in text for kw in keywords):
            return category
    return FALLBACK_CATEGORY


def process_posts(raw_posts: list[dict]) -> list[dict]:
    """Deduplicate, categorize, sort, and enrich all posts."""
    posts = deduplicate(raw_posts)

    for post in posts:
        post["category"] = categorize_post(post)
        ts = post.get("created_utc", 0)
        post["date"] = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d") if ts else ""

    posts.sort(key=lambda p: p["score"], reverse=True)
    print(f"  Categorisation complete. {len(posts)} posts ready.")
    return posts


# ==============================================================
# SECTION 4: OUTPUT LAYER
# ==============================================================

def html_escape(s: str) -> str:
    """Escape special characters for safe HTML embedding."""
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
         .replace('"', "&quot;")
         .replace("'", "&#39;")
    )


def ensure_output_dir() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)


def write_csv(posts: list[dict], filepath: str) -> None:
    """Write all posts to a CSV file with BOM for Excel compatibility."""
    fieldnames = ["id", "title", "category", "subreddit", "score",
                  "num_comments", "date", "permalink", "author", "flair"]
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(posts)
    print(f"  CSV written: {filepath} ({len(posts)} rows)")


def build_html(posts: list[dict], timestamp: str) -> str:
    """Build a self-contained HTML dashboard string."""

    # --- Data aggregation ---
    per_subreddit: dict[str, int] = defaultdict(int)
    per_category: dict[str, int] = defaultdict(int)
    top_by_category: dict[str, list[dict]] = defaultdict(list)

    for p in posts:
        per_subreddit[p["subreddit"]] += 1
        per_category[p["category"]] += 1
        top_by_category[p["category"]].append(p)

    # Sort each category's posts by score and keep top 5
    for cat in top_by_category:
        top_by_category[cat] = sorted(top_by_category[cat], key=lambda x: x["score"], reverse=True)[:5]

    # Category order: defined categories first, then fallback
    category_order = list(CATEGORIES.keys()) + [FALLBACK_CATEGORY]
    sorted_categories = sorted(per_category.items(), key=lambda x: x[1], reverse=True)

    # --- Chart data ---
    chart_labels = json.dumps([c for c, _ in sorted_categories])
    chart_values = json.dumps([v for _, v in sorted_categories])
    chart_colours = json.dumps([
        "rgba(37,99,235,0.75)", "rgba(16,185,129,0.75)", "rgba(245,158,11,0.75)",
        "rgba(239,68,68,0.75)", "rgba(139,92,246,0.75)", "rgba(236,72,153,0.75)",
        "rgba(14,165,233,0.75)", "rgba(234,179,8,0.75)", "rgba(34,197,94,0.75)",
        "rgba(249,115,22,0.75)", "rgba(168,85,247,0.75)", "rgba(6,182,212,0.75)",
        "rgba(156,163,175,0.75)",
    ])

    # --- Stats banner ---
    subreddit_stats_html = "".join(
        f'<div class="stat-card sub-card"><div class="stat-num">{count}</div>'
        f'<div class="stat-label">r/{html_escape(sub)}</div></div>'
        for sub, count in sorted(per_subreddit.items(), key=lambda x: x[1], reverse=True)
    )

    # --- Category panels ---
    panels_html = ""
    for cat in category_order:
        if cat not in per_category:
            continue
        count = per_category[cat]
        top_posts = top_by_category.get(cat, [])
        items_html = "".join(
            f'<li><a href="{html_escape(p["permalink"])}" target="_blank" rel="noopener">'
            f'{html_escape(p["title"])}</a>'
            f' <span class="score-badge">↑{p["score"]}</span></li>'
            for p in top_posts
        )
        panels_html += f"""
        <div class="cat-card">
            <div class="cat-card-header">
                <h3>{html_escape(cat)}</h3>
                <span class="count-badge">{count} posts</span>
            </div>
            <ol class="top-posts">{items_html}</ol>
        </div>"""

    # --- Embed post data as JSON for JavaScript table ---
    js_posts = json.dumps([
        {
            "title": html_escape(p["title"]),
            "category": html_escape(p["category"]),
            "subreddit": html_escape(p["subreddit"]),
            "score": p["score"],
            "comments": p["num_comments"],
            "date": p["date"],
            "permalink": html_escape(p["permalink"]),
        }
        for p in posts
    ], ensure_ascii=False)

    generated_date = datetime.now().strftime("%d %B %Y at %H:%M")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>UK Business Reddit Report &mdash; {timestamp}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
<style>
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #f1f5f9; color: #1e293b; font-size: 15px; }}
  a {{ color: #2563eb; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}

  .container {{ max-width: 1280px; margin: 0 auto; padding: 24px 20px; }}

  /* Header */
  header {{ background: #1e293b; color: #fff; padding: 24px 20px; margin-bottom: 24px; }}
  header h1 {{ font-size: 1.6rem; font-weight: 700; }}
  header p {{ color: #94a3b8; margin-top: 6px; font-size: 0.9rem; }}

  /* Stats banner */
  .stats-banner {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 24px; }}
  .stat-card {{ background: #fff; border-radius: 10px; padding: 16px 20px; min-width: 130px;
               box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  .stat-card.main {{ border-left: 4px solid #2563eb; }}
  .stat-card.sub-card {{ border-left: 4px solid #10b981; }}
  .stat-num {{ font-size: 2rem; font-weight: 700; color: #1e293b; line-height: 1; }}
  .stat-label {{ font-size: 0.8rem; color: #64748b; margin-top: 4px; }}

  /* Sections */
  .section {{ background: #fff; border-radius: 10px; padding: 24px;
              box-shadow: 0 1px 3px rgba(0,0,0,.08); margin-bottom: 24px; }}
  .section h2 {{ font-size: 1.1rem; font-weight: 700; margin-bottom: 16px; color: #1e293b; }}

  /* Chart */
  .chart-wrapper {{ position: relative; height: 320px; }}

  /* Category panels grid */
  .panels-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; }}
  .cat-card {{ background: #fff; border-radius: 10px; padding: 16px;
               box-shadow: 0 1px 3px rgba(0,0,0,.08); border-top: 3px solid #2563eb; }}
  .cat-card-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }}
  .cat-card-header h3 {{ font-size: 0.9rem; font-weight: 700; color: #1e293b; }}
  .count-badge {{ background: #e0e7ff; color: #3730a3; border-radius: 12px;
                  padding: 2px 10px; font-size: 0.75rem; font-weight: 600; white-space: nowrap; }}
  .top-posts {{ padding-left: 18px; }}
  .top-posts li {{ margin-bottom: 6px; font-size: 0.82rem; line-height: 1.4; }}
  .top-posts a {{ color: #1d4ed8; }}
  .score-badge {{ color: #64748b; font-size: 0.75rem; }}

  /* Table section */
  .table-controls {{ display: flex; align-items: center; gap: 12px; margin-bottom: 14px; flex-wrap: wrap; }}
  .table-controls input {{ flex: 1; min-width: 220px; padding: 8px 12px; border: 1px solid #cbd5e1;
                            border-radius: 6px; font-size: 0.9rem; }}
  .table-controls input:focus {{ outline: 2px solid #2563eb; border-color: transparent; }}
  .result-count {{ color: #64748b; font-size: 0.85rem; white-space: nowrap; }}

  /* Category filter chips */
  .filter-chips {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }}
  .chip {{ padding: 4px 12px; border-radius: 20px; font-size: 0.78rem; font-weight: 500;
           cursor: pointer; border: 1px solid #cbd5e1; background: #f8fafc; color: #475569;
           transition: all 0.15s; }}
  .chip:hover, .chip.active {{ background: #2563eb; color: #fff; border-color: #2563eb; }}

  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
  th {{ background: #f8fafc; padding: 10px 12px; text-align: left; font-weight: 600;
        color: #475569; border-bottom: 2px solid #e2e8f0; white-space: nowrap; }}
  th.sortable {{ cursor: pointer; user-select: none; }}
  th.sortable::after {{ content: " ↕"; color: #94a3b8; font-size: 0.75rem; }}
  th.sort-asc::after {{ content: " ↑"; color: #2563eb; }}
  th.sort-desc::after {{ content: " ↓"; color: #2563eb; }}
  td {{ padding: 9px 12px; border-bottom: 1px solid #f1f5f9; vertical-align: top; }}
  tr:hover td {{ background: #f8fafc; }}
  .title-cell {{ max-width: 380px; }}
  .title-cell a {{ color: #1e293b; font-weight: 500; }}
  .title-cell a:hover {{ color: #2563eb; }}
  .cat-pill {{ display: inline-block; background: #e0e7ff; color: #3730a3; border-radius: 4px;
               padding: 2px 7px; font-size: 0.75rem; font-weight: 500; white-space: nowrap; }}
  .sub-pill {{ display: inline-block; background: #dcfce7; color: #166534; border-radius: 4px;
               padding: 2px 7px; font-size: 0.75rem; white-space: nowrap; }}
  .num {{ text-align: right; color: #475569; }}
  .view-link {{ font-size: 0.8rem; color: #2563eb; white-space: nowrap; }}

  footer {{ text-align: center; color: #94a3b8; font-size: 0.8rem; padding: 20px 0 40px; }}
</style>
</head>
<body>

<header>
  <div class="container" style="padding-top:0;padding-bottom:0;">
    <h1>UK Small Business &mdash; Reddit Question Tracker</h1>
    <p>Generated {generated_date} &bull; Data from r/smallbusinessuk, r/selfemployeduk, r/EntrepreneurUK, r/freelanceuk</p>
  </div>
</header>

<div class="container">

  <!-- Stats Banner -->
  <div class="stats-banner">
    <div class="stat-card main">
      <div class="stat-num">{len(posts)}</div>
      <div class="stat-label">Total Posts</div>
    </div>
    {subreddit_stats_html}
    <div class="stat-card" style="border-left:4px solid #f59e0b;">
      <div class="stat-num">{len(per_category)}</div>
      <div class="stat-label">Categories</div>
    </div>
  </div>

  <!-- Category Distribution Chart -->
  <div class="section">
    <h2>Posts by Category</h2>
    <div class="chart-wrapper">
      <canvas id="categoryChart"></canvas>
    </div>
  </div>

  <!-- Category Summary Panels -->
  <div class="section">
    <h2>Top Posts per Category</h2>
    <div class="panels-grid">
      {panels_html}
    </div>
  </div>

  <!-- All Posts Table -->
  <div class="section">
    <h2>All Posts</h2>
    <div class="table-controls">
      <input type="text" id="searchInput" placeholder="Search titles, categories, subreddits...">
      <span class="result-count" id="resultCount"></span>
    </div>
    <div class="filter-chips" id="filterChips"></div>
    <div class="table-wrap">
      <table id="postsTable">
        <thead>
          <tr>
            <th>Title</th>
            <th>Category</th>
            <th>Subreddit</th>
            <th class="sortable num" data-col="score">Score</th>
            <th class="sortable num" data-col="comments">Comments</th>
            <th class="sortable" data-col="date">Date</th>
            <th>Link</th>
          </tr>
        </thead>
        <tbody id="tableBody"></tbody>
      </table>
    </div>
  </div>

</div>

<footer>
  <p>Scraped from public Reddit posts &bull; For research purposes only</p>
</footer>

<script>
  // ---- Chart ----
  new Chart(document.getElementById('categoryChart'), {{
    type: 'bar',
    data: {{
      labels: {chart_labels},
      datasets: [{{
        label: 'Posts',
        data: {chart_values},
        backgroundColor: {chart_colours},
        borderRadius: 4,
      }}]
    }},
    options: {{
      responsive: true,
      maintainAspectRatio: false,
      plugins: {{
        legend: {{ display: false }},
        tooltip: {{ callbacks: {{ label: ctx => ' ' + ctx.parsed.y + ' posts' }} }}
      }},
      scales: {{
        y: {{ beginAtZero: true, grid: {{ color: '#f1f5f9' }} }},
        x: {{ ticks: {{ maxRotation: 40, minRotation: 40, font: {{ size: 11 }} }},
              grid: {{ display: false }} }}
      }}
    }}
  }});

  // ---- Table ----
  const ALL_POSTS = {js_posts};

  let currentFilter = '';
  let activeCat = '';
  let sortCol = 'score';
  let sortDir = 'desc';

  // Build category filter chips
  const cats = [...new Set(ALL_POSTS.map(p => p.category))].sort();
  const chipsEl = document.getElementById('filterChips');
  cats.forEach(cat => {{
    const chip = document.createElement('button');
    chip.className = 'chip';
    chip.textContent = cat;
    chip.onclick = () => {{
      activeCat = activeCat === cat ? '' : cat;
      document.querySelectorAll('.chip').forEach(c => c.classList.remove('active'));
      if (activeCat) chip.classList.add('active');
      renderTable();
    }};
    chipsEl.appendChild(chip);
  }});

  function getFiltered() {{
    const q = currentFilter.toLowerCase();
    return ALL_POSTS.filter(p => {{
      const matchText = !q || p.title.toLowerCase().includes(q)
        || p.category.toLowerCase().includes(q)
        || p.subreddit.toLowerCase().includes(q);
      const matchCat = !activeCat || p.category === activeCat;
      return matchText && matchCat;
    }});
  }}

  function getSorted(posts) {{
    return [...posts].sort((a, b) => {{
      let av = a[sortCol], bv = b[sortCol];
      if (sortCol === 'date') {{ av = av || ''; bv = bv || ''; }}
      else {{ av = +av || 0; bv = +bv || 0; }}
      return sortDir === 'asc' ? (av > bv ? 1 : -1) : (av < bv ? 1 : -1);
    }});
  }}

  function renderTable() {{
    const filtered = getFiltered();
    const sorted = getSorted(filtered);
    const tbody = document.getElementById('tableBody');
    tbody.innerHTML = sorted.map(p => `
      <tr>
        <td class="title-cell"><a href="${{p.permalink}}" target="_blank" rel="noopener">${{p.title}}</a></td>
        <td><span class="cat-pill">${{p.category}}</span></td>
        <td><span class="sub-pill">r/${{p.subreddit}}</span></td>
        <td class="num">${{p.score}}</td>
        <td class="num">${{p.comments}}</td>
        <td>${{p.date}}</td>
        <td><a class="view-link" href="${{p.permalink}}" target="_blank" rel="noopener">View &rarr;</a></td>
      </tr>`).join('');
    document.getElementById('resultCount').textContent = filtered.length + ' of ' + ALL_POSTS.length + ' posts';
  }}

  // Search
  document.getElementById('searchInput').addEventListener('input', e => {{
    currentFilter = e.target.value;
    renderTable();
  }});

  // Sort
  document.querySelectorAll('th.sortable').forEach(th => {{
    th.addEventListener('click', () => {{
      const col = th.dataset.col;
      if (sortCol === col) sortDir = sortDir === 'desc' ? 'asc' : 'desc';
      else {{ sortCol = col; sortDir = 'desc'; }}
      document.querySelectorAll('th.sortable').forEach(h => h.classList.remove('sort-asc', 'sort-desc'));
      th.classList.add(sortDir === 'asc' ? 'sort-asc' : 'sort-desc');
      renderTable();
    }});
  }});

  // Initial render
  renderTable();
</script>
</body>
</html>"""


def write_html(posts: list[dict], filepath: str, timestamp: str) -> None:
    html = build_html(posts, timestamp)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  HTML report written: {filepath}")


# ==============================================================
# SECTION 5: ENTRY POINT
# ==============================================================

def main() -> None:
    print("Reddit UK Business Scraper")
    print("=" * 44)
    ensure_output_dir()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    print("\nScraping subreddits...")
    raw_posts: list[dict] = []
    try:
        raw_posts = scrape_all()
    except KeyboardInterrupt:
        print("\n[INTERRUPTED] Writing partial results...")

    if not raw_posts:
        print("No posts collected. Exiting.")
        sys.exit(1)

    print(f"\nProcessing {len(raw_posts)} raw posts...")
    posts = process_posts(raw_posts)

    csv_path = os.path.join(OUTPUT_DIR, f"data_{timestamp}.csv")
    html_path = os.path.join(OUTPUT_DIR, f"report_{timestamp}.html")

    print("\nWriting output...")
    write_csv(posts, csv_path)
    write_html(posts, html_path, timestamp)

    print(f"\nDone! Open the report in your browser:")
    print(f"  {os.path.abspath(html_path)}")


if __name__ == "__main__":
    main()
