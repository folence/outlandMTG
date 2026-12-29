#!/usr/bin/env python3
"""Test suite for Outland MTG Finder."""

import asyncio
import json
import tempfile
from pathlib import Path

import pytest
import requests

from app import app, find_edhrec_url, validate_url
import log_config
import outlandMTG_database as scraper
import scryfall_prices
import utils

logger = log_config.get_logger(__name__, 'test.log')


@pytest.fixture
def client():
    """Create a test client for the Flask app."""
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


@pytest.fixture
def reset_rate_limits():
    """Reset rate limiting between tests."""
    import app
    app.request_history = {}
    yield


def test_home_page(client):
    response = client.get('/')
    assert response.status_code == 200
    assert b'Outland MTG' in response.data


def test_health_check(client):
    response = client.get('/health')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert 'status' in data
    assert data['status'] == 'ok'
    assert 'logs_configured' in data
    assert data['logs_configured'] is True


def test_database_status(client):
    response = client.get('/database_status')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert 'outland_database' in data
    assert 'scryfall_database' in data
    assert 'next_scheduled_update' in data
    assert 'auto_update_enabled' in data


def test_validate_url():
    valid_urls = [
        'https://edhrec.com/commanders/kenrith',
        'http://edhrec.com/commanders/kenrith',
        'https://www.edhrec.com/commanders/kenrith'
    ]
    invalid_urls = [
        'https://edhrec.com/other/kenrith',
        'https://other-site.com/commanders/kenrith',
        'not-a-url',
        ''
    ]
    for url in valid_urls:
        assert validate_url(url) is True
    for url in invalid_urls:
        assert validate_url(url) is False


def test_find_edhrec_url():
    url = find_edhrec_url('Kenrith, the Returned King')
    assert url is not None
    assert 'edhrec.com/commanders/kenrith' in url.lower()
    url = find_edhrec_url('Kenrith, the Returned King', max_price=30)
    assert url is not None
    assert '/budget' in url
    url = find_edhrec_url('Kenrith, the Returned King', max_price=150)
    assert url is not None
    assert '/expensive' in url


def test_search_commanders(client):
    response = client.get('/search_commanders?q=kenrith')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    response = client.get('/search_commanders?q=')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    assert len(data) == 0
    response = client.get('/search_commanders?q=a')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    assert len(data) == 0


def test_rate_limiting(client, reset_rate_limits):
    for _ in range(11):
        client.get('/search_commanders?q=kenrith')
    response = client.get('/search_commanders?q=kenrith')
    assert response.status_code == 429
    data = json.loads(response.data)
    assert 'error' in data
    assert 'Rate limit exceeded' in data['error']


def test_error_handling(client, reset_rate_limits):
    response = client.post('/search_commander', json={'max_price': 50},
                           content_type='application/json')
    assert response.status_code == 400
    data = json.loads(response.data)
    assert 'error' in data
    assert 'Commander name is required' in data['error']


def test_logging():
    logger.debug('Test debug message')
    logger.info('Test info message')
    logger.warning('Test warning message')
    logger.error('Test error message')
    log_file = utils.get_log_dir() / 'test.log'
    assert log_file.exists()
    with open(log_file, 'r') as f:
        content = f.read()
        assert 'Test debug message' in content
        assert 'Test info message' in content
        assert 'Test warning message' in content
        assert 'Test error message' in content


