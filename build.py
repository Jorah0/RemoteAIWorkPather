"""Builds, signs and tries dist/Pather-Setup.exe:  python build.py        (needs PyInstaller)
It is the program and its installer in one file."""
import base64, hashlib, http.client, json, os, pathlib, socket, subprocess, sys, tempfile, time
import pather, update

HERE = pathlib.Path(__file__).resolve().parent
EXE, SIG, CER = HERE / "dist" / update.ASSET, HERE / "dist" / update.SIG, HERE / "pather.cer"
SIGN = pathlib.Path.home() / ".claude" / "hooks" / "signed-push.py"
UNUSED = ["ssl", "_ssl", "tkinter", "unittest", "pydoc", "sqlite3", "lzma", "bz2", "decimal", "_decimal", "multiprocessing", "asyncio", "xml", "test", "setuptools", "pip",
          "numpy", "PIL"]


def icon():
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (256, 256))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, 255, 255), 56, "#176b45")
    d.line((56, 128, 116, 128), fill="white", width=22)
    d.line((116, 128, 190, 68), fill="white", width=22)
    d.line((116, 128, 190, 188), fill="#8fd3b1", width=22)
    for x, y, c in ((56, 128, "white"), (194, 66, "white"), (194, 190, "#8fd3b1")):
        d.ellipse((x - 26, y - 26, x + 26, y + 26), fill=c)
    im.save(HERE / "pather.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 256)])


def build():
    if not (HERE / "pather.ico").exists():
        icon()
    v = update.version(pather.VERSION)
    info = HERE / "build" / "version.txt"
    info.parent.mkdir(exist_ok=True)
    text = {"FileDescription": "Pather", "ProductName": "Pather", "FileVersion": pather.VERSION, "ProductVersion": pather.VERSION, "OriginalFilename": update.ASSET}
    info.write_text(f"VSVersionInfo(ffi=FixedFileInfo(filevers={(*v, 0)}, prodvers={(*v, 0)}), kids=[StringFileInfo([StringTable('040904B0', "
                    f"{[f'StringStruct({k!r}, {x!r})' for k, x in text.items()]})]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])"
                    .replace('"StringStruct', "StringStruct").replace(')"', ")"), "utf-8")
    data = [a for n in ("pather.py", "update.py", "ui.html", "pather.cer") if (HERE / n).exists() for a in ("--add-data", f"{HERE / n}{os.pathsep}.")]
    subprocess.run([sys.executable, "-m", "PyInstaller", "--onefile", "--noconsole", "--noconfirm", "--log-level", "ERROR", "--name", EXE.stem,
                    "--icon", str(HERE / "pather.ico"), "--version-file", str(info), "--specpath", str(HERE / "build"), "--workpath", str(HERE / "build"),
                    "--distpath", str(EXE.parent), *data, *(a for m in UNUSED for a in ("--exclude-module", m)), str(HERE / "app.py")], check=True, cwd=HERE)
    subprocess.run([sys.executable, str(SIGN), "sign", *([] if CER.exists() else ["--new"]), "--as", "Pather", str(EXE)], check=True)


def powershell(script, **env):
    env = {k: v for k, v in os.environ.items() if k.lower() != "psmodulepath"} | env
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference='Stop'; " + script], capture_output=True, text=True, env=env, check=True)
    return base64.b64decode(p.stdout)


def sign_update():
    """The signature an installed copy asks for: of the whole file and its version. The key is used inside the Windows store."""
    SIG.write_bytes(powershell("$c = Get-Item ('Cert:\\CurrentUser\\My\\' + $env:THUMB); $k = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($c); "
                               "[Convert]::ToBase64String($k.SignData([Text.Encoding]::ASCII.GetBytes($env:SAID), 'SHA256', [Security.Cryptography.RSASignaturePadding]::Pkcs1))",
                               THUMB=hashlib.sha1(CER.read_bytes()).hexdigest().upper(), SAID=update.statement(EXE, "v" + pather.VERSION).decode()))


def try_it():
    """The built file, on ports and folders of its own: it starts, shows its page, and would take itself as an update."""
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        env = os.environ | {"PATHER_PORT": str(port), "PATHER_HOME": d, "LOCALAPPDATA": d, "APPDATA": d}
        p = subprocess.Popen([str(EXE), "--background"], env=env)
        try:
            began, page = time.time(), None
            while not page and time.time() - began < 30:
                try:
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    c.request("GET", "/pather/api/state", headers={"X-Pather": "1"})
                    state = json.loads(c.getresponse().read())
                    c.request("GET", "/pather/")
                    page = c.getresponse().read()
                except OSError:
                    time.sleep(.1)
            assert page and b"<title>Pather</title>" in page and state["version"] == pather.VERSION, "the built program does not answer"
            print(f"answers {time.time() - began:.1f} s after its start; {EXE.stat().st_size / 1e6:.1f} MB")
            c.request("POST", "/pather/api/quit", "{}", {"X-Pather": "1"})
            c.getresponse().read()
            p.wait(15)
        finally:
            if p.poll() is None:
                p.kill()
    update.prove(EXE, SIG, "v" + pather.VERSION, CER.read_bytes())
    print("signed, and an installed copy would take it as an update")


if __name__ == "__main__":
    if "--try" in sys.argv:   # only what is built already
        sys.exit(try_it())
    build()
    if not CER.exists():   # the first time: its own certificate has to be inside it
        CER.write_bytes(powershell("[Convert]::ToBase64String((Get-AuthenticodeSignature -LiteralPath $env:FILE).SignerCertificate.RawData)", FILE=str(EXE)))
        build()
    sign_update()
    try_it()
