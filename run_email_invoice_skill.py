from __future__ import annotations

import argparse
import csv
import os
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="邮箱发票下载与自动分类总入口。")
    parser.add_argument("--email", action="append", required=True, help="邮箱账号，可重复指定")
    parser.add_argument(
        "--provider",
        action="append",
        required=True,
        help="邮箱类型，与 --email 一一对应：qq / foxmail / 163 / 126 / yeah / custom",
    )
    parser.add_argument("--since", required=True, help="开始抓取日期，格式 YYYY-MM-DD")
    parser.add_argument("--name", default="", help="本次结果名称，默认按日期生成")
    parser.add_argument(
        "--local-dir",
        required=True,
        help="用户确认的本地工作目录；已有原始材料时填写原始材料所在文件夹，邮箱下载、预览清单、分类结果都会放在这里",
    )
    parser.add_argument("--password-env", default="MAIL_IMAP_PASSWORD", help="授权码环境变量名")
    parser.add_argument("--max-messages", type=int, default=500, help="每个邮箱最多扫描邮件数")
    parser.add_argument("--subject-keyword", action="append", default=[], help="主题关键词，可重复")
    parser.add_argument("--sender-keyword", action="append", default=[], help="发件人关键词，可重复")
    parser.add_argument("--exclude-keyword", action="append", default=[], help="排除关键词，可重复")
    parser.add_argument("--preview-only", action="store_true", help="只预览，不下载、不分类")
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="只下载并生成核对清单，暂不进入发票分类",
    )
    parser.add_argument(
        "--conservative-attachment-scan",
        action="store_true",
        help="保守扫描：邮件文本未命中时，也检查附件名是否像发票",
    )
    parser.add_argument("--attempt-download-links", action="store_true", help="尝试下载正文中的发票链接")
    parser.add_argument("--allow-host", action="append", default=[], help="允许自动下载链接的域名关键词")
    parser.add_argument("--make-zip", action="store_true", help="额外生成分类结果压缩包；默认不打包")
    parser.add_argument(
        "--keep-work-files",
        action="store_true",
        help="兼容旧参数；新版默认本来就保留隐藏过程工作区，减少删除确认",
    )
    parser.add_argument(
        "--cleanup-work-files",
        action="store_true",
        help="分类成功后清理本次隐藏过程工作区；默认不清理，以减少删除确认",
    )
    return parser.parse_args()


def safe_name(value: str) -> str:
    bad = '\\/:*?"<>|\r\n'
    return ("".join("_" if ch in bad else ch for ch in value).strip(" .") or "unnamed")


def append_repeated(args: list[str], option: str, values: list[str]) -> None:
    for value in values:
        args.extend([option, value])


