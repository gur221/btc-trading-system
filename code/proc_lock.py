"""크로스플랫폼 프로세스 락 — OS 잠금 기반.

왜 이 모듈이 있나
-----------------
``trend_live_scheduler.exclusive_tick_lock``은 POSIX ``fcntl.flock``만 쓴다.
``fcntl``은 Windows에 없어 그 모듈이 ``fcntl = None``으로 폴백하고 잠금 구문이
통째로 건너뛰어진다 — **배포 대상인 Windows에서 no-op**이다.

설계 이력 (2026-09-24, Codex 감사에서 교정)
-------------------------------------------
초판은 ``O_CREAT | O_EXCL`` + 타임스탬프 기반 stale 회수를 썼다가 두 가지로 깨졌다.

1. **소유권 해제 버그**: ``finally``에서 획득 여부와 무관하게 ``unlink()``를 해서
   **경쟁에서 진 프로세스가 현재 소유자의 락 파일을 삭제**했다. 그 직후 제3자가
   진입에 성공해 상호배제가 무너진다. 재현:
   ``A 보유 → B 실패 → A의 락파일 사라짐 → C 진입 성공``.
   "두 번째가 예외를 받는가"만 보는 테스트는 이 버그를 통과시킨다.
2. **나이 기반 회수의 불안정**: 락이 감싸는 구간에 OHLCV/계좌 조회와 주문 전송이
   들어 있어 정상 실행이 임계시간을 넘지 않는다는 상한이 코드에 없다. PID 생존
   확인도 소유권 토큰도 없어, 느린 소유자의 락을 살아있는 채로 회수할 수 있다.

그래서 지금은 **OS 잠금**만 쓴다. 프로세스가 죽으면 커널이 해제하므로 stale 회수
로직 자체가 불필요하고, 락 파일은 **절대 unlink하지 않는다**(경로/inode 교체 레이스 제거).

조용한 실패 금지
----------------
잠금 수단이 없는 환경에서는 ``ProcLockUnavailableError``를 던진다. 아무것도 배제하지
않으면서 "락을 걸었다"고 읽히는 상태가 애초에 이 모듈을 만든 이유다.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:  # POSIX advisory lock (macOS/Linux)
    import fcntl
except ImportError:  # pragma: no cover - 플랫폼 의존
    fcntl = None  # type: ignore[assignment]

try:  # Windows byte-range lock
    import msvcrt
except ImportError:  # pragma: no cover - 플랫폼 의존
    msvcrt = None  # type: ignore[assignment]

#: 이 프로세스에서 실제로 쓰이는 잠금 수단. None이면 잠금 불가(조용히 통과시키지 않는다).
LOCK_BACKEND: str | None = "fcntl" if fcntl is not None else ("msvcrt" if msvcrt is not None else None)


class ProcLockBusyError(Exception):
    """다른 프로세스가 락을 쥐고 있음. 호출자는 이번 턴을 건너뛰어야 한다."""


class ProcLockUnavailableError(RuntimeError):
    """이 플랫폼에서 프로세스 락을 걸 수단이 없음 — 배제 없이 진행하면 안 된다."""


def _try_lock(fd: int) -> bool:
    """비차단 배타 잠금 시도. 성공 True / 이미 잠김 False."""
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    if msvcrt is not None:  # pragma: no cover - Windows 전용 경로
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    raise ProcLockUnavailableError("fcntl/msvcrt 둘 다 없음 — 프로세스 락 불가")


def _unlock(fd: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return
    if msvcrt is not None:  # pragma: no cover - Windows 전용 경로
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def exclusive_lock(lock_path: str | Path, *, owner: str = "") -> Iterator[None]:
    """OS 잠금 기반 상호배제. 이미 잠겨 있으면 ``ProcLockBusyError``.

    비차단이다 — 진 쪽은 큐에 서지 않고 즉시 예외를 받아 이번 틱을 건너뛴다.
    상대가 이미 같은 봉을 처리하고 있으므로 기다릴 이유가 없다.

    ★락 파일은 생성만 하고 삭제하지 않는다. 획득 실패한 프로세스가 소유자의 파일을
    건드릴 여지를 없애기 위함이다(초판의 치명적 결함).
    """
    if LOCK_BACKEND is None:
        raise ProcLockUnavailableError(f"프로세스 락 불가 — {lock_path}")
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_TRUNC 금지: 잠금 획득 전에 남의 내용을 지우면 안 된다.
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
    acquired = False
    try:
        if not _try_lock(fd):
            raise ProcLockBusyError(str(path))
        acquired = True
        try:  # 진단용 기록. 실패해도 잠금 자체에는 영향 없다.
            os.lseek(fd, 0, os.SEEK_SET)
            os.truncate(fd, 0)
            os.write(fd, json.dumps(
                {"pid": os.getpid(), "ts": time.time(), "owner": owner}).encode("utf-8"))
        except OSError:
            pass
        yield
    finally:
        if acquired:
            _unlock(fd)
        try:
            os.close(fd)      # 닫기만 한다. unlink 하지 않는다.
        except OSError:
            pass
