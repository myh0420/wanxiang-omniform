"""历史与缓存卫生（1.64.0）：体量统计、目录清空、人类可读体积。

清除的边界是这里最要紧的一条：clear_dir 只清目录里面的东西，
目录本身留着（预览缓存目录被删掉后重建会多一次 mkdir 的失败窗口）；
删不掉的文件跳过，不因为一个被占用的文件让整次清理失败。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from infrastructure.maintenance import clear_dir, dir_usage, human_size  # noqa: E402

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-maint-"))
    try:
        # 1. 体量统计：递归算字节和文件数
        nested = tmp / "cache"
        (nested / "sub").mkdir(parents=True)
        (nested / "a.bin").write_bytes(b"x" * 100)
        (nested / "sub" / "b.bin").write_bytes(b"y" * 50)
        size, files = dir_usage(nested)
        check("统计递归字节数", size == 150, size)
        check("统计递归文件数", files == 2, files)

        # 不存在的目录当作 0，不抛
        check("不存在的目录返回 0",
              dir_usage(tmp / "nope") == (0, 0), dir_usage(tmp / "nope"))

        # 2. 清空：目录本身留着，内容全删
        freed, removed = clear_dir(nested)
        check("清空返回释放字节", freed == 150, freed)
        check("清空返回删除文件数", removed == 2, removed)
        check("清空后目录本身还在", nested.is_dir(), nested)
        check("清空后目录是空的", list(nested.iterdir()) == [],
              list(nested.iterdir()))

        # 3. 清一个不存在的目录：不抛，返回 0
        check("清不存在的目录返回 0", clear_dir(tmp / "nope") == (0, 0),
              clear_dir(tmp / "nope"))

        # 4. 人类可读体积
        cases = [
            (0, "0 B"), (512, "512 B"), (1024, "1.0 KB"),
            (1024 * 1024, "1.0 MB"), (1536 * 1024 * 1024, "1.5 GB"),
        ]
        for raw, want in cases:
            got = human_size(raw)
            check(f"体积 {raw} → {want}", got == want, got)

        # 5. 负数不炸（口径异常时不能让设置页崩）
        check("负数按 0 处理", human_size(-1) == "0 B", human_size(-1))

        print(f"\ntest_maintenance：{checks} 项通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
