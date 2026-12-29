import logging

import pytest
from gateway.config import AccessConfig, load_config, private_values
from homebrain_contracts import logs

UUID = "00000000-0000-4000-8000-0000000000aa"


@pytest.fixture(autouse=True)
def hidden(monkeypatch):
    monkeypatch.setattr(logs, "_hidden", set())


@pytest.mark.parametrize("line,left", [
    ("error '401' for url 'https://cal.example.org/dav/alice'", "error '401' for url"),
    ("no sender +10000000001 or " + UUID, "no sender"),
    ("POST /v1/reactions/%2B10000000001", "/v1/reactions/"),
    ("POST /v1/reactions/%2b10000000001", "/v1/reactions/"),
    ("wiki.read failed: wiki page Notes/Alice/Important and Bob unavailable", "wiki.read failed: "),
    ("read failed: Family Notes/Alice's Page (old): Bob", "read failed: "),
    ("could not add Notes/Alice and Bob.md: permission denied", ": permission denied"),
    ("read failed: Old.md; Notes/Alice's Page", "read failed: <path…>;"),
    ("read failed: Old.md and Notes/Alice and Bob", "read failed: <path…>"),
    ("read failed: Notes/Alice, A.md, Notes/Bob.md or Notes/Bob x", "read failed: <path…>"),
    ("could not read Letter from Alice.PDF", "<path…>"),
    ("unsafe path: '/Inbox/Letter from Alice.pdf'", "unsafe path: '"),
    (f"unsafe wiki path: {"Notes/Alice's Page"!r}", "unsafe wiki path: \""),
    (f"unsafe wiki path: {'Notes/Alice\'s "Page" of Bob'!r} refused", "' refused"),
    ("unsafe wiki prefix: 'Notes/Alice and Bob/'", "unsafe wiki prefix"),
    ("git clone failed: git@git.example.org:alice/notes.git", "git clone failed"),
    ("connect to 192.0.2.7 port 443 failed", "port 443 failed"),
    ("CONFLICT (content): Merge conflict in Notes/Alice and Bob.md", "CONFLICT (content)"),
    ("[type=missing, input_value={'t': 'Alice, 5'}, input_type=dict]", "input_type=dict"),
])
def test_private_details_are_taken_out(line, left):
    got = logs.redact(line)
    assert left in got
    for private in ("example.org", "alice", "Alice", "Bob", "0000001", UUID, "192.0.2"):
        assert private not in got


def test_what_explains_a_failure_stays():
    for line in ("secrets/forgejo is wrong for refs/heads/main",
                 'File "/app/.venv/lib/python3.13/site-packages/brain/cli.py", line 3',
                 "expected text/html"):
        assert logs.redact(line) == line
    for line in ("wiki.read failed: login failed (check secrets/forgejo, access.yaml)",
                 "listening on http://signal is not said, 0.0.0.0:8000 is",
                 ):
        assert logs.redact(line).split()[0] == line.split()[0]
    assert logs.redact("Server error '502' for url 'http://gateway:8000/v1/wiki/pages/A%20b.md'"
                       ) == "Server error '502' for url 'gateway/v1/wiki'"
    assert "0.0.0.0:8000" in logs.redact("running on 0.0.0.0:8000")


def test_configured_hosts_and_people_are_hidden_wherever_they_show_up():
    config = AccessConfig.model_validate({
        "wiki": {"repo": "git@git.example.org:alice/notes.git"},
        "llm": {"url": "https://llm.example.org/v1", "models": ["m"]},
        "signal": {"number": "+10000000000", "senders": {UUID: "Alice"},
                   "group_id": "group." + "QUFB" * 14}})
    logs.hide(private_values(config))
    got = logs.redact("Could not resolve host: git.example.org; certificate is not for "
                      "'LLM.example.org'; http://signal:8080 refused; signal receive")
    assert "example.org" not in got and "Could not resolve host" in got
    assert "signal receive" in got  # the container's name is no secret


def test_a_traceback_is_redacted_too():
    try:
        raise ValueError("https://cal.example.org/alice")
    except ValueError:
        import sys
        record = logging.LogRecord("x", logging.ERROR, "x.py", 1, "failed", (), sys.exc_info())
    record.msg = "Notes/Alice and Bob"
    text = logs._Formatter("%(levelname)s %(name)s %(message)s").format(record)
    assert text.startswith("ERROR x <path…>\n") and "test_logs.py" in text
    assert "Traceback" in text and "example.org" not in text


def test_a_bad_config_does_not_print_its_values(tmp_path):
    path = tmp_path / "access.yaml"
    path.write_text("signal:\n  number: '+10000000000'\n  group_id: x\n  senders: {alice: A}\n")
    with pytest.raises(Exception, match="signal") as caught:
        load_config(path)
    assert "10000000000" not in logs.redact(str(caught.value))
