"""The live feed of Sysmon process creations and terminations, against a fake guest."""

import dataclasses
import logging
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from fixtures.event_log_guest import EVENT_NAMESPACE, FakeClock, FakeGuest, event_xml

from auxiliary import event_logs

SYSMON = "Microsoft-Windows-Sysmon/Operational"
DEFENDER = "Microsoft-Windows-Windows Defender/Operational"
CODEC = "cp1250"


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def guest(clock):
    fake = FakeGuest(clock)
    fake.add_log(SYSMON)
    fake.add_log(DEFENDER)
    return fake


@pytest.fixture
def feed_file(tmp_path):
    return tmp_path / "analysis/live/sysmon.xml"


def make_feed(guest, clock, target, baseline=0, **options):
    return event_logs.LiveProcessFeed(
        guest, clock, codec=CODEC, channel_name=SYSMON, baseline=baseline, target=target, **options
    )


def wait_until(condition, seconds=3.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the condition never came true"
        time.sleep(0.01)


@pytest.fixture
def feed(guest, clock, feed_file):
    return make_feed(guest, clock, feed_file)


def record_ids(path: Path) -> list[int]:
    # The file is never closed, as the backend's reader expects.
    document = path.read_bytes() + b"</Events>"
    root = ET.fromstring(document)  # noqa: S314 - an XML file this test wrote
    return [int(node.text) for node in root.iter(f"{{{EVENT_NAMESPACE}}}EventRecordID")]


def live_queries(guest: FakeGuest) -> list[str]:
    return [command for command in guest.commands if "/e:Events" in command]


class TestPoll:
    def test_one_poll_appends_the_records_above_the_baseline_under_one_header(
        self, guest, clock, feed_file
    ):
        feed = make_feed(guest, clock, feed_file, baseline=2)
        guest.add_event(SYSMON, event_id=1)
        guest.add_event(SYSMON, event_id=1)
        wanted = [guest.add_event(SYSMON, event_id=1), guest.add_event(SYSMON, event_id=5)]
        feed.poll_once()
        assert feed_file.read_bytes().startswith(b"<Events>\n")
        assert feed_file.read_bytes().count(b"<Events>") == 1
        assert b"</Events>" not in feed_file.read_bytes()
        assert record_ids(feed_file) == wanted

    def test_the_query_asks_for_process_creations_and_terminations_after_the_mark(
        self, guest, feed
    ):
        feed.poll_once()
        assert live_queries(guest) == [
            f'{event_logs.WEVTUTIL} query-events "{SYSMON}" /e:Events /format:xml '
            '/query:"*[System[(EventID=1 or EventID=5) and EventRecordID > 0]]"'
        ]

    def test_the_next_poll_queries_from_the_new_mark_and_appends_nothing_when_nothing_is_new(
        self, guest, feed, feed_file
    ):
        guest.add_event(SYSMON, event_id=1)
        feed.poll_once()
        size = feed_file.stat().st_size
        feed.poll_once()
        assert "EventRecordID > 1]" in live_queries(guest)[-1]
        assert feed_file.stat().st_size == size

    def test_a_record_is_never_written_twice(self, guest, feed, feed_file):
        guest.add_event(SYSMON, event_id=1)
        feed.poll_once()
        second = guest.add_event(SYSMON, event_id=5)
        feed.poll_once()
        feed.poll_once()
        assert record_ids(feed_file) == [1, second]

    def test_a_guest_that_ignores_the_mark_cannot_make_it_repeat_records(
        self, guest, feed, feed_file
    ):
        guest.add_event(SYSMON, event_id=1)
        feed.poll_once()
        everything = guest._answer(
            event_logs.wevtutil_export_command(SYSMON, "*[System[EventRecordID > 0]]")
        )
        guest._answer = lambda _command: everything
        feed.poll_once()
        assert record_ids(feed_file) == [1]

    def test_records_are_written_verbatim_in_ascending_record_id(self, guest, feed, feed_file):
        wanted = [event_xml(2, 1, Image="C:\\a.exe"), event_xml(5, 5, Image="C:\\a.exe")]
        guest.add_event(SYSMON)
        original = guest._answer
        scrambled = ("<Events>\n" + wanted[1] + "\n" + wanted[0] + "\n</Events>\n").encode(CODEC)
        guest._answer = lambda command: scrambled if "/e:Events" in command else original(command)
        feed.poll_once()
        body = feed_file.read_text(encoding="utf-8")
        assert body == "<Events>\n" + wanted[0] + "\n" + wanted[1] + "\n"

    def test_the_answer_is_decoded_with_the_guests_ansi_code_page(self, guest, feed, feed_file):
        guest.add_event(SYSMON, event_id=1, Image="C:\\Użytkownicy\\żółć.exe")
        feed.poll_once()
        assert "C:\\Użytkownicy\\żółć.exe" in feed_file.read_text(encoding="utf-8")

    def test_each_poll_is_bounded_by_a_short_timeout(self, guest, feed):
        feed.poll_once()
        assert guest.timeouts[-1] == event_logs.LIVE_POLL_TIMEOUT_S
        assert event_logs.LIVE_POLL_TIMEOUT_S <= 10


class TestPollFailures:
    def test_an_agent_failure_is_logged_writes_nothing_and_the_next_poll_works(
        self, guest, feed, feed_file, caplog
    ):
        guest.add_event(SYSMON, event_id=1)
        guest.broken_commands["/e:Events"] = TimeoutError("busy")
        with caplog.at_level(logging.WARNING):
            feed.poll_once()
        assert "busy" in caplog.text
        assert not feed_file.exists() or b"<Event " not in feed_file.read_bytes()
        del guest.broken_commands["/e:Events"]
        feed.poll_once()
        assert record_ids(feed_file) == [1]

    @pytest.mark.parametrize(
        "answer", [b"garbage", b"<Events><Event>", b"<Events><a></b></Events>"]
    )
    def test_an_answer_that_is_not_an_events_document_writes_nothing_and_does_not_raise(
        self, guest, feed, feed_file, answer, caplog
    ):
        guest._answer = lambda _command: answer
        with caplog.at_level(logging.WARNING):
            feed.poll_once()
        assert not feed_file.exists() or b"<Event" not in feed_file.read_bytes().replace(
            b"<Events>", b""
        )
        assert caplog.records

    def test_an_unencoded_ascii_answer_is_used_as_it_is(self, guest, feed, feed_file):
        # The agent shares its request between threads, so a concurrent request can drop `encoding`.
        plain = f"<Events>\r\n{event_xml(7)}\r\n</Events>"
        guest.broken_commands["/e:Events"] = event_logs.NotEncodedError("not base64", plain)
        feed.poll_once()
        assert record_ids(feed_file) == [7]

    def test_an_unencoded_answer_with_other_characters_is_dropped_and_retried(
        self, guest, feed, feed_file, caplog
    ):
        plain = f"<Events>\r\n{event_xml(7, Image='C:/żółć.exe')}\r\n</Events>"
        guest.broken_commands["/e:Events"] = event_logs.NotEncodedError("not base64", plain)
        with caplog.at_level(logging.WARNING):
            feed.poll_once()
        assert caplog.records
        assert not feed_file.exists() or b"<Event " not in feed_file.read_bytes()
        del guest.broken_commands["/e:Events"]
        guest.add_event(SYSMON, event_id=1)
        feed.poll_once()
        assert record_ids(feed_file) == [1]

    @staticmethod
    def unencoded_answers(guest, count):
        """The first `count` queries get a plain, non-ASCII answer, the rest the guest's own."""
        spoilt = f"<Events>\r\n{event_xml(7, Image='C:/żółć.exe')}\r\n</Events>"
        original, asked = guest.execute, []

        def execute(command, timeout):
            asked.append(command)
            if len(asked) <= count:
                raise event_logs.NotEncodedError("not base64", spoilt)
            return original(command, timeout)

        guest.execute = execute
        return asked

    def test_a_plain_answer_that_cannot_be_trusted_is_asked_for_again_at_once(
        self, guest, feed, feed_file, caplog
    ):
        guest.add_event(SYSMON, event_id=1)
        asked = self.unencoded_answers(guest, count=2)
        with caplog.at_level(logging.WARNING):
            feed.poll_once()
        assert len(asked) == 3
        assert record_ids(feed_file) == [1]
        assert not caplog.records

    def test_it_asks_no_more_than_a_few_times_per_poll(self, guest, feed, caplog):
        asked = self.unencoded_answers(guest, count=99)
        with caplog.at_level(logging.WARNING):
            feed.poll_once()
        assert len(asked) == event_logs.LIVE_POLL_ATTEMPTS
        assert caplog.records

    def test_a_target_that_cannot_be_written_is_logged_not_raised(self, guest, clock, tmp_path):
        blocker = tmp_path / "live"
        blocker.write_text("a file where the folder should go")
        feed = make_feed(guest, clock, blocker / "sysmon.xml")
        guest.add_event(SYSMON, event_id=1)
        feed.poll_once()


class TestStartup:
    @pytest.fixture
    def collector(self, guest, clock):
        sysmon = dataclasses.replace(event_logs.SYSMON, config=None)
        return event_logs.EventLogCollector(guest, clock, (sysmon, event_logs.DEFENDER))

    def test_the_feed_starts_from_the_sysmon_baseline_the_collector_read(
        self, guest, collector, feed_file
    ):
        guest.add_event(SYSMON, event_id=1)
        collector.start()
        later = guest.add_event(SYSMON, event_id=1)
        feed = collector.live_process_feed(feed_file, lambda: True)
        feed.poll_once()
        assert record_ids(feed_file) == [later]

    def test_without_a_sysmon_baseline_there_is_no_feed(self, guest, clock, feed_file):
        del guest.logs[SYSMON]
        collector = event_logs.EventLogCollector(guest, clock, (event_logs.SYSMON,))
        collector.start()
        assert collector.live_process_feed(feed_file, lambda: True) is None

    def test_before_start_there_is_no_feed(self, collector, feed_file):
        assert collector.live_process_feed(feed_file, lambda: True) is None


class TestThread:
    def test_the_thread_polls_until_stopped_and_stop_waits_for_it(self, guest, feed, feed_file):
        guest.add_event(SYSMON, event_id=1)
        feed.start()
        feed.stop()
        assert not feed.is_running()
        assert record_ids(feed_file) == [1]
        polls = len(guest.commands)
        guest.add_event(SYSMON, event_id=1)
        assert len(guest.commands) == polls

    def test_the_thread_leaves_the_guest_alone_until_the_analysis_has_started(
        self, guest, clock, feed_file
    ):
        checks = []

        def not_yet():
            checks.append(1)
            return False

        waiting = make_feed(guest, clock, feed_file, analysis_started=not_yet)
        waiting.start()
        wait_until(lambda: len(checks) >= 3)
        waiting.stop()
        assert live_queries(guest) == []
        assert not feed_file.exists()

    def test_the_thread_polls_once_the_analysis_has_started(self, guest, clock, feed_file):
        started = {"yes": False}
        guest.add_event(SYSMON, event_id=1)
        waiting = make_feed(guest, clock, feed_file, analysis_started=lambda: started["yes"])
        waiting.start()
        started["yes"] = True
        wait_until(feed_file.exists)
        waiting.stop()
        assert record_ids(feed_file) == [1]

    def test_the_thread_pauses_between_polls_with_the_injected_clock(self, guest, clock, feed):
        sleeps: list[float] = []
        original = clock.sleep

        def recording_sleep(seconds):
            sleeps.append(seconds)
            original(seconds)

        clock.sleep = recording_sleep
        feed.start()
        feed.stop()
        assert event_logs.LIVE_POLL_S in sleeps
        assert event_logs.LIVE_POLL_S == 3

    def test_stop_gives_up_on_a_thread_that_does_not_finish_and_says_so(
        self, guest, clock, feed, monkeypatch, caplog
    ):
        release = event_logs.threading.Event()
        monkeypatch.setattr(event_logs, "LIVE_STOP_JOIN_S", 0.05)
        monkeypatch.setattr(feed, "poll_once", lambda: release.wait(5))
        feed.start()
        with caplog.at_level(logging.WARNING):
            feed.stop()
        release.set()
        assert "did not stop" in caplog.text


class TestAuxiliary:
    @pytest.fixture
    def auxiliary(self, guest, clock, monkeypatch, tmp_path):
        monkeypatch.setattr(event_logs, "CUCKOO_ROOT", str(tmp_path / "cape"))
        monkeypatch.setattr(event_logs, "GuestAgent", lambda _ip: guest)
        monkeypatch.setattr(event_logs, "SystemClock", lambda: clock)
        sysmon = dataclasses.replace(event_logs.SYSMON, config=None)
        monkeypatch.setattr(event_logs, "CHANNELS", (sysmon, event_logs.DEFENDER))
        module = event_logs.EventLogs()
        module.machine = SimpleNamespace(ip="192.168.150.10")
        module.task = SimpleNamespace(id=42)
        monitor_log = tmp_path / "cape/storage/analyses/42/logs/1.bson"
        monitor_log.parent.mkdir(parents=True)
        monitor_log.write_bytes(b"")
        module.monitor_log = monitor_log
        return module

    @staticmethod
    def feed_path(tmp_path):
        return tmp_path / "cape/storage/analyses/42/live/sysmon.xml"

    def test_start_returns_with_the_feed_running_in_the_analysis_folder(
        self, auxiliary, guest, tmp_path
    ):
        auxiliary.start()
        guest.add_event(SYSMON, event_id=1)
        auxiliary.stop()
        assert self.feed_path(tmp_path).exists()

    def test_the_feed_waits_for_the_monitor_to_log_before_it_touches_the_agent(
        self, auxiliary, guest, tmp_path
    ):
        auxiliary.monitor_log.unlink()
        guest.add_event(SYSMON, event_id=1)
        auxiliary.start()
        try:
            commands_after_start = len(guest.commands)
            time.sleep(0.2)
            assert len(guest.commands) == commands_after_start
            assert not self.feed_path(tmp_path).exists()
            auxiliary.monitor_log.write_bytes(b"")
            wait_until(self.feed_path(tmp_path).exists)
        finally:
            auxiliary.stop()

    def test_the_feed_thread_is_a_daemon_so_it_cannot_hold_cape_open(self, auxiliary):
        auxiliary.start()
        try:
            assert auxiliary.feed._thread.daemon
        finally:
            auxiliary.stop()

    def test_stop_stops_and_joins_the_feed_before_the_final_export(
        self, auxiliary, monkeypatch, tmp_path
    ):
        calls: list[str] = []
        original_stop = event_logs.LiveProcessFeed.stop
        original_export = event_logs.EventLogCollector.export_to

        def recording_stop(feed):
            original_stop(feed)
            calls.append(f"feed stopped, running={feed.is_running()}")

        def recording_export(collector, folder):
            calls.append("final export")
            original_export(collector, folder)

        monkeypatch.setattr(event_logs.LiveProcessFeed, "stop", recording_stop)
        monkeypatch.setattr(event_logs.EventLogCollector, "export_to", recording_export)
        auxiliary.start()
        auxiliary.stop()
        assert calls == ["feed stopped, running=False", "final export"]

    def test_no_live_poll_reaches_the_guest_during_or_after_the_final_export(
        self, auxiliary, guest
    ):
        auxiliary.start()
        auxiliary.stop()
        final_export = [
            i for i, c in enumerate(guest.commands) if "Get-WinEvent" in c or "/e:Events" in c
        ]
        assert final_export
        live = re.compile(r"EventID=1 or EventID=5")
        last_live = max(i for i, c in enumerate(guest.commands) if live.search(c))
        first_final = min(
            i for i, c in enumerate(guest.commands) if "/e:Events" in c and not live.search(c)
        )
        assert last_live < first_final

    def test_no_sysmon_baseline_starts_no_thread(self, auxiliary, guest):
        del guest.logs[SYSMON]
        auxiliary.start()
        assert auxiliary.feed is None
        auxiliary.stop()

    def test_the_final_export_and_its_bookkeeping_do_not_notice_the_feed(
        self, auxiliary, guest, tmp_path
    ):
        auxiliary.start()
        guest.broken_commands["EventID=1 or EventID=5"] = ConnectionError("agent")
        guest.add_event(SYSMON, event_id=1)
        auxiliary.stop()
        folder = tmp_path / "cape/storage/analyses/42"
        assert (folder / "sysmon/sysmon.xml").exists()
        assert not (folder / "aux/event_logs.json").exists()
