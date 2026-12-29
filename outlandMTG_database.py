import asyncio
import json
import random
import re
import time
from asyncio import Semaphore
from datetime import datetime
from typing import Any, Dict, List, Set, Tuple
from urllib.parse import urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup

import log_config
import utils

logger = log_config.get_logger(__name__, 'outlandMTG_database.log')

MAX_RETRIES = 5
INITIAL_BACKOFF = 5
MAX_BACKOFF = 60
BACKOFF_FACTOR = 2
JITTER = 0.5
MAX_PAGES = 250
BATCH_SIZE = 5
CATALOG_URL = 'https://www.outland.no/samlekort-og-kortspill/magic-the-gathering/singles'

# Legacy checkpoints were also written after successful crawls, so they cannot
# safely be resumed. Keep the cursor, offers and identities in one snapshot.
CHECKPOINT_FILE = 'outland_crawl.json'
CHECKPOINT_VERSION = 1


async def fetch_page(session: aiohttp.ClientSession, url: str, page: int,
                     semaphore: Semaphore) -> tuple[int, str]:
    """Fetch a page with bounded retries and backoff."""
    current_backoff = INITIAL_BACKOFF
    async with semaphore:
        for attempt in range(MAX_RETRIES + 1):
            await asyncio.sleep(1 + random.random() * 2)
            headers = {
                'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/90.0.4430.212 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
                'Cache-Control': 'max-age=0'
            }
            try:
                async with session.get(url, headers=headers, timeout=30) as response:
                    if response.status == 200:
                        html = await response.text()
                        if html.strip():
                            logger.info(f'Successfully fetched page {page}')
                            return page, html
                    logger.warning(f'Unusable response for page {page}: HTTP {response.status}')
            except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
                logger.warning(f'Error fetching page {page}: {exc}')
            if attempt < MAX_RETRIES:
                await asyncio.sleep(current_backoff * random.uniform(1 - JITTER, 1 + JITTER))
                current_backoff = min(current_backoff * BACKOFF_FACTOR, MAX_BACKOFF)
    logger.error(f'Failed to fetch page {page} after {MAX_RETRIES} retries')
    return page, ''


def clean_card_name(name: str) -> str:
    return utils.clean_card_name(name)


def extract_price(price_text: str) -> int:
    """Retain this module's historical integer-øre interface."""
    return utils.extract_price_ore(price_text)


def save_checkpoint(page: int, cards: List[Dict[str, Any]], completed_pages: Set[int],
                    identities=None):
    """Commit only fully processed pages and their corresponding offers."""
    if not 1 <= page <= MAX_PAGES:
        raise ValueError('Checkpoint must point to a fetchable page')
    if identities is None:
        identities = {_offer_identity(card) for card in cards}
    state = {
        'version': CHECKPOINT_VERSION,
        'status': 'in_progress',
        'page': page,
        'completed_pages': sorted(completed_pages),
        'cards': cards,
        'identities': sorted(identities),
        'timestamp': datetime.now().isoformat()
    }
    if not utils.save_json_file(state, CHECKPOINT_FILE):
        raise OSError('Could not save Outland crawl checkpoint')
    logger.info(f'Saved checkpoint at page {page} with {len(cards)} offers')


def _clear_checkpoint():
    (utils.get_data_dir() / CHECKPOINT_FILE).unlink(missing_ok=True)


def _load_state():
    """Reject stale, inconsistent or unresumable snapshots."""
    state = utils.load_json_file(CHECKPOINT_FILE)
    fresh = (1, set(), [], set())
    if not isinstance(state, dict) or state.get('version') != CHECKPOINT_VERSION:
        return fresh
    if state.get('status') != 'in_progress':
        return fresh
    page = state.get('page')
    cards = state.get('cards')
    identities = state.get('identities')
    if (type(page) is not int or not 1 <= page <= MAX_PAGES
            or state.get('completed_pages') != list(range(1, page))
            or not isinstance(cards, list) or not isinstance(identities, list)
            or not all(isinstance(key, str) and key for key in identities)
            or len(identities) != len(cards) or len(set(identities)) != len(cards)
            or (page == 1 and cards)):
        return fresh
    for card in cards:
        if (not isinstance(card, dict) or not isinstance(card.get('name'), str)
                or not card['name'] or not isinstance(card.get('store_url'), str)
                or not _product_url(card['store_url'])
                or not isinstance(card.get('image_url'), str)
                or type(card.get('price')) not in (int, float)
                or not 0 < card['price'] < float('inf')):
            return fresh
    return page, set(state['completed_pages']), cards, set(identities)


