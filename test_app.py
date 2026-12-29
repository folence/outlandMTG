#!/usr/bin/env python3
"""
Test suite for Outland MTG Finder
"""

import pytest
import json
import os
import tempfile
from pathlib import Path
import requests
from app import app, find_edhrec_url, validate_url
import log_config
import scryfall_prices
import utils
import datetime

# Configure test logger
logger = log_config.get_logger(__name__, 'test.log')

@pytest.fixture
def client():
    """Create a test client for the Flask app"""
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client

@pytest.fixture
def reset_rate_limits():
    """Reset rate limiting between tests"""
    # Import here to avoid circular imports
    import app
    # Reset the request history
    app.request_history = {}
    yield

# App tests
def test_home_page(client):
    """Test that the home page loads"""
    response = client.get('/')
    assert response.status_code == 200
    assert b'Outland MTG' in response.data

def test_health_check(client):
    """Test the health check endpoint"""
    response = client.get('/health')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert 'status' in data
    assert data['status'] == 'ok'
    assert 'logs_configured' in data
    assert data['logs_configured'] is True

def test_database_status(client):
    """Test the database status endpoint"""
    response = client.get('/database_status')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert 'outland_database' in data
    assert 'scryfall_database' in data
    assert 'next_scheduled_update' in data
    assert 'auto_update_enabled' in data

def test_validate_url():
    """Test URL validation for EDHRec links"""
    valid_urls = [
        "https://edhrec.com/commanders/kenrith",
        "http://edhrec.com/commanders/kenrith",
        "https://www.edhrec.com/commanders/kenrith"
    ]
    
    invalid_urls = [
        "https://edhrec.com/other/kenrith",
        "https://other-site.com/commanders/kenrith",
        "not-a-url",
        ""
    ]
    
    for url in valid_urls:
        assert validate_url(url) is True
    
    for url in invalid_urls:
        assert validate_url(url) is False

def test_find_edhrec_url():
    """Test EDHRec URL generation"""
    # Test basic URL generation
    url = find_edhrec_url("Kenrith, the Returned King")
    assert url is not None
    assert "edhrec.com/commanders/kenrith" in url.lower()
    
    # Test budget URL generation
    url = find_edhrec_url("Kenrith, the Returned King", max_price=30)
    assert url is not None
    assert "/budget" in url
    
    # Test expensive URL generation
    url = find_edhrec_url("Kenrith, the Returned King", max_price=150)
    assert url is not None
    assert "/expensive" in url

def test_search_commanders(client):
    """Test commander search endpoint"""
    # Test with valid query
    response = client.get('/search_commanders?q=kenrith')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    
    # Test with empty query
    response = client.get('/search_commanders?q=')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    assert len(data) == 0
    
    # Test with too short query
    response = client.get('/search_commanders?q=a')
    assert response.status_code == 200
    data = json.loads(response.data)
    assert isinstance(data, list)
    assert len(data) == 0

def test_rate_limiting(client, reset_rate_limits):
    """Test rate limiting"""
    # Make multiple requests quickly
    for _ in range(11):  # Should hit rate limit after 10 requests
        client.get('/search_commanders?q=kenrith')
    
    # Next request should be rate limited
    response = client.get('/search_commanders?q=kenrith')
    assert response.status_code == 429
    data = json.loads(response.data)
    assert 'error' in data
    assert 'Rate limit exceeded' in data['error']

def test_error_handling(client, reset_rate_limits):
    """Test error handling"""
    # Test with missing required field - this should work reliably
    response = client.post('/search_commander',
                          json={'max_price': 50},
                          content_type='application/json')
    assert response.status_code == 400
    data = json.loads(response.data)
    assert 'error' in data
    assert 'Commander name is required' in data['error']

def test_logging():
    """Test that logging is working"""
    # Test different log levels
    logger.debug("Test debug message")
    logger.info("Test info message")
    logger.warning("Test warning message")
    logger.error("Test error message")
    
    # Verify log file exists and has content
    log_file = utils.get_log_dir() / 'test.log'
    assert log_file.exists()
    with open(log_file, 'r') as f:
        content = f.read()
        assert "Test debug message" in content
        assert "Test info message" in content
        assert "Test warning message" in content
        assert "Test error message" in content

