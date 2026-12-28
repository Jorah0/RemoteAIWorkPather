"""Pather.exe. Run from anywhere it installs itself for this user; installed, it opens its page.

    --silent       install without asking        --background   be the receiver (starts at sign-in)
    --hold         "I'm using this computer"      --uninstall    remove the program, keep the settings
"""
import contextlib, ctypes, http.client, json, os, pathlib, shutil, socket, subprocess, sys, time
import pather

FOLDER = pathlib.Path(os.environ.get("LOCALAPPDATA", pathlib.Path.home()), "Programs", "Pather")
EXE = FOLDER / "Pather.exe"
MENU = pathlib.Path(os.environ.get("APPDATA", pathlib.Path.home()), "Microsoft", "Windows", "Start Menu", "Programs")
SHORTCUTS = {"Pather.lnk": "", "Pather - I'm using this computer.lnk": "--hold"}
FILES = ("pather.py", "update.py", "ui.html", "pather.cer")   # beside the exe: a program that already runs Python can be the receiver itself
RUN_KEY, GONE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run", r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Pather"
LEND_ONLY_PORT = pather.GUEST_PORT + 1
SYSTEM = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32")   # by their full names: a file beside the setup may have theirs
POWERSHELL, CMD = str(SYSTEM / "WindowsPowerShell" / "v1.0" / "powershell.exe"), str(SYSTEM / "cmd.exe")
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOSTED = FOLDER / "hosted-by"   # written by a program that runs the receiver itself at sign-in (Colibri): two would race for the port


def call(method, path, body=None, port=pather.PORT, timeout=5):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=.4)   # Windows takes two seconds to say that nobody listens
    try:
        c.connect()
        c.sock.settimeout(timeout)
        c.request(method, "/pather/api/" + path, json.dumps(body) if body is not None else None, {"X-Pather": "1"})
        r = c.getresponse()
        d = json.loads(r.read())
        return d if r.status == 200 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        c.close()


def running():
    """(port, what it says of itself) of the receiver that runs here, or None."""
    for port in (pather.PORT, LEND_ONLY_PORT):
        if (d := call("GET", "hello", port=port)) and "version" in d:
            return port, d
    return None


def start():
    if HOSTED.exists() and not running():
        raise RuntimeError(f"{HOSTED.read_text('utf-8').strip()} runs Pather on this computer. It starts with it, at your next sign-in.")
    if not running():
        subprocess.Popen([str(EXE), "--background"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=FOLDER, creationflags=QUIET, env=clean())
    for _ in range(80):
        if at := running():
            return at[0]
        time.sleep(.25)
    raise RuntimeError(f"Pather did not start. {pather.Receiver().home / 'pather.log'} says why.")


def clean():
    """A new copy of a one-file program must not think it is part of this one."""
    return {k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"} | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}


def links(make):
    script = "$s = New-Object -ComObject WScript.Shell; foreach ($x in ($env:PATHER_LINKS | ConvertFrom-Json)) { $l = $s.CreateShortcut($x.at); " \
             "$l.TargetPath = $x.exe; $l.Arguments = $x.args; $l.WorkingDirectory = $x.dir; $l.Save() }"
    if not make:
        for n in SHORTCUTS:
            (MENU / n).unlink(missing_ok=True)
        return
    rows = [{"at": str(MENU / n), "exe": str(EXE), "args": a, "dir": str(FOLDER)} for n, a in SHORTCUTS.items()]
    env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"} | {"PATHER_LINKS": json.dumps(rows)}
    subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script], env=env, timeout=60, check=True,
                   capture_output=True, creationflags=QUIET)


def quit_running(patience=20):
    """Ends the receiver if it is this program, after the answers it is making; one inside another program is left alone.
    True when that one is another's."""
    at = running()
    if not at:
        return False
    if not at[1]["own"]:
        return True
    for _ in range(patience * 4):
        call("POST", "quit", {}, at[0])   # refused while an answer is being made
        time.sleep(.5)
        if not running():
            return False
    raise RuntimeError("Pather is making an answer. Try again when it is done.")


def install(patience=20):
    import winreg
    me = pathlib.Path(sys.executable)
    FOLDER.mkdir(parents=True, exist_ok=True)
    others = quit_running(patience) or HOSTED.exists()
    old = EXE.with_suffix(".old")
    with contextlib.suppress(OSError):
        old.unlink(missing_ok=True)
    if EXE.exists():
        os.replace(EXE, old)   # a running program can be renamed, not replaced
    try:
        shutil.copyfile(me, EXE)
    except OSError:
        if old.exists():
            os.replace(old, EXE)
        raise
    for n in FILES:
        new = FOLDER / (n + ".new")
        shutil.copyfile(pather.HERE / n, new)
        os.replace(new, FOLDER / n)
    links(True)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if others:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(k, "Pather")
        else:
            winreg.SetValueEx(k, "Pather", 0, winreg.REG_SZ, f'"{EXE}" --background')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, GONE_KEY) as k:
        for name, v in {"DisplayName": "Pather", "DisplayVersion": pather.VERSION, "Publisher": "Pather", "DisplayIcon": str(EXE),
                        "InstallLocation": str(FOLDER), "UninstallString": f'"{EXE}" --uninstall'}.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, v)
        for name in ("NoModify", "NoRepair"):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, EXE.stat().st_size // 1024)


