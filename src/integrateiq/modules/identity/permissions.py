from enum import StrEnum


class Permission(StrEnum):
    VIEW_OPERATIONS = "operations:read"
    CANCEL_EXECUTION = "executions:cancel"
    RUN_WORKFLOW = "workflows:run"
    MANAGE_INCIDENTS = "incidents:manage"
    DIAGNOSE = "incidents:diagnose"
    REQUEST_RECOVERY = "recovery:request"
    MANAGE_ORGANIZATION = "organization:manage"
    MANAGE_MEMBERS = "members:manage"
    MANAGE_CONNECTIONS = "connections:manage"
    PUBLISH = "workflows:publish"
    APPROVE = "changes:approve"
    APPLY = "changes:apply"
    RECOVER = "recovery:execute"


_VIEWER = frozenset({Permission.VIEW_OPERATIONS})
_OPERATOR = _VIEWER | {
    Permission.RUN_WORKFLOW,
    Permission.CANCEL_EXECUTION,
    Permission.MANAGE_INCIDENTS,
    Permission.DIAGNOSE,
    Permission.REQUEST_RECOVERY,
}
_ADMIN = _OPERATOR | {
    Permission.MANAGE_ORGANIZATION,
    Permission.MANAGE_MEMBERS,
    Permission.MANAGE_CONNECTIONS,
    Permission.PUBLISH,
    Permission.APPROVE,
    Permission.APPLY,
    Permission.RECOVER,
}
_ROLES = {"viewer": _VIEWER, "operator": _OPERATOR, "admin": _ADMIN}


def permissions_for(role: str) -> frozenset[Permission]:
    return _ROLES.get(role, frozenset())
