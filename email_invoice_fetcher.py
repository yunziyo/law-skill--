from __future__ import annotations

"""
邮箱发票抓取器。

第一次使用前，建议先阅读：
work/邮箱发票抓取器_使用说明.md

重点准备：
1. Python 3
2. 已开启 IMAP 的邮箱
3. 邮箱授权码
4. 抓取时间范围和关键词
"""

import argparse
import csv
import email
import hashlib
import imaplib
import os
import re
import ssl
import sys
from dataclasses import dataclass
from datetime import datetime
from email.header import decode_header, make_header
from email.message import Message
from html import unescape
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse
from urllib.request import Request, urlopen


PROVIDER_PRESETS = {
    "qq": ("imap.qq.com", 993),
    "foxmail": ("imap.qq.com", 993),
    "163": ("imap.163.com", 993),
    "126": ("imap.126.com", 993),
    "yeah": ("imap.yeah.net", 993),
}

DEFAULT_ATTACHMENT_SUFFIXES = {
    ".pdf",
    ".ofd",
    ".xml",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".csv",
    ".eml",
}

DEFAULT_INVOICE_KEYWORDS = [
    "发票",
    "电子发票",
    "专用发票",
    "普通发票",
    "开票",
    "invoice",
    "billing",
]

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

CONSERVATIVE_ATTACHMENT_KEYWORDS = [
    "发票",
    "电子发票",
    "开票",
    "invoice",
    "fapiao",
    "dzfp",
    "ofd",
    "xml",
]


@dataclass
class FetchResult:
    message_uid: str
    folder: str
    subject: str
    sender: str
    mail_date: str
    item_type: str
    source_name: str
    saved_path: str
    source_url: str
    match_reason: str
    note: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="从邮箱 IMAP 抓取发票附件与疑似发票下载链接。"
    )
    parser.add_argument("--email", required=True, help="邮箱账号")
    parser.add_argument(
        "--provider",
        default="qq",
        help="邮箱类型：qq / foxmail / 163 / 126 / yeah / custom",
    )
    parser.add_argument("--imap-host", default="", help="自定义 IMAP 主机")
    parser.add_argument("--imap-port", type=int, default=0, help="自定义 IMAP 端口")
    parser.add_argument(
        "--password-env",
        default="MAIL_IMAP_PASSWORD",
        help="存放邮箱授权码/密码的环境变量名",
    )
    parser.add_argument("--folder", default="INBOX", help="IMAP 文件夹，默认 INBOX")
    parser.add_argument("--since", default="", help="仅抓取该日期之后的邮件，格式 YYYY-MM-DD")
    parser.add_argument(
        "--max-messages",
        type=int,
        default=200,
        help="最多处理多少封命中的邮件，默认 200",
    )
    parser.add_argument(
        "--subject-keyword",
        action="append",
        default=[],
        help="可重复指定：要求主题中包含该关键词",
    )
    parser.add_argument(
        "--sender-keyword",
        action="append",
        default=[],
        help="可重复指定：要求发件人中包含该关键词",
    )
    parser.add_argument(
        "--exclude-keyword",
        action="append",
        default=[],
        help="可重复指定：主题、发件人或正文包含该词时跳过，防止误抓",
    )
    parser.add_argument(
        "--preview-only",
        action="store_true",
        help="只生成预览清单，不下载附件或链接，用于第一次确认抓取范围",
    )
    parser.add_argument(
        "--conservative-attachment-scan",
        action="store_true",
        help="保守扫描：邮件文本未命中时，也检查附件名是否像发票",
    )
    parser.add_argument(
        "--download-dir",
        default="outputs/email_invoice_downloads",
        help="下载输出目录",
    )
    parser.add_argument(
        "--attempt-download-links",
        action="store_true",
        help="尝试下载邮件正文中可直接下载的发票链接",
    )
    parser.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="允许自动下载链接的域名关键词，可重复指定",
    )
    return parser.parse_args()


def resolve_imap(provider: str, host: str, port: int) -> tuple[str, int]:
    if host and port:
        return host, port
    preset = PROVIDER_PRESETS.get(provider.lower())
    if preset:
        return preset
    raise SystemExit("未识别的邮箱类型，请提供 --imap-host 和 --imap-port")


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    try:
        return repair_mojibake(str(make_header(decode_header(value))))
    except Exception:
        return repair_mojibake(value)