def uninstall():
    import winreg
    if at := running():
        if at[1]["own"]:
            for _ in range(40):   # an answer may be being made
                if call("POST", "close", {}, at[0], 60):
                    break
                time.sleep(.5)
    quit_running()
    links(False)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k, contextlib.suppress(FileNotFoundError):
        winreg.DeleteValue(k, "Pather")
    with contextlib.suppress(FileNotFoundError):
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, GONE_KEY)
    for n in (*FILES, HOSTED.name):
        (FOLDER / n).unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        EXE.with_suffix(".old").unlink(missing_ok=True)
    # this program can't delete itself while it runs: a moment later, by its full name, and the folder only when empty
    subprocess.Popen(f'"{CMD}" /d /c "{SYSTEM / "PING.EXE"}" -n 4 127.0.0.1 >nul & del "{EXE}" & rmdir "{FOLDER}"', creationflags=QUIET, cwd=os.environ["SystemRoot"], env=clean())


def receive():
    """The receiver, until it is told to end."""
    home = pather.Receiver().home
    home.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        log_file = home / "pather.log"
        if log_file.exists() and log_file.stat().st_size > 1 << 20:
            os.replace(log_file, home / "pather.old.log")
        sys.stdout = sys.stderr = open(log_file, "a", encoding="utf-8", buffering=1)

    def log(msg):
        print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)
    if running() or HOSTED.exists():
        return log("another program runs Pather here")
    at = [pather.BACK_PORT]
    r = pather.Receiver(back=lambda: ("127.0.0.1", at[0]), log=log)
    r.own = True

    def ready():
        with contextlib.suppress(OSError), socket.create_connection(r.back(), .5):
            return
        exe = shutil.which("ollama") or str(pathlib.Path(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"))
        subprocess.Popen([exe, "serve"], env=clean() | {"OLLAMA_HOST": f"127.0.0.1:{at[0]}"}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=QUIET)
        for _ in range(100):
            with contextlib.suppress(OSError), socket.create_connection(r.back(), .25):
                return
            time.sleep(.15)
        raise RuntimeError("Ollama did not start")
    try:
        srv = pather.serve(r)
        r.start = ready
    except OSError:   # Ollama itself has the port: this computer can still lend, and has its page
        at[0], r.lend_only = pather.PORT, True
        try:
            r.ask("GET", "/api/version")
        except (OSError, ValueError) as e:
            return log(f"port {pather.PORT} is taken by something that isn't Ollama: {e}")
        srv = pather.serve(r, LEND_ONLY_PORT)
    log(f"Pather {pather.VERSION}: http://127.0.0.1:{srv.server_address[1]}/pather/")
    pather.lend_too(r)
    r.adopt()
    srv.serve_forever(3600)   # asleep until a request comes


def edge():
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError), winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
            return winreg.QueryValueEx(k, "")[0]
    return None


def show(page):
    """A window of its own, by the Edge that Windows has; without it a tab in the browser."""
    try:
        subprocess.Popen([edge() or "", f"--app={page}", "--window-size=1120,900"], cwd=SYSTEM, env=clean())
    except (OSError, ValueError):
        os.startfile(page)


def box(text, kind=0x40):
    return ctypes.windll.user32.MessageBoxW(None, text, "Pather", kind | 0x10000)


def main():
    args = sys.argv[1:]
    if "--background" in args or not getattr(sys, "frozen", False):
        return receive()
    here = pathlib.Path(sys.executable).resolve() == EXE.resolve()
    try:
        if "--uninstall" in args:
            if "--silent" in args or box("Remove Pather?\n\nYour settings stay, and so do your models.", 0x24) == 6:
                uninstall()
            return
        if not here:
            if "--silent" not in args and box(f"Install Pather {pather.VERSION} for this user?\n\nIt starts at sign-in and sleeps until an app asks. "
                                              "Nothing leaves this computer until you allow it.", 0x24) != 6:
                return
            install(900 if "--silent" in args else 20)
            if "--silent" in args and HOSTED.exists():
                return
        port = start()
        if "--hold" in args:
            call("POST", "hold", {"on": True}, port, 60)
        if "--silent" not in args:
            show(f"http://127.0.0.1:{port}/pather/")
    except Exception as e:
        if not here and EXE.exists():   # the version that was there goes on
            with contextlib.suppress(Exception):
                start()
        with contextlib.suppress(OSError), open(pather.Receiver().home / "pather.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} setup {pather.VERSION}: {e}\n")
        if "--silent" in args:
            sys.exit(f"{e}")
        box(f"That didn't work.\n\n{e}", 0x10)


if __name__ == "__main__":
    main()
