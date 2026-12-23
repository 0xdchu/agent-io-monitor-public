"""Intent O1 and O3: the bundled senders (desktop, Telegram with its setup, webhook). Each is a standalone script
loaded here by path; its transport is passed in, so nothing leaves this machine."""
import http.client
import http.server
import importlib.util
import threading
import io
import json
import os
import stat
import subprocess
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request
from importlib.machinery import SourceFileLoader
from pathlib import Path

from tests.helpers import EACH_GROUP_OTHER_BIT, temp_dir

SENDERS = Path(__file__).resolve().parent.parent / "senders"
NAMES = ("aim-desktop-send", "aim-tg-send", "aim-webhook-send")
TOKEN = "123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQr"
HOOK = "https://hooks.example.com/services/T000/B000/s3cretpart"


def load(name):
    loader = SourceFileLoader(name.replace("-", "_"), str(SENDERS / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Reply(io.BytesIO):
    """A response like urllib's: a readable body with a status."""

    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status

    def getcode(self):
        return self.status


class Net:
    """A stand-in for urllib.request.urlopen. `answers` maps a URL suffix (the Bot API method, or "" for any) to a
    list of replies used in turn: a dict (JSON body), bytes (a raw body), or an exception to raise."""

    def __init__(self, answers):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.calls = []

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, urllib.request.Request):
            url, body, headers = req.full_url, req.data, {k.lower(): v for k, v in req.header_items()}
        else:
            url, body, headers = req, data, {}
        self.calls.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
        for suffix, replies in self.answers.items():
            if url.endswith(suffix) or url.split("?")[0].endswith(suffix):
                r = replies.pop(0) if len(replies) > 1 else replies[0]
                if isinstance(r, BaseException):
                    raise r
                if isinstance(r, bytes):
                    return Reply(r, 204 if r == b"" else 200)
                return Reply(json.dumps(r).encode())
        raise AssertionError(f"unexpected call {url}")


def http_error(code, description="", url="https://api.telegram.org/bot" + TOKEN + "/sendMessage"):
    """Like urllib's: it carries the full URL, which holds the token or the webhook secret."""
    return urllib.error.HTTPError(url, code, "err", {},
                                  io.BytesIO(json.dumps({"ok": False, "description": description}).encode()))


def systemd_value(line):
    """What systemd reads from one quoted Environment= assignment: double quotes, \\ and \" escapes, %% for %."""
    assert line.startswith('Environment="') and line.endswith('"'), line
    body, out, i = line[len('Environment="'):-1], [], 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            nxt = body[i + 1]
            if nxt == "x":  # \xNN, as systemd's C unescaping reads it
                out.append(chr(int(body[i + 2:i + 4], 16)))
                i += 4
                continue
            assert nxt in '\\"nt', f"an escape systemd would not read back as written: {line}"
            out.append({"n": "\n", "t": "\t"}.get(nxt, nxt))
            i += 2
        elif c == "%":
            assert body[i + 1] == "%", line
            out.append("%")
            i += 2
        else:
            assert c != '"' and c >= " " and c != "\x7f", line
            out.append(c)
            i += 1
    return "".join(out)


def local_server(test, status=200, location=None):
    """A real HTTP server on 127.0.0.1; returns (url, seen requests)."""
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(("POST", self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(b"ok")

        def do_GET(self):
            seen.append(("GET", self.path, b""))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return f"http://127.0.0.1:{srv.server_address[1]}", seen


NO_PROXY_ENV = {"http_proxy": "", "HTTP_PROXY": "", "https_proxy": "", "HTTPS_PROXY": "", "all_proxy": "",
                "ALL_PROXY": ""}
REDIRECTS = (301, 302, 303, 307, 308)

BOGUS_PROXY = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9",
               "https_proxy": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9", "no_proxy": "",
               "NO_PROXY": ""}


def form(call):
    """The fields of a Bot API call, sent as a form or as JSON."""
    body = call["body"].decode()
    try:
        return {k: str(v) for k, v in json.loads(body).items()}
    except ValueError:
        return dict(urllib.parse.parse_qsl(body))


class ScriptsTest(unittest.TestCase):
    def test_each_sender_is_an_executable_standalone_python_script(self):
        for name in NAMES:
            with self.subTest(name=name):
                f = SENDERS / name
                self.assertTrue(f.is_file())
                self.assertTrue(f.stat().st_mode & stat.S_IXUSR)
                text = f.read_text(encoding="utf-8")
                self.assertTrue(text.startswith("#!/usr/bin/env python3\n"))
                self.assertNotIn("agent_io_monitor", text.replace("agent-io-monitor", ""))
                self.assertTrue(callable(load(name).main))

    def test_wrong_usage_exits_2(self):
        for name in NAMES:
            for argv in ([], ["x"], ["-", "-"]):
                with self.subTest(name=name, argv=argv):
                    err = io.StringIO()
                    self.assertEqual(load(name).main(argv, stdin=io.StringIO("hi"), stderr=err), 2)


class RunAsProgramTest(unittest.TestCase):
    """Each sender run as a program, with a fresh home and no config: the default config path is used."""

    def run_sender(self, name, args, text="hi"):
        import sys
        home = temp_dir(self)
        empty_path = home / "bin"
        empty_path.mkdir()
        # no bytecode cache: Apple's Command Line Tools python keeps it in $HOME/Library/Caches (not the sender's doing)
        env = {"HOME": str(home), "PATH": str(empty_path), "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.run([sys.executable, str(SENDERS / name), *args], input=text, text=True,
                           capture_output=True, env=env, timeout=30)
        return p, home

    def test_without_config_or_notifier_each_exits_1_and_says_why(self):
        for name in NAMES:
            with self.subTest(name=name):
                p, home = self.run_sender(name, ["-"])
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertTrue(p.stderr.strip())
                if name != "aim-desktop-send":
                    self.assertIn(str(home / ".config" / "agent-io-monitor"), p.stderr)
                self.assertEqual(sorted(x.name for x in home.iterdir()), ["bin"])

    def test_malformed_secrets_never_show_in_a_traceback(self):
        cases = {"aim-tg-send": ("telegram.env", "TELEGRAM_BOT_TOKEN=123456:SECRETTOKEN # bot\nTELEGRAM_CHAT_ID=1\n",
                                 "SECRETTOKEN"),
                 "aim-webhook-send": ("webhook.env", "WEBHOOK_URL=https://127.0.0.1:9/x\tSECRETPATH\n", "SECRETPATH")}
        for name, (fname, content, secret) in cases.items():
            with self.subTest(name=name):
                home = temp_dir(self)
                cfg = home / ".config" / "agent-io-monitor"
                cfg.mkdir(parents=True)
                (cfg / fname).write_text(content)
                import sys
                p = subprocess.run([sys.executable, str(SENDERS / name), "-"], input="hi", text=True,
                                   capture_output=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, timeout=60)
                self.assertEqual(p.returncode, 1)
                self.assertNotIn("Traceback", p.stderr)
                self.assertNotIn(secret, p.stderr)

    def test_an_unexpected_error_is_one_line_naming_the_sender_never_a_traceback(self):
        """AIM-20 O4: the outer catch-all, reached with stdin that is not valid UTF-8."""
        import sys
        for name in NAMES:
            with self.subTest(name=name):
                home = temp_dir(self)
                env = {"HOME": str(home), "PATH": str(home), "LANG": "C.UTF-8", "PYTHONIOENCODING": "utf-8:strict"}
                p = subprocess.run([sys.executable, str(SENDERS / name), "-"], input=b"\xff\xfe alert",
                                   capture_output=True, env=env, timeout=30)
                err = p.stderr.decode()
                self.assertEqual(p.returncode, 1, err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(err.strip().splitlines(), [f"{name} failed: UnicodeDecodeError"])

    def test_a_warning_on_a_full_disk_keeps_the_exit_code_as_a_program(self):
        """stderr on /dev/full: the warning cannot be written; the exit code still says sent (0) or not (1)."""
        import sys
        if not os.path.exists("/dev/full"):
            self.skipTest("no /dev/full (Linux only)")
        url, seen = local_server(self)
        for name, conf, want in (("aim-webhook-send", f"WEBHOOK_URL={url}/hook\n", 0),
                                 ("aim-tg-send", f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=42\n", 1)):
            with self.subTest(name=name):
                home = temp_dir(self)
                cfg = home / ".config" / "agent-io-monitor"
                cfg.mkdir(parents=True)
                f = cfg / ("webhook.env" if "webhook" in name else "telegram.env")
                f.write_text(conf)
                f.chmod(0o644)
                env = dict({"HOME": str(home), "PATH": str(home), "LANG": "C.UTF-8"}, **BOGUS_PROXY)
                with open("/dev/full", "w") as full:  # Telegram: the bogus proxy refuses, never the real API
                    p = subprocess.run([sys.executable, str(SENDERS / name), "-"], input="hi", text=True,
                                       stdout=subprocess.PIPE, stderr=full, env=env, timeout=30)
                self.assertEqual(p.returncode, want)
                self.assertEqual(p.stdout, "")
        self.assertEqual(seen, [("POST", "/hook", b"hi")])

    def test_wrong_usage_exits_2_as_a_program(self):
        for name in NAMES:
            with self.subTest(name=name):
                p = self.run_sender(name, [])[0]
                self.assertEqual(p.returncode, 2)
                self.assertIn("usage", p.stderr)  # python itself also exits 2 when the file is missing


class DesktopTest(unittest.TestCase):
    def setUp(self):
        self.mod = load("aim-desktop-send")
        self.calls = []
        self.rc, self.err_text, self.raise_ = 0, "", None

    def run_(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.raise_:
            raise self.raise_
        return subprocess.CompletedProcess(cmd, self.rc, "", self.err_text)

    def send(self, text, which=lambda n: "/usr/bin/notify-send"):
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO(text), stderr=err, run=self.run_, which=which,
                           platform="linux")  # the notify-send path; on macOS osascript comes first (test_darwin)
        return rc, err.getvalue()

    def test_alert_is_a_critical_popup_with_the_body_after_double_dash(self):
        rc, _ = self.send("-⚠ agent wrote a lot\nline 2")
        self.assertEqual(rc, 0)
        cmd, kw = self.calls[0]
        self.assertEqual(cmd, ["/usr/bin/notify-send", "--app-name=agent-io-monitor", "--urgency=critical", "--",
                               "agent-io-monitor", "-⚠ agent wrote a lot\nline 2"])
        self.assertLessEqual(kw.get("timeout") or 999, 30)

    def test_a_test_message_is_a_normal_popup(self):
        self.send("✅ agent-io-monitor is running")
        self.assertIn("--urgency=normal", self.calls[0][0])

    def test_long_text_is_cut_at_2000_and_marked(self):
        self.send("x" * 5000)
        body = self.calls[0][0][-1]
        self.assertLessEqual(len(body), 2000)
        self.assertTrue(body.endswith("…"))

    def test_a_closed_or_full_stderr_never_changes_the_exit_code_or_reaches_stdout(self):
        """Through main itself (the program runner is tested in StreamsAsProgramTest)."""
        import contextlib

        class Full(io.StringIO):
            def write(self, s):
                raise OSError(28, "No space left on device")
        for stderr in (None, Full()):
            with self.subTest(stderr=type(stderr).__name__):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    usage = self.mod.main(["x"], stdin=io.StringIO("hi"), stderr=stderr, run=self.run_)
                    missing = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=stderr, run=self.run_,
                                            which=lambda n: None)
                self.assertEqual((usage, missing), (2, 1))
                self.assertEqual(out.getvalue(), "")

    def test_no_notify_send(self):
        rc, err = self.send("hi", which=lambda n: None)
        self.assertEqual(rc, 1)
        self.assertIn("notify-send", err)
        self.assertEqual(self.calls, [])

    def test_notifier_failure_exits_1_with_its_reason(self):
        self.rc, self.err_text = 1, "Cannot autolaunch D-Bus without X11 $DISPLAY"
        rc, err = self.send("hi")
        self.assertEqual(rc, 1)
        self.assertIn("D-Bus", err)

    def test_notifier_timeout_or_os_error_exits_1(self):
        for e in (subprocess.TimeoutExpired("notify-send", 30), OSError("boom")):
            with self.subTest(e=type(e).__name__):
                self.raise_ = e
                rc, err = self.send("hi")
                self.assertEqual(rc, 1)
                self.assertTrue(err)

    def test_empty_text_sends_nothing(self):
        rc, _ = self.send("  \n")
        self.assertEqual(rc, 1)
        self.assertEqual(self.calls, [])


class TelegramSendTest(unittest.TestCase):
    def setUp(self):
        self.mod = load("aim-tg-send")
        self.env = temp_dir(self) / "telegram.env"

    def write_env(self, **kv):
        self.env.write_text("".join(f"{k}={v}\n" for k, v in kv.items()))

    def send(self, text, net):
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO(text), stderr=err, urlopen=net, env_path=self.env)
        return rc, err.getvalue()

    def test_sends_text_chat_and_topic(self):
        self.write_env(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="-100123", TELEGRAM_THREAD_ID="7")
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        rc, _ = self.send("naïve über ✓", net)
        self.assertEqual(rc, 0)
        self.assertEqual(net.calls[0]["url"], f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        sent = form(net.calls[0])
        self.assertEqual((sent["chat_id"], sent["text"], sent["message_thread_id"]), ("-100123", "naïve über ✓", "7"))
        self.assertLessEqual(net.calls[0]["timeout"] or 999, 30)

    def test_no_topic_line_sends_no_topic(self):
        self.write_env(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        self.send("hi", net)
        self.assertNotIn("message_thread_id", form(net.calls[0]))

    def test_long_text_is_cut_at_4000_and_marked(self):
        self.write_env(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        self.send("y" * 9000, net)
        text = form(net.calls[0])["text"]
        self.assertLessEqual(len(text), 4000)
        self.assertTrue(text.endswith("…"))

    def test_missing_chat_id_or_file(self):
        self.write_env(TELEGRAM_BOT_TOKEN=TOKEN)
        rc, err = self.send("hi", Net({}))
        self.assertEqual(rc, 1)
        self.assertIn("TELEGRAM_CHAT_ID", err)
        self.env.unlink()
        rc, err = self.send("hi", Net({}))
        self.assertEqual(rc, 1)
        self.assertIn("--setup", err)

    def test_refusal_and_network_error_never_show_the_token(self):
        self.write_env(TELEGRAM_BOT_TOKEN=TOKEN, TELEGRAM_CHAT_ID="42")
        for exc, part in ((http_error(400, "Bad Request: chat not found"), "chat not found"),
                          (urllib.error.URLError(f"https://api.telegram.org/bot{TOKEN}/sendMessage"), "URLError"),
                          (TimeoutError(), "TimeoutError")):
            with self.subTest(part=part):
                rc, err = self.send("hi", Net({"/sendMessage": [exc]}))
                self.assertEqual(rc, 1)
                self.assertIn(part, err)
                self.assertNotIn(TOKEN, err)
                self.assertNotIn(TOKEN.split(":")[1], err)


TG_RUNNER = """
import importlib.machinery, importlib.util, io, json, sys
loader = importlib.machinery.SourceFileLoader("tg", sys.argv[1])
spec = importlib.util.spec_from_loader("tg", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)
ok = sys.argv[2] == "ok"


class Reply(io.BytesIO):
    status = 200


class Opener:
    def open(self, req, timeout=None):
        return Reply(json.dumps({"ok": ok, "result": {}} if ok else {"ok": False, "description": "no"}).encode())
m.OPENER = Opener()
sys.argv = [sys.argv[1]] + sys.argv[3:]
sys.exit(m.run_as_program())
"""

STREAMS = {"stdout closed": ">&-", "stderr closed": "2>&-", "both closed": ">&- 2>&-", "stderr full": "2>/dev/full",
           "open": ""}


class StreamsAsProgramTest(unittest.TestCase):
    """Guardrail 2 (AIM-20 O4): each sender run as a real program with its output streams closed or full still exits
    0 sent, 1 not sent, 2 usage; nothing on stdout, never a traceback."""

    def run_case(self, name, outcome, redirect):
        import shlex
        import sys
        home = temp_dir(self)
        cfg = home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        bin_ = home / "bin"
        bin_.mkdir()
        args = ["x", "y"] if outcome == "usage" else ["-"]
        stdin = b"\xff\xfe alert" if outcome == "unexpected error" else b"alert"  # not UTF-8: the runner's catch-all
        if name == "aim-desktop-send":
            if outcome == "sent":
                fake = bin_ / "notify-send"
                fake.write_text("#!/bin/sh\nexit 0\n")
                fake.chmod(0o755)
            cmd = [sys.executable, str(SENDERS / name), *args]
        elif name == "aim-webhook-send":
            url, _ = local_server(self, status=200 if outcome == "sent" else 500)
            (cfg / "webhook.env").write_text(f"WEBHOOK_URL={url}/hook\n")
            (cfg / "webhook.env").chmod(0o644)  # the warning path too
            cmd = [sys.executable, str(SENDERS / name), *args]
        else:
            (cfg / "telegram.env").write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=42\n")
            (cfg / "telegram.env").chmod(0o644)
            runner = home / "run_tg.py"
            runner.write_text(TG_RUNNER)
            cmd = [sys.executable, str(runner), str(SENDERS / name), "ok" if outcome == "sent" else "no", *args]
        # BOGUS_PROXY: a Telegram opener bound too early, or anything leaving the machine, fails fast at 127.0.0.1:9
        # the desktop sender gets no /usr/bin: on macOS it would find the real osascript and show a popup
        path = f"{bin_}:/bin" if name == "aim-desktop-send" else f"{bin_}:/usr/bin:/bin"
        env = dict({"HOME": str(home), "PATH": path, "LANG": "C.UTF-8",
                    "PYTHONIOENCODING": "utf-8:strict"}, **BOGUS_PROXY)
        line = "exec " + " ".join(shlex.quote(c) for c in cmd) + " " + redirect
        p = subprocess.run(["/bin/sh", "-c", line], input=stdin, capture_output=True, env=env, timeout=60)
        return subprocess.CompletedProcess(p.args, p.returncode, p.stdout.decode(errors="replace"),
                                           p.stderr.decode(errors="replace"))

    def test_exit_codes_hold_whatever_the_streams(self):
        want = {"sent": 0, "not sent": 1, "usage": 2, "unexpected error": 1}
        for name in NAMES:
            for outcome, code in want.items():
                for label, redirect in STREAMS.items():
                    if "full" in label and not os.path.exists("/dev/full"):
                        continue
                    with self.subTest(sender=name, outcome=outcome, streams=label):
                        p = self.run_case(name, outcome, redirect)
                        self.assertEqual(p.returncode, code, p.stderr)
                        self.assertEqual(p.stdout, "")
                        self.assertNotIn("Traceback", p.stderr)
                        self.assertNotIn(TOKEN.split(":")[1], p.stderr)
                        if outcome == "unexpected error" and label in ("open", "stdout closed"):
                            self.assertEqual(p.stderr.splitlines()[-1], f"{name} failed: UnicodeDecodeError")


class ClosedStreamInProcessTest(unittest.TestCase):
    """A stderr closed inside the process raises ValueError, not OSError: still the same exit codes."""

    def closed(self):
        s = io.StringIO()
        s.close()
        return s

    def test_each_sender(self):
        d = temp_dir(self)
        tg, hook = d / "telegram.env", d / "webhook.env"
        tg.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=42\n")
        hook.write_text(f"WEBHOOK_URL={HOOK}\n")
        for f in (tg, hook):
            f.chmod(0o644)  # the warning line is written too
        mods = {n: load(n) for n in NAMES}
        cases = [
            ("aim-tg-send", lambda m: m.main(["x"], stdin=io.StringIO("hi"), stderr=self.closed()), 2),
            ("aim-tg-send", lambda m: m.main(["-"], stdin=io.StringIO("hi"), stderr=self.closed(), env_path=tg,
                                             urlopen=Net({"/sendMessage": [{"ok": True, "result": {}}]})), 0),
            ("aim-webhook-send", lambda m: m.main(["x"], stdin=io.StringIO("hi"), stderr=self.closed()), 2),
            ("aim-webhook-send", lambda m: m.main(["-"], stdin=io.StringIO("hi"), stderr=self.closed(), env_path=hook,
                                                  urlopen=Net({"": [b"ok"]})), 0),
            ("aim-desktop-send", lambda m: m.main(["x"], stdin=io.StringIO("hi"), stderr=self.closed()), 2),
            ("aim-desktop-send", lambda m: m.main(["-"], stdin=io.StringIO("hi"), stderr=self.closed(),
                                                  which=lambda n: None), 1),
        ]
        for name, call, want in cases:
            with self.subTest(sender=name, want=want):
                self.assertEqual(call(mods[name]), want)


class TelegramAnswerTest(unittest.TestCase):
    """AIM-20 O3: an answer without "ok": true is not sent; redirects are not followed. O6: readable config warns."""

    def setUp(self):
        self.mod = load("aim-tg-send")
        self.env = temp_dir(self) / "telegram.env"
        self.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=42\n")
        self.env.chmod(0o600)

    def send(self, net):
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=net, env_path=self.env)
        return rc, err.getvalue()

    def test_an_answer_without_ok_true_is_not_sent(self):
        for body in ({"ok": False, "description": "Bad Request: chat is deactivated"}, {"ok": False}, {}, [], None,
                     b"<html>not json</html>", {"ok": "yes"}):
            with self.subTest(body=body):
                rc, err = self.send(Net({"/sendMessage": [body]}))
                self.assertEqual(rc, 1)
                self.assertTrue(err.strip())
                self.assertNotIn(TOKEN.split(":")[1], err)
        rc, err = self.send(Net({"/sendMessage": [{"ok": False, "description": "Bad Request: chat is deactivated"}]}))
        self.assertIn("chat is deactivated", err)

    def test_a_description_that_quotes_the_token_never_shows_it(self):
        quoting = f"blocked by policy: https://api.telegram.org/bot{TOKEN}/sendMessage"
        secret_only = f"blocked by policy: key {TOKEN.split(':')[1]}"
        for answer in ({"ok": False, "description": quoting}, http_error(403, quoting),
                       {"ok": False, "description": secret_only}, http_error(403, secret_only)):
            with self.subTest(answer=type(answer).__name__):
                rc, err = self.send(Net({"/sendMessage": [answer]}))
                self.assertEqual(rc, 1)
                self.assertIn("blocked by policy", err)
                self.assertNotIn(TOKEN.split(":")[1], err)
                self.assertNotIn(TOKEN, err)

    def test_ok_true_is_sent_quietly(self):
        rc, err = self.send(Net({"/sendMessage": [{"ok": True, "result": {}}]}))
        self.assertEqual((rc, err), (0, ""))

    def test_the_bot_api_opener_does_not_follow_redirects(self):
        from unittest import mock
        with mock.patch.dict(os.environ, NO_PROXY_ENV):  # a proxy on the test machine must not change the result
            mod = load("aim-tg-send")
        for code in REDIRECTS:
            with self.subTest(code=code):
                url, seen = local_server(self, status=code, location="/landing")
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    mod.OPENER.open(urllib.request.Request(url + "/bot/sendMessage", data=b"x"), timeout=10)
                self.assertEqual(cm.exception.code, code)
                self.assertEqual([r[0] for r in seen], ["POST"])

    def test_a_redirect_reaching_send_is_not_sent(self):
        for code in REDIRECTS:
            with self.subTest(code=code):
                rc, err = self.send(Net({"/sendMessage": [http_error(code)]}))
                self.assertEqual(rc, 1)
                self.assertIn(f"HTTP {code}", err)
                self.assertNotIn(TOKEN.split(":")[1], err)

    def test_a_warning_never_blocks_a_send_even_when_stderr_fails(self):
        class Full(io.StringIO):
            def write(self, s):
                raise OSError(28, "No space left on device")
        self.env.chmod(0o644)
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=Full(), urlopen=net, env_path=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(len(net.calls), 1)

    def test_a_linked_config_is_judged_by_the_file_it_points_to(self):
        real = temp_dir(self) / "telegram.env"
        real.write_text(self.env.read_text())
        real.chmod(0o600)
        self.env.unlink()
        os.symlink(real, self.env)
        rc, err = self.send(Net({"/sendMessage": [{"ok": True, "result": {}}]}))
        self.assertEqual((rc, err), (0, ""))
        real.chmod(0o644)
        rc, err = self.send(Net({"/sendMessage": [{"ok": True, "result": {}}]}))
        self.assertEqual(rc, 0)
        self.assertTrue(err.startswith("warning:"), err)

    def test_a_closed_stderr_never_moves_the_warning_to_stdout(self):
        import contextlib
        self.env.chmod(0o644)
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=None, urlopen=net, env_path=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(len(net.calls), 1)

    def test_an_open_file_warns_even_when_a_key_is_missing(self):
        self.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\n")
        self.env.chmod(0o644)
        rc, err = self.send(Net({}))
        self.assertEqual(rc, 1)
        self.assertTrue(err.startswith("warning:"), err)
        self.assertIn("TELEGRAM_CHAT_ID", err)

    def test_the_bot_api_opener_keeps_a_configured_proxy(self):
        """Telegram is never local: a configured proxy still applies (intent Out of scope)."""
        from unittest import mock
        with mock.patch.dict(os.environ, BOGUS_PROXY):
            mod = load("aim-tg-send")
        proxies = [h for h in mod.OPENER.handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertTrue(proxies and proxies[0].proxies.get("https"))

    def test_send_uses_that_opener_by_default(self):
        from unittest import mock
        with mock.patch.dict(os.environ, BOGUS_PROXY):  # an opener bound too early fails fast, never reaches Telegram
            mod = load("aim-tg-send")
        net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
        mod.OPENER = type("O", (), {"open": staticmethod(net)})()
        err = io.StringIO()
        with mock.patch.dict(os.environ, BOGUS_PROXY):  # and at call time: a default urlopen fails fast as well
            rc = mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, env_path=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(len(net.calls), 1)

    def test_a_config_file_readable_by_others_still_sends_with_a_warning(self):
        for mode in EACH_GROUP_OTHER_BIT:  # guardrail 1
            with self.subTest(mode=oct(mode)):
                self.env.chmod(mode)
                net = Net({"/sendMessage": [{"ok": True, "result": {}}]})
                rc, err = self.send(net)
                self.assertEqual(rc, 0)
                self.assertEqual(len(net.calls), 1)
                self.assertTrue(err.startswith("warning:"), err)
                self.assertIn(str(self.env), err)
                self.assertIn("chmod 600", err)
                self.assertNotIn(TOKEN.split(":")[1], err)
                self.assertEqual(len(err.strip().splitlines()), 1)


class TelegramMalformedTest(unittest.TestCase):
    """Hard review 1: http.client.InvalidURL quotes the URL (the token); it must never reach stderr."""

    def setUp(self):
        self.mod = load("aim-tg-send")
        self.env = temp_dir(self) / "telegram.env"

    def test_an_invalid_url_error_never_shows_the_token(self):
        self.env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=42\n")
        for exc in (http.client.InvalidURL(f"URL can't contain control characters. '/bot{TOKEN}/x'"),
                    http.client.HTTPException(f"/bot{TOKEN}"), RuntimeError(f"/bot{TOKEN}")):
            with self.subTest(exc=type(exc).__name__):
                err = io.StringIO()
                rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=Net({"/sendMessage": [exc]}),
                                   env_path=self.env)
                self.assertEqual(rc, 1)
                self.assertNotIn(TOKEN.split(":")[1], err.getvalue())

    def test_a_token_with_a_space_or_control_character_is_refused_before_any_call(self):
        for bad in (TOKEN + " # monitor bot", TOKEN[:20] + "\x1b[D" + TOKEN[20:], "notatoken"):
            with self.subTest(bad=bad):
                self.env.write_text(f"TELEGRAM_BOT_TOKEN={bad}\nTELEGRAM_CHAT_ID=42\n")
                net, err = Net({}), io.StringIO()
                rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=net, env_path=self.env)
                self.assertEqual(rc, 1)
                self.assertEqual(net.calls, [])
                self.assertIn("TELEGRAM_BOT_TOKEN", err.getvalue())
                self.assertNotIn(TOKEN[5:25], err.getvalue())


class TelegramSetupTest(unittest.TestCase):
    def setUp(self):
        self.mod = load("aim-tg-send")
        self.env = temp_dir(self) / "cfg" / "telegram.env"
        self.me = {"ok": True, "result": {"username": "aim_bot"}}
        self.group = {"update_id": 1, "message": {"message_thread_id": 7, "is_topic_message": True,
                                                  "chat": {"id": -100123, "type": "supergroup", "title": "Ops",
                                                           "is_forum": True}}}
        self.private = {"update_id": 2, "message": {"chat": {"id": 555, "type": "private", "username": "me"}}}

    def setup(self, net, tokens=(TOKEN,), answers=("", "1"), interrupt=False):
        tokens, answers = list(tokens), list(answers)
        out, err = io.StringIO(), io.StringIO()

        def getpass_fn(prompt=""):
            if not tokens:
                raise EOFError
            return tokens.pop(0)

        def input_fn(prompt=""):
            out.write(prompt)
            if not answers:
                raise KeyboardInterrupt if interrupt else EOFError
            return answers.pop(0)
        rc = self.mod.main(["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err, urlopen=net,
                           env_path=self.env, getpass_fn=getpass_fn, input_fn=input_fn)
        return rc, out.getvalue() + err.getvalue()

    def stored(self):
        return dict(line.split("=", 1) for line in self.env.read_text().splitlines() if "=" in line)

    def test_happy_path_stores_token_chat_and_topic_privately_and_sends_a_test(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group, self.group]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net)
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored(), {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "-100123",
                                         "TELEGRAM_THREAD_ID": "7"})
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)
        self.assertEqual(sum(c["url"].endswith("/sendMessage") for c in net.calls), 1)
        self.assertEqual(form([c for c in net.calls if c["url"].endswith("/sendMessage")][0])["chat_id"],
                         "-100123")
        self.assertIn("sent", text)
        self.assertIn("Ops", text)
        self.assertIn(f"AIM_SEND={SENDERS / 'aim-tg-send'}", text)
        self.assertIn(self.mod.service_line(str(SENDERS / "aim-tg-send")), text.splitlines())
        self.assertNotIn(TOKEN, text)

    def test_the_service_line_reads_back_as_the_exact_path(self):
        """AIM-20 O1: quoted for systemd, so a space, %, \\ or " in the path survives."""
        for path in ("/home/u/aim/senders/aim-tg-send", "/home/u/my code/senders/aim-tg-send",
                     '/home/u/50% "odd"\\dir/aim-tg-send', "/home/u/new\nline\tand\x01\x7f/aim-tg-send"):
            with self.subTest(path=path):
                line = self.mod.service_line(path)
                self.assertNotIn("\x7f", line)
                self.assertEqual(systemd_value(line), "AIM_SEND=" + path)

    def test_a_chat_choice_must_be_ascii_digits_in_range(self):
        """AIM-20 O5: '²'.isdigit() is true but int('²') raises."""
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group, self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, answers=("", "²", "١", "1.0", " ", "3", "0", "9" * 5000, "2"))
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "555")

    def test_a_rejected_token_is_asked_again_and_never_stored(self):
        bad = "111:wrongwrongwrongwrongwrongwrongwrong"
        net = Net({"/getMe": [http_error(401, "Unauthorized"), self.me],
                   "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, tokens=(bad, TOKEN))
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_BOT_TOKEN"], TOKEN)
        self.assertNotIn(bad, self.env.read_text())
        self.assertIn("401", text)

    def test_a_token_typed_with_control_characters_is_asked_again_without_a_call(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, tokens=(TOKEN[:10] + "\x1b[D" + TOKEN[10:], TOKEN))
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_BOT_TOKEN"], TOKEN)
        self.assertFalse(any("\x1b" in c["url"] for c in net.calls))
        self.assertNotIn(TOKEN[12:30], text)

    def test_offline_says_network_and_asks_again(self):
        net = Net({"/getMe": [urllib.error.URLError("Temporary failure in name resolution"), self.me],
                   "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, tokens=(TOKEN, TOKEN))
        self.assertEqual(rc, 0)
        self.assertIn("network", text.lower())

    def test_an_unreadable_config_file_stops_without_a_traceback_or_change(self):
        self.env.parent.mkdir(parents=True)
        self.env.write_bytes(b"\xff\xfeTELEGRAM_CHAT_ID=1\n")
        net = Net({"/getMe": [self.me]})
        rc, text = self.setup(net)
        self.assertEqual(rc, 1)
        self.assertIn(str(self.env), text)
        self.assertEqual(self.env.read_bytes(), b"\xff\xfeTELEGRAM_CHAT_ID=1\n")

    def test_quitting_at_the_token_prompt_stores_nothing(self):
        net = Net({"/getMe": [http_error(401, "Unauthorized")]})
        rc, _ = self.setup(net, tokens=("111:wrongwrongwrongwrongwrongwrongwrong",))
        self.assertEqual(rc, 1)
        self.assertFalse(self.env.exists())

    def test_no_chat_yet_asks_again_on_enter(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": []},
                                                        {"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, answers=("", "", "1"))
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "555")
        self.assertIn("/start", text)

    def test_bot_read_by_another_program_stops_with_advice(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [http_error(409, "Conflict: terminated by other getUpdates")]})
        rc, text = self.setup(net)
        self.assertEqual(rc, 1)
        self.assertIn("409", text)
        self.assertIn("another program", text.lower())
        self.assertNotIn("TELEGRAM_CHAT_ID", self.env.read_text())
        self.assertNotIn(TOKEN, text)

    def test_private_chat_drops_an_old_topic_and_keeps_other_keys(self):
        self.env.parent.mkdir(parents=True)
        self.env.write_text("OTHER=1\nTELEGRAM_THREAD_ID=9\n")
        self.env.chmod(0o644)  # made by hand, readable by others
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, _ = self.setup(net)
        self.assertEqual(rc, 0)
        st = self.stored()
        self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600)
        self.assertEqual(st.get("OTHER"), "1")
        self.assertNotIn("TELEGRAM_THREAD_ID", st)
        self.assertNotIn("message_thread_id", form([c for c in net.calls if c["url"].endswith("/sendMessage")][0]))

    def test_a_reply_thread_in_a_group_without_topics_is_not_a_topic(self):
        reply = {"update_id": 3, "message": {"message_thread_id": 99,
                                             "chat": {"id": -100777, "type": "supergroup", "title": "Plain"}}}
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [reply]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, _ = self.setup(net)
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "-100777")
        self.assertNotIn("TELEGRAM_THREAD_ID", self.stored())

    def test_ctrl_c_at_the_token_prompt_exits_1_and_stores_nothing(self):
        out, err = io.StringIO(), io.StringIO()

        def getpass_fn(prompt=""):
            raise KeyboardInterrupt
        rc = self.mod.main(["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err, urlopen=Net({}),
                           env_path=self.env, getpass_fn=getpass_fn, input_fn=lambda p="": "")
        self.assertEqual(rc, 1)
        self.assertFalse(self.env.exists())

    def test_ctrl_c_exits_1(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group]}]})
        rc, _ = self.setup(net, answers=("",), interrupt=True)
        self.assertEqual(rc, 1)

    def test_a_failed_test_message_exits_1_with_the_chat_stored(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group]}],
                   "/sendMessage": [http_error(403, "Forbidden: bot was kicked from the supergroup chat")]})
        rc, text = self.setup(net)
        self.assertEqual(rc, 1)
        self.assertIn("kicked", text)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "-100123")
        self.assertNotIn(TOKEN, text)

    def test_a_test_message_telegram_refuses_is_not_reported_sent(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group]}],
                   "/sendMessage": [{"ok": False, "description": "Bad Request: chat not found"}]})
        rc, text = self.setup(net)
        self.assertEqual(rc, 1)
        self.assertIn("chat not found", text)
        self.assertNotIn("sent (to", text)
        self.assertNotIn("AIM_SEND", text)

    def test_choice_0_is_not_the_last_chat(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group, self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, _ = self.setup(net, answers=("", "0", "1"))  # chats[0 - 1] would be the last chat (555)
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "-100123")

    def test_choosing_among_several_chats(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group, self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, _ = self.setup(net, answers=("", "9", "2"))  # 9 is out of range: asked again
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "555")

    def test_quitting_at_the_chat_prompt_exits_1_and_keeps_the_checked_token(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group]}]})
        rc, _ = self.setup(net, answers=("",))
        self.assertEqual(rc, 1)
        self.assertEqual(self.stored(), {"TELEGRAM_BOT_TOKEN": TOKEN})


