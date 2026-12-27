import http.client
import json
import logging
import urllib.error

import pytest

from scriptorium import config
from scriptorium.opener import OPENER
from scriptorium.translate import Ollama, TranslateError, is_transient

CUES = [(0.0, 1.0, "one"), (1.0, 2.0, "two"), (2.0, 3.0, "three")]


def make(replies, **env):
    """An Ollama whose chat() replays `replies`, one per call."""
    env.setdefault("OLLAMA_URL", "http://ollama:11434")
    client = Ollama(config.from_env(env).ollama)
    calls = []

    def chat(prompt, json_format=False):
        calls.append(prompt)
        r = replies[len(calls) - 1] if len(calls) <= len(replies) else replies[-1]
        if callable(r):
            return r(prompt)
        return r

    client.chat = chat
    return client, calls


def test_requires_ollama_url():
    client = Ollama(config.from_env({}).ollama)
    with pytest.raises(TranslateError, match="OLLAMA_URL"):
        client.translate(CUES, "en", "es")


def test_lines_mode_aligns_and_preserves_timings():
    client, _ = make(["1. uno\n2. dos\n3. tres"], TRANSLATE_MODE="lines")
    out = client.translate(CUES, "en", "es")
    assert out == [(0.0, 1.0, "uno"), (1.0, 2.0, "dos"), (2.0, 3.0, "tres")]


def test_lines_mode_strips_both_numbering_styles():
    client, _ = make(["1) uno\n2) dos\n3) tres"], TRANSLATE_MODE="lines")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]


def test_line_count_mismatch_falls_back_to_one_request_per_line():
    # Losing alignment would silently shift every subsequent subtitle, so a
    # short reply must trigger a per-line retry rather than being zipped.
    client, calls = make(
        ["1. uno\n2. dos", "uno", "dos", "tres"], TRANSLATE_MODE="lines")
    out = client.translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert len(calls) == 4, "expected one batch call plus three per-line calls"
    assert [c[:2] for c in out] == [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)]


def test_a_preamble_and_merged_lines_do_not_pass_as_aligned():
    # Three lines for three cues, but only because the preamble is counted
    # and two cues were merged: every cue after it would shift.
    reply = "Sure, here you go:\n1. uno\n2. dos y tres"
    client, calls = make([reply, "uno", "dos", "tres"], TRANSLATE_MODE="lines")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]
    assert len(calls) == 4


def test_numbers_out_of_order_fall_back_to_per_line():
    client, calls = make(["1. uno\n3. tres\n2. dos", "uno", "dos", "tres"],
                         TRANSLATE_MODE="lines")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]
    assert len(calls) == 4


def test_a_preamble_before_correct_numbering_is_ignored():
    client, calls = make(["Sure:\n1. uno\n2. dos\n3. tres"], TRANSLATE_MODE="lines")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]
    assert len(calls) == 1


def test_a_think_block_is_not_part_of_a_batch_reply():
    client, _ = make(["<think>1. hmm\n2. ok</think>\n1. uno\n2. dos\n3. tres"],
                     TRANSLATE_MODE="lines")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]


def test_a_single_reply_skips_think_and_preamble():
    client, _ = make(["<think>\nlet me see\n</think>\nHere is the translation:\nuno\n"])
    assert client._single("one", "en", "es", "English", "Spanish", 0) == "uno"


def test_per_line_fallback_raises_when_a_line_fails():
    def boom(prompt):
        raise RuntimeError("model died")

    client, _ = make(["1. uno", "uno", boom, "tres"], TRANSLATE_MODE="lines")
    with pytest.raises(TranslateError, match="cue 1"):
        client.translate(CUES, "en", "es")


def test_per_line_fallback_raises_on_empty_reply():
    client, _ = make(["1. uno", "uno", "  ", "tres"], TRANSLATE_MODE="lines")
    with pytest.raises(TranslateError, match="cue 1"):
        client.translate(CUES, "en", "es")


def test_json_mode_maps_by_key():
    client, _ = make([json.dumps({"0": "uno", "1": "dos", "2": "tres"})],
                     TRANSLATE_MODE="json")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]


