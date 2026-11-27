"""研究台题单抓取、解析与本地缓存。

线上接口返回 gzip 压缩的 JSON；本模块不假设压缩一定生效，两种都接受。
"""

from __future__ import annotations

import gzip
import json
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class Gap:
    id: str
    statement: str
    file: str
    module: str
    points: int
    imports: list[str]
    proved: bool
    plain_zh: str = ""
    brief_zh: str = ""
    source: str = ""

    @property
    def is_open(self) -> bool:
        return not self.proved


def decode_board(raw: bytes) -> dict:
    """解压并解析题单。gzip 探测按魔数，不看响应头。"""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw)


def parse_gaps(board: dict) -> list[Gap]:
    gaps: list[Gap] = []
    for item in board.get("gaps", []):
        plain = item.get("plain_statement") or {}
        brief = item.get("brief") or {}
        gaps.append(
            Gap(
                id=item["id"],
                statement=item.get("statement", ""),
                file=item.get("file", ""),
                module=item.get("module", ""),
                points=int(item.get("points") or 0),
                imports=list(item.get("imports") or []),
                proved=bool(item.get("proved")),
                plain_zh=plain.get("zh", "") if isinstance(plain, dict) else "",
                brief_zh=brief.get("zh", "") if isinstance(brief, dict) else "",
                source=item.get("source", ""),
            )
        )
    return gaps


def fetch_board(timeout: int = 40) -> dict:
    request = urllib.request.Request(
        config.BOARD_URL,
        headers={"Accept": "application/json", "User-Agent": "gbm/0.1"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return decode_board(response.read())


def save_cache(board: dict, path: Path | None = None) -> Path:
    path = Path(path) if path else config.BOARD_CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(board, ensure_ascii=False), encoding="utf-8")
    return path


def load_cache(path: Path | None = None) -> dict:
    path = Path(path) if path else config.BOARD_CACHE
    return json.loads(path.read_text(encoding="utf-8"))


def cache_age_seconds(path: Path | None = None) -> float:
    path = Path(path) if path else config.BOARD_CACHE
    if not path.exists():
        return float("inf")
    return time.time() - path.stat().st_mtime


def open_gaps(gaps: list[Gap], min_points: int = 0) -> list[Gap]:
    return sorted(
        (g for g in gaps if g.is_open and g.points >= min_points),
        key=lambda g: (-g.points, g.id),
    )


def counts(board: dict) -> dict:
    return dict(board.get("counts") or {})
