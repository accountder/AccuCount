"""可复现的性能基准：构造合成账套并计时核心报表/概览接口。

用法（在 backend 目录执行）：

    python bench_perf.py --vouchers 20000 --repeats 3

只使用临时目录里的独立 SQLite 账套，不接触 data/cnerp.db。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from datetime import date, datetime

os.environ.setdefault("ACCUCOUNT_DATA", tempfile.mkdtemp(prefix="accucount-bench-"))

from sqlalchemy import create_engine, event, insert, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app import api as api_mod  # noqa: E402
from app import calc, partner as partner_mod, vat as vat_mod  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import Account, Partner, Voucher, VoucherLine  # noqa: E402
from app.seed import BALANCE_SHEET, PROFIT, seed  # noqa: E402
from app.util import period_add  # noqa: E402


def build_db(vouchers: int):
    path = os.path.join(tempfile.mkdtemp(prefix="accucount-benchdb-"), "bench.db")
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    seed(db)
    db.commit()
    acc = {a.code: a for a in db.scalars(select(Account)).all()}
    cust = Partner(ptype="customer", code="BENCH-C1", name="基准客户甲")
    db.add(cust)
    db.flush()
    cust_name = cust.name
    cash = acc["1002.01"].id
    ar = acc["1122"].id
    rev = acc["5001.01"].id if "5001.01" in acc else acc["5001"].id
    fee = acc["5602.03"].id
    periods = [period_add("2024-01", i) for i in range(36)]
    now = datetime.now()
    v_rows, l_rows = [], []
    seq_by_period: dict[str, int] = {}
    for i in range(vouchers):
        period = periods[i % len(periods)]
        seq_by_period[period] = seq_by_period.get(period, 0) + 1
        seq = seq_by_period[period]
        amt = 10_000 + (i * 7919) % 90_000_000  # 100.00 ~ 900,000.00 元
        v_rows.append({
            "id": i + 1, "period": period, "vdate": date(int(period[:4]), int(period[5:7]), 1 + i % 27),
            "word": "记", "seq": seq, "attachments": 0, "status": "posted", "note": "",
            "maker": "bench", "auditor": "bench", "poster": "bench", "source": "manual",
            "source_doc_type": "", "source_doc_id": 0, "created_at": now, "updated_at": now,
        })
        rid = 2 * i + 1
        if i % 3 == 0:  # 费用：借 管理费用 贷 现金
            l_rows.append({"id": rid, "voucher_id": i + 1, "line_no": 1, "summary": "费用", "account_id": fee,
                           "debit": amt // 10, "credit": 0, "aux_type": "", "aux_name": "", "qty": 0, "price": 0, "tax_rate": 0})
            l_rows.append({"id": rid + 1, "voucher_id": i + 1, "line_no": 2, "summary": "费用", "account_id": cash,
                           "debit": 0, "credit": amt // 10, "aux_type": "", "aux_name": "", "qty": 0, "price": 0, "tax_rate": 0})
        else:  # 收入：借 应收账款(客户辅助) 贷 主营业务收入
            l_rows.append({"id": rid, "voucher_id": i + 1, "line_no": 1, "summary": "销售", "account_id": ar,
                           "debit": amt, "credit": 0, "aux_type": "customer", "aux_name": cust.name, "qty": 0, "price": 0, "tax_rate": 1300})
            l_rows.append({"id": rid + 1, "voucher_id": i + 1, "line_no": 2, "summary": "销售", "account_id": rev,
                           "debit": 0, "credit": amt, "aux_type": "", "aux_name": "", "qty": 0, "price": 0, "tax_rate": 1300})
        if len(v_rows) >= 2000 or i == vouchers - 1:
            db.execute(insert(Voucher), v_rows)
            db.execute(insert(VoucherLine), l_rows)
            db.commit()
            v_rows, l_rows = [], []
    db.close()
    return engine, path, periods[-1], cust_name


def bench(fn, repeats: int = 3) -> dict:
    times = []
    result = None
    for _ in range(repeats):
        t0 = time.perf_counter()
        result = fn()
        times.append((time.perf_counter() - t0) * 1000)
    return {"ms_median": round(statistics.median(times), 3), "ms_min": round(min(times), 3),
            "ms_all": [round(x, 3) for x in times], "result": result}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vouchers", type=int, default=20000)
    ap.add_argument("--repeats", type=int, default=3)
    args = ap.parse_args()
    engine, path, period, cust_name = build_db(args.vouchers)
    Session = sessionmaker(bind=engine)
    db = Session()
    user = {"id": 1, "username": "admin", "role": "admin"}
    acc = {a.code: a for a in db.scalars(select(Account)).all()}
    out = {"vouchers": args.vouchers, "lines": args.vouchers * 2, "period": period, "db_path": path}

    cases = {
        "trial_balance": lambda: len(calc.trial_balance(db, period)["rows"]),
        "balance_sheet": lambda: calc.balance_sheet(db, period, BALANCE_SHEET)["total_assets"],
        "profit_statement": lambda: calc.profit_statement(db, period, PROFIT)["net_profit"],
        "stats": lambda: api_mod.stats(period, db, user)["total_assets"],
        "vat_book": lambda: vat_mod.book(db, period)["payable"],
        "partner_ledger": lambda: len(partner_mod.ledger(db, period)["rows"]),
        "partner_aging": lambda: len(partner_mod.aging(db, period)["rows"]),
        "ledger_1122": lambda: len(calc.ledger(db, acc["1122"].id, period, period)["lines"]),
    }
    out["benchmarks"] = {}
    for name, fn in cases.items():
        r = bench(fn, args.repeats)
        out["benchmarks"][name] = {k: v for k, v in r.items() if k != "result"}
    db.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()