"""Optional GitHub Releases update checker for PL Diffusion Analyzer."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from PySide6.QtCore import QThread, Signal

from ._build_flags import ENABLE_UPDATE_CHECK

UPDATE_CHECK_ENABLED: bool = bool(ENABLE_UPDATE_CHECK)

GITHUB_REPO = "FKcrown/PL_Diffusion_Analyzer"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse a version/tag string such as 'v1.1.0' or '1.0' into an integer tuple."""
    nums = [int(m) for m in re.findall(r"\d+", str(version_str or ""))]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_tag: str, current_version: str) -> bool:
    """Return True when remote_tag represents a strictly newer version."""
    return parse_version(remote_tag) > parse_version(current_version)


class UpdateCheckWorker(QThread):
    """Background worker that queries GitHub Releases API for the latest version."""

    check_finished = Signal(dict)
    check_failed = Signal(str)

    def __init__(self, current_version: str, parent=None) -> None:
        super().__init__(parent)
        self._current_version = current_version

    def run(self) -> None:
        try:
            req = urllib.request.Request(
                RELEASES_API_URL,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"PL-Diffusion-Analyzer/{self._current_version}",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            tag_name = str(data.get("tag_name") or "").strip()
            if not tag_name:
                self.check_failed.emit("未获取到有效的版本标签。")
                return
            html_url = str(data.get("html_url") or RELEASES_PAGE_URL).strip()
            body = str(data.get("body") or "").strip()
            assets = data.get("assets") or []
            download_url = html_url
            for asset in assets:
                name = str(asset.get("name") or "")
                if name.endswith(".exe") and "NoUpdate" not in name:
                    download_url = str(asset.get("browser_download_url") or html_url)
                    break
            self.check_finished.emit(
                {
                    "tag_name": tag_name,
                    "html_url": html_url,
                    "download_url": download_url,
                    "body": body,
                    "has_update": is_newer_version(tag_name, self._current_version),
                }
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self.check_failed.emit("暂未找到公开的 Release（若仓库为私有，请直接前往 GitHub 页面查看）。")
            else:
                self.check_failed.emit(f"检查更新失败（HTTP {exc.code}）。")
        except Exception as exc:
            self.check_failed.emit(f"网络请求失败：{exc}")
