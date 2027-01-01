"""本地构建、安装和分发共用的 macOS 应用隐私检查。"""
import os
from pathlib import Path
import pwd
import subprocess
import sys


PRIVATE_NAMES = {
    ".env", ".netrc", ".npmrc", ".pypirc", ".ssh", ".aws", ".git", ".ds_store",
    "id_rsa", "id_ed25519", "id_ecdsa", "migration-preview.ini", "config.json",
    "direct_url.json", "credentials", "credentials.json", "cookies.txt", "token.json",
}
PRIVATE_SUFFIXES = (
    ".key", ".p8", ".p12", ".pfx", ".mobileprovision", ".provisionprofile",
    ".keychain", ".keychain-db", ".sqlite", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".log",
)
PRIVATE_KEY_HEADERS = (b"-----BEGIN PRIVATE KEY-----", b"-----BEGIN OPENSSH PRIVATE KEY-----",
                       b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN EC PRIVATE KEY-----",
                       b"-----BEGIN ENCRYPTED PRIVATE KEY-----")


def local_markers():
    # 依赖可能带有上游构建机的调试路径，只检查本机路径和个人开发签名。
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    markers = {b"Apple Development:", b"iPhone Developer:", b"Mac Developer:"}
    if home.is_absolute() and home.parent != home:
        markers.add(os.fsencode(home) + b"/")
    temp = os.environ.get("TMPDIR", "")
    if temp.startswith(("/var/folders/", "/private/var/folders/")):
        markers.add(os.fsencode(temp.removeprefix("/private").rstrip("/")))
    return markers


def check_files(app):
    root = app.resolve(strict=True)
    markers = local_markers()
    project = root / "Contents/Resources/app"
    overlap = max(map(len, (*markers, *PRIVATE_KEY_HEADERS))) - 1
    for path in root.rglob("*"):
        name = path.name.lower()
        if (name in PRIVATE_NAMES or name.startswith(".env.") or name.endswith(PRIVATE_SUFFIXES)
                or path.is_relative_to(project) and name.endswith((".pem", ".db", ".sqlite-journal", ".cer"))):
            raise ValueError(f"应用中存在本地数据或凭据文件 · {path.relative_to(root)}")
        if path.is_symlink():
            if path.readlink().is_absolute() or not path.resolve(strict=True).is_relative_to(root):
                raise ValueError(f"应用包含外部链接 · {path.relative_to(root)}")
            continue
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"应用中存在非常规文件 · {path.relative_to(root)}")
        with path.open("rb") as file:
            patterns = (*markers, *PRIVATE_KEY_HEADERS) if path.is_relative_to(project) else markers
            tail = b""
            while block := file.read(1024 * 1024):
                data = tail + block
                if any(marker in data for marker in patterns):
                    raise ValueError(f"检测到本机路径、个人开发证书或密钥 · {path.relative_to(root)}")
                tail = data[-overlap:]


def verify_bundle(app):
    if app.is_symlink() or not app.is_dir():
        raise ValueError("应用路径无效")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
    signature = subprocess.run(["/usr/bin/codesign", "-dvv", app], check=True,
                               capture_output=True, text=True).stderr.splitlines()
    if ("Signature=adhoc" not in signature or "TeamIdentifier=not set" not in signature
            or any(line.startswith("Authority=") for line in signature)):
        raise ValueError("只允许不含个人证书和团队身份的 ad hoc 签名")
    check_files(app)


if __name__ == "__main__":
    verify_bundle(Path(sys.argv[1]))
    print("签名与包内隐私检查通过")
