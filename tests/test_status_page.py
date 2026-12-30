"""The status page: what it says, and what the control endpoints accept.

The page is the only thing most people ever see of this worker, and it is
assembled by hand from strings, so the things pinned here are the ones a
careless edit breaks silently: the arithmetic behind the write head, the
copy that would otherwise lie about a paused worker, escaping, and the
same-origin check standing in front of endpoints that drive the queue.
"""

import http.client
import json
import time

import pytest

from scriptorium import config, outcomes, status
from scriptorium.history import History
from scriptorium.page import fmt_hms, render


class Ring:
    def __init__(self, lines=()):
        self._lines = list(lines)

    def lines(self):
        return self._lines


class Control:
    """The three signals the handler reaches for, and nothing else."""

    def __init__(self):
        self.paused = False
        self.polls = 0

    def request_poll(self):
        self.polls += 1
        return "polling now"

    def pause(self):
        self.paused = True
        return "pausing after the current scene"

    def resume(self):
        self.paused = False
        return "resumed"


WORKING = {"status": "working", "scene": "RCT-299", "scene_id": 62552,
           "stage": "transcribing ja", "source_lang": "ja",
           "lang_confidence": 0.99, "duration": 1000.0, "position": 500.0,
           "target": "ja", "targets": ["en", "ja"], "queue": 7}


def page(lines=(), paused=False, **state):
    store = status.Store()
    store.update(**state)
    return render(store, Ring(lines), paused=paused)


# -- fmt_hms ---------------------------------------------------------------

@pytest.mark.parametrize("seconds,expected", [
    (0, "0:00"), (59, "0:59"), (60, "1:00"), (3661, "1:01:01"),
])
def test_fmt_hms(seconds, expected):
    assert fmt_hms(seconds) == expected


# -- at work ---------------------------------------------------------------

def test_the_working_page_names_the_scene_and_what_it_is_doing():
    html = page(**WORKING)
    assert "RCT-299" in html
    assert "scene 62552" in html
    assert "transcribing ja" in html


def test_the_write_head_sits_at_the_elapsed_fraction():
    assert "width:50.0%" in page(**WORKING)


def test_a_position_past_the_end_does_not_run_off_the_line():
    # Whisper reports against decoded audio, which a container format can
    # overstate; the head has to stop at the end of the line either way.
    assert "width:100.0%" in page(**{**WORKING, "position": 4000.0})


def test_an_unknown_duration_does_not_divide_by_zero():
    html = page(**{**WORKING, "duration": 0.0, "position": 0.0})
    assert "width:0.0%" in html


def test_the_language_in_hand_is_marked_and_the_others_are_not():
    # The one fact on the page that changes while you are looking at it.
    html = page(**WORKING)
    assert '<span class="lang-now">ja</span>' in html
    assert '<span class="lang">en</span>' in html


def test_the_source_language_is_shown_with_its_confidence():
    assert "99% confident" in page(**WORKING)


def test_a_scene_title_cannot_smuggle_markup_onto_the_page():
    html = page(**{**WORKING, "scene": '<script>alert("x")</script> & co'})
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_the_queue_is_counted_in_words_that_agree():
    assert ">1</span> scene waiting" in page(status="idle", queue=1)
    assert ">2</span> scenes waiting" in page(status="idle", queue=2)


# -- at rest ---------------------------------------------------------------

def test_an_empty_queue_says_how_to_add_work():
    html = page(status="idle", queue=0, request_tags=["subs:en"])
    assert "Nothing waiting" in html
    assert "subs:en" in html


def test_several_request_tags_are_offered_as_alternatives():
    # "with subs:en, subs:ja" reads as needing both.
    html = page(status="idle", queue=0, request_tags=["subs:en", "subs:ja"])
    assert "one of subs:en, subs:ja" in html


def test_a_single_request_tag_is_not_offered_as_a_choice():
    assert "one of" not in page(status="idle", queue=0, request_tags=["subs:en"])


def test_a_paused_worker_does_not_claim_work_starts_on_the_next_poll():
    # It was saying exactly that, which is false: nothing runs until resume.
    html = page(status="paused", queue=1746, paused=True)
    assert "next poll" not in html
    assert "resume" in html.lower()


def test_the_wait_until_the_next_poll_is_shown_when_there_is_one():
    html = page(status="idle", queue=0, next_poll=time.time() + 42)
    assert "Next poll in 4" in html


