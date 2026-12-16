"""Threat feeds: an outbound fetch that is a choice, strictly parsed, and never trusted blindly."""

import asyncio
import datetime
import gzip
import hashlib
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.config import get_settings
from app.services.secops import feeds, state, threat_ranges
from app.services.secops.constants import FEED_MAX_BYTES, FEED_MAX_ENTRIES
from tests.conftest import _sqlite_engine

NOW = datetime.datetime(2026, 11, 6, 6, 33, tzinfo=datetime.UTC)
FIXTURES = Path(__file__).parent / "fixtures" / "secops_feeds"
PREVIOUS = {
    "fetched_at": "2026-11-06T00:33:00+00:00",
    "sha256": "ab" * 32,
    "count": 1,
    "entries": ["9.9.9.9/32"],
}


def fixture_body(name):
    return (FIXTURES / f"{name}.txt").read_bytes()


class Remote:
    """Answers the feed URLs from a table. Anything else fails the test."""

    def __init__(self):
        self.answers = {spec.url: fixture_body(name) for name, spec in feeds.FEEDS.items()}
        self.requests = []
        self.validated = []
        self.clients = []

    def handle(self, request):
        self.requests.append(request)
        answer = self.answers[str(request.url)]
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, content=answer)

    def validate(self, url):
        self.validated.append(url)
        return ("203.0.113.5",)


@pytest.fixture
def remote(monkeypatch):
    fake = Remote()

    def client(url, addresses, **kwargs):
        fake.clients.append({"url": url, "addresses": addresses, **kwargs})
        return httpx.AsyncClient(transport=httpx.MockTransport(fake.handle), **kwargs)

    monkeypatch.setattr(feeds, "pinned_client", client)
    monkeypatch.setattr(feeds, "validate_public_url", fake.validate)
    return fake


@pytest_asyncio.fixture
async def factory(monkeypatch):
    engine = await _sqlite_engine()
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker)
    yield sessionmaker
    await engine.dispose()


@pytest.fixture
def configure(monkeypatch):
    def _configure(*names):
        monkeypatch.setattr(get_settings(), "secops_feeds", list(names))

    return _configure


async def stored(name):
    async with db.SessionLocal() as session:
        return await state.read_feed(session, name)


async def seed_previous(name):
    async with db.SessionLocal() as session:
        await state.write_feed(session, name, PREVIOUS)
        await session.commit()


def test_catalog_is_the_contract():
    assert {name: (spec.url, spec.licence) for name, spec in feeds.FEEDS.items()} == {
        "feodo": (
            "https://feodotracker.abuse.ch/downloads/ipblocklist.txt",
            "CC0: free for any use, commercial included (https://abuse.ch/terms-of-use/)",
        ),
        "drop": (
            "https://www.spamhaus.org/drop/drop.txt",
            "Spamhaus DROP terms: free, no licence to the data, no use of the Spamhaus name"
            " in commercial material (https://www.spamhaus.org/drop/terms/)",
        ),
        "tor": (
            "https://check.torproject.org/torbulkexitlist",
            "Tor Project public exit list; Tor Metrics publishes the exit lists under CC0"
            " (https://metrics.torproject.org/)",
        ),
    }


async def test_off_by_default_fetches_nothing(remote, factory):
    assert get_settings().secops_feeds == []

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert remote.requests == []
    assert remote.validated == []
    assert await stored("feodo") == {}


async def test_only_configured_feeds_are_fetched(remote, factory, configure):
    configure("feodo", "tor")

    counts = await feeds.refresh_feeds(now=NOW)

    assert counts == {"feodo": 2, "tor": 3}
    assert sorted(str(r.url) for r in remote.requests) == sorted(
        [feeds.FEEDS["feodo"].url, feeds.FEEDS["tor"].url]
    )
    assert await stored("drop") == {}


