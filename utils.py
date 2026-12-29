#!/usr/bin/env python3
"""Shared path, persistence, price and application utilities."""

import functools
import hashlib
import json
import logging
import os
import pickle
import platform
import random
import re
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

SYSTEM = platform.system()
IS_WINDOWS = SYSTEM == 'Windows'
IS_DOCKER = os.path.exists('/.dockerenv')

DEFAULT_MAX_RETRIES = 5
DEFAULT_INITIAL_BACKOFF = 1
DEFAULT_MAX_BACKOFF = 60
DEFAULT_BACKOFF_FACTOR = 2
DEFAULT_JITTER = 0.5


# Path and file management

def get_data_dir() -> Path:
    """Return the application data directory, creating it if needed."""
    if IS_DOCKER:
        path = Path('/app/data')
    else:
        path = Path(os.path.dirname(os.path.abspath(__file__))) / 'data'
    os.makedirs(path, exist_ok=True)
    return path


def ensure_dir_exists(path: Path) -> Path:
    """Ensure a directory exists and return the path."""
    os.makedirs(path, exist_ok=True)
    return path


def get_log_dir() -> Path:
    """Return the application's log directory."""
    return ensure_dir_exists(get_data_dir() / 'logs')


def get_log_file(name: str) -> Path:
    """Return the path to a log file."""
    return get_log_dir() / name


def get_file_age_days(filename: str) -> float:
    """Return file age in days, or infinity if the file does not exist."""
    file_path = get_data_dir() / filename
    if not os.path.exists(file_path):
        return float('inf')
    file_time = os.path.getmtime(file_path)
    return (datetime.now().timestamp() - file_time) / (24 * 60 * 60)


def get_file_size(file_path: Union[str, Path]) -> int:
    """Return file size in bytes, or zero if unavailable."""
    try:
        return os.path.getsize(file_path)
    except (OSError, TypeError, ValueError):
        return 0


# JSON and pickle persistence

def load_json_file(filename: str) -> Dict[str, Any]:
    """Read a JSON file from the data directory, defaulting to an empty dict."""
    file_path = get_data_dir() / filename
    try:
        if os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {}
    except Exception as exc:
        logging.error(f'Error loading JSON file {filename}: {exc}')
        return {}


def save_json_file(data: Dict[str, Any], filename: str) -> bool:
    """Atomically replace a JSON file only after serialization succeeds."""
    file_path = get_data_dir() / filename
    temporary_path = None
    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        # A sibling temporary file keeps os.replace on the same filesystem.
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=file_path.parent, delete=False,
                                         prefix=f'.{file_path.name}.') as f:
            temporary_path = Path(f.name)
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary_path, file_path)
        return True
    except Exception as exc:
        logging.error(f'Error saving JSON file {filename}: {exc}')
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                logging.warning(f'Error cleaning up {temporary_path}: {cleanup_error}')
        return False


def save_json_with_metadata(data: List[Dict[str, Any]], filename: str) -> bool:
    """Save cards with the legacy last_updated, card_count and data_hash metadata."""
    metadata = {
        'last_updated': datetime.now().isoformat(),
        'card_count': len(data),
        'data_hash': hashlib.md5(json.dumps(data, sort_keys=True).encode()).hexdigest()
    }
    return save_json_file({'metadata': metadata, 'cards': data}, filename)


def load_pickle_file(filename: str) -> Any:
    """Load a pickle file from the data directory, or return None."""
    file_path = get_data_dir() / filename
    try:
        if os.path.exists(file_path):
            with open(file_path, 'rb') as f:
                return pickle.load(f)
        return None
    except Exception as exc:
        logging.error(f'Error loading pickle file {filename}: {exc}')
        return None


def save_pickle_file(data: Any, filename: str) -> bool:
    """Save an object to a pickle file in the data directory."""
    file_path = get_data_dir() / filename
    try:
        os.makedirs(os.path.dirname(file_path), exist_ok=True)
        with open(file_path, 'wb') as f:
            pickle.dump(data, f)
        return True
    except Exception as exc:
        logging.error(f'Error saving pickle file {filename}: {exc}')
        return False


# Date and time utilities

