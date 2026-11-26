from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
from pathlib import Path


PYTHON_PACKAGES = ["pdfplumber", "pypdf"]
OPTIONAL_COMMANDS = ["tesseract"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="发票邮箱自动下载分类 skill 初始化检查。")
    parser.add_argument(
        "--local-dir",
        required=True,
        help="用户确认的本地工作目录；已有原始材料时填写原始材料所在文件夹",
    )
    parser.add_argument("--email", default="your@qq.com", help="邮箱账号示例")
    parser.add_argument("--provider", default="qq", help="邮箱类型：qq / foxmail / 163 / 126 / yeah")
    parser.add_argument("--since", default="2026-07-01", help="开始抓取日期，格式 YYYY-MM-DD")
    return parser.parse_args()


def package_installed(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def main() -> None:
    args = parse_args()
    here = Path(__file__).resolve().parent
    local_dir = Path(args.local_dir).expanduser()
    for child in ["下载核对", ".发票分类工作区"]:
        (local_dir / child).mkdir(parents=True, exist_ok=True)

    missing_packages = [name for name in PYTHON_PACKAGES if not package_installed(name)]
    missing_commands = [name for name in OPTIONAL_COMMANDS if shutil.which(name) is None]

    setup_report = local_dir / "初始化检查结果.txt"
    lines = [
        "发票邮箱自动下载分类 skill 初始化检查",
        "",
        f"Python：{sys.executable}",
        f"Python 版本：{sys.version.split()[0]}",
        f"工具包目录：{here}",
            f"本地工作目录：{local_dir}",
            "",
            "目录说明：",
            "- 下载核对/：保留给用户核对的预览、下载和来源清单",
            "- 分类结果_时间/：正式分类结果，正式运行时按时间生成，避免删除旧结果",
            "- .发票分类工作区/：隐藏过程目录；默认保留，不主动删除用户文件",
            "",
            "Python 依赖检查：",
    ]
    for name in PYTHON_PACKAGES:
        lines.append(f"- {name}：{'已安装' if name not in missing_packages else '缺失'}")
    lines.extend(["", "可选增强工具检查："])
    for name in OPTIONAL_COMMANDS:
        lines.append(f"- {name}：{'已安装' if name not in missing_commands else '缺失'}")
    lines.extend(
        [
            "",
            "如果 Python 依赖缺失，请在联网环境执行：",
            f"{sys.executable} -m pip install pdfplumber pypdf",
            "",
            "如果 tesseract 缺失：",
            "- 仍可处理多数文字型 PDF 发票",
            "- 图片发票 OCR 能力会变弱，可能更多进入无法判断",
            "- macOS 可安装 Homebrew 后执行：brew install tesseract tesseract-lang",
            "",
            "下一步命令示例：",
            "",
            "1. 预览核对，不下载：",
            "export MAIL_IMAP_PASSWORD='这里填邮箱IMAP授权码'",
            f"{sys.executable} {here / 'run_email_invoice_skill.py'} "
            f"--email '{args.email}' --provider {args.provider} --since {args.since} "
            f"--local-dir '{local_dir}' --subject-keyword 发票 "
            "--conservative-attachment-scan --preview-only",
            "",
            "2. 下载核对，不分类：",
            f"{sys.executable} {here / 'run_email_invoice_skill.py'} "
            f"--email '{args.email}' --provider {args.provider} --since {args.since} "
            f"--local-dir '{local_dir}' --subject-keyword 发票 "
            "--conservative-attachment-scan --download-only",
            "",
            "3. 确认下载核对清单无误后分类：",
            f"{sys.executable} {here / 'run_email_invoice_skill.py'} "
            f"--email '{args.email}' --provider {args.provider} --since {args.since} "
            f"--local-dir '{local_dir}' --subject-keyword 发票 "
            "--conservative-attachment-scan",
            "",
            "注意：授权码不能预置在 skill 包里。它是邮箱后台生成的 IMAP/SMTP 授权码，不是邮箱登录密码。",
        ]
    )
    setup_report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"初始化完成：{local_dir}")
    print(f"检查报告：{setup_report}")
    if missing_packages:
        print("缺失 Python 依赖：" + ", ".join(missing_packages))
        print(f"联网安装命令：{sys.executable} -m pip install pdfplumber pypdf")
    if missing_commands:
        print("可选增强工具缺失：" + ", ".join(missing_commands))
        print("缺少 tesseract 时，图片发票 OCR 可能变弱。")


if __name__ == "__main__":
    main()
