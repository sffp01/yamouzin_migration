
import csv
import difflib
import json
import os
import re
from collections import defaultdict

import frappe
import yaml


# =========================================================
# 설정
# =========================================================

LAYOUT_TYPES = {
    "Section Break",
    "Column Break",
    "Tab Break",
    "HTML",
    "Heading",
    "Fold",
    "Button",
}

SYSTEM_FIELDS = {
    "name",
    "owner",
    "creation",
    "modified",
    "modified_by",
    "docstatus",
    "idx",
    "_user_tags",
    "_comments",
    "_assign",
    "_liked_by",
}

# ERPNext 자체 처리에 맡길 필드
# 단, 대상 스키마에 기본값이 있으면 default 상태로 처리
SYSTEM_MANAGED_FIELDS = {
    "naming_series",
}

# 별칭 사전: 대상 필드명 기준
ALIASES = {
    "supplier_name": [
        "vendor_name",
        "supplier",
        "거래처명",
        "공급업체명",
    ],
    "customer_name": [
        "client_name",
        "buyer_name",
        "고객명",
    ],
    "tax_id": [
        "business_number",
        "business_registration_number",
        "사업자번호",
        "사업자등록번호",
    ],
    "mobile_no": [
        "mobile",
        "cell_phone",
        "휴대전화",
    ],
    "phone": [
        "telephone",
        "tel",
        "전화번호",
    ],
    "item_code": [
        "product_code",
        "품목코드",
        "상품코드",
    ],
    "item_name": [
        "product_name",
        "품목명",
        "상품명",
    ],
}

# 자동 매핑을 허용할 타입 관계
# 타입 추정은 CSV 샘플 기반이므로 참고용으로만 사용
TYPE_COMPATIBILITY = {
    "Unknown": {
        "Data", "Small Text", "Text", "Long Text",
        "Link", "Dynamic Link", "Select",
        "Int", "Float", "Currency", "Percent",
        "Check", "Date", "Datetime", "Time",
        "Code", "Password", "Attach", "Attach Image",
    },
    "Boolean": {"Check", "Int", "Data"},
    "Integer": {
        "Int", "Float", "Currency", "Percent",
        "Check", "Data", "Small Text",
    },
    "Number": {
        "Int", "Float", "Currency", "Percent",
        "Data", "Small Text",
    },
    "Text": {
        "Data", "Small Text", "Text", "Long Text",
        "Link", "Dynamic Link", "Select",
        "Password", "Code", "Attach", "Attach Image",
        "Date", "Datetime", "Time",
    },
}


# =========================================================
# 경로
# =========================================================

def get_migration_path(*parts):
    return frappe.get_site_path(
        "private",
        "files",
        "migration",
        *parts,
    )


def get_schema_path(doctype):
    return get_migration_path(
        "schemas",
        f"{frappe.scrub(doctype)}.json",
    )


def get_mapping_path(doctype):
    return get_migration_path(
        "mappings",
        f"{frappe.scrub(doctype)}.yaml",
    )


# =========================================================
# 문자열 정규화
# =========================================================

def normalize(value):
    if value is None:
        return ""

    value = str(value).strip().lower()
    return re.sub(r"[\s\-_./]+", "", value)


def normalize_aliases(aliases=None):
    source = aliases if aliases is not None else ALIASES

    return {
        normalize(target): [
            normalize(value)
            for value in values
        ]
        for target, values in source.items()
    }


# =========================================================
# 스키마 및 CSV
# =========================================================

def load_schema(doctype):
    path = get_schema_path(doctype)

    if not os.path.exists(path):
        frappe.throw(f"DocType Schema 파일이 없습니다: {path}")

    with open(path, "r", encoding="utf-8") as f:
        schema = json.load(f)

    if not isinstance(schema, dict):
        frappe.throw("Schema JSON 형식이 올바르지 않습니다.")

    if schema.get("doctype") != doctype:
        frappe.throw(
            f"Schema DocType 불일치: "
            f"요청={doctype}, 파일={schema.get('doctype')}"
        )

    return schema


