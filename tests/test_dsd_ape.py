"""DSD (DSF) 与 Monkey's Audio (APE) 只读音频源测试。

DSF 是 1bit/2.8MHz 的 DSD 容器，FFmpeg 解成 352.8kHz PCM；项目在无损目标
统一降到 88.2kHz，有损目标降到 48kHz（AMR 固定 8kHz 除外）。

DSF 测试文件由本脚本按 DSF 规范现场生成（静音块），不依赖外部版权样本。
APE 没有可用的开源编码器，实体解码只在设置 OMNIFORM_APE_SAMPLE 或本地
`.runtime/temp/dsf_test/sh3.ape` 存在时执行，否则只验证识别与目标列表。
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from bootstrap import build_service  # noqa: E402
from domain.model import MEDIA, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "dsd_ape_test"
FFPROBE = ROOT / "tools" / "ffmpeg" / "ffprobe.exe"
passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}  {detail}")


def convert(svc, src: Path, ext: str):
    jid = svc.convert([src], Format(ext, MEDIA))
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


def make_dsf(path: Path, seconds: float = 0.05) -> None:
    """生成合法的双声道 DSF 静音文件；块大小 4096，块内按声道交错。"""
    rate, channels, block = 2822400, 2, 4096
    samples = int(rate * seconds)
    bytes_per_channel = (samples + 7) // 8
    blocks = (bytes_per_channel + block - 1) // block
    payload = bytearray()
    for _ in range(blocks):
        for _ in range(channels):
            payload += bytes([0x69]) * block

    fmt_size = 52
    data_size = 12 + len(payload)
    file_size = 28 + fmt_size + data_size
    out = bytearray()
    out += b"DSD " + struct.pack("<QQQ", 28, file_size, 0)
    out += b"fmt " + struct.pack(
        "<QIIIIIIQII", fmt_size, 1, 0, 2, channels, rate, 1,
        samples, block, 0,
    )
    out += b"data" + struct.pack("<Q", data_size) + payload
    path.write_bytes(out)


def probe(path: Path) -> dict[str, str]:
    if not FFPROBE.is_file():
        return {}
    proc = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,sample_rate,channels",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    keys = ("codec_name", "sample_rate", "channels")
    return dict(zip(keys, lines, strict=False))


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    svc = build_service()
    svc.storage.set_default_dir(TMP / "out")

    dsf = TMP / "silence.dsf"
    make_dsf(dsf)

    print("\n=== 1. DSF 识别与目标列表 ===")
    check("DSF 魔数识别", svc.detector.detect(dsf).ext == "dsf",
          str(svc.detector.detect(dsf)))
    check("DSF 头为 DSD ", dsf.read_bytes()[:4] == b"DSD ", dsf.read_bytes()[:4].hex())
    targets = {t.ext for t in svc.targets_for(dsf) if t.category == MEDIA}
    check("DSF 目标含 wav/flac/mp3/m4a/alac",
          {"wav", "flac", "mp3", "m4a", "alac"} <= targets, str(targets))
    check("DSF 不把 dsf 当输出目标", "dsf" not in targets, str(targets))

    print("\n=== 2. DSF → 无损音频 ===")
    for ext, rate in (("wav", "88200"), ("flac", "88200"), ("alac", "88200")):
        status, out, err = convert(svc, dsf, ext)
        check(f"dsf → {ext} 完成", status == "done" and bool(out),
              f"{status} {err}")
        if out:
            info = probe(Path(out))
            check(f"dsf → {ext} 采样率降到 {rate}",
                  info.get("sample_rate") == rate, str(info))
            check(f"dsf → {ext} 双声道", info.get("channels") == "2", str(info))
            if ext == "alac":
                check("dsf → alac 使用 M4A 封装",
                      Path(out).suffix.lower() == ".m4a", str(out))

    print("\n=== 3. DSF → 有损音频 ===")
    for ext in ("mp3", "m4a"):
        status, out, err = convert(svc, dsf, ext)
        check(f"dsf → {ext} 完成", status == "done" and bool(out),
              f"{status} {err}")
        if out:
            info = probe(Path(out))
            check(f"dsf → {ext} 采样率 48kHz",
                  info.get("sample_rate") == "48000", str(info))

    print("\n=== 4. 坏 DSF ===")
    bad = TMP / "bad.dsf"
    bad.write_bytes(dsf.read_bytes()[:28])
    status, _, err = convert(svc, bad, "wav")
    check("坏 DSF 失败且原因可读", status == "failed" and bool(err), f"{status} {err}")

    print("\n=== 5. APE 识别与目标列表 ===")
    fake_ape = TMP / "fake.ape"
    fake_ape.write_bytes(b"MAC " + b"\x00" * 64)
    check("APE 魔数识别", svc.detector.detect(fake_ape).ext == "ape",
          str(svc.detector.detect(fake_ape)))
    ape_targets = {t.ext for t in svc.targets_for(fake_ape) if t.category == MEDIA}
    check("APE 目标含 wav/flac/mp3",
          {"wav", "flac", "mp3"} <= ape_targets, str(ape_targets))
    check("APE 不把 ape 当输出目标", "ape" not in ape_targets, str(ape_targets))
    status, _, err = convert(svc, fake_ape, "wav")
    check("坏 APE 失败且原因可读", status == "failed" and bool(err), f"{status} {err}")

    print("\n=== 6. APE 实体解码（可选样本）===")
    sample = os.environ.get("OMNIFORM_APE_SAMPLE") or str(
        ROOT / ".runtime" / "temp" / "dsf_test" / "sh3.ape")
    if Path(sample).is_file():
        status, out, err = convert(svc, Path(sample), "flac")
        check("APE → FLAC 完成", status == "done" and bool(out),
              f"{status} {err}")
        if out:
            info = probe(Path(out))
            check("APE → FLAC 为 FLAC 且双声道",
                  info.get("codec_name") == "flac" and info.get("channels") == "2",
                  str(info))
    else:
        print("  [跳过] 未提供 APE 样本（设置 OMNIFORM_APE_SAMPLE 可跑实体解码）")

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
