"""只在临时目录测试 macOS 构建和发布，不使用正式签名私钥。"""
import importlib.util
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


def load_script(name):
    path = Path(__file__).resolve().parents[1] / "packaging/macos" / (name + ".py")
    spec = importlib.util.spec_from_file_location("macos_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if sys.platform == "darwin":
    privacy = load_script("bundle_privacy")
    build = load_script("build")
    release = load_script("release")


@unittest.skipUnless(sys.platform == "darwin", "macOS")
class PackagingTest(unittest.TestCase):
    def setUp(self):
        self.dist = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dist"
        self.app = self.dist / release.update.APP
        self.name = release.update.filename("2.3")
        self.builder = self.enterContext(patch.object(build, "build", side_effect=self.make_app))

    def make_app(self, app, *, development=False):
        binary = app / "Contents/MacOS" / build.NAME
        binary.parent.mkdir(parents=True)
        shutil.copyfile("/usr/bin/true", binary)
        binary.chmod(0o755)
        info = dict(CFBundleIdentifier=build.ID, CFBundleExecutable=build.NAME,
                    CFBundlePackageType="APPL", CFBundleShortVersionString="2.3", VSEDevelopmentBuild=development)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", app],
                       check=True, capture_output=True)

    def test_repeated_build_only_replaces_local_app(self):
        self.assertEqual(build.build_local(self.dist), self.app)
        old = self.app.stat().st_ino
        trial = self.dist / "字幕工坊 OCR 试用版.app"
        trial.mkdir()
        image = self.dist / self.name
        signature = self.dist / (self.name + ".sig")
        image.write_bytes(b"image")
        signature.write_bytes(b"signature")
        build.build_local(self.dist)
        self.assertNotEqual(self.app.stat().st_ino, old)
        self.assertEqual(set(self.dist.iterdir()), {self.app, trial, image, signature})
        self.assertEqual(image.read_bytes(), b"image")
        self.assertEqual(signature.read_bytes(), b"signature")
        release.update.validate_app(self.app, "2.3")

    def test_failures_leave_original_in_place_and_remove_staging(self):
        self.make_app(self.app)
        old = self.app.stat().st_ino

        def corrupt(app, **kwargs):
            self.make_app(app)
            (app / "Contents/Info.plist").write_bytes(b"invalid")

        cases = [
            ("build", OSError("build failed"), OSError),
            ("verify", corrupt, subprocess.CalledProcessError),
            ("swap", self.make_app, OSError),
        ]
        for stage, builder, error in cases:
            with self.subTest(stage=stage), patch.object(build, "swap", side_effect=OSError) as swap:
                self.builder.side_effect = builder
                with self.assertRaises(error):
                    build.build_local(self.dist)
                self.assertEqual(swap.called, stage == "swap")
                self.assertEqual(self.app.stat().st_ino, old)
                self.assertEqual(list(self.dist.iterdir()), [self.app])
                release.update.validate_app(self.app, "2.3")

    def test_concurrent_replacement_is_preserved(self):
        self.make_app(self.app)
        other = self.dist.parent / "other.app"
        self.make_app(other)
        replacement = other.stat().st_ino

        def overlapping_build(app, **kwargs):
            self.make_app(app)
            build.swap(other, self.app)

        self.builder.side_effect = overlapping_build
        with self.assertRaises(RuntimeError):
            build.build_local(self.dist)
        self.assertEqual(self.app.stat().st_ino, replacement)
        self.assertEqual(list(self.dist.iterdir()), [self.app])

    def test_unrelated_directory_and_symlinks_are_preserved(self):
        self.app.mkdir(parents=True)
        with self.assertRaises(ValueError):
            build.build_local(self.dist)
        external = self.app.rename(self.dist.parent / "external")
        self.app.symlink_to(external)
        with self.assertRaises(ValueError):
            build.build_local(self.dist)
        self.assertTrue(self.app.is_symlink())
        alias = self.dist.parent / "alias"
        alias.symlink_to(self.dist)
        with self.assertRaises(ValueError):
            build.build_local(alias)
        self.builder.assert_not_called()

    def test_release_publishes_pair_together_and_protects_existing_version(self):
        self.make_app(self.app)
        releases = self.dist / "releases"

        def artifacts(app, image):
            image.write_bytes(b"dmg")
            if fail:
                raise OSError("signing failed")
            image.with_suffix(".dmg.sig").write_bytes(b"sig")
            return "digest"

        with patch.object(release, "create_artifacts", side_effect=artifacts):
            fail = True
            with self.assertRaises(OSError):
                release.release(self.dist)
            self.assertEqual(list(releases.iterdir()), [])
            fail = False
            image, digest = release.release(self.dist)
            self.assertEqual(image, releases / "v2.3" / self.name)
            self.assertEqual(digest, "digest")
            with self.assertRaises(SystemExit):
                release.release(self.dist)
            build.build_local(self.dist)
            self.assertEqual(image.read_bytes(), b"dmg")
            self.assertEqual(image.with_suffix(".dmg.sig").read_bytes(), b"sig")

    def test_development_build_never_enters_release(self):
        self.make_app(self.app, development=True)
        with patch.object(release, "create_artifacts") as create:
            with self.assertRaisesRegex(SystemExit, "开发签名"):
                release.release(self.dist)
            create.assert_not_called()

    def test_signature_identity_checked_even_without_development_marker(self):
        self.make_app(self.app)
        for info in ("Signature size=4800\nAuthority=Apple Development: Test", "",
                     "Signature=adhoc\nTeamIdentifier=TEAM"):
            with self.subTest(info=info), patch.object(privacy.subprocess, "run") as run:
                run.return_value.stderr = info
                with self.assertRaisesRegex(ValueError, "ad hoc"):
                    privacy.verify_bundle(self.app)
        with patch.object(release, "verify_bundle", side_effect=ValueError("个人证书")), \
                patch.object(release, "create_artifacts") as create:
            with self.assertRaisesRegex(ValueError, "个人证书"):
                release.release(self.dist)
            create.assert_not_called()

    def test_private_files_paths_keys_and_external_links_rejected(self):
        folder = self.app / "Contents/Resources/app"
        folder.mkdir(parents=True)
        (folder / "branding.py").write_text("com.jasperjiang.video-subtitle-extractor")
        privacy.check_files(self.app)
        for name, data in (("migration-queue.sqlite3", b""), (".env.local", b""),
                           ("config.json", b""), ("profile.p12", b""), ("sign.p8", b""),
                           ("test.txt", b"-----BEGIN PRIVATE KEY-----"),
                           ("helper", b"Apple Development: example"),
                           ("data", b"a" * (1024 * 1024 - 4) + b"/Users/example/project")):
            file = folder / name
            file.write_bytes(data)
            with self.subTest(name=name), patch.object(privacy, "local_markers",
                    return_value={b"/Users/example/", b"Apple Development:"}):
                with self.assertRaises(ValueError):
                    privacy.check_files(self.app)
            file.unlink()
        (folder / "other").symlink_to(self.dist.parent)
        with self.assertRaisesRegex(ValueError, "外部链接"):
            privacy.check_files(self.app)

    def test_privacy_failure_keeps_old_build(self):
        self.make_app(self.app)
        old = self.app.stat().st_ino
        with patch.object(build, "verify_bundle", side_effect=ValueError("隐私检查失败")):
            with self.assertRaisesRegex(ValueError, "隐私检查失败"):
                build.build_local(self.dist)
        self.assertEqual(self.app.stat().st_ino, old)
        self.assertEqual(list(self.dist.iterdir()), [self.app])

    def test_legacy_release_even_a_lone_signature_blocks_republishing(self):
        self.make_app(self.app)
        for suffix in (".sig", ""):
            path = self.dist / (self.name + suffix)
            path.write_bytes(b"existing")
            with self.assertRaises(SystemExit):
                release.release(self.dist)
            self.assertEqual(path.read_bytes(), b"existing")
            path.unlink()
