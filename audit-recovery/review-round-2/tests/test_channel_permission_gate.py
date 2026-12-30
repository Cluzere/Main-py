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

    def interaction(self, *, owner_id=1, user_id=2, manage_channels=False,
                    administrator=False, channel_manage=False):
        user = SimpleNamespace(
            id=user_id,
            guild_permissions=SimpleNamespace(
                manage_channels=manage_channels,
                administrator=administrator,
            ),
        )
        # Deliberately simulate a channel overwrite denying the permission.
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

    def test_manage_channels_from_any_member_role_grants_access(self):
        # Discord aggregates guild permissions across all assigned roles; a
        # separate role with no grant must not override this aggregate result.
        self.assertTrue(self.check(self.interaction(manage_channels=True)))

    def test_channel_overwrite_does_not_demote_guild_level_role_permission(self):
        self.assertTrue(
            self.check(self.interaction(manage_channels=True, channel_manage=False))
        )

    def test_administrator_role_grants_access(self):
        self.assertTrue(self.check(self.interaction(administrator=True)))

    def test_server_owner_grants_access_without_role_permission(self):
        self.assertTrue(
            self.check(self.interaction(owner_id=2, user_id=2))
        )

    def test_member_without_permission_is_denied(self):
        self.assertFalse(self.check(self.interaction()))


if __name__ == "__main__":
    unittest.main()
