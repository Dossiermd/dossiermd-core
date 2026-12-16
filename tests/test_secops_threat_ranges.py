"""In-memory threat ranges: bisect over sorted spans, and Tor stays a flag."""

import pytest

from app.models.secops import THREAT_TAGS
from app.services.secops import threat_ranges
from app.services.secops.threat_ranges import clear, load, match


@pytest.fixture(autouse=True)
def _empty_ranges():
    clear()
    yield
    clear()


def test_match_inside_and_outside_range():
    assert load("feodo", ["198.51.100.0/24", "203.0.113.7/32"]) == 2
    assert match("198.51.100.0") == ("feodo", False)
    assert match("198.51.100.255") == ("feodo", False)
    assert match("203.0.113.7") == ("feodo", False)
    assert match("198.51.101.0") == (None, False)
    assert match("198.51.99.255") == (None, False)
    assert match("203.0.113.8") == (None, False)


def test_tor_is_a_flag_never_a_tag():
    load("tor", ["192.0.2.1/32"])
    assert match("192.0.2.1") == (None, True)
    assert match("192.0.2.2") == (None, False)


@pytest.mark.parametrize("feed", ["feodo", "drop"])
def test_a_tor_exit_on_a_threat_feed_carries_no_tag(feed):
    """The Tor privacy rule has no exception for an exit that a feed also lists."""
    load("tor", ["192.0.2.1/32"])
    load(feed, ["192.0.2.0/24"])
    assert match("192.0.2.1") == (None, True)
    assert match("192.0.2.2") == (feed, False)


def test_clear_empties():
    load("feodo", ["198.51.100.0/24"])
    load("tor", ["192.0.2.1/32"])
    clear()
    assert match("198.51.100.1") == (None, False)
    assert match("192.0.2.1") == (None, False)


def test_ipv6_range():
    load("drop", ["2001:db8:aa::/48"])
    assert match("2001:db8:aa:1::1") == ("drop", False)
    assert match("2001:db8:ab::1") == (None, False)


def test_families_do_not_cross():
    load("drop", ["0.0.0.0/8"])
    assert match("::1") == (None, False)


def test_mapped_ipv4_matches():
    load("feodo", ["198.51.100.0/24"])
    assert match("::ffff:198.51.100.9") == ("feodo", False)


MAPPED_CIDRS = [
    ("::ffff:192.0.2.1/128", "192.0.2.1", "192.0.2.2"),
    ("::ffff:192.0.2.0/120", "192.0.2.200", "192.0.3.0"),
    ("::ffff:192.0.2.9/120", "192.0.2.200", "192.0.3.0"),
]


@pytest.mark.parametrize(("cidr", "inside", "outside"), MAPPED_CIDRS)
def test_a_mapped_cidr_matches_as_ipv4(cidr, inside, outside):
    """match() unmaps the address, so an entry kept in the IPv6 table is never reached."""
    assert load("feodo", [cidr]) == 1
    assert match(inside) == ("feodo", False)
    assert match(f"::ffff:{inside}") == ("feodo", False)
    assert match(outside) == (None, False)


@pytest.mark.parametrize(("cidr", "inside", "outside"), MAPPED_CIDRS)
def test_a_tor_exit_listed_in_mapped_form_still_outranks_a_tag(cidr, inside, outside):
    load("tor", [cidr])
    load("drop", ["192.0.2.0/23"])
    assert match(inside) == (None, True)
    assert match(f"::ffff:{inside}") == (None, True)
    assert match(outside) == ("drop", False)


def test_bad_cidr_is_skipped():
    assert load("feodo", ["not-a-cidr", "", "198.51.100.0/33", "198.51.100.0/24"]) == 1
    assert match("198.51.100.1") == ("feodo", False)


def test_host_bits_are_accepted_as_the_network():
    load("feodo", ["198.51.100.9/24"])
    assert match("198.51.100.200") == ("feodo", False)


def test_bad_or_absent_address_matches_nothing():
    load("feodo", ["198.51.100.0/24"])
    assert match(None) == (None, False)
    assert match("") == (None, False)
    assert match("not-an-ip") == (None, False)


def test_nested_and_overlapping_ranges_all_match():
    """A bisect over unmerged spans lands on the inner range and misses the outer one."""
    load("drop", ["10.0.0.0/8", "10.1.0.0/16", "10.1.2.0/24"])
    assert match("10.0.0.1") == ("drop", False)
    assert match("10.1.2.3") == ("drop", False)
    assert match("10.1.3.0") == ("drop", False)
    assert match("10.2.0.0") == ("drop", False)
    assert match("10.255.255.255") == ("drop", False)
    assert match("11.0.0.0") == (None, False)


def test_a_reload_replaces_that_feed_only():
    load("feodo", ["198.51.100.0/24"])
    load("drop", ["203.0.113.0/24"])
    load("feodo", ["192.0.2.0/24"])
    assert match("198.51.100.1") == (None, False)
    assert match("192.0.2.1") == ("feodo", False)
    assert match("203.0.113.1") == ("drop", False)


def test_an_empty_reload_empties_the_feed():
    load("feodo", ["198.51.100.0/24"])
    assert load("feodo", []) == 0
    assert match("198.51.100.1") == (None, False)


def test_an_address_on_both_tag_feeds_is_deterministic():
    load("drop", ["198.51.100.0/24"])
    load("feodo", ["198.51.100.0/24"])
    assert match("198.51.100.1") == ("feodo", False)


def test_every_tag_fits_the_table_check():
    assert threat_ranges._TAG_FEEDS == THREAT_TAGS
