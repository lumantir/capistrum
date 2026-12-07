import json

from capistrum.journal import GENESIS, Journal, verify


def test_chain_verifies(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(5):
        j.append("call", tool=f"t{i}", args={"n": i})
    ok, n, _ = verify(tmp_path / "j.jsonl")
    assert ok and n == 5


def test_reopen_continues_the_chain(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.append("a")
    head = j.head
    j2 = Journal(tmp_path / "j.jsonl")
    e = j2.append("b")
    assert e["prev"] == head and e["seq"] == 2
    assert verify(tmp_path / "j.jsonl")[0]


def _lines(path):
    return path.read_text(encoding="utf-8").splitlines()


def test_edit_is_detected(tmp_path):
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    for i in range(3):
        j.append("call", tool="send_email", args={"to": f"a{i}@acme.example"})
    lines = _lines(p)
    obj = json.loads(lines[1])
    obj["args"]["to"] = "someone@else.example"
    lines[1] = json.dumps(obj)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok, n, msg = verify(p)
    assert not ok and n == 1 and "changed" in msg


def test_deletion_is_detected(tmp_path):
    p = tmp_path / "j.jsonl"
    j = Journal(p)
    for i in range(3):
        j.append("x", i=i)
    lines = _lines(p)
    p.write_text(lines[0] + "\n" + lines[2] + "\n", encoding="utf-8")
    ok, _, msg = verify(p)
    assert not ok and "does not follow" in msg


def test_first_entry_points_to_genesis(tmp_path):
    e = Journal(tmp_path / "j.jsonl").append("x")
    assert e["prev"] == GENESIS


def test_two_writers_keep_one_chain(tmp_path):
    p = tmp_path / "j.jsonl"
    a, b = Journal(p), Journal(p)
    for i in range(10):
        (a if i % 2 else b).append("x", i=i)
    ok, n, msg = verify(p)
    assert ok and n == 10, msg
