"""先用 .venv/bin/python packaging/macos/build.py 构建，再运行此脚本生成 DMG 和独立签名。"""
import hashlib
from pathlib import Path
import plistlib
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend import mac_update as update


def main():
    app = ROOT / "dist" / update.APP
    version = plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
    image = app.parent / update.filename(version)
    if image.exists():
        sys.exit(f"请先移走已有安装包 {image}")
    update.validate_app(app, version)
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
    print(image, digest)


if __name__ == "__main__":
    main()