def load_csv(csv_path, sample_size=100):
    if not os.path.exists(csv_path):
        frappe.throw(f"CSV 파일이 없습니다: {csv_path}")

    with open(
        csv_path,
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []

        if not headers:
            frappe.throw("CSV 헤더가 없습니다.")

        if len(headers) != len(set(headers)):
            duplicates = [
                h for h in headers
                if headers.count(h) > 1
            ]
            frappe.throw(
                f"CSV 헤더가 중복되었습니다: "
                f"{sorted(set(duplicates))}"
            )

        samples = []

        for index, row in enumerate(reader):
            if index >= sample_size:
                break
            samples.append(row)

    return headers, samples


# =========================================================
# CSV 데이터 타입 추정
# =========================================================

def infer_source_type(values):
    values = [
        str(value).strip()
        for value in values
        if value is not None and str(value).strip() != ""
    ]

    if not values:
        return "Unknown"

    if all(
        value.lower() in ("0", "1", "true", "false")
        for value in values
    ):
        return "Boolean"

    try:
        for value in values:
            int(value)
        return "Integer"
    except ValueError:
        pass

    try:
        for value in values:
            float(value.replace(",", ""))
        return "Number"
    except ValueError:
        pass

    return "Text"


def is_type_compatible(source_type, target_type):
    return target_type in TYPE_COMPATIBILITY.get(
        source_type,
        set(),
    )


# =========================================================
# 대상 필드 분류
# =========================================================

def get_target_fields(schema):
    normal_fields = []
    table_fields = []

    for field in schema.get("fields", []):
        fieldname = field.get("fieldname")
        fieldtype = field.get("fieldtype")

        if not fieldname:
            continue

        if fieldname in SYSTEM_FIELDS:
            continue

        if fieldtype in LAYOUT_TYPES:
            continue

        if field.get("is_virtual"):
            continue

        if fieldtype in ("Table", "Table MultiSelect"):
            table_fields.append(field)
            continue

        normal_fields.append(field)

    return normal_fields, table_fields


# =========================================================
# 필드 자동 분류
# =========================================================

def classify_field(field):
    """
    CSV 매핑보다 먼저 ERPNext 필드 자체의 성격을 판단한다.

    반환:
        default: DocType 기본값 사용
        skip: 이관하지 않음
        None: CSV 매핑 대상
    """

    fieldname = field.get("fieldname")
    fieldtype = field.get("fieldtype")

    # ERPNext가 자체적으로 번호를 관리하는 필드
    if fieldname in SYSTEM_MANAGED_FIELDS:
        if field.get("default") not in (None, ""):
            return {
                "status": "default",
                "source": None,
                "default": field.get("default"),
                "reason": "ERPNext DocType 기본값 사용",
            }

        return {
            "status": "skip",
            "source": None,
            "reason": "ERPNext 자체 관리 필드",
        }

    # 읽기 전용 필드는 원본에서 매핑하지 않는다.
    if field.get("read_only"):
        return {
            "status": "skip",
            "source": None,
            "reason": "읽기 전용 필드",
        }

    # 기본값이 존재하는 필드
    if field.get("default") not in (None, ""):
        return {
            "status": "default",
            "source": None,
            "default": field.get("default"),
            "reason": "DocType 기본값 사용",
        }

    return None


# =========================================================
# 매핑 후보 계산
# =========================================================

def calculate_match(
    source,
    target_field,
    source_samples,
    aliases,
):
    target = target_field.get("fieldname", "")
    label = target_field.get("label", "")

    source_norm = normalize(source)
    target_norm = normalize(target)
    label_norm = normalize(label)

    source_type = infer_source_type([
        row.get(source)
        for row in source_samples
    ])

    target_type = target_field.get("fieldtype", "")

    compatible = is_type_compatible(
        source_type,
        target_type,
    )

    if not compatible:
        return {
            "score": 0,
            "status": "incompatible",
            "reason": "데이터 타입 호환성 확인 필요",
            "source_type": source_type,
            "target_type": target_type,
        }

    # 정확한 필드명 일치
    if source_norm == target_norm:
        return {
            "score": 100,
            "status": "auto",
            "reason": "필드명 완전 일치",
            "source_type": source_type,
            "target_type": target_type,
        }

    # 별칭 일치
    if source_norm in aliases.get(target_norm, []):
        return {
            "score": 95,
            "status": "review",
            "reason": "등록된 별칭과 일치",
            "source_type": source_type,
            "target_type": target_type,
        }

    # Label 일치
    if label_norm and source_norm == label_norm:
        return {
            "score": 90,
            "status": "review",
            "reason": "대상 필드 Label과 일치",
            "source_type": source_type,
            "target_type": target_type,
        }

    # 유사도 후보
    similarity = difflib.SequenceMatcher(
        None,
        source_norm,
        target_norm,
    ).ratio()

    score = round(similarity * 100)

    if score >= 75:
        return {
            "score": score,
            "status": "review",
            "reason": "필드명 유사도 기반 후보",
            "source_type": source_type,
            "target_type": target_type,
        }

    return {
        "score": score,
        "status": "unmatched",
        "reason": "일치 기준 미달",
        "source_type": source_type,
        "target_type": target_type,
    }


def find_candidates(
    target_field,
    csv_headers,
    source_samples,
    aliases,
    excluded_sources=None,
):
    excluded_sources = set(excluded_sources or [])
    candidates = []

    for source in csv_headers:
        if source in excluded_sources:
            continue

        match = calculate_match(
            source,
            target_field,
            source_samples,
            aliases,
        )

        if match["status"] in ("auto", "review"):
            candidates.append({
                "source": source,
                **match,
            })

    return sorted(
        candidates,
        key=lambda item: item["score"],
        reverse=True,
    )


# =========================================================
# 전체 매핑 생성
# =========================================================

def generate_mapping(
    doctype,
    csv_path,
    source_key=None,
    aliases=None,
    output_path=None,
):
    schema = load_schema(doctype)

    csv_headers, source_samples = load_csv(csv_path)

    aliases = normalize_aliases(aliases)

    target_fields, table_fields = get_target_fields(schema)

    result_fields = {}
    used_sources = defaultdict(list)

    review_required = []
    missing_required = []
    unmapped_source = []

    excluded_sources = set()

    # 원본 식별자는 일반 필드 자동 매핑에서 제외
    if source_key:
        excluded_sources.add(source_key)

        if source_key not in csv_headers:
            frappe.throw(
                f"source_key 컬럼이 CSV에 없습니다: {source_key}"
            )

    # -----------------------------------------------------
    # 일반 필드 매핑
    # -----------------------------------------------------

    for target_field in target_fields:
        target_name = target_field["fieldname"]

        # 1. ERPNext 기본값 / 시스템 관리 필드 분류
        classification = classify_field(target_field)

        if classification:
            result_fields[target_name] = classification
            continue

        # 2. CSV 매핑 후보 검색
        candidates = find_candidates(
            target_field=target_field,
            csv_headers=csv_headers,
            source_samples=source_samples,
            aliases=aliases,
            excluded_sources=excluded_sources,
        )

        exact_candidates = [
            item for item in candidates
            if item["status"] == "auto"
        ]

        selected = None

        if len(exact_candidates) == 1:
            selected = exact_candidates[0]

        elif len(exact_candidates) > 1:
            review_required.append({
                "target": target_name,
                "reason": "정확히 일치하는 후보가 여러 개 존재함",
                "candidates": exact_candidates,
            })

        elif candidates:
            review_required.append({
                "target": target_name,
                "reason": "자동 확정할 수 없는 후보",
                "candidates": candidates,
            })

        # 3. 매핑 결과 생성
        if selected:
            source_name = selected["source"]

            # 이미 다른 대상 필드에서 사용한 원본 컬럼인지 검사
            if used_sources[source_name]:
                result_fields[target_name] = {
                    "source": None,
                    "status": "review",
                    "reason": "동일 원본 컬럼 중복 매핑 검토 필요",
                }

                review_required.append({
                    "target": target_name,
                    "source": source_name,
                    "reason": "원본 컬럼이 다른 대상 필드에 이미 사용됨",
                })

            else:
                used_sources[source_name].append(target_name)

                result_fields[target_name] = {
                    "source": source_name,
                    "status": "auto",
                    "score": selected["score"],
                    "source_type": selected["source_type"],
                    "target_type": selected["target_type"],
                    "reason": selected["reason"],
                }

        elif candidates:
            best = candidates[0]

            result_fields[target_name] = {
                "source": best["source"],
                "status": "review",
                "score": best["score"],
                "reason": best["reason"],
                "source_type": best["source_type"],
                "target_type": best["target_type"],
            }

        else:
            # 필수 필드가 아니면 이관하지 않는 것으로 분류
            if target_field.get("reqd"):
                result_fields[target_name] = {
                    "source": None,
                    "status": "missing",
                    "reason": "필수 필드에 매핑 후보와 기본값이 없음",
                }
                missing_required.append(target_name)

            else:
                result_fields[target_name] = {
                    "source": None,
                    "status": "skip",
                    "reason": "선택 필드이며 매핑 후보가 없음",
                }

    # -----------------------------------------------------
    # 매핑되지 않은 CSV 컬럼
    # -----------------------------------------------------

    mapped_or_review_sources = set(used_sources.keys())

    for field_config in result_fields.values():
        source = field_config.get("source")
        if source:
            mapped_or_review_sources.add(source)

    for source in csv_headers:
        if source in excluded_sources:
            continue

        if source not in mapped_or_review_sources:
            unmapped_source.append(source)

    # -----------------------------------------------------
    # Child Table 처리
    # -----------------------------------------------------

    children = {}

    for field in table_fields:
        fieldname = field["fieldname"]

        children[fieldname] = {
            "child_doctype": field.get("options"),
            "fieldtype": field.get("fieldtype"),
            "status": "needs_configuration",
            "file": None,
            "parent_key": source_key,
            "fields": {},
            "note": (
                "Child DocType 스키마 및 별도 CSV를 지정한 후 "
                "개별 필드 매핑을 설정해야 합니다."
            ),
        }

    # -----------------------------------------------------
    # 결과 구성
    # -----------------------------------------------------

    mapping = {
        "doctype": doctype,
        "schema_version": schema.get("schema_version"),
        "source_file": os.path.basename(csv_path),
        "source_key": source_key,
        "fields": result_fields,
        "children": children,
        "review_required": review_required,
        "missing_required": missing_required,
        "unmapped_source": unmapped_source,
        "options": {
            "submit": False,
            "ignore_permissions": True,
            "update_existing": False,
        },
    }

    # -----------------------------------------------------
    # YAML 저장
    # -----------------------------------------------------

    if output_path is None:
        output_path = get_mapping_path(doctype)

    os.makedirs(
        os.path.dirname(output_path),
        exist_ok=True,
    )

    with open(
        output_path,
        "w",
        encoding="utf-8",
    ) as f:
        yaml.safe_dump(
            mapping,
            f,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )

    # -----------------------------------------------------
    # 결과 통계
    # -----------------------------------------------------

    status_counts = defaultdict(int)

    for config in result_fields.values():
        status_counts[config["status"]] += 1

    result = {
        "doctype": doctype,
        "output": output_path,
        "field_count": len(result_fields),
        "status_counts": dict(status_counts),
        "auto_count": status_counts["auto"],
        "review_count": status_counts["review"],
        "default_count": status_counts["default"],
        "skip_count": status_counts["skip"],
        "missing_count": status_counts["missing"],
        "missing_required": missing_required,
        "review_required": review_required,
        "unmapped_source": unmapped_source,
        "child_tables": list(children.keys()),
    }

    return result


# =========================================================
# 실행용 함수
# =========================================================

def run(
    doctype,
    csv_file,
    source_key=None,
):
    csv_path = get_migration_path(
        "data",
        csv_file,
    )

    result = generate_mapping(
        doctype=doctype,
        csv_path=csv_path,
        source_key=source_key,
    )

    print(json.dumps(
        result,
        ensure_ascii=False,
        indent=2,
    ))

    return result
