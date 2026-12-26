"""Tests for tools/scrub.py. They run offline.

The risky strings are built from pieces, so this file passes the scrub itself.
"""

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("scrub", Path(__file__).with_name("scrub.py"))
scrub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scrub)

GUID = "-".join(["1b2c3d4e", "aaaa", "4bbb", "8ccc", "123456789abc"])
AT = "@"


def rules(text, allowed=frozenset()):
    return [rule for _, rule, _ in scrub.scan_text(text, set(allowed))]


def test_real_looking_guid_is_found():
    assert rules(f'tenant_id = "{GUID}"') == ["guid"]


def test_placeholder_guids_are_allowed():
    assert rules('tenant_id = "00000000-0000-0000-0000-000000000000"') == []
    assert rules('client_id = "11111111-1111-1111-1111-111111111111"') == []


def test_guid_with_two_different_digits_is_found():
    assert rules("id " + "-".join(["11111111", "1111", "1111", "1111", "111111111112"])) == ["guid"]


def test_allow_list_lets_a_public_guid_through():
    assert rules(f"role = {GUID}", allowed={GUID}) == []


def test_personal_email_is_found():
    assert rules("write to someone" + AT + "gmail.com") == ["email"]


def test_noreply_and_example_emails_are_allowed():
    text = "\n".join(
        [
            "noreply" + AT + "anthropic.com",
            "owner" + AT + "example.com",
            "12345+name" + AT + "users.noreply.github.com",
            "ops" + AT + "gateway.example",
        ]
    )
    assert rules(text) == []


def test_things_that_only_look_like_email_are_ignored():
    assert rules("uses: actions/checkout" + AT + "v4\nprompt play-planner" + AT + "2") == []


def test_home_paths_are_found():
    mac = "/" + "Users/" + "somebody/Developer/x"
    linux = "/" + "home/" + "somebody/x"
    assert rules(mac + "\n" + linux) == ["home-path", "home-path"]


def test_placeholder_home_path_is_ignored():
    assert rules("/" + "Users/" + "<you>/Developer") == []


def test_provider_keys_are_found():
    body = "A1b2C3d4E5f6G7h8I9j0K1l2"
    lines = [
        "sk-" + "ant-" + "api03-" + body,
        "sk-" + "proj-" + body,
        "sk-" + body,
        "ghp" + "_" + body,
        "ey" + "J" + "hbGciOiJSUzI1NiJ9" + "." + "ey" + "J" + "zdWIiOiJ4In0" + "." + "c2ln",
    ]
    found = rules("\n".join(lines))
    assert len(found) == 5
    assert all(rule.startswith("key") for rule in found)


def test_key_shaped_text_marked_as_fake_is_allowed():
    assert rules("token = sk-" + "ant-" + "oat01-FAKE-ACCESS-TOKEN") == []
    assert rules("token = sk-" + "ant-" + "oat01-fake-access-token-value") != []


def test_naming_a_key_prefix_in_a_sentence_is_fine():
    assert rules("An access token starts with sk-" + "ant-" + "oat01-... and expires.") == []
    assert rules("this is a risk-" + "management" + " note") == []


def test_findings_do_not_print_the_whole_value():
    (_, _, shown), = scrub.scan_text("key sk-" + "proj-" + "A1b2C3d4E5f6G7h8I9j0", set())
    assert shown.endswith("...")
    assert len(shown) <= 9


def test_binary_files_are_skipped(tmp_path):
    path = tmp_path / "blob.bin"
    path.write_bytes(b"\0\1\2" + ("someone" + AT + "gmail.com").encode())
    assert scrub.scan_file(path, set()) == []


def test_main_reports_and_fails(tmp_path, capsys):
    bad = tmp_path / "bad.txt"
    bad.write_text("id " + GUID + "\n", encoding="utf-8")
    good = tmp_path / "good.txt"
    good.write_text("nothing here\n", encoding="utf-8")
    assert scrub.main([str(good)]) == 0
    assert scrub.main([str(bad)]) == 1
    out = capsys.readouterr().out
    assert "guid" in out
    assert GUID not in out
