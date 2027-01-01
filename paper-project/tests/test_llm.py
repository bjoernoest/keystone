import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from keystone_paper import llm


@pytest.fixture
def server():
    seen = []

    class H(BaseHTTPRequestHandler):
        reply: dict = {}
        status = 200

        def do_POST(self):
            seen.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(self.status)
            if self.status == 302:
                self.send_header("Location", "/elsewhere")
            self.end_headers()
            self.wfile.write(json.dumps(self.reply).encode())

        do_GET = do_POST

        def log_message(self, *a):
            pass

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield H, seen, f"http://127.0.0.1:{s.server_port}/v1"
    s.shutdown()
    s.server_close()


def answer(text="{}", **extra):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], **extra}


def test_openai_compatible_server(server):
    h, seen, url = server
    h.reply = answer('{"a": 1}')
    m = llm.choose("openai", "m1", url, {"KEYSTONE_PAPER_KEY": "k", "OPENAI_API_KEY": "other"})
    assert llm.ask_json(m, "sys", "text") == {"a": 1} and "this computer" in m.goes_to
    path, headers, body = seen[0]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer k" and body["model"] == "m1"


def test_the_openai_key_goes_to_openai_only():
    env = {"OPENAI_API_KEY": "secret"}
    assert llm.choose("openai", "m", "http://gpu01:8000/v1", env).key is None
    assert llm.choose("openai", "m", None, env).key == "secret"


@pytest.mark.parametrize("reply, status, why", [
    (answer("x", usage={"prompt_tokens": 50}), 200, "context window"),
    ({"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]}, 200, "cut off"),
    ({"error": "no"}, 404, "answered 404"), ({"x": 1}, 200, "unexpected"), ({}, 302, "answered 302")])
def test_bad_answers_are_errors(server, reply, status, why):
    h, seen, url = server
    h.reply, h.status = reply, status
    with pytest.raises(llm.ModelError, match=why):
        llm.choose("ollama", "m", url, {}).ask("s", "word " * 1000)
    assert len(seen) == 1  # a redirect is not followed


def test_json_is_found_in_chatty_answers():
    assert llm.parse('<think>{"no": 1}</think>Sure:\n```json\n{"a": [1]}\n```') == {"a": [1]}
    with pytest.raises(llm.ModelError):
        llm.parse("I cannot do that")


def fake_claude(tmp_path, code):
    f = tmp_path / "claude"
    f.write_text(f"#!{sys.executable}\nimport json, os, sys\n{code}")
    f.chmod(0o755)
    return llm.ClaudeCode(command=str(f))


def test_claude_code_runs_without_tools_in_an_empty_folder(tmp_path):
    m = fake_claude(tmp_path, "print(json.dumps({'type': 'result', 'is_error': False, 'result': json.dumps("
                              "{'args': sys.argv[1:], 'in': sys.stdin.read(), 'files': os.listdir()})}))")
    got = llm.ask_json(m, "sys", "the draft")
    assert got["in"] == "the draft" and got["files"] == [] and "the draft" not in got["args"]
    assert got["args"][got["args"].index("--tools") + 1] == ""


def test_claude_code_errors_are_reported(tmp_path):
    with pytest.raises(llm.ModelError, match="not signed in"):
        fake_claude(tmp_path, "print(json.dumps({'type': 'result', 'is_error': True, 'result': 'not signed in'}))").ask("s", "p")
    with pytest.raises(llm.ModelError, match="unknown option"):
        fake_claude(tmp_path, "sys.exit('error: unknown option')").ask("s", "p")
    with pytest.raises(llm.ModelError, match="not found"):
        llm.ClaudeCode(command=str(tmp_path / "none")).ask("s", "p")


def test_choices_say_what_is_missing():
    for args, why in [(("ollama",), "--model"), (("anthropic", "m", None, {}), "ANTHROPIC_API_KEY"), (("openai", "m", "gpu01"), "web address")]:
        with pytest.raises(llm.ModelError, match=why):
            llm.choose(*args)