def format_timestamp(timestamp: Optional[float] = None) -> str:
    """Format a timestamp as YYYY-MM-DD HH:MM:SS."""
    dt = datetime.now() if timestamp is None else datetime.fromtimestamp(timestamp)
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def get_next_sunday_1am() -> datetime:
    """Return the datetime of next Sunday at 1:00 AM."""
    now = datetime.now()
    days_until_sunday = (6 - now.weekday()) % 7
    if days_until_sunday == 0 and now.hour >= 1:
        days_until_sunday = 7
    next_sunday = now + timedelta(days=days_until_sunday)
    return datetime(next_sunday.year, next_sunday.month, next_sunday.day, 1, 0, 0)


# Card names and prices

def normalize_card_name(name: str) -> str:
    """Normalize a card name for comparison."""
    return name.lower().strip().replace(',', '').replace("'", '').replace(' ', '')


def clean_card_name(name: str) -> str:
    """Remove parenthesized suffixes and extra spaces."""
    name = name.strip()
    patterns = [
        r'\s*\(Enkeltkort\)\s*',
        r'\s*\([^)]*Edition\)\s*',
        r'\s*\([^)]*Set\)\s*',
        r'\s*\([^)]*\)\s*',
        r'\s+',
    ]
    for pattern in patterns:
        name = re.sub(pattern, ' ', name)
    return name.strip()


_NOK_PRICE = re.compile(
    r'(?:(?P<prefix>NOK|kr\.?)\s*)?'
    r'(?P<amount>[0-9][0-9., \u00a0\u202f]*(?:,-)?)'
    r'(?:\s*(?P<suffix>NOK|kr\.?))?',
    re.IGNORECASE
)


def extract_price_ore(price_text: str) -> int:
    """Parse a complete NOK price into integer øre, returning zero if invalid.

    Accept a single optional NOK/kr marker and correctly grouped thousands.
    A single comma or dot followed by three digits denotes a thousands group;
    one or two trailing digits denote the fractional part. Never round a
    floating-point amount or strip arbitrary currency/text from the input.
    """
    if not isinstance(price_text, str):
        return 0
    match = _NOK_PRICE.fullmatch(price_text.strip())
    if not match or (match['prefix'] and match['suffix']):
        return 0
    amount = match['amount'].rstrip().replace('\u00a0', ' ').replace('\u202f', ' ')
    fraction = '00'
    decimal_separator = None
    if amount.endswith(',-'):
        amount = amount[:-2]
        decimal_separator = ','
    else:
        decimal = re.search(r'([.,])([0-9]{1,2})$', amount)
        if decimal:
            decimal_separator = decimal[1]
            fraction = decimal[2].ljust(2, '0')
            amount = amount[:decimal.start()]
    if decimal_separator and decimal_separator in amount:
        return 0
    if not re.fullmatch(r'[0-9]+', amount):
        grouped = re.fullmatch(r'[1-9][0-9]{0,2}([., ])[0-9]{3}(?:\1[0-9]{3})*', amount)
        if not grouped:
            return 0
        amount = amount.replace(grouped[1], '')
    # Bound input before integer conversion and preserve cent precision when
    # returning NOK through the legacy floating-point interface.
    if len(amount) > 13:
        return 0
    return int(amount) * 100 + int(fraction)


def extract_price(price_text: str) -> float:
    """Return a parsed price in NOK, preserving the public float interface."""
    return extract_price_ore(price_text) / 100


# HTTP and networking

def safe_request(func: Callable) -> Callable:
    """Decorate a request with exponential backoff."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        max_retries = kwargs.pop('max_retries', DEFAULT_MAX_RETRIES)
        base_delay = kwargs.pop('base_delay', DEFAULT_INITIAL_BACKOFF)
        for attempt in range(max_retries):
            try:
                return func(*args, **kwargs)
            except Exception:
                if attempt == max_retries - 1:
                    raise
                delay = base_delay * (DEFAULT_BACKOFF_FACTOR ** attempt) + random.uniform(0, DEFAULT_JITTER)
                logging.warning(f'Request failed: {str(func)}. Retrying in {delay:.2f} seconds...')
                time.sleep(delay)
    return wrapper


def nok_to_usd(nok_price: float) -> float:
    """Convert NOK to USD at a fixed exchange rate."""
    return nok_price * 0.09


def eur_to_usd(eur_price: float) -> float:
    """Convert EUR to USD at a fixed exchange rate."""
    return eur_price * 1.05
