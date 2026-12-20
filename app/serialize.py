from datetime import datetime
from typing import Any

from sqlalchemy.inspection import inspect

SENSITIVE = {"password", "reset_code", "reset_code_expires_at", "failed_login_count", "locked_until", "sop_overview", "sop_items", "sop_updated_at", "sop_updated_by"}


LIST_FIELDS = {
    "pause_reasons", "attachments", "voice_notes", "comments", "status_history",
    "tags", "permissions", "insights", "recommendations", "tool_calls",
    "brands", "products", "general_interests",
}
DICT_FIELDS = {"task_data", "before_state", "after_state", "metadata", "brand_other"}


def to_dict(obj, hide_sensitive: bool = True) -> dict[str, Any]:
    if obj is None:
        return None
    data = {}
    mapper = inspect(obj).mapper
    for col in mapper.column_attrs:
        key = col.key
        if key == "metadata_json":
            continue
        value = getattr(obj, key)
        if isinstance(value, datetime):
            value = value.isoformat()
        elif value is None and key in {
            "manager_id", "assigned_to_id", "creator_id", "folder_id", "task_id",
            "linked_task_id", "owner_employee_id", "customer_id", "order_id",
        }:
            value = ""
        data[key] = value
    if hasattr(obj, "metadata_json"):
        data["metadata"] = getattr(obj, "metadata_json") or {}
    for key in LIST_FIELDS:
        if key in data and data[key] is None:
            data[key] = []
    for key in DICT_FIELDS:
        if key in data and data[key] is None:
            data[key] = {}
    if hide_sensitive:
        for key in SENSITIVE:
            data.pop(key, None)
    data.setdefault("id", getattr(obj, "id", None))
    data.setdefault("created_date", data.get("created_date"))
    data.setdefault("updated_date", data.get("updated_date"))
    return data


def sanitize_employee(obj) -> dict[str, Any]:
    data = to_dict(obj, hide_sensitive=True)
    data.pop("reset_code_expires_at", None)
    return data
