"""Pather: receives the AI requests of the apps on this computer, and of linked computers, and has this computer's Ollama answer.

It only receives. Which computer gets a request is the app's own choice: each one runs Pather, and tells at GET /pather/status
whether it is ready (README.md, "For apps"). Nothing here sends a request of an app to another computer; while its page is
looked at, it reads how the linked computers are doing, and nothing more.

Its page: http://127.0.0.1:11434/pather/ . app.py is the program around it; another program may also run it (serve, lend_too).

 - Port 11434 is for the apps of this computer. Port 11436 is where Denwright's encrypted link brings the requests of linked
   computers, and only when this computer's user turned lending on AND shares with that computer in Denwright. Both ports are
   closed to the network.
 - "I'm using this computer" stops the answers being made here and keeps AI off it until it has had no load for a while.
 - A model this opened is closed after the idle minutes. One that was already open is left alone.
 - No request: no polling, no timer, no load check.
Only the standard library. No prompt or answer is logged or stored.
"""
import collections, concurrent.futures, contextlib, ctypes, http.client, http.server, json, math, os, pathlib, queue, re, secrets
import select, shlex, shutil, socket, struct, subprocess, sys, threading, time
import update

VERSION = "1.0.0"
PORT = int(os.environ.get("PATHER_PORT") or 11434)   # another one only to try it beside the real one
BACK_PORT, GUEST_PORT = PORT + 1, PORT + 2
WINDOWS = os.name == "nt"
HERE = pathlib.Path(__file__).resolve().parent
PAGE = (HERE / "ui.html").read_bytes()   # kept: the exe's own files may be tidied away while it runs
HOP = {"connection", "keep-alive", "proxy-connection", "transfer-encoding", "content-length", "upgrade", "te", "trailer", "host"}
ANSWERS = {"/api/chat", "/api/generate", "/api/embed", "/api/embeddings", "/v1/chat/completions", "/v1/completions",
           "/v1/embeddings", "/v1/responses", "/v1/messages"}
READS = {"/api/show", "/api/ps", "/api/tags"}
CARE = re.compile(r"/api/(pull|push|delete|copy|create|blobs/[^/]+)")   # looking after models: no answer is made, so never stopped
MAX_BODY, MAX_GUEST_BODY, MAX_GUESTS = 512 << 20, 16 << 20, 16
GUEST_CONTEXT = 1 << 17   # tokens a linked computer may ask for: more would fill this one's memory
STUCK = 120          # seconds a linked computer may leave its answer unread
LONG = 3600          # seconds one answer may take
FRESH = 5            # seconds a reading of the load counts
LOOK = 6             # seconds a linked computer has to tell how it is doing
DEFAULTS = {
    "lend": False, "tuned": [], "idle_min": 5, "hold_min": 30, "busy_gpu": 40, "busy_cpu": 85,
    # work of a program whose name starts with one of these is AI work, not "busy"
    "ai_programs": ["ollama", "llama", "lm studio", "lms", "koboldcpp", "vllm", "colibri", "qwen38", "python", "comfyui",
                    "chatgpt", "claude", "codex"]}
TUNE = {"temperature": (0, 2), "top_p": (0, 1), "min_p": (0, 1), "top_k": (0, 1000), "repeat_penalty": (0, 3),
        "num_ctx": (256, 1 << 20), "num_predict": (-1, 1 << 20), "num_gpu": (0, 999), "seed": (0, 1 << 31)}
WHOLE = {"top_k", "num_ctx", "num_predict", "num_gpu", "seed"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}(:[A-Za-z0-9][A-Za-z0-9._-]{0,63})?")


def full(name):
    """A model name as Ollama compares it: with its tag, whatever its case."""
    name = str(name).lower()
    return name if ":" in name.rsplit("/", 1)[-1] or not name else name + ":latest"


def number(v, low, high):
    return type(v) in (int, float) and low <= v <= high


def check(new):
    """The settings the page may change, or ValueError."""
    rules = {"lend": lambda v: type(v) is bool,
             "idle_min": lambda v: number(v, 0, 1440), "hold_min": lambda v: number(v, 1, 1440),
             "busy_gpu": lambda v: number(v, 1, 100), "busy_cpu": lambda v: number(v, 1, 100),
             "ai_programs": lambda v: isinstance(v, list) and len(v) <= 100 and all(isinstance(x, str) and 0 < len(x.strip()) <= 60 for x in v)}
    if not isinstance(new, dict):
        raise ValueError("Expected settings.")
    for k, v in new.items():
        if k not in rules or not rules[k](v):
            raise ValueError(f"Not a valid value for {k}.")
    return new


def odd(req):
    """Why a linked computer's request is refused, or "". Ollama reads "Model" as model too, so only plain keys are let through;
    and a web search would be made, and paid, with this computer's own Ollama account."""
    def plain(d):
        return isinstance(d, dict) and all(k.isascii() and k == k.lower() for k in d)
    options, tools = req.get("options"), req.get("tools")
    options = {} if options is None else options
    if not plain(req) or not plain(options):
        return "Keys must be in small letters."
    if not number(options.get("num_ctx", 1), 0, GUEST_CONTEXT):
        return f"num_ctx can be {GUEST_CONTEXT} at most."
    if "web_search_options" in req or (tools is not None and not (
            isinstance(tools, list) and all(plain(t) and t.get("type", "custom") in ("function", "custom") for t in tools))):
        return "Only an app's own functions can be tools here."
    return ""