def mojibake_score(value: str) -> int:
    score = value.count("�") * 20
    score += sum(value.count(marker) * 6 for marker in MOJIBAKE_MARKERS)
    score += sum(value.count(keyword) * -8 for keyword in GOOD_FILENAME_KEYWORDS)
    return score


def repair_mojibake(value: str) -> str:
    """Repair common UTF-8-as-GBK/Latin-1 filename mojibake without touching normal names."""
    if not value:
        return value
    candidates = {value}
    for source_encoding in ("gb18030", "gbk", "cp936", "latin1", "cp437"):
        try:
            raw = value.encode(source_encoding)
        except Exception:
            continue
        for target_encoding in ("utf-8",):
            try:
                candidates.add(raw.decode(target_encoding))
            except Exception:
                continue
    return min(candidates, key=lambda item: (mojibake_score(item), len(item)))


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", name).strip(" .")
    return cleaned or "unnamed"


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def message_matches(
    subject: str,
    sender: str,
    body_text: str,
    attachment_names: Iterable[str],
    subject_keywords: Iterable[str],
    sender_keywords: Iterable[str],
    exclude_keywords: Iterable[str],
    conservative_attachment_scan: bool,
) -> tuple[bool, str]:
    attachment_text = " ".join(attachment_names)
    content = " ".join([subject, sender, body_text, attachment_text]).lower()
    excluded = [k for k in exclude_keywords if k.lower() in content]
    if excluded:
        return False, f"命中排除关键词：{';'.join(excluded)}"
    mail_text = " ".join([subject, sender, body_text]).lower()
    invoice_hits = [keyword for keyword in DEFAULT_INVOICE_KEYWORDS if keyword.lower() in mail_text]
    attachment_hits = [
        keyword
        for keyword in CONSERVATIVE_ATTACHMENT_KEYWORDS
        if keyword.lower() in attachment_text.lower()
    ]
    attachment_suffix_hits = [
        name
        for name in attachment_names
        if Path(name).suffix.lower() in {".pdf", ".ofd", ".xml", ".zip"}
    ]
    if not invoice_hits:
        if conservative_attachment_scan and (attachment_hits or attachment_suffix_hits):
            invoice_hits = []
        else:
            return False, "邮件主题/正文未命中发票关键词"
    if subject_keywords and not any(k.lower() in subject.lower() for k in subject_keywords):
        return False, "未命中主题限定关键词"
    if sender_keywords and not any(k.lower() in sender.lower() for k in sender_keywords):
        return False, "未命中发件人限定关键词"
    reasons = []
    if invoice_hits:
        reasons.append(f"邮件文本发票关键词：{';'.join(invoice_hits[:5])}")
    if attachment_hits:
        reasons.append(f"附件名发票关键词：{';'.join(attachment_hits[:5])}")
    if conservative_attachment_scan and attachment_suffix_hits and not invoice_hits:
        reasons.append("保守扫描：邮件文本未命中，但存在 PDF/OFD/XML/ZIP 附件")
    if subject_keywords:
        reasons.append(f"主题限定：{';'.join(subject_keywords)}")
    if sender_keywords:
        reasons.append(f"发件人限定：{';'.join(sender_keywords)}")
    return True, "；".join(reasons)


def extract_text_bodies(msg: Message) -> tuple[str, str]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            content_type = part.get_content_type()
            payload = decode_part(part)
            if not payload:
                continue
            if content_type == "text/plain":
                plain_parts.append(payload)
            elif content_type == "text/html":
                html_parts.append(payload)
    else:
        payload = decode_part(msg)
        if msg.get_content_type() == "text/html":
            html_parts.append(payload)
        else:
            plain_parts.append(payload)
    return "\n".join(plain_parts), "\n".join(html_parts)


def decode_part(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True) or b""
    except Exception:
        return ""
    charset = part.get_content_charset() or "utf-8"
    for encoding in [charset, "utf-8", "gb18030", "gbk", "latin1"]:
        try:
            return payload.decode(encoding)
        except Exception:
            continue
    return ""


