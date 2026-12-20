import importlib.util
import os
import re
import unittest
from unittest.mock import patch

VERSIONS_DIR = os.path.join(os.path.dirname(__file__), "..", "alembic", "versions")
REPLACEMENT = os.path.join(
    VERSIONS_DIR, "9f3c2b7a41de_purge_memory_on_personal_memory_disable.py"
)
MERGE = os.path.join(
    VERSIONS_DIR, "940c8deb1275_merge_production_and_local_heads.py"
)


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse_graph():
    revisions = {}
    for name in os.listdir(VERSIONS_DIR):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(VERSIONS_DIR, name), encoding="utf-8") as handle:
            content = handle.read()
        revision = re.search(r"^revision[^=]*=\s*[\"']([^\"']+)", content, re.M)
        if revision is None:
            continue
        downs = set()
        for match in re.finditer(
            r"^down_revision[^=]*=\s*(\([^)]*\)|[\"'][^\"']*[\"']|None)",
            content,
            re.M,
        ):
            downs.update(re.findall(r"[\"']([0-9a-z_]+)[\"']", match.group(1)))
        downs.discard("None")
        revisions[revision.group(1)] = downs
    return revisions


class ReconciliationGraphTests(unittest.TestCase):
    def test_single_head_contains_pending_reliability_migrations(self):
        revisions = _parse_graph()
        referenced = set()
        for downs in revisions.values():
            referenced.update(downs)
        heads = set(revisions) - referenced
        self.assertEqual(heads, {"a7e4c1d9f306"})
        self.assertEqual(revisions["bad3ba06abc1"], {"940c8deb1275"})
        self.assertEqual(revisions["d9e8f7a6b5c4"], {"bad3ba06abc1"})
        self.assertEqual(revisions["e4b7c2d9f1a3"], {"d9e8f7a6b5c4"})
        self.assertEqual(revisions["f17a9d2c4b60"], {"e4b7c2d9f1a3"})
        self.assertEqual(revisions["c6a9e3d1b742"], {"f17a9d2c4b60"})
        self.assertEqual(revisions["5c46d521a820"], {"c6a9e3d1b742"})
        self.assertEqual(revisions["a7e4c1d9f306"], {"5c46d521a820"})

    def test_merge_remains_reconciliation_point(self):
        revisions = _parse_graph()
        self.assertIn("940c8deb1275", revisions)
        module = _load_module("reconciliation_merge_still", MERGE)
        self.assertEqual(set(module.down_revision), {"9f3c2b7a41de", "2bc3a4d67e95"})

    def test_graph_has_no_cycles(self):
        revisions = _parse_graph()
        visiting = set()
        done = set()

        def visit(node, stack):
            if node in done:
                return
            self.assertNotIn(node, stack, f"cycle detected at {node}")
            stack.add(node)
            for parent in revisions.get(node, ()):
                if parent in revisions:
                    visit(parent, stack)
            stack.discard(node)
            done.add(node)

        for revision in revisions:
            visit(revision, set())

    def test_merge_parents_are_production_and_local_tips(self):
        module = _load_module("reconciliation_merge", MERGE)
        self.assertEqual(module.revision, "940c8deb1275")
        self.assertEqual(set(module.down_revision), {"9f3c2b7a41de", "2bc3a4d67e95"})

    def test_local_branch_tip_is_unchanged(self):
        module = _load_module(
            "consent_migration_check",
            os.path.join(VERSIONS_DIR, "94c83df7bae6_add_ai_processing_consent.py"),
        )
        self.assertEqual(module.revision, "94c83df7bae6")
        self.assertEqual(module.down_revision, "b318d2f7c641")


class LegacyFinancialCleanupTests(unittest.TestCase):
    def setUp(self):
        self.module = _load_module(
            "legacy_financial_cleanup",
            os.path.join(VERSIONS_DIR, "c814f9a1d70e_remove_savings_paystack.py"),
        )

    def test_upgrade_drops_only_legacy_savings_and_paystack_objects(self):
        with (
            patch.object(self.module.op, "drop_table") as drop_table,
            patch.object(self.module.op, "drop_column") as drop_column,
            patch.object(self.module.op, "execute") as execute,
        ):
            self.module.upgrade()

        self.assertEqual(
            [call.args[0] for call in drop_table.call_args_list],
            [
                "pending_deposits",
                "savings_transactions",
                "platform_revenue",
                "savings_vaults",
            ],
        )
        self.assertEqual(
            [(call.args[0], call.args[1]) for call in drop_column.call_args_list],
            [
                ("feature_entitlements", "savings_enabled"),
                ("users", "paystack_customer_code"),
                ("users", "dva_account_number"),
                ("users", "dva_bank_name"),
                ("users", "dva_account_name"),
                ("users", "paystack_recipient_code"),
                ("users", "payout_bank_code"),
                ("users", "payout_account_number"),
                ("users", "payout_account_name"),
                ("users", "kyc_verified_name"),
                ("users", "kyc_status"),
            ],
        )
        self.assertEqual(
            [call.args[0] for call in execute.call_args_list],
            [
                "DROP TYPE IF EXISTS pending_deposit_status",
                "DROP TYPE IF EXISTS transaction_type",
                "DROP TYPE IF EXISTS transaction_status",
                "DROP TYPE IF EXISTS vault_status",
                "DROP TYPE IF EXISTS kyc_status",
            ],
        )

    def test_downgrade_recreates_legacy_schema_without_database_access(self):
        with (
            patch.object(self.module.postgresql.ENUM, "create", autospec=True) as create_enum,
            patch.object(self.module.op, "get_bind"),
            patch.object(self.module.op, "add_column") as add_column,
            patch.object(self.module.op, "create_table") as create_table,
            patch.object(self.module.op, "create_index") as create_index,
        ):
            self.module.downgrade()

        self.assertEqual(
            [call.args[0] for call in create_table.call_args_list],
            [
                "savings_vaults",
                "pending_deposits",
                "savings_transactions",
                "platform_revenue",
            ],
        )
        self.assertEqual(create_enum.call_count, 5)
        self.assertEqual(len(add_column.call_args_list), 11)
        self.assertEqual(len(create_index.call_args_list), 6)