async def test_stored_row_has_the_frozen_shape(remote, factory, configure):
    configure("drop", "tor")

    await feeds.refresh_feeds(now=NOW)

    assert await stored("drop") == {
        "version": 1,
        "fetched_at": NOW.isoformat(),
        "sha256": hashlib.sha256(fixture_body("drop")).hexdigest(),
        "count": 3,
        "entries": ["41.0.16.0/20", "45.56.192.0/22", "77.134.128.0/19"],
    }


async def test_url_goes_through_validate_public_url_with_redirects_off(remote, factory, configure):
    configure("feodo")
    url = feeds.FEEDS["feodo"].url
    target = "http://169.254.169.254/latest/meta-data/"
    remote.answers[url] = httpx.Response(302, headers={"location": target})
    await seed_previous("feodo")

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert remote.validated == [url]
    # The client is pinned to the checked address (pinned_client keeps redirects off).
    assert remote.clients[0]["url"] == url
    assert remote.clients[0]["addresses"] == ("203.0.113.5",)
    assert [str(r.url) for r in remote.requests] == [url]
    assert await stored("feodo") == {**PREVIOUS, "version": 1}


async def test_a_refused_url_is_never_requested(remote, factory, configure, monkeypatch):
    def refuse(_url):
        raise ValueError("non-public address")

    monkeypatch.setattr(feeds, "validate_public_url", refuse)
    configure("feodo")

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert remote.requests == []


async def test_size_cap(remote, factory, configure):
    configure("feodo")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = b"1.1.1.1\n" * (FEED_MAX_BYTES // 8 + 1)

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


async def test_size_cap_holds_without_a_declared_length(remote, factory, configure):
    class Unbounded(httpx.AsyncByteStream):
        sent = 0

        async def __aiter__(self):
            while True:
                self.sent += 65536
                yield b"1" * 65536

    configure("feodo")
    await seed_previous("feodo")
    body = Unbounded()
    remote.answers[feeds.FEEDS["feodo"].url] = httpx.Response(200, stream=body)

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert body.sent <= FEED_MAX_BYTES + 65536
    assert await stored("feodo") == {**PREVIOUS, "version": 1}


async def test_the_deadline_covers_a_slow_drip_body(remote, factory, configure, monkeypatch):
    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.01)
                yield b"1.1.1.1\n"

    monkeypatch.setattr(feeds, "FEED_TIMEOUT_S", 0.05)
    configure("feodo")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = httpx.Response(200, stream=Drip())

    assert await asyncio.wait_for(feeds.refresh_feeds(now=NOW), timeout=5) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


def test_strict_parsing():
    text = "\n".join(
        [
            "# a comment",
            "",
            "1.1.1.1",
            "1.1.1.1",
            "8.8.8.8 # inline comment",
            "not-an-address",
            "1.2.3.4,extra",
            "1.2.3.4 5.6.7.8",
            "0.0.0.0/0",
            "::/0",
            "10.0.0.5",
            "192.168.1.1",
            "127.0.0.1",
            "169.254.169.254",
            "100.64.0.1",
            "224.0.0.1",
            "::1",
            "fe80::1",
            "fc00::1",
            "2a00:1450::1%eth0",
            "::ffff:10.0.0.1",
            "::ffff:9.9.9.9",
            "2A00:1450:4001::1",
        ]
    )

    assert feeds.parse_feodo(text) == [
        "1.1.1.1/32",
        "8.8.8.8/32",
        "9.9.9.9/32",
        "2a00:1450:4001::1/128",
    ]
    assert feeds.parse_tor(text) == feeds.parse_feodo(text)


def test_drop_parsing_refuses_a_range_that_would_tag_everyone():
    text = "\n".join(
        [
            "; DROP-format list",
            "41.0.16.0/20 ; X1",
            "0.0.0.0/0 ; X1",
            "::/0",
            "128.0.0.0/1",
            "0.0.0.0/1",
            "2000::/3",
            "4.0.0.0/7",
            "10.0.0.0/8",
            "172.0.0.0/11",
            "::ffff:0:0/96",
            "::ffff:0:0/100",
            "1.2.3.4/24",
            "1.0.0.0/8",
            "4.0.0.0/9",
            "2a00::/16",
        ]
    )

    assert feeds.parse_drop(text) == ["41.0.16.0/20"]


