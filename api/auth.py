"""Fake login for the POC: X-User and X-Role headers. Replace with SSO later.

The tenant is set here, by the server. A client can never choose it.
"""

import re
from dataclasses import dataclass

from fastapi import Header, HTTPException

TENANT = "bank_a"
ROLES = {"agent", "lead"}


@dataclass
class User:
    name: str
    role: str
    tenant: str = TENANT


def current_user(x_user: str = Header(default=""), x_role: str = Header(default="")):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", x_user) or x_role not in ROLES:
        raise HTTPException(401, "send X-User and X-Role (agent or lead) headers")
    return User(x_user, x_role)


def require_lead(user):
    if user.role != "lead":
        raise HTTPException(403, "only a team lead can see or decide approvals")
