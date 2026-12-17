"""저장 루트와 로컬 경로 (00 D1·D3).

shortcut: 1단계는 MNEME_HOME 환경변수(없으면 ~/mneme-home)만 쓴다. OS별 클라우드 드라이브 탐색은 2단계(01 Storage.resolveHome)에서.
"""
import os
from pathlib import Path


def home() -> Path:
    """동기화 폴더 안의 저장 루트: inbox/, agentN.db 스냅샷, 락 파일."""
    return Path(os.environ.get("MNEME_HOME") or Path.home() / "mneme-home").expanduser()


def local_dir() -> Path:
    """동기화 밖 로컬 데이터: 작업 DB, device_id, 대기열, 지문 기록 (D3·D13)."""
    return Path(os.environ.get("MNEME_LOCAL") or Path.home() / ".local/share/mneme").expanduser()
