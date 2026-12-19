"""AI 财税解析器：Excel / CSV / XML / PDF / 文字的结构化识别。

这是「识别层」的稳定接口：每种来源都转换为统一的发票候选结构，
后续替换为 OCR、OFD 或大模型抽取时，只需保留 `parse_*` 的返回合同。

金额统一为整数「分」，税率统一为万分比（1300 = 13%）。
"""
from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
TABULAR_EXTENSIONS = {".xlsx", ".xlsm", ".csv"}
ALLOWED_EXTENSIONS = TABULAR_EXTENSIONS | {".xml", ".pdf", ".txt", ".ofd", ".jpg", ".jpeg", ".png"}


class ParseError(ValueError):
    """文件无法解析或不是可识别的票据。"""


class NeedsReviewError(ParseError):
    """文件已安全归档，但识别出的要素不足，需要人工或二期模型补充。"""

    def __init__(self, message: str, *, hints: dict | None = None, confidence: int = 0,
                 parser: str = "", text: str = ""):
        super().__init__(message)
        self.hints = hints or {}
        self.confidence = int(confidence or 0)
        self.parser = parser
        self.text = text


HEADER_ALIASES = {
    "invoice_type": ["发票种类", "票种", "发票类型", "票据类型", "类型"],
    "invoice_code": ["发票代码", "代码"],
    "invoice_number": ["发票号码", "数电票号码", "数电发票号码", "发票号", "号码"],
    "invoice_date": ["开票日期", "开票时间", "日期"],
    "seller_name": ["销售方名称", "销方名称", "销售方", "销方", "销方抬头"],
    "seller_tax_no": ["销售方纳税人识别号", "销方纳税人识别号", "销售方税号", "销方税号",
                      "销售方统一社会信用代码/纳税人识别号", "销方统一社会信用代码/纳税人识别号"],
    "buyer_name": ["购买方名称", "购方名称", "购买方", "购方", "购方抬头"],
    "buyer_tax_no": ["购买方纳税人识别号", "购方纳税人识别号", "购买方税号", "购方税号",
                     "购买方统一社会信用代码/纳税人识别号", "购方统一社会信用代码/纳税人识别号"],
    "amount_cents": ["金额", "不含税金额", "合计金额", "金额（不含税）", "金额(不含税)"],
    "tax_cents": ["税额", "合计税额", "税额合计"],
    "total_cents": ["价税合计", "含税金额", "总金额", "价税合计金额"],
    "tax_rate": ["税率", "征收率", "税率/征收率"],
    "item_name": ["货物或应税劳务名称", "货物或应税劳务、服务名称", "货物或应税劳务服务名称",
                  "项目名称", "商品名称", "货物名称", "劳务名称", "服务名称"],
    "remark": ["备注"],
    "direction": ["进销项", "进销项标志", "进项销项", "进销方向", "方向"],
    "category": ["费用类别", "业务分类", "费用类型", "业务类型", "分类"],
    "invoice_status": ["发票状态", "红冲标志", "状态"],
    "spec": ["规格型号", "规格"],
    "unit": ["单位"],
    "qty": ["数量"],
    "unit_price": ["单价", "不含税单价"],
}


def _norm_header(value) -> str:
    s = "" if value is None else str(value)
    s = s.replace("\u3000", " ").replace("\n", "").replace("\r", "")
    s = re.sub(r"\s+", "", s)
    # 去掉电子税务局导出表头常见的 * 号与括号说明
    s = s.replace("*", "").replace("＊", "")
    return s


_ALIAS_TO_FIELD: dict[str, str] = {}
for _field, _aliases in HEADER_ALIASES.items():
    for _alias in _aliases:
        _ALIAS_TO_FIELD[_norm_header(_alias)] = _field


