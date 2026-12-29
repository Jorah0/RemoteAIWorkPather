"""Pather's checks. No real model, no real settings, only ports the system hands out:  python test_pather.py"""
import contextlib, hashlib, http.client, http.server, json, os, pathlib, socket, subprocess, sys, tempfile, threading, time, unittest, unittest.mock

TEMP = tempfile.TemporaryDirectory(prefix="pather-test-", ignore_cleanup_errors=True)   # gone when the run ends
os.environ["PATHER_HOME"] = TEMP.name
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "for-apps"))
import pather as P, pather_route as R, update as U


class FakeOllama(http.server.BaseHTTPRequestHandler):
    """Installed models, loaded models, and what it was asked, kept on the server object."""
    def log_message(self, *a): pass

    def say(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        s = self.server
        if self.path == "/api/tags":
            return self.say(200, {"models": s.models})
        if self.path == "/api/ps":
            return self.say(200, {"models": [{"name": m, "size": 1} for m in s.loaded]})
        self.say(200, {"version": "0"})

    def do_POST(self):
        s = self.server
        if self.headers.get("Transfer-Encoding"):
            raw = b""
            while n := int(self.rfile.readline(), 16):
                raw += self.rfile.read(n)
                self.rfile.readline()
        else:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/api/blobs/"):
            s.asked.append((self.path, len(raw), {}))
            return self.say(201, {})
        body = json.loads(raw or b"{}")
        s.asked.append((self.path, body, dict(self.headers)))
        name = P.full(body.get("model", ""))
        if self.path == "/api/create":
            s.models.append({"name": name})
            return self.say(200, {"status": "success"})
        if body.get("keep_alive") == 0 and not body.get("prompt"):
            s.loaded.discard(name)
            return self.say(200, {"done_reason": "unload"})
        if name not in [m["name"] for m in s.models]:
            return self.say(404, {"error": "no such model"})
        s.loaded.add(name)
        if s.stream:   # as Ollama streams: no length, a line now and then
            self.send_response(200)
            self.end_headers()
            for i in range(s.stream):
                self.wfile.write(b'{"part":%d}\n' % i)
                self.wfile.flush()
                time.sleep(.2)
            return
        if s.slow:
            time.sleep(s.slow)
        if s.big:
            return self.say(200, "x" * s.big)
        self.say(200, {"from": s.tag})


def ollama(tag, *models):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    s.daemon_threads = True
    s.handle_error = lambda *a: None   # a caller that hangs up is part of the tests
    s.tag, s.models, s.loaded, s.asked, s.slow, s.stream, s.big = tag, [{"name": m} for m in models], set(), [], 0, 0, 0
    threading.Thread(target=s.serve_forever, args=(.05,), daemon=True).start()
    return s


def peer(test, body, drip=False):
    """The port of a computer that answers every request with this body; drip: a letter now and then, without end."""
    def answer(c):
        with contextlib.suppress(OSError), c:
            c.recv(9999)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % (1 << 19 if drip else len(body)) + body)
            while drip:
                time.sleep(.1)
                c.sendall(b" ")

    def serve():
        with contextlib.suppress(OSError):
            while True:
                threading.Thread(target=answer, args=(s.accept()[0],), daemon=True).start()
    s = socket.create_server(("127.0.0.1", 0))
    test.addCleanup(s.close)
    threading.Thread(target=serve, daemon=True).start()
    return s.getsockname()[1]


DEEP = b"[" * 200_000
HUGE = b"9" * 400


