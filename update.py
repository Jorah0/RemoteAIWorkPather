"""New versions of Pather, from its own GitHub releases. Looked for only when its page is open or its user asks."""
import hashlib, json, os, pathlib, re, secrets, shutil, subprocess, time

REPO, ASSET, SIG = "Jorah0/RemoteAIWorkPather", "Pather-Setup.exe", "Pather-Setup.exe.sig"
CERT = (pathlib.Path(__file__).resolve().parent / "pather.cer")
os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"   # a gh.exe among the downloads is not GitHub's
CERT = CERT.read_bytes() if CERT.exists() else b""   # the public half: what an update must be signed with
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)
seen = {"at": 0.0, "release": None}


def run(*args, timeout=60):
    p = subprocess.run(args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=QUIET)
    return p.returncode, p.stdout


def gh():
    return shutil.which("gh") or next((str(p) for p in [pathlib.Path(os.environ.get("ProgramFiles", ""), "GitHub CLI", "gh.exe")] if p.is_file()), None)


def curl():
    return str(pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")) if os.name == "nt" else "curl"


def version(text):
    m = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(\.0)?", text or "")
    return tuple(int(x) for x in m.groups()[:3]) if m else None


def read(said, mine):
    """The tag of the release GitHub names, when it is finished, newer, and has the program and its signature; else None."""
    if not isinstance(said, dict) or said.get("draft") or said.get("prerelease"):
        return None
    tag = said.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or not version(tag) or version(tag) <= version(mine):
        return None
    return tag if {ASSET, SIG} <= {a.get("name") for a in said.get("assets") or []} else None


def look(mine, fresh=False):
    """The newer release's tag or None. Once a day, unless asked."""
    if fresh or time.time() - seen["at"] > 86400:
        code, out = run(gh(), "api", f"repos/{REPO}/releases/latest") if gh() else (1, b"")
        if code:   # no GitHub sign-in here: works when the repository is public
            code, out = run(curl(), "-fsSL", "--proto", "=https", "-m", "30", f"https://api.github.com/repos/{REPO}/releases/latest")
        if code:
            raise ValueError("No release was found. Pather's repository is private or has none yet, or GitHub can't be reached.")
        seen.update(at=time.time(), release=read(json.loads(out), mine))
    return seen["release"]


def signed(sig, message, cert):
    """Whether this certificate's key signed the message: RSA, PKCS #1 v1.5 with SHA-256, compared whole."""
    m = re.search(rb"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x01\x01\x05\x00\x03\x82..\x00\x30\x82..\x02\x82(..)", cert, re.S)
    if not m:
        return False
    end = m.end() + int.from_bytes(m[1], "big")
    n, e = int.from_bytes(cert[m.end():end], "big"), int.from_bytes(cert[end + 2:end + 2 + cert[end + 1]], "big")
    size = (n.bit_length() + 7) // 8
    want = b"\0\1" + b"\xff" * (size - 54) + b"\0" + bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message).digest()
    return size >= 256 and e > 2 and len(sig) == size and pow(int.from_bytes(sig, "big"), e, n).to_bytes(size, "big") == want


def statement(file, tag):
    """What is signed: the whole file and the version it is, so nothing can be added and an old one can't be offered as new."""
    with open(file, "rb") as f:
        return f"Pather update {tag} {hashlib.file_digest(f, 'sha256').hexdigest()}".encode()


def prove(file, sig, tag, cert=None):
    """ValueError unless Pather's own certificate signed this very file as this version."""
    if not signed(pathlib.Path(sig).read_bytes(), statement(file, tag), CERT if cert is None else cert):
        raise ValueError("The download isn't signed by Pather's maker as this version. Nothing was changed.")


def apply(mine, home):
    """Downloads, checks and starts the new version's own setup, which takes this one's place."""
    tag = look(mine)
    if not tag:
        raise ValueError("This is the newest version.")
    for old in pathlib.Path(home).glob("update-*"):
        shutil.rmtree(old, ignore_errors=True)
    folder = pathlib.Path(home, "update-" + secrets.token_hex(8))
    folder.mkdir(parents=True)
    for name in (SIG, ASSET):
        file = folder / name
        code = run(gh(), "release", "download", tag, "-R", REPO, "-p", name, "-D", str(folder), timeout=900)[0] if gh() else 1
        if code or not file.exists():
            code = run(curl(), "-fsSL", "--proto", "=https", "-m", "900", "-o", str(file), f"https://github.com/{REPO}/releases/download/{tag}/{name}", timeout=930)[0]
        if code or not file.exists():
            raise ValueError("The new version couldn't be downloaded. Nothing was changed.")
    prove(folder / ASSET, folder / SIG, tag)
    subprocess.Popen([str(file), "--silent"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=QUIET, env={k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"})
    return tag