def test_json_mode_retries_a_missing_key_alone():
    client, calls = make([json.dumps({"0": "uno", "2": "tres"}), "dos"],
                         TRANSLATE_MODE="json")
    out = client.translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert len(calls) == 2 and calls[1].endswith("two")


@pytest.mark.parametrize("bad", [None, 7, {"x": "y"}, "", "  ", ["a"]])
def test_json_mode_retries_an_unusable_value_alone(bad):
    client, calls = make([json.dumps({"0": "uno", "1": bad, "2": "tres"}), "dos"],
                         TRANSLATE_MODE="json")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["uno", "dos", "tres"]
    assert len(calls) == 2


@pytest.mark.parametrize("reply", ["not json at all", "[1, 2, 3]", '"str"', "null"])
def test_json_mode_falls_back_to_per_line_when_reply_is_not_an_object(reply):
    client, calls = make([reply, "uno", "dos", "tres"], TRANSLATE_MODE="json")
    out = client.translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert [c[:2] for c in out] == [(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)]
    assert len(calls) == 4


def test_json_mode_raises_when_a_single_line_fails():
    def boom(prompt):
        raise RuntimeError("model died")

    client, _ = make(["not json", "uno", boom], TRANSLATE_MODE="json")
    with pytest.raises(TranslateError, match="cue 1"):
        client.translate(CUES, "en", "es")


def test_json_mode_raises_when_a_single_line_is_empty():
    client, _ = make([json.dumps({"0": "uno", "2": "tres"}), ""],
                     TRANSLATE_MODE="json")
    with pytest.raises(TranslateError, match="cue 1"):
        client.translate(CUES, "en", "es")


def test_json_mode_accepts_a_translation_equal_to_the_source():
    client, calls = make([json.dumps({"0": "one", "1": "dos", "2": "tres"})],
                         TRANSLATE_MODE="json")
    assert [c[2] for c in client.translate(CUES, "en", "es")] == ["one", "dos", "tres"]
    assert len(calls) == 1


def test_fallback_error_names_the_absolute_cue_in_later_batches():
    def boom(prompt):
        raise RuntimeError("down")

    client, _ = make([json.dumps({"0": "uno", "1": "dos"}), "not json", boom],
                     TRANSLATE_MODE="json", OLLAMA_BATCH="2")
    with pytest.raises(TranslateError, match="cue 2"):
        client.translate(CUES, "en", "es")


def test_batches_are_chunked():
    client, calls = make(
        [json.dumps({"0": "uno", "1": "dos"}), json.dumps({"0": "tres"})],
        TRANSLATE_MODE="json", OLLAMA_BATCH="2")
    out = client.translate(CUES, "en", "es")
    assert len(calls) == 2
    assert [c[2] for c in out] == ["uno", "dos", "tres"]


def test_progress_is_reported_per_batch():
    seen = []
    client, _ = make(
        [json.dumps({"0": "uno", "1": "dos"}), json.dumps({"0": "tres"})],
        TRANSLATE_MODE="json", OLLAMA_BATCH="2")
    client.translate(CUES, "en", "es", on_progress=lambda d, t: seen.append((d, t)))
    assert seen == [(2, 3), (3, 3)]


def test_language_names_reach_the_prompt():
    client, calls = make(["1. uno\n2. dos\n3. tres"], TRANSLATE_MODE="lines")
    client.translate(CUES, "en", "es")
    assert "English" in calls[0] and "Spanish" in calls[0]


def test_unknown_language_code_falls_back_to_the_code():
    client, calls = make(["1. a\n2. b\n3. c"], TRANSLATE_MODE="lines")
    client.translate(CUES, "en", "qq")
    assert "qq" in calls[0]


class FakeResp:
    def __init__(self, payload):
        self.raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self.raw

    def __iter__(self):
        return iter(self.raw.splitlines())

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def wire(monkeypatch, reply):
    """Capture every Request urlopen sees; `reply` is a payload or a callable."""
    sent = []

    def urlopen(req, timeout=None):
        sent.append(req)
        r = reply(req) if callable(reply) else reply
        return FakeResp(r)

    monkeypatch.setattr(OPENER, "open", urlopen)
    return sent


