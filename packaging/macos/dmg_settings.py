"""dmgbuild 的 Finder 拖拽安装布局。"""
format = "UDZO"
files = [defines["app"]]
symlinks = {"Applications": "/Applications"}
background = "builtin-arrow"
window_rect = ((160, 160), (640, 240))
icon_locations = {"字幕工坊.app": (145, 115), "Applications": (495, 115)}
icon_size = 108
text_size = 14
hide_extensions = ["字幕工坊.app"]
# 为数万个 Python 依赖文件在 HFS+ 上的分配块与目录开销留空间。
size = "3500M"


def create_hook(mount_point, options):
    import subprocess
    from pathlib import Path
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict",
                    Path(mount_point) / "字幕工坊.app"], check=True)
