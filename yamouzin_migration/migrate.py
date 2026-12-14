"""
ERPNext 이관 엔진 v1 (헤더 단일 DocType용, Supplier 기준)

배치 위치 : apps/erp_migration/erp_migration/migrate.py
매핑 위치 : apps/erp_migration/migration_config/mapping/Supplier.yaml

사전 준비 (사이트별 1회)
  bench --site SITE execute erp_migration.migrate.setup_supplier

시험 실행 (롤백됨)
  bench --site SITE execute erp_migration.migrate.run --kwargs \
    '{"mapping_file":"apps/erp_migration/migration_config/mapping/Supplier.yaml","limit":50,"dry_run":true}'

본 실행 / 대사
  bench --site SITE execute erp_migration.migrate.run       --kwargs '{"mapping_file":"..."}'
  bench --site SITE execute erp_migration.migrate.reconcile --kwargs '{"mapping_file":"..."}'

소스 접속 정보 (sites/SITE/site_config.json)
  "migration_source": {"host":"127.0.0.1","port":3306,"user":"ro_user","password":"...",
                       "database":"office","charset":"euckr"}
  뷰 대신 CSV 스테이징을 쓰려면 run(..., source_csv="staging/v_supplier.csv")
"""
import csv
import json
import os
import re
import time

import frappe
import yaml
from frappe.utils import cint, flt, get_datetime, getdate

LAYOUT_TYPES = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Heading", "Image", "Fold"}


