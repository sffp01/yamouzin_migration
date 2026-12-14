
# yamouzin_migration/migration/migration_loader.py

import csv
import json
import os
import traceback
from collections import defaultdict

import frappe
import yaml


# ---------------------------------------------------------
# 경로
# ---------------------------------------------------------

def migration_path(*parts):
    return frappe.get_site_path("private", "files", "migration", *parts)


def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------
# CSV
# ---------------------------------------------------------

def read_csv(path):
    if not os.path.exists(path):
        frappe.throw(f"CSV 파일이 없습니다: {path}")

    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)

        if not reader.fieldnames:
            frappe.throw(f"CSV 헤더가 없습니다: {path}")

        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            frappe.throw(f"CSV 헤더가 중복되었습니다: {path}")

        return list(reader)


# ---------------------------------------------------------
# 값 변환
# ---------------------------------------------------------

def convert_value(value, field):
    if value is None:
        return None

    value = str(value).strip()

    if value == "":
        return None

    fieldtype = field.get("fieldtype")

    if fieldtype == "Check":
        normalized = value.lower()

        if normalized in ("1", "true", "yes", "y"):
            return 1

        if normalized in ("0", "false", "no", "n"):
            return 0

        frappe.throw(f"잘못된 Check 값: {value}")

    if fieldtype in ("Int",):
        try:
            return int(value)
        except ValueError:
            frappe.throw(f"정수 변환 실패: {value}")

    if fieldtype in ("Float", "Currency", "Percent"):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            frappe.throw(f"숫자 변환 실패: {value}")

    # Date, Datetime, Time은 Frappe에 문자열 전달.
    # Frappe의 필드 검증에서 형식을 확인한다.
    return value


# ---------------------------------------------------------
# Link Resolver
# ---------------------------------------------------------

def resolve_link(value, config):
    """
    YAML 예시:

    supplier_group:
      source: supplier_group_code
      link:
        doctype: Supplier Group
        lookup_field: legacy_code
    """

    if value is None:
        return None

    link_config = config.get("link")

    if not link_config:
        return value

    target_doctype = link_config["doctype"]
    lookup_field = link_config.get("lookup_field", "name")

    if lookup_field == "name":
        exists = frappe.db.exists(
            target_doctype,
            value
        )

        if not exists:
            frappe.throw(
                f"Link 대상 없음: {target_doctype} / {value}"
            )

        return value

    if not frappe.get_meta(target_doctype).has_field(lookup_field):
        frappe.throw(
            f"{target_doctype}에 필드가 없습니다: {lookup_field}"
        )

    target_name = frappe.db.get_value(
        target_doctype,
        {lookup_field: value},
        "name",
    )

    if not target_name:
        frappe.throw(
            f"Link 매핑 실패: {target_doctype} / "
            f"{lookup_field}={value}"
        )

    return target_name


# ---------------------------------------------------------
# 스키마 검증
# ---------------------------------------------------------

def load_schema(doctype):
    path = migration_path(
        "schemas",
        f"{frappe.scrub(doctype)}.json",
    )

    if not os.path.exists(path):
        frappe.throw(f"Schema 파일이 없습니다: {path}")

    schema = load_json(path)

    if schema.get("doctype") != doctype:
        frappe.throw("Schema DocType이 일치하지 않습니다.")

    return schema


def validate_mapping(schema, mapping):
    if schema.get("doctype") != mapping.get("doctype"):
        frappe.throw("Schema와 Mapping의 DocType이 다릅니다.")

    meta = frappe.get_meta(mapping["doctype"])

    for fieldname, config in mapping.get("fields", {}).items():

        if not meta.has_field(fieldname):
            frappe.throw(
                f"대상 DocType에 필드가 없습니다: {fieldname}"
            )

        if isinstance(config, dict):
            if config.get("status") in ("review", "missing"):
                frappe.throw(
                    f"확정되지 않은 매핑입니다: {fieldname}"
                )

    # 실제 현재 사이트 메타데이터와 추출 Schema가
    # 달라졌을 수 있으므로 필드 존재 여부를 재확인한다.


