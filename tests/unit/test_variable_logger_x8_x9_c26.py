"""X8 / X9 / C26 in the contract copy and the logger's X3..X9 + C26 polling (build 3 Task 11).

The firmware at cf312d2 is the standard: X8 = X_T2_LIMIT_MAX and X9 = X_ALIGN_POINTS_CLOSED (binary.h:273-274,
read arms binary.c:1004 / :1009, type 'B'), C26 = C_GOTO_RESULT (binary.h:148, arm binary.c:722, type 'B',
goto.h goto_result_t 0..4). A firmware without an id answers its single-id query ERROR:PARSE_ERROR.

No serial port is opened: the wire tests drive the real SerialManager.query_variables parse path
over a byte-level fake wire built on the conftest ``mock_serial_port`` fixture. Every log is synthetic.
"""

import csv
import logging
from pathlib import Path
import struct
from unittest.mock import Mock, patch

import pytest

from tts160_serial import ResponseError, SerialManager, V357Protocol
import tts160_types as tt
import variable_logger as vl

PARSE_ERROR_MESSAGE = "Expected binary response for v357 query, got text: ERROR:PARSE_ERROR\n"
NEW = ["X8", "X9", "C26"]
SINGLES = ["X4", "X5", "X6", "X7", *NEW]
GAP = ("wait", 0.02)
CHUNK = ["T1", "T2", "X3"]
PER_POLL = [CHUNK, ["X4"], GAP, *[[v] for v in SINGLES[1:]]]


class FakeWire:
    """pyserial-like byte stream: each write loads the mount's reply; reads never block."""

    def __init__(self, port, replies):
        self.replies = dict(replies)
        self.written = []
        self.buffer = b""
        port.write.side_effect = self.write
        port.read.side_effect = self.read
        port.read_until.side_effect = self.read_until
        port.reset_input_buffer.side_effect = self.reset

    def write(self, data):
        self.written.append(data)
        self.buffer = self.replies.get(data, b"")
        return len(data)

    def reset(self):
        self.buffer = b""

    def read(self, size=1):
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def read_until(self, expected=b"\n", size=None):
        index = self.buffer.find(expected)
        end = len(self.buffer) if index < 0 else index + len(expected)
        data, self.buffer = self.buffer[:end], self.buffer[end:]
        return data


@pytest.fixture
def manager(mock_serial_port, mock_logger):
    mgr = SerialManager(logger=mock_logger)
    mgr._serial = mock_serial_port  # never connect(): no port is opened
    mgr._retry_timeout = 0.0
    return mgr


def parse_error():
    return ResponseError(PARSE_ERROR_MESSAGE)


class Mount:
    """Injected query: chunks answer from ``values``; single ids follow per-id scripts, else 7.

    Every call and every spacing wait is appended to ``events`` in order.
    """

    def __init__(self, values=None, scripts=None):
        self.values = values or {}
        self.scripts = {k: list(v) for k, v in (scripts or {}).items()}
        self.calls = []
        self.events = []

    def __call__(self, variables):
        self.calls.append(list(variables))
        self.events.append(list(variables))
        if len(variables) == 1 and self.scripts.get(variables[0]):
            outcome = self.scripts[variables[0]].pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome if isinstance(outcome, dict) else {variables[0]: outcome}
        return {v: self.values.get(v, 7) for v in variables}

    def wait(self, seconds):
        self.events.append(("wait", seconds))
        return False


@pytest.fixture
def make(tmp_path):
    active = []

    def factory(query, variables=("T1", "T2"), interval_s=1.0, **kwargs):
        clock = kwargs.pop("clock", Mock(return_value=0.0))
        if "wait" not in kwargs and isinstance(query, Mount):
            kwargs["wait"] = query.wait
        obj = vl.VariableLogger(query, variables, interval_s, str(tmp_path), logging.getLogger("t"),
                                clock=clock, **kwargs)
        with patch("variable_logger.threading.Thread") as thread:
            thread.return_value.is_alive.return_value = False
            assert obj.start()
        active.append(obj)
        return obj, clock

    yield factory
    for obj in active:
        obj.stop()


