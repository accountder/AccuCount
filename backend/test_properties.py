"""属性测试：把修过的 Bug 与核心会计/数值底线写成可执行不变量。

使用 Hypothesis 生成随机输入，运行方式与其它后端自包含测试一致：

    python test_properties.py

不变量清单与证明/反例记录见 docs/invariants.md。
"""
from __future__ import annotations

import os
import re
import tempfile
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

os.environ.setdefault("ACCUCOUNT_DATA", tempfile.mkdtemp(prefix="accucount-properties-"))

from fastapi import HTTPException  # noqa: E402
from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402
from sqlalchemy import create_engine, delete, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import ai_service as ai_mod  # noqa: E402
from app import api as api_mod  # noqa: E402
from app import calc, inventory as inv, trade, vat  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Account, Partner, Voucher, VoucherLine  # noqa: E402
from app.seed import BALANCE_SHEET, PROFIT, TEMPLATE_REV, seed  # noqa: E402
from app.util import (  # noqa: E402
    MAX_SAFE_CENTS,
    from_cents,
    money_str,
    period_add,
    period_of,
    period_range,
    period_to_date,
    to_cents,
)

PERIOD = "2026-11"
PURE = settings(max_examples=120, deadline=None)
DB = settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def make_memory_db():
    """每次示例独立的内存账套，隔离随机测试之间的数据。"""
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    seed(db)
    db.commit()
    return db


# ------------------------------------------------------------------ 工具层：金额与期间
@given(st.integers(min_value=-10**12, max_value=10**12))
@PURE
def test_to_cents_roundtrip_and_format(cents):
    text = str(Decimal(cents) / Decimal(100))
    assert to_cents(text) == cents
    assert to_cents(Decimal(cents) / Decimal(100)) == cents
    if abs(cents) <= 10**11:  # float 只在这一范围内保证十进制最短表示可精确往返
        assert from_cents(to_cents(Decimal(cents) / Decimal(100))) == from_cents(cents)
    assert money_str(cents).replace(",", "") != ""
    assert to_cents(money_str(cents).replace(",", "")) == cents


@given(
    st.integers(min_value=0, max_value=10**6),
    st.integers(min_value=0, max_value=10**4),
)
@PURE
def test_to_cents_half_up_rounding(whole_cents, milli):
    """三位小数金额四舍五入到分：n.xxx5 与 -n.xxx5 都远离零进位。"""
    value = Decimal(whole_cents) + Decimal(milli) / Decimal(1000)
    expected = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    assert to_cents(value) == expected
    assert to_cents(-value) == -expected