class WebhookTest(unittest.TestCase):
    def setUp(self):
        self.mod = load("aim-webhook-send")
        self.env = temp_dir(self) / "webhook.env"

    def send(self, text, net, **kv):
        self.env.write_text("".join(f"{k}={v}\n" for k, v in kv.items()))
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO(text), stderr=err, urlopen=net, env_path=self.env)
        return rc, err.getvalue()

    def ok(self, body=b"ok"):
        return Net({"": [body]})  # Slack answers "ok"; Discord 204 with no body

    def test_text_is_the_default_format(self):
        net = self.ok()
        rc, _ = self.send("alert ⚠ naïve", net, WEBHOOK_URL=HOOK)
        self.assertEqual(rc, 0)
        self.assertEqual(net.calls[0]["url"], HOOK)
        self.assertEqual(net.calls[0]["body"], "alert ⚠ naïve".encode())
        self.assertTrue(net.calls[0]["headers"]["content-type"].startswith("text/plain"))
        self.assertLessEqual(net.calls[0]["timeout"] or 999, 30)

    def test_slack_and_discord_bodies(self):
        net = self.ok()
        self.send("hi", net, WEBHOOK_URL=HOOK, WEBHOOK_FORMAT="slack")
        self.assertEqual(json.loads(net.calls[0]["body"]), {"text": "hi"})
        self.assertTrue(net.calls[0]["headers"]["content-type"].startswith("application/json"))
        net = self.ok(b"")
        self.send("z" * 3000, net, WEBHOOK_URL=HOOK, WEBHOOK_FORMAT="discord")
        content = json.loads(net.calls[0]["body"])["content"]
        self.assertLessEqual(len(content), 2000)
        self.assertTrue(content.endswith("…"))

    def test_plain_http_only_to_this_machine(self):
        for url in ("http://localhost:8080/x", "http://127.0.0.1/x", "http://[::1]:9/x"):
            with self.subTest(url=url):
                self.assertEqual(self.send("hi", self.ok(), WEBHOOK_URL=url)[0], 0)
        for url in ("http://example.com/s3cret", "ftp://example.com/s3cret", "file:///etc/s3cret", "s3cret",
                    "http://localhost.evil.com/s3cret", "http://127.0.0.1.evil.com/s3cret",
                    "http://evil.com/localhost/s3cret", "http://localhost@evil.com/s3cret"):
            with self.subTest(url=url):
                net = self.ok()
                rc, err = self.send("hi", net, WEBHOOK_URL=url)
                self.assertEqual(rc, 1)
                self.assertEqual(net.calls, [])
                self.assertNotIn("s3cret", err)

    def test_refusal_or_unreachable_never_shows_the_url(self):
        for exc, part in ((http_error(500, url=HOOK), "HTTP 500"), (urllib.error.URLError(HOOK), "URLError")):
            with self.subTest(part=part):
                rc, err = self.send("hi", Net({"": [exc]}), WEBHOOK_URL=HOOK)
                self.assertEqual(rc, 1)
                self.assertIn(part, err)
                self.assertNotIn("s3cretpart", err)

    def test_an_invalid_url_error_never_shows_the_url(self):
        for exc in (http.client.InvalidURL(f"URL can't contain control characters. {HOOK!r}"),
                    http.client.HTTPException(HOOK), RuntimeError(HOOK)):
            with self.subTest(exc=type(exc).__name__):
                rc, err = self.send("hi", Net({"": [exc]}), WEBHOOK_URL=HOOK)
                self.assertEqual(rc, 1)
                self.assertNotIn("s3cretpart", err)

    def test_a_url_with_a_user_or_password_is_refused(self):
        net = self.ok()
        rc, err = self.send("hi", net, WEBHOOK_URL="https://user:SECRETPASS@hooks.example.com/x")
        self.assertEqual(rc, 1)
        self.assertEqual(net.calls, [])
        self.assertNotIn("SECRETPASS", err)

    def test_a_redirect_is_not_followed_and_not_reported_as_sent(self):
        from unittest import mock
        for code in REDIRECTS:
            with self.subTest(code=code):
                url, seen = local_server(self, status=code, location="/landing")
                self.env.write_text(f"WEBHOOK_URL={url}/hook\n")
                self.env.chmod(0o600)
                err = io.StringIO()
                with mock.patch.dict(os.environ, BOGUS_PROXY):  # AIM-20 O8: holds whatever proxy is configured
                    rc = load("aim-webhook-send").main(["-"], stdin=io.StringIO("hi"), stderr=err,
                                                       env_path=self.env)  # the real urlopen
                self.assertEqual(rc, 1)
                self.assertIn(str(code), err.getvalue())
                self.assertEqual(seen, [("POST", "/hook", b"hi")])

    def test_a_config_file_readable_by_others_still_sends_with_a_warning(self):
        """AIM-20 O6."""
        self.env.write_text(f"WEBHOOK_URL={HOOK}\n")
        for mode in EACH_GROUP_OTHER_BIT:  # guardrail 1
            with self.subTest(mode=oct(mode)):
                net = self.ok()
                self.env.chmod(mode)
                err = io.StringIO()
                rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=net, env_path=self.env)
                self.assertEqual(rc, 0)
                self.assertEqual(len(net.calls), 1)
                self.assertTrue(err.getvalue().startswith("warning:"))
                self.assertIn(str(self.env), err.getvalue())
                self.assertIn("chmod 600", err.getvalue())
                self.assertNotIn("s3cretpart", err.getvalue())
                self.assertEqual(len(err.getvalue().strip().splitlines()), 1)
        self.env.chmod(0o600)
        err = io.StringIO()
        self.assertEqual(self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=self.ok(),
                                       env_path=self.env), 0)
        self.assertEqual(err.getvalue(), "")

    def test_a_warning_never_blocks_a_webhook_send_even_when_stderr_fails(self):
        class Full(io.StringIO):
            def write(self, s):
                raise OSError(28, "No space left on device")
        self.env.write_text(f"WEBHOOK_URL={HOOK}\n")
        self.env.chmod(0o644)
        net = self.ok()
        rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=Full(), urlopen=net, env_path=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(len(net.calls), 1)

    def test_a_linked_config_is_judged_by_the_file_it_points_to(self):
        real = temp_dir(self) / "webhook.env"
        real.write_text(f"WEBHOOK_URL={HOOK}\n")
        real.chmod(0o600)
        if self.env.exists() or self.env.is_symlink():
            self.env.unlink()
        os.symlink(real, self.env)
        err = io.StringIO()
        self.assertEqual(self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=self.ok(),
                                       env_path=self.env), 0)
        self.assertEqual(err.getvalue(), "")
        real.chmod(0o644)
        err = io.StringIO()
        self.assertEqual(self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=self.ok(),
                                       env_path=self.env), 0)
        self.assertTrue(err.getvalue().startswith("warning:"))

    def test_a_closed_stderr_never_moves_the_warning_to_stdout(self):
        import contextlib
        self.env.write_text(f"WEBHOOK_URL={HOOK}\n")
        self.env.chmod(0o644)
        net = self.ok()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=None, urlopen=net, env_path=self.env)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(len(net.calls), 1)

    def test_an_open_file_warns_even_when_the_url_is_missing(self):
        self.env.write_text("FORMAT=text\n")
        self.env.chmod(0o644)
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=self.ok(), env_path=self.env)
        self.assertEqual(rc, 1)
        self.assertTrue(err.getvalue().startswith("warning:"), err.getvalue())
        self.assertIn("WEBHOOK_URL", err.getvalue())

    def test_every_local_host_spelling_skips_the_proxy_through_main(self):
        import socket
        from unittest import mock
        url, seen = local_server(self)
        port = url.rsplit(":", 1)[1]
        hosts = ["localhost", "LOCALHOST", "127.0.0.1"]
        try:  # [::1] only where the loopback has IPv6
            class V6(http.server.HTTPServer):
                address_family = socket.AF_INET6

            class H(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    seen.append(("POST", self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
                    self.send_response(200)
                    self.end_headers()

                def log_message(self, *a):
                    pass
            srv6 = V6(("::1", 0), H)
            threading.Thread(target=srv6.serve_forever, daemon=True).start()
            self.addCleanup(srv6.server_close)
            self.addCleanup(srv6.shutdown)
            v6 = f"http://[::1]:{srv6.server_address[1]}/hook"
        except OSError:
            v6 = None
        targets = [f"http://{h}:{port}/hook" for h in hosts] + ([v6] if v6 else [])
        for target in targets:
            with self.subTest(url=target):
                self.env.write_text(f"WEBHOOK_URL={target}\n")
                self.env.chmod(0o600)
                err = io.StringIO()
                with mock.patch.dict(os.environ, BOGUS_PROXY):
                    rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, env_path=self.env)
                self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(len(seen), len(targets))

    def test_a_remote_webhook_goes_through_the_configured_proxy(self):
        """Through main: a local proxy records the CONNECT for the remote host, then refuses it (not sent)."""
        from unittest import mock
        seen = []

        class Proxy(http.server.BaseHTTPRequestHandler):
            def do_CONNECT(self):
                seen.append(self.path)
                self.send_response(502)
                self.end_headers()

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        proxy = f"http://127.0.0.1:{srv.server_address[1]}"
        self.env.write_text("WEBHOOK_URL=https://hooks.example.invalid/services/x\n")  # .invalid never resolves
        self.env.chmod(0o600)
        err = io.StringIO()
        with mock.patch.dict(os.environ, dict(NO_PROXY_ENV, https_proxy=proxy, HTTPS_PROXY=proxy, no_proxy="",
                                              NO_PROXY="")):
            rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, env_path=self.env)
        self.assertEqual(rc, 1)
        self.assertEqual(seen, ["hooks.example.invalid:443"])

    def test_a_local_webhook_skips_a_configured_proxy(self):
        """AIM-20 O8: a bogus proxy in the environment; the local server still gets the POST."""
        from unittest import mock
        url, seen = local_server(self)
        self.env.write_text(f"WEBHOOK_URL={url}/hook\n")
        self.env.chmod(0o600)
        err = io.StringIO()
        with mock.patch.dict(os.environ, BOGUS_PROXY):  # loaded inside, as a service started with a proxy would be
            rc = load("aim-webhook-send").main(["-"], stdin=io.StringIO("hi"), stderr=err, env_path=self.env)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(seen, [("POST", "/hook", b"hi")])

    def test_a_remote_webhook_keeps_the_proxy_and_never_follows_redirects(self):
        from unittest import mock
        with mock.patch.dict(os.environ, BOGUS_PROXY):
            remote = self.mod.opener_for("https://hooks.example.com/x")
            locals_ = [self.mod.opener_for(u) for u in ("http://127.0.0.1:8080/x", "http://localhost/x",
                                                       "http://LOCALHOST:9/x", "http://[::1]:8080/x")]
        proxies = [h for h in remote.handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertTrue(proxies and proxies[0].proxies.get("https"))
        for local in locals_:
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in local.handlers))
        for opener in [remote] + locals_:
            self.assertTrue(any(isinstance(h, self.mod.NoRedirect) for h in opener.handlers))

    def test_missing_url_unknown_format_or_file(self):
        rc, err = self.send("hi", self.ok())
        self.assertEqual(rc, 1)
        self.assertIn("WEBHOOK_URL", err)
        rc, err = self.send("hi", self.ok(), WEBHOOK_URL=HOOK, WEBHOOK_FORMAT="teams")
        self.assertEqual(rc, 1)
        self.assertIn("WEBHOOK_FORMAT", err)
        self.env.unlink()
        err = io.StringIO()
        self.assertEqual(self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=self.ok(),
                                       env_path=self.env), 1)

    def test_empty_text_sends_nothing(self):
        net = self.ok()
        rc, _ = self.send("\n", net, WEBHOOK_URL=HOOK)
        self.assertEqual(rc, 1)
        self.assertEqual(net.calls, [])



