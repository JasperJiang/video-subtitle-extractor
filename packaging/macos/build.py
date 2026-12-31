"""Build a local Apple Silicon app from a relocatable uv CPython 3.12 environment."""
from pathlib import Path
import plistlib
import re
from runpy import run_path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BASE = Path(sys.base_prefix)
LIB = "libpython3.12.dylib"
BRAND = run_path(str(ROOT / "backend/branding.py"))
NAME = BRAND["MAC_APP_NAME"]
ID = BRAND["APP_ID"]


def run(*args):
    subprocess.run(args, check=True)


def relocate(runtime):
    # uv 的构建配置和动态库 ID 含开发机绝对路径。安装后使用包内解释器路径。
    library = runtime / "lib" / LIB
    run("install_name_tool", "-id", "@rpath/" + LIB, library)
    run("codesign", "--force", "--sign", "-", "--timestamp=none", library)
    for data in (runtime / "lib/python3.12").glob("_sysconfigdata_*.py"):
        body = data.read_text().replace(str(BASE), "{runtime}")
        data.write_text(body + """
import sys
for key, value in build_time_vars.items():
    if isinstance(value, str):
        build_time_vars[key] = value.replace("{runtime}", sys.base_prefix)
""")


def build(dest):
    contents = dest / "Contents"
    resources = contents / "Resources"
    runtime = resources / "python"
    app = resources / "app"
    binary = contents / "MacOS" / NAME
    binary.parent.mkdir(parents=True)
    app.mkdir(parents=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "*.log",
                                    "QtWebEngine*", "linux", "windows", "home_interface.py",
                                    "timeline_sync_interface.py", "fluent_window.py",
                                    "video_display_component.py", "task_list_component.py")
    for folder in ("backend", "ui"):
        shutil.copytree(ROOT / folder, app / folder, ignore=ignore)
    for name in ("gui.py", "LICENSE"):
        shutil.copy2(ROOT / name, app)
    (app / "design").mkdir()
    icon = ROOT / "design" / BRAND["MAC_APP_ICON"]
    shutil.copy2(icon, app / "design")
    with tempfile.TemporaryDirectory() as tmp:
        icons = Path(tmp) / "App.iconset"
        icons.mkdir()
        for n in (16, 32, 128, 256, 512):
            for scale, suffix in [(1, ""), (2, "@2x")]:
                run("sips", "-Z", str(n * scale), icon, "--out", icons / f"icon_{n}x{n}{suffix}.png")
        run("iconutil", "-c", "icns", icons, "-o", resources / "SubtitleWorkshop.icns")
    # 与 Windows 构建共用版本来源，不执行有界面依赖的配置模块。
    config = (app / "backend/config.py").read_text()
    version = re.search(r'^VERSION = "([0-9]+\.[0-9]+)"$', config, re.M)
    build_number = re.search(r'^BUILD_NUMBER = ([1-9][0-9]*)$', config, re.M)
    if not version or not build_number:
        raise ValueError("请检查两段式公开版本号和内部构建号")
    metadata = dict(CFBundleExecutable=binary.name, CFBundleName=NAME, CFBundleDisplayName=NAME,
                    CFBundleIdentifier=ID, CFBundleIconFile="SubtitleWorkshop.icns", CFBundlePackageType="APPL",
                    CFBundleVersion=build_number[1], CFBundleShortVersionString=version[1],
                    NSHighResolutionCapable=True, NSPrincipalClass="NSApplication",
                    LSApplicationCategoryType="public.app-category.video")
    (contents / "Info.plist").write_bytes(plistlib.dumps(metadata))

    (runtime / "bin").mkdir(parents=True)
    shutil.copy2(BASE / "bin/python3.12", runtime / "bin")
    shutil.copytree(BASE / "lib", runtime / "lib", symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages"))
    site = Path("lib/python3.12/site-packages")
    shutil.copytree(Path(sys.prefix) / site, runtime / site, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "QtWebEngine*", "_virtualenv.*"))
    relocate(runtime)
    run("clang", Path(__file__).with_name("launcher.c"), "-I", BASE / "include/python3.12",
        BASE / "lib" / LIB, "-headerpad_max_install_names", "-o", binary)
    run("install_name_tool", "-change", BASE / "lib" / LIB,
        "@executable_path/../Resources/python/lib/" + LIB, binary)
    run("codesign", "--force", "--sign", "-", "--timestamp=none", dest)
    run("codesign", "--verify", "--strict", dest)


if __name__ == "__main__":
    if sys.platform != "darwin" or sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix:
        sys.exit("Use .venv/bin/python with uv CPython 3.12 on macOS.")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        bundle = Path(tmp) / (NAME + ".app")
        build(bundle)
        target = dist / bundle.name
        if target.exists():
            sys.exit(f"Move the previous build first: {target}")
        bundle.rename(target)
        print(target)
