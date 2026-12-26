"""分卷压缩（ZIP/7Z 分卷）测试：写侧自检、命名、单卷回退、缺卷报错、解压还原。

要点：
* 写出来的每一卷必须是完整归档的**顺序字节切片**，卷数 = ceil(总字节/卷大小)，
  除最后一卷外每卷字节严格等于卷大小；
* 整包不足一卷时不分卷，直接给完整归档（否则用户拿到单个 .001 打不开）；
* 读侧：.001/.002 与 7-Zip 之外的 .1/.2 命名都要认，缺卷要明确说是第几卷；
* 卷数完整时拼回去解压，内容必须与原始文件逐字节一致。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from infrastructure.engines.archive import ArchiveEngine  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / ".runtime" / "test_archive_volumes"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(("  通过  " if ok else "  失败  ") + name + ("" if ok else f"  {detail}"))


class StubJob:
    """ArchiveEngine 需要的最小 Job 形状。"""

    def __init__(self, sources: list[Path], target: str) -> None:
        self.sources = sources
        self.progress = 0.0
        self.target_format = type("F", (), {"ext": target})()

    @property
    def primary_source(self) -> Path:
        return Path(self.sources[0])


def engine() -> ArchiveEngine:
    eng = ArchiveEngine()
    return eng


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)

    print("[1] ZIP 分卷：多卷、卷大小精确、命名连续")
    src_dir = WORK / "素材"
    src_dir.mkdir()
    # 必须是压不动的数据：全零/重复字节会被 deflate 压到几 KB，切不出多卷
    payload = os.urandom(2_500_000)
    (src_dir / "数据.bin").write_bytes(payload)
    (src_dir / "说明.txt").write_text("分卷测试\n" * 200, encoding="utf-8")

    out = WORK / "zipvol"
    job = StubJob([src_dir], "zip-split")
    res = engine().run(job, {"volume_size": 1, "compress_level": 1}, out)
    check("分卷压缩成功", res.ok, str(res))
    vols = sorted(out.glob("素材.zip.*"))
    check("产出至少 2 卷", len(vols) >= 2, str([v.name for v in vols]))
    if not vols:
        print("\n没有分卷产物，后续断言无法进行")
        return 1
    names = [f"素材.zip.{i:03d}" for i in range(1, len(vols) + 1)]
    check("卷名连续 .001 起", [v.name for v in vols] == names,
          str([v.name for v in vols]))
    sizes = [v.stat().st_size for v in vols]
    check("除末卷外每卷 = 1 MB", all(s == 1024 * 1024 for s in sizes[:-1]), str(sizes))
    check("末卷 0 < 大小 <= 1 MB", 0 < sizes[-1] <= 1024 * 1024, str(sizes))
    joined_bytes = b"".join(v.read_bytes() for v in vols)
    check("拼回即合法 zip（PK 魔数）", joined_bytes[:2] == b"PK", repr(joined_bytes[:2]))

    print("[2] 解压还原：内容逐字节一致")
    restore = WORK / "restore"
    restore.mkdir()
    job2 = StubJob([vols[0]], "unzip")
    res2 = engine().run(job2, {}, restore)
    check("解压成功", res2.ok, str(res2))
    got = list(restore.rglob("数据.bin"))
    check("找到 数据.bin", bool(got), str(list(restore.rglob("*"))))
    if got:
        check("字节一致", got[0].read_bytes() == payload,
              f"{len(got[0].read_bytes())} vs {len(payload)}")

    print("[3] 缺卷：明确说是第几卷")
    broken = WORK / "broken"
    shutil.copytree(out, broken)
    (broken / "素材.zip.002").unlink()
    job3 = StubJob([broken / "素材.zip.001"], "unzip")
    res3 = engine().run(job3, {}, WORK / "restore3")
    check("缺卷时报错", not res3.ok, str(res3))
    check("错误指明第 2 卷", "第 2 卷" in (res3.error or ""), res3.error or "")
    check("错误码可本地化",
          getattr(res3, "error_code", None) == "archive.volume_missing",
          str(getattr(res3, "error_code", None)))

    print("[4] 整包不足一卷：不分卷，直接给完整归档")
    small_src = WORK / "小包"
    small_src.mkdir()
    (small_src / "a.txt").write_text("小" * 100, encoding="utf-8")
    small_out = WORK / "smallvol"
    res4 = engine().run(StubJob([small_src], "zip-split"), {"volume_size": 100}, small_out)
    check("压缩成功", res4.ok, str(res4))
    check("没有 .001 残留", not list(small_out.glob("*.zip.*")),
          str([p.name for p in small_out.iterdir()]))
    whole = list(small_out.glob("小包.zip"))
    check("给出完整归档 小包.zip", bool(whole), str([p.name for p in small_out.iterdir()]))

    print("[5] 只有一卷的包也能解（用户手工改名的完整归档）")
    single_dir = WORK / "single"
    single_dir.mkdir()
    full = single_dir / "成品.zip"
    shutil.copyfile(whole[0] if whole else "", full) if whole else None
    renamed = single_dir / "成品.zip.001"
    if full.is_file():
        shutil.move(str(full), str(renamed))
        res5 = engine().run(StubJob([renamed], "unzip"), {}, WORK / "restore5")
        check("单卷解压成功", res5.ok, str(res5))
        hit = list((WORK / "restore5").rglob("a.txt"))
        check("解出 a.txt", bool(hit), str(list((WORK / "restore5").rglob("*"))))
    else:
        check("单卷解压成功", False, "前置产物缺失")

    print("[6] 卷号位宽 1 位（.1/.2）也认")
    wide = WORK / "wide"
    wide.mkdir()
    parts = sorted(out.glob("素材.zip.*"))
    for i, part in enumerate(parts, 1):
        shutil.copyfile(part, wide / f"素材.zip.{i}")
    res6 = engine().run(StubJob([wide / "素材.zip.1"], "unzip"), {}, WORK / "restore6")
    check("一位卷号可解", res6.ok, str(res6))
    hit6 = list((WORK / "restore6").rglob("数据.bin"))
    check("还原字节一致", bool(hit6) and hit6[0].read_bytes() == payload,
          str(len(hit6)))

    print("[7] 7Z 分卷同样可自检与回解")
    out7 = WORK / "7zvol"
    res7 = engine().run(StubJob([src_dir], "7z-split"), {"volume_size": 1}, out7)
    if res7.ok:
        vols7 = sorted(out7.glob("素材.7z.*"))
        check("产出多卷", len(vols7) >= 2, str([v.name for v in vols7]))
        check("首卷 7z 魔数", vols7[0].read_bytes()[:6] == b"7z\xbc\xaf\x27\x1c",
              repr(vols7[0].read_bytes()[:6]))
        res7b = engine().run(StubJob([vols7[0]], "unzip"), {}, WORK / "restore7")
        check("7z 分卷可解", res7b.ok, str(res7b))
        hit7 = list((WORK / "restore7").rglob("数据.bin"))
        check("7z 还原字节一致", bool(hit7) and hit7[0].read_bytes() == payload,
              str(len(hit7)))
    else:
        check("产出多卷", False, str(res7))

    print()
    failed = [name for name, ok, _ in results if not ok]
    print(f"合计 {len(results)} 项，失败 {len(failed)} 项")
    for name in failed:
        print("  未过：", name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