# --- AIM-21 -------------------------------------------------------------------------------------------------------

class TelegramErrorTextTest(unittest.TestCase):
    """AIM-21 O1: no chat id in an error line; O2: the description is one escaped, printable line."""

    def setUp(self):
        self.mod = load("aim-tg-send")

    def send(self, chat_id, answer):
        env = temp_dir(self) / "telegram.env"
        env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID={chat_id}\n")
        env.chmod(0o600)
        err = io.StringIO()
        rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, urlopen=Net({"/sendMessage": [answer]}),
                           env_path=env)
        return rc, err.getvalue()

    @staticmethod
    def answers(description):
        """The two paths a description comes back on: an HTTP error, and HTTP 200 without "ok": true."""
        return {"http error": http_error(403, description), "200 without ok": {"ok": False, "description": description}}

    def test_every_form_of_the_chat_id_is_hidden(self):
        cases = {"-1001234567890": ("-1001234567890", "1001234567890", "1234567890"),
                 "123456789": ("123456789",),
                 "-987654321": ("-987654321", "987654321")}
        for chat_id, forms in cases.items():
            for form_ in forms:
                for path, answer in self.answers(f"Forbidden: bot is not a member of chat {form_} now").items():
                    with self.subTest(chat_id=chat_id, form=form_, path=path):
                        rc, err = self.send(chat_id, answer)
                        self.assertEqual(rc, 1)
                        self.assertIn("bot is not a member of chat <chat id> now", err)
                        for f in forms:
                            self.assertNotIn(f.lstrip("-")[-5:] + " now", err)
                        self.assertNotIn(chat_id.lstrip("-")[-9:], err)

    def test_a_channel_username_as_chat_id_is_hidden_in_any_case(self):
        for said in ("@mychannel", "@MyChannel", "mychannel"):
            for path, answer in self.answers(f"Bad Request: user {said} not found").items():
                with self.subTest(said=said, path=path):
                    rc, err = self.send("@mychannel", answer)
                    self.assertIn("user <chat id> not found", err)
                    self.assertNotIn("channel", err.lower())

    def test_five_digits_is_the_edge_for_each_form(self):
        for path, answer in self.answers("Bad Request: chat 12345 not found").items():
            with self.subTest(form="5 digits", path=path):
                rc, err = self.send("12345", answer)
                self.assertIn("chat <chat id> not found", err)
        for path, answer in self.answers("Bad Request: chat 1234 not found").items():
            with self.subTest(form="4 digits left after -100", path=path):
                rc, err = self.send("-1001234", answer)
                self.assertIn("chat 1234 not found", err)
        for path, answer in self.answers("Bad Request: chat 1001234 not found").items():
            with self.subTest(form="7 digits without the sign", path=path):
                rc, err = self.send("-1001234", answer)
                self.assertIn("chat <chat id> not found", err)

    def test_a_short_chat_id_and_the_http_code_are_left_as_they_are(self):
        for path, answer in self.answers("Bad Request: chat 4242 not found").items():
            with self.subTest(path=path):
                rc, err = self.send("4242", answer)
                self.assertEqual(rc, 1)
                self.assertIn("chat 4242 not found", err)
        rc, err = self.send("400", http_error(400, "Bad Request: chat 400 not found"))
        self.assertIn("HTTP 400", err)
        self.assertIn("chat 400 not found", err)

    def test_the_token_is_still_hidden_beside_the_chat_id(self):
        for path, answer in self.answers(f"key {TOKEN.split(':')[1]} chat 123456789").items():
            with self.subTest(path=path):
                rc, err = self.send("123456789", answer)
                self.assertNotIn(TOKEN.split(":")[1], err)
                self.assertNotIn("123456789", err)

    def test_the_description_is_one_printable_line_with_escapes(self):
        raw = "first\nsecond\r\x1b[31mred\x1b[0m\u2028sep\tTab back\\slash Lỗi 🚫"
        for path, answer in self.answers(raw).items():
            with self.subTest(path=path):
                rc, err = self.send("123456789", answer)
                self.assertEqual(rc, 1)
                lines = err.splitlines()
                self.assertEqual(len(lines), 1, repr(err))
                line = lines[0]
                self.assertTrue(all(c.isprintable() for c in line), repr(line))
                self.assertIn("first\\nsecond\\r\\x1b[31mred\\x1b[0m\\u2028sep\\tTab back\\\\slash Lỗi 🚫", line)

    def test_a_backslash_n_and_a_newline_read_differently(self):
        _, typed = self.send("123456789", {"ok": False, "description": "a\\nb"})
        _, newline = self.send("123456789", {"ok": False, "description": "a\nb"})
        self.assertIn("a\\\\nb", typed)
        self.assertIn("a\\nb", newline)
        self.assertNotEqual(typed, newline)


