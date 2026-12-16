# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.tests.common import TransactionCase

from odoo.addons.l10n_br_fiscal_dfe.tools.legacy import LEGACY_TABLE

from ..hooks import post_init_hook


class TestDfeLegacyRestore(TransactionCase):
    """A database updated from l10n_br_fiscal_dfe 18.0.1 gets back the DF-e
    configuration of its companies when the NF-e DF-e module is installed."""

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.write(
            {"nfe_last_nsu": "0", "nfe_auto_fetch": False, "nfe_environment": "1"}
        )
        self.env.cr.execute(
            f"CREATE TABLE {LEGACY_TABLE} (company_id integer PRIMARY KEY,"
            " dfe_version varchar, dfe_environment varchar, last_nsu varchar,"
            " use_cron boolean)"
        )

    def _keep(self, environment="1", last_nsu="000000000000123", use_cron=True):
        self.env.cr.execute(
            f"INSERT INTO {LEGACY_TABLE} VALUES (%s, '1.01', %s, %s, %s)",
            (self.company.id, environment, last_nsu, use_cron),
        )

    def test_version_nsu_and_automatic_query_come_back(self):
        self._keep()
        post_init_hook(self.env)
        self.assertEqual(self.company.nfe_dfe_version, "1.01")
        self.assertEqual(self.company.nfe_last_nsu, "000000000000123")
        self.assertTrue(self.company.nfe_auto_fetch)
        self.assertEqual(self.company.nfe_environment, "1")

    def test_a_newer_nsu_is_not_moved_back(self):
        self._keep(last_nsu="000000000000010")
        self.company.nfe_last_nsu = "000000000000500"
        post_init_hook(self.env)
        self.assertEqual(self.company.nfe_last_nsu, "000000000000500")

    def test_a_different_environment_is_reported_not_applied(self):
        self._keep(environment="2")
        with self.assertLogs(
            "odoo.addons.l10n_br_fiscal_dfe.tools.legacy", level="WARNING"
        ) as logs:
            post_init_hook(self.env)
        self.assertEqual(self.company.nfe_environment, "1")
        self.assertIn("DF-e environment 2", logs.output[0])

    def test_nothing_kept_nothing_changed(self):
        self.env.cr.execute(f"DROP TABLE {LEGACY_TABLE}")
        post_init_hook(self.env)
        self.assertFalse(self.company.nfe_auto_fetch)