def load_checkpoint() -> Tuple[int, Set[int]]:
    page, completed, _, _ = _load_state()
    return page, completed


def load_partial_results() -> List[Dict[str, Any]]:
    return _load_state()[2]


def _product_url(href: str) -> str:
    """Resolve relative product links; reject placeholders and unsafe URLs."""
    href = (href or '').strip()
    if not href or href.startswith(('#', '?')) or re.search(r'[\s\\]', href):
        return ''
    try:
        url = urljoin(CATALOG_URL, href)
        parts = urlsplit(url)
        if (parts.scheme not in ('https', 'http')
                or parts.hostname not in ('outland.no', 'www.outland.no')
                or parts.username is not None or parts.password is not None
                or parts.port is not None or parts.path in ('', '/')):
            return ''
        return url
    except ValueError:
        return ''


def _offer_identity(card, product_id='', variant_id='', title='') -> str:
    """Use source IDs or the product link, never the cleaned name alone.

    Retain title qualifiers when no explicit variant identifier is present.
    The identity stays private to the crawl, outside the legacy card schema.
    """
    product = ('id', product_id) if product_id else ('url', card['store_url'])
    variant = ('id', variant_id) if variant_id else ('title', title or card['name'])
    return json.dumps(['outland', product, variant], ensure_ascii=False)


def _source_attribute(entry, attribute):
    value = entry.get(attribute)
    if not value:
        element = entry.find(attrs={attribute: True})
        value = element.get(attribute) if element else ''
    return (value or '').strip()


def _in_stock(entry) -> bool:
    """Require positive availability evidence, excluding product title text."""
    if entry.select_one('.stock.unavailable, .out-of-stock, .outofstock'):
        return False
    # Availability can be unwrapped text. Exclude title descendants as well
    # as the link itself: e.g. Unknown Shores is a valid in-stock product.
    labels = []
    for node in entry.find_all(string=True):
        if node.find_parent(class_='product-item-link') is not None:
            continue
        if node.find_parent(['script', 'style']) is not None:
            continue
        labels.append(str(node))
    text = ' '.join(' '.join(labels).casefold().split())
    if re.search(r'\b(?:ikke på lager|utsolgt|out of stock|not in stock|unavailable|unknown|ukjent)\b', text):
        return False
    return bool(re.search(r'\b(?:på lager|in stock)\b', text)
                or entry.select_one('.stock.available, .in-stock, .instock, '
                                    'button.tocart:not([disabled]):not([aria-disabled="true"])'))


def _parse_offer(entry):
    if not _in_stock(entry):
        return None
    link = entry.find('a', class_='product-item-link')
    price_element = entry.find('span', class_='price')
    if link is None or price_element is None:
        return None
    title = ' '.join(link.get_text(' ', strip=True).split())
    name = clean_card_name(title)
    price_ore = utils.extract_price_ore(price_element.get_text(strip=True))
    if not name or price_ore <= 0:
        return None
    photo = entry.find('a', class_='product-item-photo')
    url = _product_url(link.get('href'))
    if not url and photo:
        url = _product_url(photo.get('href'))
    if not url:
        return None
    image = photo.find('img', class_='product-image-photo') if photo else None
    card = {
        'name': name,
        'price': price_ore / 100,
        'store_url': url,
        'image_url': (image.get('src') or '') if image else ''
    }
    key = _offer_identity(card, _source_attribute(entry, 'data-product-id'),
                          _source_attribute(entry, 'data-variant-id'), title)
    return key, card


def _empty_catalogue(soup) -> bool:
    """An error, challenge or unrelated HTML page is not catalogue exhaustion."""
    listing = soup.select_one('.products.list.items, .products.product-items, '
                              '.product-items, ol.products, ul.products')
    if listing is not None and not listing.find('li') and not listing.get_text(strip=True):
        return True
    message = soup.select_one('.message.empty, .message.info.empty, .no-results')
    if message is None:
        return False
    text = ' '.join(message.get_text(' ', strip=True).casefold().split())
    return any(marker in text for marker in (
        'ingen produkter', 'ingen varer', 'ingen treff', 'no products',
        'no items', 'no results', "can't find products", 'cannot find products'
    ))


