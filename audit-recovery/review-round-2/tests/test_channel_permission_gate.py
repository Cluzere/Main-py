import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"


def load_permission_gate():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    node = next(
        item for item in tree.body
        if isinstance(item, ast.FunctionDef)
        and item.name == "_can_manage_channel_settings"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {"discord": SimpleNamespace(Interaction=object)}
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[node.name]


class ChannelPermissionGateTests(unittest.TestCase):
    def setUp(self):
        self.check = load_permission_gate()

    @staticmethod
    def role(*, manage_channels=False, administrator=False, name="role"):
        return SimpleNamespace(
            name=name,
            permissions=SimpleNamespace(
                manage_channels=manage_channels,
                administrator=administrator,
            ),
        )

    def interaction(self, *, owner_id=1, user_id=2, roles=None,
                    aggregate_manage=False, aggregate_admin=False,
                    include_roles=True, channel_manage=False):
        user = SimpleNamespace(
            id=user_id,
            guild_permissions=SimpleNamespace(
                manage_channels=aggregate_manage,
                administrator=aggregate_admin,
            ),
        )
        if include_roles:
            user.roles = list(roles or ())
        # A channel overwrite must not be consulted for this guild-level gate.
        channel = SimpleNamespace(
            permissions_for=lambda _member: SimpleNamespace(
                manage_channels=channel_manage,
                administrator=False,
            )
        )
        return SimpleNamespace(
            guild=SimpleNamespace(owner_id=owner_id),
            user=user,
            channel=channel,
        )

    def test_admin_role_grants_even_when_printilan_role_has_no_permission(self):
        interaction = self.interaction(roles=[
            self.role(name="Printilan"),
            self.role(manage_channels=True, name="Admin"),
        ])
        self.assertTrue(self.check(interaction))

    def test_permission_is_independent_of_role_order(self):
        interaction = self.interaction(roles=[
            self.role(manage_channels=True, name="Admin"),
            self.role(name="Printilan"),
        ])
        self.assertTrue(self.check(interaction))

    def test_administrator_role_grants_access(self):
        self.assertTrue(self.check(self.interaction(
            roles=[self.role(administrator=True, name="Admin")]
        )))

    def test_channel_overwrite_cannot_cancel_role_grant(self):
        self.assertTrue(self.check(self.interaction(
            roles=[self.role(manage_channels=True, name="Admin")],
            channel_manage=False,
        )))

    def test_owner_grants_access_without_role_permission(self):
        self.assertTrue(self.check(self.interaction(
            owner_id=2, user_id=2, roles=[self.role(name="Printilan")]
        )))

    def test_aggregate_permission_fallback_when_roles_are_unavailable(self):
        self.assertTrue(self.check(self.interaction(
            include_roles=False, aggregate_manage=True
        )))

    def test_member_without_permission_is_denied(self):
        self.assertFalse(self.check(self.interaction(
            roles=[self.role(name="Printilan")]
        )))


if __name__ == "__main__":
    unittest.main()