def map_headers(headers: list) -> tuple[dict[str, int], dict[str, str]]:
    """返回 ({字段: 列下标}, {字段: 原始表头})。"""
    cols: dict[str, int] = {}
    names: dict[str, str] = {}
    for idx, h in enumerate(headers):
        key = _norm_header(h)
        field = _ALIAS_TO_FIELD.get(key)
        if field and field not in cols:
            cols[field] = idx
            names[field] = "" if h is None else str(h).strip()
    return cols, names


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\u3000", " ").strip()


def _clean_tax_no(v) -> str:
    return re.sub(r"\s+", "", _text(v)).upper()


def parse_date_value(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Excel 日期序列号（1900 日期系统）
        if 20000 <= float(value) <= 80000:
            return date(1899, 12, 30) + timedelta(days=int(float(value)))
        value = str(int(value)) if float(value).is_integer() else str(value)
    s = str(value).strip()
    m = re.search(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"^(\d{4})(\d{2})(\d{2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


def parse_money_value(value) -> int | None:
    """把元金额转为整数分；空值返回 None。支持千分位、￥、全角、括号负数。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        d = Decimal(str(value))
    else:
        s = _text(value)
        if not s or s in ("-", "--", "—", "/", "无"):
            return None
        neg = False
        if s.startswith("(") and s.endswith(")"):
            neg = True
            s = s[1:-1]
        s = s.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
        s = s.replace("元", "").replace(" ", "")
        if s.startswith("-"):
            neg = True
            s = s[1:]
        elif s.endswith("-"):
            neg = True
            s = s[:-1]
        s = re.sub(r"[^\d.]", "", s)
        if not s:
            return None
        try:
            d = Decimal(s)
        except InvalidOperation:
            return None
        if neg:
            d = -d
    return int((d * 100).quantize(Decimal("1")))


def parse_qty_value(value) -> int:
    """数量转为 ×1000 整数；无法解析时返回 0。"""
    if value is None or value == "":
        return 0
    s = _text(value).replace(",", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return 0
    try:
        return int((Decimal(m.group(0)) * 1000).quantize(Decimal("1")))
    except InvalidOperation:
        return 0


def parse_tax_rate_value(value, *, amount_cents: int | None = None, tax_cents: int | None = None) -> int:
    """转为万分比。13% / 13 / 0.13 均得到 1300；免税等得到 0。"""
    if value is None or value == "":
        if amount_cents and amount_cents != 0 and tax_cents is not None:
            return int(round(Decimal(tax_cents) * 10000 / Decimal(amount_cents)))
        return 0
    s = _text(value)
    if any(k in s for k in ("免税", "不征", "不征税", "零税率", "***", "—", "-")):
        return 0
    has_pct = "%" in s or "％" in s
    s = s.replace("%", "").replace("％", "").replace(" ", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return 0
    try:
        val = Decimal(m.group(0))
    except InvalidOperation:
        return 0
    if has_pct:
        return int((val * 100).quantize(Decimal("1")))
    if Decimal("0") < val <= Decimal("1"):
        return int((val * 10000).quantize(Decimal("1")))
    if Decimal("1") < val <= Decimal("100"):
        return int((val * 100).quantize(Decimal("1")))
    return int(val.quantize(Decimal("1")))


def normalize_invoice_type(raw: str | None) -> tuple[str, str]:
    text = (raw or "").strip()
    if any(k in text for k in ("专用", "专票")):
        return "special", text
    if any(k in text for k in ("普通", "普票", "通行费", "旅客运输", "机动车", "二手车")):
        return "normal", text
    if any(k in text for k in ("发票", "票据")):
        return ("normal" if not text else "other"), text
    return "normal", text


def _normalize_invoice_status(raw: str | None, total_cents: int | None) -> str:
    s = (raw or "").strip()
    if any(k in s for k in ("作废", "无效")):
        return "void"
    if any(k in s for k in ("红冲", "红字", "负数")) or (total_cents is not None and total_cents < 0):
        return "red"
    return "normal"


def _normalize_direction(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if any(k in s for k in ("销项", "销售", "销", "output", "out")):
        return "output"
    if any(k in s for k in ("进项", "采购", "进", "input", "in")):
        return "input"
    return ""


def _normalize_category(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if any(k in s for k in ("固定", "资产", "设备")):
        return "fixed_asset"
    if any(k in s for k in ("存货", "采购", "材料", "库存", "商品", "货物")):
        return "inventory_purchase"
    if any(k in s for k in ("销售", "销项", "收入")):
        return "inventory_sales"
    if any(k in s for k in ("费用", "办公", "差旅", "招待", "服务", "报销")):
        return "expense"
    return "other"


def _build_candidate(fields: dict, *, source: str, raw: dict | None = None,
                     lines: list[dict] | None = None) -> dict:
    """由字段原始值构造统一候选；缺关键字段时抛 ParseError。"""
    invoice_number = _text(fields.get("invoice_number")).upper().replace(" ", "")
    if not invoice_number:
        raise ParseError("缺少发票号码")
    invoice_code = re.sub(r"\s+", "", _text(fields.get("invoice_code")))
    inv_date = parse_date_value(fields.get("invoice_date"))
    if not inv_date:
        raise ParseError("开票日期缺失或格式不正确")

    amount = parse_money_value(fields.get("amount_cents"))
    tax = parse_money_value(fields.get("tax_cents"))
    total = parse_money_value(fields.get("total_cents"))
    notes: list[str] = []
    if total is None and amount is not None and tax is not None:
        total = amount + tax
        notes.append("未提供价税合计，已按金额+税额计算")
    elif tax is None and amount is not None and total is not None:
        tax = total - amount
        notes.append("未提供税额，已按价税合计-金额计算")
    elif amount is None and total is not None and tax is not None:
        amount = total - tax
        notes.append("未提供不含税金额，已按价税合计-税额计算")
    elif amount is not None and tax is None and total is None:
        tax, total = 0, amount
    if amount is None or tax is None or total is None:
        raise ParseError("缺少金额、税额或价税合计")
    if abs((amount + tax) - total) > 1:
        raise ParseError(
            f"金额勾稽不符：金额 {amount/100:.2f} + 税额 {tax/100:.2f} ≠ 价税合计 {total/100:.2f}"
        )

    inv_type, raw_type = normalize_invoice_type(_text(fields.get("invoice_type")))
    tax_rate = parse_tax_rate_value(fields.get("tax_rate"), amount_cents=amount, tax_cents=tax)
    candidate = {
        "invoice_type": inv_type,
        "invoice_type_raw": raw_type[:80],
        "invoice_code": invoice_code[:20],
        "invoice_number": invoice_number[:30],
        "invoice_date": inv_date.isoformat(),
        "seller_name": _text(fields.get("seller_name"))[:200],
        "seller_tax_no": _clean_tax_no(fields.get("seller_tax_no"))[:40],
        "buyer_name": _text(fields.get("buyer_name"))[:200],
        "buyer_tax_no": _clean_tax_no(fields.get("buyer_tax_no"))[:40],
        "amount_cents": amount,
        "tax_cents": tax,
        "total_cents": total,
        "tax_rate": tax_rate,
        "direction": _normalize_direction(_text(fields.get("direction"))),
        "category": _normalize_category(_text(fields.get("category"))),
        "invoice_status": _normalize_invoice_status(_text(fields.get("invoice_status")), total),
        "remark": _text(fields.get("remark"))[:300],
        "source": source,
        "warnings": notes,
        "lines": lines or [],
        "raw_data": raw or {k: _text(v) for k, v in fields.items() if _text(v)},
    }
    if candidate["lines"]:
        candidate["raw_data"]["lines"] = candidate["lines"]
    return candidate


def _parse_row(row: list | tuple, cols: dict[str, int]) -> dict:
    def pick(field):
        idx = cols.get(field)
        if idx is None or idx >= len(row):
            return None
        return row[idx]

    fields = {f: pick(f) for f in HEADER_ALIASES.keys()}
    raw = {}
    for f, idx in cols.items():
        if idx < len(row) and _text(row[idx]):
            raw[f] = _text(row[idx])
    lines = []
    item_name = _text(fields.get("item_name"))
    if item_name:
        lines.append({
            "item_name": item_name[:200],
            "spec": _text(fields.get("spec"))[:120],
            "unit": _text(fields.get("unit"))[:20],
            "qty": parse_qty_value(fields.get("qty")),
            "unit_price_cents": parse_money_value(fields.get("unit_price")) or 0,
            "amount_cents": parse_money_value(fields.get("amount_cents")) or 0,
            "tax_rate": parse_tax_rate_value(fields.get("tax_rate")),
            "tax_cents": parse_money_value(fields.get("tax_cents")) or 0,
        })
    return _build_candidate(fields, source="tabular", raw=raw, lines=lines)


def _mapping_score(headers: list) -> tuple[dict[str, int], dict[str, str], int]:
    cols, names = map_headers(headers)
    score = len(cols)
    # 必须有发票号码，否则不当作发票表头
    if "invoice_number" not in cols:
        score = 0
    if "amount_cents" not in cols and "total_cents" not in cols:
        score = 0
    return cols, names, score


def parse_tabular_rows(rows: list[list], *, source: str = "excel", filename: str = "") -> dict:
    if not rows:
        raise ParseError("文件为空，没有可读取的数据行")
    best_idx = -1
    best_cols: dict[str, int] = {}
    best_names: dict[str, str] = {}
    best_score = 0
    for i, row in enumerate(rows[:20]):
        cols, names, score = _mapping_score(row)
        if score > best_score:
            best_idx, best_cols, best_names, best_score = i, cols, names, score
    if best_idx < 0 or not best_cols:
        raise ParseError("未识别到发票表头（至少需要「发票号码」以及「金额」或「价税合计」列）")

    candidates: list[dict] = []
    errors: list[dict] = []
    total_rows = 0
    for offset, row in enumerate(rows[best_idx + 1:], start=best_idx + 2):
        if not row or not any(_text(x) for x in row):
            continue
        total_rows += 1
        try:
            cand = _parse_row(row, best_cols)
            cand["source"] = source
            cand["raw_data"]["_row"] = offset
            candidates.append(cand)
        except ParseError as e:
            errors.append({"row": offset, "message": str(e)})
    return {
        "format": source,
        "filename": filename,
        "recognized": True,
        "header_row": best_idx + 1,
        "columns": ["" if h is None else str(h).strip() for h in rows[best_idx]],
        "mapping": best_names,
        "total_rows": total_rows,
        "candidates": candidates,
        "errors": errors,
        "confidence": 90 if not errors else 75,
    }


def _read_xlsx(content: bytes) -> list[list]:
    try:
        from openpyxl import load_workbook
    except ImportError as e:  # pragma: no cover
        raise ParseError("服务端未安装 openpyxl，无法解析 Excel") from e
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as e:
        raise ParseError(f"Excel 文件无法打开：{e}") from e
    try:
        best_rows: list[list] = []
        best_score = 0
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
                if len(rows) >= 20000:  # 预览上限；完整解析仍会读取全部
                    pass
            if not rows:
                continue
            score = 0
            for r in rows[:20]:
                _, _, s = _mapping_score(r)
                score = max(score, s)
            if score > best_score:
                best_score, best_rows = score, rows
        return best_rows
    finally:
        wb.close()


def _read_csv(content: bytes) -> list[list]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ParseError("CSV 编码无法识别，请使用 UTF-8 或 GB18030")
    sample = text[:4096]
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delimiter)]


def parse_tabular(filename: str, content: bytes) -> dict:
    ext = Path(filename).suffix.lower()
    if len(content) > MAX_UPLOAD_BYTES:
        raise ParseError("文件超过 20MB 上限")
    if ext in (".xlsx", ".xlsm"):
        rows = _read_xlsx(content)
        return parse_tabular_rows(rows, source="excel", filename=filename)
    if ext == ".csv":
        rows = _read_csv(content)
        return parse_tabular_rows(rows, source="csv", filename=filename)
    raise ParseError("仅支持 .xlsx / .xlsm / .csv 表格导入")


# ------------------------------------------------------------------ XML
XML_FIELD_ALIASES = {
    "invoice_number": ["fphm", "invoicenumber", "invoiceno", "invoicenum", "invoice_no"],
    "invoice_code": ["fpdm", "invoicecode", "invoice_code"],
    "invoice_date": ["kprq", "invoicedate", "issuedate", "issuedatetime", "billingdate", "issuetime"],
    "seller_name": ["xsfmc", "sellername", "salername", "xsf_name"],
    "seller_tax_no": ["xsfnsrsbh", "xsfnsr", "sellertaxno", "sellertaxid", "salertaxno", "sellersh"],
    "buyer_name": ["gmfmc", "buyername", "purchasername", "gmf_name"],
    "buyer_tax_no": ["gmfnsrsbh", "gmfnsr", "gmfsnsrsbh", "gmfsnsr", "buyertaxno", "buyertaxid", "purchasertaxno", "buyersh"],
    "amount_cents": ["hjje", "totalamount", "totalamt", "amount", "totalamountwithouttax",
                     "taxexclusiveamount", "totalamtwithouttax"],
    "tax_cents": ["hjse", "totaltax", "taxamount", "totaltaxamt", "taxamt", "totaltaxamount"],
    "total_cents": ["jshj", "totalamountwithtax", "taxincludedamount", "totalwithtax",
                    "totalamountwithtax", "totalincludingtax"],
    "tax_rate": ["sl", "taxrate", "taxratevalue", "rate"],
    "invoice_type": ["fplx", "invoicetype", "invoicetypename", "invoicetypevalue"],
    "remark": ["bz", "remark", "remarks", "note"],
}
_XML_ALIAS_TO_FIELD = {a: f for f, aliases in XML_FIELD_ALIASES.items() for a in aliases}


def _local_name(tag: str) -> str:
    t = tag.split("}", 1)[-1] if "}" in tag else tag
    return re.sub(r"[^a-z0-9_]", "", t.lower().replace("-", ""))


def _collect_xml_leaves(root: ET.Element) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for el in root.iter():
        children = list(el)
        if children:
            continue
        text = (el.text or "").strip()
        if not text:
            continue
        key = _local_name(el.tag)
        out.setdefault(key, []).append(text)
        # 兼容带属性编码的标签，如 <InvoiceNumber>...</InvoiceNumber> 已覆盖
    return out


def _xml_fields(leaves: dict[str, list[str]]) -> dict:
    fields = {}
    for key, values in leaves.items():
        field = _XML_ALIAS_TO_FIELD.get(key)
        if field and field not in fields and values:
            fields[field] = values[0]
    return fields


def _xml_lines(root: ET.Element) -> list[dict]:
    lines = []
    for el in root.iter():
        lname = _local_name(el.tag)
        if lname not in ("invoiceline", "line", "detail", "item", "invoicedetail", "goodsdetail"):
            continue
        leaves = _collect_xml_leaves(el)
        f = _xml_fields(leaves)
        # 明细节点里名称字段别名更多
        item_name = ""
        for k in ("itemname", "xmmc", "goodsname", "servicename", "name", "mc"):
            if leaves.get(k):
                item_name = leaves[k][0]
                break
        if not item_name and not f.get("amount_cents"):
            continue
        lines.append({
            "item_name": item_name[:200],
            "spec": (leaves.get("spec") or leaves.get("ggxh") or [""])[0][:120],
            "unit": (leaves.get("unit") or leaves.get("dw") or [""])[0][:20],
            "qty": 0,
            "unit_price_cents": parse_money_value((leaves.get("unitprice") or leaves.get("dj") or [None])[0]) or 0,
            "amount_cents": parse_money_value(f.get("amount_cents")) or 0,
            "tax_rate": parse_tax_rate_value(f.get("tax_rate")),
            "tax_cents": parse_money_value(f.get("tax_cents")) or 0,
        })
    return lines


def parse_xml_content(content: bytes, filename: str = "") -> dict:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ParseError("文件超过 20MB 上限")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as e:
        raise ParseError(f"XML 格式错误：{e}") from e

    # 找出候选发票节点：可能是根节点本身，也可能是根下多个 <EInvoice>
    roots: list[ET.Element] = []
    root_name = _local_name(root.tag)
    if "invoice" in root_name or "fp" in root_name:
        roots.append(root)
    else:
        for child in list(root):
            cname = _local_name(child.tag)
            if "invoice" in cname or "fp" == cname or "fapiao" in cname:
                roots.append(child)
        if not roots:
            roots = [root]

    candidates: list[dict] = []
    errors: list[dict] = []
    for i, node in enumerate(roots, 1):
        try:
            leaves = _collect_xml_leaves(node)
            fields = _xml_fields(leaves)
            cand = _build_candidate(fields, source="xml", raw={k: v[0] for k, v in leaves.items()
                                                               if _XML_ALIAS_TO_FIELD.get(k)},
                                    lines=_xml_lines(node))
            candidates.append(cand)
        except ParseError as e:
            errors.append({"row": i, "message": str(e)})
    if not candidates:
        detail = errors[0]["message"] if errors else "未找到发票节点"
        raise ParseError(f"XML 未识别到完整发票：{detail}")
    return {
        "format": "xml",
        "filename": filename,
        "recognized": True,
        "header_row": 0,
        "columns": [],
        "mapping": {"format": "XML 标准字段自动映射"},
        "total_rows": len(roots),
        "candidates": candidates,
        "errors": errors,
        "confidence": 92 if not errors else 80,
    }


# ------------------------------------------------------------------ 文字 / PDF
def _extract_text_fields(text: str) -> dict:
    text = text or ""
    fields: dict = {}
    patterns = {
        "invoice_number": r"(?:发票号码|数电票号码|数电发票号码|发票号)\s*[:：]?\s*([0-9A-Za-z]{6,30})",
        "invoice_code": r"(?:发票代码)\s*[:：]?\s*(\d{10,12})",
        "invoice_date": r"(?:开票日期|日期)\s*[:：]?\s*(\d{4}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)",
        "seller_name": r"(?:销售方名称|销方名称|销售方|销方)\s*[:：]\s*([^\n\r]{2,80})",
        "seller_tax_no": r"(?:销售方纳税人识别号|销方纳税人识别号|销售方税号|销方税号)\s*[:：]?\s*([0-9A-Z]{15,20})",
        "buyer_name": r"(?:购买方名称|购方名称|购买方|购方)\s*[:：]\s*([^\n\r]{2,80})",
        "buyer_tax_no": r"(?:购买方纳税人识别号|购方纳税人识别号|购买方税号|购方税号)\s*[:：]?\s*([0-9A-Z]{15,20})",
    }
    for key, pat in patterns.items():
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            fields[key] = m.group(1).strip()
    # 金额：优先匹配带标签的数字，再匹配“小写”
    money_pats = {
        "amount_cents": r"(?:合计金额|金额\(不含税\)|不含税金额|金额)\s*[:：]?\s*[¥￥]?\s*(-?[\d,]+(?:\.\d{1,2})?)",
        "tax_cents": r"(?:合计税额|税额)\s*[:：]?\s*[¥￥]?\s*(-?[\d,]+(?:\.\d{1,2})?)",
        "total_cents": r"(?:价税合计|含税金额)(?:\s*[（(]小写[)）])?\s*[:：]?\s*[¥￥]?\s*(-?[\d,]+(?:\.\d{1,2})?)",
    }
    for key, pat in money_pats.items():
        m = re.search(pat, text)
        if m:
            fields[key] = m.group(1)
    if "total_cents" not in fields:
        m = re.search(r"[（(]小写[)）]\s*[¥￥]?\s*(-?[\d,]+(?:\.\d{1,2})?)", text)
        if m:
            fields["total_cents"] = m.group(1)
        else:
            # 兜底：文本里的“1000元 / ￥1000.00”
            m = re.search(r"(?:¥|￥)\s*(-?[\d,]+(?:\.\d{1,2})?)", text)
            if m:
                fields["total_cents"] = m.group(1)
            else:
                m = re.search(r"(-?[\d,]+(?:\.\d{1,2})?)\s*(?:元|块)", text)
                if m:
                    fields["total_cents"] = m.group(1)
    if "invoice_type" not in fields:
        if "专用发票" in text or "专票" in text:
            fields["invoice_type"] = "增值税专用发票"
        elif "普通发票" in text or "普票" in text:
            fields["invoice_type"] = "增值税普通发票"
    # 简单文字关键字给出分类候选，仅作提示
    return fields


def parse_text_content(text: str, filename: str = "") -> dict:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ParseError("文字内容为空")
    fields = _extract_text_fields(cleaned)
    try:
        cand = _build_candidate(fields, source="text", raw={"text": cleaned[:1000]})
        # 文字票据没有明确号种时仍保留候选，但降低置信度
        return {
            "format": "text", "filename": filename, "recognized": True,
            "header_row": 0, "columns": [], "mapping": {},
            "total_rows": 1, "candidates": [cand], "errors": [], "confidence": 65,
        }
    except ParseError as e:
        raise NeedsReviewError(
            f"文字已归档，但要素不完整：{e}",
            hints=fields or {"text": cleaned[:500]},
            confidence=25, parser="text", text=cleaned[:2000],
        ) from e


def parse_pdf_content(content: bytes, filename: str = "") -> dict:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ParseError("文件超过 20MB 上限")
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise NeedsReviewError(
            "服务端尚未安装 PDF 解析组件（pypdf），文件已归档，请先转成 XML/Excel 或安装组件后重试",
            parser="pdf", confidence=0,
        ) from e
    try:
        reader = PdfReader(io.BytesIO(content))
        pages = min(len(reader.pages), 3)
        text = "\n".join((reader.pages[i].extract_text() or "") for i in range(pages)).strip()
    except Exception as e:
        raise ParseError(f"PDF 无法打开：{e}") from e
    if not text:
        raise NeedsReviewError(
            "PDF 没有可提取的文字层（可能是扫描件），已归档原件，待接入 OCR 后识别",
            parser="pdf", confidence=0, text="",
        )
    fields = _extract_text_fields(text)
    try:
        cand = _build_candidate(fields, source="pdf", raw={"text": text[:2000]})
        return {
            "format": "pdf", "filename": filename, "recognized": True,
            "header_row": 0, "columns": [], "mapping": {},
            "total_rows": 1, "candidates": [cand], "errors": [], "confidence": 70,
        }
    except ParseError as e:
        raise NeedsReviewError(
            f"PDF 文字层已提取，但未识别出完整发票要素：{e}",
            hints=fields or {"text": text[:800]}, confidence=35, parser="pdf", text=text[:3000],
        ) from e


def parse_any_file(filename: str, content: bytes) -> dict:
    """收件箱单文件解析入口：返回 parse_* 的统一结果。"""
    ext = Path(filename).suffix.lower()
    if ext in TABULAR_EXTENSIONS:
        return parse_tabular(filename, content)
    if ext == ".xml":
        return parse_xml_content(content, filename)
    if ext == ".pdf":
        return parse_pdf_content(content, filename)
    if ext == ".txt":
        return parse_text_content(content.decode("utf-8-sig", errors="replace"), filename)
    if ext in (".ofd", ".jpg", ".jpeg", ".png"):
        raise NeedsReviewError(
            f"{ext.lstrip('.').upper()} 文件已安全归档；当前框架未接入 OFD/OCR 识别引擎，可在二期扩展",
            parser=ext.lstrip("."), confidence=0,
        )
    raise ParseError(f"不支持的文件类型：{ext or '无扩展名'}")