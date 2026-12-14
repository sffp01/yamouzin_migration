
# yamouzin/migration/schema_extractor.py

import os
import json
import frappe


class DocTypeSchemaExtractor:

    SCHEMA_VERSION = "1.0"

    FIELD_PROPERTIES = [
        "fieldname",
        "label",
        "fieldtype",
        "options",
        "reqd",
        "read_only",
        "default",
        "hidden",
        "unique",
        "in_list_view",
        "in_standard_filter",
        "in_global_search",
        "fetch_from",
        "fetch_if_empty",
        "depends_on",
        "mandatory_depends_on",
        "read_only_depends_on",
        "precision",
        "permlevel",
        "allow_on_submit",
        "set_only_once",
        "no_copy",
        "ignore_user_permissions",
        "translatable",
        "is_virtual",
        "idx",
    ]

    DOCTYPE_PROPERTIES = [
        "module",
        "custom",
        "istable",
        "issingle",
        "is_submittable",
        "autoname",
        "naming_rule",
        "title_field",
        "search_fields",
        "sort_field",
        "sort_order",
        "track_changes",
        "allow_rename",
        "is_tree",
        "parent_field",
        "engine",
    ]

    LAYOUT_FIELDS = {
        "Section Break",
        "Column Break",
        "Tab Break",
        "HTML",
        "Button",
        "Fold",
        "Heading",
    }

    def __init__(self, output_dir=None):

        self.output_dir = output_dir or frappe.get_site_path(
            "private",
            "files",
            "migration",
            "schemas"
        )

        os.makedirs(
            self.output_dir,
            exist_ok=True
        )

    # ------------------------------------------
    # JSON 변환
    # ------------------------------------------

    def json_safe(self, value):

        if hasattr(value, "isoformat"):
            return value.isoformat()

        if isinstance(value, dict):
            return {
                key: self.json_safe(val)
                for key, val in value.items()
            }

        if isinstance(value, (list, tuple)):
            return [
                self.json_safe(item)
                for item in value
            ]

        return value

    def get_properties(self, obj, properties):

        result = {}

        for property_name in properties:

            value = getattr(
                obj,
                property_name,
                None
            )

            if value is not None:
                result[property_name] = self.json_safe(
                    value
                )

        return result

    # ------------------------------------------
    # Field 추출
    # ------------------------------------------

    def extract_field(self, field):

        data = self.get_properties(
            field,
            self.FIELD_PROPERTIES
        )

        fieldtype = data.get("fieldtype")
        options = data.get("options")

        if fieldtype == "Link" and options:
            data["link_target"] = options

        elif fieldtype == "Dynamic Link":
            data["dynamic_link_field"] = options

        elif fieldtype in (
            "Table",
            "Table MultiSelect"
        ) and options:
            data["child_doctype"] = options

        return data

    # ------------------------------------------
    # DocType 추출
    # ------------------------------------------

    def extract(self, doctype):

        if not frappe.db.exists("DocType", doctype):
            frappe.throw(
                f"DocType does not exist: {doctype}"
            )

        # Custom Field 및 Property Setter가 반영된 Metadata
        meta = frappe.get_meta(doctype)

        # DocType 정의
        doc = frappe.get_doc(
            "DocType",
            doctype
        )

        schema = {
            "schema_version": self.SCHEMA_VERSION,

            "doctype": doctype,

            "doctype_properties": self.get_properties(
                doc,
                self.DOCTYPE_PROPERTIES
            ),

            "effective_properties": {
                "istable": meta.istable,
                "issingle": meta.issingle,
                "is_submittable": meta.is_submittable,
            },

            "fields": [],

            "relationships": {
                "links": [],
                "dynamic_links": [],
                "children": [],
            },
        }

        for field in meta.fields:

            field_data = self.extract_field(field)

            schema["fields"].append(field_data)

            fieldname = field_data.get("fieldname")
            fieldtype = field_data.get("fieldtype")
            options = field_data.get("options")

            if fieldtype == "Link" and options:

                schema["relationships"]["links"].append({
                    "fieldname": fieldname,
                    "target_doctype": options,
                })

            elif fieldtype == "Dynamic Link":

                schema["relationships"]["dynamic_links"].append({
                    "fieldname": fieldname,
                    "options": options,
                })

            elif fieldtype in (
                "Table",
                "Table MultiSelect"
            ) and options:

                schema["relationships"]["children"].append({
                    "fieldname": fieldname,
                    "child_doctype": options,
                })

        return schema

    # ------------------------------------------
    # JSON 저장
    # ------------------------------------------

    def save(self, doctype, schema):

        filename = frappe.scrub(doctype) + ".json"

        filepath = os.path.join(
            self.output_dir,
            filename
        )

        with open(
            filepath,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                self.json_safe(schema),
                f,
                ensure_ascii=False,
                indent=2
            )

        return filepath

    # ------------------------------------------
    # 단일 DocType
    # ------------------------------------------

    def export_one(self, doctype):

        schema = self.extract(doctype)

        filepath = self.save(
            doctype,
            schema
        )

        return {
            "doctype": doctype,
            "status": "Success",
            "filepath": filepath,
            "field_count": len(schema["fields"]),
        }

    # ------------------------------------------
    # 전체 DocType
    # ------------------------------------------

    def export_all(
        self,
        include_custom=True,
        include_child=True
    ):

        filters = {}

        if not include_custom:
            filters["custom"] = 0

        if not include_child:
            filters["istable"] = 0

        doctypes = frappe.get_all(
            "DocType",
            filters=filters,
            pluck="name",
            order_by="name asc"
        )

        results = []

        for doctype in doctypes:

            try:

                result = self.export_one(
                    doctype
                )

                results.append(result)

            except Exception:

                frappe.log_error(
                    frappe.get_traceback(),
                    f"Schema Export: {doctype}"
                )

                results.append({
                    "doctype": doctype,
                    "status": "Failed",
                })

        # Index 생성
        index = {
            "schema_version": self.SCHEMA_VERSION,
            "site": frappe.local.site,
            "total": len(results),
            "success": sum(
                1 for r in results
                if r["status"] == "Success"
            ),
            "failed": sum(
                1 for r in results
                if r["status"] == "Failed"
            ),
            "doctypes": results,
        }

        index_path = os.path.join(
            self.output_dir,
            "index.json"
        )

        with open(
            index_path,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                index,
                f,
                ensure_ascii=False,
                indent=2
            )

        return index


# ----------------------------------------------
# 외부 실행 함수
# ----------------------------------------------

def export_one(doctype):

    extractor = DocTypeSchemaExtractor()

    return extractor.export_one(doctype)


def export_all(
    include_custom=True,
    include_child=True
):

    extractor = DocTypeSchemaExtractor()

    return extractor.export_all(
        include_custom=include_custom,
        include_child=include_child
    )