def read_dicts(obj):
    with open(obj.path, newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
    return [dict(zip(rows[0], row)) for row in rows[1:]]


def run_polls(obj, clock, count, start=0):
    for second in range(start, start + count):
        clock.return_value = float(second)
        obj.poll_once()


def types_source_line(fragment):
    lines = [line for line in Path(tt.__file__).read_text(encoding="utf-8").splitlines() if fragment in line]
    assert len(lines) == 1, (fragment, lines)
    return lines[0]


def types_source_comment_above(fragment):
    """The comment lines directly above the one line holding ``fragment``."""
    lines = Path(tt.__file__).read_text(encoding="utf-8").splitlines()
    index, = [i for i, line in enumerate(lines) if fragment in line]
    comment = []
    while lines[index - 1].strip().startswith("#"):
        index -= 1
        comment.insert(0, lines[index].strip().lstrip("#").strip())
    return " ".join(comment)


# ---------------------------------------------------------------- the contract copy (tts160_types.py)

def test_x8_x9_and_c26_are_named_and_typed_uint8():
    assert tt.ComputedVar.T2_LIMIT_MAX == 8
    assert tt.ComputedVar.ALIGN_POINTS_CLOSED == 9
    assert tt.ControlVar.GOTO_RESULT == 26
    assert [m.value for m in tt.ControlVar] == list(range(1, 27))
    assert (tt.VARIABLE_TYPES[("X", 8)], tt.VARIABLE_TYPES[("X", 9)], tt.VARIABLE_TYPES[("C", 26)]) == ("B", "B", "B")
    assert ("C", 27) not in tt.VARIABLE_TYPES and ("X", 10) not in tt.VARIABLE_TYPES


def test_goto_result_holds_the_firmwares_five_codes():
    assert {m.name: m.value for m in tt.GotoResult} == {
        "NONE": 0, "DONE": 1, "ABORTED": 2, "LIMIT_ALTITUDE": 3, "LIMIT_CABLE": 4}


def test_x8_and_x9_carry_their_units_in_a_comment():
    x8 = types_source_comment_above("T2_LIMIT_MAX = 8")
    assert "Timer2 counts of 128 CPU cycles, the limit block's longest duration" in x8
    assert "uint8" in x8
    x9 = types_source_comment_above("ALIGN_POINTS_CLOSED = 9")
    assert "uint8" in x9 and "alignment points 2 and 3" in x9


def test_m16_comment_names_the_constant_57600():
    assert "the constant 57600" in types_source_line("CLOCK_FREQ = 16")
    assert tt.VARIABLE_TYPES[("M", 16)] == "I"


@pytest.mark.parametrize("member,cid", [("GOTO_SPEED_H = 1", 1), ("GOTO_SPEED_E = 2", 2)])
def test_c1_c2_comments_name_the_fastest_entry_index_and_keep_type_b(member, cid):
    assert "index of the fastest goto speed entry, the constant 0" in types_source_line(member)
    assert tt.VARIABLE_TYPES[("C", cid)] == "B"


def test_static_format_path_reads_x8_x9_c26_as_unsigned_bytes():
    """V357Protocol's table-driven path (VARIABLE_TYPES): one unsigned byte each, 255 is not -1."""
    fmt = V357Protocol.build_format_string(NEW)
    assert fmt == "BBB"
    assert V357Protocol.parse_response(NEW, fmt, bytes([255, 1, 4])) == {"X8": 255, "X9": 1, "C26": 4}


# ---------------------------------------------------------------- the wire decode

@pytest.mark.parametrize("counts", [0, 1, 128, 255])
def test_wire_decodes_x8_as_uint8(manager, mock_serial_port, counts):
    FakeWire(mock_serial_port, {b":*!G X8#": b"BINARY:1B\n" + bytes([counts])})
    assert manager.query_variables(["X8"]) == {"X8": counts}


@pytest.mark.parametrize("closed", [0, 1])
def test_wire_decodes_x9_as_uint8(manager, mock_serial_port, closed):
    FakeWire(mock_serial_port, {b":*!G X9#": b"BINARY:1B\n" + bytes([closed])})
    assert manager.query_variables(["X9"]) == {"X9": closed}


@pytest.mark.parametrize("code,name", [(0, "NONE"), (1, "DONE"), (2, "ABORTED"), (3, "LIMIT_ALTITUDE"),
                                       (4, "LIMIT_CABLE")])
def test_wire_decodes_each_goto_result_code(manager, mock_serial_port, code, name):
    FakeWire(mock_serial_port, {b":*!G C26#": b"BINARY:1B\n" + bytes([code])})
    value = manager.query_variables(["C26"])["C26"]
    assert value == code
    assert tt.GotoResult(value).name == name


# ---------------------------------------------------------------- header, list, order

def test_header_appends_x8_x9_c26_after_x7():
    assert vl.header_row(["T1"]) == ["utc", "elapsed_s", "T1", "X3", "X4", "X5", "X6", "X7", "X8", "X9", "C26",
                                     "queries", "failed", "error"]


@pytest.mark.parametrize("fixed", NEW)
def test_configured_list_naming_x8_x9_or_c26_is_refused(fixed):
    with pytest.raises(vl.VariableListError, match=fixed):
        vl.validate_variables(["T1", fixed])


def test_the_logger_polls_x3_to_x9_and_c26_one_id_per_query_after_the_x4_gap(make):
    mount = Mount()
    obj, _ = make(mount)
    obj.poll_once()
    assert mount.events == PER_POLL
    row = read_dicts(obj)[0]
    assert [row[v] for v in ("X3", *SINGLES)] == ["7"] * 8
    assert (row["queries"], row["failed"], row["error"]) == ("8", "0", "")


def test_logger_over_the_wire_writes_x8_x9_c26(manager, mock_serial_port, tmp_path):
    wire = FakeWire(mock_serial_port, {
        b":*!G T1,X3#": b"BINARY:1f1H\n" + struct.pack("<fH", 1.5, 2000),
        b":*!G X4#": b"BINARY:1H\n" + struct.pack("<H", 1400),
        b":*!G X5#": b"BINARY:1H\n" + struct.pack("<H", 90),
        b":*!G X6#": b"BINARY:1i\n" + struct.pack("<i", -123456),
        b":*!G X7#": b"BINARY:1B\n\x01",
        b":*!G X8#": b"BINARY:1B\n\xff",
        b":*!G X9#": b"BINARY:1B\n\x01",
        b":*!G C26#": b"BINARY:1B\n\x04",
    })
    obj = vl.VariableLogger(manager.query_variables, ["T1"], 1.0, str(tmp_path), logging.getLogger("t"),
                            clock=Mock(return_value=0.0), wait=Mock(return_value=False))
    with patch("variable_logger.threading.Thread") as thread:
        thread.return_value.is_alive.return_value = False
        assert obj.start()
    try:
        obj.poll_once()
    finally:
        obj.stop()
    assert wire.written == [b":*!G T1,X3#", *[f":*!G {v}#".encode() for v in SINGLES]]
    row = read_dicts(obj)[0]
    assert [row[v] for v in ("X3", *SINGLES)] == ["2000", "1400", "90", "-123456", "1", "255", "1", "4"]
    assert (row["queries"], row["failed"], row["error"]) == ("8", "0", "")


# ---------------------------------------------------------------- an older firmware: ids 8 / 9 / C26 not found

def test_an_older_firmware_over_the_wire_drops_the_new_ids_and_keeps_x3_to_x7(manager, mock_serial_port, tmp_path):
    """Build 2's firmware (X4..X7 present, no X8 / X9 / C26) answers the three ERROR:PARSE_ERROR."""
    replies = {
        b":*!G T1,X3#": b"BINARY:1f1H\n" + struct.pack("<fH", 1.5, 2000),
        b":*!G X4#": b"BINARY:1H\n" + struct.pack("<H", 1400),
        b":*!G X5#": b"BINARY:1H\n" + struct.pack("<H", 90),
        b":*!G X6#": b"BINARY:1i\n" + struct.pack("<i", -5),
        b":*!G X7#": b"BINARY:1B\n\x01",
    }
    replies.update({f":*!G {v}#".encode(): b"ERROR:PARSE_ERROR\n" for v in NEW})
    wire = FakeWire(mock_serial_port, replies)
    clock = Mock(return_value=0.0)
    obj = vl.VariableLogger(manager.query_variables, ["T1"], 1.0, str(tmp_path), logging.getLogger("t"),
                            clock=clock, wait=Mock(return_value=False))
    with patch("variable_logger.threading.Thread") as thread:
        thread.return_value.is_alive.return_value = False
        assert obj.start()
    try:
        run_polls(obj, clock, 4)
    finally:
        obj.stop()
    full = [b":*!G T1,X3#", *[f":*!G {v}#".encode() for v in SINGLES]]
    assert wire.written == full * 2 + full[:5] * 2
    rows = read_dicts(obj)
    assert [[r[v] for v in ("X3", *SINGLES)] for r in rows] == \
        [["2000", "1400", "90", "-5", "1", "absent", "absent", "absent"]] * 4
    assert [(r["queries"], r["failed"], r["error"]) for r in rows] == [("8", "0", "")] * 2 + [("5", "0", "")] * 2
    assert [float(r["elapsed_s"]) for r in rows] == [0.0, 1.0, 2.0, 3.0]  # no back-off
    assert obj._absent == set(NEW)


@pytest.mark.parametrize("variable", NEW)
def test_a_not_found_new_id_does_not_stop_the_ids_after_it(make, variable):
    mount = Mount(scripts={variable: [parse_error()]})
    obj, _ = make(mount)
    obj.poll_once()
    assert mount.events == PER_POLL
    row = read_dicts(obj)[0]
    assert [row[v] for v in SINGLES] == ["absent" if v == variable else "7" for v in SINGLES]
    assert (row["queries"], row["failed"], row["error"]) == ("8", "0", "")
    assert obj._strikes[variable] == 1 and obj._absent == set()


@pytest.mark.parametrize("variable", NEW)
def test_two_consecutive_not_founds_drop_a_new_id_for_the_session(make, variable, caplog):
    mount = Mount(scripts={variable: [parse_error(), parse_error()]})
    obj, clock = make(mount)
    with caplog.at_level(logging.INFO, logger="t"):
        run_polls(obj, clock, 4)
    assert mount.calls.count([variable]) == 2
    assert obj._absent == {variable}
    rows = read_dicts(obj)
    assert [r[variable] for r in rows] == ["absent"] * 4
    assert [r["queries"] for r in rows] == ["8", "8", "7", "7"]
    assert obj._consecutive_failures == 0 and not obj._after_backoff
    lines = [r.getMessage() for r in caplog.records if variable in r.getMessage()]
    assert len(lines) == 2 and "may be absent" in lines[0] and "may be absent" not in lines[1]


@pytest.mark.parametrize("variable", NEW)
def test_a_value_between_not_founds_keeps_a_new_id(make, variable):
    mount = Mount(scripts={variable: [parse_error(), 0, parse_error(), 3]})
    obj, clock = make(mount)
    run_polls(obj, clock, 4)
    assert variable not in obj._absent and obj._strikes[variable] == 0
    assert [r[variable] for r in read_dicts(obj)] == ["absent", "0", "absent", "3"]


def test_an_older_firmware_without_any_of_x4_to_c26_keeps_x3(make):
    mount = Mount(values={"X3": 3000}, scripts={v: [parse_error(), parse_error()] for v in SINGLES})
    obj, clock = make(mount)
    run_polls(obj, clock, 4)
    assert mount.events[-2:] == [CHUNK, CHUNK]  # no X4: no gap
    assert [r["X3"] for r in read_dicts(obj)] == ["3000"] * 4
    assert obj._absent == set(SINGLES)


def test_restart_gives_the_new_ids_fresh_strikes(make):
    mount = Mount(scripts={v: [parse_error(), parse_error()] for v in NEW})
    obj, clock = make(mount)
    run_polls(obj, clock, 2)
    assert obj._absent == set(NEW)
    obj.stop()
    with patch("variable_logger.threading.Thread") as thread:
        thread.return_value.is_alive.return_value = False
        with patch.object(obj, "_utcnow", return_value=obj._utcnow().replace(year=2030)):
            assert obj.start()
    assert obj._absent == set() and obj._strikes == dict.fromkeys(SINGLES, 0)


# ---------------------------------------------------------------- failures: the ordinary rules of 266f5bf

@pytest.mark.parametrize("variable", NEW)
@pytest.mark.parametrize("failure", [TimeoutError("lost"), ResponseError("garbled")], ids=["timeout", "garbled"])
def test_a_failed_new_id_is_an_ordinary_failed_read(make, variable, failure):
    """Only X4's queue-wait timeout ends a poll; a failed new id leaves its cell blank and the poll goes on."""
    mount = Mount(scripts={variable: [failure]})
    obj, _ = make(mount)
    obj.poll_once()
    assert mount.events == PER_POLL
    row = read_dicts(obj)[0]
    assert [row[v] for v in SINGLES] == ["" if v == variable else "7" for v in SINGLES]
    assert row["error"] == f"{variable} {type(failure).__name__}: {failure}"
    assert (row["queries"], row["failed"]) == ("8", "1")
    assert obj._consecutive_failures == 1 and not obj._after_backoff and obj._next_due == 1.0
    assert obj._strikes[variable] == 0 and obj._absent == set()


@pytest.mark.parametrize("variable", NEW)
def test_two_failed_rows_from_a_new_id_back_off_then_the_gap_still_follows_x4(make, variable):
    mount = Mount(scripts={variable: [ResponseError("a"), ResponseError("b")]})
    obj, clock = make(mount)
    run_polls(obj, clock, 2)
    assert obj._consecutive_failures == 2
    assert obj._after_backoff and obj._next_due == 1.0 + vl.BACKOFF_S
    for when in (2.0, vl.BACKOFF_S):
        clock.return_value = when
        obj.poll_once()
    assert len(mount.calls) == 16  # nothing asked inside the back-off
    clock.return_value = 1.0 + vl.BACKOFF_S
    obj.poll_once()
    assert mount.events == PER_POLL * 3
    assert obj._consecutive_failures == 0 and not obj._after_backoff
    assert obj._next_due == 2.0 + vl.BACKOFF_S
    assert [r["error"] for r in read_dicts(obj)] == [f"{variable} ResponseError: a", f"{variable} ResponseError: b", ""]


def test_x4_queue_wait_timeout_asks_no_new_id_and_keeps_a_dropped_one_absent(make):
    mount = Mount(scripts={"C26": [parse_error(), parse_error()], "X4": [4, 4, TimeoutError("queued"), 4]})
    obj, clock = make(mount)
    run_polls(obj, clock, 3)
    row = read_dicts(obj)[-1]
    assert mount.events[-2:] == [CHUNK, ["X4"]]  # no gap, nothing more
    assert [row[v] for v in SINGLES] == ["", "", "", "", "", "", "absent"]
    assert (row["queries"], row["failed"], row["error"]) == ("2", "1", "X4 TimeoutError: queued")
    assert obj._after_backoff and obj._next_due == 2.0 + vl.BACKOFF_S
    clock.return_value = 2.0 + vl.BACKOFF_S
    obj.poll_once()
    assert mount.events[-8:] == [CHUNK, ["X4"], GAP, ["X5"], ["X6"], ["X7"], ["X8"], ["X9"]]
    assert read_dicts(obj)[-1]["C26"] == "absent"


def test_dropped_new_ids_leave_the_gap_after_x4_unchanged(make):
    mount = Mount(scripts={v: [parse_error(), parse_error()] for v in NEW})
    obj, clock = make(mount)
    run_polls(obj, clock, 3)
    assert mount.events[-6:] == [CHUNK, ["X4"], GAP, ["X5"], ["X6"], ["X7"]]
    assert [float(r["elapsed_s"]) for r in read_dicts(obj)] == [0.0, 1.0, 2.0]


def test_stop_during_a_new_id_query_writes_no_row_and_asks_nothing_more(make):
    obj = None
    calls = []

    def query(variables):
        calls.append(list(variables))
        if variables == ["X9"]:
            obj.stop()
        return dict.fromkeys(variables, 1)

    obj, _ = make(query, wait=Mock(return_value=False))
    obj.poll_once()
    assert calls == [CHUNK, ["X4"], ["X5"], ["X6"], ["X7"], ["X8"], ["X9"]]
    assert len(read_dicts(obj)) == 0
