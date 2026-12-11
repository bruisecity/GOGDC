"""scripts/backup_drill.sh 的行为回归（存储层演练，不依赖数据库）。

覆盖 2026-12-11 修掉的两个缺陷：
1. 相对 BACKUP_DIR 时，修复前 `cd` 到隔离目录会让清单路径失效，误报 exit 4；
2. 缺失存储档修复前被静默跳过、演练仍报「通过」；现在默认 exit 6。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "backup_drill.sh"


pytestmark = pytest.mark.skipif(
    not SCRIPT.exists() or shutil.which("bash") is None or shutil.which("tar") is None,
    reason="需要 bash + tar 才能跑备份演练脚本",
)


def _tier(path: Path, files: int = 2) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for i in range(files):
        (path / f"blob-{i}.bin").write_bytes(b"x" * 64 + str(i).encode())
    return path


def _run(tmp_path: Path, extra_env: dict[str, str]) -> subprocess.CompletedProcess:
    """在 tmp_path 下用相对 BACKUP_DIR 执行脚本（故意复现相对路径场景）。"""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "SKIP_PG": "1",
        "BACKUP_DIR": "./drill-out",
        **extra_env,
    }
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_dir_mode_all_tiers_pass_with_relative_backup_dir(tmp_path: Path) -> None:
    """三档齐全 + 相对 BACKUP_DIR：清单校验必须真的跑过，退出码 0。"""
    hot = _tier(tmp_path / "s" / "hot")
    warm = _tier(tmp_path / "s" / "warm")
    cold = _tier(tmp_path / "s" / "cold")
    proc = _run(
        tmp_path,
        {
            "STORAGE_MODE": "dir",
            "STORAGE_DIR": str(hot),
            "WARM_DIR": str(warm),
            "COLD_DIR": str(cold),
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FAIL" not in proc.stdout
    assert "hot.tar.gz: OK" in proc.stdout and "cold.tar.gz: OK" in proc.stdout
    report = next((tmp_path / "drill-out").glob("*/DRILL-REPORT.txt"))
    body = report.read_text(encoding="utf-8")
    assert "结果: 通过" in body
    assert "未备份档位: 无" in body


def test_missing_tier_fails_by_default(tmp_path: Path) -> None:
    """缺温档：默认不得报通过（此前会静默跳过并 exit 0）。"""
    hot = _tier(tmp_path / "s" / "hot")
    cold = _tier(tmp_path / "s" / "cold")
    proc = _run(
        tmp_path,
        {
            "STORAGE_MODE": "dir",
            "STORAGE_DIR": str(hot),
            "WARM_DIR": str(tmp_path / "s" / "warm-missing"),
            "COLD_DIR": str(cold),
        },
    )
    assert proc.returncode == 6, proc.stdout + proc.stderr
    assert "存储档 warm-missing 目录不存在" in proc.stdout
    assert "演练通过" not in proc.stdout


def test_missing_tier_allowed_is_recorded_in_report(tmp_path: Path) -> None:
    """显式 ALLOW_MISSING_TIERS=1：允许跳过，但报告必须列明未备份档位。"""
    hot = _tier(tmp_path / "s" / "hot")
    cold = _tier(tmp_path / "s" / "cold")
    proc = _run(
        tmp_path,
        {
            "ALLOW_MISSING_TIERS": "1",
            "STORAGE_MODE": "dir",
            "STORAGE_DIR": str(hot),
            "WARM_DIR": str(tmp_path / "s" / "warm-missing"),
            "COLD_DIR": str(cold),
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[WARN]" in proc.stdout
    report = next((tmp_path / "drill-out").glob("*/DRILL-REPORT.txt"))
    body = report.read_text(encoding="utf-8")
    assert "未备份档位: warm-missing" in body