async def process_batch(start: int, end: int, semaphore: Semaphore, cards_seen: Set[str],
                        completed_pages: Set[int], status_callback=None,
                        page_callback=None) -> tuple[List[Dict[str, Any]], bool]:
    """Process sequential pages, stopping only at a confirmed empty listing.

    A failed page raises before its cursor advances. The optional callback
    commits each successful page, including pages with no available offers.
    """
    all_cards = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        for page in range(start, end):
            if page in completed_pages:
                continue
            if status_callback:
                status_callback(progress=int((page - start) / (end - start) * 100),
                                details=f'Processing page {page} of catalog')
            url = f'{CATALOG_URL}?p={page}&product_list_limit=96'
            page_num, html = await fetch_page(session, url, page, semaphore)
            if page_num != page or not html or not html.strip():
                raise RuntimeError(f'Failed to fetch page {page}')
            soup = BeautifulSoup(html, 'html.parser')
            entries = soup.select('li.item.product.product-item')
            if not entries:
                if _empty_catalogue(soup):
                    return all_cards, False
                raise RuntimeError(f'Unrecognized catalogue response on page {page}')

            page_offers = {}
            for entry in entries:
                offer = _parse_offer(entry)
                if offer is None:
                    continue
                key, card = offer
                if key not in cards_seen:
                    page_offers.setdefault(key, card)
            cards_seen.update(page_offers)
            page_cards = list(page_offers.values())
            all_cards.extend(page_cards)
            completed_pages.add(page)
            if page_callback:
                page_callback(page, page_cards)
            logger.info(f'Page {page}: {len(entries)} listings, {len(page_cards)} new offers')
    return all_cards, True


async def main(status_callback=None):
    """Resume an interrupted crawl or start a fresh inventory replacement."""
    start_time = time.monotonic()
    if status_callback:
        status_callback(message='Starting scraper', progress=0, details='Initializing scraper')
    current_page, completed_pages, cards, cards_seen = _load_state()
    if current_page > 1 and status_callback:
        status_callback(message=f'Resuming scrape from page {current_page}',
                        details=f'Loaded {len(cards)} existing offers')
    semaphore = Semaphore(2)

    def commit_page(page, new_cards):
        cards.extend(new_cards)
        if page < MAX_PAGES:
            save_checkpoint(page + 1, cards, completed_pages, cards_seen)

    while current_page <= MAX_PAGES:
        end = min(current_page + BATCH_SIZE, MAX_PAGES + 1)
        if status_callback:
            status_callback(message=f'Processing batch starting at page {current_page}',
                            details=f'Starting batch from page {current_page} to {end - 1}')
        await asyncio.sleep(5)
        _, keep_going = await process_batch(
            current_page, end, semaphore, cards_seen, completed_pages,
            status_callback, page_callback=commit_page
        )
        if not keep_going:
            break
        current_page = end
    else:
        # A safety cap is not an end marker. Discard the incomplete run so
        # the next scheduled update can discover a changed catalogue from page 1.
        _clear_checkpoint()
        raise RuntimeError('Reached maximum page limit without catalogue exhaustion')

    if not cards:
        _clear_checkpoint()
        raise RuntimeError('No valid in-stock offers found; inventory was not replaced')
    cards.sort(key=lambda card: card['name'])
    # Invalidate the resumable state before publication. If publication fails,
    # the previous inventory remains intact and the next run starts fresh.
    _clear_checkpoint()
    if not utils.save_json_with_metadata(cards, 'scraped_cards.json'):
        raise OSError('Could not publish Outland inventory')

    minutes, seconds = divmod(int(time.monotonic() - start_time), 60)
    message = f'Scraping completed in {minutes}m {seconds}s. Found {len(cards)} offers'
    logger.info(message)
    if status_callback:
        status_callback(message=message, progress=100, details='Scraping operation complete')
    return cards


def run_scraper(status_callback=None):
    """Run the scraper from a synchronous context."""
    try:
        if status_callback:
            status_callback(message='Starting Outland database scraper', progress=0)
        return asyncio.run(main(status_callback))
    except Exception as exc:
        logger.exception('Error in scraper')
        if status_callback:
            status_callback(status='failed', message=f'Error in scraper: {exc}')
        raise


if __name__ == '__main__':
    run_scraper()