def helper_script(root: Path, script_name: str) -> Path:
    candidates = [
        Path(__file__).resolve().parent / script_name,
        root / "work" / script_name,
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit(f"找不到脚本：{script_name}")


def item_suffix(source_name: str, saved_path: str, source_url: str) -> str:
    for value in [source_name, saved_path]:
        suffix = Path(value).suffix.lower()
        if suffix:
            return suffix
    url_suffix = Path(urlparse(source_url).path).suffix.lower()
    return url_suffix or "无后缀/链接"


def write_download_review(
    local_dir: Path,
    accounts: list[str],
    providers: list[str],
    download_dirs: list[Path],
    preview_only: bool,
) -> tuple[Path, Path]:
    review_dir = local_dir / "下载核对"
    review_dir.mkdir(parents=True, exist_ok=True)
    detail_name = "邮箱预览核对清单.csv" if preview_only else "邮箱下载核对清单.csv"
    summary_name = "邮箱预览核对汇总.txt" if preview_only else "邮箱下载核对汇总.txt"
    detail_path = review_dir / detail_name
    summary_path = review_dir / summary_name

    detail_headers = [
        "邮箱账号",
        "邮箱类型",
        "邮箱抓取目录",
        "邮件UID",
        "邮件日期",
        "发件人",
        "主题",
        "条目类型",
        "源文件名",
        "文件类型",
        "是否已保存/下载",
        "保存路径",
        "源链接",
        "命中原因",
        "备注",
    ]
    detail_rows: list[dict[str, str]] = []
    summary_rows: list[dict[str, str]] = []
    total_counter: Counter[str] = Counter()

    for account, provider, download_dir in zip(accounts, providers, download_dirs):
        manifest_path = download_dir / "邮件发票抓取清单.csv"
        rows: list[dict[str, str]] = []
        if manifest_path.exists():
            with manifest_path.open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))

        counter: Counter[str] = Counter()
        mail_uids = {row.get("邮件UID", "") for row in rows if row.get("邮件UID", "")}
        for row in rows:
            source_name = row.get("源文件名", "")
            saved_path = row.get("保存路径", "")
            source_url = row.get("源链接", "")
            suffix = item_suffix(source_name, saved_path, source_url)
            item_type = row.get("条目类型", "")
            saved = "是" if saved_path else "否"
            counter["条目数"] += 1
            counter[f"条目类型:{item_type or '空'}"] += 1
            counter[f"文件类型:{suffix}"] += 1
            if saved_path:
                counter["已保存/下载"] += 1
            else:
                counter["未保存/仅记录"] += 1
            detail_rows.append(
                {
                    "邮箱账号": account,
                    "邮箱类型": provider,
                    "邮箱抓取目录": str(download_dir),
                    "邮件UID": row.get("邮件UID", ""),
                    "邮件日期": row.get("邮件日期", ""),
                    "发件人": row.get("发件人", ""),
                    "主题": row.get("主题", ""),
                    "条目类型": item_type,
                    "源文件名": source_name,
                    "文件类型": suffix,
                    "是否已保存/下载": saved,
                    "保存路径": saved_path,
                    "源链接": source_url,
                    "命中原因": row.get("命中原因", ""),
                    "备注": row.get("备注", ""),
                }
            )

        total_counter.update(counter)
        summary_rows.append(
            {
                "account": account,
                "provider": provider,
                "download_dir": str(download_dir),
                "manifest": str(manifest_path),
                "mail_count": str(len(mail_uids)),
                "item_count": str(counter["条目数"]),
                "saved_count": str(counter["已保存/下载"]),
                "not_saved_count": str(counter["未保存/仅记录"]),
                "attachment_count": str(counter["条目类型:附件"]),
                "link_count": str(counter["条目类型:链接"]),
                "pdf_count": str(counter["文件类型:.pdf"]),
                "ofd_count": str(counter["文件类型:.ofd"]),
                "xml_count": str(counter["文件类型:.xml"]),
                "zip_count": str(counter["文件类型:.zip"]),
                "image_count": str(counter["文件类型:.png"] + counter["文件类型:.jpg"] + counter["文件类型:.jpeg"]),
            }
        )

    with detail_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=detail_headers)
        writer.writeheader()
        writer.writerows(detail_rows)

    lines = [
        "邮箱发票下载核对汇总",
        "",
        f"模式：{'预览模式，仅记录不下载' if preview_only else '正式下载模式'}",
        f"邮箱数量：{len(download_dirs)}",
        f"记录条目总数：{total_counter['条目数']}",
        f"已保存/下载条目：{total_counter['已保存/下载']}",
        f"未保存/仅记录条目：{total_counter['未保存/仅记录']}",
        f"附件记录：{total_counter['条目类型:附件']}",
        f"链接记录：{total_counter['条目类型:链接']}",
        "",
        "按常见文件类型统计：",
        f"PDF：{total_counter['文件类型:.pdf']}",
        f"OFD：{total_counter['文件类型:.ofd']}",
        f"XML：{total_counter['文件类型:.xml']}",
        f"ZIP：{total_counter['文件类型:.zip']}",
        f"图片 PNG/JPG/JPEG：{total_counter['文件类型:.png'] + total_counter['文件类型:.jpg'] + total_counter['文件类型:.jpeg']}",
        "",
        "逐邮箱统计：",
    ]
    for item in summary_rows:
        lines.extend(
            [
                "",
                f"- 邮箱：{item['account']} ({item['provider']})",
                f"  抓取目录：{item['download_dir']}",
                f"  原始抓取清单：{item['manifest']}",
                f"  涉及邮件数：{item['mail_count']}",
                f"  条目数：{item['item_count']}",
                f"  已保存/下载：{item['saved_count']}",
                f"  未保存/仅记录：{item['not_saved_count']}",
                f"  附件/链接：{item['attachment_count']} / {item['link_count']}",
                f"  PDF/OFD/XML/ZIP/图片：{item['pdf_count']} / {item['ofd_count']} / {item['xml_count']} / {item['zip_count']} / {item['image_count']}",
            ]
        )
    lines.extend(
        [
            "",
            f"详细核对清单：{detail_path}",
            "",
            "建议核对方式：先看本汇总确认数量是否合理，再打开详细 CSV 按主题、发件人、文件名和保存路径逐项检查；确认无明显误抓后再进入分类。",
        ]
    )
    summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return detail_path, summary_path


