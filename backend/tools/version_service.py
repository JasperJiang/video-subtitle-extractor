"""Windows 和 Linux 的发布版本提示。macOS 使用独立的下载和验签流程。"""
import re

import requests

from backend.branding import LATEST_RELEASE_API
from backend.config import VERSION, tr


class VersionService:
    def __init__(self):
        self.latest_version = VERSION

    def has_new_version(self) -> bool:
        url = LATEST_RELEASE_API
        try:
            response = requests.get(url, timeout=5)
            response.raise_for_status()
            tag = response.json().get("tag_name")
            if not isinstance(tag, str) or not re.fullmatch(r"v?(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})", tag):
                return False
            self.latest_version = tag.removeprefix("v")
            return tuple(map(int, self.latest_version.split("."))) > tuple(map(int, VERSION.split(".")))
        except (requests.RequestException, ValueError, AttributeError) as exc:
            print(tr['VersionService']['RequestError'].format(url, str(exc)))
            return False
