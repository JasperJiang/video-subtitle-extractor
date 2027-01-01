"""Build a local Apple Silicon app from a relocatable uv CPython 3.12 environment."""
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BASE = Path(sys.base_prefix)
LIB = "libpython3.12.dylib"
sys.path.insert(0, str(ROOT))
from backend.branding import APP_ID as ID, MAC_APP_ICON, MAC_APP_NAME as NAME
from backend.mac_install import swap
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bundle_privacy import verify_bundle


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
                                    "component", "icon", "setting_interface.py", "advanced_setting_interface.py",
                                    "version_service.py", "concurrent", "makedist.py", "NotoSansCJK-Bold.otf",
                                    "subtitle_extractor_remote_call.py", "python_runner.py", "*.bat")
    for folder in ("backend", "ui"):
        shutil.copytree(ROOT / folder, app / folder, ignore=ignore)
    for name in ("gui.py", "LICENSE", "NOTICE"):
        shutil.copy2(ROOT / name, app)
    (app / "design").mkdir()
    icon = ROOT / "design" / MAC_APP_ICON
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
    for location in ("Downloads", "Desktop", "Documents"):
        metadata[f"NS{location}FolderUsageDescription"] = "用于读取所选视频和字幕，在输出目录生成并校验导出文件。"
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
    run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", dest)


def existing_build(target):
    """只允许替换本项目的应用，保留同名文件、链接和其他目录。"""
    try:
        stat = target.lstat()
    except FileNotFoundError:
        return None
    contents = target / "Contents"
    plist = contents / "Info.plist"
    if target.is_symlink() or contents.is_symlink() or plist.is_symlink() or not plist.is_file():
        raise ValueError(f"无法确认旧构建，已保留 {target}")
    info = plistlib.loads(plist.read_bytes())
    if info.get("CFBundleIdentifier") != ID or info.get("CFBundleExecutable") != NAME:
        raise ValueError(f"应用标识不匹配，已保留 {target}")
    return stat.st_dev, stat.st_ino


def build_local(dist):
    if dist.is_symlink():
        raise ValueError(f"构建目录不能是符号链接 {dist}")
    dist.mkdir(exist_ok=True)
    target = dist / (NAME + ".app")
    previous = existing_build(target)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=dist) as tmp:
        bundle = Path(tmp) / target.name
        build(bundle)
        verify_bundle(bundle)
        if existing_build(target) != previous:
            raise RuntimeError(f"构建期间目标已变化，已取消替换 {target}")
        if previous is None:
            bundle.rename(target)
        else:
            # 同卷原子交换。成功后旧包位于临时目录内，退出时随目录清理。
            swap(bundle, target)
    return target


if __name__ == "__main__":
    if sys.platform != "darwin" or sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix:
        sys.exit("Use .venv/bin/python with uv CPython 3.12 on macOS.")
    if len(sys.argv) != 1:
        sys.exit("此构建只支持无个人证书的 ad hoc 签名，无需传入参数。")
    print(build_local(ROOT / "dist"))