def _blank(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


# ------------------------------------------------------------------ 설정(setup)
# 결제조건 템플릿: 매핑 value_map의 결과값과 이름이 같아야 함. 필요에 맞게 수정.
PAYMENT_TERMS = {
    "당월말":   {"due_date_based_on": "Day(s) after the end of the invoice month", "credit_days": 0},
    "익월말":   {"due_date_based_on": "Month(s) after the end of the invoice month", "credit_months": 1},
    "익익월말": {"due_date_based_on": "Month(s) after the end of the invoice month", "credit_months": 2},
    "현금":     {"due_date_based_on": "Day(s) after invoice date", "credit_days": 0},
}


def setup_supplier():
    """원본 코드 보존용 Custom Field + 결제조건 템플릿 생성 (이미 있으면 건너뜀)"""
    from frappe.custom.doctype.custom_field.custom_field import create_custom_field

    if not frappe.db.exists("Custom Field", {"dt": "Supplier", "fieldname": "custom_source_doc_no"}):
        create_custom_field("Supplier", {
            "fieldname": "custom_source_doc_no", "label": "Source Doc No",
            "fieldtype": "Data", "unique": 1, "read_only": 1, "no_copy": 1,
            "insert_after": "supplier_name",
        })
        print("Custom Field 생성: Supplier.custom_source_doc_no")

    for name, term in PAYMENT_TERMS.items():
        if frappe.db.exists("Payment Terms Template", name):
            continue
        frappe.get_doc({
            "doctype": "Payment Terms Template", "template_name": name,
            "terms": [{"invoice_portion": 100, "description": name, **term}],
        }).insert(ignore_permissions=True)
        print("Payment Terms Template 생성:", name)
    frappe.db.commit()


# ------------------------------------------------------------------ 매핑 로드/검증
def load_mapping(path):
    with open(path, encoding="utf-8") as f:
        m = yaml.safe_load(f)
    for k in ("doctype", "source", "key", "fields"):
        if k not in m:
            raise ValueError(f"매핑에 '{k}' 항목이 없습니다: {path}")
    m["fields"] = {k: (v or {}) for k, v in m["fields"].items()}
    m.setdefault("submit", False)
    return m


def key_field(m):
    """원본 키(src_key)를 보존하는 필드 = 멱등성(재실행 시 중복 방지) 기준"""
    for fname, spec in m["fields"].items():
        if spec.get("source") == m["key"]:
            return fname
    raise ValueError(f"key 컬럼 '{m['key']}'을 보존하는 필드(source: {m['key']})가 매핑에 필요합니다.")


def _value_map(spec):
    vm = spec.get("value_map")
    return {str(k): v for k, v in vm.items()} if vm is not None else None


def validate_mapping(m):
    """적재 전 매핑 점검. (errors, warnings) 반환"""
    meta = frappe.get_meta(m["doctype"])
    errors, warnings = [], []
    key_field(m)

    for fname, spec in m["fields"].items():
        df = meta.get_field(fname)
        if not df:
            errors.append(f"{fname}: DocType에 없는 fieldname (화면 라벨이 아니라 fieldname이어야 함)")
            continue
        vm = _value_map(spec)
        targets = list(vm.values()) if vm else []
        if spec.get("default") is not None:
            targets.append(spec["default"])
        for t in targets:
            if df.fieldtype == "Select" and str(t) not in (df.options or "").split("\n"):
                errors.append(f"{fname}: Select 옵션에 없는 값 '{t}' (옵션: {df.options!r})")
            if df.fieldtype == "Link" and not frappe.db.exists(df.options, t):
                errors.append(f"{fname}: {df.options} '{t}' 가 ERPNext에 없음 (사전 생성 필요)")

    mapped = set(m["fields"])
    for df in meta.fields:
        if df.reqd and df.fieldname not in mapped and not df.default and df.fieldtype not in LAYOUT_TYPES:
            warnings.append(f"필수 필드 '{df.fieldname}'({df.label})가 매핑에 없음 (컨트롤러 기본값이 없으면 실패)")
    return errors, warnings


# ------------------------------------------------------------------ 소스 읽기
def _read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [{k: (None if v == "" else v) for k, v in r.items()} for r in csv.DictReader(f)]


def _read_view(view, limit=None):
    import pymysql  # frappe 의존성에 포함

    if not re.fullmatch(r"[A-Za-z0-9_.]+", view):
        raise ValueError(f"허용되지 않는 뷰 이름: {view}")
    cfg = frappe.conf.get("migration_source")
    if not cfg:
        raise ValueError("site_config.json에 migration_source 설정이 필요합니다.")
    conn = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM {view}" + (f" LIMIT {int(limit)}" if limit else ""))
            return list(cur.fetchall())
    finally:
        conn.close()


def read_source(m, source_csv=None, limit=None):
    src = source_csv or m["source"].get("csv")
    rows = _read_csv(src) if src else _read_view(m["source"]["view"], limit)
    return rows[:limit] if limit else rows


# ------------------------------------------------------------------ 변환
def _convert(value, df, fname):
    ft = df.fieldtype
    if ft in ("Check", "Int"):
        return cint(value)
    if ft in ("Float", "Currency", "Percent"):
        return flt(value)
    if ft == "Date":
        return getdate(value)
    if ft == "Datetime":
        return get_datetime(value)
    value = str(value).strip()
    if ft == "Select" and value not in (df.options or "").split("\n"):
        raise ValueError(f"{fname}: Select 옵션에 없는 값 '{value}'")
    if ft == "Link" and not frappe.db.exists(df.options, value):
        raise ValueError(f"{fname}: {df.options} '{value}' 없음")
    return value


def build_data(m, row, meta):
    data = {}
    for fname, spec in m["fields"].items():
        df = meta.get_field(fname)
        src = spec.get("source")
        raw = row.get(src) if src else None
        if isinstance(raw, str):
            raw = raw.strip()

        if _blank(raw):
            val = spec.get("default")                # default는 이미 ERPNext 값
        else:
            vm = _value_map(spec)
            if vm is None:
                val = raw
            elif str(raw) in vm:
                val = vm[str(raw)]
            else:                                    # 미정의 코드는 조용히 넘기지 않고 오류 처리
                raise ValueError(f"{fname}: value_map에 없는 코드 '{raw}'")

        if _blank(val):
            if df.reqd:
                raise ValueError(f"{fname}: 필수값 없음 (source·default 모두 비어 있음)")
            continue
        data[fname] = _convert(val, df, fname)
    return data


# ------------------------------------------------------------------ 적재
def run(mapping_file, source_csv=None, limit=None, dry_run=False, batch_size=200):
    m = load_mapping(mapping_file)
    errors, warnings = validate_mapping(m)
    for w in warnings:
        print("[경고]", w)
    if errors:
        for e in errors:
            print("[매핑 오류]", e)
        print("매핑 오류가 있어 중단합니다. 수정 후 다시 실행하세요.")
        return {"aborted": True, "mapping_errors": errors}

    doctype, kf = m["doctype"], key_field(m)
    meta = frappe.get_meta(doctype)
    rows = read_source(m, source_csv, limit)
    stats = {"total": len(rows), "inserted": 0, "skipped": 0, "failed": 0}
    failures = []
    frappe.flags.in_import = True
    t0 = time.time()

    for i, row in enumerate(rows, 1):
        key = row.get(m["key"])
        if frappe.db.exists(doctype, {kf: key}):      # 이미 적재된 건 (재실행 안전)
            stats["skipped"] += 1
            continue
        frappe.db.savepoint("mig_row")
        try:
            data = build_data(m, row, meta)
            doc = frappe.get_doc({"doctype": doctype, **data})
            doc.insert(ignore_permissions=True)
            if m["submit"]:
                doc.submit()
            stats["inserted"] += 1
        except Exception as e:
            frappe.db.rollback(save_point="mig_row")
            stats["failed"] += 1
            failures.append({"key": key, "error": f"{type(e).__name__}: {e}", "row": {k: str(v) for k, v in row.items()}})
        if i % batch_size == 0 and not dry_run:
            frappe.db.commit()

    if dry_run:
        frappe.db.rollback()
    else:
        frappe.db.commit()
    frappe.flags.in_import = False

    stats["seconds"] = round(time.time() - t0, 1)
    stats["dry_run"] = dry_run
    print(json.dumps(stats, ensure_ascii=False))
    if failures:
        out_dir = frappe.get_site_path("private", "migration")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"errors_{doctype.replace(' ', '_')}_{time.strftime('%Y%m%d_%H%M%S')}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(failures, f, ensure_ascii=False, indent=2)
        print(f"실패 {len(failures)}건 → {path}")
        for fl in failures[:5]:
            print("  -", fl["key"], fl["error"])
    return stats


# ------------------------------------------------------------------ 대사
def reconcile(mapping_file, source_csv=None):
    """소스 키가 ERPNext에 모두 적재됐는지 비교하고 누락 키를 반환"""
    m = load_mapping(mapping_file)
    kf = key_field(m)
    keys = [r[m["key"]] for r in read_source(m, source_csv)]
    existing = set()
    for i in range(0, len(keys), 1000):
        existing |= set(frappe.get_all(m["doctype"], filters={kf: ["in", keys[i:i + 1000]]}, pluck=kf))
    missing = [k for k in keys if k not in existing]
    print(json.dumps({"source": len(keys), "in_erpnext": len(existing), "missing": len(missing)}, ensure_ascii=False))
    return missing