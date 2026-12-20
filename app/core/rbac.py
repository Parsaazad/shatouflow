from __future__ import annotations

ADMINS = {"admin", "super_admin"}
MANAGERS = {"manager", "admin", "super_admin"}
LEADERS = {"manager", "admin", "super_admin", "viewer"}
ROLE_RANK = {
    "user": 1,
    "viewer": 2,
    "manager": 3,
    "admin": 4,
    "super_admin": 5,
}

PERMISSIONS = {
    "task:create",
    "task:edit_any",
    "task:edit_own",
    "task:delete",
    "task:reassign",
    "task:view_all",
    "task:view_dept",
    "employee:invite",
    "employee:edit",
    "employee:view_all",
    "employee:change_role",
    "report:generate",
    "report:view_all",
    "report:export",
    "audit:view",
    "crm:manage",
    "crm:view",
    "system:settings",
}

ROLE_PERMISSIONS = {
    "super_admin": set(PERMISSIONS),
    "admin": set(PERMISSIONS) - {"system:settings"},
    "manager": {
        "task:create",
        "task:edit_own",
        "task:reassign",
        "task:view_all",
        "task:view_dept",
        "employee:view_all",
        "report:generate",
        "report:view_all",
        "report:export",
        "crm:manage",
        "crm:view",
    },
    "viewer": {
        "task:view_all",
        "employee:view_all",
        "report:view_all",
        "report:export",
        "audit:view",
        "crm:view",
    },
    "user": {"task:edit_own", "task:create", "crm:view", "crm:manage"},
}


def has_permission(user, permission: str) -> bool:
    extra = set(user.permissions or [])
    if permission in extra:
        return True
    return permission in ROLE_PERMISSIONS.get(user.role, set())


def can_manage_role(actor_role: str, target_role: str) -> bool:
    return ROLE_RANK.get(actor_role, 0) > ROLE_RANK.get(target_role, 0)