class TestUtils:
    """Tests for the utils module."""

    def test_get_data_dir(self):
        data_dir = utils.get_data_dir()
        assert isinstance(data_dir, Path)
        assert data_dir.is_absolute()
        assert data_dir.name == 'data'

    def test_get_log_dir(self):
        log_dir = utils.get_log_dir()
        assert isinstance(log_dir, Path)
        assert log_dir.is_absolute()
        assert log_dir.name == 'logs'
        assert log_dir.parent.name == 'data'
        assert log_dir.exists()
        assert log_dir.is_dir()

    def test_get_log_file(self):
        log_file = utils.get_log_file('test.log')
        assert isinstance(log_file, Path)
        assert log_file.name == 'test.log'
        assert log_file.parent.name == 'logs'

    def test_json_file_operations(self, monkeypatch):
        with tempfile.TemporaryDirectory() as temp_dir:
            monkeypatch.setattr(utils, 'get_data_dir', lambda: Path(temp_dir))
            test_data = {'key1': 'value1', 'key2': [1, 2, 3], 'key3': {'nested': 'value'}}
            assert utils.save_json_file(test_data, 'test.json')
            assert (Path(temp_dir) / 'test.json').exists()
            assert utils.load_json_file('test.json') == test_data
            assert utils.load_json_file('nonexistent.json') == {}

    def test_normalize_card_name(self):
        assert utils.normalize_card_name('Lightning Bolt') == 'lightningbolt'
        assert utils.normalize_card_name('Jace, the Mind Sculptor') == 'jacethemindsculptor'
        assert utils.normalize_card_name('Liliana of the Veil') == 'lilianaoftheveil'
        assert utils.normalize_card_name('   Black Lotus   ') == 'blacklotus'
        assert utils.normalize_card_name("Gaea's Cradle") == 'gaeascradle'
        variations = [
            'Jace, the Mind Sculptor',
            'jace, the mind sculptor',
            'Jace the Mind Sculptor',
            'jace the mind sculptor',
            'JACE, THE MIND SCULPTOR'
        ]
        normalized = utils.normalize_card_name(variations[0])
        for var in variations[1:]:
            assert utils.normalize_card_name(var) == normalized

    def test_format_timestamp(self):
        now_formatted = utils.format_timestamp()
        assert len(now_formatted) == 19
        assert now_formatted[4] == '-' and now_formatted[7] == '-'
        assert now_formatted[10] == ' '
        assert now_formatted[13] == ':' and now_formatted[16] == ':'
        formatted = utils.format_timestamp(1609459200)
        assert formatted.startswith('2021-01-01')
        assert len(formatted) == 19
        assert formatted[10] == ' '
        assert formatted[13] == ':' and formatted[16] == ':'

    def test_file_age_days(self, monkeypatch):
        with tempfile.TemporaryDirectory() as temp_dir:
            monkeypatch.setattr(utils, 'get_data_dir', lambda: Path(temp_dir))
            (Path(temp_dir) / 'test_age.txt').write_text('test')
            assert utils.get_file_age_days('test_age.txt') < 1.0
            assert utils.get_file_age_days('nonexistent.txt') == float('inf')

    @pytest.mark.parametrize('text,ore', [
        ('12', 1200), ('12,5 NOK', 1250), ('kr 12.50', 1250),
        ('0,29 kr', 29), ('1.15', 115), ('kr. 12,-', 1200),
        ('1.234,56 kr', 123456), ('NOK 1,234.56', 123456),
        ('1 234,56', 123456), ('1\u00a0234,56 NOK', 123456),
        ('1\u202f234.56', 123456), ('1.234.567,89', 123456789),
        ('1,234,567.89', 123456789), ('1.234,-', 123400),
        ('1 234', 123400), ('1.000', 100000), ('1,000', 100000)
    ])
    def test_nok_prices(self, text, ore):
        assert utils.extract_price_ore(text) == ore
        assert scraper.extract_price(text) == ore
        assert utils.extract_price(text) == ore / 100
        assert isinstance(utils.extract_price(text), float)

    @pytest.mark.parametrize('text', [
        None, '', ' ', 'free', '-12', '+12', '12 USD', 'EUR 12,50',
        '$12.50', 'NOK 12 kr', '12 NOK EUR', '1.23.45', '1,23,45',
        '12 34,50', '1,23.45', '1.23,45', '1 234.567,89', '12,3456',
        '0,001', '10-20 kr', '12,', '12.', '1e3', '12 kr 13 kr', 'NaN'
    ])
    def test_invalid_prices(self, text):
        assert utils.extract_price_ore(text) == 0
        assert utils.extract_price(text) == 0.0
        assert scraper.extract_price(text) == 0


