from typing import Literal
from fastapi import Header, HTTPException, status

Role = Literal["reader", "engineer", "reviewer", "release_manager", "admin"]

# Per the guide's role table: reader < engineer < reviewer < release_manager.
# admin manages membership but does NOT get implicit business/release approval.
_ROLE_HIERARCHY: dict[Role, int] = {
    "reader": 1,
    "engineer": 2,
    "reviewer": 3,
    "release_manager": 4,
    "admin": 2,  # admin is not automatically a reviewer/release_manager
}


class CurrentUser:
    def __init__(self, name: str, role: Role):
        self.name = name
        self.role = role

    def require(self, minimum_role: Role):
        if _ROLE_HIERARCHY.get(self.role, 0) < _ROLE_HIERARCHY.get(minimum_role, 99):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{self.role}' cannot perform an action requiring '{minimum_role}' or higher.",
            )


async def get_current_user(
    x_user_name: str = Header(default="Dr. A. Vance"),
    x_user_role: Role = Header(default="admin"),
) -> CurrentUser:
    return CurrentUser(name=x_user_name, role=x_user_role)