from __future__ import annotations

import argparse
import csv
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path


MOJIBAKE_MARKERS = (
    "鐩",
    "鐨",
    "鎴",
    "鍙",
    "绛",
    "浠",
    "佹",
    "涓",
    "鏂",
    "缂",
    "鍚",
    "妗",
    "锛",
    "Ã",
    "Â",
    "µ",
    "σ",
    "τ",
    "Φ",
    "┤",
    "╣",
    "�",
)

GOOD_FILENAME_KEYWORDS = (
    "发票",
    "电子",
    "咨询",
    "服务",
    "交通",
    "餐饮",
    "住宿",
    "差旅",
    "办公",
    "停车",
    "直接",
    "开票",
    "腾讯",
    "百度",
    "滴滴",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="合并邮箱抓取结果并调用发票分类器。")
    parser.add_argument(
        "--download-dir",
        action="append",
        required=True,
        help="邮箱抓取器输出目录，可重复指定",
    )
    parser.add_argument(
        "--name",
        default="email_invoices",
        help="本次分类结果名称，用于生成工作目录、输出目录和 zip 名称",
    )
    parser.add_argument(
        "--result-dir",
        default="",
        help="分类结果输出目录；不填时默认输出到首个抓取目录所在工作目录的 分类结果 下",
    )
    parser.add_argument(
        "--source-dir",
        default="",
        help="分类前的合并/解压工作目录；不填时默认输出到隐藏工作区 .发票分类工作区 下",
    )
    parser.add_argument(
        "--source-manifest-output",
        default="",
        help="将邮箱附件来源清单额外复制到该路径，方便清理过程目录后仍可核对",
    )
    parser.add_argument(
        "--dedupe-by-hash",
        action="store_true",
        help="按文件哈希去重后再分类，仍会生成来源清单",
    )
    parser.add_argument(
        "--make-zip",
        action="store_true",
        help="额外生成分类结果压缩包；默认不打包",
    )
    parser.add_argument(
        "--refresh-result",
        action="store_true",
        help="兼容旧命令参数；新版不直接删除结果目录，若目录已存在会自动改用带时间后缀的新目录",
    )
    parser.add_argument(
        "--cleanup-source",
        action="store_true",
        help="分类成功后删除合并/解压工作目录；默认保留，便于排查",
    )
    return parser.parse_args()


def safe_name(value: str) -> str:
    bad = '\\/:*?"<>|\r\n'
    cleaned = "".join("_" if ch in bad else ch for ch in value).strip(" .")
    return cleaned or "unnamed"


def mojibake_score(value: str) -> int:
    score = value.count("�") * 20
    score += sum(value.count(marker) * 6 for marker in MOJIBAKE_MARKERS)
    score += sum(value.count(keyword) * -8 for keyword in GOOD_FILENAME_KEYWORDS)
    return score


def best_decoded_filename(candidates: list[str]) -> str:
    cleaned = [candidate for candidate in candidates if candidate]
    if not cleaned:
        return "unnamed"
    return min(cleaned, key=lambda item: (mojibake_score(item), len(item)))


def copy_with_unique_name(src: Path, dest_dir: Path, prefix: str) -> Path:
    base_name = safe_name(f"{prefix}__{src.name}")
    candidate = dest_dir / base_name
    stem = candidate.stem
    suffix = candidate.suffix
    index = 2
    while candidate.exists():
        candidate = dest_dir / f"{stem}_{index}{suffix}"
        index += 1
    shutil.copy2(src, candidate)
    return candidate


def sha1_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha1()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def zip_member_name(info: zipfile.ZipInfo) -> str:
    candidates = [info.filename]
    try:
        raw_name = info.filename.encode("cp437")
    except UnicodeEncodeError:
        raw_name = b""
    # Some invoice zip files contain UTF-8 names without setting the UTF-8 flag.
    # Try UTF-8 before GBK/GB18030; otherwise valid UTF-8 bytes can become mojibake.
    if raw_name:
        for encoding in ("utf-8", "gb18030", "gbk", "cp936"):
            try:
                candidates.append(raw_name.decode(encoding))
            except UnicodeDecodeError:
                continue
    return best_decoded_filename(candidates)


def extract_zip(zip_path: Path, depth: int = 0) -> Path | None:
    if depth > 8:
        return None
    target = zip_path.with_name(f"{zip_path.stem}__unzipped")
    try:
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                member_name = safe_name(zip_member_name(info).replace("\\", "/"))
                member_path = target / member_name
                if info.is_dir():
                    member_path.mkdir(parents=True, exist_ok=True)
                    continue
                member_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, member_path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                if member_path.suffix.lower() == ".zip":
                    extract_zip(member_path, depth + 1)
        return target
    except Exception:
        return None