def linked():
    """[(name, port on this computer)] of the computers that share with this one in Denwright."""
    for folder in ("Denwright", "LinkLauncher"):   # Denwright's first name; an early installation still keeps its files there
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            rows = json.loads(pathlib.Path(os.environ["LOCALAPPDATA"], folder, "ollama-links.json").read_text("utf-8-sig"))
            return [(str(r["name"])[:120], int(r["port"])) for r in rows][:32]
    return []


def tidy(d):
    """Another computer's readout: only what the page shows, each thing of its kind and no longer than it may be. ValueError: it isn't one."""
    if not isinstance(d, dict) or d.get("load") not in ("free", "ai", "busy", "used"):
        raise ValueError("no readout")

    def num(v):
        return v if number(v, 0, 1e6) else None

    def nums(v, n):
        return [num(x) for x in v] if isinstance(v, list) and len(v) == n else [None] * n

    def rows(v, kind):
        return [x for x in v if isinstance(x, kind)][:500] if isinstance(v, list) else []
    card = d["card"] if isinstance(d.get("card"), dict) else {}
    return {"load": d["load"], "version": str(d.get("version", ""))[:20], "ollama": d.get("ollama") is True, "active": num(d.get("active")),
            "back_min": num(d.get("back_min")), "numbers": nums(d.get("numbers"), 3), "memory": nums(d.get("memory"), 2),
            "card": {"name": str(card.get("name", ""))[:120], "gb": num(card.get("gb")), "used": num(card.get("used"))},
            "open": [{"name": str(m.get("name", ""))[:200], "gb": num(m.get("gb"))} for m in rows(d.get("open"), dict)],
            "models": [m[:200] for m in rows(d.get("models"), str)]}


def look(port):
    """How the linked computer behind this port is doing: its readout, or why there is none."""
    c, late = http.client.HTTPConnection("127.0.0.1", port, timeout=.4), []   # Windows takes two seconds to say that nobody listens

    def enough(sock):
        late.append(True)
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    end = None
    try:
        c.connect()
        c.sock.settimeout(LOOK + 1)
        end = threading.Timer(LOOK, enough, (c.sock,))   # for the whole answer: a socket's own limit starts again at each letter
        end.daemon = True
        end.start()
        c.request("GET", "/pather/readout")
        r = c.getresponse()
        if r.status == 403:
            return {"state": "private"}
        return {"state": "ok", **tidy(json.loads(r.read(1 << 20)))}
    except (ValueError, RecursionError, OSError, http.client.HTTPException) as e:
        return {"state": "slow" if late else "odd" if isinstance(e, (ValueError, RecursionError)) else "off"}
    finally:
        end and end.cancel()
        c.close()


class InUse(RuntimeError):
    """This computer's user wants it for themselves."""


def foreign(origin, site=""):
    """A web page from elsewhere asks. Ollama would refuse it too, but only after it had waited in the queue and freed the card."""
    if not origin:   # an image or a form of a page names no origin, but the browser says that it is from another site
        return site.lower() == "cross-site"
    if re.fullmatch(r"(?i)https?://(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(:\d+)?|(?!https?:)[a-z][a-z0-9+.-]*://.*", origin):
        return False   # a page of this computer, or an app's own window
    allowed = [x.strip().lower() for x in os.environ.get("OLLAMA_ORIGINS", "").split(",") if x.strip()]
    return not any(re.fullmatch(re.escape(x).replace(r"\*", ".*"), origin.lower()) for x in allowed)


def client_gone(sock):
    try:
        return bool(select.select([sock], [], [], 0)[0]) and sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


# --- what this computer is doing (measured only when an app asks for the status, for a linked computer's request, or for the page) ---

