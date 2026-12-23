# 코드 발췌

원본 저장소는 운용 파라미터가 코드 곳곳에 들어 있어 통째로 공개하지 않는다.
여기에는 **운용 값이 없고, 단독으로 실행·검증할 수 있는** 모듈만 골라 두었다.

| 파일 | 내용 | 관련 기록 |
|---|---|---|
| [proc_lock.py](proc_lock.py) | OS 잠금 기반 프로세스 상호배제. Windows·POSIX 공통 | [계기가 거짓말한 사례](../docs/incidents/instrument-lies.md) 4·5번 |
| [tests/test_proc_lock.py](tests/test_proc_lock.py) | 잠금 회귀 테스트 8개. 별도 프로세스 간 배제, 소유자 잠금 삭제 버그, 강제 종료 시 해제 | [AI와 일한 방식](../docs/ai-workflow.md) 예 1 |
| [deploy_manifest.py](deploy_manifest.py) | 배포 묶음 파일 목록·SHA-256 생성과 대조. 묶음에 없는 실주문 실행 파일을 최우선 경고 | [배포 전 검증](../docs/incidents/2026-11-predeploy.md) |

## 실행

```bash
pip install pytest
pytest code/tests -q
python code/deploy_manifest.py --help
```

## 테스트가 운영 기록을 건드리지 못하게 하는 가드

배포 묶음에 테스트용 하트비트가 섞였던 사고([배포 전 검증](../docs/incidents/2026-11-predeploy.md) 결함 4) 이후,
원본 저장소의 `tests/conftest.py`에 아래 세션 가드를 넣었다. 테스트 전후로 운영 기록 폴더를 비교해, 바뀌었으면 테스트 전체를 실패시킨다.

```python
_RUNS = Path(__file__).resolve().parents[1] / "runs"


def _runs_snapshot() -> dict:
    if not _RUNS.exists():
        return {}
    return {str(p.relative_to(_RUNS)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in _RUNS.rglob("*") if p.is_file()}


@pytest.fixture(autouse=True, scope="session")
def _project_runs_untouched():
    before = _runs_snapshot()
    yield
    after = _runs_snapshot()
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    assert not changed, f"테스트가 프로젝트 runs/를 바꿨다: {changed[:10]}"
```
