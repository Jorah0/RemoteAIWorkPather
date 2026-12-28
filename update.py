"""New versions of Pather, from its own GitHub releases. Looked for only when its page is open or its user asks."""
import base64, hashlib, json, os, pathlib, re, secrets, shutil, subprocess, time

REPO, ASSET = "Jorah0/RemoteAIWorkPather", "Pather-Setup.exe"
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
    """The release GitHub names, when it is finished, newer, and has a checksum for its file; else None."""
    if not isinstance(said, dict) or said.get("draft") or said.get("prerelease"):
        return None
    tag = said.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or not version(tag) or version(tag) <= version(mine):
        return None
    for a in said.get("assets") or []:
        m = re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest")))
        if a.get("name") == ASSET and m:
            return {"tag": tag, "sha256": m[1]}
    return None


def look(mine, fresh=False):
    """The newer release or None. Once a day, unless asked."""
    if fresh or time.time() - seen["at"] > 86400:
        code, out = run(gh(), "api", f"repos/{REPO}/releases/latest") if gh() else (1, b"")
        if code:   # no GitHub sign-in here: works when the repository is public
            code, out = run(curl(), "-fsSL", "--proto", "=https", "-m", "30", f"https://api.github.com/repos/{REPO}/releases/latest")
        if code:
            raise ValueError("No release was found. Pather's repository is private or has none yet, or GitHub can't be reached.")
        seen.update(at=time.time(), release=read(json.loads(out), mine))
    return seen["release"]


def signature(file):
    """(status, certificate, version) as Windows reads them from the file."""
    code = ("$ErrorActionPreference='Stop'; $g = Get-AuthenticodeSignature -LiteralPath $env:PATHER_FILE; $g.Status; "
            "if ($g.SignerCertificate) { [Convert]::ToBase64String($g.SignerCertificate.RawData) } else { '-' }; "
            "$v = (Get-Item -LiteralPath $env:PATHER_FILE).VersionInfo; \"$($v.FileMajorPart).$($v.FileMinorPart).$($v.FileBuildPart)\"")
    env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"} | {"PATHER_FILE": str(file)}
    shell = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    p = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(code.encode("utf-16-le")).decode()],
                       capture_output=True, text=True, timeout=60, env=env, creationflags=QUIET)
    lines = p.stdout.split()
    if p.returncode or len(lines) != 3:
        raise ValueError("The signature could not be read. Nothing was changed.")
    return lines[0], b"" if lines[1] == "-" else base64.b64decode(lines[1]), lines[2]


def ends_signed(data):
    """Whether a program's signature is the very end of the file. Windows still calls it intact when more was put after it."""
    def num(at, size=4):
        return int.from_bytes(data[at:at + size], "little")
    head = num(60) + 24
    kind = num(head, 2)
    if data[:2] != b"MZ" or data[head - 24:head - 20] != b"PE\0\0" or kind not in (0x10b, 0x20b):
        return False
    where = head + (144 if kind == 0x20b else 128)   # the table of certificates
    at, size = num(where), num(where + 4)
    if size < 16 or at + size != len(data) or num(at) != size or data[at + 8] != 0x30 or not data[at + 9] & 0x80:
        return False
    more = data[at + 9] & 0x7f   # the signature says its own length
    left = data[at + 10 + more + int.from_bytes(data[at + 10:at + 10 + more], "big"):]
    return len(left) < 8 and not any(left)


def prove(file, release, cert=None):
    """ValueError unless this is the file GitHub named, signed with Pather's own certificate, and the version it is called."""
    cert = CERT if cert is None else cert
    with open(file, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != release["sha256"]:
            raise ValueError("The download doesn't match GitHub's checksum. Nothing was changed.")
    status, signer, ver = signature(file)
    # UnknownError: intact, but its maker isn't in Windows' trusted list; which maker it must be is checked here
    if not cert or status not in ("Valid", "UnknownError") or signer != cert:
        raise ValueError("The download isn't signed by Pather's maker. Nothing was changed.")
    if cert == CERT and not ends_signed(pathlib.Path(file).read_bytes()):
        raise ValueError("Something was added to the download after it was signed. Nothing was changed.")
    if version(ver) != version(release["tag"]):   # signed with the file: an old one can't be offered as new
        raise ValueError("The download isn't the version it is called. Nothing was changed.")


def apply(mine, home):
    """Downloads, checks and starts the new version's own setup, which takes this one's place."""
    release = look(mine)
    if not release:
        raise ValueError("This is the newest version.")
    for old in pathlib.Path(home).glob("update-*"):
        shutil.rmtree(old, ignore_errors=True)
    folder = pathlib.Path(home, "update-" + secrets.token_hex(8))
    folder.mkdir(parents=True)
    file = folder / ASSET
    code = run(gh(), "release", "download", release["tag"], "-R", REPO, "-p", ASSET, "-D", str(folder), timeout=900)[0] if gh() else 1
    if code or not file.exists():
        code = run(curl(), "-fsSL", "--proto", "=https", "-m", "900", "-o", str(file),
                   f"https://github.com/{REPO}/releases/download/{release['tag']}/{ASSET}", timeout=930)[0]
    if code or not file.exists():
        raise ValueError("The new version couldn't be downloaded. Nothing was changed.")
    prove(file, release)
    subprocess.Popen([str(file), "--silent"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=QUIET, env={k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"})
    return release["tag"]
