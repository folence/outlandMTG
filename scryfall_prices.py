import json
import math
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import requests

import log_config
import utils

# Configure logger for this module
logger = log_config.get_logger(__name__, 'scryfall_prices.log')

SCRYFALL_SEARCH_URL = 'https://api.scryfall.com/cards/search?q=usd>0.1'
REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
RATE_LIMIT_DELAY = 2
RETRY_DELAY = 5
PAGE_DELAY = 0.1


def _save_json_atomic(data, filename):
    """
    Atomically write JSON data to a file in the data directory.

    Writes to a temporary file in the same directory, flushes and fsyncs it,
    then atomically replaces the target path with os.replace(). Any failure
    cleans up the temporary file and propagates the exception so a preexisting
    valid snapshot is never truncated or overwritten.
    """
    data_dir = Path(utils.get_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    target_path = data_dir / filename

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{filename}.",
        suffix=".tmp",
        dir=str(data_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        try:
            tmp_file = os.fdopen(fd, 'w', encoding='utf-8')
        except Exception:
            os.close(fd)
            raise

        with tmp_file:
            json.dump(data, tmp_file, indent=2)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(tmp_path, target_path)
        tmp_path = None
        return target_path
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _validate_and_extract_page(data, visited_urls, require_total_cards=False):
    """
    Validate a Scryfall search page payload and extract cards priced over $1.

    Args:
        data: Decoded JSON response payload.
        visited_urls: Set of page URLs already visited during this fetch.
        require_total_cards: Whether 'total_cards' must be present on this page.

    Returns:
        Tuple[List[Dict], int, bool, Optional[str], Optional[int]]:
            (cards_over_one_dollar, page_record_count, has_more, next_page, total_cards)

    Raises:
        ValueError: If payload structure, card entries, or pagination are invalid.
    """
    if not isinstance(data, dict):
        raise ValueError("Malformed Scryfall response: expected JSON object")

    if 'object' in data and data['object'] != 'list':
        raise ValueError(
            f"Malformed Scryfall response: expected object 'list', got {data['object']!r}"
        )

    total_cards = None
    if 'total_cards' in data:
        raw_total = data['total_cards']
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise ValueError(
                f"Malformed Scryfall response: invalid 'total_cards': {raw_total!r}"
            )
        total_cards = raw_total
    elif require_total_cards:
        raise ValueError("Malformed Scryfall response: missing 'total_cards'")

    if 'data' not in data or not isinstance(data['data'], list):
        raise ValueError("Malformed Scryfall response: missing or invalid 'data' list")

    if 'has_more' not in data or not isinstance(data['has_more'], bool):
        raise ValueError(
            f"Malformed Scryfall pagination: missing or invalid 'has_more': "
            f"{data.get('has_more')!r}"
        )
    has_more = data['has_more']

    next_page = None
    if has_more:
        raw_next_page = data.get('next_page')
        if not isinstance(raw_next_page, str) or not raw_next_page.strip():
            raise ValueError(
                "Malformed Scryfall pagination: 'has_more' is True without a valid 'next_page' URL"
            )
        parsed_next = urlparse(raw_next_page)
        if parsed_next.scheme not in ('http', 'https') or not parsed_next.netloc:
            raise ValueError(
                f"Malformed Scryfall pagination: invalid 'next_page' URL: {raw_next_page!r}"
            )
        if raw_next_page in visited_urls:
            raise ValueError(
                f"Malformed Scryfall pagination: duplicate 'next_page' URL: {raw_next_page!r}"
            )
        if len(data['data']) == 0:
            raise ValueError(
                "Malformed Scryfall pagination: 'has_more' is True with an empty 'data' page"
            )
        next_page = raw_next_page
    elif data.get('next_page') is not None:
        raise ValueError(
            "Malformed Scryfall pagination: 'has_more' is False with a 'next_page' value"
        )

    page_cards_over_one_dollar = []
    for index, card in enumerate(data['data']):
        if not isinstance(card, dict):
            raise ValueError(
                f"Malformed Scryfall card payload at index {index}: expected object"
            )

        name = card.get('name')
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"Malformed Scryfall card payload at index {index}: missing or invalid 'name'"
            )

        if 'prices' not in card or not isinstance(card['prices'], dict):
            raise ValueError(
                f"Malformed Scryfall card payload for {name!r}: missing or invalid 'prices'"
            )

        prices = card['prices']
        usd_raw = prices.get('usd')
        if usd_raw is not None:
            if isinstance(usd_raw, bool) or not isinstance(usd_raw, (str, int, float)):
                raise ValueError(
                    f"Malformed Scryfall card payload for {name!r}: invalid USD price {usd_raw!r}"
                )
            try:
                usd_price = float(usd_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Malformed Scryfall card payload for {name!r}: invalid USD price {usd_raw!r}"
                ) from exc
            if not math.isfinite(usd_price) or usd_price < 0:
                raise ValueError(
                    f"Malformed Scryfall card payload for {name!r}: invalid USD price {usd_raw!r}"
                )
            if usd_price > 1.0:
                page_cards_over_one_dollar.append({'name': name, 'prices': prices})

    return page_cards_over_one_dollar, len(data['data']), has_more, next_page, total_cards


def fetch_cards_over_one_dollar(status_callback=None, max_retries=MAX_RETRIES):
    """
    Fetch cards with USD price over $1 from Scryfall API.

    Args:
        status_callback: Optional callback for progress updates
        max_retries: Maximum retries per page for transient errors
            (HTTP 429, HTTP 5xx, timeouts, and network exceptions)

    Returns:
        List[Dict]: List of card dictionaries with name and prices
    """
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ValueError(f"max_retries must be a non-negative integer, got {max_retries!r}")

    print("Starting Scryfall price fetch...")
    if status_callback:
        status_callback(message="Starting Scryfall price fetch", progress=0, details="Initializing")

    cards_over_one_dollar = []
    total_pages = 0
    current_page = 0
    expected_total_cards = None
    total_records_fetched = 0
    fetch_completed = False

    # Fetching data from Scryfall in pages
    has_more = True
    next_page = SCRYFALL_SEARCH_URL
    visited_urls = {next_page}
    page_retries = 0

    start_time = time.time()

    try:
        while has_more:
            if status_callback:
                status_callback(
                    message=f"Fetching page {current_page + 1} from Scryfall",
                    details="Downloading card data from API",
                )

            # Show progress every 15 pages
            if current_page % 15 == 0 and page_retries == 0:
                print(
                    f"Fetching page {current_page + 1}... "
                    f"Found {len(cards_over_one_dollar)} cards over $1 so far"
                )

            try:
                # Add timeout to prevent hanging requests
                response = requests.get(next_page, timeout=REQUEST_TIMEOUT)
            except requests.exceptions.Timeout:
                if page_retries >= max_retries:
                    error_msg = (
                        f"Request timeout for page {current_page + 1} "
                        f"after {max_retries} retries"
                    )
                    print(f"Error: {error_msg}")
                    logger.error(error_msg)
                    if status_callback:
                        status_callback(details=error_msg)
                    raise
                page_retries += 1
                print(
                    f"Request timeout, retrying in {RETRY_DELAY} seconds "
                    f"({page_retries}/{max_retries})..."
                )
                logger.warning(
                    f"Request timeout for page {current_page + 1}, "
                    f"retrying after {RETRY_DELAY} seconds ({page_retries}/{max_retries})"
                )
                if status_callback:
                    status_callback(
                        details=f"Request timeout, retrying after delay ({page_retries}/{max_retries})"
                    )
                time.sleep(RETRY_DELAY)
                continue
            except requests.exceptions.RequestException as e:
                if page_retries >= max_retries:
                    error_msg = (
                        f"Network error for page {current_page + 1} "
                        f"after {max_retries} retries: {e}"
                    )
                    print(f"Error: {error_msg}")
                    logger.error(error_msg)
                    if status_callback:
                        status_callback(details=error_msg)
                    raise
                page_retries += 1
                print(
                    f"Network error: {e}, retrying in {RETRY_DELAY} seconds "
                    f"({page_retries}/{max_retries})..."
                )
                logger.error(
                    f"Request error on page {current_page + 1}: {e} "
                    f"({page_retries}/{max_retries})"
                )
                if status_callback:
                    status_callback(
                        details=f"Network error: {e} ({page_retries}/{max_retries})"
                    )
                time.sleep(RETRY_DELAY)
                continue

            if response.status_code == 429:
                if page_retries >= max_retries:
                    error_msg = (
                        f"Rate limited by Scryfall API: HTTP 429 "
                        f"after {max_retries} retries"
                    )
                    print(f"Error: {error_msg}")
                    logger.error(error_msg)
                    if status_callback:
                        status_callback(details=error_msg)
                    raise RuntimeError(error_msg)
                page_retries += 1
                error_msg = (
                    f"Rate limited by Scryfall API: HTTP 429 ({page_retries}/{max_retries})"
                )
                print(f"{error_msg}, waiting {RATE_LIMIT_DELAY} seconds...")
                logger.warning(error_msg)
                if status_callback:
                    status_callback(details=f"{error_msg}, waiting {RATE_LIMIT_DELAY} seconds")
                time.sleep(RATE_LIMIT_DELAY)
                continue

            if 500 <= response.status_code < 600:
                if page_retries >= max_retries:
                    error_msg = (
                        f"Error fetching data from Scryfall: HTTP {response.status_code} "
                        f"after {max_retries} retries"
                    )
                    print(f"Error: {error_msg}")
                    logger.error(error_msg)
                    if status_callback:
                        status_callback(details=error_msg)
                    raise RuntimeError(error_msg)
                page_retries += 1
                error_msg = (
                    f"Error fetching data from Scryfall: HTTP {response.status_code} "
                    f"({page_retries}/{max_retries})"
                )
                print(f"{error_msg}, retrying in {RETRY_DELAY} seconds...")
                logger.warning(f"{error_msg}, waiting {RETRY_DELAY} seconds before retry")
                if status_callback:
                    status_callback(details=f"{error_msg}, retrying in {RETRY_DELAY} seconds")
                time.sleep(RETRY_DELAY)
                continue

            if response.status_code != 200:
                error_msg = f"Error fetching data from Scryfall: HTTP {response.status_code}"
                print(f"Error: {error_msg}")
                logger.error(error_msg)
                if status_callback:
                    status_callback(details=error_msg)
                raise RuntimeError(error_msg)

            data = response.json()
            (
                page_cards,
                page_record_count,
                has_more,
                next_page_url,
                page_total_cards,
            ) = _validate_and_extract_page(
                data,
                visited_urls,
                require_total_cards=(current_page == 0),
            )

            if page_total_cards is not None:
                if expected_total_cards is None:
                    expected_total_cards = page_total_cards
                elif page_total_cards != expected_total_cards:
                    raise ValueError(
                        f"Malformed Scryfall pagination: 'total_cards' changed from "
                        f"{expected_total_cards} to {page_total_cards} on page {current_page + 1}"
                    )

            total_records_fetched += page_record_count

            if expected_total_cards is not None:
                if total_records_fetched > expected_total_cards:
                    raise ValueError(
                        f"Malformed Scryfall pagination: fetched {total_records_fetched} cards, "
                        f"exceeding reported total_cards={expected_total_cards}"
                    )
                if has_more and total_records_fetched >= expected_total_cards:
                    raise ValueError(
                        f"Malformed Scryfall pagination: 'has_more' is True after fetching "
                        f"{total_records_fetched} of {expected_total_cards} reported cards"
                    )
                if not has_more and total_records_fetched != expected_total_cards:
                    raise ValueError(
                        f"Malformed Scryfall pagination: pagination ended after "
                        f"{total_records_fetched} cards, expected total_cards={expected_total_cards}"
                    )

            page_retries = 0

            # Update total pages on the first request
            if current_page == 0 and expected_total_cards is not None:
                total_pages = max(1, math.ceil(expected_total_cards / 175))
                print(
                    f"Found {expected_total_cards} total cards across "
                    f"approximately {total_pages} pages"
                )
                if status_callback:
                    status_callback(
                        details=(
                            f"Found {expected_total_cards} total cards, "
                            f"approximately {total_pages} pages"
                        )
                    )

            current_page += 1
            cards_over_one_dollar.extend(page_cards)

            # Calculate progress if we know total pages
            if total_pages > 0 and status_callback:
                progress = min(int((current_page / total_pages) * 90), 90)
                status_callback(progress=progress)

            if status_callback:
                status_callback(
                    details=(
                        f"Processed page {current_page}, "
                        f"found {len(cards_over_one_dollar)} cards over $1 so far"
                    )
                )

            if has_more:
                visited_urls.add(next_page_url)
                next_page = next_page_url
                # Sleep to avoid rate limiting between pages
                time.sleep(PAGE_DELAY)
            else:
                next_page = None

        fetch_completed = True

        # Create metadata structure
        print(f"Saving {len(cards_over_one_dollar)} cards to database...")
        if status_callback:
            status_callback(message="Saving card data", progress=95, details="Creating JSON file")

        metadata = {
            "last_updated": datetime.now().isoformat(),
            "card_count": len(cards_over_one_dollar),
            "cards": cards_over_one_dollar,
        }

        # Save atomically to JSON file so write errors cannot truncate an existing snapshot
        output_file = 'card_prices.json'
        saved_path = _save_json_atomic(metadata, output_file)

        logger.info(f"Saved {len(cards_over_one_dollar)} cards to {saved_path}")

        elapsed_time = time.time() - start_time
        minutes, seconds = divmod(elapsed_time, 60)

        completion_message = (
            f"Saved {len(cards_over_one_dollar)} cards in {int(minutes)}m {int(seconds)}s"
        )
        print(completion_message)
        logger.info(completion_message)

        if status_callback:
            status_callback(
                message=completion_message,
                progress=100,
                details="Scryfall data fetch complete",
            )

        return cards_over_one_dollar

    except KeyboardInterrupt:
        print("\nProcess interrupted by user")
        logger.warning("Process interrupted by user")
        if not fetch_completed and cards_over_one_dollar:
            print("Saving partial results before exit...")
            if status_callback:
                status_callback(details="Saving partial results before exit")
            save_partial_results(cards_over_one_dollar)
        return cards_over_one_dollar
    except Exception as e:
        error_message = f"Error fetching Scryfall data: {e}"
        print(f"Error: {error_message}")
        logger.error(error_message)
        logger.debug("Stack trace:", exc_info=True)
        if status_callback:
            status_callback(status="failed", message=error_message)
        if not fetch_completed and cards_over_one_dollar:
            print("Saving partial results before exit...")
            save_partial_results(cards_over_one_dollar)
        raise


def save_partial_results(cards):
    """Save partial results in case of interruption"""
    try:
        metadata = {
            "last_updated": datetime.now().isoformat(),
            "card_count": len(cards),
            "cards": cards,
            "status": "partial",
        }

        output_file = 'card_prices_partial.json'
        saved_path = _save_json_atomic(metadata, output_file)

        print(f"Saved {len(cards)} cards to partial file")
        logger.info(f"Saved {len(cards)} cards to partial file {saved_path}")
    except Exception as e:
        print(f"Error saving partial results: {e}")
        logger.error(f"Error saving partial results: {e}")
