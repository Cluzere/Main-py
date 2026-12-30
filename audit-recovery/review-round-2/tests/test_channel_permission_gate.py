import ast
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
sys.path.insert(0, str(SOURCE.parent))
from clouzer_channel_auth import (  # noqa: E402
    interaction_grants_channel_admin,
    member_grants_channel_admin,
    member_role_ids,
    permission_grants_channel_admin,
)


def load_permission_gate():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    node = next(
        item for item in tree.body
        if isinstance(item, ast.AsyncFunctionDef)
        and item.name == "_can_manage_channel_settings"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {
        "discord": SimpleNamespace(Interaction=object),
        "logging": SimpleNamespace(
            exception=lambda *args, **kwargs: None,
            warning=lambda *args, **kwargs: None,
        ),
        "interaction_grants_channel_admin": interaction_grants_channel_admin,
        "member_grants_channel_admin": member_grants_channel_admin,
        "member_role_ids": member_role_ids,
        "permission_grants_channel_admin": permission_grants_channel_admin,
    }
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[node.name]


def perms(*, manage_channels=False, administrator=False, value=None):
    if value is None:
        value = (1 << 4 if manage_channels else 0) | (1 << 3 if administrator else 0)
    return SimpleNamespace(
        manage_channels=manage_channels,
        administrator=administrator,
        value=value,
    )


def role(name, *, manage_channels=False, administrator=False, role_id=0, value=None):
    return SimpleNamespace(
        id=role_id,
        name=name,
        permissions=perms(
            manage_channels=manage_channels,
            administrator=administrator,
            value=value,
        ),
    )


class ChannelPermissionGateTests(unittest.TestCase):
    def setUp(self):
        self.check = load_permission_gate()

    def run_check(self, interaction):
        return asyncio.run(self.check(interaction))

    def interaction(self, *, roles=(), aggregate=None, effective_permissions=None,
                    owner_id=1, user_id=2, interaction_member=None,
                    cached_member=None, fetched_member=None, role_catalog=None):
        user = SimpleNamespace(id=user_id)
        guild = SimpleNamespace(
            id=77,
            owner_id=owner_id,
            _roles={int(r.id): r for r in (role_catalog or ())},
            get_member=lambda _user_id: cached_member,
        )

        async def fetch_member(_user_id):
            if isinstance(fetched_member, Exception):
                raise fetched_member
            return fetched_member

        guild.fetch_member = fetch_member
        member = SimpleNamespace(
            id=user_id,
            roles=list(roles),
            guild_permissions=aggregate or perms(),
        )
        return SimpleNamespace(
            guild=guild,
            user=user,
            member=interaction_member if interaction_member is not None else member,
            permissions=effective_permissions or perms(),
        )

    def test_manage_channels_plus_multiple_unrelated_roles_grants_access(self):
        interaction = self.interaction(roles=[
            role("Printilan A"),
            role("Admin", manage_channels=True, role_id=101),
            role("Printilan B"),
            role("Printilan C"),
        ])
        self.assertTrue(self.run_check(interaction))

    def test_role_order_does_not_change_manage_channels_grant(self):
        for roles in (
            [role("Printilan"), role("Admin", manage_channels=True)],
            [role("Admin", manage_channels=True), role("Printilan")],
        ):
            with self.subTest(roles=[r.name for r in roles]):
                self.assertTrue(self.run_check(self.interaction(roles=roles)))

    def test_member_with_only_unprivileged_roles_is_denied(self):
        self.assertFalse(self.run_check(self.interaction(roles=[
            role("Printilan A"), role("Printilan B")
        ])))

    def test_administrator_role_grants_access(self):
        self.assertTrue(self.run_check(self.interaction(roles=[
            role("Printilan"), role("Administrator", administrator=True)
        ])))

    def test_aggregate_guild_permissions_grant_access(self):
        self.assertTrue(self.run_check(self.interaction(
            roles=[role("Printilan")],
            aggregate=perms(manage_channels=True),
        )))

    def test_server_owner_grants_access(self):
        self.assertTrue(self.run_check(self.interaction(owner_id=2, user_id=2)))

    def test_interaction_effective_permission_bitfield_grants_access(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            effective_permissions=SimpleNamespace(value=str(1 << 4)),
        )
        self.assertTrue(self.run_check(interaction))

    def test_interaction_effective_administrator_bitfield_grants_access(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            effective_permissions=str(1 << 3),
        )
        self.assertTrue(self.run_check(interaction))

    def test_role_permission_bitfield_grants_access(self):
        self.assertTrue(permission_grants_channel_admin(SimpleNamespace(value=str(1 << 4))))
        self.assertTrue(permission_grants_channel_admin(SimpleNamespace(value=str(1 << 3))))
        self.assertFalse(permission_grants_channel_admin(SimpleNamespace(value=str(1 << 10))))

    def test_member_role_ids_support_raw_snowflakes_and_role_objects(self):
        member = SimpleNamespace(_roles=["1234", 5678], roles=[role("Visible", role_id=9012)])
        self.assertEqual(member_role_ids(member), {1234, 5678, 9012})

    def test_uncached_raw_role_id_resolves_from_guild_role_catalogue(self):
        admin_role = role("Admin", manage_channels=True, role_id=1234)
        member = SimpleNamespace(
            id=2, roles=[], _roles=[1234], guild_permissions=perms()
        )
        interaction = self.interaction(interaction_member=member, role_catalog=[admin_role])
        self.assertTrue(self.run_check(interaction))

    def test_uncached_raw_role_id_resolves_after_role_catalogue_fetch(self):
        admin_role = role("Admin", manage_channels=True, role_id=1234)
        member = SimpleNamespace(
            id=2, roles=[], _roles=[1234], guild_permissions=perms()
        )
        interaction = self.interaction(interaction_member=member)

        async def fetch_roles():
            return [admin_role]

        interaction.guild.fetch_roles = fetch_roles
        self.assertTrue(self.run_check(interaction))

    def test_interaction_member_role_grant_works_when_user_is_plain_user(self):
        member = SimpleNamespace(
            id=2,
            roles=[role("Printilan"), role("Admin", manage_channels=True)],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=member)
        self.assertTrue(self.run_check(interaction))

    def test_fresh_member_replaces_stale_cached_member_denial(self):
        stale = SimpleNamespace(roles=[role("Printilan")], guild_permissions=perms())
        fresh = SimpleNamespace(
            roles=[role("Printilan"), role("Admin", manage_channels=True)],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None, cached_member=stale, fetched_member=fresh)
        interaction.member = None
        self.assertTrue(self.run_check(interaction))

    def test_effective_permission_survives_discord_rest_404(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            effective_permissions=perms(manage_channels=True),
        )

        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("404 Unknown Guild")

        interaction.guild.fetch_member = unavailable
        interaction.guild.fetch_roles = unavailable
        self.assertTrue(self.run_check(interaction))

    def test_no_privileged_role_remains_denied_when_rest_refresh_fails(self):
        interaction = self.interaction(roles=[role("Printilan")])

        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("404 Unknown Guild")

        interaction.guild.fetch_member = unavailable
        interaction.guild.fetch_roles = unavailable
        self.assertFalse(self.run_check(interaction))

    def test_missing_member_and_failed_refresh_fail_closed(self):
        interaction = self.interaction(interaction_member=None)
        interaction.member = None
        interaction.user = SimpleNamespace(id=2)

        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("API unavailable")

        interaction.guild.get_member = lambda _user_id: None
        interaction.guild.fetch_member = unavailable
        self.assertFalse(self.run_check(interaction))


if __name__ == "__main__":
    unittest.main()
