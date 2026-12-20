"""增值税台账与申报底稿。

两条取数路线，缺一不可：

1. **按税率分档**——申报表要求分 13%/9%/6% 列示销售额和税额，凭证行上
   的 tax_rate 就是为此存在的。分档销售额由税额倒推（税额 ÷ 税率），
   这与申报表「销售额 × 税率 = 税额」的校验关系天然一致。
2. **按科目累计**——期末是应交还是留抵，只能看 2221.01 应交增值税及其
   明细的累计余额。本期算出来的应纳税额如果小于上期留抵，就不用交税，
   差额继续挂账，这就是留抵。用累计余额判断可以自动处理这种情况，
   不需要手工维护一张「留抵结转表」。

申报表行次按国家税务总局 2019 年第 15 号公告后的合并版主表编排。
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from . import tax_policy
from .models import BOOKED_STATUSES, Account, Voucher, VoucherLine
from .util import period_add, period_to_date

# 增值税一般纳税人主表行次（合并版）
LINES = [
    ("1", "按适用税率计税销售额"),
    ("11", "销项税额"),
    ("12", "进项税额"),
    ("13", "上期留抵税额"),
    ("14", "进项税额转出"),
    ("17", "应抵扣税额合计"),
    ("18", "实际抵扣税额"),
    ("19", "应纳税额"),
    ("20", "期末留抵税额"),
    ("24", "应纳税额合计"),
    ("28", "①分次预缴税额"),
    ("32", "本期已缴税额"),
    ("34", "本期应补（退）税额"),
]

RATE_LABEL = {1300: "13%", 900: "9%", 600: "6%", 500: "5%", 300: "3%", 100: "1%", 0: "未标记"}

# 附加税费：以实际缴纳的增值税为计税依据
SURTAX = [
    ("2221.08", "城市维护建设税", 700),
    ("2221.09", "教育费附加", 300),
    ("2221.10", "地方教育附加", 200),
]


def _acc_ids(db: Session, prefix: str) -> set[int]:
    return {a.id for a in db.scalars(select(Account)).all() if a.code == prefix or a.code.startswith(prefix + ".")}


def _sum_by_rate(db: Session, account_prefix: str, start: str, end: str, side: str,
                 exclude_sources: tuple[str, ...] | None = None,
                 account_ids: set[int] | None = None):
    """按税率分档汇总指定科目前缀下某方向的发生额。

    side='credit' 取贷方（销项、转出），side='debit' 取借方（进项、已交）。
    exclude_sources 排除指定来源的凭证（如小规模下排除「结转免征增值税」「结转未交增值税」凭证）。
    account_ids 可由调用方预先批量算好，避免 book() 内反复全表读科目。
    """
    ids = account_ids if account_ids is not None else _acc_ids(db, account_prefix)
    if not ids:
        return {}
    col = VoucherLine.credit if side == "credit" else VoucherLine.debit
    stmt = (
        select(VoucherLine.tax_rate, func.coalesce(func.sum(col), 0))
        .join(Voucher, Voucher.id == VoucherLine.voucher_id)
        .where(
            Voucher.status.in_(BOOKED_STATUSES),
            Voucher.period >= start,
            Voucher.period <= end,
            VoucherLine.account_id.in_(ids),
        )
        .group_by(VoucherLine.tax_rate)
    )
    if exclude_sources:
        stmt = stmt.where(Voucher.source.notin_(exclude_sources))
    return {int(r or 0): int(v or 0) for r, v in db.execute(stmt).all()}


def _sum_side(db: Session, account_prefix: str, start: str, end: str, side: str,
              exclude_sources: tuple[str, ...] | None = None,
              account_ids: set[int] | None = None) -> int:
    return sum(_sum_by_rate(db, account_prefix, start, end, side, exclude_sources, account_ids).values())


def _cum_net_pair(db: Session, prev: str, period: str, ids: set[int]) -> tuple[int, int]:
    """一次扫描同时求「上期末累计净额」与「本期末累计净额」（贷-借）。"""
    if not ids:
        return 0, 0
    cp = func.coalesce(func.sum(case((Voucher.period <= prev, VoucherLine.credit), else_=0)), 0)
    dp = func.coalesce(func.sum(case((Voucher.period <= prev, VoucherLine.debit), else_=0)), 0)
    cc = func.coalesce(func.sum(case((Voucher.period == period, VoucherLine.credit), else_=0)), 0)
    dc = func.coalesce(func.sum(case((Voucher.period == period, VoucherLine.debit), else_=0)), 0)
    stmt = (
        select(cp, dp, cc, dc)
        .join(Voucher, Voucher.id == VoucherLine.voucher_id)
        .where(
            Voucher.status.in_(BOOKED_STATUSES),
            Voucher.period <= period,
            VoucherLine.account_id.in_(ids),
        )
    )
    prev_cr, prev_dr, cur_cr, cur_dr = db.execute(stmt).one()
    cum_prev = int(prev_cr or 0) - int(prev_dr or 0)
    cum_cur = cum_prev + int(cur_cr or 0) - int(cur_dr or 0)
    return cum_prev, cum_cur




def book(db: Session, period: str, adjust_output: int = 0, adjust_input: int = 0):
    """一期的增值税台账。adjust_* 为手工调整项（未开票收入等）。

    P5：按纳税人身份生效期间判断本期身份：
    - 一般纳税人：沿用 2221.01 应交增值税口径（销项/进项/留抵/转出）。
    - 小规模纳税人：简易计税 2221.18，不抵扣进项；按 tax_config 的月起征点判断免征，
      免征额从应纳税额中扣除（结转免征凭证借 2221.18 / 贷 5301 营业外收入，
      其凭证来源 vat_exempt 在汇总 2221.18 时排除，避免重复扣减）。
    """
    start = end = period
    prev = period_add(period, -1)
    taxpayer = tax_policy.effective_taxpayer_type(db, period_to_date(period, end=True))
    # 科目前缀 → id 集合只查一次科目表，避免 book() 内 7 次全表读取
    all_accounts = list(db.scalars(select(Account)).all())
    ids_cache: dict[tuple[str, tuple[str, ...]], set[int]] = {}

    def ids_of(prefix: str, skip: tuple[str, ...] = ()) -> set[int]:
        key = (prefix, skip)
        if key not in ids_cache:
            ids_cache[key] = {
                a.id for a in all_accounts
                if (a.code == prefix or a.code.startswith(prefix + ".")) and a.code not in skip
            }
        return ids_cache[key]

    def sum_rate(prefix: str, side: str, exclude: tuple[str, ...] | None = None):
        return _sum_by_rate(db, prefix, start, end, side, exclude, account_ids=ids_of(prefix))

    def sum_side(prefix: str, side: str) -> int:
        return sum(sum_rate(prefix, side).values())

    def merge(a: dict, b: dict, sign: int = -1):
        out = defaultdict(int)
        for k, v in a.items():
            out[k] += v
        for k, v in b.items():
            out[k] += sign * v
        return dict(out)

    paid = sum_side("2221.01.04", "debit")  # 已交税金

    if taxpayer == "small_scale":
        exclude = ("vat_exempt", "vat_transfer")
        out_by_rate = sum_rate("2221.18", "credit", exclude)
        out_rev_by_rate = sum_rate("2221.18", "debit", exclude)  # 红字/退货红冲
        out_net = merge(out_by_rate, out_rev_by_rate)
        output_tax = sum(out_net.values()) + adjust_output
        input_tax = 0
        deductible = 0
        transfer_out = 0
        opening_credit = 0
        opening_payable = 0
        closing_credit = 0
        actual = 0
        available = 0
        sales_by_rate, tax_by_rate = [], []
        for rate in sorted(out_net.keys(), reverse=True):
            t = out_net.get(rate, 0)
            s = round(t * 10000 / rate) if rate else 0
            sales_by_rate.append(
                {"rate": rate, "label": RATE_LABEL.get(rate, f"{rate/100:.0f}%"), "sales": s, "tax": t}
            )
        total_sales = sum(x["sales"] for x in sales_by_rate)
        threshold = tax_policy.small_scale_monthly_threshold(db)
        exempt_amount = output_tax if (output_tax > 0 and total_sales <= threshold) else 0
        payable = max(output_tax - exempt_amount, 0)
        period_net = payable
        diff = 0
        cum_cur = payable
        book_payable = payable
        book_credit = 0
    else:
        out_by_rate = sum_rate("2221.01.02", "credit")
        out_rev_by_rate = sum_rate("2221.01.02", "debit")  # 红冲
        in_by_rate = sum_rate("2221.01.01", "debit")
        in_rev_by_rate = sum_rate("2221.01.01", "credit")
        transfer_out = sum_side("2221.01.03", "credit") - sum_side("2221.01.03", "debit")

        out_net = merge(out_by_rate, out_rev_by_rate)
        in_net = merge(in_by_rate, in_rev_by_rate)

        output_tax = sum(out_net.values()) + adjust_output
        input_tax = sum(in_net.values()) + adjust_input
        deductible = max(input_tax - transfer_out, 0)

        # 前期累计决定期初留抵；留抵不做转出凭证，所以取负数部分就是留抵额
        cum_prev, cum_cur = _cum_net_pair(
            db, prev, period, ids_of("2221.01", ("2221.01.05", "2221.01.06"))
        )
        opening_credit = max(-cum_prev, 0)
        opening_payable = max(cum_prev, 0)  # 上期末应交未缴（未做转出时才有）

        # 申报表口径：
        #   行17 应抵扣税额合计 = 进项 + 上期留抵 − 进项转出
        #   行18 实际抵扣税额   = min(行17, 销项)
        #   行19 应纳税额       = 销项 − 行18
        #   行20 期末留抵       = 行17 − 行18
        available = input_tax + opening_credit - transfer_out
        actual = min(max(available, 0), max(output_tax, 0))
        payable = max(output_tax, 0) - actual
        closing_credit = max(available - max(output_tax, 0), 0)

        period_net = output_tax - deductible  # 本期形成的净税额（不含期初留抵）
        period_move = cum_cur - cum_prev
        diff = (period_move + paid) - period_net

        # 销售额：按税率倒推（税额 ÷ 税率），未标记税率的税额单独列出
        sales_by_rate, tax_by_rate = [], []
        for rate in sorted({**out_net, **in_net}.keys(), reverse=True):
            t = out_net.get(rate, 0)
            s = round(t * 10000 / rate) if rate else 0
            sales_by_rate.append(
                {"rate": rate, "label": RATE_LABEL.get(rate, f"{rate/100:.0f}%"), "sales": s, "tax": t}
            )
            tax_by_rate.append(
                {"rate": rate, "label": RATE_LABEL.get(rate, f"{rate/100:.0f}%"), "amount": in_net.get(rate, 0)}
            )

        total_sales = sum(x["sales"] for x in sales_by_rate)
        threshold = 0
        exempt_amount = 0
        book_payable = max(cum_cur, 0)
        book_credit = max(-cum_cur, 0)

    is_exempt = taxpayer == "small_scale" and exempt_amount > 0

    return {
        "period": period,
        "taxpayer_type": taxpayer,
        "threshold": threshold,
        "exempt_amount": exempt_amount,
        "is_exempt": is_exempt,
        "output_tax": output_tax,
        "output_by_rate": sales_by_rate,
        "input_tax": input_tax,
        "input_by_rate": tax_by_rate,
        "transfer_out": transfer_out,
        "deductible": deductible,
        "opening_credit": opening_credit,
        "opening_payable": opening_payable,
        "payable": payable,
        "closing_credit": closing_credit,
        "paid": paid,
        "unpaid": max(payable - paid, 0),
        "total_sales": total_sales,
        "book_payable": book_payable,
        "book_credit": book_credit,
        "diff": diff,
        "lines": {
            "1": total_sales,
            "11": output_tax,
            "12": input_tax,
            "13": opening_credit,
            "14": transfer_out,
            "17": available,
            "18": actual,
            "19": payable,
            "20": closing_credit,
            "24": payable,
            "28": 0,
            "32": paid,
            "34": max(payable - paid, 0),
        },
        "surtax": [
            {"code": c, "name": n, "rate": r, "amount": round(payable * r / 10000)} for c, n, r in SURTAX
        ],
    }


def table(db: Session, year: int):
    """年度台账：只列有涉税发生额的月份，空月不占行。"""
    rows = []
    for m in range(1, 13):
        p = f"{year:04d}-{m:02d}"
        b = book(db, p)
        if not any(b[k] for k in ("total_sales", "output_tax", "input_tax", "transfer_out", "paid", "exempt_amount")):
            continue
        rows.append(
            {
                "period": p,
                "taxpayer_type": b["taxpayer_type"],
                "sales": b["total_sales"],
                "output": b["output_tax"],
                "exempt": b["exempt_amount"],
                "input": b["input_tax"],
                "transfer_out": b["transfer_out"],
                "payable": b["payable"],
                "closing_credit": b["closing_credit"],
                "paid": b["paid"],
                "unpaid": b["unpaid"],
            }
        )
    return {
        "year": year,
        "rows": rows,
        "total": {
            "sales": sum(r["sales"] for r in rows),
            "output": sum(r["output"] for r in rows),
            "exempt": sum(r["exempt"] for r in rows),
            "input": sum(r["input"] for r in rows),
            "payable": sum(r["payable"] for r in rows),
            "paid": sum(r["paid"] for r in rows),
        },
    }


def declaration(db: Session, period: str):
    """申报底稿：主表行次 + 附列资料一/二 + 附加税费。小规模附简易计税口径摘要。"""
    b = book(db, period)
    small_scale = None
    if b["taxpayer_type"] == "small_scale":
        small_scale = {
            "sales": b["total_sales"],
            "output_tax": b["output_tax"],
            "threshold": b["threshold"],
            "exempt_amount": b["exempt_amount"],
            "payable": b["payable"],
            "paid": b["paid"],
            "unpaid": b["unpaid"],
            "is_exempt": b["is_exempt"],
        }
    return {
        "period": period,
        "taxpayer_type": b["taxpayer_type"],
        "main": [{"no": no, "label": label, "value": b["lines"].get(no, 0)} for no, label in LINES],
        "sheet1": b["output_by_rate"],
        "sheet2": {
            "detail": b["input_by_rate"],
            "transfer_out": b["transfer_out"],
            "total": b["input_tax"],
        },
        "small_scale": small_scale,
        "surtax": b["surtax"],
        "summary": {k: b[k] for k in ("output_tax", "input_tax", "deductible", "payable", "closing_credit", "paid", "unpaid")},
    }


def check(db: Session, period: str):
    """申报前自检：账面与台账是否一致、有没有漏填税率的涉税行。"""
    b = book(db, period)
    issues = []
    is_small = b["taxpayer_type"] == "small_scale"

    if not is_small and abs(b["diff"]) > 0:
        issues.append(
            {
                "level": "warn",
                "msg": f"本期 2221.01 账面变动与台账应纳税额差 {b['diff']/100:,.2f} 元。"
                f"常见原因：做了「转出未交增值税」凭证（属正常），或涉税科目用错。",
            }
        )

    unmarked = b["output_by_rate"] and any(x["rate"] == 0 and x["tax"] for x in b["output_by_rate"])
    if unmarked:
        issues.append(
            {
                "level": "error",
                "msg": (
                    "有简易计税税额未标记征收率，附列资料无法分档。请到凭证里补填税率。"
                    if is_small else
                    "有销项税额未标记税率，附列资料一无法分档。请到凭证里补填税率。"
                ),
            }
        )
    if is_small:
        if b["exempt_amount"] > 0:
            issues.append({
                "level": "info",
                "msg": (
                    f"本期为小规模纳税人，简易计税销售额 {b['total_sales']/100:,.2f} 元未超过月起征点 "
                    f"{b['threshold']/100:,.2f} 元，免征增值税 {b['exempt_amount']/100:,.2f} 元。"
                    "期末结账前请生成「结转免征增值税」凭证。"
                ),
            })
        elif b["payable"] > 0:
            issues.append({
                "level": "info",
                "msg": (
                    f"本期为小规模纳税人，简易计税销售额 {b['total_sales']/100:,.2f} 元超过月起征点 "
                    f"{b['threshold']/100:,.2f} 元，应纳增值税 {b['payable']/100:,.2f} 元。"
                ),
            })
        if b["paid"] > 0:
            issues.append({"level": "info", "msg": f"本期已缴增值税 {b['paid']/100:,.2f} 元。"})
    else:
        if b["transfer_out"] > 0:
            issues.append({"level": "info", "msg": f"本期进项税额转出 {b['transfer_out']/100:,.2f} 元。"})
        if b["closing_credit"] > 0:
            issues.append({"level": "info", "msg": f"本期期末留抵 {b['closing_credit']/100:,.2f} 元，无需缴纳增值税。"})

    return {"period": period, "taxpayer_type": b["taxpayer_type"], "issues": issues,
            "balanced": True if is_small else abs(b["diff"]) == 0}


SURTAX_ITEMS = (
    ("2221.08", "城市维护建设税", "5403.01", "city_rate"),
    ("2221.09", "教育费附加", "5403.02", "education_rate"),
    ("2221.10", "地方教育附加", "5403.03", "local_education_rate"),
)


def _ratio_amount(base: int, rate: int) -> int:
    """按万分比计算金额并四舍五入到分（half-up）。"""
    if base <= 0 or rate <= 0:
        return 0
    return (base * rate + 5000) // 10000


def surtax_source_amounts(db: Session, period: str) -> list[dict]:
    """附加税可选的计税依据来源。

    首选 2221.01.05「转出未交增值税」本期借方净额。转出凭证被红冲时
    贷方会减少净额。没有转出凭证时，再展示按应交增值税台账自动测算结果。
    """
    transfer_debit = _sum_side(db, "2221.01.05", period, period, "debit")
    transfer_credit = _sum_side(db, "2221.01.05", period, period, "credit")
    transfer = max(transfer_debit - transfer_credit, 0)
    vat_payable = max(int(book(db, period)["payable"]), 0)
    return [
        {
            "value": "transfer",
            "label": "2221.01.05 转出未交增值税",
            "account_code": "2221.01.05",
            "amount": transfer,
            "available": transfer > 0,
            "description": "本期转出未交增值税借方净额",
        },
        {
            "value": "vat_book",
            "label": "应交增值税自动测算",
            "account_code": "2221.01",
            "amount": vat_payable,
            "available": vat_payable > 0,
            "description": "按销项、进项、留抵和进项转出计算",
        },
    ]


def calculate_surtax(
    base: int,
    *,
    small_micro: bool = False,
    city_rate: int = 700,
    education_rate: int = 300,
    local_education_rate: int = 200,
    reduction_rate: int = 5000,
) -> dict:
    """计算城建税、教育费附加和地方教育附加。金额单位均为分。"""
    base = max(int(base), 0)
    rates = {
        "city_rate": min(max(int(city_rate), 0), 10000),
        "education_rate": min(max(int(education_rate), 0), 10000),
        "local_education_rate": min(max(int(local_education_rate), 0), 10000),
    }
    reduce = min(max(int(reduction_rate), 0), 10000) if small_micro else 0
    items = []
    gross_total = reduction_total = net_total = 0
    for account_code, name, expense_code, rate_key in SURTAX_ITEMS:
        gross = _ratio_amount(base, rates[rate_key])
        reduction = _ratio_amount(gross, reduce)
        net = gross - reduction
        items.append(
            {
                "account_code": account_code,
                "expense_code": expense_code,
                "name": name,
                "rate": rates[rate_key],
                "gross": gross,
                "reduction": reduction,
                "net": net,
            }
        )
        gross_total += gross
        reduction_total += reduction
        net_total += net
    return {
        "base": base,
        "small_micro": bool(small_micro),
        "reduction_rate": reduce,
        "items": items,
        "gross_total": gross_total,
        "reduction_total": reduction_total,
        "net_total": net_total,
    }


def surtax_voucher_lines(db: Session, period: str) -> list[dict]:
    """生成附加税费计提分录：借 税金及附加-各税种 / 贷 应交税费-各税种。

    城建税、教育费附加、地方教育附加都以实际应纳增值税为计税依据，
    费率分别是 7%（市区）、3%、2%。小规模或优惠地区可在此调整。
    """
    b = book(db, period)
    base = b["payable"]
    if base <= 0:
        return [], 0

    expense_of = {
        "2221.08": "5403.01",
        "2221.09": "5403.02",
        "2221.10": "5403.03",
    }
    lines, total = [], 0
    for code, name, rate in SURTAX:
        amt = round(base * rate / 10000)
        if amt <= 0:
            continue
        acc = db.scalar(select(Account).where(Account.code == code))
        exp = db.scalar(select(Account).where(Account.code == expense_of.get(code, "")))
        if not acc or not exp:
            continue
        lines.append({"account_id": exp.id, "debit": amt, "credit": 0, "summary": f"计提{name}"})
        lines.append({"account_id": acc.id, "debit": 0, "credit": amt, "summary": f"计提{name}"})
        total += amt
    return lines, total