def path_size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def format_size(size: int) -> str:
    value = float(size)
    for unit in ["B", "KB", "MB", "GB"]:
        if value < 1024 or unit == "GB":
            return f"{value:.1f}{unit}" if unit != "B" else f"{int(value)}B"
        value /= 1024
    return f"{value:.1f}GB"


def write_cleanup_suggestion(local_dir: Path, current_result_dir: Path, current_work_dir: Path) -> Path:
    review_dir = local_dir / "下载核对"
    review_dir.mkdir(parents=True, exist_ok=True)
    report_path = review_dir / "可清理文件清单.txt"
    candidates: list[tuple[str, Path, str]] = []

    if current_work_dir.exists():
        candidates.append(("本次隐藏过程目录", current_work_dir, "确认分类结果无误后通常可以清理"))

    for result_dir in sorted(local_dir.glob("分类结果_*")):
        if result_dir == current_result_dir:
            continue
        if result_dir.is_dir():
            candidates.append(("旧分类结果目录", result_dir, "如不再需要旧版本结果，可以清理"))

    for zip_file in sorted(local_dir.glob("分类结果_*.zip")):
        candidates.append(("旧分类结果压缩包", zip_file, "如不再需要旧版本压缩包，可以清理"))

    source_manifest = current_result_dir / "原始源文件清单.csv"
    if source_manifest.exists():
        try:
            with source_manifest.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    relpath = row.get("归档路径", "")
                    if relpath:
                        candidates.append(
                            (
                                "OFD/XML 原始源文件",
                                current_result_dir / relpath,
                                row.get("清理建议", "") or "确认 PDF/图片分类结果无误后可清理",
                            )
                        )
        except Exception:
            candidates.append(("OFD/XML 原始源文件清单", source_manifest, "清单读取失败时请人工打开核对"))

    lines = [
        "可清理文件清单",
        "",
        "说明：本工具默认不删除用户文件，也不创建隐藏结果备份。",
        "以下仅为清理建议；请在确认最新分类结果无误后，再由用户决定是否删除。",
        "",
        f"最新分类结果目录：{current_result_dir}",
        f"OFD/XML 原始源文件清单：{current_result_dir / '原始源文件清单.csv'}",
        "",
    ]
    if not candidates:
        lines.append("本次未发现建议清理的过程文件或旧结果。")
    else:
        total = 0
        for label, path, note in candidates:
            size = path_size(path)
            total += size
            lines.append(f"- 类型：{label}")
            lines.append(f"  路径：{path}")
            lines.append(f"  大小：{format_size(size)}")
            lines.append(f"  建议：{note}")
            lines.append("")
        lines.append(f"预计可清理空间合计：{format_size(total)}")
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def main() -> None:
    args = parse_args()
    if len(args.email) != len(args.provider):
        raise SystemExit("--email 和 --provider 数量必须一致")
    if not os.environ.get(args.password_env):
        raise SystemExit(
            f"环境变量 {args.password_env} 为空。这里要填邮箱 IMAP 授权码，不是邮箱登录密码。"
        )

    root = Path(__file__).resolve().parents[1]
    run_name = safe_name(args.name or f"{args.since}_邮箱发票自动分类")
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    local_dir = Path(args.local_dir).expanduser()
    work_root = local_dir / ".发票分类工作区"
    run_work_root = work_root / "runs" / f"{run_name}_{run_id}"
    fetch_root = run_work_root / "邮箱抓取"
    result_dir = local_dir / f"分类结果_{run_id}"
    source_dir = run_work_root / "分类源"
    source_manifest_output = local_dir / "下载核对" / "邮箱附件来源清单.csv"
    local_dir.mkdir(parents=True, exist_ok=True)
    download_dirs: list[Path] = []

    for email_account, provider in zip(args.email, args.provider):
        provider_name = safe_name(provider)
        account_name = safe_name(email_account.split("@")[0])
        download_dir = fetch_root / f"{run_name}_{provider_name}_{account_name}"
        download_dirs.append(download_dir)
        fetch_cmd = [
            sys.executable,
            str(helper_script(root, "email_invoice_fetcher.py")),
            "--email",
            email_account,
            "--provider",
            provider,
            "--since",
            args.since,
            "--max-messages",
            str(args.max_messages),
            "--download-dir",
            str(download_dir),
            "--password-env",
            args.password_env,
        ]
        append_repeated(fetch_cmd, "--subject-keyword", args.subject_keyword)
        append_repeated(fetch_cmd, "--sender-keyword", args.sender_keyword)
        append_repeated(fetch_cmd, "--exclude-keyword", args.exclude_keyword)
        append_repeated(fetch_cmd, "--allow-host", args.allow_host)
        if args.preview_only:
            fetch_cmd.append("--preview-only")
        if args.conservative_attachment_scan:
            fetch_cmd.append("--conservative-attachment-scan")
        if args.attempt_download_links:
            fetch_cmd.append("--attempt-download-links")
        subprocess.run(fetch_cmd, check=True)

    detail_path, summary_path = write_download_review(
        local_dir,
        args.email,
        args.provider,
        download_dirs,
        args.preview_only,
    )
    print(f"核对汇总：{summary_path}")
    print(f"核对清单：{detail_path}")

    if args.preview_only:
        print("预览完成，未下载附件、未执行分类。")
        for download_dir in download_dirs:
            print(f"预览目录：{download_dir}")
        return

    if args.download_only:
        print("下载完成，已生成核对清单，未执行分类。")
        return

    classify_cmd = [
        sys.executable,
        str(helper_script(root, "classify_email_downloads.py")),
        "--name",
        run_name,
        "--result-dir",
        str(result_dir),
        "--source-dir",
        str(source_dir),
        "--source-manifest-output",
        str(source_manifest_output),
        "--dedupe-by-hash",
    ]
    for download_dir in download_dirs:
        classify_cmd.extend(["--download-dir", str(download_dir)])
    if args.make_zip:
        classify_cmd.append("--make-zip")
    if args.cleanup_work_files and not args.keep_work_files:
        classify_cmd.append("--cleanup-source")
    subprocess.run(classify_cmd, check=True)

    if args.cleanup_work_files and not args.keep_work_files and run_work_root.exists():
        shutil.rmtree(run_work_root)

    print(f"完成：{result_dir}")
    if args.cleanup_work_files and not args.keep_work_files:
        print("已清理本次隐藏过程工作区")
    else:
        print(f"已保留本次隐藏过程工作区：{run_work_root}")
    cleanup_report = write_cleanup_suggestion(local_dir, result_dir, run_work_root)
    print(f"最终清理确认清单：{cleanup_report}")
    print("所有可删除内容均已列入最终清单；不得自动删除，需用户最后统一确认。")


if __name__ == "__main__":
    main()
