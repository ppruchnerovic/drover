import json

from drover.jsonl import JsonlTail, read_first


def write_lines(path, objs, mode="w"):
    with path.open(mode) as f:
        for o in objs:
            f.write(json.dumps(o) + "\n")


def test_reads_appends_only(tmp_path):
    p = tmp_path / "a.jsonl"
    write_lines(p, [{"n": 1}, {"n": 2}])
    t = JsonlTail(p)
    assert t.read_new() == [{"n": 1}, {"n": 2}]
    assert t.restarted and not t.partial_start
    assert t.read_new() == []
    assert not t.restarted
    write_lines(p, [{"n": 3}], "a")
    assert t.read_new() == [{"n": 3}]


def test_first_read_parses_only_the_tail(tmp_path):
    p = tmp_path / "big.jsonl"
    write_lines(p, [{"n": i, "pad": "x" * 50} for i in range(1000)])
    t = JsonlTail(p, first_read_bytes=500)
    got = t.read_new()
    assert t.partial_start
    assert 0 < len(got) < 10
    assert got[-1]["n"] == 999
    assert [o["n"] for o in got] == list(range(1000 - len(got), 1000))  # no cut line
    assert read_first(p) == {"n": 0, "pad": "x" * 50}


def test_tail_starting_on_a_line_boundary(tmp_path):
    p = tmp_path / "b.jsonl"
    line = json.dumps({"n": 0}) + "\n"
    p.write_text(line * 3)
    t = JsonlTail(p, first_read_bytes=len(line))
    assert t.read_new() == [{"n": 0}]


def test_partial_line_waits(tmp_path):
    p = tmp_path / "c.jsonl"
    p.write_text('{"n": 1}\n{"n"')
    t = JsonlTail(p)
    assert t.read_new() == [{"n": 1}]
    with p.open("a") as f:
        f.write(": 2}\n")
    assert t.read_new() == [{"n": 2}]


def test_truncation_and_replacement_restart(tmp_path):
    p = tmp_path / "d.jsonl"
    write_lines(p, [{"n": 1}, {"n": 2}])
    t = JsonlTail(p)
    t.read_new()
    write_lines(p, [{"n": 9}])  # shorter: truncated and rewritten
    assert t.read_new() == [{"n": 9}]
    assert t.restarted
    q = tmp_path / "e.jsonl"
    write_lines(q, [{"n": 7}, {"n": 8}, {"n": 10}])
    q.replace(p)  # replaced by a longer file
    assert t.read_new() == [{"n": 7}, {"n": 8}, {"n": 10}]
    assert t.restarted


def test_bad_lines_and_missing_file(tmp_path):
    p = tmp_path / "f.jsonl"
    t = JsonlTail(p)
    assert t.read_new() == []
    assert t.mtime_ns is None
    p.write_bytes(b'garbage\n"str"\n\xff\xfe\n{"ok": true}\n')
    assert t.read_new() == [{"ok": True}]
    assert read_first(tmp_path / "missing.jsonl") is None