def client_for(**env):
    return Ollama(config.from_env(env).ollama)


OPENAI = {"LLM_API": "openai", "LLM_URL": "http://llm:8080", "LLM_MODEL": "m"}
REPLY = {"choices": [{"message": {"content": "hola"}}]}


def test_default_api_is_ollama_and_request_is_unchanged(monkeypatch):
    sent = wire(monkeypatch, {"message": {"content": "hola"}})
    c = client_for(OLLAMA_URL="http://ollama:11434", OLLAMA_MODEL="q",
                   LLM_API_KEY="k")
    assert c.chat("hi", json_format=True) == "hola"
    req = sent[0]
    assert req.full_url == "http://ollama:11434/api/chat"
    assert json.loads(req.data) == {
        "model": "q", "messages": [{"role": "user", "content": "hi"}],
        "stream": False, "think": False, "options": {"temperature": 0.2}, "format": "json"}
    assert not req.has_header("Authorization")


def test_openai_chat_url_body_and_reply(monkeypatch):
    sent = wire(monkeypatch, REPLY)
    assert client_for(**OPENAI).chat("hi") == "hola"
    req = sent[0]
    assert req.full_url == "http://llm:8080/v1/chat/completions"
    assert req.get_method() == "POST"
    assert json.loads(req.data) == {
        "model": "m", "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.2, "stream": False}
    assert req.get_header("Content-type") == "application/json"


@pytest.mark.parametrize("url", ["http://llm:8080/v1", "http://llm:8080/v1/"])
def test_openai_v1_suffix_is_not_doubled(monkeypatch, url):
    sent = wire(monkeypatch, REPLY)
    client_for(**{**OPENAI, "LLM_URL": url}).chat("hi")
    assert sent[0].full_url == "http://llm:8080/v1/chat/completions"


def test_bearer_header_only_with_a_key(monkeypatch):
    sent = wire(monkeypatch, REPLY)
    client_for(**OPENAI).chat("hi")
    client_for(**OPENAI, LLM_API_KEY="sk-1").chat("hi")
    assert not sent[0].has_header("Authorization")
    assert sent[1].get_header("Authorization") == "Bearer sk-1"


def test_openai_json_mode_sets_response_format(monkeypatch):
    sent = wire(monkeypatch, REPLY)
    c = client_for(**OPENAI)
    c.chat("hi", json_format=True)
    c.chat("hi")
    assert json.loads(sent[0].data)["response_format"] == {"type": "json_object"}
    assert "response_format" not in json.loads(sent[1].data)


def test_openai_translate_shares_the_batch_logic(monkeypatch):
    sent = wire(monkeypatch, {"choices": [{"message": {"content": "1. uno\n2. dos\n3. tres"}}]})
    out = client_for(**OPENAI, TRANSLATE_MODE="lines").translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert len(sent) == 1


def test_resolve_mode_applies_in_openai_mode(monkeypatch):
    sent = wire(monkeypatch, REPLY)
    client_for(**{**OPENAI, "LLM_MODEL": "translategemma-4b"}).translate(
        CUES[:1], "en", "es")
    assert "response_format" not in json.loads(sent[0].data)
    sent.clear()
    client_for(**OPENAI).translate(CUES[:1], "en", "es")
    assert "response_format" in json.loads(sent[0].data)


def test_openai_ready_never_posts_and_checks_the_model(monkeypatch, caplog):
    sent = wire(monkeypatch, {"data": [{"id": "m"}]})
    assert client_for(**OPENAI).ready() is True
    assert [r.full_url for r in sent] == ["http://llm:8080/v1/models"]
    assert sent[0].data is None

    sent.clear()
    with caplog.at_level(logging.WARNING):
        assert client_for(**{**OPENAI, "LLM_MODEL": "other"}).ready() is True
    assert "other" in caplog.text
    assert all(r.data is None for r in sent)


def test_openai_ready_tolerates_an_unparseable_list(monkeypatch):
    wire(monkeypatch, b"not json")
    assert client_for(**OPENAI).ready() is True


def test_openai_ready_false_when_unreachable(monkeypatch):
    def boom(req, timeout=None):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(OPENER, "open", boom)
    assert client_for(**OPENAI).ready() is False


def test_api_key_never_reaches_logs_or_errors(monkeypatch, caplog):
    def boom(req, timeout=None):
        raise urllib.error.URLError(f"failed with {req.get_header('Authorization')}")

    monkeypatch.setattr(OPENER, "open", boom)
    c = client_for(**OPENAI, LLM_API_KEY="sk-secret")
    with caplog.at_level(logging.DEBUG):
        assert c.ready() is False
        with pytest.raises(TranslateError) as exc:
            c.translate(CUES, "en", "es")
    assert "sk-secret" not in caplog.text
    assert "sk-secret" not in str(exc.value)
    assert "sk-secret" not in repr(c.cfg)


def test_llm_url_and_model_take_precedence_over_ollama_ones():
    cfg = config.from_env({"OLLAMA_URL": "http://a", "OLLAMA_MODEL": "a",
                           "LLM_URL": "http://b/", "LLM_MODEL": "b"}).ollama
    assert (cfg.url, cfg.model) == ("http://b", "b")
    cfg = config.from_env({"OLLAMA_URL": "http://a", "OLLAMA_MODEL": "a"}).ollama
    assert (cfg.url, cfg.model) == ("http://a", "a")


def test_llm_api_is_validated_case_insensitively():
    assert config.from_env({"LLM_API": "OpenAI"}).ollama.api == "openai"
    assert config.from_env({}).ollama.api == "ollama"
    with pytest.raises(config.ConfigError, match="LLM_API"):
        config.from_env({"LLM_API": "anthropic"})
# -- unreachable versus unusable -------------------------------------------

def _http(code):
    return urllib.error.HTTPError("http://o/api/chat", code, "x", {}, None)


def _wrapped(cause):
    try:
        raise TranslateError("line at cue 3: boom") from cause
    except TranslateError as e:
        return e


@pytest.mark.parametrize("exc,want", [
    (urllib.error.URLError("Name or service not known"), True),
    (ConnectionRefusedError("refused"), True),
    (TimeoutError("timed out"), True),
    (_http(503), True),
    (_http(500), True),
    (_http(429), True),
    (_http(408), True),
    (http.client.IncompleteRead(b"par"), True),
    (http.client.RemoteDisconnected("closed"), True),
    (http.client.BadStatusLine("x"), True),
    (_http(404), False),
    (_http(400), False),
    (TranslateError("line at cue 0: empty reply"), False),
    (ValueError("bad json"), False),
    (_wrapped(ConnectionResetError("reset")), True),
    (_wrapped(_http(404)), False),
])
def test_only_an_unreachable_llm_is_transient(exc, want):
    assert is_transient(exc) is want


def test_an_outage_through_the_per_line_fallback_is_transient():
    # _single rewraps whatever chat() raised.
    def down(prompt):
        raise urllib.error.URLError("Connection refused")

    client, _ = make(["not json", down])
    with pytest.raises(TranslateError) as e:
        client.translate(CUES, "en", "es")
    assert is_transient(e.value)


def test_a_scrubbed_outage_is_still_transient(monkeypatch):
    # The key is stripped from the error and the cause dropped so it cannot
    # leak; that must not turn "unreachable" into "failed".
    def boom(req, timeout=None):
        raise urllib.error.URLError(f"refused {req.get_header('Authorization')}")

    monkeypatch.setattr(OPENER, "open", boom)
    c = client_for(**OPENAI, LLM_API_KEY="sk-secret")
    with pytest.raises(TranslateError) as exc:
        c.chat("hi")
    assert "sk-secret" not in str(exc.value)
    assert is_transient(exc.value)


def test_a_reply_cut_off_inside_think_is_not_the_translation():
    # A reasoning model that hit its token limit never closes <think>; the
    # reasoning must not be handed back as the subtitle.
    client, _ = make(["<think>The user wants a translation of the line. Let me"])
    with pytest.raises(TranslateError, match="empty reply"):
        client._single("one", "en", "es", "English", "Spanish", 0)


def test_a_batch_cut_off_inside_think_falls_back_and_fails_the_line():
    truncated = "<think>1. hmm\n2. still thinking"
    client, _ = make([truncated, truncated, truncated, truncated],
                     TRANSLATE_MODE="lines")
    with pytest.raises(TranslateError):
        client.translate(CUES, "en", "es")


def test_text_before_an_unclosed_think_block_is_kept():
    from scriptorium.translate import strip_think
    assert strip_think("<think>a</think>Hola<think>cut off") == "Hola"


# -- context and glossary --------------------------------------------------

def test_by_default_a_batch_is_sent_bare():
    client, calls = make(["1. uno", "1. dos", "1. tres"], TRANSLATE_MODE="lines",
                         OLLAMA_BATCH="1")
    client.translate(CUES, "en", "es")
    assert all("context" not in c and "Translate only" not in c for c in calls)


@pytest.mark.parametrize("mode, replies", [
    ("lines", ["1. uno", "1. dos", "1. tres"]),
    ("json", ['{"0": "uno"}', '{"0": "dos"}', '{"0": "tres"}'])])
def test_context_carries_the_last_lines_with_their_translation(mode, replies):
    client, calls = make(replies, TRANSLATE_MODE=mode, OLLAMA_BATCH="1",
                         LLM_CONTEXT="1")
    out = client.translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert "context only" not in calls[0]
    assert "- one = uno" in calls[1]
    assert "- two = dos" in calls[2] and "one" not in calls[2].split("context only")[1]


def test_a_line_redone_alone_gets_the_lines_before_it():
    client, calls = make(["nonsense", "uno", "dos", "tres"],
                         TRANSLATE_MODE="lines", LLM_CONTEXT="5")
    client.translate(CUES, "en", "es")
    assert "- one = uno\n- two = dos" in calls[3]


def test_a_reply_that_translates_the_context_too_is_asked_again_bare():
    client, calls = make(["nonsense", "uno", "uno\ndos", "dos", "tres"],
                         TRANSLATE_MODE="lines", LLM_CONTEXT="5")
    out = client.translate(CUES, "en", "es")
    assert [c[2] for c in out] == ["uno", "dos", "tres"]
    assert "context" not in calls[3]


def test_the_glossary_sends_only_what_the_lines_mention(tmp_path, caplog):
    f = tmp_path / "g.txt"
    f.write_text("# names\nTwo = Dos!\nfr: one = un\nspa: three = TRES\n"
                 "hre = no\nbroken\n")
    client, calls = make(["1. uno\n2. dos\n3. tres"], TRANSLATE_MODE="lines",
                         GLOSSARY_FILE=str(f))
    client.translate(CUES, "en", "es")
    assert "- Two = Dos!\n- three = TRES\n" in calls[0]
    assert "= un\n" not in calls[0] and "hre = no" not in calls[0]
    assert "line 6" in caplog.text


def test_an_unspaced_glossary_term_is_found():
    from scriptorium.translate import _mentions
    assert _mentions("花子", "これは花子です")


def test_a_missing_glossary_does_not_stop_the_translation(tmp_path):
    client, _ = make(["1. uno\n2. dos\n3. tres"], TRANSLATE_MODE="lines",
                     GLOSSARY_FILE=str(tmp_path / "nope"))
    assert len(client.translate(CUES, "en", "es")) == 3


def test_a_glossary_term_with_a_colon_is_not_a_language(tmp_path):
    from scriptorium.translate import read_glossary
    f = tmp_path / "g"
    f.write_text("Dr: Who = Docteur Who\nfr: one = un\n")
    assert read_glossary(f) == [(None, "Dr: Who", "Docteur Who"),
                                ("fr", "one", "un")]


@pytest.mark.parametrize("reply,text", [
    ("- Hola.\n- ¿Qué tal?", "- Hola.\n- ¿Qué tal?"),
    ("Here is the translation:\n\n- Hola.\n- ¿Qué tal?", "- Hola.\n- ¿Qué tal?"),
    ("Hola.\n\nNote: informal.", "Hola."),
])
def test_a_line_answered_in_two_keeps_both(reply, text):
    client, _ = make(["nonsense", reply], TRANSLATE_MODE="lines")
    assert client.translate([(0.0, 1.0, "- Hi. - How are you?")], "en", "es") == [
        (0.0, 1.0, text)]