def test_a_past_poll_time_does_not_count_backwards():
    html = page(status="idle", queue=0, next_poll=time.time() - 99)
    assert "Next poll in 0s" in html


def test_the_controls_offer_the_action_that_is_available():
    assert "Pause</button>" in page(status="idle", paused=False)
    assert "Resume</button>" in page(status="idle", paused=True)


def test_the_note_from_the_last_control_press_is_shown():
    assert "pausing after" in page(status="idle", poll_note="pausing after this")


def test_an_error_says_what_went_wrong():
    html = page(status="error", stage="check PATH_TO=/media <mount>")
    assert "check PATH_TO=/media &lt;mount&gt;" in html


# -- the queue -------------------------------------------------------------

def held(**kw):
    return {"id": "9", "title": "<b>stuck</b>", "why": "LLM unreachable",
            "tries": 2, "budget": 5, "due": time.time() + 600, **kw}


def test_a_scene_held_back_says_why_and_when_it_is_next_tried():
    for state in ({"status": "idle"}, WORKING):
        html = page(held=[held()], **state)
        assert "&lt;b&gt;stuck" in html and "<b>stuck" not in html
        assert "LLM unreachable, retry 2 of 5" in html
        assert "in 10 min" in html


@pytest.mark.parametrize("due", [None, 0])
def test_a_scene_that_is_due_waits_for_the_next_poll(due):
    assert '<span class="aside">next poll</span>' in page(held=[held(due=due)])


def test_the_scenes_next_in_line_are_named_and_the_rest_counted():
    html = page(status="idle", queue=12, upcoming=[
        {"id": "1", "title": "first & last", "targets": ["en", "ja"]}])
    assert "first &amp; last" in html and "en ja" in html
    assert "and 11 more" in html


def test_an_empty_queue_takes_no_room():
    assert '<section id="queue"></section>' in page(status="idle")


# -- the history -----------------------------------------------------------

def finished(*rows, library="stash"):
    h = History(None, library)
    for i, (title, result) in enumerate(rows):
        h.record({"id": str(i), "title": title}, result, ["subs:en"])
    return h


GOOD = outcomes.Scene(targets=(outcomes.Target("en", outcomes.WRITTEN, "3 cues"),))
BAD = outcomes.failed("disk <full>")


def with_history(h, **query):
    return render(status.Store(), Ring(), history=h, query=query)


def test_finished_scenes_are_listed_newest_first_with_their_result():
    html = with_history(finished(("first", GOOD), ("second", BAD)))
    assert html.index("second") < html.index("first")
    assert "en: written (3 cues)" in html
    assert "disk &lt;full&gt;" in html
    assert html.count("<li class=failed>") == 1


def test_only_a_failure_can_be_retried():
    assert with_history(finished(("a", GOOD), ("b", BAD))).count(">Retry<") == 1


def test_the_history_can_be_narrowed():
    h = finished(("Red boat", GOOD), ("Blue boat", BAD), ("Blue car", GOOD))
    html = with_history(h, q="BLUE boat")
    assert "Blue boat" in html and "Red boat" not in html and "Blue car" not in html
    html = with_history(h, show="failed")
    assert "Blue boat" in html and "Red boat" not in html
    assert "Nothing matches" in with_history(h, q="train")


def test_what_was_searched_for_cannot_smuggle_markup_onto_the_page():
    html = with_history(None, q='"><script>alert(1)</script>')
    assert "<script>alert" not in html


def test_a_long_history_is_cut_and_says_so():
    h = finished(*[(f"clip{i}", GOOD) for i in range(70)])
    html = with_history(h)
    assert "The latest 20 of 70." in html and "clip69" in html
    assert "clip3<" not in html and "clip3<" in with_history(h, q="clip3")


# -- the whole page --------------------------------------------------------

def test_the_template_leaves_no_unfilled_placeholders():
    # PAGE is built with str.format; a stray brace in the markup would show
    # up as a literal on the page or blow up the format call.
    html = page(**WORKING)
    assert "{" not in html and "}" not in html


def test_an_empty_log_says_so():
    assert "(nothing yet)" in page(status="idle")


def test_the_log_is_escaped():
    html = page(lines=["<b>not markup</b>"], status="idle")
    assert "<b>not markup</b>" not in html
    assert "&lt;b&gt;" in html


def test_the_page_declares_a_viewport():
    # Without it the phone renders it at desktop width and scales down.
    assert 'name="viewport"' in page(status="idle")


# -- the endpoints ---------------------------------------------------------

