import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime
from urllib.parse import urlparse

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

# Load .env from the same directory as this script
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# --- Configuration ---
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SENT_POSTS_FILE = os.path.join(SCRIPT_DIR, "sent_posts.json")
SCREENSHOTS_DIR = os.path.join(SCRIPT_DIR, "screenshots")
LOCK_FILE = os.path.join(SCRIPT_DIR, ".zelpha.lock")
CLEAN_POST_JS_FILE = os.path.join(SCRIPT_DIR, "clean_post.js")

# Load the DOM cleanup script once at import time.
with open(CLEAN_POST_JS_FILE, "r", encoding="utf-8") as _f:
    CLEAN_POST_JS = _f.read()

# Telegram
TELEGRAM_ENABLED = os.environ.get("TELEGRAM_ENABLED", "false").lower() == "true"
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# Playwright settings
VIEWPORT = {"width": 430, "height": 932}
USER_AGENT = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


# --- Target loading ---
def load_targets():
    """Read target accounts from TARGETS env var. Returns list of profile URLs."""
    raw = os.environ.get("TARGETS", "")
    usernames = [u.strip().lstrip("@") for u in raw.split(",") if u.strip()]
    return [f"https://www.threads.com/@{u}" for u in usernames]


# --- Dedup persistence ---
def load_sent_posts():
    """Load already-processed post IDs from JSON file."""
    if not os.path.exists(SENT_POSTS_FILE):
        return {}
    with open(SENT_POSTS_FILE, "r") as f:
        return json.load(f)


def save_sent_posts(sent_posts):
    """Save processed post IDs to JSON file."""
    with open(SENT_POSTS_FILE, "w") as f:
        json.dump(sent_posts, f, indent=2)


# --- Username extraction ---
def extract_username(profile_url):
    """Extract username from a Threads profile URL like https://www.threads.com/@username."""
    path = urlparse(profile_url).path.strip("/")
    # path is like "@username"
    return path.lstrip("@")


# --- Post link extraction ---
def extract_post_links(page):
    """Extract all post links from the current page."""
    links = page.eval_on_selector_all(
        'a[href*="/post/"]',
        "els => els.map(el => el.href)"
    )
    # Deduplicate and normalize
    seen = set()
    unique_links = []
    for link in links:
        # Extract the canonical path: /@user/post/ID
        parsed = urlparse(link)
        path = parsed.path
        if path not in seen:
            seen.add(path)
            unique_links.append(f"https://www.threads.com{path}")
    return unique_links


def extract_post_id(post_url):
    """Extract the post ID from a post URL like https://www.threads.com/@user/post/ABC123."""
    match = re.search(r"/post/([^/?#]+)", post_url)
    return match.group(1) if match else post_url


# --- Scrolling to load more content ---
def scroll_to_load(page, scroll_count=5, delay=2):
    """Scroll down the page to trigger lazy-loaded content."""
    for _ in range(scroll_count):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(delay * 1000)


# --- Scraping functions ---
def scrape_profile_posts(page, profile_url):
    """Navigate to profile's Threads tab and extract post links."""
    print(f"  Scraping posts from: {profile_url}")
    page.goto(profile_url, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3000)
    scroll_to_load(page)
    return extract_post_links(page)


def scrape_profile_replies(page, profile_url):
    """Navigate to profile's Replies tab and extract post links.

    Only returns the target's own reply URLs (not the parent posts they replied to),
    to avoid duplicate screenshots with the parent post.
    """
    username = extract_username(profile_url)
    replies_url = profile_url.rstrip("/") + "/replies"
    print(f"  Scraping replies from: {replies_url}")
    page.goto(replies_url, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3000)
    scroll_to_load(page)
    all_links = extract_post_links(page)
    # Only keep links that are the target's own reply posts
    return [url for url in all_links if f"/@{username}/" in url]


