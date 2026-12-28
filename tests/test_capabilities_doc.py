"""能力矩阵与文档一致性。

防的是「代码加了格式、文档还写着未实现」这类脱节。三件事：
1. `scripts/gen_capabilities.py --check` 必须与仓库里的 docs/能力矩阵.md 一致；
2. 矩阵里出现的关键能力（OCR、均匀抽帧、缩略图拼版、AVIF 等）必须真的在矩阵里；
3. 缺口文档不能把已实现的东西写成未实现。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
MATRIX = ROOT / "docs" / "能力矩阵.md"
GAPS = ROOT / "docs" / "private" / "格式转换缺口与路线图.md"

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def main() -> int:
    check("能力矩阵文件存在", MATRIX.is_file(), str(MATRIX))
    if not MATRIX.is_file():
        print(f"\n{len(failures)} 项失败")
        return 1
    text = MATRIX.read_text(encoding="utf-8")

    proc = subprocess.run([PY, str(ROOT / "scripts" / "gen_capabilities.py"), "--check"],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")
    check("能力矩阵与代码一致（--check）", proc.returncode == 0,
          (proc.stdout or "")[-300:] + (proc.stderr or "")[-300:])

    for token, why in [
        ("`pdf-ocr`", "扫描 PDF 加文字层"),
        ("`pdf-ocr-text`", "扫描 PDF 识别文本"),
        ("`image-ocr`", "图片识别文字"),
        ("`frames`", "均匀抽帧"),
        ("`storyboard`", "缩略图联系表"),
        ("`avif`", "AVIF 输入"),
        ("`psd`", "PSD 输入"),
        ("## 四、引擎与可选依赖", "引擎章节"),
    ]:
        check(f"矩阵包含 {why}", token in text, token)

    # 缺口文档是维护者内部记录，不进公开仓库：外面 clone 下来没有这个文件，
    # 那就跳过这组检查，而不是让套件因为缺文件崩掉。
    if not GAPS.is_file():
        print(f"[skip] 缺口文档不在本机（{GAPS}），跳过缺口一致性检查")
    else:
        gaps = GAPS.read_text(encoding="utf-8")
        for bad in ["扫描 PDF OCR | 未实现", "均匀抽帧/缩略图拼版未做"]:
            check(f"缺口文档不再写过时结论：{bad}", bad not in gaps, bad)
        for good in ["pdf-ocr", "frames", "storyboard"]:
            check(f"缺口文档写明已实现：{good}", good in gaps, good)

    total = len(failures)
    print(f"\n{'能力矩阵文档测试全部通过' if total == 0 else f'{total} 项失败'}")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