@pytest.fixture
def server():
    store = status.Store()
    store.update(**WORKING)
    control = Control()
    srv = status.serve(store, Ring(["a line"]), control, "127.0.0.1", 0)
    yield srv.server_address[1], control, store
    srv.shutdown()
    srv.server_close()


def call(port, method, path, headers=None, follow=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, headers=headers or {})
    r = conn.getresponse()
    body = r.read()
    out = (r.status, r.getheader("Location"), body)
    conn.close()
    return out


def test_the_page_is_served_at_the_root_and_at_status(server):
    port, _, _ = server
    for path in ("/", "/status"):
        code, _, body = call(port, "GET", path)
        assert code == 200
        assert b"Scriptorium" in body


def test_the_json_view_carries_the_paused_flag(server):
    port, control, _ = server
    control.paused = True
    code, _, body = call(port, "GET", "/json")
    assert code == 200
    snap = json.loads(body)
    assert snap["paused"] is True
    assert snap["scene"] == "RCT-299"


def test_an_unknown_path_is_a_404(server):
    port, _, _ = server
    assert call(port, "GET", "/nope")[0] == 404


def test_poll_reaches_the_worker(server):
    port, control, _ = server
    assert call(port, "POST", "/poll")[0] == 303
    assert control.polls == 1


def test_pause_and_resume_reach_the_worker(server):
    port, control, _ = server
    call(port, "POST", "/pause")
    assert control.paused is True
    call(port, "POST", "/resume")
    assert control.paused is False


def test_a_control_press_redirects_rather_than_answering_with_the_page(server):
    # The page carries a meta-refresh; answering the POST with it directly
    # would have the browser re-fire the POST every five seconds.
    port, _, _ = server
    code, location, _ = call(port, "POST", "/poll")
    assert (code, location) == (303, "./")


def test_a_cross_site_post_cannot_drive_the_worker(server):
    # The endpoints are unauthenticated by design, so this header is the only
    # thing between them and any page the operator happens to have open.
    port, control, _ = server
    code, _, _ = call(port, "POST", "/pause",
                      headers={"Sec-Fetch-Site": "cross-site"})
    assert code == 403
    assert control.paused is False


def test_a_same_origin_post_is_accepted(server):
    port, control, _ = server
    code, _, _ = call(port, "POST", "/pause",
                      headers={"Sec-Fetch-Site": "same-origin"})
    assert code == 303
    assert control.paused is True


def test_a_client_asking_for_json_gets_the_note_back(server):
    port, _, _ = server
    code, _, body = call(port, "POST", "/poll",
                         headers={"Accept": "application/json"})
    assert code == 200
    assert json.loads(body) == {"ok": True, "note": "polling now"}


def test_an_unknown_control_is_a_404(server):
    port, _, _ = server
    assert call(port, "POST", "/launch")[0] == 404


# On http://nas:8088 a browser sends no Sec-Fetch-Site, only Origin.

@pytest.mark.parametrize("headers, code", [
    ({"Origin": "http://evil.test"}, 403),
    ({"Origin": "null"}, 403),
    ({"Host": "nas:8088", "Origin": "http://nas:8088"}, 303),
    ({"Origin": "https://subs.test", "X-Forwarded-Host": "subs.test"}, 303),
    ({"Origin": "https://subs.test", "X-Forwarded-Host": "subs.test, in"}, 303),
])
def test_a_post_must_come_from_this_page(server, headers, code):
    port, control, _ = server
    assert call(port, "POST", "/pause", headers=headers)[0] == code
    assert control.paused is (code == 303)


def test_a_filename_that_is_not_utf8_does_not_take_the_page_down():
    import logging

    from scriptorium import logsetup
    name = b"caf\xe9.mkv".decode("utf-8", "surrogateescape")
    ring = logsetup.RingHandler()
    ring.setFormatter(logsetup.Formatter("%(message)s"))
    ring.emit(logging.LogRecord("x", 20, "", 0, name, None, None))
    ring.lines()[0].encode()
    store = status.Store()
    store.update(status="working", scene=name)
    srv = status.serve(store, ring, Control(), "127.0.0.1", 0)
    try:
        assert call(srv.server_address[1], "GET", "/")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


# -- live updates ----------------------------------------------------------

def test_every_live_part_has_its_place_on_the_page(server):
    port, _, _ = server
    parts = json.loads(call(port, "GET", "/live")[2])["parts"]
    html = call(port, "GET", "/")[2].decode()
    for name in parts:
        assert html.count(f'id="{name}"') == 1, name


