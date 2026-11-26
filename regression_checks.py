from __future__ import annotations

import importlib.util
import csv
import sys
import tempfile
import types
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def load_classifier():
    sys.modules.setdefault("pdfplumber", types.SimpleNamespace(open=lambda *a, **k: None))
    sys.modules.setdefault("pypdf", types.SimpleNamespace(PdfReader=object))
    spec = importlib.util.spec_from_file_location("classify_invoices_for_check", ROOT / "classify_invoices.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_module(script_name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, ROOT / script_name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> None:
    skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    prompt_text = (ROOT / "给Workbody的自动配置提示词.md").read_text(encoding="utf-8")
    require("本地工作目录/下载存储位置，必须在连接邮箱或下载附件前先问用户" in skill_text, "SKILL.md 缺少存储位置硬性确认")
    require("版本更新防回退要求" in skill_text, "SKILL.md 缺少防回退自检要求")
    require("必须先让我选择一个本地工作目录" in prompt_text, "Workbody 提示词缺少本地工作目录确认")
    require("可清理文件清单.txt" in skill_text and "可清理文件清单.txt" in prompt_text, "缺少可清理文件清单要求")
    require("电子发票原始源文件_待清理" in skill_text, "SKILL.md 缺少 OFD/XML 原始源文件规则")
    require("原始源文件清单.csv" in skill_text and "原始源文件清单.csv" in prompt_text, "缺少原始源文件清单要求")
    require("递归解压" in skill_text and "递归解压" in prompt_text, "缺少递归解压要求")

    classifier = load_classifier()
    runner_text = (ROOT / "run_email_invoice_skill.py").read_text(encoding="utf-8")
    preview_block = runner_text.split("if args.preview_only:", 1)[1].split("if args.download_only:", 1)[0]
    download_block = runner_text.split("if args.download_only:", 1)[1].split("classify_cmd =", 1)[0]
    require("write_cleanup_suggestion" not in preview_block, "预览阶段不应生成/提示清理清单")
    require("write_cleanup_suggestion" not in download_block, "下载阶段不应生成/提示清理清单")
    require("正式分类完成后" in skill_text and "过程中都不要询问或提醒删除" in skill_text, "SKILL.md 缺少最终统一确认删除口径")

    samples = [
        "购买方信息 名 称: 北京大成（深圳）律师事务所 纳税人识别号:TEST00000000000001 销售方信息 名 称: 吉林市昌邑区勾里家韩式料理店 纳税人识别号:TEST00000000000002",
        "购买方 名 称: 北京大成 （ 深圳 ） 律师事务所 纳税人识别号:TEST00000000000001 销售方 名 称: 招商积余物业管理有限公司福田科技广场停车场 纳税人识别号:TEST00000000000003",
        "购买方 名称: 北京大成律师事务所 纳税人识别号:xxx 销售方 名称: 测试公司 纳税人识别号:yyy",
    ]
    for sample in samples:
        buyer, _seller = classifier.extract_buyer_seller(sample)
        require(classifier.is_expected_buyer(buyer), f"购买方识别失败：{buyer or '未识别'}")

    sticky_party_text = (
        "购买方信息 名称：北京大成（深圳）律师事务所 "
        "统一社会信用代码/纳税人识别号：TEST00000000000001 "
        "销售方信息 名称：北京麦当劳食品有限公司金拱门餐厅 "
        "统一社会信用代码/纳税人识别号：91110105TEST "
        "项目名称 *餐饮服务*餐费"
    )
    buyer, seller = classifier.extract_buyer_seller(sticky_party_text)
    require(classifier.is_expected_buyer(buyer), f"粘连票购买方识别失败：{buyer or '未识别'}")
    require(seller == "北京麦当劳食品有限公司金拱门餐厅", f"粘连票销售方识别失败：{seller or '未识别'}")

    compact_sticky_text = (
        "购买方信息名称:北京大成（深圳）律师事务所统一社会信用代码/纳税人识别号:TEST00000000000001"
        "销售方信息名称:深圳市测试餐饮有限公司统一社会信用代码/纳税人识别号:91440300TEST"
        "项目名称*餐饮服务*餐费"
    )
    buyer, seller = classifier.extract_buyer_seller(compact_sticky_text)
    require(classifier.is_expected_buyer(buyer), f"紧凑粘连购买方识别失败：{buyer or '未识别'}")
    require(seller == "深圳市测试餐饮有限公司", f"紧凑粘连销售方识别失败：{seller or '未识别'}")

    generic_sticky_text = (
        "购方名称：北京大成(深圳)律师事务所纳税人识别号：TEST00000000000001"
        "销方名称：杭州某某服务有限公司纳税人识别号：91330100TEST"
        "货物或应税劳务、服务名称*服务*测试服务"
    )
    buyer, seller = classifier.extract_buyer_seller(generic_sticky_text)
    require(classifier.is_expected_buyer(buyer), f"购方/销方粘连购买方识别失败：{buyer or '未识别'}")
    require(seller == "杭州某某服务有限公司", f"购方/销方粘连销售方识别失败：{seller or '未识别'}")

    mcd_record = classifier.Record(
        file_name="麦当劳_北京大成（深圳）律师事务所.pdf",
        original_path="mcd.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="深圳金拱门食品有限公司麦当劳餐厅",
        buyer="北京大成（深圳）律师事务所",
        item_name="*餐饮服务*餐费",
        extracted_text="电子发票（普通发票） 销售方 深圳金拱门食品有限公司麦当劳餐厅 项目名称 *餐饮服务*餐费",
    )
    classifier.classify_record(mcd_record)
    require(mcd_record.category == "职工福利费", f"深圳麦当劳餐费分类失败：{mcd_record.category}")

    meal_record = classifier.Record(
        file_name="yangbo_invoices__dzfp_26512000002922052291_北京大成（深圳）律师事务所_20260709114023.pdf",
        original_path="sample.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="大安区儿童餐饮店",
        buyer="北京大成（深圳）律师事务所",
        item_name="*生产生活服务*餐饮服务",
        extracted_text="电子发票（普通发票） 发票号码 00000000000000000001 销售方 大安区儿童餐饮店 项目名称 *生产生活服务*餐饮服务 价税合计 ¥176.00",
    )
    classifier.classify_record(meal_record)
    require(meal_record.category == "差旅费", f"异地餐饮分类失败：{meal_record.category}")

    beijing_meal_record = classifier.Record(
        file_name="00000000000000000002.pdf",
        original_path="beijing_meal.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="北京七小厨餐饮管理有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*餐饮服务*餐费",
        extracted_text="电子发票（普通发票） 发票号码 00000000000000000002 北京市税务局 销售方 北京七小厨餐饮管理有限公司 项目名称 *餐饮服务*餐费 价税合计 ¥470.00",
    )
    classifier.classify_record(beijing_meal_record)
    require(beijing_meal_record.category == "差旅费", f"北京餐费分类失败：{beijing_meal_record.category}")

    spaced_invoice_text = (
        "电子发票（普通 发票）\n"
        "发票号 码 ： 00000000000000000002\n"
        "开 票日 期 ： 2026年04月21日\n"
        "购 名 称：北京大成（深圳）律师事务所 销 名 称：北京七小厨餐饮管理有限公司\n"
        "买 售\n方 方\n信 统一社会信用代码 /纳税人识别号 ：TEST00000000000001 信 统一社会信用代码 /纳税人识别号 ：TEST00000000000004\n"
        "项目名 称 规格型号 单 位 数 量 单 价 金 额 税率 /征收率 税 额\n"
        "*餐饮服务*餐费 1 443.4 443.40 6% 26.60\n"
        "价 税合计（大写） 肆佰柒拾圆整 （小写）¥470.00"
    )
    require(classifier.looks_like_formal_invoice(spaced_invoice_text, "00000000000000000002.pdf"), "空格拆字发票正式发票识别失败")
    buyer, seller = classifier.extract_buyer_seller(spaced_invoice_text)
    require(classifier.is_expected_buyer(buyer), f"空格拆字发票购买方识别失败：{buyer or '未识别'}")
    require(seller == "北京七小厨餐饮管理有限公司", f"空格拆字发票销售方识别失败：{seller or '未识别'}")

    image_ocr_meal_text = (
        "发票号码:00000000000000000003 "
        "名称:北京大成〈深圳)律师事务所 销 名称:吉林市昌邑区勾里家韩式料理店 "
        "统一社会信用代码/纳税人识别号:TEST00000000000001 "
        "统一社会信用代码/纳税人识别号:TEST00000000000002 "
        "项目名称 生产生活服务*餐饮服务 金额 税额 价税合计 小写 ¥213.00"
    )
    require(classifier.looks_like_formal_invoice(image_ocr_meal_text, "截屏2026-06-01 12.08.11.png"), "图片 OCR 餐饮发票正式发票识别失败")
    buyer, seller = classifier.extract_buyer_seller(image_ocr_meal_text)
    require(classifier.is_expected_buyer(buyer), f"图片 OCR 购买方识别失败：{buyer or '未识别'}")
    require(seller == "吉林市昌邑区勾里家韩式料理店", f"图片 OCR 餐饮销售方识别失败：{seller or '未识别'}")
    image_meal_record = classifier.Record(
        file_name="截屏2026-06-01 12.08.11.png",
        original_path="image_meal.png",
        is_pdf="否",
        is_formal_invoice="是",
        material_type="图片发票",
        seller="吉林市昌邑区勾里家韩式料理店",
        buyer="北京大成（深圳）律师事务所",
        item_name="*生产生活服务*餐饮服务",
        total_amount="213.00",
        extracted_text=image_ocr_meal_text,
    )
    classifier.classify_record(image_meal_record)
    require(image_meal_record.category == "差旅费", f"图片外地餐费分类失败：{image_meal_record.category}")

    image_ocr_repair_text = (
        "发票号码:00000000000000000004 "
        "名称:北京大成(深圳)律师事务所 销 名称:深圳市宝创森那美汽车销售服务有限公司 "
        "统一社会信用代码/纳税人识别号:TEST00000000000001 "
        "统一社会信用代码/纳税人识别号:TEST00000000000005 "
        "项目名称 *修理修配服务*维修费 金额 税额 价税合计 小写 837.00"
    )
    require(classifier.looks_like_formal_invoice(image_ocr_repair_text, "截屏2026-07-21 12.12.27.png"), "图片 OCR 维修发票正式发票识别失败")
    buyer, seller = classifier.extract_buyer_seller(image_ocr_repair_text)
    require(classifier.is_expected_buyer(buyer), f"图片 OCR 维修购买方识别失败：{buyer or '未识别'}")
    require(seller == "深圳市宝创森那美汽车销售服务有限公司", f"图片 OCR 维修销售方识别失败：{seller or '未识别'}")
    image_repair_record = classifier.Record(
        file_name="截屏2026-07-21 12.12.27.png",
        original_path="image_repair.png",
        is_pdf="否",
        is_formal_invoice="是",
        material_type="图片发票",
        seller="深圳市宝创森那美汽车销售服务有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*修理修配服务*维修费",
        total_amount="837.00",
        extracted_text=image_ocr_repair_text,
    )
    classifier.classify_record(image_repair_record)
    require(image_repair_record.category == "车辆使用费用", f"图片维修费分类失败：{image_repair_record.category}")

    weak_screenshot_text = "截屏2026-06-01 12.08.11 餐饮服务"
    require(
        not classifier.looks_like_formal_invoice(weak_screenshot_text, "截屏2026-06-01 12.08.11.png"),
        "普通截图/弱文本不应仅因餐饮服务被识别为正式发票",
    )

    hangzhou_meal_record = classifier.Record(
        file_name="26332000003176099761_北京大成（深圳）律师事务所.pdf",
        original_path="hangzhou_meal.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="杭州八合里臻享餐饮管理有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*餐饮服务*餐费",
        extracted_text="电子发票（普通发票） 发票号码 00000000000000000005 浙江省税务局 销售方 杭州八合里臻享餐饮管理有限公司 项目名称 *餐饮服务*餐费 价税合计 ¥232.00",
    )
    classifier.classify_record(hangzhou_meal_record)
    require(hangzhou_meal_record.category == "差旅费", f"杭州餐费分类失败：{hangzhou_meal_record.category}")

    unknown_city_meal_record = classifier.Record(
        file_name="餐费_未写城市.pdf",
        original_path="unknown_city_meal.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="八合里臻享餐饮管理有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*餐饮服务*餐费",
        extracted_text="电子发票（普通发票） 销售方 八合里臻享餐饮管理有限公司 项目名称 *餐饮服务*餐费",
    )
    classifier.classify_record(unknown_city_meal_record)
    require(unknown_city_meal_record.category == "差旅费", f"餐费排除法分类失败：{unknown_city_meal_record.category}")

    tourism_record = classifier.Record(
        file_name="旅游服务费.pdf",
        original_path="tour.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="测试旅游服务有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*旅游服务*旅游服务费",
        extracted_text="电子发票（普通发票） 项目名称 *旅游服务*旅游服务费 价税合计 ¥1000.00",
    )
    classifier.classify_record(tourism_record)
    require(tourism_record.category == "职工福利费", f"旅游服务费分类失败：{tourism_record.category}")

    rail_record = classifier.Record(
        file_name="铁路电子客票.pdf",
        original_path="rail.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="中国铁路",
        buyer="北京大成（深圳）律师事务所",
        item_name="铁路电子客票",
        extracted_text="铁路电子客票 高铁 深圳北 广州南",
    )
    classifier.classify_record(rail_record)
    require(rail_record.category == "差旅费", f"火车票分类失败：{rail_record.category}")

    passenger_record = classifier.Record(
        file_name="交通_山东及时雨汽车科技有限公司.pdf",
        original_path="passenger.pdf",
        is_pdf="是",
        is_formal_invoice="是",
        material_type="正式发票",
        seller="山东及时雨汽车科技有限公司",
        buyer="北京大成（深圳）律师事务所",
        item_name="*运输服务*客运服务费",
        extracted_text="旅客运输服务 客运服务费 销售方 山东及时雨汽车科技有限公司",
    )
    classifier.classify_record(passenger_record)
    require(passenger_record.category == "差旅费", f"市外客运服务分类失败：{passenger_record.category}")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        xml_path = tmp_path / "invoice.xml"
        xml_path.write_text(
            "<Invoice><BuyerName>北京大成（深圳）律师事务所</BuyerName><SellerName>测试销售方</SellerName><InvoiceNo>00000000000000000006</InvoiceNo><ItemName>*服务*测试</ItemName><TotalAmount>100.00</TotalAmount></Invoice>",
            encoding="utf-8",
        )
        text = classifier.read_structured_invoice_text(xml_path)
        require("BuyerName" in text and "北京大成" in text, "XML 原始源文件解析失败")
        buyer, seller = classifier.extract_buyer_seller(text)
        require(classifier.is_expected_buyer(buyer) and seller == "测试销售方", "XML 买卖方字段识别失败")

        downloader = load_module("classify_email_downloads.py", "classify_email_downloads_for_check")
        inner_zip = tmp_path / "inner.zip"
        with zipfile.ZipFile(inner_zip, "w") as zf:
            zf.writestr("发票.pdf", b"pdf")
        outer_zip = tmp_path / "outer.zip"
        with zipfile.ZipFile(outer_zip, "w") as zf:
            zf.write(inner_zip, "nested/inner.zip")
        out_dir = downloader.extract_zip(outer_zip)
        require(out_dir is not None and (out_dir / "nested_inner__unzipped" / "发票.pdf").exists(), "嵌套 zip 递归解压失败")

        result_dir = tmp_path / "分类结果_20260803_000000"
        source_dir = result_dir / "07_电子发票原始源文件_待清理"
        source_dir.mkdir(parents=True)
        (source_dir / "invoice.xml").write_text("<Invoice/>", encoding="utf-8")
        manifest = result_dir / "原始源文件清单.csv"
        with manifest.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["归档路径", "清理建议"])
            writer.writeheader()
            writer.writerow({"归档路径": "07_电子发票原始源文件_待清理/invoice.xml", "清理建议": "确认 PDF/图片分类结果无误后可清理"})
        runner = load_module("run_email_invoice_skill.py", "run_email_invoice_skill_for_check")
        report = runner.write_cleanup_suggestion(tmp_path, result_dir, tmp_path / ".发票分类工作区" / "runs" / "test")
        report_text = report.read_text(encoding="utf-8")
        require("OFD/XML 原始源文件" in report_text and "invoice.xml" in report_text, "可清理文件清单缺少 OFD/XML")
    print("regression checks passed")


if __name__ == "__main__":
    main()