def test_drop_parsing_refuses_a_wide_entry_that_holds_private_space():
    text = "\n".join(
        [
            "172.0.0.0/8",
            "169.0.0.0/8",
            "100.0.0.0/8",
            "198.0.0.0/8",
            "172.0.0.0/10",
            "169.192.0.0/10",
            "192.128.0.0/10",
            "198.0.0.0/10",
            "172.32.0.0/11 ; X2",
        ]
    )

    assert feeds.parse_drop(text) == ["172.32.0.0/11"]


def test_drop_parsing_keeps_the_widest_entries_a_real_list_holds():
    assert feeds.parse_drop("4.0.0.0/10\n2a00:1450::/32\n") == ["4.0.0.0/10", "2a00:1450::/32"]


def public_slash_tens(count):
    octets = [octet for octet in range(1, 15) if octet != 10]
    return [f"{octet}.{second}.0.0/10" for octet in octets for second in (0, 64, 128, 192)][:count]


def test_drop_parsing_caps_the_share_of_ipv4_a_list_may_cover():
    assert len(feeds.parse_drop("\n".join(public_slash_tens(51)))) == 51
    with pytest.raises(ValueError):
        feeds.parse_drop("\n".join(public_slash_tens(52)))


@pytest.mark.parametrize(
    "lines",
    [[f"{octet}.0.0.0/8" for octet in range(1, 224)], public_slash_tens(52)],
    ids=["every-slash-8", "too-many-slash-10s"],
)
async def test_a_body_that_would_tag_everyone_keeps_last_good(remote, factory, configure, lines):
    configure("drop", "tor")
    await seed_previous("drop")
    remote.answers[feeds.FEEDS["drop"].url] = "\n".join(lines).encode()

    assert await feeds.refresh_feeds(now=NOW) == {"tor": 3}
    await feeds.reload_ranges()

    assert await stored("drop") == {**PREVIOUS, "version": 1}
    assert threat_ranges.match("8.8.8.8") == (None, False)
    assert threat_ranges.match("172.16.0.5") == (None, False)
    assert threat_ranges.match("9.9.9.9") == ("drop", False)


def test_a_host_feed_refuses_a_range():
    assert feeds.parse_feodo("41.0.16.0/20\n2.2.2.2\n") == ["2.2.2.2/32"]
    assert feeds.parse_tor("41.0.16.0/20\n2.2.2.2\n") == ["2.2.2.2/32"]


def test_a_mapped_range_is_stored_as_ipv4():
    assert feeds.parse_drop("::ffff:41.0.16.0/116 ; X1\n") == ["41.0.16.0/20"]


@pytest.mark.parametrize("parse", [feeds.parse_feodo, feeds.parse_drop, feeds.parse_tor])
def test_entry_cap(parse):
    def hosts(count):
        return "\n".join(f"{i >> 16 & 255 | 32}.{i >> 8 & 255}.{i & 255}.1" for i in range(count))

    assert len(parse(hosts(FEED_MAX_ENTRIES))) == FEED_MAX_ENTRIES
    with pytest.raises(ValueError):
        parse(hosts(FEED_MAX_ENTRIES + 1))


