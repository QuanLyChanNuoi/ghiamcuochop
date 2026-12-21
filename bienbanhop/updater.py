"""Kiểm tra và cài đặt bản cập nhật từ GitHub Releases.

Bản cũ chạy trình cài đặt tải về kể cả khi không có mã kiểm tra. Bản này
bắt buộc đối chiếu SHA-256 do GitHub công bố; không khớp hoặc thiếu mã
thì hủy, không chạy file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import tempfile
import urllib.request
from dataclasses import dataclass

REPOSITORY = "QuanLyChanNuoi/ghiamcuochop"
INSTALLER_NAME = "TroLyBienBanHop-Setup.exe"


@dataclass
class ReleaseInfo:
    version: tuple[int, int, int]
    installer_url: str
    sha256: str

    @property
    def label(self) -> str:
        return ".".join(map(str, self.version))

def _urlopen(request, timeout=30):
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        context = ssl.create_default_context()
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (text or "").strip())
    if not match:
        return None
    return tuple(map(int, match.groups()))  # type: ignore[return-value]


def fetch_latest_release(timeout: int = 8) -> ReleaseInfo:
    url = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "TroLyBienBanHop",
        },
    )
    with _urlopen(request, timeout=timeout) as response:
        release = json.loads(response.read().decode("utf-8"))
    version = parse_version(release.get("tag_name", ""))
    if version is None:
        raise ValueError("Thẻ phiên bản trên GitHub không đúng định dạng.")
    asset = next(
        (a for a in release.get("assets", []) if a.get("name") == INSTALLER_NAME),
        None,
    )
    if not asset or not asset.get("browser_download_url"):
        raise ValueError("Bản phát hành không có gói cài đặt.")
    digest = str(asset.get("digest") or "").lower()
    if digest.startswith("sha256:"):
        digest = digest.split(":", 1)[1]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(
            "Bản phát hành thiếu mã kiểm tra SHA-256, hủy cập nhật để an toàn."
        )
    return ReleaseInfo(version, asset["browser_download_url"], digest)


def download_installer(release: ReleaseInfo, on_progress=None) -> str:
    """Tải gói cài đặt và kiểm tra SHA-256; trả về đường dẫn file tạm."""
    request = urllib.request.Request(
        release.installer_url,
        headers={"Accept": "application/octet-stream",
                 "User-Agent": "TroLyBienBanHop"},
    )
    sha256 = hashlib.sha256()
    downloaded = 0
    with _urlopen(request, timeout=60) as response:
        total = int(response.headers.get("Content-Length") or 0)
        temp = tempfile.NamedTemporaryFile(
            prefix=f"TroLyBienBanHop-v{release.label}-",
            suffix=".exe",
            delete=False,
        )
        path = temp.name
        try:
            with temp:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    temp.write(chunk)
                    sha256.update(chunk)
                    downloaded += len(chunk)
                    if on_progress and total:
                        on_progress(downloaded / total)
        except Exception:
            _unlink(path)
            raise
    if sha256.hexdigest().lower() != release.sha256:
        _unlink(path)
        raise ValueError("File cập nhật không khớp mã kiểm tra SHA-256.")
    return path


def launch_installer(path: str) -> None:
    """Chạy trình cài đặt im lặng với quyền quản trị (Windows)."""
    if os.name != "nt":
        raise OSError("Tự cài cập nhật chỉ hỗ trợ trên Windows.")
    import ctypes

    result = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        path,
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS",
        None,
        1,
    )
    if result <= 32:
        _unlink(path)
        raise OSError(f"Windows không khởi động được trình cài đặt (mã {result}).")


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