@PURE
def test_to_cents_rejects_invalid_values():
    for bad in ("nan", "NaN", "Infinity", "-Infinity", "abc", "1e100", "-1e100",
                float("inf"), float("nan"), 10**30, True, False):
        try:
            to_cents(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"to_cents({bad!r}) 应抛出 ValueError")
    # 安全范围内的极值仍可正常换算
    assert abs(to_cents(MAX_SAFE_CENTS // 100)) == MAX_SAFE_CENTS


@given(
    st.integers(min_value=2000, max_value=2098),
    st.integers(min_value=1, max_value=12),
    st.integers(min_value=-120, max_value=120),
)
@PURE
def test_period_arithmetic_invariants(year, month, n):
    p = f"{year:04d}-{month:02d}"
    moved = period_add(p, n)
    assert re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", moved)
    assert period_add(moved, -n) == p
    first = period_to_date(p, end=False)
    last = period_to_date(p, end=True)
    assert first.day == 1 and period_of(first) == p
    assert period_of(last) == p
    assert last + timedelta(days=1) == period_to_date(period_add(p, 1), end=False)
    assert (last - first).days >= 27


@given(
    st.integers(min_value=2000, max_value=2080),
    st.integers(min_value=1, max_value=12),
    st.integers(min_value=0, max_value=36),
)
@PURE
def test_period_range_invariants(year, month, span):
    start = f"{year:04d}-{month:02d}"
    end = period_add(start, span)
    rng = period_range(start, end)
    assert len(rng) == span + 1
    assert rng[0] == start and rng[-1] == end
    assert all(period_add(rng[i], 1) == rng[i + 1] for i in range(len(rng) - 1))


# ------------------------------------------------------------------ 凭证校验
@given(
    st.integers(min_value=1, max_value=10**11),
    st.booleans(),
    st.integers(min_value=1, max_value=10**11),
    st.booleans(),
)
@PURE
def test_balanced_voucher_lines_accepted(total, split_debit, cut, split_credit):
    def split(flag, x):
        if not flag:
            return [total]
        x = x % (total - 1) + 1 if total > 1 else total
        return [x, total - x] if total > 1 else [total]

    dparts, cparts = split(split_debit, cut), split(split_credit, cut)
    lines = []
    for i, amt in enumerate(dparts, 1):
        lines.append({"account_id": i, "debit": amt, "credit": 0})
    for i, amt in enumerate(cparts, len(dparts) + 1):
        lines.append({"account_id": i, "debit": 0, "credit": amt})
    ok, msg = calc.validate_voucher_lines(lines)
    assert ok, msg
    # 任意改动一行金额 → 必然借贷不平
    lines[0]["debit"] += 1
    ok2, _ = calc.validate_voucher_lines(lines)
    assert not ok2


@given(st.integers(min_value=1, max_value=10**12))
@PURE
def test_negative_voucher_amounts_rejected(amount):
    """回归：旧实现允许「负借方 + 负贷方」相互抵消通过校验。"""
    for lines in (
        [{"account_id": 1, "debit": -amount, "credit": 0},
         {"account_id": 2, "debit": 0, "credit": -amount}],
        [{"account_id": 1, "debit": -amount, "credit": 0},
         {"account_id": 2, "debit": 0, "credit": amount}],
        [{"account_id": 1, "debit": amount, "credit": -amount}],
    ):
        ok, msg = calc.validate_voucher_lines(lines)
        assert not ok and "负数" in msg


@PURE
def test_zero_and_missing_fields_rejected():
    assert not calc.validate_voucher_lines([])[0]
    assert not calc.validate_voucher_lines([
        {"account_id": 1, "debit": 0, "credit": 0},
    ])[0]
    assert not calc.validate_voucher_lines([
        {"account_id": 1, "debit": 100, "credit": 0},
        {"account_id": 2, "debit": 0, "credit": 100},
    ][:1])[0]
    assert not calc.validate_voucher_lines([
        {"account_id": None, "debit": 100, "credit": 0},
        {"account_id": 2, "debit": 0, "credit": 100},
    ])[0]


# ------------------------------------------------------------------ 报表模板覆盖与会计恒等式
def test_templates_cover_every_account_once():
    """所有非损益科目都必须被资产负债表模板覆盖；损益科目必须被利润表覆盖。"""
    db = make_memory_db()
    try:
        leaves = list(db.scalars(select(Account).where(Account.is_leaf.is_(True))).all())
        bs_codes = []
        for side in ("left", "right"):
            for row in BALANCE_SHEET[side]:
                for term in row.get("terms", []):
                    bs_codes.extend(term.get("codes", []))
        pl_codes = []
        for row in PROFIT["rows"]:
            for term in row.get("terms", []):
                pl_codes.extend(term.get("codes", []))

        def covered(code, codes):
            return any(code == c or code.startswith(c + ".") for c in codes)

        missing_bs = [a.code + " " + a.name for a in leaves if a.cat != "pl" and not covered(a.code, bs_codes)]
        missing_pl = [a.code + " " + a.name for a in leaves if a.cat == "pl" and not covered(a.code, pl_codes)]
        assert not missing_bs, f"资产负债表漏列科目: {missing_bs}"
        assert not missing_pl, f"利润表漏列科目: {missing_pl}"
        assert TEMPLATE_REV >= 8
        for code in ("4101", "4301", "4401", "4403"):
            assert code in bs_codes
    finally:
        db.close()


def test_balance_sheet_cost_account_counterexample_regression():
    """回归：制造费用/研发支出等成本科目有余额时，旧模板导致资产负债表不平。"""
    db = make_memory_db()
    try:
        acc = {a.code: a for a in db.scalars(select(Account)).all()}
        cash, cost = acc["1002"], acc["4101.01"]
        v = Voucher(period=PERIOD, vdate=date(2026, 11, 10), word="记", seq=1,
                    note="制造费用归集", maker="t", status="posted", source="manual")
        db.add(v)
        db.flush()
        db.add_all([
            VoucherLine(voucher_id=v.id, line_no=1, summary="折旧", account_id=cost.id, debit=123_456, credit=0),
            VoucherLine(voucher_id=v.id, line_no=2, summary="折旧", account_id=cash.id, debit=0, credit=123_456),
        ])
        db.commit()
        bs = calc.balance_sheet(db, PERIOD, BALANCE_SHEET)
        assert bs["unclosed_profit"] == 0
        assert bs["diff_matches_unclosed_profit"], (bs["diff"], bs["unclosed_profit"])
        assert bs["balanced"]
    finally:
        db.close()


def _draw_voucher_specs(data, leaf_count):
    specs = []
    for _ in range(data.draw(st.integers(min_value=1, max_value=4))):
        total = data.draw(st.integers(min_value=1, max_value=10**9))
        split_d = data.draw(st.booleans())
        split_c = data.draw(st.booleans())
        dcut = data.draw(st.integers(min_value=1, max_value=max(total, 1)))
        ccut = data.draw(st.integers(min_value=1, max_value=max(total, 1)))
        dparts = [total] if (not split_d or total == 1) else [dcut, total - dcut]
        cparts = [total] if (not split_c or total == 1) else [ccut, total - ccut]
        dsel = [data.draw(st.integers(min_value=0, max_value=leaf_count - 1)) for _ in dparts]
        csel = [data.draw(st.integers(min_value=0, max_value=leaf_count - 1)) for _ in cparts]
        specs.append((dparts, cparts, dsel, csel))
    return specs


@given(data=st.data())
@DB
def test_random_vouchers_accounting_invariants(data):
    """任意借贷平衡凭证：余额表等式、利润表净额、资产负债表差异、期末结转一致性。"""
    db = make_memory_db()
    try:
        leaves = list(db.scalars(select(Account).where(Account.is_leaf.is_(True))).all())
        specs = _draw_voucher_specs(data, len(leaves))
        expected_profit = 0
        seq = 0
        for dparts, cparts, dsel, csel in specs:
            seq += 1
            v = Voucher(period=PERIOD, vdate=date(2026, 11, 10), word="记", seq=seq,
                        note="随机凭证", maker="t", status="posted", source="manual")
            db.add(v)
            db.flush()
            no = 0
            for amt, sel in zip(dparts, dsel):
                acc = leaves[sel]
                no += 1
                db.add(VoucherLine(voucher_id=v.id, line_no=no, summary="测试",
                                   account_id=acc.id, debit=amt, credit=0))
                # 净利 = Σ(损益类 贷方发生 - 借方发生)；与科目余额方向无关
                if acc.cat == "pl":
                    expected_profit -= amt
            for amt, sel in zip(cparts, csel):
                acc = leaves[sel]
                no += 1
                db.add(VoucherLine(voucher_id=v.id, line_no=no, summary="测试",
                                   account_id=acc.id, debit=0, credit=amt))
                if acc.cat == "pl":
                    expected_profit += amt
        db.commit()

        ps = calc.profit_statement(db, PERIOD, PROFIT)
        assert ps["net_profit"] == expected_profit

        bs = calc.balance_sheet(db, PERIOD, BALANCE_SHEET)
        assert bs["diff_matches_unclosed_profit"], (
            "BS diff != unclosed profit", bs["diff"], bs["unclosed_profit"],
            bs["unclosed_accounts"], specs,
        )
        assert bs["diff"] == bs["unclosed_profit"]
        assert bs["unclosed_profit"] == expected_profit
        assert bs["balanced"] == (expected_profit == 0)

        tb = calc.trial_balance(db, PERIOD)
        assert tb["totals"]["cur_dr"] == tb["totals"]["cur_cr"]
        assert tb["totals"]["close_dr"] == tb["totals"]["close_cr"]
        for row in tb["rows"]:
            lhs = row["open_dr"] - row["open_cr"] + row["cur_dr"] - row["cur_cr"]
            rhs = row["close_dr"] - row["close_cr"]
            assert lhs == rhs, row

        # 期末结转：行必须单边非负、借贷平衡；结转后利润表口径不变、资产负债表平衡、未结损益清零
        lines, total = calc.build_carryover(db, PERIOD)
        if lines:
            assert total == expected_profit
            assert sum(x["debit"] for x in lines) == sum(x["credit"] for x in lines)
            for x in lines:
                assert x["debit"] >= 0 and x["credit"] >= 0
                assert (x["debit"] > 0) != (x["credit"] > 0)
            seq += 1
            cv = Voucher(period=PERIOD, vdate=date(2026, 11, 30), word="记", seq=seq,
                         note="结转本期损益", maker="t", status="posted", source="carryover")
            db.add(cv)
            db.flush()
            for i, x in enumerate(lines, 1):
                db.add(VoucherLine(voucher_id=cv.id, line_no=i, summary=x["summary"],
                                   account_id=x["account_id"], debit=x["debit"], credit=x["credit"]))
            db.commit()
            assert calc.profit_statement(db, PERIOD, PROFIT)["net_profit"] == expected_profit
            bs2 = calc.balance_sheet(db, PERIOD, BALANCE_SHEET)
            assert bs2["unclosed_profit"] == 0
            assert bs2["balanced"] and bs2["diff"] == 0
            tb2 = calc.trial_balance(db, PERIOD)
            assert tb2["totals"]["cur_dr"] == tb2["totals"]["cur_cr"]
            assert tb2["totals"]["close_dr"] == tb2["totals"]["close_cr"]
    finally:
        db.close()


def test_carryover_negative_pl_balance_regression():
    """回归：收入出现借方净额（红字收入）或费用出现贷方净额时，旧结转会写出负金额行。"""
    db = make_memory_db()
    try:
        acc = {a.code: a for a in db.scalars(select(Account)).all()}
        cash, rev, exp = acc["1002"], acc["5001"], acc["5601.01"]
        # 借 5001 100 / 贷 1002 100（销售退回），费用冲回：借 1002 30 / 贷 5601.01 30
        v = Voucher(period=PERIOD, vdate=date(2026, 11, 10), word="记", seq=1,
                    note="负净额", maker="t", status="posted", source="manual")
        db.add(v)
        db.flush()
        db.add_all([
            VoucherLine(voucher_id=v.id, line_no=1, summary="退回", account_id=rev.id, debit=100, credit=0),
            VoucherLine(voucher_id=v.id, line_no=2, summary="退回", account_id=cash.id, debit=0, credit=100),
            VoucherLine(voucher_id=v.id, line_no=3, summary="冲回", account_id=cash.id, debit=30, credit=0),
            VoucherLine(voucher_id=v.id, line_no=4, summary="冲回", account_id=exp.id, debit=0, credit=30),
        ])
        db.commit()
        lines, total = calc.build_carryover(db, PERIOD)
        assert total == -70
        assert all(x["debit"] >= 0 and x["credit"] >= 0 for x in lines), lines
        assert sum(x["debit"] for x in lines) == sum(x["credit"] for x in lines)
        ok, msg = calc.validate_voucher_lines(lines)
        assert ok, msg
    finally:
        db.close()


# ------------------------------------------------------------------ 库存/购销数值契约
@given(st.decimals(min_value=Decimal("-1000000000"), max_value=Decimal("1000000000"), places=6))
@PURE
def test_to_qty_milli_valid_domain(value):
    expected = int((value * inv.QTY_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if abs(expected) > inv.MAX_QTY_MILLI:
        try:
            inv.to_qty_milli(value)
        except inv.InventoryError:
            pass
        else:
            raise AssertionError("超限数量应抛出 InventoryError")
    else:
        assert inv.to_qty_milli(value) == expected
        assert abs(inv.to_qty_milli(value)) <= inv.MAX_QTY_MILLI


@PURE
def test_to_qty_milli_extreme_inputs_never_raw_exception():
    for bad in ("1e100", "-1e100", "1e999999", "NaN", "Infinity", "-Infinity",
                "abc", "", None, "1e-100", float("inf"), float("nan")):
        try:
            result = inv.to_qty_milli(bad)
        except inv.InventoryError:
            pass
        else:
            assert isinstance(result, int) and abs(result) <= inv.MAX_QTY_MILLI
    for value in ("1e100", "1e999999"):
        try:
            inv.to_qty_milli(value)
        except inv.InventoryError:
            pass
        except Exception as e:  # pragma: no cover - 回归保护
            raise AssertionError(f"抛出了未包装的异常 {type(e).__name__}: {e}")


@given(
    st.integers(min_value=0, max_value=inv.MAX_AMOUNT_CENTS),
    st.integers(min_value=1, max_value=inv.MAX_QTY_MILLI),
)
@PURE
def test_unit_price_cents_safe(amount_cents, qty_milli):
    result = inv.unit_price_cents(amount_cents, qty_milli)
    assert 0 <= result <= inv.SQLITE_INT_MAX
    assert inv.unit_price_cents(0, qty_milli) == 0
    assert inv.unit_price_cents(amount_cents, 0) == 0
    assert inv.unit_price_cents(-amount_cents, qty_milli) == -result


@given(
    st.integers(min_value=-10**12, max_value=10**12),
    st.integers(min_value=-10**9, max_value=10**9).filter(lambda x: x != 0),
)
@PURE
def test_unit_cost_from_amount_is_rounded_or_clean_error(amount_cents, qty_milli):
    try:
        uc = inv.unit_cost_from_amount(amount_cents, qty_milli)
    except inv.InventoryError:
        assert abs(Decimal(amount_cents) * 100000 / Decimal(qty_milli)) > inv.SQLITE_INT_MAX
    else:
        assert abs(uc) <= inv.SQLITE_INT_MAX
        exact = Decimal(amount_cents) * 100000 / Decimal(qty_milli)
        assert abs(Decimal(uc) - exact) <= Decimal("0.5")
        if amount_cents == 0:
            assert uc == 0
        elif abs(amount_cents) >= abs(qty_milli):
            assert (uc > 0) == (amount_cents * qty_milli > 0)


def test_unit_cost_overflow_raises_inventory_error():
    try:
        inv.unit_cost_from_amount(10**30, 1)
    except inv.InventoryError:
        pass
    else:
        raise AssertionError("超出 64 位整数范围的单位成本应抛出 InventoryError")


@given(
    st.integers(min_value=0, max_value=trade.MAX_UNIT_PRICE_CENTS),
    st.integers(min_value=1, max_value=inv.MAX_QTY_MILLI),
)
@PURE
def test_trade_line_amount_formulas(unit_price, qty_milli):
    net = trade._line_net(unit_price, qty_milli)
    assert net == int((Decimal(unit_price) * Decimal(qty_milli) / Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    assert net >= 0
    tax = trade._line_tax(net, 1300)
    assert tax == int((Decimal(net) * Decimal(1300) / Decimal(10000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    assert tax >= 0
    # 单调性：数量增大，不含税金额不下降
    assert trade._line_net(unit_price, qty_milli + 1) >= net


@given(st.integers(min_value=-(inv.MAX_AMOUNT_CENTS + 1000), max_value=inv.MAX_AMOUNT_CENTS + 1000))
@PURE
def test_trade_check_line_amount_boundary(value):
    if abs(value) > inv.MAX_AMOUNT_CENTS:
        try:
            trade._check_line_amount(value, 1)
        except trade.TradeError:
            pass
        else:
            raise AssertionError("超限金额应抛出 TradeError")
    else:
        trade._check_line_amount(value, 1)


# ------------------------------------------------------------------ AI 红字草稿转正式凭证
@given(
    st.lists(st.integers(min_value=1, max_value=10**10), min_size=1, max_size=4),
    st.booleans(),
)
@PURE
def test_ai_red_draft_normalized_to_positive_voucher_lines(amounts, red):
    """红字草稿以负数列示是显示语义；转正式凭证时必须翻到对侧正数且仍然借贷平衡。"""
    sign = -1 if red else 1
    signed = []
    for i, amt in enumerate(amounts, 1):
        signed.append({"account_id": i, "debit": sign * amt, "credit": 0})
    total = sum(amounts)
    signed.append({"account_id": len(amounts) + 1, "debit": 0, "credit": sign * total})
    norm = ai_mod._normalize_signed_payload(signed)
    assert sum(x["debit"] for x in norm) == sum(x["credit"] for x in norm) == total
    for x in norm:
        assert x["debit"] >= 0 and x["credit"] >= 0
        assert (x["debit"] > 0) != (x["credit"] > 0)
    ok, msg = calc.validate_voucher_lines(norm)
    assert ok, msg
    # 归一化保持每行的净借方贡献 (debit - credit)
    for s, n in zip(signed, norm):
        assert s["debit"] - s["credit"] == n["debit"] - n["credit"]


# ------------------------------------------------------------------ 附加税
@given(
    st.integers(min_value=-10**6, max_value=10**12),
    st.integers(min_value=-1000, max_value=20000),
)
@PURE
def test_ratio_amount_half_up_and_nonnegative(base, rate):
    result = vat._ratio_amount(base, rate)
    if base <= 0 or rate <= 0:
        assert result == 0
    else:
        assert result == (base * rate + 5000) // 10000
        assert result >= 0


@given(
    st.integers(min_value=-10**8, max_value=10**12),
    st.booleans(),
    st.integers(min_value=-1000, max_value=20000),
    st.integers(min_value=-1000, max_value=20000),
    st.integers(min_value=-1000, max_value=20000),
    st.integers(min_value=-5000, max_value=20000),
)
@PURE
def test_calculate_surtax_invariants(base, small_micro, city, edu, local, reduction):
    result = vat.calculate_surtax(
        base, small_micro=small_micro, city_rate=city, education_rate=edu,
        local_education_rate=local, reduction_rate=reduction,
    )
    assert result["base"] == max(int(base), 0)
    assert len(result["items"]) == len(vat.SURTAX_ITEMS)
    if not small_micro:
        assert result["reduction_rate"] == 0
    assert 0 <= result["reduction_rate"] <= 10000
    for item in result["items"]:
        assert 0 <= item["rate"] <= 10000
        assert item["gross"] >= 0 and 0 <= item["reduction"] <= item["gross"]
        assert item["net"] == item["gross"] - item["reduction"]
        assert item["net"] >= 0
    assert result["gross_total"] == sum(x["gross"] for x in result["items"])
    assert result["reduction_total"] == sum(x["reduction"] for x in result["items"])
    assert result["net_total"] == sum(x["net"] for x in result["items"])
    assert 0 <= result["net_total"] <= result["gross_total"]
    if result["base"] == 0:
        assert result["gross_total"] == 0 and result["net_total"] == 0


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["2026-10", "2026-11", "2026-12"]),
            st.sampled_from(["2221.01.01", "2221.01.02", "2221.01.04", "2221.01.05", "2221.01.06"]),
            st.integers(min_value=0, max_value=10**7),
            st.integers(min_value=0, max_value=10**7),
            st.sampled_from(["draft", "audited", "posted", "void"]),
        ),
        max_size=15,
    )
)
@DB
def test_vat_cum_net_pair_matches_naive_oracle(records):
    db = make_memory_db()
    try:
        code_to_id = {a.code: a.id for a in db.scalars(select(Account)).all()}
        skip = {"2221.01.05", "2221.01.06"}
        ids = {
            code_to_id[c] for c in code_to_id
            if (c == "2221.01" or c.startswith("2221.01.")) and c not in skip
        }
        for i, (period, code, debit, credit, status) in enumerate(records):
            v = Voucher(period=period, vdate=period_to_date(period), word="记", seq=i + 1, status=status)
            v.lines.append(VoucherLine(line_no=1, account_id=code_to_id[code], debit=debit, credit=credit))
            db.add(v)
        db.commit()
        prev, cur = vat._cum_net_pair(db, "2026-11", "2026-12", ids)
        booked = {"audited", "posted"}
        exp_prev = sum((c - d) for p, code, d, c, st_ in records
                       if st_ in booked and code not in skip and code in code_to_id and p <= "2026-11")
        exp_cur = sum((c - d) for p, code, d, c, st_ in records
                      if st_ in booked and code not in skip and code in code_to_id and p <= "2026-12")
        assert (prev, cur) == (exp_prev, exp_cur)
    finally:
        db.close()


# ------------------------------------------------------------------ 往来单位编码唯一性
def _protocol_db():
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng)()
    return db


def _clear_partners(db):
    db.execute(delete(Partner))
    db.commit()


def test_partner_code_case_insensitive_regression():
    """回归：忽略大小写（含非 ASCII 字母）与首尾空格，跨客户/供应商。"""
    db = _protocol_db()
    try:
        _clear_partners(db)
        p = Partner(ptype="customer", code="  AbC-001  ", name="测试客户")
        db.add(p)
        db.commit()
        for variant in ("abc-001", "ABC-001", "  aBc-001  "):
            assert api_mod._partner_code_owner(db, variant) is p

        _clear_partners(db)
        p2 = Partner(ptype="supplier", code="Ä001", name="测试供应商")
        db.add(p2)
        db.commit()
        for variant in ("ä001", "Ä001", " ä001 "):
            owner = api_mod._partner_code_owner(db, variant)
            assert owner is not None and owner.id == p2.id, variant
        assert api_mod._partner_code_owner(db, "ä001", exclude_id=p2.id) is None
    finally:
        db.close()


@given(
    st.lists(
        st.text(
            alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Lo", "Nd")),
            min_size=1, max_size=8,
        ),
        min_size=1, max_size=6,
    ),
    st.text(
        alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Lo", "Nd", "Zs")),
        min_size=0, max_size=8,
    ),
)
@DB
def test_partner_code_owner_matches_casefold_oracle(codes, query):
    db = _protocol_db()
    try:
        _clear_partners(db)
        seen = set()
        inserted = []
        for i, code in enumerate(codes):
            key = code.strip().casefold()
            if not key or key in seen:
                continue
            seen.add(key)
            p = Partner(ptype="customer" if i % 2 == 0 else "supplier",
                        code=f"  {code}  ", name=f"单位{i}")
            db.add(p)
            inserted.append(p)
        db.commit()
        target = query.strip().casefold()
        expected = next((p for p in inserted if (p.code or "").strip().casefold() == target), None)
        got = api_mod._partner_code_owner(db, query)
        assert (got.id if got else None) == (expected.id if expected else None), (codes, query)
        if expected is not None:
            assert api_mod._partner_code_owner(db, query, exclude_id=expected.id) is None
    finally:
        db.close()


def test_partner_duplicate_validation_and_generation():
    db = _protocol_db()
    try:
        _clear_partners(db)
        db.add(Partner(ptype="customer", code="Z999", name="客户A"))
        db.add(Partner(ptype="customer", code="CU00001", name="客户B"))
        db.commit()
        # 重复编码/名称被拦截
        try:
            api_mod._validate_partner_duplicates(db, ptype="supplier", name="新名字", code=" z999 ")
        except HTTPException as e:
            assert e.status_code == 400 and "已存在" in e.detail
        else:
            raise AssertionError("跨类型重复编码应被拒绝")
        try:
            api_mod._validate_partner_duplicates(db, ptype="customer", name=" 客户A ", code="NEW001")
        except HTTPException as e:
            assert e.status_code == 400
        else:
            raise AssertionError("同类型重复名称应被拒绝")
        api_mod._validate_partner_duplicates(db, ptype="supplier", name="客户A", code="NEW001")
        # 自动生成编码不得与已有编码冲突
        for _ in range(20):
            generated = api_mod._generate_partner_code(db, "customer")
            assert re.fullmatch(r"CU\d{5}", generated)
            assert api_mod._partner_code_owner(db, generated) is None
    finally:
        db.close()


def test_no_route_shadowed_by_dynamic_segment():
    """任何静态路由都不能被先声明的同方法动态路由抢先匹配。

    真实反例：DELETE /api/partners/settle 曾排在 DELETE /api/partners/{pid} 之后，
    被当作 pid="settle" 去解析整数，导致「清空自动核销记录」永远返回 422。
    """
    seen: list[tuple[str, set[str], re.Pattern[str]]] = []
    for route in api_mod.router.routes:
        path = getattr(route, "path", "")
        methods = set(getattr(route, "methods", None) or set())
        if not path or not methods or "{" in path:
            seen.append((path, methods, route.path_regex))
            continue
        for prev_path, prev_methods, prev_regex in seen:
            if "{" not in prev_path:
                continue
            shared = methods & prev_methods
            if shared and prev_regex.match(path):
                raise AssertionError(
                    f"静态路由 {sorted(shared)} {path} 被更早的动态路由 {prev_path} 遮挡"
                )
        seen.append((path, methods, route.path_regex))


def run_all():
    tests = [
        test_to_cents_roundtrip_and_format,
        test_to_cents_half_up_rounding,
        test_to_cents_rejects_invalid_values,
        test_period_arithmetic_invariants,
        test_period_range_invariants,
        test_balanced_voucher_lines_accepted,
        test_negative_voucher_amounts_rejected,
        test_zero_and_missing_fields_rejected,
        test_templates_cover_every_account_once,
        test_balance_sheet_cost_account_counterexample_regression,
        test_random_vouchers_accounting_invariants,
        test_carryover_negative_pl_balance_regression,
        test_to_qty_milli_valid_domain,
        test_to_qty_milli_extreme_inputs_never_raw_exception,
        test_unit_price_cents_safe,
        test_unit_cost_from_amount_is_rounded_or_clean_error,
        test_unit_cost_overflow_raises_inventory_error,
        test_trade_line_amount_formulas,
        test_trade_check_line_amount_boundary,
        test_ai_red_draft_normalized_to_positive_voucher_lines,
        test_ratio_amount_half_up_and_nonnegative,
        test_calculate_surtax_invariants,
        test_vat_cum_net_pair_matches_naive_oracle,
        test_partner_code_case_insensitive_regression,
        test_partner_code_owner_matches_casefold_oracle,
        test_partner_duplicate_validation_and_generation,
        test_no_route_shadowed_by_dynamic_segment,
    ]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"\nALL {len(tests)} PROPERTY TESTS PASSED")


if __name__ == "__main__":
    run_all()