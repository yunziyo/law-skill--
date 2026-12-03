from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

import pdfplumber
from pypdf import PdfReader

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
STRUCTURED_INVOICE_SUFFIXES = {".ofd", ".xml"}

CATEGORIES = [
    "办公费",
    "招待费",
    "通讯费",
    "交通费",
    "差旅费",
    "车辆使用费用",
    "会务费",
    "培训费",
    "职工福利费",
    "业务咨询费",
    "人品薪酬",
    "固定资产",
    "不能提交的票",
    "待扔审核",
    "购买方异常_待人工确认",
    "非发票类付款凭证_流水材料",
    "电子发票原始源文件_待清理",
    "非PDF文件_未分类",
    "无法判断_待人工确认",
]
SPECIAL_FOLDERS = ["专票_待单独处理", "图片_二维码_需扫码"]
SYSTEM_EXPENSE_CATEGORIES = {
    "办公费",
    "招待费",
    "通讯费",
    "交通费",
    "差旅费",
    "车辆使用费用",
    "会务费",
    "培训费",
    "职工福利费",
    "业务咨询费",
}
FORBIDDEN_BROAD_CATEGORIES = {
    "办公类",
    "餐饮类",
    "差旅类",
    "交通类",
    "商品类",
    "住宿类",
}
FOLDER_NAME_MAP = {
    "不能提交的票": "01_不能提交的票",
    "无法判断_待人工确认": "02_无法判断_待人工确认",
    "非发票类付款凭证_流水材料": "03_非发票类付款凭证_流水材料",
    "图片_二维码_需扫码": "04_图片_二维码_需扫码",
    "专票_待单独处理": "05_专票_待单独处理",
    "购买方异常_待人工确认": "06_购买方异常_待人工确认",
    "电子发票原始源文件_待清理": "07_电子发票原始源文件_待清理",
    "待扔审核": "待扔审核",
}

SHENZHEN_RELATED_BUYERS = [
    "北京大成（深圳）律师事务所",
    "北京大成(深圳)律师事务所",
    "北京大成律师事务所",
]

OTHER_LOCATION_KEYWORDS = [
    "北京",
    "上海",
    "广州",
    "浙江",
    "杭州",
    "四川",
    "成都",
    "自贡",
    "大安区",
    "辽宁",
    "沈阳",
    "吉林",
    "吉林市",
    "桂林",
    "东莞",
    "佛山",
    "南京",
    "郴州",
    "昆明",
    "广西",
    "湖南",
    "中山",
    "南宁",
    "厦门",
    "珠海",
    "惠州",
    "苏州",
    "武汉",
    "长沙",
    "重庆",
    "西安",
    "郑州",
    "天津",
    "青岛",
    "无锡",
]


@dataclass
class Record:
    file_name: str
    original_path: str
    is_pdf: str
    is_formal_invoice: str
    material_type: str
    invoice_type: str = ""
    invoice_number: str = ""
    invoice_code: str = ""
    invoice_date: str = ""
    seller: str = ""
    buyer: str = ""
    item_name: str = ""
    total_amount: str = ""
    category: str = ""
    is_duplicate: str = "否"
    duplicate_group: str = ""
    duplicate_note: str = ""
    is_non_invoice_payment: str = "否"
    suggested_category: str = ""
    need_review: str = "否"
    basis: str = ""
    notes: str = ""
    extracted_text: str = ""
    file_hash: str = ""
    dest_relpath: str = ""
    special_relpath: str = ""
    image_scan_relpath: str = ""


def normalize_text(text: str) -> str:
    text = text.replace("\x00", "").replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def safe_file_name(value: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", value or "").strip(" .")
    return cleaned or "未命名文件"


def read_pdf_text(path: Path) -> str:
    chunks: list[str] = []
    try:
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages[:4]:
                chunks.append(page.extract_text() or "")
    except Exception:
        pass
    text = "\n".join(chunks).strip()
    if text:
        return normalize_text(text)

    try:
        reader = PdfReader(str(path))
        chunks = [(page.extract_text() or "") for page in reader.pages[:4]]
    except Exception:
        chunks = []
    return normalize_text("\n".join(chunks))


def read_pdf_tax_stamp_text(path: Path) -> str:
    """OCR the first-page header when a passenger invoice needs its tax-city rule."""
    try:
        with pdfplumber.open(path) as pdf:
            if not pdf.pages:
                return ""
            image = pdf.pages[0].to_image(resolution=180).original
            header = image.crop((0, 0, image.width, int(image.height * 0.45)))
            buffer = io.BytesIO()
            header.save(buffer, format="PNG")
        env = os.environ.copy()
        env["TESSDATA_PREFIX"] = env.get("TESSDATA_PREFIX", "/opt/homebrew/share/tessdata")
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "chi_sim+eng"],
            input=buffer.getvalue(),
            capture_output=True,
            check=False,
            env=env,
        )
        return normalize_text(result.stdout.decode("utf-8", errors="replace"))
    except Exception:
        return ""