class TelegramSetupEdgesTest(unittest.TestCase):
    """AIM-21 O4 (setup's 200 without ok, `+1`) and O5 (setup output that cannot be printed)."""
    setUp = TelegramSetupTest.setUp
    setup = TelegramSetupTest.setup
    stored = TelegramSetupTest.stored

    def test_a_token_check_answered_200_without_ok_asks_again_with_the_token_advice(self):
        net = Net({"/getMe": [{"ok": False}, self.me], "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, tokens=(TOKEN, TOKEN))
        self.assertEqual(rc, 0)
        self.assertIn("telegram answered without ok. Check the token", text)
        self.assertNotIn("cannot reach Telegram", text)

    def test_plus_one_and_more_than_six_digits_are_refused_as_a_chat_choice(self):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.group, self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        rc, text = self.setup(net, answers=("", "+1", "0000001", "+2", "2"))
        self.assertEqual(rc, 0)
        self.assertEqual(text.count("Type one of the numbers above."), 3)
        self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "555")

    def _setup_with_stdout(self, stdout):
        net = Net({"/getMe": [self.me], "/getUpdates": [{"ok": True, "result": [self.private]}],
                   "/sendMessage": [{"ok": True, "result": {}}]})
        answers = ["", "1"]
        err = io.StringIO()
        rc = self.mod.main(["--setup"], stdin=io.StringIO(""), stdout=stdout, stderr=err, urlopen=net,
                           env_path=self.env, getpass_fn=lambda prompt="": TOKEN,
                           input_fn=lambda prompt="": answers.pop(0))
        return rc, err.getvalue()

    def test_setup_output_that_cannot_be_printed_exits_1_and_says_the_chat_is_stored(self):
        class Full(io.StringIO):
            def write(self, s):
                raise OSError(28, "No space left on device")

        class FullAtFlush(io.StringIO):
            def flush(self):
                raise OSError(28, "No space left on device")
        for label, stdout in (("full", Full()), ("full at flush", FullAtFlush()), ("closed", None)):
            with self.subTest(stdout=label):
                rc, err = self._setup_with_stdout(stdout)
                self.assertEqual(rc, 1, err)
                last = err.strip().splitlines()[-1]
                self.assertTrue(last.startswith("cannot print the setup output ("), last)
                self.assertIn(f"the chat is stored in {self.env}: read it or run --setup again", last)
                self.assertEqual(self.stored()["TELEGRAM_CHAT_ID"], "555")
                self.assertNotIn(TOKEN, err)

    def test_setup_on_a_working_stdout_still_exits_0_quietly_on_stderr(self):
        out = io.StringIO()
        rc, err = self._setup_with_stdout(out)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("sent (to me)", out.getvalue())


TG_SETUP_RUNNER = r"""
import builtins, getpass, importlib.util, io, json, sys
from importlib.machinery import SourceFileLoader
answers = ["", "1"]
token = sys.argv[2]
getpass.getpass = lambda prompt="": token
builtins.input = lambda prompt="": answers.pop(0)
loader = SourceFileLoader("aim_tg_send", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)


class Reply(io.BytesIO):
    status = 200


class Opener:
    def open(self, req, timeout=None):
        method = req.full_url.rsplit("/", 1)[1]
        result = {"getMe": {"username": "aim_bot"},
                  "getUpdates": [{"update_id": 1, "message": {"chat": {"id": 555, "type": "private",
                                                                       "username": "me"}}}]}.get(method, {})
        return Reply(json.dumps({"ok": True, "result": result}).encode())
m.OPENER = Opener()
sys.argv = [sys.argv[1], "--setup"]
sys.exit(m.run_as_program())
"""


TG_SETUP_REAL_INPUT = TG_SETUP_RUNNER.replace('builtins.input = lambda prompt="": answers.pop(0)\n', "")
assert TG_SETUP_REAL_INPUT != TG_SETUP_RUNNER


class SetupRealInputTest(unittest.TestCase):
    """AIM-21 O5: with the real input(), a prompt that cannot be shown (stdout closed) or answered (stdin closed)
    stops setup before the chat is stored: exit 1, one line naming the cause, never the token."""

    def test_a_prompt_that_cannot_be_shown_or_answered(self):
        import shlex
        import sys
        for label, redirect, stdin in (("stdout closed", ">&-", "\n1\n"), ("stdin closed", "<&-", None),
                                       ("both open", "", "\n1\n")):
            with self.subTest(case=label):
                home = temp_dir(self)
                runner = home / "run_setup.py"
                runner.write_text(TG_SETUP_REAL_INPUT)
                cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
                env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **BOGUS_PROXY)
                line = "exec " + " ".join(shlex.quote(c) for c in cmd) + " " + redirect
                p = subprocess.run(["/bin/sh", "-c", line], input=stdin, capture_output=True, text=True, env=env,
                                   timeout=60)
                self.assertNotIn("Traceback", p.stderr)
                self.assertNotIn(TOKEN.split(":")[1], p.stderr + p.stdout)
                stored = (home / ".config" / "agent-io-monitor" / "telegram.env").read_text()
                if label == "both open":
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertIn("TELEGRAM_CHAT_ID=555", stored)
                    continue
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertNotIn("TELEGRAM_CHAT_ID", stored)  # the token was checked and kept; no chat yet
                self.assertEqual(p.stderr.strip().splitlines()[-1],
                                 "cannot ask (RuntimeError): run aim-tg-send --setup again in a terminal")
                self.assertNotIn("\n\ncannot ask", "\n" + p.stderr)  # no blank line: input() prompts on stdout


