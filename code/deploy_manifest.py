#!/usr/bin/env python3
"""배포 매니페스트 생성·대조 — 데탑에 남은 유령 파일 잡기 (2026-09-24).

왜 필요한가
-----------
`tar -xzf`는 **아카이브에 없는 파일을 지우지 않는다.** 그래서 저장소에서 파일을 제거해도
데스크탑 배포본에는 그대로 남는다. 2026-09-24에 구버전 런처 두 개(`run_live_4sleeve.bat`,
`run_live_a1.bat`)를 제거했는데, 둘 다 **실주문을 내거나 state 네임스페이스를 오염시키는**
파일이었고 데탑 잔존분은 사람이 기억해서 지워야 했다.

기억에 의존하는 안전장치는 안전장치가 아니다. 번들에 매니페스트를 동봉하고,
기동 전에 대조해 **번들에 없는데 배포본에 있는 파일**을 드러낸다.

심각도
------
- 🔴 CRITICAL : 매니페스트에 없는데 `--live`를 포함한 .bat  = 구버전 실주문 런처
- 🟡 EXTRA    : 그 외 매니페스트 밖 파일
- 🟠 MISSING  : 매니페스트에 있는데 배포본에 없음(덮어쓰기 실패 의심)
- 🔵 MODIFIED : 해시 불일치(현장 수정 — 의도한 것일 수도 있다)

제외 대상: `runs/`(런타임 산출물), `.venv/`, `__pycache__`, `*.pyc`, 매니페스트 자신.
"""

# ruff: noqa: E402
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

MANIFEST_NAME = "DEPLOY_MANIFEST.json"

#: 런타임에 변하거나 환경마다 다른 것 — 대조 대상이 아니다.
EXCLUDE_DIRS = {"runs", ".venv", "__pycache__", ".git", ".pytest_cache", ".ruff_cache"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".log", ".tmp"}


def _tracked(root: Path):
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in EXCLUDE_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue                     # egg-info = 데탑 `pip install -e .`가 만든 설치 정보(지우면 안 됨)
        if rel.name.startswith("._") or rel.name == ".DS_Store":
            continue                     # 맥 메타데이터(폴더째 USB·Finder 복사 시 생김) — 무해, 대조 대상 아님(2026-11-26)
        if p.suffix in EXCLUDE_SUFFIX or rel.name == MANIFEST_NAME:
            continue
        yield rel, p


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(root: Path) -> dict:
    return {"version": 1,
            "files": {str(rel).replace("\\", "/"): _sha(p) for rel, p in _tracked(root)}}


def _is_live_launcher(p: Path) -> bool:
    """실주문을 낼 수 있는 배치인가 — 유령 파일 중 가장 위험한 종류."""
    if p.suffix.lower() != ".bat":
        return False
    try:
        return "--live" in p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def compare(root: Path, manifest: dict) -> dict[str, list[str]]:
    want = manifest.get("files", {})
    have = {str(rel).replace("\\", "/"): p for rel, p in _tracked(root)}
    out: dict[str, list[str]] = {"critical": [], "extra": [], "missing": [], "modified": []}
    for rel, p in have.items():
        if rel not in want:
            (out["critical"] if _is_live_launcher(p) else out["extra"]).append(rel)
        elif _sha(p) != want[rel]:
            out["modified"].append(rel)
    out["missing"] = sorted(set(want) - set(have))
    for v in out.values():
        v.sort()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(PROJECT_ROOT), help="배포 폴더(기본: 이 번들)")
    ap.add_argument("--write", action="store_true", help="매니페스트를 생성해 저장(번들 제작용)")
    ap.add_argument("--manifest", default=None, help="매니페스트 경로(기본: <root>/DEPLOY_MANIFEST.json)")
    ap.add_argument("--strict", action="store_true", help="MODIFIED도 실패로 취급")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    mpath = Path(args.manifest) if args.manifest else root / MANIFEST_NAME

    if args.write:
        mpath.write_text(json.dumps(build(root), indent=1, sort_keys=True), encoding="utf-8")
        print(f"매니페스트 생성: {mpath}  ({len(build(root)['files'])} 파일)")
        return 0

    print("=" * 78)
    print(f"배포 드리프트 점검 — {root}")
    print("=" * 78)
    if not mpath.exists():
        print(f"  매니페스트 없음: {mpath}")
        print("  → 이 번들은 매니페스트 이전 버전이다. 최신 번들로 교체하면 점검이 켜진다.")
        return 0        # 점검 불가가 기동을 막지는 않는다

    res = compare(root, json.loads(mpath.read_text(encoding="utf-8")))
    labels = [("critical", "🔴 CRITICAL", "번들에 없는 실주문 런처 — 구버전일 가능성이 매우 높다"),
              ("missing", "🟠 MISSING ", "번들에 있는데 배포본에 없음 — 덮어쓰기 실패 의심"),
              ("extra", "🟡 EXTRA   ", "번들에 없는 파일 — 구버전 잔존일 수 있다"),
              ("modified", "🔵 MODIFIED", "해시 불일치 — 현장 수정(의도한 것일 수도)")]
    clean = True
    for key, tag, note in labels:
        items = res[key]
        if not items:
            continue
        clean = False
        print(f"\n  {tag}  {len(items)}건 — {note}")
        for rel in items[:20]:
            print(f"      {rel}")
        if len(items) > 20:
            print(f"      … 외 {len(items) - 20}건")

    if clean:
        print("\n  ✅ 배포본이 번들과 일치한다.")
        return 0
    if res["critical"]:
        print("\n  ★ CRITICAL 항목은 실주문이 가능한 파일이다. 실행 전에 삭제할 것:")
        for rel in res["critical"]:
            win = str(root / rel).replace("/", "\\")   # Windows del 에 바로 붙여넣기 가능하게
            print(f'      del "{win}"')
        return 2
    return 1 if (args.strict and res["modified"]) or res["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