# Inline, synthetic catalogue fixtures. No store requests are made.
def listing(title='Example Card', path='/example', price='12,50 kr',
            stock='På lager', product='', variant='', photo=''):
    return (
        f'<li class="item product product-item" data-product-id="{product}" '
        f'data-variant-id="{variant}">'
        f'<a class="product-item-link" href="{path}">{title}</a>'
        f'<span class="price">{price}</span>{stock}{photo}</li>'
    )


def catalogue(*items):
    return '<ol class="products list items product-items">' + ''.join(items) + '</ol>'


@pytest.fixture
def crawl(monkeypatch, tmp_path):
    monkeypatch.setattr(utils, 'get_data_dir', lambda: tmp_path)
    pages = {}
    requests = []

    async def fetch(session, url, page, semaphore):
        assert f'?p={page}&' in url
        requests.append(page)
        response = pages[page]
        if isinstance(response, BaseException):
            raise response
        return page, response

    async def no_delay(seconds):
        pass

    monkeypatch.setattr(scraper, 'fetch_page', fetch)
    monkeypatch.setattr(scraper.asyncio, 'sleep', no_delay)
    return pages, requests


def test_valid_offer_after_invalid_and_distinct_editions(crawl):
    pages, requests = crawl
    first = listing('Example Card (First Edition)', '/first', product='p1', variant='v1')
    pages[1] = catalogue(
        listing('Example Card (First Edition)', '/first', 'invalid', product='p1', variant='v1'),
        first, first,
        listing('Example Card (Second Edition)', '/second', '13', product='p2', variant='v1'),
        listing('Example Card (First Edition)', '/first', '14', product='p1', variant='v2'),
        listing('Example Card (Foil)', '/third', '15'),
        listing('Example Card (Regular)', '/third', '16')
    )
    pages[2] = catalogue(first)
    pages[3] = catalogue()
    cards = asyncio.run(scraper.main())
    assert requests == [1, 2, 3]
    assert [card['price'] for card in cards] == [12.5, 13, 14, 15, 16]
    assert all(card['name'] == 'Example Card' for card in cards)
    assert cards[0]['store_url'] == 'https://www.outland.no/first'
    assert cards[1]['store_url'] == 'https://www.outland.no/second'
    saved = utils.load_json_file('scraped_cards.json')
    assert set(saved) == {'metadata', 'cards'}
    assert saved['cards'] == cards
    assert saved['metadata']['card_count'] == 5
    assert set(saved['metadata']) == {'card_count', 'last_updated', 'data_hash'}
    assert all(set(card) == {'name', 'price', 'store_url', 'image_url'} for card in cards)


def test_stock_heavy_pages_and_unknown_stock_do_not_end_crawl(crawl):
    pages, requests = crawl
    pages[1] = catalogue(
        listing(stock='Ikke på lager'), listing(stock='Utsolgt'),
        listing(stock='Out of stock'), listing(stock=''),
        listing(stock='<span class="stock">Unknown</span>'),
        listing(stock='<button class="tocart" disabled>Buy</button>'),
        listing(stock='<button class="tocart" aria-disabled="true">Buy</button>')
    )
    pages[2] = catalogue(listing(stock='Ikke på lager'), listing(stock='Ikke på lager'),
                         listing('Available', '/available'))
    pages[3] = catalogue(listing('Later', '/later'))
    pages[4] = catalogue()
    cards = asyncio.run(scraper.main())
    assert requests == [1, 2, 3, 4]
    assert [card['name'] for card in cards] == ['Available', 'Later']


def test_unknown_in_product_title_is_not_stock_status(crawl):
    pages, _ = crawl
    button = '<button class="action tocart">Buy</button>'
    pages[1] = catalogue(
        listing('Unknown Shores', '/shores', stock='På lager'),
        listing('Enter the <strong>Unknown</strong>', '/enter', stock=button),
        listing('Unknown Shores', '/sold', stock='Ikke på lager'),
        listing('Other', '/unknown', stock='<span class="stock">Unknown</span>' + button),
        listing('Unknown Shores', '/missing', stock='')
    )
    pages[2] = catalogue()
    cards = asyncio.run(scraper.main())
    assert [card['name'] for card in cards] == ['Enter the Unknown', 'Unknown Shores']
    assert {card['store_url'] for card in cards} == {
        'https://www.outland.no/shores', 'https://www.outland.no/enter'
    }