if WINDOWS:
    from ctypes import wintypes as W

    class _Value(ctypes.Structure):
        _fields_ = [("status", W.DWORD), ("value", ctypes.c_double)]

    class _Item(ctypes.Structure):
        _fields_ = [("name", ctypes.c_wchar_p), ("value", _Value)]

    class _Text(ctypes.Structure):
        _fields_ = [("length", W.USHORT), ("size", W.USHORT), ("text", ctypes.c_void_p)]

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _k.OpenProcess.restype = W.HANDLE
    _k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    _k.CloseHandle.argtypes = [W.HANDLE]
    _k.GetProcessTimes.argtypes = [W.HANDLE] + [ctypes.c_void_p] * 4
    _k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]

    @contextlib.contextmanager
    def _process(pid):
        h = _k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        try:
            yield h
        finally:
            if h:
                _k.CloseHandle(h)

    def program(pid):
        with _process(pid) as h:
            buf, n = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
            return pathlib.PureWindowsPath(buf.value).stem if h and _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""

    def command_line(pid):
        with _process(pid) as h:
            if not h:
                return ""
            buf, n = ctypes.create_string_buffer(66000), W.ULONG()
            ask = ctypes.windll.ntdll.NtQueryInformationProcess
            ask.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.ULONG, ctypes.POINTER(W.ULONG)]
            if ask(h, 60, buf, len(buf), ctypes.byref(n)):   # ProcessCommandLineInformation
                return ""
            t = _Text.from_buffer(buf)
            return ctypes.wstring_at(t.text, t.length // 2) if t.text else ""

    def pid_of(port, to):
        """The program at the other end of a connection from this computer."""
        size = W.DWORD(0)
        ask = ctypes.windll.iphlpapi.GetExtendedTcpTable
        for _ in range(4):
            buf = ctypes.create_string_buffer(max(size.value, 4))
            code = ask(buf, ctypes.byref(size), False, 2, 4, 0)   # AF_INET, connections with their process
            if code == 0:
                break
            if code != 122:   # 122: it needs more room
                return None
        else:
            return None
        rows = ctypes.cast(buf, ctypes.POINTER(W.DWORD))
        for i in range(rows[0]):
            _, _, mine, _, other, pid = rows[1 + i * 6:7 + i * 6]
            if socket.ntohs(mine & 0xffff) == port and socket.ntohs(other & 0xffff) == to:
                return pid
        return None

    def _counters(path, over=0):
        """[(instance, value)] of Windows' own counters, as Task Manager shows them, or None when they can't be read.
        over: seconds between two looks, for a counter that needs them."""
        pdh, q, c = ctypes.windll.pdh, ctypes.c_void_p(), ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(q)):
            return None
        try:
            bad = pdh.PdhAddEnglishCounterW(q, path, None, ctypes.byref(c)) or pdh.PdhCollectQueryData(q)
            time.sleep(over)
            if bad or (over and pdh.PdhCollectQueryData(q)):
                return None
            size, n = W.DWORD(0), W.DWORD(0)
            pdh.PdhGetFormattedCounterArrayW(c, 0x200, ctypes.byref(size), ctypes.byref(n), None)
            if not size.value:
                return []
            buf = ctypes.create_string_buffer(size.value)
            if pdh.PdhGetFormattedCounterArrayW(c, 0x200, ctypes.byref(size), ctypes.byref(n), buf):
                return None
            items = ctypes.cast(buf, ctypes.POINTER(_Item))
            return [(items[i].name or "", items[i].value.value) for i in range(n.value) if items[i].value.status in (0, 1)]
        finally:
            pdh.PdhCloseQuery(q)

    def _gpu():
        """{(engine, process): percent}, for any maker's card, or None when it can't be read. Takes a third of a second."""
        rows, out = _counters(r"\GPU Engine(*)\Utilization Percentage", .3), collections.Counter()
        for name, v in rows or ():
            m = re.match(r"pid_(\d+)_(.*)", name)
            if m and v > .5:
                out[m[2], int(m[1])] += v
        return None if rows is None else out

    def _sizes():
        """{card, as the counters name it: its own memory}"""
        import winreg
        out = {}
        with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\DirectX") as k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                with contextlib.suppress(OSError, TypeError), winreg.OpenKey(k, winreg.EnumKey(k, i)) as card:
                    luid = winreg.QueryValueEx(card, "AdapterLuid")[0]
                    out[f"luid_0x{luid >> 32:08X}_0x{luid & 0xffffffff:08X}"] = winreg.QueryValueEx(card, "DedicatedVideoMemory")[0]
        return out

    def graphics_used():
        """The memory in use on the largest card, in GB, or None."""
        sizes = _sizes()
        rows = [(sizes.get(name[:26], 0), v) for name, v in _counters(r"\GPU Adapter Memory(*)\Dedicated Usage") or ()]
        return round(max(rows)[1] / (1 << 30), 1) if rows and (len(rows) == 1 or max(rows)[0]) else None

    class _Memory(ctypes.Structure):
        _fields_ = [("size", W.DWORD), ("load", W.DWORD)] + [(x, ctypes.c_ulonglong) for x in ("total", "free", "a", "b", "c", "d", "e")]

    def memory():
        """(in use, all) of the computer's memory, in GB."""
        m = _Memory(size=ctypes.sizeof(_Memory))
        _k.GlobalMemoryStatusEx(ctypes.byref(m))
        return round((m.total - m.free) / (1 << 30), 1), round(m.total / (1 << 30), 1)

    def graphics_card():
        """(name, memory in GB) of the largest card, whoever made it."""
        import winreg
        best, cards = (0, ""), r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        for i in range(16):
            with contextlib.suppress(OSError, TypeError), winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{cards}\\{i:04}") as k:
                best = max(best, (winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0], str(winreg.QueryValueEx(k, "DriverDesc")[0])))
        return best[1], round(best[0] / (1 << 30))

    def _times():
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        _k.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        return idle.value, kernel.value + user.value   # kernel time contains the idle time

    def _worked(prefixes):
        """{process: processor time so far} of the AI programs."""
        ids, n, out = (W.DWORD * 8192)(), W.DWORD(0), {}
        _k.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(n))
        for pid in ids[:n.value // 4]:
            if program(pid).lower().startswith(prefixes):
                with _process(pid) as h:
                    t = [ctypes.c_ulonglong() for _ in range(4)]
                    if h and _k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
                        out[pid] = t[2].value + t[3].value
        return out

    def measure(ai_programs):
        """(busiest graphics engine by other work or None when that can't be read, AI work on either, the processor's other work), in percent."""
        prefixes, is_ai = tuple(p.lower().strip() for p in ai_programs), {}
        did, (idle, total) = _worked(prefixes), _times()
        use = _gpu()
        if use is None:
            time.sleep(.3)
        did2, (idle2, total2) = _worked(prefixes), _times()
        span = max(total2 - total, 1)
        ai = max(0, min(100, 100 * sum(v - did.get(p, v) for p, v in did2.items()) / span))
        cpu = max(0, min(100, 100 * (1 - (idle2 - idle) / span)) - ai)
        if use is None:
            return None, ai, cpu
        sums = {True: collections.Counter(), False: collections.Counter()}
        for (engine, pid), v in use.items():
            if pid not in is_ai:
                is_ai[pid] = program(pid).lower().startswith(prefixes)
            sums[is_ai[pid]][engine] += v
        return max(sums[False].values(), default=0), max(ai, *sums[True].values(), 0), cpu
else:
    def program(pid):
        try:
            return pathlib.Path(f"/proc/{pid}/comm").read_text().strip()
        except OSError:
            return ""

    def command_line(pid):
        try:
            return shlex.join(x for x in pathlib.Path(f"/proc/{pid}/cmdline").read_text().split("\0") if x)
        except OSError:
            return ""

    # ponytail: not read on Linux, so the readout leaves them out
    def graphics_card():
        return "", 0

    def graphics_used():
        return None

    def memory():
        return None, None

    def pid_of(port, to):
        return None   # ponytail: on Linux an app is known by its X-Pather-App header only

    def measure(ai_programs):
        # ponytail: Linux cannot tell whose graphics work it is; what is not a request of ours counts as other work
        gpu = 0
        if shutil.which("nvidia-smi"):
            with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
                gpu = max(float(x) for x in subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                                                           capture_output=True, text=True, timeout=5).stdout.split())
        return gpu, 0, min(100, 100 * os.getloadavg()[0] / (os.cpu_count() or 1))


