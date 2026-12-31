import hashlib
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

if sys.platform == "darwin":
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from backend import mac_update as update, mac_install


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.version = "2.10"
        self.name = update.filename(self.version)
        self.release = update.Release(self.version, 4)

    def test_only_complete_newer_stable_release(self):
        data = dict(tag_name="v2.10", assets=[
            dict(name=self.name, state="uploaded", size=4),
            dict(name=self.name+".sig", state="uploaded", size=64)])
        self.assertEqual(update.parse_release(data, "2.9"), self.release)
        self.assertTrue(self.release.url.endswith("/v2.10/"+self.name))
        for version in ("2.10", "3.0"):
            self.assertIsNone(update.parse_release(data, version))
        for flag in ("draft", "prerelease"):
            self.assertIsNone(update.parse_release({**data, flag: True}, "2.3"))
        for tag in ("v2.10.0", "v2", "v02.10", "v1/2/3", "v2.10-beta", "v../../2.4.0"):
            with self.assertRaises(update.UpdateError):
                update.parse_release(dict(data, tag_name=tag), "2.3")
        data["assets"].pop()
        with self.assertRaises(update.UpdateError):
            update.parse_release(data, "2.3")

    def response(self, data):
        value = MagicMock()
        value.__enter__.return_value = value
        value.is_redirect = False
        value.iter_content.return_value = [data]
        return value

    def test_signed_download_and_tampering(self):
        key = Ed25519PrivateKey.generate()
        self.enterContext(patch.object(update, "PUBLIC_KEY", key.public_key().public_bytes_raw()))
        digest = hashlib.sha256(b"data").hexdigest()
        sig = key.sign(update.signature_payload(self.name, digest))
        session = MagicMock()
        for image in (b"xxxx", b"dat", b"extra", b"data"):
            session.get.side_effect = [self.response(sig), self.response(image)]
            directory = self.root / image.decode()
            directory.mkdir()
            args = (session, self.release, directory, MagicMock(), MagicMock())
            if image == b"data":
                self.assertEqual(update.fetch_image(*args).read_bytes(), image)
            else:
                with self.assertRaises(update.UpdateError):
                    update.fetch_image(*args)

    def test_reject_external_redirect(self):
        session = MagicMock()
        redirect = self.response(b"")
        redirect.is_redirect = True
        redirect.headers = {"Location": "https://github.com.example.org/file"}
        session.get.return_value = redirect
        with self.assertRaises(update.UpdateError):
            update.fetch_image(session, self.release, self.root, MagicMock(), MagicMock())
        self.assertEqual(session.get.call_count, 1)

    def test_stage_removes_empty_mount_directory(self):
        installed = self.root/update.APP
        installed.mkdir()

        def fetch(session, release, work, report, check):
            image = work/self.name
            image.touch()
            return image

        def run(cmd, **kwargs):
            if cmd[0] == "/usr/bin/ditto":
                cmd[2].mkdir()

        with patch.object(update, "fetch_image", fetch), patch.object(update, "validate_app"), \
                patch.object(update.subprocess, "run", run), \
                patch.object(update.shutil, "disk_usage", return_value=MagicMock(free=2**34)):
            work = update.stage(None, self.release, installed, MagicMock(), MagicMock())
        self.assertEqual(list(work.iterdir()), [work/update.APP])

    def test_wrong_app_or_version(self):
        contents = self.root / "Contents"
        contents.mkdir()
        for bundle, version in (("other", self.version), (update.APP_ID, "1.2.3")):
            (contents / "Info.plist").write_bytes(plistlib.dumps(dict(
                CFBundleExecutable=update.MAC_APP_NAME, CFBundleIdentifier=bundle,
                CFBundleShortVersionString=version)))
            with self.assertRaises(update.UpdateError):
                update.validate_app(self.root, self.version)

    def test_atomic_swap_rolls_back_when_reopen_fails(self):
        app, work = self.root/update.APP, self.root/".subtitle-update-test"
        fresh = work/app.name
        app.mkdir()
        fresh.mkdir(parents=True)
        old, new = app.stat().st_ino, fresh.stat().st_ino
        with patch.object(mac_install, "reopen", side_effect=OSError), self.assertRaises(OSError):
            mac_install.install(app, work, old, new)
        self.assertEqual(app.stat().st_ino, old)
        self.assertEqual(fresh.stat().st_ino, new)
        with self.assertRaises(RuntimeError):
            mac_install.install(app, work, new, old)