# Utils tests
class TestUtils:
    """Tests for the utils module"""
    
    def test_get_data_dir(self):
        """Test get_data_dir function"""
        data_dir = utils.get_data_dir()
        assert isinstance(data_dir, Path)
        # Check the path is absolute
        assert data_dir.is_absolute()
        # Path should end with 'data'
        assert data_dir.name == 'data'

    def test_get_log_dir(self):
        """Test get_log_dir function"""
        log_dir = utils.get_log_dir()
        assert isinstance(log_dir, Path)
        # Check the path is absolute
        assert log_dir.is_absolute()
        # Path should end with 'logs'
        assert log_dir.name == 'logs'
        # Path should be a subdirectory of data_dir
        assert log_dir.parent.name == 'data'
        # Directory should exist
        assert log_dir.exists()
        assert log_dir.is_dir()

    def test_get_log_file(self):
        """Test get_log_file function"""
        log_file = utils.get_log_file('test.log')
        assert isinstance(log_file, Path)
        # Path should end with 'test.log'
        assert log_file.name == 'test.log'
        # Parent directory should be logs
        assert log_file.parent.name == 'logs'

    def test_json_file_operations(self):
        """Test JSON file operations"""
        # Create a temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            # Mock the get_data_dir function to return our temp directory
            original_get_data_dir = utils.get_data_dir
            utils.get_data_dir = lambda: Path(temp_dir)
            
            try:
                # Test data
                test_data = {'key1': 'value1', 'key2': [1, 2, 3], 'key3': {'nested': 'value'}}
                
                # Test saving
                assert utils.save_json_file(test_data, 'test.json')
                
                # Check the file exists
                json_path = Path(temp_dir) / 'test.json'
                assert json_path.exists()
                
                # Test loading
                loaded_data = utils.load_json_file('test.json')
                assert loaded_data == test_data
                
                # Test loading non-existent file
                empty_data = utils.load_json_file('nonexistent.json')
                assert empty_data == {}
            finally:
                # Restore the original function
                utils.get_data_dir = original_get_data_dir

    def test_normalize_card_name(self):
        """Test normalize_card_name function"""
        # Test various card name formats
        assert utils.normalize_card_name("Lightning Bolt") == "lightningbolt"
        assert utils.normalize_card_name("Jace, the Mind Sculptor") == "jacethemindsculptor"
        assert utils.normalize_card_name("Liliana of the Veil") == "lilianaoftheveil"
        assert utils.normalize_card_name("   Black Lotus   ") == "blacklotus"
        assert utils.normalize_card_name("Gaea's Cradle") == "gaeascradle"
        
        # Test that different variations normalize to the same value
        variations = [
            "Jace, the Mind Sculptor",
            "jace, the mind sculptor",
            "Jace the Mind Sculptor",
            "jace the mind sculptor",
            "JACE, THE MIND SCULPTOR"
        ]
        normalized = utils.normalize_card_name(variations[0])
        for var in variations[1:]:
            assert utils.normalize_card_name(var) == normalized

    def test_format_timestamp(self):
        """Test format_timestamp function"""
        # We'll only test the format pattern instead of exact timestamp 
        # to avoid timezone issues
        
        # Test with current time
        now_formatted = utils.format_timestamp()
        # Verify the format matches YYYY-MM-DD HH:MM:SS
        assert len(now_formatted) == 19
        assert now_formatted[4] == '-' and now_formatted[7] == '-'
        assert now_formatted[10] == ' '
        assert now_formatted[13] == ':' and now_formatted[16] == ':'
        
        # Test with specific timestamp, but don't assert exact time
        timestamp = 1609459200  # 2021-01-01 00:00:00 UTC
        formatted = utils.format_timestamp(timestamp)
        assert formatted.startswith("2021-01-01")  # Only check the date part
        assert len(formatted) == 19
        assert formatted[10] == ' '
        assert formatted[13] == ':' and formatted[16] == ':'

    def test_file_age_days(self):
        """Test get_file_age_days function"""
        # Create a temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            # Mock the get_data_dir function to return our temp directory
            original_get_data_dir = utils.get_data_dir
            utils.get_data_dir = lambda: Path(temp_dir)
            
            try:
                # Create a test file
                test_file_path = Path(temp_dir) / 'test_age.txt'
                with open(test_file_path, 'w') as f:
                    f.write('test')
                
                # Test with existing file
                age = utils.get_file_age_days('test_age.txt')
                assert age < 1.0  # File should be less than a day old
                
                # Test with non-existent file
                infinite_age = utils.get_file_age_days('nonexistent.txt')
                assert infinite_age == float('inf')
            finally:
                # Restore the original function
                utils.get_data_dir = original_get_data_dir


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
