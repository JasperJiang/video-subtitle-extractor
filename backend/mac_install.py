"""由旧版内置 Python 独立运行。等待主进程退出，同卷交换两个应用目录。"""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time


def swap(a, b):
    lib = ctypes.CDLL(None, use_errno=True)
    if lib.renamex_np(os.fsencode(a), os.fsencode(b), 2):  # macOS RENAME_SWAP
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def reopen(app):
    subprocess.run(["/usr/bin/open", "-n", app], check=True, timeout=60)


def install(app, work, old_inode, new_inode):
    fresh = work/app.name
    if (work.is_symlink() or work.parent != app.parent or not work.name.startswith(".subtitle-update-")
            or app.is_symlink() or fresh.is_symlink() or app.stat().st_ino != old_inode
            or fresh.stat().st_ino != new_inode):
        raise RuntimeError("应用已发生变化")
    swap(app, fresh)
    try:
        reopen(app)
    except Exception:
        swap(app, fresh)
        raise
    # 旧版留在废纸篓中，便于手动恢复。
    if Path("/usr/bin/trash").is_file():
        subprocess.run(["/usr/bin/trash", fresh], check=True)
        work.rmdir()


if __name__ == "__main__":
    app, work = map(Path, sys.argv[1:3])
    os.chdir(app.parent)
    pid, old_inode, new_inode = map(int, sys.argv[3:])
    for _ in range(600):
        if os.getppid() != pid:
            break
        time.sleep(.2)
    else:
        sys.exit(1)
    try:
        install(app, work, old_inode, new_inode)
    except Exception:
        if app.exists() and app.stat().st_ino == old_inode:
            reopen(app)