def read_image_text(path: Path) -> str:
    try:
        env = os.environ.copy()
        env["TESSDATA_PREFIX"] = env.get("TESSDATA_PREFIX", "/opt/homebrew/share/tessdata")
        result = subprocess.run(
            ["tesseract", str(path), "stdout", "-l", "chi_sim+eng"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        return normalize_text(result.stdout)
    except Exception:
        return ""


def decode_text_bytes(data: bytes) -> str:
    for encoding in ["utf-8-sig", "utf-8", "gb18030", "gbk", "cp936"]:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def xml_text_from_bytes(data: bytes) -> str:
    raw = decode_text_bytes(data)
    snippets: list[str] = []
    try:
        root = ET.fromstring(raw.encode("utf-8"))
        for elem in root.iter():
            tag = str(elem.tag).split("}")[-1]
            value = (elem.text or "").strip()
            if value:
                snippets.append(f"{tag}: {value}")
    except Exception:
        pass
    if snippets:
        snippets.append(raw)
        return normalize_text("\n".join(snippets))
    without_tags = re.sub(r"<[^>]+>", "\n", raw)
    return normalize_text(without_tags or raw)


def read_xml_text(path: Path) -> str:
    try:
        return normalize_text(f"{path.name}\n{xml_text_from_bytes(path.read_bytes())}")
    except Exception:
        return path.name


def read_ofd_text(path: Path) -> str:
    chunks = [path.name]
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as zf:
                xml_names = [name for name in zf.namelist() if name.lower().endswith(".xml")]
                for name in sorted(xml_names)[:30]:
                    try:
                        chunks.append(f"--- {name} ---")
                        chunks.append(xml_text_from_bytes(zf.read(name)))
                    except Exception:
                        continue
                return normalize_text("\n".join(chunks))
        chunks.append(xml_text_from_bytes(path.read_bytes()))
    except Exception:
        pass
    return normalize_text("\n".join(chunks))


def read_structured_invoice_text(path: Path) -> str:
    if path.suffix.lower() == ".xml":
        return read_xml_text(path)
    if path.suffix.lower() == ".ofd":
        return read_ofd_text(path)
    return path.name


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def extract_invoice_number(text: str, file_name: str) -> str:
    patterns = [
        r"发票号码[：: ]+([0-9]{8,})",
        r"号码[：: ]+([0-9]{8,})",
        r"(?:InvoiceNo|InvoiceNumber|Fphm|FPHM)[：:\s]+([0-9]{8,})",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    long_numbers = re.findall(r"(?<!\d)([0-9]{20})(?!\d)", text)
    if long_numbers:
        return long_numbers[0]
    stem = Path(file_name).stem
    groups = re.findall(r"(?<!\d)([0-9]{8,})(?!\d)", stem)
    return groups[-1] if groups else ""


def extract_invoice_code(text: str, file_name: str) -> str:
    patterns = [
        r"发票代码[：: ]+([0-9]{10,12})",
        r"代码[：: ]+([0-9]{10,12})",
        r"(?:InvoiceCode|Fpdm|FPDM)[：:\s]+([0-9]{10,12})",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    stem = Path(file_name).stem
    m = re.search(r"(?<!\d)(1[0-9]{11})(?!\d)", stem)
    return m.group(1) if m else ""


def extract_invoice_date(text: str) -> str:
    m = re.search(r"开票日期[：: ]+([0-9]{4}年[0-9]{2}月[0-9]{2}日)", text)
    if m:
        return m.group(1)
    m = re.search(r"开票日期[：: ]+([0-9]{4}\s*年\s*[0-9]{2}\s*月\s*[0-9]{2}\s*日)", text)
    if m:
        return re.sub(r"\s+", "", m.group(1))
    m = re.search(r"([0-9]{4}年[0-9]{2}月[0-9]{2}日)", text)
    if m:
        return m.group(1)
    m = re.search(r"(?:开票日期|IssueDate|Kprq|KPRQ)[：:\s]+([0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2})", text)
    return m.group(1) if m else ""


PARTY_STOP_WORDS = [
    "统一社会信用代码",
    "纳税人识别号",
    "纳税人识别号",
    "地址电话",
    "地址、电话",
    "电话",
    "开户行",
    "账号",
    "项目名称",
    "货物或应税",
    "规格型号",
    "单位",
    "数量",
]


def compact_without_space(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def normalize_ocr_party_text(text: str) -> str:
    table = str.maketrans(
        {
            "(": "（",
            ")": "）",
            "〈": "（",
            "〉": "）",
            "<": "（",
            ">": "）",
            "﹙": "（",
            "﹚": "）",
        }
    )
    return compact_without_space(text).translate(table)


def expected_buyer_from_text(text: str) -> str:
    normalized = normalize_ocr_party_text(text)
    if re.search(r"北京大成（深圳）律师事务所", normalized):
        return "北京大成（深圳）律师事务所"
    if "北京大成律师事务所" in normalized:
        return "北京大成律师事务所"
    return ""


def extract_seller_after_expected_buyer(text: str) -> str:
    normalized = normalize_ocr_party_text(text)
    buyer_match = re.search(r"北京大成（深圳）律师事务所|北京大成律师事务所", normalized)
    if not buyer_match:
        return ""
    tail = normalized[buyer_match.end() : buyer_match.end() + 220]
    seller_patterns = [
        r"(?:销售方信息|销售方名称|销方信息|销方名称|销名称|销|售|稍|全|\|)?(?:名称|Seth)?[：:]?([\u4e00-\u9fffA-Za-z0-9（）()]{2,90}?(?:有限责任公司|有限公司|分公司|停车场|服务部|餐厅|饭店|酒店|宾馆|管理部|中心|店))",
        r"(?:销售方信息|销售方名称|销方信息|销方名称|销名称|销|售|稍|全|\|)?(?:名称|Seth)[：:]?([^:：]{3,80}?)(?:统一社会信用代码|纳税人识别号|项目名称|信|$)",
    ]
    for pattern in seller_patterns:
        match = re.search(pattern, tail)
        if match:
            return cleanup_name(match.group(1))
    return ""


def section_after_marker(text: str, markers: list[str]) -> tuple[int, int, str]:
    positions = [(text.find(marker), len(marker)) for marker in markers if text.find(marker) >= 0]
    if not positions:
        return -1, 0, ""
    start, marker_len = min(positions, key=lambda item: item[0])
    return start, marker_len, text[start + marker_len :]


def trim_section(section: str, stop_markers: list[str]) -> str:
    indexes = [section.find(marker) for marker in stop_markers if section.find(marker) >= 0]
    if indexes:
        section = section[: min(indexes)]
    return section


def extract_party_name_from_section(section: str) -> str:
    section = trim_section(section, PARTY_STOP_WORDS)
    if "名称" in section:
        section = section.split("名称", 1)[1]
    section = re.sub(r"^[：:]+", "", section)
    return cleanup_name(section)


def extract_party_sections(compact_text: str) -> tuple[str, str]:
    buyer_markers = ["购买方信息", "购买方名称", "购方信息", "购方名称", "购名称"]
    seller_markers = ["销售方信息", "销售方名称", "销售信息", "销方信息", "销方名称", "销名称"]
    buyer_start, buyer_marker_len, buyer_tail = section_after_marker(compact_text, buyer_markers)
    seller_start, seller_marker_len, seller_tail = section_after_marker(compact_text, seller_markers)
    buyer_section = ""
    seller_section = ""
    if buyer_start >= 0:
        if seller_start > buyer_start:
            buyer_section = compact_text[buyer_start + buyer_marker_len : seller_start]
        else:
            buyer_section = trim_section(buyer_tail, seller_markers + PARTY_STOP_WORDS)
    if seller_start >= 0:
        seller_section = trim_section(
            compact_text[seller_start + seller_marker_len :],
            ["购买方信息", "购买方", "购方信息", "购方", "备注", "合计"] + PARTY_STOP_WORDS,
        )
    return buyer_section, seller_section


def extract_buyer_seller(text: str) -> tuple[str, str]:
    buyer = ""
    seller = ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    compact_text = compact_without_space(text)
    buyer_section, seller_section = extract_party_sections(compact_text)
    if buyer_section:
        buyer = extract_party_name_from_section(buyer_section)
    if seller_section:
        seller = extract_party_name_from_section(seller_section)
    fuzzy_buyer = expected_buyer_from_text(compact_text)
    if fuzzy_buyer:
        buyer = fuzzy_buyer
    if not seller and fuzzy_buyer:
        seller = extract_seller_after_expected_buyer(compact_text)
    expected_buyer_match = re.search(r"北京大成(?:[（(]深圳[）)])?律师事务所", buyer or "")
    if expected_buyer_match:
        buyer = expected_buyer_match.group(0).replace("(", "（").replace(")", "）")
    if not buyer:
        m = re.search(r"(?:BuyerName|PurchaserName|Gmfmc|GMFMC|购买方名称|购方名称)[：:\s]+([^\n<]{3,80})", text, re.I)
        if m:
            buyer = cleanup_name(m.group(1))
    if not seller:
        m = re.search(r"(?:SellerName|Xsfmc|XSFMC|销售方名称|销方名称)[：:\s]+([^\n<]{3,80})", text, re.I)
        if m:
            seller = cleanup_name(m.group(1))
    if not seller:
        seller_match = re.search(
            r"(?:销售方信息名称|销售方信息|销售信息名称|销售信息|销售方名称|销售方[:：]?名称[:：]?|销售方)"
            r"[：:]?(.{3,120}?)(?:统一社会信用代码|纳税人识别号|地址电话|地址|电话|开户行|账号|项目名称|货物或应税|$)",
            compact_text,
        )
        if seller_match:
            seller = cleanup_name(seller_match.group(1))
    for line in lines:
        if "购" in line and "名称" in line and re.search(r"销\s*名称[：:]", line):
            left, right = re.split(r"销\s*名称[：:]", line, maxsplit=1)
            buyer = buyer or re.sub(r".*购\s*名称[：:]", "", left).strip()
            seller = right.strip()
            if buyer or seller:
                return cleanup_name(buyer), cleanup_name(seller)
    patterns = [
        (
            r"购买方.*?名\s*称[：:]\s*(北京大成(?:[（(]\s*深圳\s*[）)])?律师事务所)",
            r"销售方.*?名\s*称[：:]\s*(.*?)\s+(?:统一社会信用代码|纳税人识别号|地址|电话)",
        ),
        (
            r"购\s*名称[：:]\s*(.*?)\s+销\s*名称[：:]",
            r"销\s*名称[：:]\s*(.*?)\s+(?:买|售|方|信)\s",
        ),
        (
            r"名\s*称[:：]\s*(.*?)\s+纳税人识别号[:：].*?购",
            r"名\s*称[:：]\s*(.*?)\s+销\s+备",
        ),
    ]
    for buyer_pattern, seller_pattern in patterns:
        if not buyer:
            m = re.search(buyer_pattern, text, re.S)
            if m:
                buyer = cleanup_name(m.group(1))
        if not seller:
            m = re.search(seller_pattern, text, re.S)
            if m:
                seller = cleanup_name(m.group(1))
    return buyer, seller


def source_parse_status(record: Record) -> str:
    populated = [
        record.invoice_number,
        record.invoice_code,
        record.invoice_date,
        record.seller,
        record.buyer,
        record.item_name,
        record.total_amount,
    ]
    if sum(1 for value in populated if value) >= 3:
        return "已读取并用于辅助核对"
    return "源文件保留待人工确认"


def cleanup_name(name: str) -> str:
    name = re.sub(r"\s+", "", name)
    name = re.sub(r"^(?:名称|名 称|信息名称|购买方信息名称|销售方信息名称|购买方名称|销售方名称)[:：]?", "", name)
    name = re.sub(r"^.*?北京大成(?:[（(]深圳[）)])?律师事务所名称[:：]?", "", name)
    name = re.sub(r"(买售方方|购销方方|买方售方|售买方方)$", "", name)
    name = re.sub(r"(统一社会信用代码.*|纳税人识别号.*|电话.*|地址.*|信.*|密.*)$", "", name)
    name = re.sub(r"(买售方方|购销方方|买方售方|售买方方)+$", "", name)
    name = name.strip("：:;；,.，。")
    return name


def extract_item_name(text: str) -> str:
    item_lines = re.findall(r"\*[^*\n]{1,30}\*[^¥￥\n]{1,120}", text)
    if item_lines:
        cleaned = []
        for line in item_lines[:4]:
            line = re.sub(r"\s+", " ", line).strip()
            cleaned.append(line)
        return " | ".join(cleaned)
    m = re.search(r"项目名称.*?\n(.{1,300}?)\n合\s*计", text, re.S)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    m = re.search(r"(?:货物或应税劳务、服务名称|商品服务名称|ItemName|GoodsName|Xmmc|XMMC)[：:\s]+(.{1,120})", text)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def extract_total_amount(text: str, file_name: str) -> str:
    patterns = [
        r"价税合计[^¥￥]{0,40}[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)",
        r"\(小写\)\s*[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)",
        r"（小写）\s*[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)",
        r"合\s*计\s*[¥￥][0-9.]+\s*[¥￥]\s*([0-9]+(?:\.[0-9]{1,2})?)",
        r"(?:价税合计|TotalAmount|Jshj|JSHJ|AmountWithTax)[：:\s¥￥]+([0-9]+(?:\.[0-9]{1,2})?)",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return m.group(1)
    m = re.search(r"([0-9]+(?:\.[0-9]{1,2})?)元", file_name)
    return m.group(1) if m else ""


def extract_invoice_note_text(text: str) -> str:
    compact = re.sub(r"\s+", "", text or "")
    match = re.search(r"备注", compact)
    if not match:
        return ""
    note = compact[match.end():]
    stop_positions = [
        position
        for marker in ["开票人", "校验码", "机器编号", "电子签章", "收款人"]
        if (position := note.find(marker)) >= 0
    ]
    if stop_positions:
        note = note[: min(stop_positions)]
    return note[:1000]


def invoice_note_mentions_person_identity(note: str) -> bool:
    compact = re.sub(r"\s+", "", note or "")
    if not compact:
        return False
    if re.search(r"(?:姓名|乘机人|旅客姓名|乘客姓名)[:：]?[\u4e00-\u9fff]{2,4}", compact):
        return True
    if any(marker in compact for marker in ["乘机", "旅客", "乘客", "身份证", "证件号", "护照"]):
        return True
    return False


def looks_like_formal_invoice(text: str, file_name: str) -> bool:
    content = text + "\n" + file_name
    compact_content = re.sub(r"\s+", "", content)
    has_invoice_title = any(keyword in compact_content for keyword in ["电子发票", "普通发票", "专用发票", "增值税发票"])
    has_invoice_number = "发票号码" in compact_content or re.search(r"发票号.?码", content) or re.search(r"(?<!\d)[0-9]{20}(?!\d)", compact_content)
    has_tax_identity = "统一社会信用代码" in compact_content or "纳税人识别号" in compact_content
    has_party_signal = any(keyword in compact_content for keyword in ["购买方", "购方", "买方"]) and any(
        keyword in compact_content for keyword in ["销售方", "销方", "售方"]
    )
    has_invoice_amount = "价税合计" in compact_content or "税额" in compact_content or "小写" in compact_content
    has_invoice_item = "项目名称" in compact_content or "货物或应税" in compact_content or any(
        keyword in compact_content
        for keyword in [
            "餐饮服务",
            "餐饮费",
            "餐费",
            "维修费",
            "车辆停放服务",
            "客运服务费",
            "旅客运输服务",
            "旅游服务",
            "服务费",
        ]
    )
    structure_score = sum(
        1
        for value in [
            has_invoice_title,
            bool(has_invoice_number),
            has_tax_identity,
            has_party_signal,
            has_invoice_amount,
            has_invoice_item,
            "税务局" in compact_content or "国家税务总局" in compact_content,
        ]
        if value
    )
    if bool(has_invoice_number) and has_tax_identity and has_invoice_item and has_invoice_amount:
        return True
    if has_invoice_title and structure_score >= 4:
        return True
    if bool(has_invoice_number) and structure_score >= 4:
        return True
    if "电子发票" in content or "普通发票" in content or "专用发票" in content:
        if "发票号码" in content or "发票代码" in content:
            return True
    if ("电子发票" in compact_content or "普通发票" in compact_content or "专用发票" in compact_content) and (
        "发票号码" in compact_content or re.search(r"(?<!\d)[0-9]{20}(?!\d)", compact_content)
    ):
        return True
    if re.search(r"发票号码[：: ]+[0-9]{8,}", content):
        return True
    if re.search(r"发票号\s*码\s*[：: ]+\s*([0-9]{8,})", content):
        return True
    if "国家税务总局" in content and "价税合计" in content:
        return True
    if "税务局" in compact_content and "价税合计" in compact_content and re.search(r"(?<!\d)[0-9]{20}(?!\d)", compact_content):
        return True
    if "发票号码" in content and "名称" in content and (
        "统一社会信用代码" in content or "纳税人识别号" in content
    ):
        return True
    if re.search(r"[0-9]{4}年[0-9]{2}月[0-9]{2}日", content) and "名称" in content and "税额" in content:
        return True
    if re.search(r"(?<!\d)[0-9]{20}(?!\d)", content) and "名称" in content and (
        "统一社会信用代码" in content or "纳税人识别号" in content
    ) and ("价税合计" in content or "¥" in content or "￥" in content):
        return True
    if re.search(r"(?<!\d)[0-9]{20}(?!\d)", file_name) and re.search(r"dzfp|elfp|发票|invoice", file_name, re.I):
        return True
    if any(keyword in content for keyword in ["InvoiceNo", "InvoiceNumber", "InvoiceCode", "BuyerName", "SellerName"]):
        return True
    return False


def infer_material_type(
    is_pdf: bool,
    is_formal_invoice: bool,
    text: str,
    file_name: str,
) -> tuple[str, bool]:
    if Path(file_name).suffix.lower() in STRUCTURED_INVOICE_SUFFIXES:
        return "电子发票原始源文件", False
    if not is_pdf and is_formal_invoice:
        if "铁路电子客票" in text or "电子客票" in text:
            return "图片票据/电子客票", False
        return "图片发票", False
    if not is_pdf:
        return "非PDF文件", False
    payment_keywords = [
        "付款凭证",
        "支付凭证",
        "银行回单",
        "回单",
        "酒店预订",
        "预订凭证",
        "水单",
        "行程单",
        "订单",
        "报销单",
        "转账",
        "付款记录",
        "截图",
    ]
    content = text + "\n" + file_name
    if is_formal_invoice:
        return "正式发票", False
    if any(keyword in content for keyword in payment_keywords):
        return "付款凭证/流水材料", True
    if Path(file_name).suffix.lower() == ".pdf":
        return "PDF文件（未识别为正式发票）", False
    return "其他", False


def extract_invoice_type(text: str, is_formal_invoice: bool) -> str:
    if not is_formal_invoice:
        return ""
    if "专用发票" in text or "增值税专用发票" in text:
        return "专票"
    if "普通发票" in text or "电子发票" in text:
        return "普票"
    return "普票"


def decimal_value(amount: str) -> Decimal | None:
    if not amount:
        return None
    try:
        return Decimal(amount)
    except InvalidOperation:
        return None


def location_tag(*parts: str) -> str:
    content = "".join(parts)
    if "深圳" in content:
        return "深圳"
    for keyword in OTHER_LOCATION_KEYWORDS:
        if keyword in content:
            return "外地"
    return "未知"


def strip_buyer_mentions(text: str, buyer: str) -> str:
    cleaned = text
    if buyer:
        cleaned = cleaned.replace(buyer, "")
        cleaned = cleaned.replace(buyer.replace("（", "(").replace("）", ")"), "")
        cleaned = cleaned.replace(buyer.replace("(", "（").replace(")", "）"), "")
    for name in SHENZHEN_RELATED_BUYERS:
        cleaned = cleaned.replace(name, "")
        cleaned = cleaned.replace(name.replace("（", "(").replace("）", ")"), "")
        cleaned = cleaned.replace(name.replace("(", "（").replace(")", "）"), "")
    return cleaned


def normalize_party_name(value: str) -> str:
    return normalize_ocr_party_text(value or "").replace("（", "(").replace("）", ")")


def is_expected_buyer(buyer: str) -> bool:
    normalized_buyer = normalize_party_name(buyer)
    if not normalized_buyer:
        return False
    return any(normalize_party_name(name) in normalized_buyer for name in SHENZHEN_RELATED_BUYERS)


def infer_meal_location(record: Record) -> str:
    seller_name = record.seller or ""
    file_name = strip_buyer_mentions(record.file_name or "", record.buyer or "")
    text_wo_buyer = strip_buyer_mentions(record.extracted_text or "", record.buyer or "")
    if seller_name:
        if "深圳" in seller_name:
            return "深圳"
        return "外地"
    if "深圳" in file_name:
        return "深圳"
    for keyword in OTHER_LOCATION_KEYWORDS:
        if keyword in file_name:
            return "外地"
    if "深圳" in text_wo_buyer:
        return "深圳"
    for keyword in OTHER_LOCATION_KEYWORDS:
        if keyword in text_wo_buyer:
            return "外地"
    return "未知"


def extract_route(text: str) -> tuple[str, str]:
    m = re.search(
        r"出发地\s*到达地.*?\n.*?([^\s]+)\s+([^\s]+)\s+(?:专车|快车|出租车|代驾|网约车|普通车|经济型)",
        text,
        re.S,
    )
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", ""


def extract_tax_authority_city(text: str) -> str:
    compact = re.sub(r"\s+", "", text or "")
    city_match = re.search(
        r"(?:国家税务总局)?([\u4e00-\u9fff]{2,6}市)(?:[\u4e00-\u9fff]{1,12}(?:区|县|新区|自治州))?税务局",
        compact,
    )
    if city_match:
        return city_match.group(1)
    province_match = re.search(r"(?:国家税务总局)?([\u4e00-\u9fff]{2,6}省)税务局", compact)
    if province_match:
        return province_match.group(1)
    return ""


def classify_record(record: Record) -> None:
    if record.is_pdf == "否" and record.is_formal_invoice == "否":
        record.category = "非PDF文件_未分类"
        record.suggested_category = ""
        record.basis = f"文件扩展名为 {Path(record.file_name).suffix.lower()}"
        if Path(record.file_name).suffix.lower() in {".ofd", ".xml", ".csv"}:
            record.notes = add_note(record.notes, "可能与电子发票源文件有关，本次未作为 PDF 正式发票处理")
        return

    content = " ".join(
        [
            record.file_name,
            record.seller,
            record.buyer,
            record.item_name,
            record.extracted_text[:2500],
        ]
    )
    content_no_space = re.sub(r"\s+", "", content).casefold()
    location = location_tag(record.seller, record.item_name, strip_buyer_mentions(record.extracted_text, record.buyer))
    meal_location = infer_meal_location(record)
    amount = decimal_value(record.total_amount)
    start, end = extract_route(record.extracted_text)
    tax_authority_city = extract_tax_authority_city(record.extracted_text)
    rail_keywords = ["铁路电子客票", "铁路", "火车票", "高铁票", "动车票", "火车", "高铁", "动车", "车次"]

    if record.is_formal_invoice == "否":
        if record.material_type == "付款凭证/流水材料":
            record.category = "非发票类付款凭证_流水材料"
            record.is_non_invoice_payment = "是"
            if "酒店" in content_no_space or "住宿" in content_no_space or "客房" in content_no_space:
                record.suggested_category = "招待费" if location == "深圳" else "差旅费"
            elif any(k in content_no_space for k in ["滴滴", "高德", "出行", "行程单", "网约车"]):
                record.suggested_category = "交通费" if location == "深圳" else "差旅费"
            record.need_review = "是"
            record.basis = "识别到付款凭证/流水材料关键词，按非正式发票材料单列"
            if not record.suggested_category:
                record.suggested_category = "待结合业务场景确认"
            return
        record.category = "无法判断_待人工确认"
        record.need_review = "是"
        record.basis = "PDF 可读取信息不足，未能确认是否为正式发票或具体费用类型"
        return

    item_no_space = re.sub(r"\s+", "", record.item_name or "").casefold()
    finance_disallowed_item_keywords = ["拍立得", "instax", "mini相纸", "数码产品及配件", "鲜花", "花束", "花卉", "夜灯"]
    matched_disallowed_keywords = [
        keyword for keyword in finance_disallowed_item_keywords if keyword in item_no_space
    ]
    mouse_is_specific_office_item = "鼠标" in item_no_space and set(matched_disallowed_keywords) <= {"数码产品及配件"}
    if matched_disallowed_keywords and not mouse_is_specific_office_item:
        record.category = "不能提交的票"
        record.basis = "票面商品属于财务反馈确认的不能提交类别"
        record.notes = add_note(record.notes, "依据财务反馈，拍立得/相纸、数码产品配件、鲜花花束或夜灯归为不能提交")
        return

    if not is_expected_buyer(record.buyer):
        record.category = "购买方异常_待人工确认"
        record.need_review = "是"
        record.basis = "购买方不是北京大成（深圳）律师事务所，或购买方为空/无法识别，按购买方异常单独归档"
        record.notes = add_note(record.notes, f"购买方需复核：{record.buyer or '未识别'}")
        return

    flight_keywords = ["机票款", "机票", "航空客票", "航空运输", "飞机票"]
    note_text = extract_invoice_note_text(record.extracted_text)
    if any(keyword in content_no_space for keyword in flight_keywords) and invoice_note_mentions_person_identity(note_text):
        record.category = "待扔审核"
        record.need_review = "是"
        record.basis = "机票/航空票备注含乘机人姓名或身份信息，需律师确认是否为本所人员及报销资格"
        record.notes = add_note(record.notes, "待经办律师确认乘机人身份后再决定报销归类")
        return

    if any(k in content_no_space for k in rail_keywords) or ("电子客票" in content_no_space and any(k in content_no_space for k in ["铁路", "车次", "火车", "高铁", "动车", "站"])):
        record.category = "差旅费"
        record.basis = "票面含铁路/火车/高铁/动车出行信息，按差旅费归档，不按市内交通费处理"
        return

    office_keywords = ["办公", "耗材", "清洁", "饮用水", "绿化", "快递", "邮费", "收派服务", "配送服务", "百度网盘", "投标", "电子交易", "鼠标"]
    comm_keywords = ["通信服务", "手机话费", "话费", "电信", "移动", "联通", "电话费"]
    vehicle_keywords = ["汽油", "柴油", "成品油", "充电", "电费", "停车", "停放", "车辆停放服务", "通行费", "过路费", "过桥费", "维修"]
    passenger_transport_keywords = ["旅客运输服务", "客运服务费", "客运服务"]
    travel_keywords = ["运输服务", "客运服务费", "旅客运输服务", "机票款", "机票", "航空", "航空客票", "航空运输", "飞机票", "船票", "滴滴", "高德", "代驾", "约车", "出行", "租赁服务"]
    meal_service_keywords = ["餐饮服务", "餐饮费", "餐费", "餐饮", "饮食服务", "餐饮消费"]
    meal_keywords = ["餐饮", "餐费", "餐饮费", "饮食", "火锅", "云饺", "汉堡王", "猪肚鸡", "土菜馆", "粥城"]
    hospitality_keywords = ["香烟", "卷烟", "烟草", "酒类", "白酒", "啤酒", "红酒", "葡萄酒", "洋酒", "黄酒", "米酒", "酒水"]
    meeting_keywords = ["会议服务", "会展服务", "会务服务", "会议场地"]
    training_keywords = ["培训费", "课程费", "讲座费", "业务培训", "继续教育"]
    welfare_keywords = ["体检", "西装", "衬衫", "工作服", "水果", "食品", "旅游服务费", "旅游服务", "体育用品"]
    disallowed_keywords = ["医药健康品", "保健休闲用品", "保健品", "药品", "药店", "医药", "蔬菜"]
    disallowed_book_keywords = ["*印刷品*书籍", "*印刷品*去做自己的山", "非法律书籍", "与法律无关的书籍"]
    payroll_keywords = ["欠票额度", "薪酬抵扣", "薪酬安排", "直接抵扣欠票"]
    other_keywords = ["咨询服务", "翻译服务", "法律检索", "数据服务"]
    hotel_keywords = ["酒店", "宾馆", "住宿", "客房", "民宿", "旅店", "代订房费", "订房费"]
    fixed_asset_keywords = ["手机", "电脑", "笔记本", "台式机", "汽车"]
    item_no_space = re.sub(r"\s+", "", record.item_name or "").casefold()
    passenger_item = any(keyword in content_no_space for keyword in passenger_transport_keywords)

    if passenger_item and tax_authority_city and tax_authority_city != "深圳市":
        record.category = "差旅费"
        record.basis = f"票面税务机关章面显示{tax_authority_city}，客运服务费按差旅费归档"
        return

    def contains_any(keywords: Iterable[str]) -> bool:
        return any(keyword in content_no_space for keyword in keywords)

    def has_hospitality_signal() -> bool:
        # 只按票面商品/服务项目识别烟酒；销售方名称中的“酒楼”等不构成烟酒项目。
        return any(keyword in item_no_space for keyword in hospitality_keywords)

    def apply_meal_rule(reason: str) -> None:
        if has_hospitality_signal():
            record.category = "招待费"
            record.basis = f"{reason}，票面项目为烟酒，归入招待费"
        elif meal_location == "深圳":
            record.category = "职工福利费"
            record.basis = f"{reason}，且识别为深圳本地普通餐饮，按系统费用类型“职工福利费”归档"
        elif meal_location == "外地":
            record.category = "差旅费"
            record.basis = f"{reason}，且未能明确证明为深圳本地餐饮，按深圳市外餐饮归入差旅费"
        else:
            record.category = "差旅费"
            record.basis = f"{reason}，餐饮/餐费按排除法处理：不能明确证明为深圳本地的，一律按深圳市外餐饮归入差旅费"

    if contains_any(vehicle_keywords):
        record.category = "车辆使用费用"
        record.basis = "票面含汽油/充电/停车等车辆相关关键词，按系统费用类型“车辆使用费用”归档"
        if "维修" in content_no_space:
            record.notes = add_note(record.notes, "车辆维修费通常需要提供付款记录或维修清单")
            record.need_review = "是"
        return

    if contains_any(comm_keywords):
        record.category = "通讯费"
        record.basis = "票面含通信服务/话费/运营商关键词，按通讯费归档"
        return

    if contains_any(meeting_keywords):
        record.category = "会务费"
        record.basis = "票面含会议服务/会展服务关键词，按会务费归档"
        record.notes = add_note(record.notes, "会务费通常需要附合同、会议通知、会议纪要、费用结算单等")
        record.need_review = "是"
        return

    if contains_any(training_keywords):
        record.category = "培训费"
        record.basis = "票面含培训/课程/讲座关键词，按培训费归档"
        record.notes = add_note(record.notes, "培训费通常需要附合同或培训通知等材料")
        record.need_review = "是"
        return

    if contains_any(payroll_keywords):
        record.category = "人品薪酬"
        record.basis = "票面含欠票额度/薪酬抵扣等关键词，按人品薪酬归档"
        record.need_review = "是"
        return

    if contains_any(travel_keywords) and (contains_any(passenger_transport_keywords) or "出租汽车" in content_no_space):
        if passenger_item and not tax_authority_city:
            record.need_review = "是"
            record.notes = add_note(record.notes, "未识别到税务机关章面城市，按行程/销售方口径暂分并需人工复核")
        if start and end:
            if "深圳" in start and "深圳" in end:
                record.category = "交通费"
                record.basis = f"旅客运输/客运服务发票识别到行程起止地为 {start} - {end}，均在深圳市内，按交通费归档"
            else:
                record.category = "差旅费"
                record.basis = f"旅客运输/客运服务发票识别到行程起止地为 {start} - {end}，存在深圳市外要素，按差旅费归档"
            return
        if "深圳" in record.seller:
            record.category = "交通费"
            record.basis = "旅客运输/客运服务发票未识别到起止地，且销售方名称含“深圳”，才按深圳市内交通费归档"
        else:
            record.category = "差旅费"
            record.basis = "旅客运输/客运服务发票未识别到起止地，销售方名称不含“深圳”，不能按交通费处理，统一按深圳市外归入差旅费"
        return

    if contains_any(fixed_asset_keywords):
        if "汽车" in content_no_space:
            record.category = "固定资产"
            record.basis = "票面涉及汽车，按固定资产归档"
            return
        if amount is not None and amount >= Decimal("5000"):
            record.category = "固定资产"
            record.basis = "手机/电脑相关发票且金额达到 5000 元及以上，按固定资产归档"
            return
        record.category = "办公费"
        record.basis = "手机/电脑相关发票但金额未达到固定资产阈值，按办公费归档"
        record.notes = add_note(record.notes, f"金额 {record.total_amount or '未识别'} 元；如无具体明细，可能需要另附销售清单或购买明细")
        record.need_review = "是"
        return

    if "北京度友科技有限公司" in content_no_space or "百度网盘" in content_no_space:
        record.category = "办公费"
        record.basis = "根据人工指定口径，北京度友科技有限公司（百度网盘）费用归入办公费"
        return

    if "深圳交易集团有限公司" in content_no_space or "电子交易" in content_no_space or "投标文件" in content_no_space:
        record.category = "办公费"
        record.basis = "根据人工指定口径，投标文件/电子交易服务费归入办公费"
        return

    if contains_any(flight_keywords):
        record.category = "差旅费"
        record.basis = "票面含机票款/航空客票等关键词，按差旅费归档"
        return

    if "旅游服务费" in content_no_space or "旅游服务" in content_no_space:
        record.category = "职工福利费"
        record.basis = "根据人工指定口径，旅游服务费归入职工福利费"
        return

    if has_hospitality_signal():
        record.category = "招待费"
        record.basis = "票面商品/服务项目为烟酒，按当前指定口径归入招待费"
        return

    if "咖啡" in item_no_space and not any(keyword in item_no_space for keyword in ["咖啡机", "咖啡设备"]):
        record.category = "职工福利费"
        record.basis = "票面项目为咖啡类饮品/食品，按当前指定口径归入职工福利费"
        return

    beverage_item_keywords = ["饮料", "软饮料", "饮用水", "矿泉水", "纯净水", "汽水", "茶饮", "乳饮料"]
    if any(keyword in item_no_space for keyword in beverage_item_keywords):
        record.category = "办公费"
        record.basis = "票面商品项目为普通饮料/饮用水，按当前指定口径归入办公费；咖啡类仍归职工福利费"
        return

    if any(keyword in item_no_space for keyword in meal_service_keywords) or (contains_any(meal_service_keywords) and not any(keyword in item_no_space for keyword in hotel_keywords)):
        apply_meal_rule("票面商品服务名称含餐饮服务/餐饮费/餐费")
        return

    if contains_any(office_keywords):
        record.category = "办公费"
        record.basis = "票面含快递/配送/办公相关关键词，按办公费归档"
        if "配送服务" in content_no_space and "餐饮" not in content_no_space:
            record.notes = add_note(record.notes, "按配送/快递服务归入办公费；如实际为餐食配送，需人工复核")
            record.need_review = "是"
        return

    if contains_any(hotel_keywords):
        hotel_location = infer_meal_location(record)
        record.category = "招待费" if hotel_location == "深圳" else "差旅费"
        record.basis = "住宿/酒店类发票按深圳本地住宿优先招待费、深圳市外住宿归差旅费规则处理"
        if hotel_location == "未知":
            record.need_review = "是"
            record.notes = add_note(record.notes, "住宿发生地未能完全确认，按非深圳处理并建议复核")
        return

    if contains_any(travel_keywords):
        if start and end:
            if "深圳" in start and "深圳" in end:
                record.category = "交通费"
                record.basis = f"行程起止地为 {start} - {end}，均在深圳市内，按交通费归档"
            else:
                record.category = "差旅费"
                record.basis = f"行程起止地为 {start} - {end}，存在深圳市外要素，按差旅费归档"
            return
        if "深圳" in record.seller:
            record.category = "交通费"
            record.basis = "网约车/客运发票未识别到起止地，销售方名称含“深圳”，按交通费归档"
        else:
            record.category = "差旅费"
            record.basis = "网约车/客运发票未识别到起止地，销售方名称不含“深圳”，按深圳市外处理归入差旅费"
        return

    if contains_any(meal_keywords):
        apply_meal_rule("票面/销售方名称含餐饮相关关键词")
        return

    if contains_any(disallowed_keywords):
        record.category = "不能提交的票"
        if "蔬菜" in content_no_space:
            record.basis = "商超明细含蔬菜，按不能提交的票单独归档"
        else:
            record.basis = "票面含医药/保健类关键词，按不能提交的票单独归档"
            record.notes = add_note(record.notes, "医药保健类票据按当前人工/财务口径视为不能提交的票")
        return

    if contains_any(disallowed_book_keywords):
        record.category = "不能提交的票"
        record.basis = "票面为与法律业务无关的书籍，按不能提交的票归档"
        return

    if contains_any(welfare_keywords):
        record.category = "职工福利费"
        record.basis = "票面含水果/食品/体检/工作服等福利相关关键词，按系统费用类型“职工福利费”归档"
        return

    # 一般“服务费”须在住宿、交通、餐饮等具体项目之后判断，避免抢先归入业务咨询费。
    if "服务费" in content_no_space:
        record.category = "业务咨询费"
        record.basis = "票面仅显示一般服务费，按系统费用类型“业务咨询费”暂归档并建议结合业务背景复核"
        record.notes = add_note(record.notes, "服务内容较泛，建议结合业务场景复核")
        record.need_review = "是"
        return

    if contains_any(other_keywords):
        record.category = "业务咨询费"
        record.basis = "票面内容为咨询/翻译/数据等业务相关服务，按系统费用类型“业务咨询费”归档"
        return

    record.category = "无法判断_待人工确认"
    record.need_review = "是"
    record.basis = "未命中明确分类规则，放入待人工确认"


def enforce_category_policy(record: Record) -> None:
    if record.category in FORBIDDEN_BROAD_CATEGORIES or record.category.endswith("类"):
        original = record.category
        record.category = "无法判断_待人工确认"
        record.need_review = "是"
        record.basis = f"禁止输出“{original}”等泛分类，必须改用系统费用类型或待人工确认"
        record.notes = add_note(record.notes, "分类结果出现泛分类，已拦截并转入人工确认")
        return
    if record.category not in CATEGORIES and record.category not in SPECIAL_FOLDERS:
        original = record.category or "空"
        record.category = "无法判断_待人工确认"
        record.need_review = "是"
        record.basis = f"分类“{original}”不在允许的费用类型/管理文件夹白名单内，转入人工确认"
        record.notes = add_note(record.notes, "分类名称不在白名单内，需人工确认")


def add_note(existing: str, note: str) -> str:
    if not existing:
        return note
    if note in existing:
        return existing
    return f"{existing}；{note}"


def detect_duplicates(records: list[Record]) -> None:
    exact_groups: defaultdict[str, list[Record]] = defaultdict(list)
    similar_groups: defaultdict[str, list[Record]] = defaultdict(list)

    for record in records:
        if record.is_pdf != "是" or record.is_formal_invoice != "是":
            continue
        if record.invoice_number:
            exact_groups[record.invoice_number].append(record)
        key_parts = [
            record.seller,
            record.buyer,
            record.total_amount,
            record.invoice_date,
            re.sub(r"\s+", "", record.item_name)[:80],
        ]
        populated = [part for part in key_parts if part]
        similar_key = "|".join(key_parts)
        if len(populated) >= 4 and (record.seller or record.item_name):
            similar_groups[similar_key].append(record)

    group_counter = 1
    seen_ids: set[int] = set()
    for invoice_number, group in exact_groups.items():
        if len(group) < 2:
            continue
        group_id = f"R{group_counter:03d}"
        group_counter += 1
        for record in group:
            record.is_duplicate = "是"
            record.duplicate_group = group_id
            record.duplicate_note = f"发票号码相同：{invoice_number}"
            record.notes = add_note(record.notes, "识别为重复票")
            record.need_review = "是"
            seen_ids.add(id(record))

    for key, group in similar_groups.items():
        if len(group) < 2:
            continue
        unresolved = [record for record in group if id(record) not in seen_ids]
        if len(unresolved) < 2:
            continue
        group_id = f"R{group_counter:03d}"
        group_counter += 1
        for record in unresolved:
            record.is_duplicate = "疑似"
            record.duplicate_group = group_id
            record.duplicate_note = "销售方、购买方、金额、日期、商品服务名称高度一致"
            record.notes = add_note(record.notes, "疑似重复票，建议人工复核")
            record.need_review = "是"


def safe_copy(src: Path, dest_dir: Path, used_names: Counter[str], output_name: str | None = None) -> str:
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = safe_file_name(output_name or src.name)
    candidate = dest_dir / name
    if candidate.exists():
        used_names[name] += 1
        candidate_path = Path(name)
        stem = candidate_path.stem
        suffix = candidate_path.suffix or src.suffix
        candidate = dest_dir / f"{stem}__{used_names[name]}{suffix}"
    else:
        used_names[name] = max(used_names[name], 1)
    shutil.copy2(src, candidate)
    return candidate.name


def buyer_prefixed_name(record: Record, original_name: str) -> str:
    buyer_name = record.buyer or "购买方未识别"
    return safe_file_name(f"{buyer_name}__{original_name}")


def summarize_nonpdf(files: list[dict[str, str]]) -> list[dict[str, str]]:
    for item in files:
        suffix = Path(item["文件名"]).suffix.lower()
        related = suffix in {".ofd", ".xml", ".csv"} or "发票" in item["文件名"]
        item["是否可能与发票有关"] = "是" if related else "否"
        if related and not item["备注"]:
            item["备注"] = "可能是电子发票源文件或相关附件"
    return files


def needs_image_scan_bucket(record: Record) -> bool:
    text = " ".join(
        [
            record.file_name,
            record.material_type,
            record.item_name,
            record.basis,
            record.notes,
            record.extracted_text[:1000],
        ]
    )
    scan_keywords = [
        "扫码下载发票",
        "扫码领取发票",
        "扫码开票",
        "扫描二维码开票",
        "申请开具发票",
        "申请开票",
        "需扫码下载",
        "需要扫码下载",
        "二维码下载发票",
    ]
    return any(keyword in text for keyword in scan_keywords)


def make_output_structure(base: Path) -> dict[str, Path]:
    paths = {}
    for category in CATEGORIES + SPECIAL_FOLDERS:
        paths[category] = base / output_folder_name(category)
    return paths


def output_folder_name(category: str) -> str:
    return FOLDER_NAME_MAP.get(category, category)


def output_relpath(category: str, file_name: str) -> str:
    return f"{output_folder_name(category)}/{file_name}"


def write_csv(path: Path, rows: list[dict[str, str]], headers: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def zip_dir(src_dir: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in sorted(src_dir.rglob("*")):
            zf.write(file, file.relative_to(src_dir))


def unique_result_path(result_root: Path) -> Path:
    if not result_root.exists():
        return result_root
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = result_root.with_name(f"{result_root.name}_{stamp}")
    index = 2
    while candidate.exists():
        candidate = result_root.with_name(f"{result_root.name}_{stamp}_{index}")
        index += 1
    print(f"目标结果目录已存在，本次改为输出到：{candidate}")
    return candidate


def main() -> None:
    root = Path("/Users/yourname/Documents/Codex/2026-06-23/pdf-pdf-pdf-zip-csv-txt")
    extracted = Path(os.environ.get("CLASSIFY_SOURCE_DIR", str(root / "work/xuchan_run/extracted")))
    result_root = Path(os.environ.get("CLASSIFY_RESULT_DIR", str(root / "outputs/20260623徐婵发票分类结果")))
    result_root = unique_result_path(result_root)
    result_root.mkdir(parents=True, exist_ok=True)
    category_dirs = make_output_structure(result_root)

    records: list[Record] = []
    nonpdf_rows: list[dict[str, str]] = []
    source_file_rows: list[dict[str, str]] = []
    used_names: dict[str, Counter[str]] = {category: Counter() for category in CATEGORIES + SPECIAL_FOLDERS}

    for path in sorted(extracted.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(extracted).as_posix()
        suffix = path.suffix.lower()
        is_pdf = suffix == ".pdf"
        is_image = suffix in IMAGE_SUFFIXES
        is_structured_source = suffix in STRUCTURED_INVOICE_SUFFIXES
        if is_pdf or is_image:
            text = read_pdf_text(path) if is_pdf else read_image_text(path)
            compact_text = re.sub(r"\s+", "", text)
            if is_pdf and any(keyword in compact_text for keyword in ["旅客运输服务", "客运服务费", "客运服务"]):
                stamp_text = read_pdf_tax_stamp_text(path)
                if stamp_text:
                    text = normalize_text(f"{text}\n{stamp_text}")
            content_for_fields = normalize_text(f"{text}\n{path.name}")
            buyer, seller = extract_buyer_seller(content_for_fields)
            formal = looks_like_formal_invoice(content_for_fields, path.name)
            if not formal and ("铁路电子客票" in content_for_fields or "电子客票" in content_for_fields):
                formal = True
            record = Record(
                file_name=path.name,
                original_path=rel,
                is_pdf="是" if is_pdf else "否",
                is_formal_invoice="是" if formal else "否",
                material_type="",
                invoice_type=extract_invoice_type(content_for_fields, formal),
                invoice_number=extract_invoice_number(content_for_fields, path.name),
                invoice_code=extract_invoice_code(content_for_fields, path.name),
                invoice_date=extract_invoice_date(content_for_fields),
                seller=seller,
                buyer=buyer,
                item_name=extract_item_name(content_for_fields),
                total_amount=extract_total_amount(content_for_fields, path.name),
                extracted_text=content_for_fields,
                file_hash=sha1_file(path),
            )
            record.material_type, is_payment = infer_material_type(is_pdf, record.is_formal_invoice == "是", content_for_fields, path.name)
            if is_payment:
                record.is_non_invoice_payment = "是"
            classify_record(record)
            enforce_category_policy(record)
            output_name = buyer_prefixed_name(record, path.name) if record.category == "购买方异常_待人工确认" else None
            copied_name = safe_copy(path, category_dirs[record.category], used_names[record.category], output_name)
            record.dest_relpath = output_relpath(record.category, copied_name)
            if record.is_formal_invoice == "是" and record.invoice_type == "专票":
                special_name = safe_copy(path, category_dirs["专票_待单独处理"], used_names["专票_待单独处理"])
                record.special_relpath = output_relpath("专票_待单独处理", special_name)
            if needs_image_scan_bucket(record):
                image_name = safe_copy(path, category_dirs["图片_二维码_需扫码"], used_names["图片_二维码_需扫码"])
                record.image_scan_relpath = output_relpath("图片_二维码_需扫码", image_name)
            records.append(record)
        elif is_structured_source:
            text = read_structured_invoice_text(path)
            content_for_fields = normalize_text(f"{text}\n{path.name}")
            formal = looks_like_formal_invoice(content_for_fields, path.name)
            buyer, seller = extract_buyer_seller(content_for_fields)
            record = Record(
                file_name=path.name,
                original_path=rel,
                is_pdf="否",
                is_formal_invoice="是" if formal else "否",
                material_type="电子发票原始源文件",
                invoice_type=extract_invoice_type(content_for_fields, formal),
                invoice_number=extract_invoice_number(content_for_fields, path.name),
                invoice_code=extract_invoice_code(content_for_fields, path.name),
                invoice_date=extract_invoice_date(content_for_fields),
                seller=seller,
                buyer=buyer,
                item_name=extract_item_name(content_for_fields),
                total_amount=extract_total_amount(content_for_fields, path.name),
                category="电子发票原始源文件_待清理",
                need_review="是",
                basis="OFD/XML 作为电子发票原始源文件登记，不作为最终报销分类材料长期保留",
                notes="默认列入可清理候选；如无对应 PDF/图片，删除前需人工确认",
                extracted_text=content_for_fields,
                file_hash=sha1_file(path),
            )
            parse_status = source_parse_status(record)
            if parse_status == "已读取并用于辅助核对":
                record.notes = add_note(record.notes, "已解析出部分发票字段")
            else:
                record.notes = add_note(record.notes, "未能稳定解析出足够字段")
            copied_name = safe_copy(path, category_dirs[record.category], used_names[record.category])
            record.dest_relpath = output_relpath(record.category, copied_name)
            records.append(record)
            source_file_rows.append(
                {
                    "文件名": path.name,
                    "原始路径": rel,
                    "文件类型": suffix.lstrip("."),
                    "是否解析出发票字段": "是" if parse_status == "已读取并用于辅助核对" else "否",
                    "解析状态": parse_status,
                    "发票号码": record.invoice_number,
                    "发票代码": record.invoice_code,
                    "开票日期": record.invoice_date,
                    "销售方/收款方": record.seller,
                    "购买方": record.buyer,
                    "商品服务名称/主要内容": record.item_name,
                    "金额/价税合计": record.total_amount,
                    "归档路径": record.dest_relpath,
                    "清理建议": "可清理候选；确认 PDF/图片分类结果无误后再删除",
                    "备注": record.notes,
                }
            )
            nonpdf_rows.append(
                {
                    "文件名": path.name,
                    "原始路径": rel,
                    "文件类型": suffix.lstrip("."),
                    "是否可能与发票有关": "是",
                    "备注": "已作为电子发票原始源文件登记，详见《原始源文件清单.csv》；确认无误后可按清理清单处理",
                }
            )
        else:
            record = Record(
                file_name=path.name,
                original_path=rel,
                is_pdf="否",
                is_formal_invoice="否",
                material_type="非PDF文件",
                file_hash=sha1_file(path),
            )
            classify_record(record)
            enforce_category_policy(record)
            copied_name = safe_copy(path, category_dirs[record.category], used_names[record.category])
            record.dest_relpath = output_relpath(record.category, copied_name)
            if needs_image_scan_bucket(record):
                image_name = safe_copy(path, category_dirs["图片_二维码_需扫码"], used_names["图片_二维码_需扫码"])
                record.image_scan_relpath = output_relpath("图片_二维码_需扫码", image_name)
            records.append(record)
            nonpdf_rows.append(
                {
                    "文件名": path.name,
                    "原始路径": rel,
                    "文件类型": suffix.lstrip(".") or "无扩展名",
                    "是否可能与发票有关": "",
                    "备注": "图片/附件保留，未作为本次 PDF 正式发票分类对象",
                }
            )

    detect_duplicates(records)
    nonpdf_rows = summarize_nonpdf(nonpdf_rows)

    classification_rows = []
    for record in records:
        classification_rows.append(
            {
                "文件名": record.file_name,
                "原始路径": record.original_path,
                "是否PDF": record.is_pdf,
                "是否正式发票": record.is_formal_invoice,
                "发票类型": record.invoice_type,
                "材料类型": record.material_type,
                "发票号码": record.invoice_number,
                "发票代码": record.invoice_code,
                "开票日期": record.invoice_date,
                "销售方/收款方": record.seller,
                "购买方": record.buyer,
                "商品服务名称/主要内容": record.item_name,
                "金额/价税合计": record.total_amount,
                "判断出的报销分类": record.category,
                "是否重复票": record.is_duplicate,
                "重复组编号": record.duplicate_group,
                "重复/疑似重复说明": record.duplicate_note,
                "是否非发票类付款凭证": record.is_non_invoice_payment,
                "建议对应报销分类": record.suggested_category,
                "是否需要人工复核": record.need_review,
                "分类依据": record.basis,
                "备注": record.notes,
            }
        )

    classification_headers = [
        "文件名",
        "原始路径",
        "是否PDF",
        "是否正式发票",
        "发票类型",
        "材料类型",
        "发票号码",
        "发票代码",
        "开票日期",
        "销售方/收款方",
        "购买方",
        "商品服务名称/主要内容",
        "金额/价税合计",
        "判断出的报销分类",
        "是否重复票",
        "重复组编号",
        "重复/疑似重复说明",
        "是否非发票类付款凭证",
        "建议对应报销分类",
        "是否需要人工复核",
        "分类依据",
        "备注",
    ]
    write_csv(result_root / "分类清单.csv", classification_rows, classification_headers)

    nonpdf_headers = ["文件名", "原始路径", "文件类型", "是否可能与发票有关", "备注"]
    write_csv(result_root / "非PDF文件清单.csv", nonpdf_rows, nonpdf_headers)

    source_file_headers = [
        "文件名",
        "原始路径",
        "文件类型",
        "是否解析出发票字段",
        "解析状态",
        "发票号码",
        "发票代码",
        "开票日期",
        "销售方/收款方",
        "购买方",
        "商品服务名称/主要内容",
        "金额/价税合计",
        "归档路径",
        "清理建议",
        "备注",
    ]
    write_csv(result_root / "原始源文件清单.csv", source_file_rows, source_file_headers)

    duplicate_records = [r for r in records if r.is_duplicate in {"是", "疑似"}]
    duplicate_lines = []
    if duplicate_records:
        for r in duplicate_records:
            duplicate_lines.append(
                f"{r.duplicate_group}\t{r.is_duplicate}\t{r.file_name}\t发票号码:{r.invoice_number or '未识别'}\t金额:{r.total_amount or '未识别'}\t说明:{r.duplicate_note}"
            )
    else:
        duplicate_lines.append("未识别到重复发票")
    (result_root / "重复票清单.txt").write_text("\n".join(duplicate_lines), encoding="utf-8")

    non_invoice_records = [r for r in records if r.category == "非发票类付款凭证_流水材料"]
    if non_invoice_records:
        lines = []
        for r in non_invoice_records:
            lines.append(
                f"{r.file_name}\t{r.material_type}\t建议分类:{r.suggested_category or '待确认'}\t备注:{r.notes or '无'}"
            )
        text = "\n".join(lines)
    else:
        text = "无"
    (result_root / "非发票类付款凭证清单.txt").write_text(text, encoding="utf-8")

    counts = Counter(r.category for r in records)
    special_counts = {
        "专票_待单独处理": sum(1 for r in records if r.special_relpath),
        "图片_二维码_需扫码": sum(1 for r in records if r.image_scan_relpath),
    }
    summary_lines = [
        "本次处理说明",
        f"总文件数：{len(records)}",
        f"PDF 文件数：{sum(1 for r in records if r.is_pdf == '是')}",
        f"正式发票总数：{sum(1 for r in records if r.is_formal_invoice == '是')}",
        f"专票数：{sum(1 for r in records if r.invoice_type == '专票')}",
        f"普票数：{sum(1 for r in records if r.invoice_type == '普票')}",
        f"非 PDF 文件数：{sum(1 for r in records if r.is_pdf == '否')}",
        f"OFD/XML 原始源文件数：{len(source_file_rows)}",
        f"重复/疑似重复票数：{len(duplicate_records)}",
        "",
        "分类口径摘要：",
        "0. 先区分发票类型；识别为专票的文件会额外复制到“专票_待单独处理”文件夹，便于单独复核。",
        "0.1 仅“扫码下载发票”“扫码领取发票”“申请开票/申请开具发票”等需后续扫码取得正式发票的材料，会额外复制到“图片_二维码_需扫码”文件夹；普通图片发票不会仅因是图片而进入该文件夹。",
        "0.2 OFD/XML 作为电子发票原始源文件登记到“电子发票原始源文件_待清理”，并写入《原始源文件清单.csv》；它们不作为最终报销分类材料长期保留，确认 PDF/图片分类结果无误后可按清理清单处理。",
        "1. 输出分类必须使用系统费用类型名称：办公费、招待费、通讯费、交通费、差旅费、车辆使用费用、会务费、培训费、职工福利费、业务咨询费；不得输出“办公类”“餐饮类”“交通类”“住宿类”“商品类”“差旅类”等泛分类。",
        "2. 铁路电子客票、火车票、高铁票、动车票统一归入差旅费，不按交通费处理。",
        "2.1 机票、航空客票备注出现乘机人姓名或身份/证件信息时，放入待扔审核并由经办律师确认身份及报销资格；确认前不直接归入差旅费或不能提交的票。",
        "3. 只有票面项目为烟酒或深圳本地住宿归入招待费；咖啡类归入职工福利费；普通餐饮在深圳本地归职工福利费，外地归差旅费。销售方名称中的酒楼/茶餐厅和接待字样不触发招待费。",
        "4. 酒店、住宿、客房、民宿、代订房费按住宿规则判断：深圳本地住宿优先归入招待费，深圳市外住宿归入差旅费。",
        "5. 客运服务费/旅客运输服务先读税务机关章面城市：非深圳市归差旅费；深圳市或章面城市无法识别时，再按起止地和销售方判断。章面城市无法识别时标记人工复核。",
        "6. 普通饮料、软饮料、饮用水、矿泉水、纯净水、茶饮等归办公费；咖啡类饮品/食品继续归职工福利费；烟酒按招待费规则优先处理。",
        "6.1 普通电脑鼠标、办公鼠标归入办公费，不按数码配件规则放入不能提交的票。",
        "7. 销售方为广州、山东等深圳市外主体的旅客运输服务/客运服务费，如未显示深圳市内起止地，归入差旅费。",
        "8. 汽油、充电、停车等统一归入车辆使用费用。",
        "9. 快递、收派、配送等办公服务归入办公费；如实际业务用途不明，在备注中提示复核。",
        "10. 购买方缺失或不是北京大成（深圳）律师事务所（中英文括号均可）的正式发票，会单独归入购买方异常_待人工确认。",
        "11. 服务内容过泛、文本无法读取等情况已标记人工复核。",
        "",
        "各分类数量：",
    ]
    for category in CATEGORIES:
        summary_lines.append(f"- {category}：{counts.get(category, 0)}")
    for category in SPECIAL_FOLDERS:
        summary_lines.append(f"- {category}：{special_counts.get(category, 0)}")
    (result_root / "分类说明.txt").write_text("\n".join(summary_lines), encoding="utf-8")

    if os.environ.get("CLASSIFY_SKIP_ZIP", "").lower() in {"1", "true", "yes"}:
        return

    zip_path = Path(
        os.environ.get(
            "CLASSIFY_ZIP_PATH",
            str(root / "outputs/20260623徐婵发票分类结果_含重复及付款凭证标记.zip"),
        )
    )
    if zip_path.exists():
        zip_path = unique_result_path(zip_path)
    zip_dir(result_root, zip_path)

    subprocess.run(["unzip", "-t", str(zip_path)], check=True, capture_output=True)


if __name__ == "__main__":
    main()