def test_a_live_part_is_what_the_page_holds():
    from scriptorium import page as pages
    store = status.Store()
    store.update(**{**WORKING, "status": "idle", "queue": 3})
    html = render(store, Ring(["a line"]))
    for part in pages.parts(store, Ring(["a line"])).values():
        assert part in html


def test_the_page_reloads_itself_only_without_script():
    head = page().split("</head>")[0]
    assert '<noscript><meta http-equiv="refresh"' in head
    assert head.count("http-equiv") == 1


def test_no_address_on_the_page_breaks_behind_a_sub_path():
    import re
    html = page(status="idle")
    links = re.findall(r'(?:href|src|action|data-live)="([^"]*)"', html)
    assert "style.css" in " ".join(links) and "poll" in links
    assert not [u for u in links if u.startswith("/")]


def test_the_assets_are_served(server):
    port, _, _ = server
    for path, sample in (("/app.js", b"fetch"), ("/style.css?v=1", b".leaf")):
        code, _, body = call(port, "GET", path)
        assert code == 200 and sample in body
    assert call(port, "GET", "/../status.py")[0] == 404


# -- retry, password, settings ---------------------------------------------

@pytest.fixture
def served():
    running = []

    def start(env=None, history=None):
        from scriptorium.worker import Control as Real
        control = Real()
        srv = status.serve(status.Store(), Ring(), control, "127.0.0.1", 0,
                           history, config.from_env(env or {}))
        running.append(srv)
        return srv.server_address[1], control
    yield start
    for srv in running:
        srv.shutdown()
        srv.server_close()


def post(port, path, body, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=body, headers={
        "Content-Type": "application/x-www-form-urlencoded", **(headers or {})})
    code = conn.getresponse().status
    conn.close()
    return code


def test_the_retry_button_hands_the_worker_that_video_once(served):
    h = finished(("a", GOOD), ("b", BAD))
    port, control = served(history=h)
    key = h.search(failed=True)[0][1]
    assert post(port, "/retry", f"key={key}") == 303
    assert post(port, "/retry", f"key={key}") == 409
    assert [e["title"] for e in control.take_retries()] == ["b"]
    assert "will be tried again" in with_history(h)


@pytest.mark.parametrize("body", ["", "key=", "key=nope", "key=%ff", "x" * 9000])
def test_a_retry_for_nothing_known_is_refused(served, body):
    port, control = served(history=finished(("b", BAD)))
    assert post(port, "/retry", body) == 409
    assert control.take_retries() == []


def test_a_finished_video_cannot_be_retried(served):
    h = finished(("a", GOOD))
    port, _ = served(history=h)
    assert post(port, "/retry", f"key={h.search()[0][1]}") == 409


def basic(password):
    import base64
    given = base64.b64encode(f"any:{password}".encode()).decode()
    return {"Authorization": f"Basic {given}"}


PRIVATE = ["/", "/status", "/live", "/json", "/history", "/settings",
           "/live/settings", "/app.js", "/nope", "/settings.json", "/log",
           "/history?limit=1000"]


@pytest.mark.parametrize("path", PRIVATE)
def test_a_password_closes_every_page(served, path):
    port, _ = served({"HTTP_PASSWORD": "żółw:1"})
    assert call(port, "GET", path)[0] == 401
    assert call(port, "GET", path, headers=basic("żółw:1"))[0] in (200, 404)


@pytest.mark.parametrize("given", [
    "Basic", "Basic !!!", "Basic YW55", "Basic \xff\xfe", "Bearer s3cret", "Basic YW55Og=="])
def test_a_wrong_password_is_refused(served, monkeypatch, given):
    monkeypatch.setattr(status.time, "sleep", lambda s: None)
    port, control = served({"HTTP_PASSWORD": "s3cret"})
    assert call(port, "GET", "/json", headers={"Authorization": given})[0] == 401
    assert call(port, "POST", "/pause", headers={"Authorization": given})[0] == 401
    assert not control.paused


def test_the_password_does_not_replace_the_origin_check(served):
    port, control = served({"HTTP_PASSWORD": "s3cret"})
    assert call(port, "POST", "/pause", headers={
        **basic("s3cret"), "Origin": "http://evil.test"})[0] == 403
    assert not control.paused


def test_the_health_check_needs_no_password_and_says_nothing(served):
    port, _ = served({"HTTP_PASSWORD": "s3cret"})
    assert call(port, "GET", "/healthz") == (200, None, b"ok\n")