def name_from(line):
    """A name its user knows, from a command line: the repository or folder of the script, else the program."""
    parts = [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', line)]
    if not parts:
        return ""
    stem = pathlib.PureWindowsPath(parts[0]).stem
    if not re.fullmatch(r"(?i)(python|pythonw|py|node|deno|bun|electron)[\d.]*", stem):
        return stem
    if "-m" in parts[1:-1]:
        return parts[parts.index("-m") + 1].split(".")[0]
    for a in parts[1:]:
        if a.startswith("-"):
            continue
        p = pathlib.PureWindowsPath(a).parts
        low = [x.lower() for x in p]
        if "repos" in low[:-1] and low.index("repos") + 2 < len(p):
            return p[low.index("repos") + 1]
        return p[-2] if len(p) > 2 else p[-1]
    return stem


def app_name(pid):
    return (name_from(command_line(pid)) or program(pid)) if pid else ""


# --- the receiver ---

class Receiver:
    def __init__(self, home=None, back=None, turn=None, before=None, start=None, log=None):
        """back(): Ollama's address. turn(gone): a context to wait in for this computer's graphics card.
        before(): free the card for Ollama. start(): start Ollama when it isn't running."""
        self.home = pathlib.Path(home or os.environ.get("PATHER_HOME") or
                                 pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home() / ".local/share") / "Pather")
        self.back = back or (lambda: ("127.0.0.1", BACK_PORT))
        self.turn = turn or (lambda gone: contextlib.nullcontext())   # Ollama has a queue of its own
        self.before, self.start, self.starting = before or (lambda: None), start or (lambda: None), threading.Lock()
        self.log = log or (lambda msg: None)
        self.lock = threading.RLock()
        self.active, self.guests, self.last = 0, 0, time.monotonic()
        self.owned, self.opening, self.timer = set(), collections.Counter(), None   # models: open and ours, being opened by a request
        self.closing = threading.Lock()   # held while models are closed, and while a request looks at what is open
        self.blind = False   # the graphics card can't be read
        self.sample, self.measuring = (-math.inf, (0, 0, 0)), threading.Lock()
        self.card = None
        self.held, self.calm, self.looked, self.watcher = False, None, 0, None
        self.own, self.lend_only = False, False   # app.py's own process; Ollama itself has the usual port
        self.recent = collections.deque(maxlen=40)
        self.settings = json.loads(json.dumps(DEFAULTS))
        saved = self.read("settings.json")
        if not isinstance(saved, dict) and (self.home / "settings.json").exists():
            with contextlib.suppress(OSError):
                os.replace(self.home / "settings.json", self.home / "settings.damaged.json")
            self.log("settings.json can't be read. It is kept as settings.damaged.json, and the settings are the first ones again.")
        if isinstance(saved, dict):
            for k, v in saved.items():
                with contextlib.suppress(ValueError):
                    if k == "tuned" and isinstance(v, list):
                        self.settings[k] = [str(x) for x in v]
                    else:
                        self.settings.update(check({k: v}))

    # files
    def read(self, name):
        try:
            return json.loads((self.home / name).read_text("utf-8"))
        except (OSError, ValueError):
            return None

    def write(self, name, value):
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self.home / f"{name}.{secrets.token_hex(4)}.new"
        tmp.write_text(json.dumps(value, indent=1), "utf-8")
        os.replace(tmp, self.home / name)

    def change(self, new):
        with self.lock:
            both = {**self.settings, **check(new)}
            self.write("settings.json", both)
            self.settings = both
        self.arm()

    # Ollama here
    def ready(self):
        with self.starting:   # one at a time, or two would be started
            self.start()

    def ask(self, method, path, body=None, timeout=10):
        c = http.client.HTTPConnection(*self.back(), timeout=timeout)
        try:
            c.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            r = c.getresponse()
            data = json.loads(r.read() or b"{}")
            if r.status >= 400:
                raise ValueError(str(data.get("error", r.status))[:300])
            return data
        except http.client.HTTPException as e:
            raise OSError(str(e)) from e
        finally:
            c.close()

    def installed(self, timeout=10):
        return self.ask("GET", "/api/tags", timeout=timeout).get("models") or []

    def lendable(self, timeout=10):
        """{name: what it can do} of what this computer runs itself. A cloud model costs its owner's account, so it is never lent."""
        return {full(m["name"]): m.get("capabilities") or [] for m in self.installed(timeout)
                if not m.get("remote_host") and not m.get("remote_model") and not m["name"].lower().endswith("cloud")}

    def offer(self):
        """What an app is told, here or on a linked computer: enough to choose by, and nothing about who or what runs here."""
        load = self.label()
        if load != "used":
            self.ready()   # Ollama may be closed; without it there are no models to tell of
        models = self.lendable()
        return {"ready": load in ("free", "ai"), "load": load, "active": self.active, "models": list(models), "vision": [m for m in models if "vision" in models[m]],
                "open": [m for m in self.loaded() if m in models], "memory": self.graphics()[1]}

    def graphics(self):
        if self.card is None:
            self.card = graphics_card()
        return self.card

    def percent(self):
        return [x if x is None else round(x) for x in self.sample[1]]

    def readout(self):
        """How this computer is doing, for Pather's page here and on the computers it lends to. Looking starts nothing, and no app,
        program or request is named."""
        load, (used, ram), (name, gb) = self.load(), memory(), self.graphics()
        try:
            models, loaded, up = sorted(self.lendable(2)), self.ask("GET", "/api/ps", timeout=2).get("models") or [], True   # both within LOOK
        except (OSError, ValueError):
            models, loaded, up = [], [], False
        calm = (time.monotonic() - self.calm) / 60 if self.calm else 0
        return {"version": VERSION, "load": "used" if self.held else load, "back_min": math.ceil(max(0, self.settings["hold_min"] - calm)) if self.held else None,
                "numbers": self.percent(), "active": self.active, "card": {"name": name, "gb": gb, "used": graphics_used()}, "memory": [used, ram],
                "ollama": up, "open": [{"name": m["name"], "gb": round((m.get("size") or 0) / (1 << 30), 1)} for m in loaded if full(m["name"]) in models], "models": models}

    def computers(self):
        """The readout of this computer, and of each linked one that shares with it. Which of them an app uses is the app's choice."""
        rows = linked()
        with concurrent.futures.ThreadPoolExecutor(len(rows) + 1) as pool:
            asked = pool.map(look, [port for _, port in rows])
            me = {"name": "", "state": "ok", **self.readout()}
            return [me, *({"name": name, **said} for (name, _), said in zip(rows, asked))]

    def loaded(self):
        """{name as compared: name as Ollama writes it}"""
        return {full(m["name"]): m["name"] for m in self.ask("GET", "/api/ps").get("models") or []}

    # what it opened, it closes
    def keep(self, owned, opening=(), opened=()):
        """Notes what is ours, and what a request is about to open: if this program ends halfway, the next one still closes it."""
        with self.lock:
            before = self.owned | self.opening.keys()
            self.owned = owned
            self.opening.update(opening)
            self.opening.subtract(opened)
            self.opening = +self.opening
            if before != (now := self.owned | self.opening.keys()):
                try:
                    self.write("opened.json", sorted(now))
                except OSError as e:
                    self.log(f"opened.json: {e}")

    def adopt(self):
        """After a restart: what the last one opened and is still open is ours again."""
        if self.read("in-use.json") is True:   # still in use, and the wait starts again
            with self.lock:
                self.held = True
                self.watch(1)
        saved = self.read("opened.json")
        if isinstance(saved, list) and saved:
            mine = {full(x) for x in saved}
            try:
                now = self.loaded()
            except (OSError, ValueError):
                now = {}   # Ollama isn't running, so nothing is open
            self.keep(mine & now.keys())
            self.arm()

    @contextlib.contextmanager
    def opens(self, model):
        """Around an answer: the model is ours when it was not open before and is now."""
        with self.closing:
            try:
                before = self.loaded().keys()
            except (OSError, ValueError):
                before = None   # cannot tell: then it is not ours to close
            new = {model} - before if model and before is not None else set()
            with self.lock:   # one of ours that is gone was closed by someone else; opened again, it is theirs
                self.keep(self.owned if before is None else self.owned & before, opening=new)
        try:
            yield
        finally:
            try:
                now = self.loaded().keys()
            except (OSError, ValueError):
                now = new   # not seen, so it may be open: closing looks again
            with self.lock:
                self.keep(self.owned | (new & now), opened=new)

    def arm(self):
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if self.owned and not self.active and (self.held or self.settings["idle_min"] > 0):
                left = 0 if self.held else self.last + self.settings["idle_min"] * 60 - time.monotonic()
                self.timer = threading.Timer(max(left, .05), self.quiet)
                self.timer.daemon = True
                self.timer.start()

    def quiet(self):
        with self.lock:
            self.timer = None
            if self.active:
                return   # the request that ends arms it again
            if not self.held and time.monotonic() - self.last < self.settings["idle_min"] * 60:
                return self.arm()
        self.close("in use by its user" if self.held else "not used")

    def close(self, why):
        with self.closing:
            self._close(why)

    def _close(self, why):
        if self.active:
            return   # the request that ends sees to it, by arm()
        for m in sorted(self.owned):
            try:
                name = self.loaded().get(m)
                if name:
                    self.ask("POST", "/api/generate", {"model": name, "keep_alive": 0, "stream": False}, 30)
                    self.log(f"{m}: closed, {why}")
                with self.lock:
                    self.keep(self.owned - {m})
            except ConnectionRefusedError:
                self.keep(set())   # Ollama has ended, and its models with it
                break
            except (OSError, ValueError) as e:
                self.log(f"{m} could not be closed: {e}")
                with self.lock:   # tried again in a minute
                    self.timer = threading.Timer(60, self.quiet)
                    self.timer.daemon = True
                    self.timer.start()
                return
        self.arm()   # which ends the timer when nothing of ours is open

    # its user wants the computer
    def hold(self, on, why="asked to"):
        with self.lock:
            self.held, self.calm = on, None
            if self.watcher:
                self.watcher.cancel()
                self.watcher = None
            try:
                self.write("in-use.json", on)
            except OSError as e:
                self.log(f"in-use.json: {e}")
            if on:
                self.watch(1)
        self.log(f"in use by its user: {self.active} stopped" if on else f"open to AI again, {why}")
        if on:   # each answer being made sees it within a quarter second and stops; what it opened is then closed by arm()
            self.close("in use by its user")

    def watch(self, seconds=60):
        """Only while it is held: once a minute, has it been without load for long enough?"""
        if self.watcher:
            self.watcher.cancel()   # the button was pressed again meanwhile
        self.watcher = threading.Timer(seconds, self.look_again)
        self.watcher.daemon = True
        self.watcher.start()

    def look_again(self):
        free = self.load() == "free"
        with self.lock:
            if not self.held:
                return
            now = time.monotonic()
            if now - self.looked > 180:   # it slept: whoever wakes it wants to use it
                self.calm = None
            self.calm, self.looked = (self.calm or now) if free else None, now
            done = self.calm is not None and now - self.calm >= self.settings["hold_min"] * 60
            if not done:
                return self.watch()
            self.hold(False, f"no load for {self.settings['hold_min']:g} min")   # still locked, so a press of the button now counts

    def label(self):
        """What the apps are told."""
        return "used" if self.held else self.load()

    @contextlib.contextmanager
    def work(self):
        with self.lock:
            self.active += 1
            self.last = time.monotonic()
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1
                self.last = time.monotonic()
            self.arm()

    # is it ready
    def load(self):
        """free, ai (busy only with AI), or busy (with anything else)."""
        with self.measuring:
            if time.monotonic() - self.sample[0] > FRESH:
                numbers = measure(self.settings["ai_programs"])
                self.sample = (time.monotonic(), numbers)
            other, ai, cpu = self.sample[1]
        if (other is None) != self.blind:
            self.blind = other is None
            self.log("the graphics card's work can't be read, so this computer counts as busy" if self.blind else "the graphics card's work can be read again")
        if other is None or other >= self.settings["busy_gpu"]:
            return "busy"
        if self.active or ai >= 20:
            return "ai"
        return "busy" if cpu >= self.settings["busy_cpu"] else "free"

    def tune(self, req):
        """A new model: another one's weights with other settings. Never replaces one it did not make."""
        if not isinstance(req, dict) or not isinstance(req.get("parameters"), dict):
            raise ValueError("Expected a model and its settings.")
        base, name, system = req.get("base"), req.get("name"), req.get("system") or ""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError("Use letters, digits, dots and dashes for the new name.")
        if not isinstance(system, str) or len(system) > 20000:
            raise ValueError("The instructions are too long.")
        for k, v in req["parameters"].items():
            if k not in TUNE:
                raise ValueError(f"{k} can't be set here.")
            if not number(v, *TUNE[k]) or (k in WHOLE and v != int(v)):
                raise ValueError(f"{k} must be {TUNE[k][0]} to {TUNE[k][1]}.")
        self.ready()
        have = {full(m["name"]) for m in self.installed()}
        if not isinstance(base, str) or full(base) not in have:
            raise ValueError("That model isn't installed here.")
        if full(name) == full(base):
            raise ValueError("The new model needs a name of its own.")
        if full(name) in have and full(name) not in self.settings["tuned"]:
            raise ValueError("A model with that name exists. Choose another name.")
        body = {"model": name, "from": base, "parameters": req["parameters"], "stream": False}
        self.ask("POST", "/api/create", {**body, "system": system} if system.strip() else body, 600)
        with self.lock:
            both = {**self.settings, "tuned": sorted({*self.settings["tuned"], full(name)})}
            self.write("settings.json", both)
            self.settings = both

    def state(self):
        try:
            loaded, installed, up = self.loaded(), sorted(m["name"] for m in self.installed()), True
        except (OSError, ValueError):
            loaded, installed, up = {}, [], False
        load = self.load()
        return {"version": VERSION, "lend_only": self.lend_only, "settings": self.settings, "ollama": up, "load": load, "held": self.held,
                "calm_min": round((time.monotonic() - self.calm) / 60) if self.calm else 0, "numbers": self.percent(),
                "active": self.active, "open": [{"name": n, "ours": m in self.owned} for m, n in sorted(loaded.items())],
                "models": installed, "tune": TUNE, "recent": list(self.recent)}