def extract_links(text: str) -> list[str]:
    if not text:
        return []
    text = unescape(text)
    matches = re.findall(r"https?://[^\s'\"<>]+", text, flags=re.IGNORECASE)
    seen: set[str] = set()
    result: list[str] = []
    for url in matches:
        cleaned = url.rstrip(").,;")
        if cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def looks_like_invoice_link(url: str) -> bool:
    lowered = url.lower()
    return any(
        keyword in lowered
        for keyword in [
            "invoice",
            "fapiao",
            "发票",
            "download",
            "bill",
            "ofd",
            "pdf",
            "xml",
        ]
    )


def save_attachment(
    part: Message,
    target_dir: Path,
    uid: str,
    saved_names: set[str],
) -> tuple[str, str] | None:
    filename = decode_mime(part.get_filename())
    if not filename:
        filename = f"attachment_{uid}"
    suffix = Path(filename).suffix.lower()
    if suffix not in DEFAULT_ATTACHMENT_SUFFIXES:
        return None
    payload = part.get_payload(decode=True)
    if not payload:
        return None
    stem = safe_name(Path(filename).stem)
    name = safe_name(filename)
    candidate = name
    index = 2
    while candidate in saved_names or (target_dir / candidate).exists():
        candidate = f"{stem}_{index}{suffix}"
        index += 1
    (target_dir / candidate).write_bytes(payload)
    saved_names.add(candidate)
    return filename, str(target_dir / candidate)


def save_direct_link(
    url: str,
    target_dir: Path,
    uid: str,
    saved_names: set[str],
    allow_hosts: Iterable[str],
) -> tuple[str, str, str]:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if allow_hosts and not any(token.lower() in host for token in allow_hosts):
        return "", "", "链接已识别，但域名未在允许下载名单中，仅记录不下载"
    suffix = Path(parsed.path).suffix.lower()
    if suffix and suffix not in DEFAULT_ATTACHMENT_SUFFIXES:
        return "", "", "链接已识别，但扩展名不在自动下载范围"
    fallback_suffix = suffix or ".bin"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    candidate = f"link_{uid}_{digest}{fallback_suffix}"
    while candidate in saved_names or (target_dir / candidate).exists():
        digest = hashlib.sha1((url + candidate).encode("utf-8")).hexdigest()[:10]
        candidate = f"link_{uid}_{digest}{fallback_suffix}"
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=30) as response:
        data = response.read()
    (target_dir / candidate).write_bytes(data)
    saved_names.add(candidate)
    return candidate, str(target_dir / candidate), ""


def imap_since_token(value: str) -> str:
    dt = datetime.strptime(value, "%Y-%m-%d")
    return dt.strftime("%d-%b-%Y")


def connect_imap(host: str, port: int, account: str, password: str) -> imaplib.IMAP4_SSL:
    context = ssl.create_default_context()
    client = imaplib.IMAP4_SSL(host, port, ssl_context=context)
    client.login(account, password)
    return client


