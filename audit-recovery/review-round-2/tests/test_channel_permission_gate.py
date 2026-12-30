import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace

SOURCE = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"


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
        "logging": SimpleNamespace(exception=lambda *args, **kwargs: None,
                                   warning=lambda *args, **kwargs: None),
    }
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[node.name]


def perms(*, manage_channels=False, administrator=False):
    return SimpleNamespace(
        manage_channels=manage_channels,
        administrator=administrator,
    )


def role(name, *, manage_channels=False, administrator=False, role_id=0):
    return SimpleNamespace(
        id=role_id,
        name=name,
        permissions=perms(
            manage_channels=manage_channels,
            administrator=administrator,
        ),
    )


class ChannelPermissionGateTests(unittest.TestCase):
    def setUp(self):
        self.check = load_permission_gate()

    def run_check(self, interaction):
        return asyncio.run(self.check(interaction))

    def interaction(self, *, roles=(), aggregate=None, effective_permissions=None,
                    owner_id=1, user_id=2, interaction_member=None,
                    cached_member=None, fetched_member=None):
        user = SimpleNamespace(id=user_id)
        guild = SimpleNamespace(
            id=77,
            owner_id=owner_id,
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

    def test_admin_plus_printilan_roles_grant_access(self):
        interaction = self.interaction(roles=[
            role("Printilan"),
            role("Admin", manage_channels=True),
        ])
        self.assertTrue(self.run_check(interaction))

    def test_role_order_does_not_change_access(self):
        interaction = self.interaction(roles=[
            role("Admin", administrator=True),
            role("Printilan"),
        ])
        self.assertTrue(self.run_check(interaction))

    def test_interaction_member_is_used_when_user_is_plain_user(self):
        member = SimpleNamespace(
            roles=[role("Admin", manage_channels=True)],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=member)
        self.assertTrue(self.run_check(interaction))

    def test_guild_cache_member_is_used_when_interaction_member_missing(self):
        member = SimpleNamespace(
            roles=[role("Admin", manage_channels=True)],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None)
        interaction.member = None
        interaction.guild.get_member = lambda _user_id: member
        self.assertTrue(self.run_check(interaction))

    def test_api_fetch_member_is_used_on_cache_miss(self):
        member = SimpleNamespace(
            roles=[role("Admin", administrator=True)],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None, fetched_member=member)
        interaction.member = None
        self.assertTrue(self.run_check(interaction))

    def test_empty_roles_on_member_user_do_not_shadow_cached_admin(self):
        admin_member = SimpleNamespace(
            roles=[role("Admin", manage_channels=True), role("Printilan")],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None, cached_member=admin_member)
        interaction.member = None
        interaction.user = SimpleNamespace(
            id=2, roles=[], guild_permissions=perms(),
        )
        self.assertTrue(self.run_check(interaction))

    def test_empty_roles_on_member_user_refreshes_from_api(self):
        admin_member = SimpleNamespace(
            roles=[role("Admin", administrator=True), role("Printilan")],
            guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None, fetched_member=admin_member)
        interaction.member = None
        interaction.user = SimpleNamespace(
            id=2, roles=[], guild_permissions=perms(),
        )
        self.assertTrue(self.run_check(interaction))

    def test_stale_cached_member_is_refreshed_before_denial(self):
        stale_member = SimpleNamespace(
            roles=[role("Printilan")],
            guild_permissions=perms(),
        )
        fresh_member = SimpleNamespace(
            roles=[role("Admin", manage_channels=True), role("Printilan")],
            guild_permissions=perms(),
        )
        interaction = self.interaction(
            interaction_member=None, cached_member=stale_member,
            fetched_member=fresh_member,
        )
        interaction.member = None
        self.assertTrue(self.run_check(interaction))

    def test_aggregate_guild_permission_grants_access(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            aggregate=perms(manage_channels=True),
        )
        self.assertTrue(self.run_check(interaction))

    def test_owner_grants_access_without_role_permission(self):
        interaction = self.interaction(owner_id=2, user_id=2)
        self.assertTrue(self.run_check(interaction))

    def test_raw_member_role_ids_resolve_when_role_objects_are_uncached(self):
        admin_role = role("Admin", manage_channels=True, role_id=1234)
        user = SimpleNamespace(
            id=2, roles=[], _roles=[1234], guild_permissions=perms(),
        )
        interaction = self.interaction(interaction_member=None)
        interaction.user = user
        interaction.member = None
        interaction.guild.get_member = lambda _user_id: None
        async def missing_member(_user_id):
            raise RuntimeError("404 Unknown Member")
        async def fetch_roles():
            return [role("everyone", role_id=77), admin_role]
        interaction.guild.fetch_member = missing_member
        interaction.guild.fetch_roles = fetch_roles
        self.assertTrue(self.run_check(interaction))

    def test_empty_roles_still_honors_aggregate_manage_channels(self):
        user = SimpleNamespace(
            id=2, roles=[], _roles=[], guild_permissions=perms(manage_channels=True),
        )
        interaction = self.interaction(interaction_member=None)
        interaction.user = user
        interaction.member = None
        interaction.guild.get_member = lambda _user_id: None
        interaction.guild.fetch_member = None
        self.assertTrue(self.run_check(interaction))

    def test_effective_manage_channels_permission_survives_guild_api_404(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            effective_permissions=perms(manage_channels=True),
        )
        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("404 Unknown Guild")
        interaction.guild.fetch_member = unavailable
        interaction.guild.fetch_roles = unavailable
        self.assertTrue(self.run_check(interaction))

    def test_effective_administrator_permission_survives_missing_role_catalogue(self):
        interaction = self.interaction(
            roles=[role("Printilan")],
            effective_permissions=perms(administrator=True),
        )
        async def unavailable(*_args, **_kwargs):
            raise RuntimeError("404 Unknown Guild")
        interaction.guild.fetch_member = unavailable
        interaction.guild.fetch_roles = unavailable
        self.assertTrue(self.run_check(interaction))

    def test_missing_effective_permission_does_not_bypass_role_checks(self):
        interaction = self.interaction(
            roles=[role("Admin", manage_channels=True), role("Printilan")],
            effective_permissions=perms(),
        )
        self.assertTrue(self.run_check(interaction))

    def test_member_without_permission_is_denied(self):
        interaction = self.interaction(roles=[role("Printilan")])
        self.assertFalse(self.run_check(interaction))

    def test_failed_member_fetch_fails_closed(self):
        interaction = self.interaction(
            interaction_member=None,
            fetched_member=RuntimeError("API unavailable"),
        )
        interaction.member = None
        self.assertFalse(self.run_check(interaction))


if __name__ == "__main__":
    unittest.main()
