"""프로세스 잠금 회귀 테스트 — 원본 저장소의 tests/unit/test_idle_mutual_exclusion.py에서 잠금 부분만 발췌.

배경 (2026-09-24, Codex 로직 감사):
- 같은 종류의 전략 프로세스 두 개가 같은 봉에서 동시에 진입할 수 있었다.
- 기존 잠금은 fcntl 기반이라 배포 대상인 Windows에서 아무 일도 하지 않았다.
- 새로 만든 잠금의 초판은 "잠금을 못 얻은 쪽이 소유자의 잠금 파일을 지우는" 버그가 있었다.
  "두 번째가 예외를 받는가"만 보는 테스트는 이 버그를 통과시킨다. 아래 ★표시 테스트가 그 회귀를 막는다.
"""
from __future__ import annotations

import multiprocessing as mp
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from proc_lock import LOCK_BACKEND, ProcLockBusyError, exclusive_lock  # noqa: E402




def test_lock_excludes_second_holder(tmp_path):
    """같은 락을 두 번 잡을 수 없다."""
    lock = tmp_path / "idle_entry.lock"
    with exclusive_lock(lock, owner="lvsv"):
        with pytest.raises(ProcLockBusyError):
            with exclusive_lock(lock, owner="obd"):
                pass


def test_lock_released_after_block(tmp_path):
    """해제 후에는 다시 잡힌다(한 번 경합했다고 영구 차단되면 안 된다)."""
    lock = tmp_path / "idle_entry.lock"
    with exclusive_lock(lock, owner="lvsv"):
        pass
    with exclusive_lock(lock, owner="obd"):
        pass


def test_lock_released_even_on_exception(tmp_path):
    """임계구간에서 예외가 나도 락이 남으면 안 된다."""
    lock = tmp_path / "idle_entry.lock"
    with pytest.raises(RuntimeError):
        with exclusive_lock(lock, owner="lvsv"):
            raise RuntimeError("boom")
    with exclusive_lock(lock, owner="obd"):
        pass


def _grab(lock_path, hold_s, out):
    try:
        with exclusive_lock(lock_path, owner="child"):
            out.value = 1
            time.sleep(hold_s)
    except ProcLockBusyError:
        out.value = 0


def test_lock_excludes_across_real_processes(tmp_path):
    """★핵심: 별도 프로세스 간에도 배제되는가 (fcntl 없는 환경에서도)."""
    lock = str(tmp_path / "idle_entry.lock")
    got = mp.Value("i", -1)
    child = mp.Process(target=_grab, args=(lock, 1.5, got))
    child.start()
    # 고정 0.4초 대기는 spawn 자식의 import(pandas ~0.5초)보다 짧아 부하가 있으면 부모가 먼저
    # 락을 잡았다(2026-11-06 재현). 자식이 실제로 쥔 걸 확인한 뒤 시험한다.
    deadline = time.time() + 15
    while got.value != 1 and time.time() < deadline:
        time.sleep(0.05)
    assert got.value == 1, "자식 프로세스가 락을 잡지 못했다"
    try:
        with pytest.raises(ProcLockBusyError):
            with exclusive_lock(lock, owner="parent"):
                pass
    finally:
        child.join(timeout=5)
    assert got.value == 1


# ── Codex 회신 §1-2 재현 (2026-09-24) ─────────────────────────────────────
# 초판 버그: finally가 획득 실패시에도 unlink → **진 쪽이 소유자의 락을 삭제**해
# 제3자가 동시 진입했다. "두 번째가 예외를 받는가"만 보는 테스트는 이를 통과시킨다.

def test_lock_backend_is_available():
    """잠금 수단이 없으면 조용히 통과시키지 말고 드러나야 한다."""
    assert LOCK_BACKEND in ("fcntl", "msvcrt")


def test_loser_does_not_delete_owner_lock_file(tmp_path):
    """★핵심 회귀: 획득 실패한 프로세스가 소유자의 락 파일을 지우면 안 된다."""
    lock = tmp_path / "idle_entry.lock"
    with exclusive_lock(lock, owner="A"):
        assert lock.exists()
        with pytest.raises(ProcLockBusyError):
            with exclusive_lock(lock, owner="B"):
                pass
        assert lock.exists(), "loser가 owner의 락 파일을 삭제했다"


def test_third_contender_still_blocked_after_a_failed_attempt(tmp_path):
    """★핵심 회귀: B가 실패한 뒤에도 C는 여전히 막혀야 한다(초판은 여기서 뚫렸다)."""
    lock = tmp_path / "idle_entry.lock"
    with exclusive_lock(lock, owner="A"):
        with pytest.raises(ProcLockBusyError):
            with exclusive_lock(lock, owner="B"):
                pass
        with pytest.raises(ProcLockBusyError):
            with exclusive_lock(lock, owner="C"):
                pass


def _hold_then_die(lock_path, ready):
    from proc_lock import exclusive_lock as el
    with el(lock_path, owner="dying"):
        ready.value = 1
        time.sleep(30)          # 부모가 강제 종료한다


def test_os_releases_lock_when_process_is_killed(tmp_path):
    """소유자가 강제 종료되면 OS가 해제한다 — 나이 기반 회수가 필요 없는 이유."""
    lock = str(tmp_path / "idle_entry.lock")
    ready = mp.Value("i", 0)
    child = mp.Process(target=_hold_then_die, args=(lock, ready))
    child.start()
    for _ in range(100):
        if ready.value == 1:
            break
        time.sleep(0.05)
    assert ready.value == 1
    with pytest.raises(ProcLockBusyError):      # 살아있는 동안은 막힌다
        with exclusive_lock(lock, owner="parent"):
            pass
    child.kill()
    child.join(timeout=5)
    with exclusive_lock(lock, owner="parent"):   # 죽자마자 획득 가능
        pass


# ── Codex 회신 §2: RESTING 미체결 주문도 예약이다 ──────────────────────────