class Base(unittest.TestCase):
    def setUp(self):
        self.stop = []
        self.here, self.here_srv, self.ollama = self.pc("here", "m:latest", "only-here:latest")
        self.there, self.there_srv, self.far = self.pc("there", "m:latest", "only-there:latest", guest=True)
        self.there.settings["lend"] = True

    def pc(self, tag, *models, guest=False):
        back = ollama(tag, *models)
        r = P.Receiver(home=pathlib.Path(tempfile.mkdtemp(dir=TEMP.name)), back=lambda: back.server_address)
        r.load = lambda: "free"
        srv = P.serve(r, 0, guest)
        threading.Thread(target=srv.serve_forever, args=(.05,), daemon=True).start()
        self.stop += [srv, back]
        return r, srv, back

    def tearDown(self):
        for r in (self.here, self.there):
            r.timer and r.timer.cancel()
            r.watcher and r.watcher.cancel()
        for s in self.stop:
            s.shutdown()
            s.server_close()

    def call(self, srv, path, body=None, method=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        c.request(method or ("POST" if body is not None else "GET"), path,
                  json.dumps(body) if body is not None else None, headers)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def chat(self, model="m", **headers):
        return self.call(self.here_srv, "/api/chat", {"model": model, "messages": [{}]}, **headers)


class Receiving(Base):
    def test_an_app_here_is_always_answered_here(self):
        """The app chose this computer, so however busy it is, the request is not sent on."""
        for load in ("free", "ai", "busy"):
            self.here.load = lambda: load
            self.assertEqual(self.chat(), (200, {"from": "here"}))
        self.assertEqual(self.chat("only-there")[0], 404)
        self.assertEqual(self.far.asked, [])

    def test_it_connects_to_nothing_but_its_own_ollama(self):
        real, to, there = socket.create_connection, [], self.there_srv.server_address[1]
        local = pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        (local / "Denwright").mkdir()
        (local / "Denwright" / "ollama-links.json").write_text(json.dumps([{"fp": "A", "name": "Living room", "port": there}]), "utf-8")
        with unittest.mock.patch.dict(os.environ, LOCALAPPDATA=str(local)), unittest.mock.patch.object(socket, "create_connection", lambda a, *k, **kw: (to.append(a[1]), real(a, *k, **kw))[1]):
            for srv in (self.here_srv, self.there_srv):
                self.call(srv, "/api/chat", {"model": "m", "messages": [{}]}, X_Pather="there")
                self.call(srv, "/pather/status")
        mine = {s.server_address[1] for s in (self.here_srv, self.there_srv)}   # this test's own calls
        self.assertEqual(set(to) - mine, {self.ollama.server_address[1], self.far.server_address[1]})
        self.assertEqual(to.count(there), 2, "only this test's own two calls")

    def test_an_app_can_see_whether_a_computer_is_ready(self):
        for srv, r, tag in ((self.here_srv, self.here, "here"), (self.there_srv, self.there, "there")):
            for load, ready in (("free", True), ("ai", True), ("busy", False)):
                r.load = lambda: load
                code, d = self.call(srv, "/pather/status")
                self.assertEqual((code, d["ready"], d["load"]), (200, ready, load))
            self.assertEqual(d["models"], ["m:latest", f"only-{tag}:latest"])
            self.assertEqual(set(d), {"ready", "load", "active", "models", "vision", "open", "memory"}, "nothing about who or what runs here")
            r.held = True
            d = self.call(srv, "/pather/status")[1]
            self.assertEqual((d["ready"], d["load"]), (False, "used"))
            r.held = False

    def test_a_status_starts_ollama_but_not_while_in_use(self):
        started = []
        self.here.start = lambda: started.append(1)
        self.here.held = True
        self.call(self.here_srv, "/pather/status")
        self.assertEqual(started, [])
        self.here.held = False
        self.call(self.here_srv, "/pather/status")
        self.assertEqual(started, [1])

    def test_lending_is_off_until_the_user_turns_it_on(self):
        self.assertIs(P.DEFAULTS["lend"], False)

    def test_bodies_in_chunks(self):
        """.NET and Ollama's own program send them so."""
        def send(path, *parts):
            c = http.client.HTTPConnection("127.0.0.1", self.here_srv.server_address[1], timeout=20)
            c.request("POST", path, iter(parts), encode_chunked=True, headers={"Transfer-Encoding": "chunked"})
            r = c.getresponse()
            raw = r.read()
            c.close()
            return r.status, json.loads(raw)
        self.assertEqual(send("/api/chat", b'{"model":"m",', b'"messages":[{}]}'), (200, {"from": "here"}))
        self.assertEqual(send("/api/blobs/sha256:00", b"x" * 3_000_000, b"y")[0], 201)
        self.assertEqual(self.ollama.asked[-1][1], 3_000_001)

    def test_a_reading_starts_ollama(self):
        started = []
        self.here.start = lambda: started.append(1)
        self.call(self.here_srv, "/api/tags")
        self.assertEqual(started, [1])

    def test_openai_and_embedding_paths(self):
        for path in ("/v1/chat/completions", "/api/embed", "/v1/embeddings", "/api/generate"):
            for srv, tag in ((self.here_srv, "here"), (self.there_srv, "there")):
                self.assertEqual(self.call(srv, path, {"model": "m", "prompt": "x"})[1], {"from": tag}, path)


class Closing(Base):
    def setUp(self):
        super().setUp()
        self.here.settings["idle_min"] = .2 / 60

    def is_open(self, model="m:latest", seconds=4):
        end = time.time() + seconds
        while model in self.ollama.loaded and time.time() < end:
            time.sleep(.02)
        return model in self.ollama.loaded

    def test_closes_what_it_opened(self):
        self.chat()
        self.assertFalse(self.is_open())
        time.sleep(.1)
        self.assertEqual(self.here.owned, set())
        self.assertIsNone(self.here.timer, "nothing left running once it is quiet")

    def test_leaves_what_was_already_open(self):
        self.ollama.loaded.add("m:latest")
        self.chat()
        self.assertTrue(self.is_open(seconds=.6))
        self.assertIsNone(self.here.timer)

    def test_not_while_an_answer_is_being_made(self):
        self.ollama.slow = .7
        self.here.settings["idle_min"] = .3 / 60
        self.chat()
        t = threading.Thread(target=self.chat)
        t.start()
        self.assertTrue(self.is_open(seconds=.5))
        t.join()
        self.assertFalse(self.is_open())

    def test_a_restart_remembers_what_it_opened(self):
        self.here.settings["idle_min"] = 5
        self.chat()
        end = time.time() + 3
        while not self.here.timer and time.time() < end:   # it is noted just after the app has its answer
            time.sleep(.02)
        again = P.Receiver(home=self.here.home, back=self.here.back)
        again.adopt()
        self.assertEqual(again.owned, {"m:latest"})
        again.timer.cancel()
        self.ollama.loaded.clear()               # closed by hand meanwhile: not ours any more
        third = P.Receiver(home=self.here.home, back=self.here.back)
        third.adopt()
        self.assertEqual(third.owned, set())

    def test_requests_that_overlap_forget_nothing(self):
        self.here.settings["idle_min"] = 5
        self.ollama.models.append({"name": "slow:latest"})
        self.ollama.slow = 1
        t = threading.Thread(target=lambda: self.chat("slow"))
        t.start()
        time.sleep(.4)
        self.ollama.slow = 0
        self.chat("m")
        t.join()
        time.sleep(.2)
        self.assertEqual(self.here.owned, {"m:latest", "slow:latest"})

    def test_one_closed_and_opened_by_hand_is_not_ours_any_more(self):
        self.here.settings["idle_min"] = 5
        self.chat("m")
        time.sleep(.2)
        self.ollama.loaded.clear()
        self.chat("only-here")                   # sees that it is gone
        time.sleep(.2)
        self.ollama.loaded.add("m:latest")
        self.chat("m")
        time.sleep(.2)
        self.assertEqual(self.here.owned, {"only-here:latest"})

    def test_a_crash_during_the_first_answer_is_remembered(self):
        self.ollama.stream = 5
        t = threading.Thread(target=self.chat)
        t.start()
        time.sleep(.5)
        again = P.Receiver(home=self.here.home, back=self.here.back)
        again.adopt()
        again.timer and again.timer.cancel()
        self.assertEqual(again.owned, {"m:latest"})
        t.join()

    def test_closing_and_a_new_request_never_cross(self):
        """The request waits for the closing, so it knows that it opens the model itself."""
        self.here.settings["idle_min"] = 5
        self.chat()
        time.sleep(.2)
        ask, inside = self.here.ask, threading.Event()

        def slow(method, path, body=None, timeout=10):
            if body and body.get("keep_alive") == 0:
                inside.set()
                time.sleep(.5)
            return ask(method, path, body, timeout)
        self.here.ask = slow
        t = threading.Thread(target=self.here.close, args=("asked to",))
        t.start()
        inside.wait(3)
        self.chat()
        t.join()
        time.sleep(.2)
        self.assertEqual((self.ollama.loaded, self.here.owned), ({"m:latest"}, {"m:latest"}))

    def test_quiet_again_when_ollama_is_gone(self):
        self.here.settings["idle_min"] = 5
        self.chat()
        time.sleep(.2)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.here.back = lambda at=s.getsockname(): at
        self.here.close("not used")
        self.assertEqual((self.here.owned, self.here.timer), (set(), None))

    def test_tried_again_when_ollama_could_not(self):
        self.here.settings["idle_min"] = 5
        self.chat()
        time.sleep(.2)
        self.here.loaded = unittest.mock.Mock(side_effect=TimeoutError("no answer"))
        self.here.close("not used")
        self.assertEqual((self.here.owned, self.here.timer.interval), ({"m:latest"}, 60))

    def test_a_failed_request_opens_nothing(self):
        self.chat("missing")
        self.assertEqual(self.here.owned, set())


class InUse(Base):
    """The button for the computer's own user."""
    def hold(self, on=True):
        self.assertEqual(self.call(self.here_srv, "/pather/api/hold", {"on": on}, X_Pather="1")[0], 200)

    def test_stops_the_answer_being_made_and_closes_its_model(self):
        self.ollama.slow, got = 3, []
        t = threading.Thread(target=lambda: got.append(self.chat()))
        t.start()
        time.sleep(.4)
        began = time.time()
        self.hold()
        t.join()
        self.assertLess(time.time() - began, 1.5)
        self.assertEqual(got[0][0], 503)
        self.assertIn("in use", got[0][1]["error"])
        end = time.time() + 3
        while self.ollama.loaded and time.time() < end:
            time.sleep(.02)
        self.assertEqual(self.ollama.loaded, set())

    def test_half_an_answer_never_looks_whole(self):
        for srv, where, r in ((self.here_srv, self.here, self.ollama), (self.there_srv, self.there, self.far)):
            with self.subTest(r.tag):
                r.stream, got = 15, []

                def ask():
                    try:
                        got.append(self.call(srv, "/api/chat", {"model": "m", "messages": [{}]}))
                    except (OSError, http.client.HTTPException) as e:
                        got.append(e)
                t = threading.Thread(target=ask)
                t.start()
                time.sleep(.7)
                where.hold(True)
                t.join()
                where.hold(False)
                self.assertIsInstance(got[0], Exception)

    def test_a_streamed_answer_comes_whole(self):
        self.ollama.stream = self.far.stream = 3
        for srv in (self.here_srv, self.there_srv):
            self.assertEqual(self.call(srv, "/api/chat", {"model": "m", "messages": [{}]}), (200, b'{"part":0}\n{"part":1}\n{"part":2}\n'))

    def test_new_requests_are_refused_and_say_why(self):
        self.hold()
        code, said = self.chat()
        self.assertEqual(code, 503)
        self.assertIn("in use", said["error"])
        self.there.hold(True)
        self.assertEqual(self.call(self.there_srv, "/api/chat", {"model": "m"})[0], 503)
        self.assertEqual(self.ollama.asked + self.far.asked, [])
        self.hold(False)
        self.there.hold(False)
        self.assertEqual(self.chat()[1], {"from": "here"})

    def test_a_linked_computers_answer_is_stopped_too(self):
        self.far.slow, got = 3, []
        t = threading.Thread(target=lambda: got.append(self.call(self.there_srv, "/api/chat", {"model": "m"})))
        t.start()
        time.sleep(.5)
        self.there.hold(True)
        t.join()
        self.assertEqual(got[0][0], 503)
        self.there.hold(False)

    def test_opens_again_only_after_the_whole_time_without_load(self):
        self.hold()
        self.here.look_again()
        self.assertTrue(self.here.held)
        self.here.calm -= 29 * 60
        self.here.load = lambda: "busy"      # load in between: the wait starts again
        self.here.look_again()
        self.assertIsNone(self.here.calm)
        self.here.load = lambda: "free"
        self.here.look_again()
        self.assertTrue(self.here.held)
        self.here.calm -= 31 * 60
        self.here.look_again()
        self.assertFalse(self.here.held)
        self.assertIsNone(self.here.watcher, "nothing is watched when it is not in use")

    def test_time_asleep_is_not_time_without_load(self):
        self.hold()
        self.here.look_again()
        now = time.monotonic()
        with unittest.mock.patch.object(P.time, "monotonic", lambda: now + 8 * 3600):   # its user opens it in the morning
            self.here.look_again()
            self.assertTrue(self.here.held)

    def test_pressing_again_leaves_one_watcher(self):
        self.hold()
        first = self.here.watcher
        self.here.watch()
        self.assertTrue(first.finished.is_set(), "cancelled")

    def test_the_wait_goes_on_by_itself(self):
        real = threading.Timer
        self.here.settings["hold_min"] = .3 / 60
        with unittest.mock.patch.object(P.threading, "Timer", lambda s, f, *a: real(min(s, .1), f, *a)):
            self.hold()
            end = time.time() + 4
            while self.here.held and time.time() < end:
                time.sleep(.02)
        self.assertFalse(self.here.held)

    def test_an_open_idle_model_is_closed_at_once(self):
        self.here.settings["idle_min"] = 5
        self.chat()
        time.sleep(.2)
        self.hold()
        self.assertEqual(self.ollama.loaded, set())

    def test_no_other_way_in_while_in_use(self):
        self.hold()
        for path in ("/api/%63hat", "/v1/systemone", "/v1/audio/transcriptions"):
            self.assertEqual(self.call(self.here_srv, path, {"model": "m"})[0], 503, path)
        self.assertEqual(self.ollama.asked, [])
        self.assertEqual(self.call(self.here_srv, "/api/create", {"model": "x", "from": "m"})[0], 200, "looking after models still works")

    def test_one_that_does_not_read_its_answer_is_stopped_too(self):
        self.far.big = 60 << 20
        s = socket.create_connection(self.there_srv.server_address)
        body = b'{"model":"m"}'
        s.sendall(b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
        time.sleep(1)
        self.assertEqual((self.there.active, self.there.guests), (1, 1))
        self.there.hold(True)
        time.sleep(1)
        self.assertEqual((self.there.active, self.there.guests), (0, 0))
        s.close()
        self.there.hold(False)

    def test_an_app_that_hangs_up_ends_its_answer(self):
        self.ollama.slow = 3
        s = socket.create_connection(self.here_srv.server_address)
        s.sendall(b'POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 13\r\n\r\n{"model":"m"}')
        time.sleep(.4)
        self.assertEqual(self.here.active, 1)
        s.close()
        time.sleep(1)
        self.assertEqual(self.here.active, 0)

    def test_no_watching_unless_it_is_used(self):
        self.chat()
        self.assertIsNone(self.here.watcher)

    def test_a_restart_keeps_it(self):
        self.hold()
        again = P.Receiver(home=self.here.home, back=self.here.back)
        again.adopt()
        self.assertTrue(again.held)
        again.hold(False)


class Guests(Base):
    def test_only_answers_and_status(self):
        for path, body, method in (("/api/delete", {"model": "m"}, "DELETE"), ("/api/create", {"model": "x"}, None),
                                   ("/api/pull", {"model": "x"}, None), ("/api/copy", {}, None), ("/api/tags", None, None),
                                   ("/pather/", None, None), ("/pather/api/settings", {"lend": True}, None),
                                   ("/pather/api/update", {}, None),
                                   ("/api/chat/../delete", {"model": "m"}, None)):
            self.assertIn(self.call(self.there_srv, path, body, method, X_Pather="1")[0], (400, 403), path)
        self.assertEqual(self.far.asked, [])

    def test_cannot_close_or_pin_a_model(self):
        self.far.loaded.add("m:latest")
        self.call(self.there_srv, "/api/generate", {"model": "m", "keep_alive": 0})
        self.assertIn("m:latest", self.far.loaded)
        self.call(self.there_srv, "/api/chat", {"model": "m", "messages": [{}], "keep_alive": -1})
        self.assertTrue(all("keep_alive" not in body for _, body, _ in self.far.asked))

    def test_cannot_use_the_owners_cloud_models(self):
        self.far.models.append({"name": "big:cloud", "remote_host": "https://ollama.com"})
        self.assertEqual(self.call(self.there_srv, "/api/chat", {"model": "big:cloud"})[0], 404)
        self.assertNotIn("big:cloud", self.call(self.there_srv, "/pather/status")[1]["models"])

    def test_refused_while_its_owner_is_busy(self):
        self.there.load = lambda: "busy"
        self.assertEqual(self.call(self.there_srv, "/api/chat", {"model": "m"})[0], 503)

    def test_no_second_spelling_of_a_key(self):
        """Ollama reads Model as model too, and the last one counts."""
        for extra in ({"Model": "big:cloud"}, {"Keep_Alive": -1}, {"\u212aeep_alive": -1}, {"options": {"Num_Ctx": 1 << 20}}, {"options": {"num_ctx": 1 << 20}},
                      {"options": []}, {"tools": {}}, {"tools": [{"type": "web_search_20250305", "name": "web_search"}]}, {"tools": [{"type": "web_search"}]},
                      {"tools": [{"type": "function", "Type": "web_search"}]}, {"tools": ["web_search"]}, {"web_search_options": {}}):
            self.assertEqual(self.call(self.there_srv, "/v1/messages", {"model": "m", "messages": [], **extra})[0], 400, extra)
        self.assertEqual(self.far.asked, [])
        tool = {"type": "function", "function": {"name": "find", "parameters": {"type": "object", "properties": {"minValue": {"type": "number"}}}}}
        self.assertEqual(self.call(self.there_srv, "/api/chat", {"model": "m", "messages": [], "tools": [tool], "options": {"num_ctx": 8192}})[0], 200)

    def test_several_wait_their_turn_but_not_endlessly_many(self):
        self.far.slow, codes = 4, []
        ts = [threading.Thread(target=lambda: codes.append(self.call(self.there_srv, "/api/chat", {"model": "m"})[0])) for _ in range(P.MAX_GUESTS)]
        for t in ts:
            t.start()
        end = time.time() + 4
        while self.there.guests < P.MAX_GUESTS and time.time() < end:
            time.sleep(.02)
        self.assertEqual([self.call(self.there_srv, "/api/chat", {"model": "m"})[0] for _ in range(2)], [503, 503])
        for t in ts:
            t.join()
        self.assertEqual(codes, [200] * P.MAX_GUESTS)
        self.assertGreaterEqual(P.MAX_GUESTS, 8)
        end = time.time() + 2
        while self.there.guests and time.time() < end:   # counted down just after the answer
            time.sleep(.02)
        self.assertEqual(self.there.guests, 0)

    def test_no_longer_lending_stops_the_answer(self):
        self.far.slow, got = 3, []

        def ask():
            try:
                got.append(self.call(self.there_srv, "/api/chat", {"model": "m"})[0])
            except (OSError, http.client.HTTPException):
                got.append("cut")
        t = threading.Thread(target=ask)
        t.start()
        time.sleep(.4)
        began = time.time()
        self.there.change({"lend": False})
        t.join()
        self.assertLess(time.time() - began, 1.5)
        self.assertIn(got[0], ("cut", 503))

    def test_ollama_is_started_for_another_computer(self):
        started = []
        self.there.start = lambda: started.append(1)
        self.call(self.there_srv, "/api/chat", {"model": "m"})
        self.assertTrue(started)

    def test_status_tells_which_models_see_pictures(self):
        self.far.models[0]["capabilities"] = ["completion", "vision"]
        self.assertEqual(self.call(self.there_srv, "/pather/status")[1]["vision"], ["m:latest"])

    def test_not_even_status_when_not_lending(self):
        self.there.settings["lend"] = False
        self.assertEqual(self.call(self.there_srv, "/pather/status")[0], 403)


class ForApps(Base):
    """for-apps: the same cases for the Python file and the TypeScript one, against real receivers."""
    def setUp(self):
        super().setUp()
        self.local = pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        (self.local / "Denwright").mkdir()
        self.port, self.far_port = self.here_srv.server_address[1], self.there_srv.server_address[1]
        self.links([{"fp": "A", "name": "Living room", "port": self.far_port}, {"fp": "B", "name": "Off", "port": 9}])

    def links(self, rows):
        (self.local / "Denwright" / "ollama-links.json").write_text(json.dumps(rows), "utf-8")

    def python(self, *asks):
        R._seen.clear()
        with unittest.mock.patch.dict(os.environ, LOCALAPPDATA=str(self.local)), unittest.mock.patch.object(R, "HERE", f"http://127.0.0.1:{self.port}"):
            return [R.route(a, m) for a, m in asks]

    def typescript(self, *asks):
        source = (pathlib.Path(P.__file__).parent / "for-apps" / "pather-route.ts").read_text("utf-8")
        (self.local / "route.ts").write_text(source.replace("http://127.0.0.1:11434", f"http://127.0.0.1:{self.port}"), "utf-8")
        (self.local / "run.mts").write_text("import { route } from './route.ts';\nconst out = [];\n"
                                            f"for (const [a, m] of {json.dumps(asks)}) out.push(await route(a, m));\nconsole.log(JSON.stringify(out));", "utf-8")
        r = subprocess.run(["node", "--no-warnings", "run.mts"], cwd=self.local, env={**os.environ, "LOCALAPPDATA": str(self.local)},
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def both(self, want, *asks):
        names = {f"http://127.0.0.1:{self.port}": "here", f"http://127.0.0.1:{self.far_port}": "there"}
        for how in (self.python, self.typescript):
            self.assertEqual([names.get(x, x) for x in how(*asks)], want, how.__name__)

    def test_the_app_chooses(self):
        self.both(["here", "here", "there", "http://192.168.1.9:11434", "there", "here"],
                  ("auto", "m"), ("", "m"), ("pc:living ROOM", "m"), ("http://192.168.1.9:11434", "m"), ("auto", "only-there"), ("pc:Off", "m"))

    def test_one_that_failed_is_left_out_for_a_while(self):
        self.python(("auto", "m"))
        with unittest.mock.patch.dict(os.environ, LOCALAPPDATA=str(self.local)), unittest.mock.patch.object(R, "HERE", f"http://127.0.0.1:{self.port}"):
            there = f"http://127.0.0.1:{self.far_port}"
            self.assertEqual(R.route("pc:Living room", "m"), there)
            R.failed(there)
            R.failed(R.HERE)
            self.assertEqual([R.route("pc:Living room", "m"), R.route("auto", "m")], [R.HERE, R.HERE])

    def test_one_that_is_off_is_not_waited_for_again(self):
        self.python(("auto", "m"))
        began = time.time()
        with unittest.mock.patch.dict(os.environ, LOCALAPPDATA=str(self.local)), unittest.mock.patch.object(R, "HERE", f"http://127.0.0.1:{self.port}"):
            for _ in range(20):
                R.route("auto", "m")
        self.assertLess(time.time() - began, 6)

    def test_a_broken_linked_computer_neither_stops_nor_delays_the_app(self):
        said = b'{"ready":true,"load":"free","models":["m:latest"],"open":[],"active":%s,"memory":%s}'
        self.here.load = lambda: "busy"
        for body, drip in ((said % (b'"x"', b"1"), False), (said % (b"0", b'"24"'), False), (DEEP, False), (b" " * (2 << 20), False), (b"{", True)):
            self.links([{"fp": "C", "name": "Broken", "port": peer(self, body, drip)}, {"fp": "A", "name": "Living room", "port": self.far_port}])
            began = time.monotonic()
            with unittest.mock.patch.object(R, "WAIT", 1):
                self.both(["there"], ("auto", "m"))
            self.assertLess(time.monotonic() - began, 9, body[:80])

    def test_busy_in_use_and_ai(self):
        self.here.load = lambda: "busy"
        self.both(["there"], ("auto", "m"))
        self.here.load = lambda: "ai"
        self.both(["there"], ("auto", "m"))
        self.there.load = lambda: "ai"
        self.here.held = True
        self.both(["there"], ("auto", "m"))
        self.here.held = False
        self.here.load = self.there.load = lambda: "busy"
        self.both(["here", "here"], ("auto", "m"), ("pc:Living room", "m"))

    def test_an_open_model_wins_and_not_lending_is_respected(self):
        self.far.loaded.add("m:latest")
        self.both(["there"], ("auto", "m:latest"))
        self.there.settings["lend"] = False
        self.both(["here", "here"], ("auto", "m"), ("pc:Living room", "m"))
        (self.local / "Denwright" / "ollama-links.json").write_text("{half", "utf-8")
        self.both(["here"], ("auto", "m"))


class Page(Base):
    def test_other_sites_cannot_change_anything(self):
        port = self.here_srv.server_address[1]
        for h in ({}, {"X_Pather": "1", "Origin": "https://evil.example"}, {"X_Pather": "1", "Host": "evil.example"}):
            self.assertEqual(self.call(self.here_srv, "/pather/api/settings", {"lend": True}, **h)[0], 403, h)
        self.assertFalse(self.here.settings["lend"])
        ok = self.call(self.here_srv, "/pather/api/settings", {"lend": True}, X_Pather="1", Origin=f"http://127.0.0.1:{port}")
        self.assertEqual(ok[0], 200)
        self.assertTrue(P.Receiver(home=self.here.home).settings["lend"], "kept on disk")

    def test_other_sites_cannot_ask_or_wait_in_the_queue(self):
        for origin in ("https://evil.example", "null", "http://127.0.0.1.evil.example", "http://localhost.evil:80"):
            self.assertEqual(self.chat(Origin=origin)[0], 403, origin)
        self.assertEqual(self.call(self.here_srv, "/api/tags", Sec_Fetch_Site="cross-site")[0], 403)
        self.assertEqual(self.ollama.asked, [])
        for origin in ("http://localhost:5173", "http://127.0.0.1:8790", "vscode-webview://abc", "app://x"):
            self.assertEqual(self.chat(Origin=origin)[0], 200, origin)
        with unittest.mock.patch.dict(os.environ, OLLAMA_ORIGINS="https://mine.example,https://*.ok.example"):
            self.assertEqual([self.chat(Origin=o)[0] for o in ("https://mine.example", "https://a.ok.example", "https://evil.example")], [200, 200, 403])

    def test_bad_settings_change_nothing(self):
        before = json.dumps(self.here.settings)
        for bad in ({"lend": "yes"}, {"send": True}, {"idle_min": -1}, {"idle_min": True}, {"hold_min": 0}, {"nope": 1},
                    {"ai_programs": "x"}, {"busy_gpu": 500}, [], {"lend": True, "idle_min": "x"}):
            self.assertEqual(self.call(self.here_srv, "/pather/api/settings", bad, X_Pather="1")[0], 400, bad)
        self.assertEqual(json.dumps(self.here.settings), before)

    def test_damaged_settings_are_kept_aside(self):
        said, home = [], pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        (home / "settings.json").write_text('{"tuned": ["mine', "utf-8")
        P.Receiver(home=home, log=said.append)
        self.assertEqual((home / "settings.damaged.json").read_text("utf-8"), '{"tuned": ["mine')
        self.assertIn("settings", said[0])

    def test_it_does_not_quit_during_an_answer(self):
        self.here.own, self.here.active = True, 1
        self.assertEqual(self.call(self.here_srv, "/pather/api/quit", {}, X_Pather="1")[0], 400)
        self.here.active = 0

    def test_page_and_state(self):
        code, page = self.call(self.here_srv, "/pather/")
        self.assertEqual(code, 200)
        self.assertNotIn(b"{{nonce}}", page)
        self.chat(X_Pather_App="Demo")
        s = self.call(self.here_srv, "/pather/api/state", X_Pather="1")[1]
        self.assertEqual(s["recent"][0]["app"], "Demo")

    def test_tuning_makes_a_new_model_and_never_replaces_one(self):
        def tune(**b):
            return self.call(self.here_srv, "/pather/api/tune", b, X_Pather="1")
        self.assertEqual(tune(base="m", name="m-calm", parameters={"temperature": .2, "num_ctx": 8192}, system="Be calm.")[0], 200)
        path, body, _ = self.ollama.asked[-1]
        self.assertEqual((path, body["from"], body["model"], body["parameters"]["num_ctx"]), ("/api/create", "m", "m-calm", 8192))
        self.assertEqual(tune(base="m", name="only-here", parameters={})[0], 400)
        self.assertEqual(tune(base="m", name="m-calm", parameters={"temperature": .3})[0], 200, "its own may be changed")
        for bad in ({"name": "../x"}, {"parameters": {"temperature": 99}}, {"parameters": {"stop": 1}}, {"base": "missing"}):
            self.assertEqual(tune(**{"base": "m", "name": "new", "parameters": {}, **bad})[0], 400, bad)


class Readout(Base):
    def linked(self, *rows):
        """What the page of this computer shows, with these computers linked in Denwright: (name, port)."""
        local = pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        (local / "Denwright").mkdir()
        (local / "Denwright" / "ollama-links.json").write_text(json.dumps([{"fp": "A", "name": n, "port": p} for n, p in rows]), "utf-8")
        with unittest.mock.patch.dict(os.environ, LOCALAPPDATA=str(local)):
            code, rows = self.call(self.here_srv, "/pather/api/computers", X_Pather="1")
        self.assertEqual(code, 200, rows)
        return rows

    def test_each_linked_computer_is_read_out(self):
        self.far.loaded.add("m:latest")
        self.there.sample = (time.monotonic(), (12.4, 3, 40))
        me, there = self.linked(("Living room", self.there_srv.server_address[1]))
        self.assertEqual((me["name"], me["models"]), ("", ["m:latest", "only-here:latest"]))
        self.assertEqual((there["name"], there["state"], there["load"], there["numbers"], there["active"]), ("Living room", "ok", "free", [12, 3, 40], 0))
        self.assertEqual((there["models"], [m["name"] for m in there["open"]], there["version"]), (["m:latest", "only-there:latest"], ["m:latest"], P.VERSION))

    def test_one_that_is_off_not_lending_or_odd_does_not_hide_the_others(self):
        self.there.settings["lend"] = False
        with socket.create_server(("127.0.0.1", 0)) as closed:
            off = closed.getsockname()[1]
        odd = ollama("odd")   # answers, but with no readout
        self.stop.append(odd)
        rows = self.linked(("Off", off), ("Private", self.there_srv.server_address[1]), ("Odd", odd.server_address[1]))
        self.assertEqual([(r["name"], r["state"]) for r in rows], [("", "ok"), ("Off", "off"), ("Private", "private"), ("Odd", "odd")])

    def test_one_that_keeps_silent_or_never_finishes_is_not_waited_for_long(self):
        before = threading.active_count()
        with socket.create_server(("127.0.0.1", 0)) as silent, unittest.mock.patch.object(P, "LOOK", 1):
            began = time.monotonic()
            got = self.linked(("Silent", silent.getsockname()[1]), ("Drip", peer(self, b"{", drip=True)))
        self.assertLess(time.monotonic() - began, 4)
        self.assertEqual([r["state"] for r in got], ["ok", "slow", "slow"])
        time.sleep(.5)
        self.assertFalse([t for t in threading.enumerate() if t.name.startswith("ThreadPool")], f"left over, {before} before")

    def test_nonsense_from_one_does_not_hide_the_others(self):
        got = self.linked(("Deep", peer(self, DEEP)), ("Huge", peer(self, b'{"load":"free","active":%s}' % HUGE)), ("Living room", self.there_srv.server_address[1]))
        self.assertEqual([(r["name"], r["state"]) for r in got], [("", "ok"), ("Deep", "odd"), ("Huge", "ok"), ("Living room", "ok")])
        self.assertIsNone(got[2]["active"])

    def test_a_stalled_ollama_still_leaves_a_readout(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:
            self.there.back = silent.getsockname
            got = self.linked(("Living room", self.there_srv.server_address[1]))[1]
        self.assertEqual((got["state"], got["ollama"]), ("ok", False))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_the_memory_in_use_is_that_of_the_largest_card(self):
        rows = P._counters(r"\GPU Adapter Memory(*)\Dedicated Usage")
        sizes = P._sizes()
        if not any(sizes.get(n[:26]) for n, _ in rows or ()):
            self.skipTest("no graphics card with memory of its own")
        big = max((n for n, _ in rows), key=lambda n: sizes.get(n[:26], 0))
        with unittest.mock.patch.object(P, "_counters", lambda path: [("luid_0x00000000_0x00000001_phys_0", 60 << 30), (big, 3 << 30)]):
            self.assertEqual(P.graphics_used(), 3)
        with unittest.mock.patch.object(P, "_counters", lambda path: [("a", 1 << 30), ("b", 3 << 30)]):
            self.assertIsNone(P.graphics_used(), "two cards, and it can't be told which is which")

    def test_it_tells_when_ai_returns(self):
        self.there.held, self.there.calm = True, time.monotonic() - 600
        got = self.linked(("Living room", self.there_srv.server_address[1]))[1]
        self.assertEqual((got["load"], got["back_min"]), ("used", 20))

    def test_a_linked_computer_learns_nothing_of_apps_and_nothing_at_all_without_lending(self):
        self.far.models.append({"name": "big:cloud", "remote_host": "https://ollama.com"})
        self.there.recent.appendleft({"app": "Secret app", "model": "m", "time": 0, "seconds": 1})
        code, got = self.call(self.there_srv, "/pather/readout")
        self.assertEqual(code, 200)
        self.assertFalse({"recent", "settings", "ai_programs"} & got.keys())
        self.assertNotIn("Secret app", json.dumps(got))
        self.assertNotIn("big:cloud", json.dumps(got))
        self.there.settings["lend"] = False
        self.assertEqual(self.call(self.there_srv, "/pather/readout")[0], 403)
        self.assertEqual(self.call(self.there_srv, "/pather/api/computers", X_Pather="1")[0], 403)

    def test_looking_starts_nothing(self):
        self.there.start = lambda: self.fail("started")
        self.there.back = lambda: ("127.0.0.1", 1)
        got = self.linked(("Living room", self.there_srv.server_address[1]))[1]
        self.assertEqual((got["state"], got["ollama"], got["models"]), ("ok", False, []))

    def test_what_another_computer_says_is_cut_to_size(self):
        got = P.tidy({"load": "free", "numbers": ["<b>", -5, 10], "active": "many", "card": {"name": "x" * 999, "gb": 1e99}, "open": "all",
                      "models": ["m", 5, "y" * 999] + ["z"] * 9999, "version": {"a": 1}, "extra": 1})
        self.assertEqual((got["numbers"], got["active"], got["open"], got["card"]["gb"]), ([None, None, 10], None, [], None))
        self.assertTrue(len(got["card"]["name"]) <= 120 and len(got["models"]) <= 500 and "extra" not in got and isinstance(got["version"], str))
        for bad in ([], {}, {"load": "x"}, None):
            with self.assertRaises(ValueError):
                P.tidy(bad)


class Updates(unittest.TestCase):
    SAID = {"tag_name": "v1.2.0", "draft": False, "prerelease": False, "assets": [{"name": U.ASSET}, {"name": U.SIG}]}

    def test_only_a_finished_newer_one_with_a_signature(self):
        self.assertEqual(U.read(self.SAID, "1.1.9"), "v1.2.0")
        for bad in ({"draft": True}, {"prerelease": True}, {"tag_name": "v1.1.9"}, {"tag_name": "v1.2.0-x"}, {"tag_name": None}, {"assets": []},
                    {"assets": [{"name": U.ASSET}]}, {"assets": [{"name": U.SIG}, {"name": "Other.exe"}]}):
            self.assertIsNone(U.read({**self.SAID, **bad}, "1.1.9"), bad)

    # made once with OpenSSL for this test: a certificate, and its signature of a file that holds "a program" as v1.2.0. The key was thrown away.
    CERT = bytes.fromhex("3082030d308201f5a003020102021474d5dc7ec39e0b1081be142772e7ecad16637b48300d06092a864886f70d01010b050030163114301206035504030c0b506174686572207465737430"
                         "1e170d3236313232383233353833365a170d3336313232353233353833365a30163114301206035504030c0b506174686572207465737430820122300d06092a864886f70d010101050003"
                         "82010f003082010a0282010100b9ab39de924663d521c0ec7329f2ab33d8d524c7c92445e968c4b4170227b8159eef2bd5bbdde28152845cd165007fdddaf05ba6b103b00de3ab988cf300"
                         "47afc1d7a553c32ef0ad236b8b0a88ac77e131912f9a4fc1b502634269b7ca44956a67414c4c5138173061c51960df04f2de008c93b94bcf3f6326dd04d9b758f22a2e9e00b3ac04367ede"
                         "8cbd0ee95d09e920c96702c748527a28e13cb94ccd297994a40dc928521628ed85c4c4920e6d344bb0f6b8a820054bf88f04064ebc6d572e68cfafe69fae12f781b881f853610ccd76cde0"
                         "77e1c437dbfdd8ae704fb7b553772e6efb5cd99797491440de692691881b124d2bc208faa9c3c90cb66424410203010001a3533051301d0603551d0e041604141737a05db0b165cc9adef0"
                         "324884509f00a1f8ea301f0603551d230418301680141737a05db0b165cc9adef0324884509f00a1f8ea300f0603551d130101ff040530030101ff300d06092a864886f70d01010b050003"
                         "82010100066c71677039b934571657616b70b236b66c8024cb52fdfb1c9bc3a57a2ca8e5bccb8c6111b619aa1087a760b7251898f84bd3ec9f78d2355c60e1c5b0ebdb374a9bc25b84735a"
                         "0e4121c05c653540bbcd372d83a142741a9922c7b1bb32188a7f6b2e324793d966cbd014c94f23584be908b8ea3e0d5095be47ce64ae876e3d237e119ef494fa00e1aa10212119258ccce2"
                         "68546d6158bf3aa6a2d8f0c7fcd61caea7f10d47fc6ab0448f5276d9503cbcb9cc713f2c18347588effd43bf32dbec6a24007ae24748260ffd44ffb3f10ec146f855856709d9df83b639a9"
                         "c0cee5b00a0c28098c2839d57bfacf4d42f609cfad7dd8ddc1d64582c3094f126f1d93")
    GOOD = bytes.fromhex("3a48eea9de4231cd3e9c3a2b07c542fb717c50a014d09cbfec495d27197e0d4177e91ff4c8648ffd68913b01488acf8c452397e3f3effa9990ce51e0a091ddaa0d55f673d20d2747be8dc3"
                         "fdfc275a069901b030d61b0677041401a7fe1be76c88a5c14f63d7d74256f4bebd765be1ed1794570307dc51c75801ae0d5f77ed39329ba61c13f6beedacad636f656d0cb9e19ba6ddf0a2"
                         "92907139ee0b118f127b614bf645f2dfef36f6974bfed45273afbef300cebd5631e5390530bba59afdea736a700b0f4c0fdeeb14c7c2b72665fa1bc89b9d95da97d2ef474d538bb0b1e776"
                         "493423515739f1138009b655f23872023384b5b03687542684169f47ddf9ec")

    def test_a_download_must_be_signed_whole_and_as_this_version(self):
        d = pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        file, sig = d / "a.exe", d / "a.sig"

        def proves(data=b"a program", signature=self.GOOD, tag="v1.2.0", cert=self.CERT):
            file.write_bytes(data)
            sig.write_bytes(signature)
            try:
                return U.prove(file, sig, tag, cert) is None
            except ValueError:
                return False
        self.assertTrue(proves())
        self.assertFalse(proves(data=b"a program" + b"\0" * 8), "something added")
        self.assertFalse(proves(data=b"b program"))
        self.assertFalse(proves(tag="v1.3.0"), "an old one offered as new")
        self.assertFalse(proves(cert=U.CERT), "somebody else's signature")
        self.assertFalse(proves(cert=b""))
        for bad in (b"", b"\0" * len(self.GOOD), b"\0" * (len(self.GOOD) - 1) + b"\1", self.GOOD + b"\0", b"\0" + self.GOOD, self.GOOD[:-1] + bytes([self.GOOD[-1] ^ 1])):
            self.assertFalse(proves(signature=bad), bad[:4])

    def test_nothing_is_started_without_proof(self):
        def run(*args, **k):   # GitHub, as somebody who may write there but has no key would fill it
            at = pathlib.Path(args[args.index("-o") + 1])
            at.write_bytes(b"x" * 384)
            return 0, b""
        with unittest.mock.patch.multiple(U, look=lambda mine: "v9.0.0", gh=lambda: None, run=run), unittest.mock.patch.object(U.subprocess, "Popen") as started:
            with self.assertRaisesRegex(ValueError, "signed"):
                U.apply("1.0.0", tempfile.mkdtemp(dir=TEMP.name))
        started.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows only")
class Installer(unittest.TestCase):
    """app.py without its real folders, registry or programs."""
    def test_a_failed_update_starts_the_old_one_again(self):
        import app
        with unittest.mock.patch.multiple(app, install=unittest.mock.Mock(side_effect=OSError("no room")), start=unittest.mock.DEFAULT, EXE=pathlib.Path(sys.executable)) as m, \
                unittest.mock.patch.object(sys, "argv", ["x", "--silent"]), unittest.mock.patch.object(sys, "frozen", True, create=True), \
                unittest.mock.patch.object(sys, "executable", __file__), self.assertRaises(SystemExit):
            app.main()
        m["start"].assert_called_once()
        self.assertIn("no room", (pathlib.Path(os.environ["PATHER_HOME"]) / "pather.log").read_text("utf-8"))

    def test_it_opens_in_a_window_of_its_own(self):
        import app
        at = "http://127.0.0.1:11434/pather/"
        for edge, tab in ((sys.executable, False), (r"C:\\gone\\msedge.exe", True), (None, True)):
            with unittest.mock.patch.object(app, "edge", lambda: edge), unittest.mock.patch.object(app.subprocess, "Popen") as window, \
                    unittest.mock.patch.object(app.os, "startfile") as browser:
                window.side_effect = None if not tab else OSError("not there")
                app.show(at)
            self.assertIn(f"--app={at}", window.call_args[0][0])
            self.assertEqual(browser.called, tab, edge)

    def test_it_waits_for_the_answer_being_made(self):
        import app
        left = [3]

        def call(method, path, body=None, port=0, timeout=5):
            if path == "quit":
                left[0] -= 1
                return {"ok": True} if left[0] == 0 else None
        with unittest.mock.patch.multiple(app, call=call, running=lambda: (1, {"own": True}) if left[0] else None), unittest.mock.patch.object(app.time, "sleep"):
            self.assertFalse(app.quit_running(60))

    def test_programs_are_never_taken_from_the_folder_it_runs_in(self):
        folder = pathlib.Path(tempfile.mkdtemp(dir=TEMP.name))
        for n in ("gh.exe", "ollama.exe", "powershell.exe", "cmd.exe"):
            (folder / n).write_bytes(b"")
        env = {k: v for k, v in os.environ.items() if k.lower() != "nodefaultcurrentdirectoryinexepath"}
        got = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(pathlib.Path(__file__).parent)!r}); import app, shutil; "
                              "print([w for w in map(shutil.which, ('gh', 'ollama', 'powershell', 'cmd')) if w and (w.startswith('.') or 'pather-test-' in w)], app.POWERSHELL, app.CMD)"],
                             cwd=folder, env=env, capture_output=True, text=True)
        self.assertTrue(got.stdout.lower().startswith("[] c:\\windows\\system32\\"), got.stdout + got.stderr)