def main() -> None:
    args = parse_args()
    password = os.environ.get(args.password_env, "")
    if not password:
        raise SystemExit(f"环境变量 {args.password_env} 为空，请先写入邮箱授权码或密码")

    host, port = resolve_imap(args.provider, args.imap_host, args.imap_port)
    root = Path(__file__).resolve().parents[1]
    output_root = Path(args.download_dir)
    if not output_root.is_absolute():
        output_root = root / output_root
    attachments_dir = output_root / "attachments"
    links_dir = output_root / "downloaded_links"
    ensure_dir(attachments_dir)
    ensure_dir(links_dir)

    manifest_path = output_root / "邮件发票抓取清单.csv"
    results: list[FetchResult] = []
    saved_attachment_names: set[str] = set()
    saved_link_names: set[str] = set()

    client = connect_imap(host, port, args.email, password)
    try:
        status, _ = client.select(args.folder, readonly=True)
        if status != "OK":
            raise SystemExit(f"无法打开文件夹 {args.folder}")

        criteria: list[str] = ["ALL"]
        if args.since:
            criteria.extend(["SINCE", imap_since_token(args.since)])
        status, data = client.uid("search", None, *criteria)
        if status != "OK":
            raise SystemExit("IMAP 搜索失败")
        uids = data[0].split()
        if args.max_messages > 0:
            uids = uids[-args.max_messages :]

        for raw_uid in uids:
            uid = raw_uid.decode("utf-8", errors="ignore")
            status, payload = client.uid("fetch", raw_uid, "(RFC822)")
            if status != "OK" or not payload or not payload[0]:
                continue
            raw_message = payload[0][1]
            if not raw_message:
                continue
            msg = email.message_from_bytes(raw_message)
            subject = decode_mime(msg.get("Subject"))
            sender = decode_mime(msg.get("From"))
            mail_date = decode_mime(msg.get("Date"))
            plain_text, html_text = extract_text_bodies(msg)
            merged_text = "\n".join([plain_text, html_text])
            attachment_names = [
                decode_mime(part.get_filename())
                for part in msg.walk()
                if part.get_content_disposition() == "attachment" and part.get_filename()
            ]

            matched, match_reason = message_matches(
                subject,
                sender,
                merged_text,
                attachment_names,
                args.subject_keyword,
                args.sender_keyword,
                args.exclude_keyword,
                args.conservative_attachment_scan,
            )
            if not matched:
                continue

            for part in msg.walk():
                if part.get_content_disposition() != "attachment":
                    continue
                original_name = decode_mime(part.get_filename()) or f"attachment_{uid}"
                suffix = Path(original_name).suffix.lower()
                if suffix not in DEFAULT_ATTACHMENT_SUFFIXES:
                    continue
                if args.preview_only:
                    saved_path = ""
                    note = "预览模式：识别到附件但未下载"
                else:
                    saved = save_attachment(part, attachments_dir, uid, saved_attachment_names)
                    if not saved:
                        continue
                    original_name, saved_path = saved
                    note = "邮件附件已保存"
                results.append(
                    FetchResult(
                        message_uid=uid,
                        folder=args.folder,
                        subject=subject,
                        sender=sender,
                        mail_date=mail_date,
                        item_type="附件",
                        source_name=original_name,
                        saved_path=saved_path,
                        source_url="",
                        match_reason=match_reason,
                        note=note,
                    )
                )

            link_candidates = [
                url
                for url in extract_links(merged_text)
                if looks_like_invoice_link(url)
            ]
            for url in link_candidates:
                note = "识别到疑似发票下载链接"
                saved_name = ""
                saved_path = ""
                if args.preview_only:
                    note = "预览模式：识别到疑似发票链接但未下载"
                elif args.attempt_download_links:
                    try:
                        saved_name, saved_path, extra_note = save_direct_link(
                            url,
                            links_dir,
                            uid,
                            saved_link_names,
                            args.allow_host,
                        )
                        note = extra_note or "已尝试下载链接内容"
                    except Exception as exc:
                        note = f"链接已识别，但自动下载失败：{exc}"
                results.append(
                    FetchResult(
                        message_uid=uid,
                        folder=args.folder,
                        subject=subject,
                        sender=sender,
                        mail_date=mail_date,
                        item_type="链接",
                        source_name=saved_name,
                        saved_path=saved_path,
                        source_url=url,
                        match_reason=match_reason,
                        note=note,
                    )
                )
    finally:
        try:
            client.logout()
        except Exception:
            pass

    headers = [
        "邮件UID",
        "邮箱文件夹",
        "邮件日期",
        "发件人",
        "主题",
        "条目类型",
        "源文件名",
        "保存路径",
        "源链接",
        "命中原因",
        "备注",
    ]
    with manifest_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for item in results:
            writer.writerow(
                [
                    item.message_uid,
                    item.folder,
                    item.mail_date,
                    item.sender,
                    item.subject,
                    item.item_type,
                    item.source_name,
                    item.saved_path,
                    item.source_url,
                    item.match_reason,
                    item.note,
                ]
            )

    print(f"已完成。共记录 {len(results)} 条附件/链接。")
    print(f"输出目录：{output_root}")
    print(f"清单文件：{manifest_path}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
