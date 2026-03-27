"""
Reddit Pain Point Discovery Tool

Uses Lightpanda headless browser (via CDP) to browse Reddit and extract real user
pain points. Falls back to Reddit's public JSON API when Lightpanda is unavailable.

Each discovered pain point is validated via web search before being returned,
ensuring only real, monetizable opportunities surface.

Lightpanda server must be running on localhost:9222 for browser mode:
  ./lightpanda serve --host 127.0.0.1 --port 9222

Install Lightpanda: see scripts/setup_lightpanda.sh
"""

from langchain_core.tools import tool
from typing import Dict, Any, List, Optional
import os
import json
import time
import re
import requests


# ─── Reddit JSON API (public, no auth needed) ──────────────────────────────

REDDIT_HEADERS = {
    "User-Agent": "ClawWork-PainPointFinder/1.0 (research tool)"
}

PAIN_SIGNALS = [
    "why is it so hard", "why can't i", "i hate", "so frustrated",
    "wish there was", "i wish", "anyone else struggle", "pain point",
    "is there a way to", "why doesn't", "why isn't there",
    "would pay for", "i'd pay", "terrible ux", "no good solution",
    "stuck on", "can't figure out", "waste hours", "manually doing",
    "there should be", "someone should build", "annoying that",
    "why do i have to", "takes forever", "biggest problem",
    "anyone else hate", "drives me crazy", "need a tool",
    "existing tools are", "nothing works for", "gap in the market",
]