class ThisPC(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_a_program_that_works_hard_is_seen_and_ai_is_told_apart(self):
        """Real work on the processor, by this Python: AI when its name is listed, else other work."""
        hard = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(max(2, os.cpu_count() // 4))]
        try:
            time.sleep(.5)
            _, ai, _ = P.measure([pathlib.Path(sys.executable).stem])
            _, none, cpu = P.measure(["no such program"])
        finally:
            for h in hard:
                h.kill()
        self.assertGreater(ai, 10)
        self.assertLess(none, 1)
        self.assertGreater(cpu, 10)

    def test_a_card_that_cannot_be_read_is_not_a_free_one(self):
        said = []
        r = P.Receiver(home=pathlib.Path(tempfile.mkdtemp(dir=TEMP.name)), log=said.append)
        r.sample = (time.monotonic(), (None, 0, 5))
        self.assertEqual((r.load(), r.load()), ("busy", "busy"))
        self.assertEqual(len(said), 1)
        if os.name == "nt":
            with unittest.mock.patch.object(P, "_gpu", lambda: None):
                self.assertIsNone(P.measure([])[0])

    def test_load_is_read(self):
        other, ai, cpu = P.measure(P.DEFAULTS["ai_programs"])
        for v in (other, ai, cpu):
            self.assertTrue(0 <= v <= 400, v)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_the_program_that_asks_is_known(self):
        with socket.create_server(("127.0.0.1", 0)) as srv, socket.create_connection(srv.getsockname()) as c:
            self.assertEqual(P.pid_of(c.getsockname()[1], srv.getsockname()[1]), os.getpid())
        self.assertTrue(P.app_name(os.getpid()))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_memory_is_read(self):
        name, gb = P.graphics_card()
        used, (ram, of) = P.graphics_used(), P.memory()
        self.assertTrue(0 < ram < of < 5000, (ram, of))
        self.assertTrue(isinstance(name, str) and 0 <= used <= max(gb, 1) + 1, (name, gb, used))

    def test_app_names(self):
        for line, name in ((r'"C:\Python314\python.exe" "C:\Users\me\source\repos\My App\server\main.py" --x', "My App"),
                           (r"C:\Python314\python.exe -m reelwright", "reelwright"),
                           (r"node C:\tools\thing\index.js", "thing"), (r'"C:\Program Files\X\Poe2Assistant.exe"', "Poe2Assistant")):
            self.assertEqual(P.name_from(line), name)

    def test_what_counts_as_busy(self):
        r = P.Receiver(home=pathlib.Path(tempfile.mkdtemp(dir=TEMP.name)))
        for numbers, active, want in (((0, 0, 5), 0, "free"), ((80, 0, 5), 0, "busy"), ((0, 90, 99), 0, "ai"), ((0, 0, 99), 0, "busy"),
                                      ((80, 90, 5), 1, "busy"), ((0, 0, 5), 1, "ai"), ((10, 0, 5), 0, "free")):
            r.sample, r.active = (time.monotonic(), numbers), active
            self.assertEqual(r.load(), want, numbers)


def side_by_side():
    """Each class in a process of its own, all at once; every one's output is shown, and one that ran nothing fails."""
    names = [n for n, c in globals().items() if isinstance(c, type) and issubclass(c, unittest.TestCase) and any(m.startswith("test") for m in vars(c))]
    runs = [(n, subprocess.Popen([sys.executable, __file__, n], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for n in names]
    bad = 0
    for n, p in runs:
        out = p.communicate()[0]
        ok = p.returncode == 0 and "Ran 0 tests" not in out
        bad += not ok
        print(f"{n}: {next((x for x in out.splitlines() if x.startswith('Ran ')), 'did not run')}{'' if ok else ' FAILED' + chr(10) + out}")
    sys.exit(bad)


if __name__ == "__main__":
    unittest.main() if sys.argv[1:] else side_by_side()