async def test_too_many_entries_keeps_last_good(remote, factory, configure, monkeypatch):
    monkeypatch.setattr(feeds, "FEED_MAX_ENTRIES", 1)
    configure("feodo")
    await seed_previous("feodo")

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500, content=b"1.1.1.1\n"),
        httpx.Response(403, content=b"1.1.1.1\n"),
        httpx.Response(204),
        httpx.Response(
            200, content=gzip.compress(b"1.1.1.1\n"), headers={"content-encoding": "gzip"}
        ),
    ],
    ids=["500", "403", "204", "gzip"],
)
async def test_failure_keeps_last_good(remote, factory, configure, answer):
    configure("feodo", "tor")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = answer

    counts = await feeds.refresh_feeds(now=NOW)

    assert counts == {"tor": 3}, "one failed feed must not stop the next"
    assert await stored("feodo") == {**PREVIOUS, "version": 1}


async def test_a_transport_failure_keeps_last_good(remote, factory, configure):
    configure("feodo")
    await seed_previous("feodo")

    def explode(request):
        raise httpx.ConnectError("refused", request=request)

    remote.handle = explode

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


@pytest.mark.parametrize(
    "body",
    [b"", b"<html><body>Maintenance</body></html>\n", b"# only comments\n"],
    ids=["empty", "html", "comments"],
)
async def test_a_200_with_nothing_usable_keeps_last_good(remote, factory, configure, body):
    configure("feodo")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = body

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


FEODO_EMPTY = b"""################################################################
# abuse.ch Feodo Tracker Botnet C2 IP Blocklist (IPs only)     #
# Last updated: 2026-11-06 00:00:00 UTC                        #
################################################################
#
# DstIP
# END 0 entries"""


async def test_a_verified_empty_feodo_list_is_a_good_fetch(remote, factory, configure):
    configure("feodo", "tor")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = FEODO_EMPTY
    threat_ranges.load("feodo", PREVIOUS["entries"])

    assert await feeds.refresh_feeds(now=NOW) == {"feodo": 0, "tor": 3}

    row = await stored("feodo")
    assert (row["fetched_at"], row["count"], row["entries"]) == (NOW.isoformat(), 0, [])
    assert await feeds.reload_ranges() == 3
    assert threat_ranges.match("9.9.9.9") == (None, False)


@pytest.mark.parametrize(
    "body",
    [
        b"# END 5 entries\n",
        b"# DstIP\n",
        b"<html>Maintenance</html>\n# END 0 entries\n",
        b"# END 0 entries\n# more to come\n",
    ],
    ids=["count-says-entries", "no-trailer", "page-with-trailer", "trailer-not-last"],
)
async def test_only_the_exact_empty_form_counts_as_empty(remote, factory, configure, body):
    configure("feodo")
    await seed_previous("feodo")
    remote.answers[feeds.FEEDS["feodo"].url] = body

    assert await feeds.refresh_feeds(now=NOW) == {}

    assert await stored("feodo") == {**PREVIOUS, "version": 1}


@pytest.mark.parametrize("name", ["drop", "tor"])
async def test_no_other_feed_may_be_empty(remote, factory, configure, name):
    configure(*{name, "tor"})
    await seed_previous(name)
    remote.answers[feeds.FEEDS[name].url] = FEODO_EMPTY

    assert name not in await feeds.refresh_feeds(now=NOW)

    assert await stored(name) == {**PREVIOUS, "version": 1}


async def test_failure_log_names_only_the_feed_and_error_type(remote, factory, configure, caplog):
    configure("feodo")
    url = feeds.FEEDS["feodo"].url

    def explode(request):
        raise httpx.ConnectError(f"refused {url}", request=request)

    remote.handle = explode

    with caplog.at_level("WARNING", logger=feeds.__name__):
        await feeds.refresh_feeds(now=NOW)

    assert [r.getMessage() for r in caplog.records] == [
        "secops feed feodo refresh failed: ConnectError"
    ]


async def test_reload_ranges_loads_memory(remote, factory, configure):
    configure("feodo", "drop", "tor")
    await feeds.refresh_feeds(now=NOW)
    assert threat_ranges.match("52.20.30.40") == (None, False)

    assert await feeds.reload_ranges() == 8

    assert threat_ranges.match("52.20.30.40") == ("feodo", False)
    assert threat_ranges.match("41.0.20.9") == ("drop", False)
    assert threat_ranges.match("45.83.104.1") == (None, True)
    assert threat_ranges.match("1.1.1.1") == (None, False)