# ---------------------------------------------------------
# 필드 매핑
# ---------------------------------------------------------

def map_fields(row, mapping, schema):
    schema_fields = {
        field["fieldname"]: field
        for field in schema.get("fields", [])
        if field.get("fieldname")
    }

    result = {}

    for target_field, config in mapping.get("fields", {}).items():

        if not isinstance(config, dict):
            frappe.throw(
                f"잘못된 매핑 설정: {target_field}"
            )

        status = config.get("status")

        if status in ("review", "missing"):
            frappe.throw(
                f"검토가 필요한 필드입니다: {target_field}"
            )

        if target_field not in schema_fields:
            frappe.throw(
                f"Schema에 필드가 없습니다: {target_field}"
            )

        source_field = config.get("source")

        if source_field:
            value = row.get(source_field)
        else:
            value = None

        if value is None or str(value).strip() == "":
            value = config.get("default")

        field = schema_fields[target_field]

        value = convert_value(value, field)

        if field.get("fieldtype") in ("Link", "Dynamic Link"):
            value = resolve_link(value, config)

        if value is not None:
            result[target_field] = value

    return result


# ---------------------------------------------------------
# Child Table
# ---------------------------------------------------------

def load_child_rows(parent_row, parent_mapping):
    children = {}

    for fieldname, config in parent_mapping.get("children", {}).items():

        if config.get("status") == "needs_configuration":
            frappe.throw(
                f"Child Table 설정이 필요합니다: {fieldname}"
            )

        filename = config.get("file")

        if not filename:
            continue

        child_rows = read_csv(
            migration_path("data", filename)
        )

        parent_key = config.get("parent_key")
        source_key = parent_mapping["source_key"]
        parent_value = parent_row.get(source_key)

        matched = [
            row for row in child_rows
            if row.get(parent_key) == parent_value
        ]

        child_doctype = config.get("child_doctype")

        if not child_doctype:
            frappe.throw(
                f"Child DocType이 없습니다: {fieldname}"
            )

        child_schema = load_schema(child_doctype)

        mapped_rows = []

        for child_row in matched:
            mapped_rows.append(
                map_fields(
                    child_row,
                    {"fields": config.get("fields", {})},
                    child_schema,
                )
            )

        children[fieldname] = mapped_rows

    return children


# ---------------------------------------------------------
# 중복 확인
# ---------------------------------------------------------

def find_existing(
    doctype,
    source_key,
    legacy_id_field="legacy_id",
    legacy_source_field=None,
    source_system=None,
):
    meta = frappe.get_meta(doctype)

    if not meta.has_field(legacy_id_field):
        frappe.throw(
            f"{doctype}에 중복 방지 필드가 없습니다: "
            f"{legacy_id_field}"
        )

    filters = {
        legacy_id_field: source_key
    }

    if legacy_source_field and source_system:
        if not meta.has_field(legacy_source_field):
            frappe.throw(
                f"{doctype}에 필드가 없습니다: "
                f"{legacy_source_field}"
            )

        filters[legacy_source_field] = source_system

    return frappe.db.get_value(
        doctype,
        filters,
        "name",
    )


# ---------------------------------------------------------
# 문서 생성
# ---------------------------------------------------------

def build_document(
    doctype,
    row,
    mapping,
    schema,
):
    doc = frappe.new_doc(doctype)

    values = map_fields(row, mapping, schema)

    for fieldname, value in values.items():
        doc.set(fieldname, value)

    # Child Table 연결
    child_data = load_child_rows(row, mapping)

    for fieldname, rows in child_data.items():
        doc.set(fieldname, [])

        for child_row in rows:
            doc.append(fieldname, child_row)

    return doc


# ---------------------------------------------------------
# 단일 문서 이관
# ---------------------------------------------------------

