def test_br_auth_02_role_names_match_role_enum() -> None:
    from typing import get_args

    from app.modules.auth.models import Role
    from app.modules.auth.schemas import RoleName

    assert set(get_args(RoleName)) == {r.value for r in Role}