async def test_reload_ignores_a_stored_feed_no_longer_configured(remote, factory, configure):
    configure("feodo", "drop", "tor")
    await feeds.refresh_feeds(now=NOW)
    configure("feodo", "tor")

    assert await feeds.reload_ranges() == 5

    assert threat_ranges.match("41.0.20.9") == (None, False)


async def test_reload_with_nothing_stored_loads_nothing(factory, configure):
    configure("feodo")

    assert await feeds.reload_ranges() == 0

    assert threat_ranges.match("52.20.30.40") == (None, False)


async def test_tag_feeds_wait_for_the_tor_list(remote, factory, configure):
    configure("feodo", "drop", "tor")
    tor_url = feeds.FEEDS["tor"].url
    remote.answers[feeds.FEEDS["drop"].url] = b"45.83.104.0/24 ; X1\n"
    remote.answers[tor_url] = httpx.Response(503)
    assert await feeds.refresh_feeds(now=NOW) == {"feodo": 2, "drop": 1}

    assert await feeds.reload_ranges() == 0

    assert threat_ranges.match("45.83.104.1") == (None, False)
    assert threat_ranges.match("52.20.30.40") == (None, False)

    remote.answers[tor_url] = fixture_body("tor")
    await feeds.refresh_feeds(now=NOW)
    await feeds.reload_ranges()

    assert threat_ranges.match("45.83.104.1") == (None, True)
    assert threat_ranges.match("52.20.30.40") == ("feodo", False)


async def test_waiting_for_tor_leaves_the_tag_feeds_in_memory(factory, configure):
    configure("feodo", "tor")
    threat_ranges.load("feodo", ["52.20.30.40/32"])
    await seed_previous("feodo")

    assert await feeds.reload_ranges() == 0

    assert threat_ranges.match("52.20.30.40") == ("feodo", False)
    assert threat_ranges.match("9.9.9.9") == (None, False)


@pytest.mark.parametrize(
    "order", [("drop", "tor"), ("tor", "drop")], ids=["drop-first", "tor-first"]
)
async def test_tor_loads_first_whatever_the_config_order(
    remote, factory, configure, monkeypatch, order
):
    configure(*order)
    await feeds.refresh_feeds(now=NOW)
    loaded = []
    real_load = threat_ranges.load

    def spy(feed, cidrs):
        loaded.append(feed)
        return real_load(feed, cidrs)

    monkeypatch.setattr(feeds.threat_ranges, "load", spy)

    await feeds.reload_ranges()

    assert loaded == ["tor", "drop"]


async def test_reload_read_failure_propagates_and_keeps_memory(factory, configure, monkeypatch):
    configure("feodo", "tor")
    threat_ranges.load("feodo", ["52.20.30.40/32"])

    async def broken(_session, _name):
        raise RuntimeError("database down")

    monkeypatch.setattr(feeds.state, "read_feed", broken)

    with pytest.raises(RuntimeError):
        await feeds.reload_ranges()

    assert threat_ranges.match("52.20.30.40") == ("feodo", False)


async def test_no_user_data_in_the_request(remote, factory, configure):
    configure("feodo", "drop", "tor")

    await feeds.refresh_feeds(now=NOW)

    assert len(remote.requests) == 3
    for request in remote.requests:
        assert request.method == "GET"
        assert request.content == b""
        assert request.url.query == b""
        assert request.url.fragment == ""
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        assert request.url.scheme == "https"


async def test_asks_for_the_identity_encoding_read_bounded_body_requires(
    remote, factory, configure
):
    configure("feodo")

    await feeds.refresh_feeds(now=NOW)

    assert remote.requests[0].headers["accept-encoding"] == "identity"