class SetupOutputAsProgramTest(unittest.TestCase):
    """AIM-21 O5: `--setup` run as a program with stdout on a full disk or closed exits 1 and says why."""

    def test_setup_without_a_usable_stdout(self):
        import shlex
        import sys
        for label, redirect in (("full", ">/dev/full"), ("closed", ">&-"), ("open", "")):
            if label == "full" and not os.path.exists("/dev/full"):
                continue
            with self.subTest(stdout=label):
                home = temp_dir(self)
                runner = home / "run_setup.py"
                runner.write_text(TG_SETUP_RUNNER)
                cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
                env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **BOGUS_PROXY)
                line = "exec " + " ".join(shlex.quote(c) for c in cmd) + " " + redirect
                p = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, env=env, timeout=60)
                self.assertNotIn("Traceback", p.stderr)
                self.assertNotIn(TOKEN.split(":")[1], p.stderr + p.stdout)
                stored = home / ".config" / "agent-io-monitor" / "telegram.env"
                self.assertIn("TELEGRAM_CHAT_ID=555", stored.read_text())
                if label == "open":
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertIn("sent (to me)", p.stdout)
                else:
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertIn("cannot print the setup output (", p.stderr.strip().splitlines()[-1])


class StdinAsProgramTest(unittest.TestCase):
    """AIM-21 O4: the catch-all reached with stdin closed; a folder as stdin stops Python itself, exit 1."""

    def test_closed_or_folder_stdin_is_one_line_exit_1(self):
        import re
        import shlex
        import sys
        for name in NAMES:
            for label, redirect in (("closed", "<&-"), ("folder", "<{home}")):
                with self.subTest(sender=name, stdin=label):
                    home = temp_dir(self)
                    env = {"HOME": str(home), "PATH": str(home), "LANG": "C.UTF-8"}
                    line = (f"exec {shlex.quote(sys.executable)} {shlex.quote(str(SENDERS / name))} - "
                            + redirect.format(home=shlex.quote(str(home))))
                    p = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, env=env, timeout=30)
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertNotIn("Traceback", p.stderr)
                    self.assertEqual(p.stdout, "")
                    if label == "folder":  # Python stops before the sender runs ("<stdin> is a directory")
                        continue
                    lines = p.stderr.strip().splitlines()
                    self.assertEqual(len(lines), 1, p.stderr)
                    self.assertRegex(lines[0], rf"^{re.escape(name)} failed: [A-Za-z]+Error$")