def test_product_links_and_image_fallback(crawl):
    pages, _ = crawl
    photo = ('<a class="product-item-photo" href="/card?variant=foil">'
             '<img class="product-image-photo" src="https://www.outland.no/image.jpg"></a>')
    pages[1] = catalogue(
        listing(path='', photo=photo), listing(path='javascript:alert(1)'),
        listing(path='https://example.invalid/fake'), listing(path='#'),
        listing(path='//www.outland.no@other.invalid/product'), listing(path='')
    )
    pages[2] = catalogue()
    assert asyncio.run(scraper.main()) == [{
        'name': 'Example Card', 'price': 12.5,
        'store_url': 'https://www.outland.no/card?variant=foil',
        'image_url': 'https://www.outland.no/image.jpg'
    }]


def test_completed_run_starts_fresh(crawl):
    pages, requests = crawl
    pages.update({1: catalogue(listing('Old', '/old')), 2: catalogue()})
    assert asyncio.run(scraper.main())[0]['name'] == 'Old'
    assert scraper.load_checkpoint() == (1, set())
    assert scraper.load_partial_results() == []
    pages[1] = catalogue(listing('New', '/new', '0,29 kr'))
    cards = asyncio.run(scraper.main())
    assert requests == [1, 2, 1, 2]
    assert [card['name'] for card in cards] == ['New']
    assert cards[0]['price'] == 0.29
    assert utils.load_json_file('scraped_cards.json')['cards'] == cards


@pytest.mark.parametrize('failure', ['', '   ', '<html>Access denied</html>',
                                     '<html><ol class="products"><li>Changed markup</li></ol></html>',
                                     RuntimeError('interrupted')])
def test_failed_page_preserves_inventory_and_resumes(crawl, tmp_path, failure):
    pages, requests = crawl
    previous = tmp_path / 'scraped_cards.json'
    previous.write_bytes(b'{"cards": ["previous"]}')
    original = previous.read_bytes()
    first = listing('Example Card (Foil)', '/first', product='p1', variant='v1')
    pages.update({1: catalogue(first), 2: failure, 3: catalogue()})
    with pytest.raises(RuntimeError):
        asyncio.run(scraper.main())
    assert previous.read_bytes() == original
    assert requests == [1, 2]
    assert scraper.load_checkpoint() == (2, {1})
    assert len(scraper.load_partial_results()) == 1
    pages[2] = catalogue(first, listing('Example Card', '/first', '20', product='p1', variant='v2'))
    cards = asyncio.run(scraper.main())
    assert requests == [1, 2, 2, 3]
    assert [card['price'] for card in cards] == [12.5, 20]
    assert scraper.load_checkpoint() == (1, set())


def test_page_limit_does_not_poison_next_run(crawl, monkeypatch, tmp_path):
    pages, requests = crawl
    monkeypatch.setattr(scraper, 'MAX_PAGES', 2)
    previous = tmp_path / 'scraped_cards.json'
    previous.write_bytes(b'{"cards": ["previous"]}')
    pages.update({1: catalogue(listing('Old', '/old')), 2: catalogue(listing('More', '/more'))})
    with pytest.raises(RuntimeError, match='maximum page limit'):
        asyncio.run(scraper.main())
    assert previous.read_bytes() == b'{"cards": ["previous"]}'
    assert scraper.load_checkpoint() == (1, set())
    assert scraper.load_partial_results() == []
    pages.update({1: catalogue(listing('Fresh', '/fresh')), 2: catalogue()})
    assert [card['name'] for card in asyncio.run(scraper.main())] == ['Fresh']
    assert requests == [1, 2, 1, 2]


def test_stale_checkpoint_beyond_page_limit_is_ignored(crawl, monkeypatch):
    pages, requests = crawl
    monkeypatch.setattr(scraper, 'MAX_PAGES', 2)
    assert utils.save_json_file({
        'version': scraper.CHECKPOINT_VERSION, 'status': 'in_progress',
        'page': 3, 'completed_pages': [1, 2], 'cards': [], 'identities': []
    }, scraper.CHECKPOINT_FILE)
    pages.update({1: catalogue(listing()), 2: catalogue()})
    assert len(asyncio.run(scraper.main())) == 1
    assert requests == [1, 2]


