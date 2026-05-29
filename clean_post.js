// claude: DOM cleanup for a single Threads post page, run via page.evaluate(js, username).
// claude: Returns a status object so the Python side can decide whether to fall back
// claude: to an unfiltered full-page screenshot:
// claude:   { mainFound, mainIndex, blockCount, removed, mainTextLen, contentHeight, ok }
// claude:
// claude: Confirmed against live Threads (locale en-US) on 2026-05-29 using:
// claude:   @hamasen2026/post/DYyKJ8Sj9HV  (target replied to @tsai_ingwen)
// claude:   @hamasen2026/post/DYqvb9eD3ao  (thread with parent + discovery feed below)
// claude: Confirmed selectors: top post block = [data-pressable-container] not nested
// claude: inside another pressable; quote card = a nested [data-pressable-container];
// claude: "Replying to @xxx" lives in a <span> (parsed from innerText).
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
            // Main content container - unfix it so content flows naturally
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

    // 5. Single-rule third-party filter (replaces the old "skip if target's own post"
    //    branch). Always filter; keep only the main post, its ancestors/OP original,
    //    and blocks that involve the target.
    // claude: opUsername comes straight from the URL - no DOM guessing.
    const m = window.location.pathname.match(/^\/@([^/]+)\/post\//);
    const opUsername = m ? m[1] : '';

    // claude: top-level post blocks = pressable containers not nested inside another.
    const allPress = Array.from(document.querySelectorAll('[data-pressable-container]'));
    const blocks = allPress.filter(
        el => !(el.parentElement && el.parentElement.closest('[data-pressable-container]'))
    );

    // claude: per-block helpers, all scoped to EXCLUDE the quote card (nested pressable),
    // claude: so an embedded original author's link can't pollute poster/target checks.
    const quoteCardsOf = (block) =>
        Array.from(block.querySelectorAll('[data-pressable-container]'));
    const outsideQuote = (block, node) => {
        const cards = quoteCardsOf(block);
        return !cards.some(c => c.contains(node));
    };
    const posterOf = (block) => {
        for (const a of block.querySelectorAll('a[href^="/@"]')) {
            const href = a.getAttribute('href') || '';
            if (href.includes('/post/') || href.includes('/media')) continue;
            if (outsideQuote(block, a)) return href.slice(2); // strip "/@"
        }
        return '';
    };
    const replyToOf = (block) => {
        const rm = (block.innerText || '').match(/Replying to @([A-Za-z0-9_.]+)/);
        return rm ? rm[1] : '';
    };
    const ownPostId = (block) => {
        for (const a of block.querySelectorAll('a[href*="/post/"]')) {
            if (outsideQuote(block, a)) {
                const pm = (a.getAttribute('href') || '').match(/\/post\/([^/?#]+)/);
                if (pm) return pm[1];
            }
        }
        return '';
    };
    const hasQuoteCard = (block) => quoteCardsOf(block).length > 0;

    // claude: anchor the main post by current URL's post id (not by "first block").
    const curPid = (window.location.pathname.match(/\/post\/([^/?#]+)/) || [])[1] || '';
    let mainIndex = blocks.findIndex(b => curPid && ownPostId(b) === curPid);
    if (mainIndex < 0) mainIndex = 0; // claude: fallback - keep at least the first block

    const target = username;
    let removedCount = 0;
    blocks.forEach((block, idx) => {
        // claude: keep the main post and everything above it (thread ancestors /
        // claude: the OP original that the target quoted or replied to).
        if (idx <= mainIndex) return;

        const replyTo = replyToOf(block);
        const poster = posterOf(block);

        // claude: someone explicitly replying to the target -> keep.
        if (replyTo === target) return;
        // claude: a genuine in-thread post by the target (no quote card, not a
        // claude: "Replying to someone else" line) -> keep. The quote-card guard
        // claude: prevents keeping the target's OTHER discovery posts that merely
        // claude: quote the same external original (verified: block quoting a
        // claude: foreign post by the target himself was wrongly kept before).
        if (poster === target && !hasQuoteCard(block) && !replyTo) return;

        // claude: everything else below the main post is discovery feed -> remove.
        block.remove();
        removedCount++;
    });

    // 6. Remove trailing empty space / footer
    const footer = document.querySelector('footer');
    if (footer) footer.remove();

    // 7. Remove feed continuation (other posts shown below the thread) - backstop
    //    for any stray posts not caught by the block filter above.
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
                        let hasFeed = false;
                        for (let j = elIdx + 1; j < siblings.length; j++) {
                            const links = siblings[j].querySelectorAll('a[href*="/post/"]');
                            for (const lnk of links) {
                                if (!(lnk.getAttribute('href') || '').includes(currentPid)) {
                                    hasFeed = true;
                                    break;
                                }
                            }
                            if (hasFeed) break;
                        }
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

    // claude: sanity data for the Python side to decide on a full-page fallback.
    const mainBlock = blocks[mainIndex] || null;
    const mainTextLen = mainBlock ? (mainBlock.innerText || '').trim().length : 0;
    return {
        opUsername,
        mainFound: mainIndex >= 0 && curPid && ownPostId(blocks[mainIndex] || document.body) === curPid,
        mainIndex,
        blockCount: blocks.length,
        removed: removedCount,
        mainTextLen,
        contentHeight: document.documentElement.scrollHeight,
        ok: !!(mainBlock && mainTextLen > 0),
    };
}