def make_tls_files(test, folder):
    """A throwaway CA and a certificate for api.telegram.org signed by it, made with the openssl command."""
    import shutil
    if not shutil.which("openssl"):
        test.skipTest("no openssl command")
    ext = folder / "srv.ext"
    ext.write_text("subjectAltName=DNS:api.telegram.org\nbasicConstraints=critical,CA:FALSE\n"
                   "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
                   "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    steps = [
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
         "-days", "2", "-subj", "/CN=aim test ca", "-addext", "basicConstraints=critical,CA:TRUE",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign"],
        ["openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", "srv.key", "-out", "srv.csr",
         "-subj", "/CN=api.telegram.org"],
        ["openssl", "x509", "-req", "-in", "srv.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
         "-out", "srv.pem", "-days", "2", "-extfile", str(ext)],
    ]
    for cmd in steps:
        subprocess.run(cmd, cwd=folder, check=True, capture_output=True, timeout=60)
    return folder / "ca.pem", folder / "srv.pem", folder / "srv.key"


def fake_telegram_proxy(test, cert, key):
    """An HTTP proxy on 127.0.0.1 that answers CONNECT itself: it plays api.telegram.org over TLS and says ok."""
    import socket
    import socketserver
    import ssl
    seen = []
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)

    def read_head(f):
        lines = []
        while True:
            line = f.readline()
            if line in (b"\r\n", b"\n", b""):
                return lines
            lines.append(line.decode("latin-1").rstrip("\r\n"))

    class H(socketserver.BaseRequestHandler):
        def handle(self):
            f = self.request.makefile("rb")
            head = read_head(f)
            seen.append(("proxy", head[0] if head else ""))
            if not head or not head[0].startswith("CONNECT "):
                self.request.sendall(b"HTTP/1.1 405 no\r\nContent-Length: 0\r\n\r\n")
                return
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            f.close()
            tls = ctx.wrap_socket(self.request, server_side=True)
            tf = tls.makefile("rb")
            req = read_head(tf)
            length = next((int(h.split(":", 1)[1]) for h in req if h.lower().startswith("content-length:")), 0)
            body = tf.read(length)
            seen.append(("tls", req[0] if req else "", body))
            answer = json.dumps({"ok": True, "result": {"message_id": 1}}).encode()
            tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                        + f"Content-Length: {len(answer)}\r\n\r\n".encode() + answer)
            tls.close()

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    del socket
    return f"http://127.0.0.1:{srv.server_address[1]}", seen


class TelegramRealPathTest(unittest.TestCase):
    """AIM-21 O4: the Telegram sender as a program, nothing of its own replaced, sends through an HTTPS proxy."""

    def test_sent_through_a_configured_https_proxy(self):
        import ssl
        import sys
        if ssl.OPENSSL_VERSION.startswith("LibreSSL"):  # the macOS system python 3.9 (LibreSSL 2.8.3)
            self.skipTest("this LibreSSL ignores SSL_CERT_FILE, so the test's own CA cannot be trusted")
        home = temp_dir(self)
        tls = home / "tls"
        tls.mkdir()
        ca, cert, key = make_tls_files(self, tls)
        proxy, seen = fake_telegram_proxy(self, cert, key)
        cfg = home / ".config" / "agent-io-monitor"
        cfg.mkdir(parents=True)
        (cfg / "telegram.env").write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_CHAT_ID=424242\n")
        (cfg / "telegram.env").chmod(0o600)
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "https_proxy": proxy,
               "HTTPS_PROXY": proxy, "no_proxy": "", "NO_PROXY": "", "SSL_CERT_FILE": str(ca),
               "SSL_CERT_DIR": str(tls)}
        p = subprocess.run([sys.executable, str(SENDERS / "aim-tg-send"), "-"], input="disk alert", text=True,
                           capture_output=True, env=env, timeout=60)
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
        # Python 3.9 opens the tunnel with HTTP/1.0, later versions with HTTP/1.1.
        self.assertEqual(seen[0][0], "proxy")
        self.assertIn(seen[0][1], ("CONNECT api.telegram.org:443 HTTP/1.0", "CONNECT api.telegram.org:443 HTTP/1.1"))
        kind, request_line, body = seen[1]
        self.assertEqual(request_line, f"POST /bot{TOKEN}/sendMessage HTTP/1.1")
        fields = dict(urllib.parse.parse_qsl(body.decode()))
        self.assertEqual((fields["chat_id"], fields["text"]), ("424242", "disk alert"))