def test_empty_inventory_does_not_replace_previous_data(crawl, tmp_path):
    pages, _ = crawl
    previous = tmp_path / 'scraped_cards.json'
    previous.write_bytes(b'{"cards": ["previous"]}')
    pages.update({1: catalogue(listing(stock='')), 2: catalogue()})
    with pytest.raises(RuntimeError, match='No valid'):
        asyncio.run(scraper.main())
    assert previous.read_bytes() == b'{"cards": ["previous"]}'


def test_atomic_json_failure_keeps_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, 'get_data_dir', lambda: tmp_path)
    destination = tmp_path / 'scraped_cards.json'
    destination.write_bytes(b'{"cards": ["previous"]}')
    assert not utils.save_json_file({'cards': [object()]}, destination.name)
    assert destination.read_bytes() == b'{"cards": ["previous"]}'
    assert list(tmp_path.iterdir()) == [destination]


def test_publication_failure_is_reported(crawl, tmp_path, monkeypatch):
    pages, _ = crawl
    pages.update({1: catalogue(listing()), 2: catalogue()})
    destination = tmp_path / 'scraped_cards.json'
    destination.write_bytes(b'{"cards": ["previous"]}')
    replace = utils.os.replace

    def fail_publication(source, target):
        if Path(target) == destination:
            raise OSError('publication failed')
        return replace(source, target)

    monkeypatch.setattr(utils.os, 'replace', fail_publication)
    with pytest.raises(OSError, match='publish'):
        asyncio.run(scraper.main())
    assert destination.read_bytes() == b'{"cards": ["previous"]}'
    assert list(tmp_path.iterdir()) == [destination]


class _FakeResponse:
    """Minimal offline stand-in for requests.Response."""

    def __init__(self, status_code, payload=None, json_exc=None):
        self.status_code = status_code
        self._payload = payload
        self._json_exc = json_exc

    def json(self):
        if self._json_exc is not None:
            raise self._json_exc
        return self._payload


def _seed_snapshot(data_dir):
    """Seed a valid preexisting card_prices.json snapshot in data_dir."""
    seeded = {
        "last_updated": "2025-01-01T00:00:00",
        "card_count": 1,
        "cards": [
            {"name": "Seeded Mox", "prices": {"usd": "100.00"}},
        ],
    }
    snapshot_path = data_dir / "card_prices.json"
    snapshot_path.write_text(json.dumps(seeded, indent=2), encoding="utf-8")
    return snapshot_path, seeded


