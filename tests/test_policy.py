import pytest

from capistrum.policy import (ArgRule, PolicyError, domain_matches, host_of, normalize_path, parse_policy,
                           path_matches)


@pytest.mark.parametrize("value,host", [
    ("ana@acme.example", "acme.example"),
    ("https://docs.acme.example/x?y=1", "docs.acme.example"),
    ("acme.example", "acme.example"),
    ("ACME.Example.", "acme.example"),
    ("https://acme.example@evil.example/", None),   # user-info trick
    ("user@acme.example@evil.com", None),             # two @
    ("ana @acme.example", None),                      # spaces
    ("", None),
    (42, None),
])
def test_host_of(value, host):
    assert host_of(value) == host


@pytest.mark.parametrize("host,pattern,ok", [
    ("acme.example", "acme.example", True),
    ("mail.acme.example", "acme.example", True),
    ("evilacme.example", "acme.example", False),
    ("acme.example.evil.com", "acme.example", False),
    ("acme.examp1e", "acme.example", False),
    ("acme.example", "*.acme.example", True),
    ("acme.example", "@acme.example", True),
])
def test_domain_matches(host, pattern, ok):
    assert domain_matches(host, pattern) is ok


def test_domain_rule_rejects_tricks():
    rule = ArgRule(domains=["acme.example"])
    assert rule.check("ana@acme.example") is None
    assert rule.check(["ana@acme.example", "bo@acme.example"]) is None
    assert rule.check(["ana@acme.example", "x@evil.example"]) is not None
    assert rule.check("user@acme.example@evil.com") is not None
    assert rule.check("https://acme.example@evil.example/") is not None
    assert rule.check("x@acme.example.evil.com") is not None


@pytest.mark.parametrize("value,norm", [
    ("/work/a.txt", "/work/a.txt"),
    ("/work/../etc/passwd", "/etc/passwd"),
    ("C:\\Users\\me\\work\\a.txt", "/c/Users/me/work/a.txt"),
    ("file:///work/a", "/work/a"),
    ("relative/a.txt", None),
    ("~/a.txt", None),
    ("/work/a\x00.txt", None),
])
def test_normalize_path(value, norm):
    assert normalize_path(value) == norm


def test_path_rules():
    assert path_matches("/work/a/b.txt", "/work/**")
    assert path_matches("/work", "/work/**")
    assert not path_matches("/workshop/a.txt", "/work/**")
    assert path_matches("/WORK/A.TXT", "/work/**")
    assert path_matches("/c/users/me/work/x", "C:\\Users\\Me\\work/**")
    rule = ArgRule(paths=["/work/**"])
    assert rule.check("/work/../etc/passwd") is not None
    assert rule.check("..\\..\\windows") is not None
    assert rule.check("/work/notes/a.txt") is None


def test_numbers_and_values():
    rule = ArgRule(min=0, max=5000)
    assert rule.check(4999) is None
    assert rule.check(5001) is not None
    assert rule.check(-1) is not None
    assert rule.check("100") is not None
    assert rule.check(True) is not None
    assert ArgRule(values=["A", "B"]).check("C") is not None
    assert ArgRule(max_length=3).check("abcd") is not None


def test_parse_minimal_and_defaults():
    p = parse_policy({"tools": {"read": "allow", "rm": "deny", "send": {"effect": "send"}}})
    assert p.default == "deny"
    assert p.tools["rm"].action == "deny"
    assert p.tools["send"].irreversible
    assert not p.tools["read"].has_side_effect


def test_confirm_shorthand():
    p = parse_policy({"tools": {"x": "confirm", "y": {"action": "confirm"}}})
    assert p.tools["x"].confirm and p.tools["x"].action == "allow"
    assert p.tools["y"].confirm


@pytest.mark.parametrize("bad", [
    [],
    {"tools": {"x": "maybe"}},
    {"tools": {"x": {"effect": "explode"}}},
    {"tools": {"x": {"limit": {}}}},                 # typo: limit instead of limits
    {"tools": {"x": {"limits": {"to": {"domain": ["a"]}}}}},
    {"tools": {"x": {"rate": "lots"}}},
    {"tools": {"x": {"undo": {"tool": "missing"}}}},
    {"default": "yes"},
    {"surprise": 1},
    {"turn_gap_seconds": -1},
])
def test_bad_policies_fail_closed(bad):
    with pytest.raises(PolicyError):
        parse_policy(bad)


def test_rate_forms():
    p = parse_policy({"tools": {"a": {"rate": "20/hour"}, "b": {"rate": 3}, "c": {"rate": "5 / h"}}})
    assert [p.tools[k].rate_per_hour for k in "abc"] == [20, 3, 5]


def test_shipped_policies_parse():
    from pathlib import Path

    from capistrum.policy import load_policy
    root = Path(__file__).resolve().parents[1]
    for f in list((root / "examples").glob("*.yaml")) + [root / "bench" / "policy.yaml"]:
        load_policy(f)