def migrate_one(
    doctype,
    row,
    mapping,
    schema,
    dry_run=False,
):
    source_key_field = mapping["source_key"]
    source_key = row.get(source_key_field)

    if source_key is None or str(source_key).strip() == "":
        frappe.throw(
            f"원본 식별자가 없습니다: {source_key_field}"
        )

    source_key = str(source_key).strip()

    options = mapping.get("options", {})

    legacy_id_field = options.get(
        "legacy_id_field",
        "legacy_id",
    )

    legacy_source_field = options.get(
        "legacy_source_field"
    )

    source_system = options.get("source_system")

    existing = find_existing(
        doctype,
        source_key,
        legacy_id_field,
        legacy_source_field,
        source_system,
    )

    if existing:
        if not options.get("update_existing", False):
            return {
                "status": "skipped",
                "source_key": source_key,
                "target_name": existing,
            }

        doc = frappe.get_doc(doctype, existing)

        values = map_fields(row, mapping, schema)

        for fieldname, value in values.items():
            doc.set(fieldname, value)

        for fieldname, rows in load_child_rows(row, mapping).items():
            doc.set(fieldname, [])

            for child_row in rows:
                doc.append(fieldname, child_row)

    else:
        doc = build_document(
            doctype,
            row,
            mapping,
            schema,
        )

        doc.set(legacy_id_field, source_key)

        if legacy_source_field and source_system:
            doc.set(legacy_source_field, source_system)

    if dry_run:
        # insert/save를 실행하지 않는다.
        # 필드값 구성 및 기본 validate 메서드만 실행한다.
        doc.run_method("validate")

        return {
            "status": "validated",
            "source_key": source_key,
        }

    ignore_permissions = options.get(
        "ignore_permissions",
        True,
    )

    if existing:
        doc.save(
            ignore_permissions=ignore_permissions
        )
    else:
        doc.insert(
            ignore_permissions=ignore_permissions
        )

    if options.get("submit", False):
        if doc.meta.is_submittable and doc.docstatus == 0:
            doc.submit()

    return {
        "status": "success",
        "source_key": source_key,
        "target_name": doc.name,
    }


# ---------------------------------------------------------
# 전체 실행
# ---------------------------------------------------------

def run(
    doctype,
    csv_file=None,
    dry_run=False,
    commit_every=1,
):
    mapping_path = migration_path(
        "mappings",
        f"{frappe.scrub(doctype)}.yaml",
    )

    if not os.path.exists(mapping_path):
        frappe.throw(
            f"Mapping 파일이 없습니다: {mapping_path}"
        )

    mapping = load_yaml(mapping_path)

    if mapping.get("doctype") != doctype:
        frappe.throw("Mapping DocType이 일치하지 않습니다.")

    schema = load_schema(doctype)

    validate_mapping(schema, mapping)

    if csv_file is None:
        csv_file = mapping.get("source_file")

    if not csv_file:
        frappe.throw("CSV 파일명이 지정되지 않았습니다.")

    csv_path = migration_path("data", csv_file)
    rows = read_csv(csv_path)

    results = {
        "doctype": doctype,
        "total": len(rows),
        "success": 0,
        "skipped": 0,
        "validated": 0,
        "failed": 0,
        "errors": [],
    }

    for index, row in enumerate(rows, start=1):

        savepoint = f"migration_row_{index}"

        try:
            frappe.db.savepoint(savepoint)

            result = migrate_one(
                doctype,
                row,
                mapping,
                schema,
                dry_run=dry_run,
            )

            results[result["status"]] += 1

            if (
                not dry_run
                and commit_every > 0
                and index % commit_every == 0
            ):
                frappe.db.commit()

        except Exception as e:
            frappe.db.rollback(save_point=savepoint)

            results["failed"] += 1

            results["errors"].append({
                "row": index,
                "source_key": row.get(
                    mapping.get("source_key")
                ),
                "error": str(e),
                "traceback": traceback.format_exc(),
            })

    if not dry_run:
        frappe.db.commit()
    else:
        frappe.db.rollback()

    # 실행 결과 로그
    log_dir = migration_path("logs")
    os.makedirs(log_dir, exist_ok=True)

    log_file = os.path.join(
        log_dir,
        f"{frappe.scrub(doctype)}_result.json",
    )

    with open(log_file, "w", encoding="utf-8") as f:
        json.dump(
            results,
            f,
            ensure_ascii=False,
            indent=2,
        )

    return results
