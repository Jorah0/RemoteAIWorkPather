"""Which computer answers an app's AI request. Copy this file into the app: the app chooses, Pather only receives.

    base = route(address, model)      # just before each request; then ask base + "/api/chat" as always
    failed(base)                      # it broke off or gave an error: not chosen for a minute; ask HERE once instead

address, from the app's own settings:
    http://...     used as it is
    auto           the best computer that is ready and has the model: free before busy with AI, then the model already open,
                   the fewest answers being made, the largest graphics card
    pc:<name>      that linked computer while it is ready and has the model, else this one
Other computers are those linked in Denwright that share with this one. Only the standard library.
"""
import concurrent.futures, contextlib, http.client, json, os, pathlib, socket, threading, time

HERE = "http://127.0.0.1:11434"
WAIT = 4   # seconds a computer has to tell its status
_seen = {}   # address: (until when it counts, its status): a computer that is off is not waited for at every request


def linked():
    """[(name, address)] of the computers linked in Denwright, without asking whether they are on."""
    for folder in ("Denwright", "LinkLauncher"):   # Denwright's first name; an early installation still keeps its files there
        try:
            rows = json.loads(pathlib.Path(os.environ["LOCALAPPDATA"], folder, "ollama-links.json").read_text("utf-8-sig"))
            return [(str(r["name"]), f"http://127.0.0.1:{int(r['port'])}") for r in rows][:32]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return []


def failed(base):
    """Another computer didn't finish a request."""
    if base != HERE:
        _seen[base] = time.monotonic() + 60, None


def _status(base):
    until, known = _seen.get(base, (0, None))
    if time.monotonic() < until:
        return known
    known = _ask(base)
    _seen[base] = time.monotonic() + (3 if known else 60 if base != HERE else 0), known
    return known


def _ask(base):
    c, end = http.client.HTTPConnection("127.0.0.1", int(base.rsplit(":", 1)[1]), timeout=.4), None   # Windows takes two seconds to say that nobody listens

    def enough(sock):
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    try:
        c.connect()
        c.sock.settimeout(WAIT + 1)
        end = threading.Timer(WAIT, enough, (c.sock,))   # for the whole answer: a socket's own limit starts again at each letter
        end.daemon = True
        end.start()
        c.request("GET", "/pather/status")
        r = c.getresponse()
        d = json.loads(r.read(1 << 20))
        if r.status != 200 or any(type(d.get(k) or 0) not in (int, float) for k in ("active", "memory")):
            return None
        return {**d, **{k: [m for m in d.get(k) or [] if isinstance(m, str) and len(m) <= 200][:500] for k in ("models", "open", "vision")}}
    except (OSError, ValueError, AttributeError, TypeError, RecursionError, http.client.HTTPException):
        return None   # off, not lending, or without Pather
    finally:
        end and end.cancel()
        c.close()


def computers():
    """[(name, address, status or None)], this computer first with the name ""; for a list in the app's settings."""
    rows = [("", HERE), *linked()]
    with concurrent.futures.ThreadPoolExecutor(len(rows)) as pool:
        return [(n, b, s) for (n, b), s in zip(rows, pool.map(_status, [b for _, b in rows]))]


def route(address, model):
    want = str(address or "").strip()
    if want.lower() != "auto" and not want.lower().startswith("pc:"):
        return want or HERE
    name = model.lower() if ":" in model.rsplit("/", 1)[-1] else model.lower() + ":latest"
    ready = [(n, b, s) for n, b, s in computers() if s and s.get("ready") is True and name in s["models"]]
    if want.lower() != "auto":
        return next((b for n, b, _ in ready if n and n.lower() == want[3:].strip().lower()), HERE)
    ready.sort(key=lambda x: (x[2].get("load") != "free", name not in x[2]["open"], x[2].get("active") or 0, x[0] != "", -(x[2].get("memory") or 0)))
    return ready[0][1] if ready else HERE