# --- Screenshot ---
def take_post_screenshot(page, post_url, filepath, username):
    """Navigate to an individual post, clean up DOM, and take a screenshot.

    Returns True if screenshot was taken, False if skipped (target not found).
    """
    print(f"    Screenshotting: {post_url}")
    page.goto(post_url, wait_until="networkidle", timeout=60000)
    page.wait_for_timeout(3000)

    # Try to dismiss any login modals or popups
    try:
        close_btn = page.locator('[aria-label="Close"]')
        if close_btn.count() > 0:
            close_btn.first.click()
            page.wait_for_timeout(1000)
    except Exception:
        pass

    # Check if target username is visible on the page
    target_found = page.evaluate(
        "(u) => document.body.innerText.includes(u)",
        username,
    )
    if not target_found:
        print(f"    Skipped: @{username} not found on page")
        return False

    # Clean up DOM for a focused screenshot (see clean_post.js).
    status = page.evaluate(CLEAN_POST_JS, username)
    page.wait_for_timeout(500)

    # Sanity check: if filtering left almost nothing (main post lost, or the page
    # collapsed to a tiny height), reload the page and screenshot it unfiltered so
    # at least something usable is captured.
    too_small = (
        not status
        or not status.get("ok")
        or (status.get("contentHeight") or 0) < 200
    )
    if too_small:
        print(f"    [fallback] cleanup produced unusable page (status={status}); "
              f"reloading for unfiltered full-page screenshot")
        page.goto(post_url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        page.screenshot(path=filepath, full_page=True)
        print(f"    Saved (fallback): {filepath}")
        return True

    # Calculate content bounds: crop top blank space and trailing whitespace
    bounds = page.evaluate("""
        () => {
            let minTop = Infinity;
            let maxBottom = 0;
            const candidates = document.querySelectorAll(
                'span, img, svg, button, a, p, h1, h2, h3, h4, h5, h6'
            );
            candidates.forEach(el => {
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                const rect = el.getBoundingClientRect();
                if (rect.height > 0 && rect.width > 10) {
                    const top = rect.top + window.scrollY;
                    const bottom = top + rect.height;
                    if (top < minTop) minTop = top;
                    if (bottom > maxBottom) maxBottom = bottom;
                }
            });
            return { top: Math.max(0, Math.floor(minTop) - 10), bottom: Math.ceil(maxBottom) + 20 };
        }
    """)
    page_width = VIEWPORT["width"]
    y_start = bounds["top"]
    clip_height = bounds["bottom"] - y_start
    max_height = page.evaluate("document.documentElement.scrollHeight") - y_start
    clip_height = min(clip_height, max_height)

    page.screenshot(path=filepath, full_page=True, clip={
        "x": 0, "y": y_start, "width": page_width, "height": clip_height,
    })
    print(f"    Saved: {filepath}")
    return True


# --- Telegram ---
_last_telegram_send = 0.0
TELEGRAM_MIN_INTERVAL = 3  # seconds between messages to avoid rate limits


def _telegram_post(url, data, files_factory, max_retries=3):
    """Send a request to Telegram API with rate limiting and retry on 429."""
    global _last_telegram_send
    if not TELEGRAM_ENABLED:
        return
    import requests

    # Enforce minimum interval between sends
    elapsed = time.time() - _last_telegram_send
    if elapsed < TELEGRAM_MIN_INTERVAL:
        time.sleep(TELEGRAM_MIN_INTERVAL - elapsed)

    for attempt in range(max_retries):
        with files_factory() as f:
            resp = requests.post(url, data=data, files=f, timeout=30)
        _last_telegram_send = time.time()

        if resp.status_code == 200:
            return
        if resp.status_code == 429:
            retry_after = resp.json().get("parameters", {}).get("retry_after", 10)
            print(f"    Telegram rate limited, waiting {retry_after}s (attempt {attempt + 1}/{max_retries})")
            time.sleep(retry_after)
            continue
        print(f"    Telegram API error {resp.status_code}: {resp.text}")
        return

    print(f"    Telegram send failed after {max_retries} retries")


def send_telegram_photo(photo_path, caption=""):
    """Send a photo to Telegram with rate limiting."""
    import contextlib

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    data = {"chat_id": TELEGRAM_CHAT_ID, "caption": caption}

    @contextlib.contextmanager
    def files_factory():
        with open(photo_path, "rb") as photo:
            yield {"photo": photo}

    _telegram_post(url, data, files_factory)


def send_telegram_document(file_path, caption=""):
    """Send a document to Telegram with rate limiting."""
    import contextlib

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendDocument"
    data = {"chat_id": TELEGRAM_CHAT_ID, "caption": caption}

    @contextlib.contextmanager
    def files_factory():
        with open(file_path, "rb") as doc:
            yield {"document": doc}

    _telegram_post(url, data, files_factory)


# --- Main scrape cycle ---
def run_once():
    """Execute a single scrape cycle."""
    print(f"\n{'='*60}")
    print(f"Scrape cycle started at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}")

    targets = load_targets()
    sent_posts = load_sent_posts()

    # Prepare today's screenshot folder
    today_str = datetime.now().strftime("%Y_%m_%d")
    today_folder = os.path.join(SCREENSHOTS_DIR, today_str)
    os.makedirs(today_folder, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport=VIEWPORT,
            user_agent=USER_AGENT,
            # Force English UI so the hardcoded label matching in clean_post.js
            # ("Replying to", "Related threads", etc.) is reliable regardless of
            # the host machine's locale.
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US"},
        )
        page = context.new_page()

        for profile_url in targets:
            username = extract_username(profile_url)
            print(f"\nProcessing @{username}")

            if username not in sent_posts:
                sent_posts[username] = []

            # Collect post links from both tabs
            all_post_urls = []
            try:
                posts = scrape_profile_posts(page, profile_url)
                all_post_urls.extend(posts)
                print(f"  Found {len(posts)} posts")
            except Exception as e:
                print(f"  Error scraping posts: {e}")

            try:
                replies = scrape_profile_replies(page, profile_url)
                all_post_urls.extend(replies)
                print(f"  Found {len(replies)} replies")
            except Exception as e:
                print(f"  Error scraping replies: {e}")

            # Deduplicate across posts and replies
            seen = set()
            unique_urls = []
            for url in all_post_urls:
                pid = extract_post_id(url)
                if pid not in seen:
                    seen.add(pid)
                    unique_urls.append(url)

            print(f"  Total unique posts/replies: {len(unique_urls)}")

            # Filter out already-processed
            new_urls = [
                url for url in unique_urls
                if extract_post_id(url) not in sent_posts[username]
            ]
            print(f"  New posts to process: {len(new_urls)}")

            # Screenshot new posts
            for post_url in new_urls:
                post_id = extract_post_id(post_url)
                filename = f"{username}_{post_id}.png"
                filepath = os.path.join(today_folder, filename)

                try:
                    taken = take_post_screenshot(page, post_url, filepath, username)
                except Exception as e:
                    print(f"    Error screenshotting {post_url}: {e}")
                    taken = False

                # Mark as processed BEFORE telegram send to avoid duplicate pushes on retry
                sent_posts[username].append(post_id)
                save_sent_posts(sent_posts)

                if taken:
                    send_telegram_photo(filepath, caption=f"小z寶寶更新了🥰😍😘❤️💖:\n{post_url}")

        browser.close()

    print(f"\nScrape cycle finished at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")


def main():
    """Run a single scrape cycle with file lock to prevent concurrent execution."""
    lock_fp = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Another instance is already running. Exiting.")
        sys.exit(0)
    try:
        run_once()
    finally:
        fcntl.flock(lock_fp, fcntl.LOCK_UN)
        lock_fp.close()


if __name__ == "__main__":
    main()