def helper_script(root: Path, script_name: str) -> Path:
    candidates = [
        Path(__file__).resolve().parent / script_name,
        root / "work" / script_name,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit(f"找不到脚本：{script_name}")


def infer_local_dir(download_dir: Path) -> Path:
    parts = download_dir.parts
    if "邮箱抓取" in parts:
        index = parts.index("邮箱抓取")
        if index >= 1 and Path(*parts[:index]).name == ".发票分类工作区":
            return Path(*parts[: index - 1])
        return Path(*parts[:index])
    return download_dir.parent


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = path.with_name(f"{path.name}_{stamp}")
    index = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.name}_{stamp}_{index}")
        index += 1
    return candidate


def main() -> None:
    args = parse_args()
    root = Path(__file__).resolve().parents[1]
    run_name = safe_name(args.name)
    first_download_dir = Path(args.download_dir[0]).expanduser()
    local_dir = infer_local_dir(first_download_dir)
    default_work_root = local_dir / ".发票分类工作区"
    source_root = (
        Path(args.source_dir).expanduser()
        if args.source_dir
        else default_work_root / "分类源" / f"{run_name}_source"
    )
    extracted_root = source_root / "extracted"
    result_root = Path(args.result_dir).expanduser() if args.result_dir else local_dir / "分类结果"
    zip_path = result_root.with_suffix(".zip")
    source_manifest = source_root / "邮箱附件来源清单.csv"
    source_manifest_output = Path(args.source_manifest_output).expanduser() if args.source_manifest_output else None

    source_root = unique_path(source_root)
    extracted_root = source_root / "extracted"
    source_manifest = source_root / "邮箱附件来源清单.csv"
    extracted_root.mkdir(parents=True, exist_ok=True)

    seen_hashes: dict[str, str] = {}
    manifest_rows: list[list[str]] = []
    copied_files: list[Path] = []

    for raw_dir in args.download_dir:
        download_dir = Path(raw_dir)
        label = safe_name(download_dir.name)
        for subdir_name in ["attachments", "downloaded_links"]:
            subdir = download_dir / subdir_name
            if not subdir.exists():
                continue
            for src in sorted(subdir.rglob("*")):
                if not src.is_file() or src.name.startswith("."):
                    continue
                file_hash = sha1_file(src)
                dedupe_note = ""
                if args.dedupe_by_hash and file_hash in seen_hashes:
                    dedupe_note = f"与 {seen_hashes[file_hash]} 内容相同，本次未重复复制"
                    copied_path = ""
                else:
                    copied = copy_with_unique_name(src, extracted_root, label)
                    copied_files.append(copied)
                    copied_path = str(copied)
                    seen_hashes[file_hash] = copied.name
                    if copied.suffix.lower() == ".zip":
                        extract_zip(copied)
                manifest_rows.append(
                    [
                        label,
                        str(src),
                        copied_path,
                        file_hash,
                        "是" if dedupe_note else "否",
                        dedupe_note,
                    ]
                )

    with source_manifest.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["邮箱抓取目录", "原始附件路径", "合并后路径", "文件哈希", "是否去重跳过", "备注"])
        writer.writerows(manifest_rows)
    if source_manifest_output:
        source_manifest_output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_manifest, source_manifest_output)

    env = os.environ.copy()
    env["CLASSIFY_SOURCE_DIR"] = str(extracted_root)
    env["CLASSIFY_RESULT_DIR"] = str(result_root)
    if args.make_zip:
        env["CLASSIFY_ZIP_PATH"] = str(zip_path)
    else:
        env["CLASSIFY_SKIP_ZIP"] = "1"
    subprocess.run(
        [sys.executable, str(helper_script(root, "classify_invoices.py"))],
        check=True,
        env=env,
    )

    print(f"已合并文件：{len(copied_files)}")
    print(f"来源清单：{source_manifest}")
    if source_manifest_output:
        print(f"核对来源清单副本：{source_manifest_output}")
    print(f"分类结果目录：{result_root}")
    if args.make_zip:
        print(f"分类结果压缩包：{zip_path}")
    if args.cleanup_source and source_root.exists():
        shutil.rmtree(source_root)
        print(f"已清理过程工作区：{source_root}")


if __name__ == "__main__":
    main()
