"""从指定 GitHub 仓库获取正式版。验签后才能挂载磁盘映像。"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from backend.branding import APP_ID, MAC_APP_NAME, MAC_REPOSITORY

LATEST = f"https://api.github.com/repos/{MAC_REPOSITORY}/releases/latest"
RELEASES = f"https://github.com/{MAC_REPOSITORY}/releases"
PUBLIC_KEY = bytes.fromhex("f77ec489d9f896c3b0238ff84dbfb02d30991a2558a11cf707cde4dd6b6a1997")
APP = MAC_APP_NAME + ".app"


class UpdateError(Exception):
    pass


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})", value):
        raise UpdateError("无法识别发布版本号。")
    return tuple(map(int, value.split(".")))


def filename(version):
    version_tuple(version)
    return f"SubtitleWorkshop-{version}-macOS-arm64.dmg"


def signature_payload(name, sha256):
    return f"{name}\n{sha256}\n".encode("ascii")


@dataclass(frozen=True)
class Release:
    version: str
    size: int

    @property
    def url(self):
        return f"{RELEASES}/download/v{self.version}/{filename(self.version)}"


def parse_release(data, current):
    tag = data.get("tag_name", "")
    if data.get("draft") or data.get("prerelease"):
        return None
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("GitHub 返回了未知版本。")
    version = tag[1:]
    if version_tuple(version) <= version_tuple(current):
        return None
    name = filename(version)
    assets = {a["name"]: a["size"] for a in data["assets"] if a.get("state") == "uploaded"}
    size = assets.get(name, 0)
    if not isinstance(size, int) or not 0 < size <= 2**31 or assets.get(name+".sig") != 64:
        raise UpdateError(f"v{version} 缺少适用的安装包或签名，请稍后重试。")
    return Release(version, size)


def latest(session, current):
    with session.get(LATEST, timeout=(8, 15), allow_redirects=False) as response:
        if response.status_code == 404:
            raise UpdateError("仓库暂无可访问的正式版本。")
        if response.status_code in (403, 429):
            raise UpdateError("GitHub 暂时限制了请求，请稍后重试。")
        response.raise_for_status()
        return parse_release(response.json(), current)


def download(session, url, expected, write, check):
    # 下载地址只由固定仓库和数字版本号构造。仅允许 GitHub 的 HTTPS 资源跳转。
    for _ in range(5):
        check()
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {
                "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}:
            raise UpdateError("安装包下载地址异常。")
        with session.get(url, stream=True, allow_redirects=False, timeout=(10, 30)) as response:
            if response.is_redirect:
                url = response.headers["Location"]
                continue
            response.raise_for_status()
            total = 0
            for chunk in response.iter_content(512*1024):
                check()
                total += len(chunk)
                if total > expected:
                    raise UpdateError("下载大小异常，已停止更新。")
                write(chunk)
            if total != expected:
                raise UpdateError("下载不完整，请重试。")
            return
    raise UpdateError("安装包下载跳转过多。")


def fetch_image(session, release, directory, report, check):
    path = directory/filename(release.version)
    signature = bytearray()
    download(session, release.url+".sig", 64, signature.extend, check)
    digest = hashlib.sha256()
    with path.open("xb") as file:
        def write(chunk):
            digest.update(chunk)
            file.write(chunk)
            report(f"下载 v{release.version} · {file.tell() * 100 // release.size}%")
        download(session, release.url, release.size, write, check)
    report("正在验证更新签名…")
    try:
        Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(
            bytes(signature), signature_payload(path.name, digest.hexdigest()))
    except InvalidSignature as exc:
        raise UpdateError("安装包签名不匹配，已停止更新。") from exc
    return path


def validate_app(app, version):
    if app.is_symlink() or not app.is_dir() or (app/"Contents").is_symlink():
        raise UpdateError("磁盘映像中的应用无效。")
    info = plistlib.loads((app/"Contents/Info.plist").read_bytes())
    if (info.get("CFBundleIdentifier") != APP_ID or info.get("CFBundleExecutable") != MAC_APP_NAME
            or info.get("CFBundleShortVersionString") != version):
        raise UpdateError("安装包标识或版本不匹配。")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True, timeout=180)


def stage(session, release, installed, report, check):
    if installed.name != APP or installed.is_symlink() or not os.access(installed.parent, os.W_OK):
        raise UpdateError("此位置不能自动安装，请从发布页下载并拖入「应用程序」。")
    if shutil.disk_usage(installed.parent).free < release.size + 3*1024**3:
        raise UpdateError("安装空间不足，请预留安装包大小和另外 3 GB。")
    work = Path(tempfile.mkdtemp(prefix=".subtitle-update-", dir=installed.parent))
    try:
        image = fetch_image(session, release, work, report, check)
        check()
        report("正在验证并准备安装…")
        mount = work/"image"
        mount.mkdir()
        subprocess.run(["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-noautoopen",
                        "-mountpoint", mount, image], check=True, timeout=180, stdout=subprocess.DEVNULL)
        try:
            check()
            source = mount/APP
            validate_app(source, release.version)
            check()
            subprocess.run(["/usr/bin/ditto", source, work/APP], check=True, timeout=600)
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", mount], check=True, timeout=90,
                           stdout=subprocess.DEVNULL)
        # hdiutil 会保留调用方创建的空挂载点。安装助手只应收到新版应用。
        if mount.exists():
            mount.rmdir()
        image.unlink()
        check()
        validate_app(work/APP, release.version)
        check()
        return work
    except Exception:
        # 不跨越仍挂载着的只读映像做清理。
        if not os.path.ismount(work/"image"):
            shutil.rmtree(work, ignore_errors=True)
        raise


def launch_installer(installed, work, identity):
    if installed.stat().st_ino != identity:
        raise UpdateError("应用已更换，请重新检查更新。")
    script = Path(__file__).with_name("mac_install.py")
    subprocess.Popen([sys.executable, "-I", "-B", script, installed, work, str(os.getpid()),
                      str(identity), str((work/APP).stat().st_ino)], cwd=work, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
