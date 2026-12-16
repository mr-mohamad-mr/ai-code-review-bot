import pytest

from reviewbot.webhook import SignatureError, decide, sign, verify_signature


def test_signature_roundtrip():
    body = b'{"a":1}'
    verify_signature("s3cret", body, sign("s3cret", body))


@pytest.mark.parametrize("secret,header", [
    ("s3cret", None),
    ("s3cret", "sha1=abc"),
    ("s3cret", "sha256=" + "0" * 64),
    ("", "sha256=" + "0" * 64),
])
def test_signature_rejected(secret, header):
    with pytest.raises(SignatureError):
        verify_signature(secret, b"{}", header)


def test_signature_rejects_tampered_body():
    sig = sign("k", b'{"a":1}')
    with pytest.raises(SignatureError):
        verify_signature("k", b'{"a":2}', sig)


def test_opened_pr_is_reviewed(pr_payload):
    d = decide("pull_request", pr_payload)
    assert d.review
    assert d.pr.full_name == "octo/demo" and d.pr.number == 7
    assert d.pr.head_sha == "abc123" and d.pr.installation_id == 4242 and d.pr.author == "dev1"


@pytest.mark.parametrize("action", ["synchronize", "reopened", "ready_for_review"])
def test_review_actions(pr_payload, action):
    pr_payload["action"] = action
    assert decide("pull_request", pr_payload).review


@pytest.mark.parametrize("action", ["closed", "labeled", "edited", None])
def test_ignored_actions(pr_payload, action):
    pr_payload["action"] = action
    assert not decide("pull_request", pr_payload).review


def test_other_events_ignored(pr_payload):
    assert decide("ping", {}).reason == "ping"
    assert not decide("push", pr_payload).review


def test_closed_state_not_reviewed(pr_payload):
    pr_payload["pull_request"]["state"] = "closed"
    assert not decide("pull_request", pr_payload).review


def test_malformed_payload(pr_payload):
    del pr_payload["pull_request"]["head"]
    d = decide("pull_request", pr_payload)
    assert not d.review and d.reason.startswith("malformed")


def test_non_ascii_signature_header_is_rejected_not_crashed():
    # str-vs-str hmac.compare_digest raises TypeError on non-ASCII input,
    # which used to surface as a 500 instead of a clean SignatureError.
    with pytest.raises(SignatureError):
        verify_signature("k", b"{}", "sha256=\u00e9\u00e9")
