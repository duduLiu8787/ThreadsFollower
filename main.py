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
SENT_POSTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sent_posts.json")
SCREENSHOTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screenshots")
LOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".zelpha.lock")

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

    # Clean up DOM for a focused screenshot
    page.evaluate("""
        (username) => {
            // 1. Remove "Open Threads" promo modals
            let removed = true;
            while (removed) {
                removed = false;
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                while (walker.nextNode()) {
                    if (walker.currentNode.textContent.trim() === 'Open Threads') {
                        let el = walker.currentNode.parentElement;
                        while (el && el.parentElement && el.parentElement !== document.body) {
                            const parent = el.parentElement;
                            const rect = parent.getBoundingClientRect();
                            if (rect.height >= 900 && parent.children.length > 2) break;
                            el = parent;
                        }
                        el.remove();
                        removed = true;
                        break;
                    }
                }
            }

            // 2. Handle fixed-position elements:
            //    - The main content lives in a fixed div (height ~932px).
            //      Change it to position:static so full_page screenshot works.
            //    - Remove all other fixed elements (banners, navs, overlays).
            document.querySelectorAll('*').forEach(el => {
                const style = window.getComputedStyle(el);
                if (style.position !== 'fixed') return;
                const rect = el.getBoundingClientRect();
                const text = (el.textContent || '').trim();
                if (rect.height >= 900 && text.length > 100) {
                    // Main content container — unfix it so content flows naturally
                    el.style.position = 'static';
                    el.style.height = 'auto';
                    el.style.overflow = 'visible';
                    // Also unfix scrollable ancestors
                    let p = el;
                    while (p) {
                        if (window.getComputedStyle(p).overflow !== 'visible') {
                            p.style.overflow = 'visible';
                            p.style.height = 'auto';
                        }
                        p = p.parentElement;
                    }
                    return;
                }
                el.remove();
            });

            // 3. Remove "Related threads" section and everything after it
            const allText = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            while (allText.nextNode()) {
                if (allText.currentNode.textContent.trim() === 'Related threads') {
                    let section = allText.currentNode.parentElement;
                    // Walk up to find a significant container
                    while (section && section.parentElement) {
                        const rect = section.getBoundingClientRect();
                        if (rect.width > 300) break;
                        section = section.parentElement;
                    }
                    // Remove this element and all following siblings
                    while (section) {
                        const next = section.nextElementSibling;
                        section.remove();
                        section = next;
                    }
                    break;
                }
            }

            // 4. Remove "Log in to see more replies", "More replies to ...", etc.
            document.querySelectorAll('*').forEach(el => {
                const text = (el.textContent || '').trim();
                if (text.startsWith('Log in to see more replies')
                    || text.startsWith('More replies to ')
                    || text.startsWith('More replies')) {
                    let container = el;
                    while (container && container.parentElement) {
                        const rect = container.getBoundingClientRect();
                        if (rect.width > 300) break;
                        container = container.parentElement;
                    }
                    container.remove();
                }
            });

            // 5. Remove third-party replies that don't involve the target
            //    Check if the OP (first post on page) is by the target.
            //    If OP is someone else, it's a reply scenario → filter third parties.
            const firstProfileLink = document.querySelector('a[href^="/@"] img');
            let opUsername = '';
            if (firstProfileLink) {
                const link = firstProfileLink.closest('a');
                if (link) opUsername = (link.getAttribute('href') || '').replace('/@', '');
            }
            const isTargetOwnPost = opUsername === username;

            if (!isTargetOwnPost) {
                // This is someone else's post where the target replied.
                // Keep only: OP (first block) + blocks containing the target.
                // Strategy: find the target's avatar link, walk up to the main
                // container, then hide sibling blocks that don't involve the target.

                const targetAvatar = document.querySelector(
                    'a[href="/@' + username + '"] img'
                );
                if (targetAvatar) {
                    // Walk up from the target's avatar to find the main thread container.
                    // The main container has 3+ children where the first child is the OP
                    // (tall element, typically > 200px). Skip small intermediate containers
                    // (like the reply block's own internal structure).
                    let el = targetAvatar;
                    let mainContainer = null;
                    let targetBlock = null;
                    for (let i = 0; i < 25; i++) {
                        el = el.parentElement;
                        if (!el || !el.parentElement) break;
                        const parent = el.parentElement;
                        if (parent.children.length >= 3) {
                            const firstChild = parent.children[0];
                            const firstHeight = firstChild.getBoundingClientRect().height;
                            // The OP block is typically tall (> 100px)
                            // Skip small containers (individual reply internals)
                            if (firstHeight > 100) {
                                mainContainer = parent;
                                targetBlock = el;
                                break;
                            }
                        }
                    }
                    if (mainContainer) {
                        Array.from(mainContainer.children).forEach((child, idx) => {
                            if (idx === 0) return;  // keep OP
                            // Keep if it contains a link to the target
                            const hasTarget = child.querySelector(
                                'a[href="/@' + username + '"]'
                            );
                            if (!hasTarget) {
                                child.style.display = 'none';
                            }
                        });
                    }
                }
            }

            // 6. Remove trailing empty space / footer
            const footer = document.querySelector('footer');
            if (footer) footer.remove();

            // 7. Remove feed continuation (other posts shown below the thread)
            //    When viewing a single post, Threads may show more posts
            //    below the current thread. Detect and remove them.
            {
                const pidMatch = window.location.pathname.match(/\/post\/([^/?#]+)/);
                if (pidMatch) {
                    const currentPid = pidMatch[1];
                    const postLink = document.querySelector('a[href*="/post/' + currentPid + '"]');
                    if (postLink) {
                        let el = postLink;
                        for (let i = 0; i < 30; i++) {
                            if (!el.parentElement || el.parentElement === document.body) break;
                            const parent = el.parentElement;
                            const siblings = Array.from(parent.children);
                            const elIdx = siblings.indexOf(el);

                            if (elIdx >= 0 && elIdx < siblings.length - 1) {
                                // Check if following siblings contain links to different
                                // posts by any user (feed continuation)
                                let hasFeed = false;
                                for (let j = elIdx + 1; j < siblings.length; j++) {
                                    const links = siblings[j].querySelectorAll(
                                        'a[href*="/post/"]'
                                    );
                                    for (const lnk of links) {
                                        if (!(lnk.getAttribute('href') || '').includes(currentPid)) {
                                            hasFeed = true;
                                            break;
                                        }
                                    }
                                    if (hasFeed) break;
                                }

                                // Height check: ensure we're at thread level, not reply level
                                if (hasFeed && el.getBoundingClientRect().height > 400) {
                                    for (let j = siblings.length - 1; j > elIdx; j--) {
                                        siblings[j].remove();
                                    }
                                    break;
                                }
                            }
                            el = parent;
                        }
                    }
                }
            }
        }
    """, username)
    page.wait_for_timeout(500)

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