class Handler(http.server.BaseHTTPRequestHandler):
    receiver, guest = None, False
    timeout = 120   # a client that sends nothing

    def log_message(self, *args): pass

    def reply(self, code, obj, kind="application/json", **headers):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(data)

    def gone(self):
        return client_gone(self.connection)

    def handle_any(self):
        r, sent = self.receiver, [False]
        if self.headers.get("Host", "").lower().split(":")[0] not in ("localhost", "127.0.0.1"):   # a web page behind a made-up name
            return self.reply(403, {"error": "Only this computer."})
        if foreign(self.headers.get("Origin"), self.headers.get("Sec-Fetch-Site") or ""):
            return self.reply(403, {"error": "Not for web pages from elsewhere."})
        path = self.path.split("?")[0]
        if not path.startswith("/") or path.startswith("//") or "/." in path:
            return self.reply(400, {"error": "Bad address."})
        chunked = self.headers.get("Transfer-Encoding", "").lower()
        if chunked not in ("", "chunked") or (chunked and (self.guest or self.headers.get("Content-Length"))):
            return self.reply(411, {"error": "Content-Length is needed."})
        try:
            n = -1 if chunked else int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.reply(400, {"error": "Bad Content-Length."})
        if n < 0 and not chunked:
            return self.reply(400, {"error": "Bad Content-Length."})
        page = path == "/pather" or path.startswith("/pather/")
        job = self.command not in ("GET", "HEAD", "OPTIONS") and path not in READS
        care = bool(CARE.fullmatch(path))
        whole = self.guest or page or (job and not care)
        most = MAX_GUEST_BODY if self.guest else 1 << 16 if page else MAX_BODY
        if whole and n > most:
            return self.reply(413, {"error": "Too large."})
        try:
            if self.guest:
                return self.lend(path, n, sent)
            if whole:
                body = bytearray()
                for part in self.parts(n):
                    body += part
                    if len(body) > most:
                        return self.reply(413, {"error": "Too large."})
                body = bytes(body)
                if page:
                    return self.page(path, body)
                return self.answer(body, sent)
            # looking, and looking after models: a model file is passed on as it comes, however large
            with r.work() if job else contextlib.nullcontext(), r.turn(self.gone) if job else contextlib.nullcontext():
                if job:
                    r.before()
                r.ready()
                self.forward(r.back(), self.parts(n) if n else None, sent, length=n)
        except (InUse, ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
            self.broken(sent)
            if r.held and not sent[0]:
                with contextlib.suppress(OSError):
                    self.reply(503, {"error": "This computer is in use by its user, so it answers no AI requests now. Open Pather to allow AI again."})
        except (OSError, RuntimeError, ValueError, http.client.HTTPException) as e:
            r.log(f"{self.command} {path}: {e}")
            self.broken(sent)
            if not sent[0]:
                with contextlib.suppress(OSError):
                    self.reply(503, {"error": "The local engine isn't available, or is in manual use."})

    do_GET = do_POST = do_HEAD = do_DELETE = do_PUT = do_PATCH = do_OPTIONS = handle_any

    def parts(self, n):
        """The request's body as it comes in; n: its length, or -1 when it comes in chunks."""
        while n:
            size = min(n, 1 << 20) if n > 0 else int(self.rfile.readline(100).split(b";")[0], 16)
            if size < 0:
                raise ValueError("Bad chunk.")
            if n < 0 and size == 0:
                while self.rfile.readline(1000).strip():   # what may follow the last chunk
                    pass
                return
            left = size
            while left:
                part = self.rfile.read(min(left, 1 << 20))
                if not part:
                    raise ConnectionAbortedError("The app hung up.")
                left -= len(part)
                yield part
            if n > 0:
                n -= size
            else:
                self.rfile.readline(10)

    def broken(self, sent):
        """An answer that ended early must not look like a whole one: the app sees the connection fail."""
        if sent[0]:
            with contextlib.suppress(OSError):
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if WINDOWS else "ii", 1, 0))
                self.server.cut.add(self.connection)

    def put(self, data, stop):
        """Sends a part of an answer. One who doesn't read it can't keep this computer: stop() is asked all the while."""
        if not stop:
            return self.wfile.write(data)
        data, since = memoryview(data), time.monotonic()
        self.connection.settimeout(.25)
        while data:
            if stop():
                raise InUse
            try:
                data, since = data[self.connection.send(data[:1 << 16]):], time.monotonic()
            except TimeoutError:
                if time.monotonic() - since > (STUCK if self.guest else LONG):
                    raise ConnectionAbortedError("The answer was not read.") from None

    def forward(self, to, body, sent, stop=None, length=0):
        """Streams one answer through, until stop() says that this computer is not for it any more."""
        up, came, over = http.client.HTTPConnection(*to, timeout=LONG), queue.Queue(8), threading.Event()
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP and not k.lower().startswith("x-pather")}
        if length:
            headers.update({"Content-Length": str(length)} if length > 0 else {"Transfer-Encoding": "chunked"})

        def give(x):
            while not over.is_set():
                with contextlib.suppress(queue.Full):
                    return came.put(x, timeout=1)
            raise ConnectionAbortedError

        def read():   # on its own: a waiting read can't be ended from outside on Windows, but it can be left behind
            try:
                up.request(self.command, self.path, body or None, headers, encode_chunked=length < 0)
                r = up.getresponse()
                give(r)
                while part := r.read1(65536):
                    give(part)
                if r.length and self.command != "HEAD":
                    raise http.client.IncompleteRead(b"", r.length)
                give(None)
            except Exception as e:
                with contextlib.suppress(ConnectionAbortedError):
                    give(e)
            finally:
                up.close()

        def take():
            while True:
                if stop and stop():
                    raise InUse
                try:
                    x = came.get(timeout=.25)
                except queue.Empty:
                    if self.gone():
                        raise ConnectionAbortedError("The app hung up.") from None
                    continue
                if isinstance(x, Exception):
                    raise x
                return x
        up.connect()
        sock = up.sock
        try:
            threading.Thread(target=read, daemon=True).start()
            r = take()
            sent[0] = True
            pieces = self.guest and r.length is None   # so the other computer can tell a whole answer from a cut one
            if pieces:
                self.protocol_version = "HTTP/1.1"
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() == "content-length" or k.lower() not in HOP | {"server", "date"}:
                    self.send_header(k, v)
            if pieces:
                self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            while part := take():
                self.put(b"%x\r\n%s\r\n" % (len(part), part) if pieces else part, stop)
            if pieces:
                self.put(b"0\r\n\r\n", stop)
        finally:
            over.set()
            with contextlib.suppress(OSError):   # Ollama stops when its caller hangs up
                sock.shutdown(socket.SHUT_RDWR)

    def answer(self, body, sent):
        """The request of an app on this computer."""
        try:
            req = json.loads(body)
            model = full(req["model"]) if isinstance(req["model"], str) else ""
        except (ValueError, TypeError, KeyError):
            model = ""
        app = (self.headers.get("X-Pather-App") or "")[:80]
        if not app:
            with contextlib.suppress(OSError, ValueError):
                app = app_name(pid_of(self.client_address[1], self.server.server_address[1]))[:80]
        with self.noted(app or "?", model):
            self.here(model, body, sent)

    @contextlib.contextmanager
    def noted(self, app, model):
        row, began = {"app": app, "model": model, "time": time.time(), "seconds": None}, time.monotonic()
        self.receiver.recent.appendleft(row)
        try:
            yield
        finally:
            row["seconds"] = round(time.monotonic() - began, 1)

    def here(self, model, body, sent):
        r = self.receiver

        def stop():
            return r.held or (self.guest and not r.settings["lend"])
        if stop():
            raise InUse
        with r.work(), r.turn(lambda: self.gone() or stop()):
            r.before()
            r.ready()
            with r.opens(model):
                self.forward(r.back(), body, sent, stop)

    def lend(self, path, n, sent):
        """Another computer's request. It may ask for an answer and for this computer's state, and nothing else."""
        r = self.receiver
        if not r.settings["lend"]:
            return self.reply(403, {"error": "This computer isn't lending."})
        if self.command == "GET" and path == "/pather/status":
            return self.reply(200, r.offer())
        if self.command == "GET" and path == "/pather/readout":
            return self.reply(200, r.readout())
        if self.command != "POST" or path not in ANSWERS or self.path != path:
            return self.reply(403, {"error": "Not for another computer."})
        with r.lock:
            full_up = r.guests >= MAX_GUESTS
            r.guests += not full_up
        if full_up:
            return self.reply(503, {"error": "Too many are waiting."})
        try:
            try:
                req = json.loads(self.rfile.read(n))
                model = full(req["model"]) if isinstance(req["model"], str) else ""
            except (ValueError, TypeError, KeyError, RecursionError):
                return self.reply(400, {"error": "Bad request."})
            if why := odd(req):
                return self.reply(400, {"error": why})
            r.ready()
            if model not in r.lendable():
                return self.reply(404, {"error": "That model isn't here."})
            if r.label() in ("busy", "used"):
                return self.reply(503, {"error": "This computer is busy."})
            req.pop("keep_alive", None)   # how long it stays open is this computer's business
            with self.noted("A linked computer", model):
                self.here(model, json.dumps(req).encode(), sent)
        finally:
            with r.lock:
                r.guests -= 1

    def page(self, path, body):
        r = self.receiver
        if self.command == "GET" and path in ("/pather", "/pather/"):
            nonce = secrets.token_urlsafe(16)
            html = PAGE.replace(b"{{nonce}}", nonce.encode())
            return self.reply(200, html, "text/html; charset=utf-8", X_Content_Type_Options="nosniff", Referrer_Policy="no-referrer",
                              Content_Security_Policy=f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                                                      "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        if self.command == "GET" and path == "/pather/status":
            return self.reply(200, r.offer())
        origin = self.headers.get("Origin")
        if self.headers.get("X-Pather") != "1" or (origin and origin != "http://" + self.headers["Host"]):
            return self.reply(403, {"error": "Only Pather's own page."})
        if self.command == "GET" and path == "/pather/api/state":
            return self.reply(200, r.state())
        if self.command == "GET" and path == "/pather/api/computers":
            return self.reply(200, r.computers())
        if self.command == "GET" and path == "/pather/api/hello":
            return self.reply(200, {"version": VERSION, "own": r.own})
        if self.command != "POST":
            return self.reply(404, {"error": "Not found."})
        said = {"ok": True}
        try:
            req = json.loads(body or b"{}")
            if path == "/pather/api/settings":
                r.change(req)
            elif path == "/pather/api/tune":
                r.tune(req)
            elif path == "/pather/api/hold":
                if not isinstance(req, dict) or type(req.get("on")) is not bool:
                    raise ValueError("Expected on or off.")
                r.hold(req["on"])
            elif path == "/pather/api/close":
                if r.active:
                    raise ValueError("An answer is being made. Try again when it is done.")
                r.close("asked to")
            elif path == "/pather/api/update":
                if isinstance(req, dict) and req.get("apply") is True:
                    if r.active:
                        raise ValueError("An answer is being made. Try again when it is done.")
                    said.update(installing=update.apply(VERSION, r.home), restarts=r.own)
                else:
                    said["newer"] = (update.look(VERSION, isinstance(req, dict) and req.get("fresh") is True) or {}).get("tag")
            elif path == "/pather/api/quit" and r.own:
                if r.active:
                    raise ValueError("An answer is being made. Try again when it is done.")
                threading.Timer(.3, os._exit, (0,)).start()   # after this answer; opened.json tells the next one what to close
            else:
                return self.reply(404, {"error": "Not found."})
        except (ValueError, subprocess.SubprocessError) as e:
            return self.reply(400, {"error": str(e)})
        except OSError as e:
            return self.reply(503, {"error": f"That didn't work: {e}"})
        self.reply(200, said)


def serve(receiver, port=PORT, guest=False):
    class Server(http.server.ThreadingHTTPServer):
        allow_reuse_address = not WINDOWS   # on Windows it would let two share the port
        daemon_threads = True
        cut = set()

        def shutdown_request(self, request):
            if request in self.cut:   # no goodbye: a plain end would make half an answer look whole
                self.cut.discard(request)
                return self.close_request(request)
            super().shutdown_request(request)

        def handle_error(self, request, client_address):
            receiver.log(f"request: {sys.exc_info()[1]}")
    return Server(("127.0.0.1", port), type("Bound", (Handler,), {"receiver": receiver, "guest": guest}))


def lend_too(receiver):
    """The port Denwright leads other computers to. Without it nothing here changes, except that this computer can't lend."""
    try:
        srv = serve(receiver, GUEST_PORT, guest=True)
    except OSError as e:
        return receiver.log(f"port {GUEST_PORT} is taken, so this computer can't lend: {e}")
    threading.Thread(target=srv.serve_forever, args=(3600,), daemon=True).start()   # asleep until a request comes