@pytest.mark.parametrize("mode", [
    {}, {"COVE_URL": "http://cove"}, {"WATCH_DIRS": "/media"}])
def test_the_settings_page_shows_no_secret(served, mode):
    env = {**mode, "STASH_API_KEY": "hush-1", "LLM_API_KEY": "hush-2",
           "HTTP_PASSWORD": "hush-3", "COVE_API_TOKEN": "hush-4",
           "LLM_URL": "http://llm.test/v1?key=hush-6"}
    port, _ = served(env)
    for path in ("/settings", "/live/settings", "/json", "/"):
        body = call(port, "GET", path, headers=basic("hush-3"))[2]
        assert b"hush" not in body
    assert b"http://llm.test/v1?***" in call(
        port, "GET", "/settings", headers=basic("hush-3"))[2]


@pytest.mark.parametrize("path", ["/status", "/settings"])
def test_an_extra_slash_leads_to_the_page_its_links_work_on(served, path):
    port, _ = served()
    assert call(port, "GET", path + "/?q=a")[:2] == (302, f"..{path}?q=a")


def test_a_line_break_in_the_query_adds_no_header(served):
    port, _ = served()
    assert call(port, "GET", "/status/?q=a%0D%0ASet-Cookie:x")[:2] == (
        302, "../status?q=a%0D%0ASet-Cookie%3Ax")


@pytest.mark.parametrize("path", ["/page.py", "/../page.py", "/%2e%2e/page.py"])
def test_only_the_listed_files_are_served(served, path):
    port, _ = served()
    assert call(port, "GET", path)[0] == 404


def test_a_broken_url_does_not_take_the_settings_page_down(served):
    port, _ = served({"LLM_URL": "http://[bad"})
    assert call(port, "GET", "/settings")[0] == 200


def test_the_live_reply_names_the_version(server):
    from scriptorium import __version__
    assert json.loads(call(server[0], "GET", "/live")[2])["version"] == __version__


def test_all_scenes_held_back_are_counted_not_only_those_listed():
    html = page(held=[held()], held_count=120)
    assert ">120</span> scenes held back" in html and "and 119 more" in html


# -- the server under pressure ---------------------------------------------

def test_a_dry_run_refuses_a_retry(served):
    h = finished(("b", BAD))
    port, control = served({"DRY_RUN": "1"}, h)
    assert post(port, "/retry", f"key={history_key(h)}") == 409
    assert control.take_retries() == []


def history_key(h):
    from scriptorium.history import key_of
    return key_of(h.recent()[0])


def test_slow_clients_cannot_take_every_connection(served, monkeypatch):
    import socket
    import time
    monkeypatch.setattr(status, "MAX_CONNECTIONS", 3)
    monkeypatch.setattr(status, "REQUEST_SECONDS", 1)
    port, _ = served()
    slow = [socket.create_connection(("127.0.0.1", port)) for _ in range(6)]
    try:
        end = time.monotonic() + 8
        # One byte now and then keeps a timeout per read from firing.
        while time.monotonic() < end:
            for s in slow:
                try:
                    s.sendall(b"G")
                except OSError:
                    pass
            try:
                if call(port, "GET", "/healthz")[0] == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.2)
        raise AssertionError("the page never answered again")
    finally:
        for s in slow:
            s.close()


def test_a_monitor_may_use_head(served):
    port, _ = served()
    assert call(port, "HEAD", "/healthz")[::2] == (200, b"")
    import socket
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(b"GET http://[ HTTP/1.0\r\n\r\n")
        assert b" 400 " in s.recv(100)


def test_other_sites_cannot_frame_the_page(served):
    port, _ = served()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/")
    assert "frame-ancestors 'self'" in conn.getresponse().getheader(
        "Content-Security-Policy")
    conn.close()


@pytest.mark.parametrize("host,url", [
    ("0.0.0.0", "http://127.0.0.1:8088/healthz"), ("::", "http://[::1]:8088/healthz"),
    ("192.0.2.7", "http://192.0.2.7:8088/healthz")])
def test_the_health_check_asks_where_the_page_is(host, url):
    from scriptorium import healthcheck
    assert healthcheck.url(config.from_env({"HTTP_HOST": host,
                                            "HTTP_PORT": ""}).server) == url


def test_the_health_check_goes_around_a_proxy(served, monkeypatch):
    from scriptorium import healthcheck
    port, _ = served()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PORT", str(port))
    assert healthcheck.main() == 0