class TestScryfallPrices:
    """Offline unit tests for scryfall_prices.fetch_cards_over_one_dollar."""

    def _setup_env(self, tmp_path, monkeypatch, scripted_actions):
        monkeypatch.setattr(utils, "get_data_dir", lambda: tmp_path)
        sleeps = []
        monkeypatch.setattr(scryfall_prices.time, "sleep", lambda seconds: sleeps.append(seconds))

        calls = []
        actions = list(scripted_actions)

        def fake_get(url, timeout=None):
            calls.append((url, timeout))
            assert actions, f"Unexpected extra requests.get call for {url}"
            action = actions.pop(0)
            if isinstance(action, BaseException):
                raise action
            return action

        monkeypatch.setattr(scryfall_prices.requests, "get", fake_get)
        return calls, sleeps

    def test_two_page_success_including_null_prices(self, tmp_path, monkeypatch):
        snapshot_path, _ = _seed_snapshot(tmp_path)
        page2_url = "https://api.scryfall.com/cards/search?q=usd>0.1&page=2"

        page1 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 5,
                "has_more": True,
                "next_page": page2_url,
                "data": [
                    {"name": "Black Lotus", "prices": {"usd": "25000.00"}},
                    {"name": "Null Price Card", "prices": {"usd": None}},
                    {"name": "Exact Dollar Card", "prices": {"usd": "1.00"}},
                ],
            },
        )
        page2 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 5,
                "has_more": False,
                "data": [
                    {"name": "Rhystic Study", "prices": {"usd": "42.50"}},
                    {"name": "Bulk Common", "prices": {"usd": "0.25"}},
                ],
            },
        )

        calls, sleeps = self._setup_env(tmp_path, monkeypatch, [page1, page2])
        result = scryfall_prices.fetch_cards_over_one_dollar()

        expected_cards = [
            {"name": "Black Lotus", "prices": {"usd": "25000.00"}},
            {"name": "Rhystic Study", "prices": {"usd": "42.50"}},
        ]
        assert result == expected_cards
        assert calls == [
            (scryfall_prices.SCRYFALL_SEARCH_URL, scryfall_prices.REQUEST_TIMEOUT),
            (page2_url, scryfall_prices.REQUEST_TIMEOUT),
        ]
        assert sleeps == [scryfall_prices.PAGE_DELAY]

        saved = json.loads(snapshot_path.read_text(encoding="utf-8"))
        assert saved["card_count"] == 2
        assert saved["cards"] == expected_cards
        assert "last_updated" in saved
        assert list(tmp_path.glob("*.tmp")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"object": "list", "total_cards": 0, "has_more": False, "data": []},
            {
                "object": "list",
                "total_cards": 2,
                "has_more": False,
                "data": [
                    {"name": "Cheap Card", "prices": {"usd": "0.50"}},
                    {"name": "Null Price Card", "prices": {"usd": None}},
                ],
            },
        ],
    )
    def test_legitimate_empty_results_write_empty_snapshot(self, tmp_path, monkeypatch, payload):
        snapshot_path, _ = _seed_snapshot(tmp_path)
        calls, sleeps = self._setup_env(tmp_path, monkeypatch, [_FakeResponse(200, payload)])

        result = scryfall_prices.fetch_cards_over_one_dollar()

        assert result == []
        assert len(calls) == 1
        assert sleeps == []
        saved = json.loads(snapshot_path.read_text(encoding="utf-8"))
        assert saved["card_count"] == 0
        assert saved["cards"] == []

    def test_first_page_http_400_fails_and_preserves_snapshot(self, tmp_path, monkeypatch):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        calls, sleeps = self._setup_env(tmp_path, monkeypatch, [_FakeResponse(400)])

        with pytest.raises(RuntimeError, match="HTTP 400"):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert len(calls) == 1
        assert sleeps == []
        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

    def test_second_page_http_400_fails_and_preserves_snapshot(self, tmp_path, monkeypatch):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        page2_url = "https://api.scryfall.com/cards/search?q=usd>0.1&page=2"
        page1 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "next_page": page2_url,
                "data": [{"name": "Mana Crypt", "prices": {"usd": "150.00"}}],
            },
        )
        calls, sleeps = self._setup_env(tmp_path, monkeypatch, [page1, _FakeResponse(400)])

        with pytest.raises(RuntimeError, match="HTTP 400"):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert len(calls) == 2
        assert sleeps == [scryfall_prices.PAGE_DELAY]
        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

        partial_path = tmp_path / "card_prices_partial.json"
        assert partial_path.exists()
        partial = json.loads(partial_path.read_text(encoding="utf-8"))
        assert partial["status"] == "partial"
        assert partial["card_count"] == 1
        assert partial["cards"] == [{"name": "Mana Crypt", "prices": {"usd": "150.00"}}]

    def test_retry_recovery_across_transient_errors(self, tmp_path, monkeypatch):
        snapshot_path, _ = _seed_snapshot(tmp_path)
        page2_url = "https://api.scryfall.com/cards/search?q=usd>0.1&page=2"
        page1_ok = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "next_page": page2_url,
                "data": [{"name": "Dockside Extortionist", "prices": {"usd": "35.00"}}],
            },
        )
        page2_ok = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 2,
                "has_more": False,
                "data": [{"name": "Smothering Tithe", "prices": {"usd": "25.00"}}],
            },
        )

        calls, sleeps = self._setup_env(
            tmp_path,
            monkeypatch,
            [
                _FakeResponse(429),
                _FakeResponse(503),
                page1_ok,
                requests.exceptions.Timeout("read timed out"),
                requests.exceptions.ConnectionError("temporary network error"),
                page2_ok,
            ],
        )

        result = scryfall_prices.fetch_cards_over_one_dollar(max_retries=2)

        assert [card["name"] for card in result] == ["Dockside Extortionist", "Smothering Tithe"]
        assert len(calls) == 6
        assert sleeps == [
            scryfall_prices.RATE_LIMIT_DELAY,
            scryfall_prices.RETRY_DELAY,
            scryfall_prices.PAGE_DELAY,
            scryfall_prices.RETRY_DELAY,
            scryfall_prices.RETRY_DELAY,
        ]
        saved = json.loads(snapshot_path.read_text(encoding="utf-8"))
        assert saved["card_count"] == 2

    @pytest.mark.parametrize(
        "failure,expected_exc,expected_delay",
        [
            (_FakeResponse(429), RuntimeError, scryfall_prices.RATE_LIMIT_DELAY),
            (_FakeResponse(503), RuntimeError, scryfall_prices.RETRY_DELAY),
            (requests.exceptions.Timeout("timed out"), requests.exceptions.Timeout, scryfall_prices.RETRY_DELAY),
            (
                requests.exceptions.ConnectionError("network down"),
                requests.exceptions.ConnectionError,
                scryfall_prices.RETRY_DELAY,
            ),
        ],
    )
    def test_retry_exhaustion_propagates_and_preserves_snapshot(
        self, tmp_path, monkeypatch, failure, expected_exc, expected_delay
    ):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        max_retries = 2
        calls, sleeps = self._setup_env(tmp_path, monkeypatch, [failure] * (max_retries + 1))

        with pytest.raises(expected_exc):
            scryfall_prices.fetch_cards_over_one_dollar(max_retries=max_retries)

        assert len(calls) == max_retries + 1
        assert sleeps == [expected_delay] * max_retries
        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

    @pytest.mark.parametrize(
        "payload",
        [
            # Missing has_more must NOT default to False
            {
                "object": "list",
                "total_cards": 1,
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # Non-boolean has_more
            {
                "object": "list",
                "total_cards": 1,
                "has_more": "false",
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # Missing total_cards on first page
            {
                "object": "list",
                "has_more": False,
                "data": [],
            },
            # Prematurely terminated response (fetched < total_cards)
            {
                "object": "list",
                "total_cards": 5,
                "has_more": False,
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # Fetched exceeds total_cards
            {
                "object": "list",
                "total_cards": 1,
                "has_more": False,
                "data": [
                    {"name": "Sol Ring", "prices": {"usd": "1.50"}},
                    {"name": "Arcane Signet", "prices": {"usd": "2.00"}},
                ],
            },
            # has_more=True without next_page
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # has_more=True with invalid next_page
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "next_page": "not-a-valid-url",
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # has_more=True with duplicate next_page
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "next_page": scryfall_prices.SCRYFALL_SEARCH_URL,
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # has_more=True with empty page
            {
                "object": "list",
                "total_cards": 2,
                "has_more": True,
                "next_page": "https://api.scryfall.com/cards/search?q=usd>0.1&page=2",
                "data": [],
            },
            # has_more=True after all reported total_cards already fetched
            {
                "object": "list",
                "total_cards": 1,
                "has_more": True,
                "next_page": "https://api.scryfall.com/cards/search?q=usd>0.1&page=2",
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # has_more=False with next_page present
            {
                "object": "list",
                "total_cards": 1,
                "has_more": False,
                "next_page": "https://api.scryfall.com/cards/search?q=usd>0.1&page=2",
                "data": [{"name": "Sol Ring", "prices": {"usd": "1.50"}}],
            },
            # Error object returned with HTTP 200
            {
                "object": "error",
                "total_cards": 0,
                "has_more": False,
                "data": [],
            },
        ],
    )
    def test_malformed_pagination_rejected_and_preserves_snapshot(
        self, tmp_path, monkeypatch, payload
    ):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        self._setup_env(tmp_path, monkeypatch, [_FakeResponse(200, payload)])

        with pytest.raises(ValueError):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

    @pytest.mark.parametrize(
        "page2_payload",
        [
            # Truncated second page: total fetched (2) != total_cards (4)
            {
                "object": "list",
                "total_cards": 4,
                "has_more": False,
                "data": [{"name": "Rhystic Study", "prices": {"usd": "42.50"}}],
            },
            # Conflicting total_cards on second page
            {
                "object": "list",
                "total_cards": 2,
                "has_more": False,
                "data": [{"name": "Rhystic Study", "prices": {"usd": "42.50"}}],
            },
        ],
    )
    def test_second_page_total_cards_mismatch_preserves_snapshot(
        self, tmp_path, monkeypatch, page2_payload
    ):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        page2_url = "https://api.scryfall.com/cards/search?q=usd>0.1&page=2"
        page1 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 4,
                "has_more": True,
                "next_page": page2_url,
                "data": [{"name": "Black Lotus", "prices": {"usd": "25000.00"}}],
            },
        )
        self._setup_env(tmp_path, monkeypatch, [page1, _FakeResponse(200, page2_payload)])

        with pytest.raises(ValueError):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

    @pytest.mark.parametrize(
        "response",
        [
            _FakeResponse(200, json_exc=ValueError("invalid json")),
            _FakeResponse(200, {"total_cards": 1, "has_more": False, "data": ["not-a-dict"]}),
            _FakeResponse(
                200,
                {"total_cards": 1, "has_more": False, "data": [{"prices": {"usd": "5.00"}}]},
            ),
            _FakeResponse(
                200,
                {"total_cards": 1, "has_more": False, "data": [{"name": "Bad Prices", "prices": []}]},
            ),
            _FakeResponse(
                200,
                {
                    "total_cards": 1,
                    "has_more": False,
                    "data": [{"name": "Bad USD", "prices": {"usd": "not-a-number"}}],
                },
            ),
            _FakeResponse(
                200,
                {
                    "total_cards": 1,
                    "has_more": False,
                    "data": [{"name": "NaN USD", "prices": {"usd": "NaN"}}],
                },
            ),
        ],
    )
    def test_malformed_card_payloads_rejected_and_preserves_snapshot(
        self, tmp_path, monkeypatch, response
    ):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        self._setup_env(tmp_path, monkeypatch, [response])

        with pytest.raises(ValueError):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded

    def test_mid_write_failure_preserves_seeded_snapshot(self, tmp_path, monkeypatch):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        original_raw = snapshot_path.read_text(encoding="utf-8")

        page1 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 1,
                "has_more": False,
                "data": [{"name": "New Card", "prices": {"usd": "12.00"}}],
            },
        )
        self._setup_env(tmp_path, monkeypatch, [page1])

        def failing_dump(obj, fp, **kwargs):
            fp.write('{"last_updated": "truncated-mid-write"')
            fp.flush()
            raise OSError("simulated disk full mid-write")

        monkeypatch.setattr(scryfall_prices.json, "dump", failing_dump)

        with pytest.raises(OSError, match="simulated disk full mid-write"):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert snapshot_path.read_text(encoding="utf-8") == original_raw
        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded
        assert list(tmp_path.glob("*.tmp")) == []

    def test_os_replace_failure_preserves_seeded_snapshot(self, tmp_path, monkeypatch):
        snapshot_path, seeded = _seed_snapshot(tmp_path)
        original_raw = snapshot_path.read_text(encoding="utf-8")

        page1 = _FakeResponse(
            200,
            {
                "object": "list",
                "total_cards": 1,
                "has_more": False,
                "data": [{"name": "New Card", "prices": {"usd": "12.00"}}],
            },
        )
        self._setup_env(tmp_path, monkeypatch, [page1])

        def failing_replace(src, dst):
            raise OSError("simulated atomic replace failure")

        monkeypatch.setattr(scryfall_prices.os, "replace", failing_replace)

        with pytest.raises(OSError, match="simulated atomic replace failure"):
            scryfall_prices.fetch_cards_over_one_dollar()

        assert snapshot_path.read_text(encoding="utf-8") == original_raw
        assert json.loads(snapshot_path.read_text(encoding="utf-8")) == seeded
        assert list(tmp_path.glob("*.tmp")) == []
