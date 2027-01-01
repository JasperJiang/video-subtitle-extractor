"""先用 .venv/bin/python packaging/macos/build.py 构建，再运行此脚本生成 DMG 和独立签名。"""
import hashlib
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend import mac_update as update
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bundle_privacy import verify_bundle


def create_artifacts(app, image):
    key_path = Path.home() / ".config/subtitle-workshop/update-ed25519.key"
    if key_path.stat().st_mode & 0o077:
        sys.exit("请将更新签名私钥的权限设为 600")
    key = Ed25519PrivateKey.from_private_bytes(key_path.read_bytes())
    if key.public_key().public_bytes_raw() != update.PUBLIC_KEY:
        sys.exit("签名私钥与应用内置公钥不匹配")
    subprocess.run(["uv", "run", "--no-project", "--with", "dmgbuild==1.6.7", "dmgbuild",
                    "-s", Path(__file__).with_name("dmg_settings.py"), "-D", f"app={app}",
                    update.MAC_APP_NAME, image], check=True)
    subprocess.run(["/usr/bin/hdiutil", "verify", image], check=True)
    with image.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    payload = update.signature_payload(image.name, digest)
    signature = key.sign(payload)
    key.public_key().verify(signature, payload)
    image.with_suffix(".dmg.sig").write_bytes(signature)
    return digest


def release(dist):
    app = dist / update.APP
    releases = dist / "releases"
    if dist.is_symlink() or releases.is_symlink():
        raise ValueError("发布目录不能是符号链接")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info.get("VSEDevelopmentBuild"):
        sys.exit("本机开发签名构建不能发布，请重新构建。")
    version = info["CFBundleShortVersionString"]
    name = update.filename(version)
    destination = releases / f"v{version}"
    # 兼容旧的平铺布局，已有安装包或单独的签名都不能覆盖。
    for path in (dist / name, dist / (name + ".sig"), destination):
        if path.exists() or path.is_symlink():
            sys.exit(f"该版本已有发布产物，已保留 {path}")
    update.validate_app(app, version)
    verify_bundle(app)
    releases.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".release-", dir=releases) as tmp:
        staged = Path(tmp) / destination.name
        staged.mkdir()
        digest = create_artifacts(app, staged / name)
        # 映像和签名都验证完成后，再一次性发布整个目录。
        staged.rename(destination)
    return destination / name, digest


if __name__ == "__main__":
    print(*release(ROOT / "dist"))