class ReplacementMigrationTests(unittest.TestCase):
    def test_revision_and_parent(self):
        module = _load_module("replacement_9f3c", REPLACEMENT)
        self.assertEqual(module.revision, "9f3c2b7a41de")
        self.assertEqual(module.down_revision, "b318d2f7c641")

    def test_upgrade_reproduces_observed_objects_only(self):
        import inspect

        module = _load_module("replacement_9f3c_src", REPLACEMENT)
        source = inspect.getsource(module.upgrade)
        for fragment in (
            "purge_memory_chunks_when_memory_disabled",
            "SECURITY DEFINER",
            "NEW.personal_memory_enabled IS FALSE",
            "DELETE FROM public.memory_chunks WHERE user_id = NEW.id",
            "users_purge_memory_on_memory_disable",
            "users_purge_memory_on_insert",
            "CREATE OR REPLACE FUNCTION",
            "DROP TRIGGER IF EXISTS",
            "FOR EACH ROW",
        ):
            self.assertIn(fragment, source)
        for forbidden in (
            "ADD COLUMN",
            "DROP COLUMN",
            "CREATE TABLE",
            "DROP TABLE",
            "ai_processing_enabled",
        ):
            self.assertNotIn(forbidden, source)

    def test_downgrade_refuses_to_destroy_live_behavior(self):
        module = _load_module("replacement_9f3c_down", REPLACEMENT)
        with self.assertRaises(RuntimeError):
            module.downgrade()

    def test_merge_downgrade_is_a_documented_noop(self):
        module = _load_module("reconciliation_merge_down", MERGE)
        self.assertIsNone(module.downgrade())


FAIL_CLOSED = os.path.join(
    VERSIONS_DIR, "bad3ba06abc1_fail_closed_owner_policies.py"
)
RLS_ORIGINAL = os.path.join(
    VERSIONS_DIR, "2bc3a4d67e95_enable_rls_owner_policies.py"
)


class FailClosedPolicyTests(unittest.TestCase):
    def test_revision_and_parent(self):
        module = _load_module("fail_closed_fix", FAIL_CLOSED)
        self.assertEqual(module.revision, "bad3ba06abc1")
        self.assertEqual(module.down_revision, "940c8deb1275")

    def test_covers_exactly_the_original_rls_tables(self):
        fixed = _load_module("fail_closed_tables", FAIL_CLOSED)
        original = _load_module("rls_original_tables", RLS_ORIGINAL)
        self.assertEqual(set(fixed.USER_TABLES), set(original.USER_TABLES))
        self.assertEqual(len(fixed.USER_TABLES), 14)

    def test_upgrade_has_no_uuid_cast_and_maps_empty_to_null(self):
        import inspect

        module = _load_module("fail_closed_src", FAIL_CLOSED)
        upgrade_source = inspect.getsource(module.upgrade)
        helper_source = inspect.getsource(module._new_expression)
        self.assertIn("NULLIF(current_setting('app.current_user_id', true), '')", helper_source)
        self.assertIn("::text =", helper_source)
        self.assertNotIn("::uuid", upgrade_source)
        self.assertNotIn("::uuid", helper_source)
        self.assertIn("DROP POLICY IF EXISTS", upgrade_source)
        self.assertIn("_owner_access", upgrade_source)
        for forbidden in (
            "ENABLE ROW LEVEL SECURITY",
            "FORCE ROW LEVEL SECURITY",
            "maintenance_access",
            "ADD COLUMN",
            "CREATE TABLE",
        ):
            self.assertNotIn(forbidden, upgrade_source)

    def test_downgrade_restores_original_expression(self):
        import inspect

        module = _load_module("fail_closed_down", FAIL_CLOSED)
        self.assertIn(
            "current_setting('app.current_user_id', true)::uuid",
            module.OLD_OWNER_USING,
        )
        source = inspect.getsource(module.downgrade)
        self.assertIn("OLD_OWNER_USING", source)


if __name__ == "__main__":
    unittest.main()