def _fetch_reddit_json(subreddit: str, sort: str = "hot", limit: int = 25) -> List[Dict]:
    """Fetch posts from a subreddit via Reddit's public JSON API."""
    url = f"https://www.reddit.com/r/{subreddit}/{sort}.json?limit={limit}"
    try:
        resp = requests.get(url, headers=REDDIT_HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        posts = data.get("data", {}).get("children", [])
        return [p["data"] for p in posts if p.get("kind") == "t3"]
    except Exception as e:
        return []


def _fetch_reddit_search(query: str, subreddit: Optional[str] = None, limit: int = 25) -> List[Dict]:
    """Search Reddit posts by keyword via public JSON API."""
    base = f"https://www.reddit.com/r/{subreddit}/search.json" if subreddit else "https://www.reddit.com/search.json"
    params = {
        "q": query,
        "sort": "relevance",
        "limit": limit,
        "restrict_sr": "true" if subreddit else "false",
        "t": "year",
    }
    try:
        resp = requests.get(base, headers=REDDIT_HEADERS, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        posts = data.get("data", {}).get("children", [])
        return [p["data"] for p in posts if p.get("kind") == "t3"]
    except Exception as e:
        return []


def _fetch_post_comments(post_id: str, subreddit: str, limit: int = 10) -> List[str]:
    """Fetch top comments from a post via Reddit's public JSON API."""
    url = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}.json?limit={limit}&depth=1"
    try:
        resp = requests.get(url, headers=REDDIT_HEADERS, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        if len(data) < 2:
            return []
        comments = data[1].get("data", {}).get("children", [])
        texts = []
        for c in comments:
            body = c.get("data", {}).get("body", "")
            if body and body != "[deleted]" and len(body) > 20:
                texts.append(body[:500])
        return texts
    except Exception:
        return []


# ─── Lightpanda Browser (CDP via pyppeteer) ───────────────────────────────

def _lightpanda_available() -> bool:
    """Check if Lightpanda CDP server is running on localhost:9222."""
    try:
        resp = requests.get("http://127.0.0.1:9222/json", timeout=2)
        return resp.status_code == 200
    except Exception:
        return False


def _browse_reddit_lightpanda(subreddits: List[str], keywords: List[str], max_posts: int) -> List[Dict]:
    """
    Use Lightpanda browser via CDP (pyppeteer) to browse Reddit.
    Returns list of raw post dicts with title, body, url, comments.
    """
    try:
        import asyncio
        import pyppeteer

        async def _run():
            browser = await pyppeteer.connect(
                browserWSEndpoint="ws://127.0.0.1:9222"
            )
            page = await browser.newPage()
            await page.setUserAgent(REDDIT_HEADERS["User-Agent"])

            collected = []
            for sub in subreddits:
                for kw in keywords:
                    url = f"https://www.reddit.com/r/{sub}/search/?q={kw}&restrict_sr=1&sort=relevance&t=year"
                    try:
                        await page.goto(url, {"waitUntil": "networkidle0", "timeout": 20000})
                        # Extract page markdown via Lightpanda's LP.getMarkdown CDP command
                        try:
                            result = await page._client.send("LP.getMarkdown")
                            md = result.get("markdown", "")
                        except Exception:
                            md = await page.evaluate("() => document.body.innerText")

                        # Parse post links from markdown/text
                        links = re.findall(r"/r/\w+/comments/(\w+)/", md)
                        for post_id in links[:max_posts // len(subreddits)]:
                            collected.append({
                                "id": post_id,
                                "subreddit": sub,
                                "source": "lightpanda",
                                "raw_text": md[:2000],
                            })
                    except Exception:
                        continue

            await page.close()
            return collected

        return asyncio.get_event_loop().run_until_complete(_run())
    except ImportError:
        return []
    except Exception:
        return []


# ─── Pain Point Extraction ────────────────────────────────────────────────

def _score_pain_signal(text: str) -> int:
    """Count how many pain signal phrases appear in the text."""
    text_lower = text.lower()
    return sum(1 for signal in PAIN_SIGNALS if signal in text_lower)


def _extract_pain_points_from_posts(posts: List[Dict], niche: str) -> List[Dict]:
    """
    Filter posts that contain pain signals and structure them
    as pain point candidates.
    """
    candidates = []
    seen_titles = set()

    for post in posts:
        title = post.get("title", "")
        body = post.get("selftext", "") or post.get("raw_text", "")
        score = post.get("score", 0)
        url = post.get("url", "") or f"https://reddit.com/r/{post.get('subreddit', '')}/comments/{post.get('id', '')}"
        subreddit = post.get("subreddit", "unknown")
        post_id = post.get("id", "")

        if not title or title in seen_titles:
            continue
        seen_titles.add(title)

        combined = f"{title} {body}".lower()
        pain_score = _score_pain_signal(combined)

        # Only include if at least 1 pain signal found or title is clearly a complaint
        if pain_score == 0 and score < 50:
            continue

        # Fetch comments for enrichment
        comments = []
        if post_id and subreddit != "unknown":
            comments = _fetch_post_comments(post_id, subreddit, limit=5)
            time.sleep(0.5)  # Rate limit

        comment_pain = sum(_score_pain_signal(c) for c in comments)

        candidates.append({
            "title": title,
            "body": body[:800] if body else "",
            "subreddit": subreddit,
            "upvotes": score,
            "url": url,
            "pain_signal_count": pain_score + comment_pain,
            "top_comments": comments[:3],
            "niche": niche,
        })

    # Sort by pain signal strength + upvotes
    candidates.sort(key=lambda x: (x["pain_signal_count"] * 10 + min(x["upvotes"], 500)), reverse=True)
    return candidates


# ─── Opportunity Validation ───────────────────────────────────────────────

def _validate_with_web_search(pain_point: Dict) -> Optional[Dict]:
    """
    Validate a pain point by searching for:
    1. Existing solutions (if none → high opportunity)
    2. Market discussions (community proof)
    3. Willingness to pay signals

    Returns enriched opportunity dict or None if not viable.
    """
    try:
        from tavily import TavilyClient
        api_key = os.getenv("WEB_SEARCH_API_KEY") or os.getenv("TAVILY_API_KEY")
        if not api_key:
            return None
        client = TavilyClient(api_key=api_key)
    except ImportError:
        return None

    title = pain_point["title"]
    niche = pain_point["niche"]

    # Search 1: Existing solutions
    sol_query = f'tool software solution for "{title[:80]}" {niche}'
    try:
        sol_result = client.search(sol_query, max_results=5, include_answer=True)
        existing_solutions = [r["title"] for r in sol_result.get("results", [])[:3]]
        solution_answer = sol_result.get("answer", "")
    except Exception:
        existing_solutions = []
        solution_answer = ""

    # Search 2: Market validation — people asking for this
    mkt_query = f'reddit "{niche}" pain point frustration tool people want'
    try:
        mkt_result = client.search(mkt_query, max_results=3, include_answer=True)
        market_signals = mkt_result.get("answer", "")
    except Exception:
        market_signals = ""

    # Search 3: Willingness to pay
    wtp_query = f'"{niche}" users "would pay" OR "pay for" OR "subscription" tool problem'
    try:
        wtp_result = client.search(wtp_query, max_results=3)
        wtp_hits = len(wtp_result.get("results", []))
    except Exception:
        wtp_hits = 0

    # Score the opportunity (0–100)
    opportunity_score = 0

    # Fewer existing solutions = higher score
    if len(existing_solutions) == 0:
        opportunity_score += 40
    elif len(existing_solutions) <= 2:
        opportunity_score += 20
    else:
        opportunity_score += 5

    # Pain signal strength
    opportunity_score += min(pain_point["pain_signal_count"] * 5, 25)

    # Community upvotes proxy
    opportunity_score += min(pain_point["upvotes"] // 20, 15)

    # Willingness to pay signals
    opportunity_score += min(wtp_hits * 5, 20)

    # Threshold: only surface opportunities scoring >= 40
    if opportunity_score < 40:
        return None

    # Suggest business model based on niche + pain type
    body_lower = (pain_point["body"] + " ".join(pain_point["top_comments"])).lower()
    if any(w in body_lower for w in ["manual", "spreadsheet", "copy paste", "hours", "repetitive"]):
        model = "SaaS automation tool"
    elif any(w in body_lower for w in ["learn", "understand", "confusing", "teach", "guide"]):
        model = "Online course / educational product"
    elif any(w in body_lower for w in ["find", "search", "discover", "compare", "best"]):
        model = "Directory / marketplace / aggregator"
    elif any(w in body_lower for w in ["template", "checklist", "framework", "process"]):
        model = "Digital product / template marketplace"
    else:
        model = "Niche SaaS or consulting service"

    return {
        "title": title,
        "subreddit": f"r/{pain_point['subreddit']}",
        "upvotes": pain_point["upvotes"],
        "url": pain_point["url"],
        "pain_summary": pain_point["body"][:300] or title,
        "top_comments": pain_point["top_comments"][:2],
        "opportunity_score": opportunity_score,
        "existing_solutions": existing_solutions,
        "solution_gap": solution_answer[:300] if solution_answer else "No clear dominant solution found",
        "market_signal": market_signals[:200] if market_signals else "",
        "suggested_business_model": model,
        "validated": True,
    }


# ─── Main Tool Functions ──────────────────────────────────────────────────

@tool
def browse_reddit_pain_points(
    niche: str,
    subreddits: str,
    keywords: str = "frustrated wish hate struggle annoying",
    max_posts: int = 30,
    min_opportunity_score: int = 45,
) -> Dict[str, Any]:
    """
    Browse Reddit to discover real user pain points in a niche, then validate
    each one via web search. Only returns opportunities that pass validation.

    Uses Lightpanda headless browser (CDP) if running on localhost:9222,
    otherwise falls back to Reddit's public JSON API.

    Args:
        niche: The market niche to research (e.g. "freelance designers", "small business accounting")
        subreddits: Comma-separated subreddit names to search (e.g. "freelance,design,smallbusiness")
        keywords: Space-separated pain-signal keywords to search for (default: "frustrated wish hate struggle annoying")
        max_posts: Max posts to fetch per subreddit (default: 30)
        min_opportunity_score: Minimum validation score to include (0-100, default: 45)

    Returns:
        Dictionary with validated opportunities:
        {
            "success": True,
            "niche": "...",
            "total_posts_scanned": 87,
            "validated_opportunities": [
                {
                    "title": "Why is there no tool for X?",
                    "subreddit": "r/freelance",
                    "upvotes": 342,
                    "url": "https://reddit.com/...",
                    "pain_summary": "...",
                    "opportunity_score": 72,
                    "existing_solutions": ["Tool A", "Tool B"],
                    "solution_gap": "...",
                    "suggested_business_model": "SaaS automation tool",
                    "validated": True
                }
            ],
            "browser_mode": "lightpanda" | "reddit_json_api"
        }
    """
    if not niche or len(niche) < 3:
        return {"error": "niche must be at least 3 characters"}
    if not subreddits:
        return {"error": "subreddits must be a comma-separated list e.g. 'freelance,design'"}

    sub_list = [s.strip().lstrip("r/") for s in subreddits.split(",") if s.strip()]
    kw_list = [k.strip() for k in keywords.split() if k.strip()]
    max_posts = min(max(max_posts, 5), 100)

    all_posts: List[Dict] = []
    browser_mode = "reddit_json_api"

    # Try Lightpanda first
    if _lightpanda_available():
        browser_mode = "lightpanda"
        lp_posts = _browse_reddit_lightpanda(sub_list, kw_list[:3], max_posts)
        all_posts.extend(lp_posts)

    # Always supplement with Reddit JSON API (more reliable)
    for sub in sub_list:
        # Fetch hot posts for baseline
        hot_posts = _fetch_reddit_json(sub, sort="hot", limit=max_posts // len(sub_list))
        all_posts.extend(hot_posts)
        time.sleep(0.5)

        # Search for pain keywords
        for kw in kw_list[:3]:
            search_posts = _fetch_reddit_search(f"{kw} {niche}", subreddit=sub, limit=15)
            all_posts.extend(search_posts)
            time.sleep(0.5)

    # Also do a cross-subreddit search for the niche
    cross_posts = _fetch_reddit_search(f"{niche} {' '.join(kw_list[:2])}", limit=25)
    all_posts.extend(cross_posts)

    total_scanned = len(all_posts)
    if total_scanned == 0:
        return {
            "success": False,
            "error": "No posts found. Check subreddit names or try broader keywords.",
            "niche": niche,
            "subreddits_searched": sub_list,
        }

    # Extract candidates with pain signals
    candidates = _extract_pain_points_from_posts(all_posts, niche)

    if not candidates:
        return {
            "success": False,
            "message": "Posts found but no clear pain signals detected. Try different keywords.",
            "niche": niche,
            "total_posts_scanned": total_scanned,
            "tip": "Try keywords like: 'frustrating wish manual annoying broken missing'",
        }

    # Validate each candidate (top 15 only to limit API costs)
    validated = []
    for candidate in candidates[:15]:
        result = _validate_with_web_search(candidate)
        if result and result["opportunity_score"] >= min_opportunity_score:
            validated.append(result)
        time.sleep(0.3)

    validated.sort(key=lambda x: x["opportunity_score"], reverse=True)

    return {
        "success": True,
        "niche": niche,
        "subreddits_searched": sub_list,
        "browser_mode": browser_mode,
        "total_posts_scanned": total_scanned,
        "pain_point_candidates_found": len(candidates),
        "validated_opportunities": validated,
        "message": (
            f"Found {len(validated)} validated opportunities from {total_scanned} posts. "
            f"Each has been cross-checked for existing solutions and market demand."
            if validated
            else "No opportunities passed validation threshold. Lower min_opportunity_score or try different subreddits."
        ),
    }


@tool
def validate_single_opportunity(
    problem_statement: str,
    niche: str,
    check_competitors: bool = True,
) -> Dict[str, Any]:
    """
    Validate a single pain point or business idea via web search.
    Checks existing solutions, market demand, and willingness to pay.

    Use this when you already have a specific pain point in mind and want
    to validate it before recommending it.

    Args:
        problem_statement: The specific problem or pain point to validate
        niche: Market niche context (e.g. "e-commerce sellers", "HR managers")
        check_competitors: Whether to search for existing competing solutions (default: True)

    Returns:
        Dictionary with validation results:
        {
            "validated": True/False,
            "opportunity_score": 0-100,
            "existing_solutions": [...],
            "solution_gap": "...",
            "market_demand_signals": "...",
            "willingness_to_pay": "...",
            "suggested_business_model": "...",
            "recommendation": "PURSUE / SATURATED / NEEDS_MORE_RESEARCH"
        }
    """
    if not problem_statement or len(problem_statement) < 10:
        return {"error": "problem_statement must be at least 10 characters"}
    if not niche or len(niche) < 3:
        return {"error": "niche must be at least 3 characters"}

    try:
        from tavily import TavilyClient
        api_key = os.getenv("WEB_SEARCH_API_KEY") or os.getenv("TAVILY_API_KEY")
        if not api_key:
            return {"error": "WEB_SEARCH_API_KEY not set — cannot validate via web search"}
        client = TavilyClient(api_key=api_key)
    except ImportError:
        return {"error": "tavily-python not installed. Run: pip install tavily-python"}

    results = {}

    # 1. Existing solutions check
    if check_competitors:
        try:
            q = f'existing tools apps solutions for "{problem_statement[:80]}" {niche}'
            r = client.search(q, max_results=5, include_answer=True)
            results["existing_solutions"] = [x["title"] for x in r.get("results", [])[:5]]
            results["solution_gap"] = r.get("answer", "")[:400]
        except Exception as e:
            results["existing_solutions"] = []
            results["solution_gap"] = f"Search failed: {e}"

    # 2. Market demand — Reddit + forums
    try:
        q = f'site:reddit.com OR site:hackernews.com "{niche}" "{problem_statement[:60]}"'
        r = client.search(q, max_results=5)
        results["community_discussions"] = len(r.get("results", []))
        results["market_demand_signals"] = r.get("answer", "")[:300]
    except Exception:
        results["community_discussions"] = 0
        results["market_demand_signals"] = ""

    # 3. Willingness to pay
    try:
        q = f'{niche} problem "{problem_statement[:50]}" pay subscription pricing tool'
        r = client.search(q, max_results=3, include_answer=True)
        results["willingness_to_pay"] = r.get("answer", "")[:300]
        wtp_hits = len(r.get("results", []))
    except Exception:
        results["willingness_to_pay"] = ""
        wtp_hits = 0

    # Score
    score = 0
    n_solutions = len(results.get("existing_solutions", []))
    if n_solutions == 0:
        score += 40
    elif n_solutions <= 2:
        score += 25
    else:
        score += 5

    score += min(results.get("community_discussions", 0) * 8, 30)
    score += min(wtp_hits * 10, 30)

    if score >= 60:
        recommendation = "PURSUE"
    elif score >= 40:
        recommendation = "NEEDS_MORE_RESEARCH"
    else:
        recommendation = "SATURATED"

    # Business model suggestion
    p_lower = problem_statement.lower()
    if any(w in p_lower for w in ["automate", "manual", "repetitive", "save time"]):
        model = "SaaS automation tool"
    elif any(w in p_lower for w in ["find", "discover", "compare", "search"]):
        model = "Directory or aggregator platform"
    elif any(w in p_lower for w in ["learn", "understand", "teach", "training"]):
        model = "Online course or educational product"
    elif any(w in p_lower for w in ["template", "checklist", "framework"]):
        model = "Digital product / Gumroad"
    else:
        model = "Niche SaaS or agency service"

    return {
        "validated": score >= 40,
        "opportunity_score": score,
        "problem_statement": problem_statement,
        "niche": niche,
        "existing_solutions": results.get("existing_solutions", []),
        "solution_gap": results.get("solution_gap", ""),
        "community_discussions_found": results.get("community_discussions", 0),
        "market_demand_signals": results.get("market_demand_signals", ""),
        "willingness_to_pay": results.get("willingness_to_pay", ""),
        "suggested_business_model": model,
        "recommendation": recommendation,
        "message": (
            f"Opportunity score: {score}/100. Recommendation: {recommendation}. "
            f"{n_solutions} existing solution(s) found."
        ),
    }