class WebhookLoopbackTest(unittest.TestCase):
    """AIM-21 O3: every spelling of this machine is local (plain http allowed, no proxy); look-alikes stay remote."""
    LOCAL = ("localhost", "LOCALHOST", "LocalHost", "127.0.0.1", "127.0.0.2", "127.255.255.254",
             "127.1", "0x7f.0.0.1", "0177.0.0.1", "2130706433", "[::1]", "[0:0:0:0:0:0:0:1]", "[::ffff:127.0.0.1]", "[::FFFF:7f00:1]")
    REMOTE = ("localhost.", "LOCALHOST.", "LocalHost.", "127.example.com", "localhost.example.com", "example.localhost.com", "localhost..", "10.0.0.1",
              "128.0.0.1", "126.255.255.255", "0.0.0.0", "[::2]", "[::]", "[::ffff:10.0.0.1]", "hooks.example.com",
              "0x7f.example.com", "127.0.0.1.", "127.1.", "0x7f.1.", "2130706433.")

    def setUp(self):
        self.mod = load("aim-webhook-send")

    def test_each_local_spelling_allows_http_and_skips_the_proxy(self):
        from unittest import mock
        for host in self.LOCAL:
            for scheme in ("http", "https"):
                with self.subTest(host=host, scheme=scheme):
                    url = f"{scheme}://{host}:8080/hook"
                    self.assertTrue(self.mod.url_allowed(url))
                    with mock.patch.dict(os.environ, BOGUS_PROXY):
                        opener = self.mod.opener_for(url)
                    self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) and h.proxies
                                         for h in opener.handlers))
                    self.assertTrue(any(isinstance(h, self.mod.NoRedirect) for h in opener.handlers))

    def test_each_look_alike_stays_remote(self):
        from unittest import mock
        for host in self.REMOTE:
            with self.subTest(host=host):
                self.assertFalse(self.mod.url_allowed(f"http://{host}:8080/hook"))
                self.assertTrue(self.mod.url_allowed(f"https://{host}:8080/hook"))
                with mock.patch.dict(os.environ, BOGUS_PROXY):
                    opener = self.mod.opener_for(f"https://{host}/hook")
                proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
                self.assertTrue(proxies and proxies[0].proxies.get("https"))

    def test_short_and_other_loopback_spellings_reach_the_local_server_past_a_proxy(self):
        from unittest import mock
        url, seen = local_server(self)
        port = url.rsplit(":", 1)[1]
        targets = [f"http://{h}:{port}/hook" for h in ("127.1", "localhost", "0x7f.0.0.1")]
        try:
            class H(http.server.BaseHTTPRequestHandler):
                def do_POST(self):
                    seen.append(("POST", self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
                    self.send_response(200)
                    self.end_headers()

                def log_message(self, *a):
                    pass
            srv2 = http.server.HTTPServer(("127.0.0.2", 0), H)  # Linux: all of 127/8 is this machine
            threading.Thread(target=srv2.serve_forever, daemon=True).start()
            self.addCleanup(srv2.server_close)
            self.addCleanup(srv2.shutdown)
            targets.append(f"http://127.0.0.2:{srv2.server_address[1]}/hook")
        except OSError:
            pass
        env = temp_dir(self) / "webhook.env"
        for target in targets:
            with self.subTest(url=target):
                env.write_text(f"WEBHOOK_URL={target}\n")
                env.chmod(0o600)
                err = io.StringIO()
                with mock.patch.dict(os.environ, BOGUS_PROXY):
                    rc = self.mod.main(["-"], stdin=io.StringIO("hi"), stderr=err, env_path=env)
                self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(len(seen), len(targets))



# --- AIM-24 -------------------------------------------------------------------------------------------------------

class LocalHostGuardsTest(unittest.TestCase):
    """AIM-24 O3: each guard of the local-host rule is pinned by a host that only it keeps remote."""

    def setUp(self):
        self.mod = load("aim-webhook-send")

    def test_an_all_hex_name_is_remote(self):
        for host in ("cafe.de", "dead.beef", "abc", "0xcafe.de"):
            with self.subTest(host=host):
                self.assertFalse(self.mod.is_local(host))

    def test_a_host_with_text_after_an_address_is_remote(self):
        for host in ("127.0.0.1 evil.com", "127.1 x", "127.0.0.1\tx", "127.0.0.1\nx"):
            with self.subTest(host=host):
                self.assertFalse(self.mod.is_local(host))

    def test_a_trailing_dot_is_remote_even_where_the_c_library_reads_it(self):
        from unittest import mock
        with mock.patch.object(self.mod.socket, "inet_aton", return_value=bytes([127, 0, 0, 1])):
            self.assertTrue(self.mod.is_local("127.1"))  # the stand-in reads addresses
            for host in ("127.0.0.1.", "127.1.", "0x7f.0.0.1.", "localhost."):
                with self.subTest(host=host):
                    self.assertFalse(self.mod.is_local(host))


class ChatIdEverywhereTest(unittest.TestCase):
    """AIM-24 O4 (revised after the T2 hard review): a chat id form is hidden wherever it appears, glued to other
    text, percent-encoded neighbours or other scripts included; a garbled word is preferred to a leak."""
    send = TelegramErrorTextTest.send
    answers = staticmethod(TelegramErrorTextTest.answers)

    def setUp(self):
        self.mod = load("aim-tg-send")

    def test_a_username_is_hidden_wherever_it_appears(self):
        text = ("chat_id=%40mychannel&text=hi | 找不到@mychannel的聊天 | канал@MyChannelне найден | "
                "x_mychannel_y | chat\\nmychannel")
        for path, answer in self.answers(text).items():
            with self.subTest(path=path):
                rc, err = self.send("@mychannel", answer)
                self.assertNotIn("mychannel", err.lower())
                self.assertIn("chat_id=%40<chat id>&text=hi", err)
                self.assertIn("找不到<chat id>的聊天", err)

    def test_a_number_is_hidden_wherever_it_appears(self):
        text = "chat%20not%20found%3A%201234567890 | %22chat_id%22%3A%221234567890%22 | \\u00201234567890 | a1234567890b"
        for path, answer in self.answers(text).items():
            with self.subTest(path=path):
                rc, err = self.send("1234567890", answer)
                self.assertNotIn("1234567890", err)
                self.assertIn("%3A%20<chat id>", err)
                self.assertIn("a<chat id>b", err)


TG_SETUP_REAL_GETPASS = TG_SETUP_RUNNER.replace('token = sys.argv[2]\ngetpass.getpass = lambda prompt="": token\n', "")
assert TG_SETUP_REAL_GETPASS != TG_SETUP_RUNNER


class SetupTokenErrorsTest(unittest.TestCase):
    """AIM-24 O2: each error the token prompt can raise when it cannot ask becomes `cannot ask (<class>)`, exit 1;
    text that cannot be decoded is not a terminal problem and is left to the program's own one-line catch-all."""

    def run_with(self, error):
        def getpass_fn(prompt=""):
            raise error
        env = temp_dir(self) / "telegram.env"
        out, err = io.StringIO(), io.StringIO()
        rc = load("aim-tg-send").main(["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                                      urlopen=Net({}), env_path=env, getpass_fn=getpass_fn,
                                      input_fn=lambda prompt="": "")
        return rc, err.getvalue(), env

    def test_each_terminal_error_says_cannot_ask(self):
        for error in (OSError(6, "No such device or address"), RuntimeError("lost sys.stdin"),
                      AttributeError("'NoneType' object has no attribute 'readline'"),
                      ValueError("I/O operation on closed file")):
            with self.subTest(error=type(error).__name__):
                rc, err, env = self.run_with(error)
                self.assertEqual(rc, 1)
                self.assertEqual(err, f"\ncannot ask ({type(error).__name__}): run aim-tg-send --setup again in a "
                                      f"terminal\n")  # the prompt's line ended once (here on stderr), then the line
                self.assertFalse(env.exists())

    def test_undecodable_input_is_not_called_a_terminal_problem(self):
        with self.assertRaises(UnicodeDecodeError):
            self.run_with(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"))


class SetupTokenWithoutTerminalTest(unittest.TestCase):
    """AIM-24 O2: the real getpass with no controlling terminal: stdin closed stops with `cannot ask (…)`; an empty
    stdin stops with `stopped`. No config file is made, an existing one is left as it was."""

    def run_setup(self, stdin_redirect, stdin_text, existing=None):
        import shlex
        import sys
        home = temp_dir(self)
        cfg = home / ".config" / "agent-io-monitor"
        if existing is not None:
            cfg.mkdir(parents=True)
            (cfg / "telegram.env").write_text(existing)
        runner = home / "run_setup.py"
        runner.write_text(TG_SETUP_REAL_GETPASS)
        cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **BOGUS_PROXY)
        line = "exec " + " ".join(shlex.quote(c) for c in cmd) + " " + stdin_redirect
        p = subprocess.run(["/bin/sh", "-c", line], input=stdin_text, capture_output=True, text=True, env=env,
                           timeout=60, start_new_session=True)  # a new session: no controlling terminal
        return p, cfg / "telegram.env"

    def test_stdin_closed_says_cannot_ask(self):
        for existing in (None, "TELEGRAM_CHAT_ID=1\n"):
            with self.subTest(existing=existing):
                p, env_file = self.run_setup("<&-", None, existing)
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertNotIn("Traceback", p.stderr)
                self.assertNotIn(TOKEN.split(":")[1], p.stderr + p.stdout)
                self.assertEqual(p.stderr.splitlines()[-2], "Bot token from @BotFather (not shown): ")
                self.assertRegex(p.stderr.splitlines()[-1],
                                 r"^cannot ask \([A-Za-z]+Error\): run aim-tg-send --setup again in a terminal$")
                self.assertTrue(p.stderr.endswith("terminal\n"), p.stderr[-40:])
                if existing is None:
                    self.assertFalse(env_file.exists())
                else:
                    self.assertEqual(env_file.read_text(), existing)

    def test_empty_stdin_still_says_stopped(self):
        p, env_file = self.run_setup("", "")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(p.stderr.splitlines()[-2:], ["Bot token from @BotFather (not shown): ", "stopped"])
        self.assertTrue(p.stderr.endswith("stopped\n"), p.stderr[-40:])
        self.assertFalse(env_file.exists())



class SetupPromptLineTest(unittest.TestCase):
    """AIM-25 O1: when input() fails after writing its prompt (stdin unreadable), the prompt's line ends on stdout
    before `cannot ask`, so with stdout and stderr in one place `cannot ask` starts its own line; stderr gets no
    blank line (AIM-24 O2b), and a prompt never shown (RuntimeError) adds nothing to stdout."""

    def run_with(self, input_fn, same_stream):
        out = io.StringIO()
        err = out if same_stream else io.StringIO()
        rc = load("aim-tg-send").main(["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                                      urlopen=Net({"/getMe": [{"ok": True, "result": {"username": "aim_bot"}}]}),
                                      env_path=temp_dir(self) / "telegram.env",
                                      getpass_fn=lambda prompt="": TOKEN,
                                      input_fn=lambda prompt="": input_fn(out, prompt))
        return rc, out.getvalue(), err.getvalue()

    def test_an_unreadable_stdin_after_the_prompt_ends_the_prompt_line(self):
        def input_fn(out, prompt):  # as builtin input(): the prompt is written and flushed, then the read fails
            out.write(prompt)
            raise OSError(9, "Bad file descriptor")
        want = "cannot ask (OSError): run aim-tg-send --setup again in a terminal"
        for same in (True, False):
            with self.subTest(same_stream=same):
                rc, out, err = self.run_with(input_fn, same)
                self.assertEqual(rc, 1)
                if same:
                    self.assertEqual(out.splitlines()[-2:], ["Press Enter once it is sent... ", want])
                else:
                    self.assertTrue(out.endswith("Press Enter once it is sent... \n"), out)
                    self.assertEqual(err, want + "\n")  # no blank line on stderr

    def test_an_input_function_given_by_the_caller_is_never_taken_for_the_terminal_input(self):
        """Round 2, issue 3: only the real input() prompts on stderr on a terminal; a caller's function prompts
        where it writes (here stdout), so its line is ended there even when stdin and stdout are terminals."""
        class Tty(io.StringIO):
            def isatty(self):
                return True

        def input_fn(out, prompt):
            out.write(prompt)
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", Tty()), mock.patch("sys.stdout", Tty()):
            with self.assertRaises(UnicodeDecodeError):
                load("aim-tg-send").main(["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                                         urlopen=Net({"/getMe": [{"ok": True, "result": {"username": "aim_bot"}}]}),
                                         env_path=temp_dir(self) / "telegram.env", getpass_fn=lambda prompt="": TOKEN,
                                         input_fn=lambda prompt="": input_fn(out, prompt))
        self.assertTrue(out.getvalue().endswith("Press Enter once it is sent... \n"), out.getvalue()[-60:])
        self.assertEqual(err.getvalue(), "")

    def test_end_of_input_at_a_later_question_says_stopped_as_main_does(self):
        """Owner decision 2026-12-21 after the second fix-check FAIL: Ctrl-C and Ctrl-D at a later question behave as
        on main (the blank line before `stopped` when stdout and stderr go apart is out of scope)."""
        import shlex
        import sys
        home = temp_dir(self)
        runner = home / "run_setup.py"
        runner.write_text(TG_SETUP_REAL_INPUT)
        cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **BOGUS_PROXY)
        p = subprocess.run(["/bin/sh", "-c", "exec " + " ".join(shlex.quote(c) for c in cmd)], input="",
                           capture_output=True, text=True, env=env, timeout=60, start_new_session=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertTrue(p.stdout.endswith("Press Enter once it is sent... "), p.stdout[-60:])
        self.assertEqual(p.stderr, "\nstopped\n")

    def test_a_prompt_never_shown_adds_nothing_to_stdout(self):
        def input_fn(out, prompt):  # as builtin input() with sys.stdin None: raised before the prompt
            raise RuntimeError("lost sys.stdin")
        rc, out, err = self.run_with(input_fn, same_stream=False)
        self.assertEqual(rc, 1)
        self.assertTrue(out.endswith("inside the topic.\n"), out)
        self.assertEqual(err, "cannot ask (RuntimeError): run aim-tg-send --setup again in a terminal\n")

    def test_as_a_program_with_stdin_write_only_and_stderr_on_stdout(self):
        import shlex
        import sys
        home = temp_dir(self)
        runner = home / "run_setup.py"
        runner.write_text(TG_SETUP_REAL_INPUT)
        cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, **BOGUS_PROXY)
        line = ("exec " + " ".join(shlex.quote(c) for c in cmd) + " 0>" + shlex.quote(str(home / "write-only"))
                + " 2>&1")
        p = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertNotIn("Traceback", p.stdout)
        self.assertNotIn(TOKEN.split(":")[1], p.stdout)
        self.assertEqual(p.stdout.splitlines()[-2:],
                         ["Press Enter once it is sent... ",
                          "cannot ask (OSError): run aim-tg-send --setup again in a terminal"])
        stored = (home / ".config" / "agent-io-monitor" / "telegram.env").read_text()
        self.assertNotIn("TELEGRAM_CHAT_ID", stored)


class SetupUndecodableTokenAsProgramTest(unittest.TestCase):
    """AIM-25 O2: typed bytes that are not text at the token question, with the real getpass and no controlling
    terminal, end in the program's one line (AIM-24 O2b) on a line of its own (getpass leaves its prompt on stderr
    with no newline), never `cannot ask`. Strict decoding is set: macOS has no C.UTF-8 locale, so Python would fall
    back to UTF-8 mode, which never fails to decode."""

    def test_undecodable_token_is_the_one_line_catch_all(self):
        import shlex
        import sys
        home = temp_dir(self)
        runner = home / "run_setup.py"
        runner.write_text(TG_SETUP_REAL_GETPASS)
        cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                    "PYTHONIOENCODING": "utf-8:strict"}, **BOGUS_PROXY)
        line = "exec " + " ".join(shlex.quote(c) for c in cmd)
        p = subprocess.run(["/bin/sh", "-c", line], input=b"\xff\xfe\n", capture_output=True, env=env,
                           timeout=60, start_new_session=True)  # a new session: no controlling terminal
        err = p.stderr.decode(errors="replace")
        self.assertEqual(p.returncode, 1, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(err.splitlines()[-2:], ["Bot token from @BotFather (not shown): ",
                                                 "aim-tg-send failed: UnicodeDecodeError"])
        self.assertTrue(err.endswith("UnicodeDecodeError\n"), err)
        self.assertFalse((home / ".config" / "agent-io-monitor" / "telegram.env").exists())

    def test_undecodable_text_at_a_later_question_ends_the_prompt_line_on_stdout(self):
        """Review of AIM-25, issue 1: input() prompts on stdout; the catch-all line goes to stderr."""
        import shlex
        import sys
        home = temp_dir(self)
        runner = home / "run_setup.py"
        runner.write_text(TG_SETUP_REAL_INPUT)
        cmd = [sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN]
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                    "PYTHONIOENCODING": "utf-8:strict"}, **BOGUS_PROXY)
        line = "exec " + " ".join(shlex.quote(c) for c in cmd) + " 2>&1"
        p = subprocess.run(["/bin/sh", "-c", line], input=b"\xff\xfe\n", capture_output=True, env=env, timeout=60)
        out = p.stdout.decode(errors="replace")
        self.assertEqual(p.returncode, 1, out)
        self.assertEqual(out.splitlines()[-2:], ["Press Enter once it is sent... ",
                                                 "aim-tg-send failed: UnicodeDecodeError"])
        self.assertTrue(out.endswith("UnicodeDecodeError\n"), out)
        self.assertNotIn(TOKEN.split(":")[1], out)

    @staticmethod
    def on_terminal(test, runner_text, wait_for, typed, env_extra=(), stderr_too=False, stdout_pipe=False):
        """Runs the setup runner on a new pseudo-terminal (stdin and stdout, and stderr when `stderr_too`; its
        controlling terminal), stderr otherwise on a pipe; types `typed` once `wait_for` is shown on the terminal.
        With `wait_for` None, `typed` is typed ahead. `stdout_pipe`: stdout on a pipe. Returns (exit code, terminal
        output, stderr or "", stdout or "")."""
        import fcntl
        import pty
        import sys
        import termios
        home = temp_dir(test)
        runner = home / "run_setup.py"
        runner.write_text(runner_text)
        master, slave = pty.openpty()
        test.addCleanup(os.close, master)

        def own_terminal():  # a new session whose controlling terminal is the pty
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        env = dict({"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **dict(env_extra)},
                   **BOGUS_PROXY)
        p = subprocess.Popen([sys.executable, str(runner), str(SENDERS / "aim-tg-send"), TOKEN], stdin=slave,
                             stdout=subprocess.PIPE if stdout_pipe else slave,
                             stderr=slave if stderr_too else subprocess.PIPE, env=env,
                             preexec_fn=own_terminal)
        os.close(slave)
        shown, prompted = [], threading.Event()

        def read_terminal():  # as a terminal does, all along: macOS waits on close until the output is read
            while True:
                try:
                    chunk = os.read(master, 1024)
                except OSError:  # the child closed the terminal (Linux)
                    return
                if not chunk:
                    return
                shown.append(chunk)
                if wait_for is not None and wait_for in b"".join(shown):
                    prompted.set()
        reader = threading.Thread(target=read_terminal, daemon=True)
        reader.start()
        if wait_for is not None:
            test.assertTrue(prompted.wait(30), b"".join(shown))
        os.write(master, typed)  # typed ahead when not waiting: the terminal keeps it until it is read
        out, err = ((x or b"").decode(errors="replace") for x in p.communicate(timeout=60))
        reader.join(5)
        return p.returncode, b"".join(shown).decode(errors="replace"), err, out

    @unittest.skipUnless(os.name == "posix", "needs a pseudo-terminal")
    def test_with_a_terminal_the_prompt_line_ends_there_and_stderr_gets_no_blank_line(self):
        """Review of AIM-25, issue 2: with a controlling terminal getpass prompts on it, not on stderr."""
        rc, shown, err, _ = self.on_terminal(self, TG_SETUP_REAL_GETPASS, b"(not shown): ", b"\xff\xfe\n")
        self.assertEqual(rc, 1, err)
        self.assertEqual(err, "aim-tg-send failed: UnicodeDecodeError\n")  # no blank line on stderr
        self.assertRegex(shown, r"\(not shown\): \r?\n")  # the terminal's line ended

    @unittest.skipUnless(os.name == "posix", "needs a pseudo-terminal")
    def test_a_later_question_on_a_terminal_gets_no_second_newline(self):
        """Fix check of AIM-25, issue 1: on a terminal (input() then prompts on stderr) the typed Enter is echoed
        and already ends the line, so no second newline comes before the program's one line."""
        rc, shown, _, _ = self.on_terminal(self, TG_SETUP_REAL_INPUT, b"once it is sent... ", b"\xff\xfe\n",
                                        {"PYTHONIOENCODING": "utf-8:strict"}, stderr_too=True)
        self.assertEqual(rc, 1, shown)
        between = shown.split("once it is sent... ", 1)[1].split("aim-tg-send failed: UnicodeDecodeError", 1)[0]
        self.assertEqual(between.count("\n"), 1, repr(between))  # the echoed Enter only

    @unittest.skipUnless(os.name == "posix", "needs a pseudo-terminal")
    def test_typed_on_a_terminal_with_stdout_on_a_pipe_ends_the_pipe_line(self):
        """input() reading a terminal but writing to a pipe prompts on the pipe: the echo stays on the terminal."""
        rc, _, err, out = self.on_terminal(self, TG_SETUP_REAL_INPUT, None, b"\xff\xfe\n",
                                           {"PYTHONIOENCODING": "utf-8:strict"}, stdout_pipe=True)
        self.assertEqual(rc, 1, err)
        self.assertTrue(out.endswith("Press Enter once it is sent... \n"), repr(out[-80:]))
        self.assertEqual(err, "aim-tg-send failed: UnicodeDecodeError\n")

    @unittest.skipUnless(os.name == "posix", "needs a pseudo-terminal")
    def test_a_later_question_on_a_terminal_with_stderr_redirected_ends_the_line_there(self):
        """Round 2, issue 1: input() on a terminal prompts on stderr; the echoed Enter stays on the terminal."""
        rc, _, err, _ = self.on_terminal(self, TG_SETUP_REAL_INPUT, None, b"\xff\xfe\n",
                                         {"PYTHONIOENCODING": "utf-8:strict"})
        self.assertEqual(rc, 1, err)
        self.assertEqual(err, "Press Enter once it is sent... \naim-tg-send failed: UnicodeDecodeError\n")

    @unittest.skipUnless(os.name == "posix", "needs a pseudo-terminal")
    def test_stopping_at_the_token_prompt_on_a_terminal_with_stderr_redirected(self):
        """Round 2, issue 6: Ctrl-D or Ctrl-C at getpass's prompt on the terminal: the terminal's line is ended
        there, and stderr gets `stopped` with no blank line."""
        for label, key in (("Ctrl-D", b"\x04"), ("Ctrl-C", b"\x03")):
            with self.subTest(key=label):
                rc, shown, err, _ = self.on_terminal(self, TG_SETUP_REAL_GETPASS, b"(not shown): ", key)
                self.assertEqual(rc, 1, err)
                self.assertEqual(err, "stopped\n")
                self.assertRegex(shown, r"\(not shown\): (\^C)?\r?\n\Z")  # ended once, nothing after



class TerminalInputLineTest(unittest.TestCase):
    """Round 2, issue 1: the real input() on a terminal (stdin and stdout) prompts on stderr; when its answer
    cannot be read or decoded, the line is ended there, unless the echoed Enter already ended it on the terminal."""

    def setUp(self):
        import gc
        gc.collect()  # an earlier test's unclosed HTTPError, collected while sys.stderr is patched, would warn into it

    class Tty(io.StringIO):
        def isatty(self):
            return True

    def run_case(self, error, stderr_on_terminal):
        import builtins
        err = self.Tty() if stderr_on_terminal else io.StringIO()
        out = io.StringIO()

        def terminal_input(prompt=""):  # as CPython's input() on a terminal: the prompt goes to stderr
            err.write(prompt)
            raise error
        with mock.patch.object(builtins, "input", terminal_input), mock.patch("sys.stdin", self.Tty()), \
                mock.patch("sys.stdout", self.Tty()), mock.patch("sys.stderr", err):
            try:
                rc = load("aim-tg-send").main(
                    ["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                    urlopen=Net({"/getMe": [{"ok": True, "result": {"username": "aim_bot"}}]}),
                    env_path=temp_dir(self) / "telegram.env", getpass_fn=lambda prompt="": TOKEN,
                    input_fn=terminal_input)
            except UnicodeDecodeError:
                rc = "raised"
        return rc, out.getvalue(), err.getvalue()

    def test_unreadable_answer_ends_the_stderr_line_before_cannot_ask(self):
        for on_terminal in (False, True):  # nothing was echoed: the line is open either way
            with self.subTest(stderr_on_terminal=on_terminal):
                rc, out, err = self.run_case(OSError(5, "Input/output error"), on_terminal)
                self.assertEqual(rc, 1)
                self.assertEqual(err, "Press Enter once it is sent... \n"
                                      "cannot ask (OSError): run aim-tg-send --setup again in a terminal\n")
                self.assertTrue(out.endswith("inside the topic.\n"), out[-40:])

    def test_stdin_on_a_pipe_is_not_the_terminal_input_even_with_stdout_and_stderr_on_one(self):
        """Fresh review of AIM-25, issue 2: input() reading a pipe prompts on stdout, and nothing is echoed."""
        import builtins
        out, err = io.StringIO(), self.Tty()

        def pipe_input(prompt=""):
            out.write(prompt)
            raise UnicodeDecodeError("utf-8", b"\xff\n", 0, 1, "invalid start byte")
        with mock.patch.object(builtins, "input", pipe_input), mock.patch("sys.stdin", io.StringIO()), \
                mock.patch("sys.stdout", self.Tty()), mock.patch("sys.stderr", err):
            with self.assertRaises(UnicodeDecodeError):
                load("aim-tg-send").main(
                    ["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                    urlopen=Net({"/getMe": [{"ok": True, "result": {"username": "aim_bot"}}]}),
                    env_path=temp_dir(self) / "telegram.env", getpass_fn=lambda prompt="": TOKEN,
                    input_fn=pipe_input)
        self.assertTrue(out.getvalue().endswith("Press Enter once it is sent... \n"), out.getvalue()[-60:])
        self.assertEqual(err.getvalue(), "")

    def test_undecodable_answer_ends_the_line_only_where_the_echo_did_not(self):
        bad = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        for on_terminal, want in ((False, "Press Enter once it is sent... \n"),
                                  (True, "Press Enter once it is sent... ")):
            with self.subTest(stderr_on_terminal=on_terminal):
                rc, out, err = self.run_case(bad, on_terminal)
                self.assertEqual(rc, "raised")
                self.assertEqual(err, want)
                self.assertTrue(out.endswith("inside the topic.\n"), out[-40:])


class StopAtLaterQuestionTest(unittest.TestCase):
    """Ctrl-C or Ctrl-D at a later question, in every layout of stdin, stdout and stderr: as on main, the prompt's
    line is left as it is and `stopped` starts with a newline on stderr (owner decision 2026-12-21 after the second
    fix-check FAIL: each attempt to end that line where it was shown broke another layout)."""

    def setUp(self):
        import gc
        gc.collect()  # an earlier test's unclosed HTTPError, collected while sys.stderr is patched, would warn into it

    class Tty(io.StringIO):
        def isatty(self):
            return True

    def run_case(self, error, stdin_tty, stdout_tty, stderr_tty):
        import builtins
        out = self.Tty() if stdout_tty else io.StringIO()
        err = self.Tty() if stderr_tty else io.StringIO()
        terminal_input = stdin_tty and stdout_tty  # CPython's own line reader: the prompt goes to stderr

        def real_input(prompt=""):
            (err if terminal_input else out).write(prompt)
            raise error
        with mock.patch.object(builtins, "input", real_input), \
                mock.patch("sys.stdin", self.Tty() if stdin_tty else io.StringIO()), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            rc = load("aim-tg-send").main(
                ["--setup"], stdin=io.StringIO(""), stdout=out, stderr=err,
                urlopen=Net({"/getMe": [{"ok": True, "result": {"username": "aim_bot"}}]}),
                env_path=temp_dir(self) / "telegram.env", getpass_fn=lambda prompt="": TOKEN, input_fn=real_input)
        self.assertEqual(rc, 1)
        return out.getvalue(), err.getvalue()

    def test_each_layout(self):
        import itertools
        prompt = "Press Enter once it is sent... "
        for error in (KeyboardInterrupt(), EOFError()):
            for i, o, e in itertools.product((True, False), repeat=3):
                with self.subTest(error=type(error).__name__, stdin=i, stdout=o, stderr=e):
                    out, err = self.run_case(error, i, o, e)
                    on_stderr = i and o  # CPython's own line reader prompts on stderr
                    self.assertTrue(out.endswith("inside the topic.\n" if on_stderr else prompt), repr(out[-50:]))
                    self.assertEqual(err, (prompt if on_stderr else "") + "\nstopped\n")


class TokenPromptLineTest(unittest.TestCase):
    """Fix check of AIM-25, issues 2 and 3: after an undecodable token the newline goes where the prompt went: the
    terminal when the real getpass could open it (as getpass opens it, never creating a file), else stderr."""

    def run_with(self, tty, real_getpass):
        mod = load("aim-tg-send")

        def undecodable(prompt=""):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        err = io.StringIO()
        with mock.patch.object(mod, "TTY", str(tty)), mock.patch.object(mod.getpass, "getpass", undecodable):
            with self.assertRaises(UnicodeDecodeError):
                mod.main(["--setup"], stdin=io.StringIO(""), stdout=io.StringIO(), stderr=err, urlopen=Net({}),
                         env_path=temp_dir(self) / "telegram.env",
                         getpass_fn=mod.getpass.getpass if real_getpass else (lambda prompt="": undecodable()),
                         input_fn=lambda p="": "")
        return err.getvalue()

    def test_the_real_getpass_with_a_terminal_ends_the_line_there(self):
        tty = temp_dir(self) / "tty"
        tty.write_text("")
        self.assertEqual(self.run_with(tty, real_getpass=True), "")
        self.assertEqual(tty.read_text(), "\n")

    def test_no_terminal_ends_the_line_on_stderr_and_creates_nothing(self):
        tty = temp_dir(self) / "missing-tty"
        self.assertEqual(self.run_with(tty, real_getpass=True), "\n")
        self.assertFalse(tty.exists())

    def test_a_prompt_function_given_by_the_caller_never_writes_to_the_terminal(self):
        tty = temp_dir(self) / "tty"
        tty.write_text("")
        self.assertEqual(self.run_with(tty, real_getpass=False), "\n")
        self.assertEqual(tty.read_text(), "")

if __name__ == "__main__":
    unittest.main()
