# Copyright 2026 KMEE
# License AGPL-3 or later (http://www.gnu.org/licenses/agpl)

from odoo.tests.common import TransactionCase

from ..tools.legacy import LEGACY_TABLE, save_legacy_company_config

# scheduled action of the automatic query of 18.0.1
LEGACY_CRON_XMLID = ("l10n_br_fiscal_dfe", "ir_cron_search_dfe_documents")


class TestDfeLegacyMigration(TransactionCase):
    """The pre-migration from 18.0.1 keeps the company DF-e configuration.

    The 18.0.1 schema (company columns and the l10n_br_fiscal_dfe table) is
    rebuilt inside the test transaction, which is rolled back at the end.
    """

    def setUp(self):
        super().setUp()
        self.cr = self.env.cr
        self.company = self.env.company
        self.cr.execute(
            "ALTER TABLE res_company ADD COLUMN dfe_version varchar,"
            " ADD COLUMN dfe_environment varchar"
        )
        self.cr.execute(
            "UPDATE res_company SET dfe_version = '1.01', dfe_environment = '2'"
            " WHERE id = %s",
            (self.company.id,),
        )
        self.cr.execute(
            "CREATE TABLE l10n_br_fiscal_dfe (id serial, company_id integer,"
            " last_nsu varchar, use_cron boolean)"
        )
        self.cr.execute(
            "INSERT INTO l10n_br_fiscal_dfe (company_id, last_nsu, use_cron)"
            " VALUES (%s, '000000000000099', false), (%s, '000000000000123', true)",
            (self.company.id, self.company.id),
        )

    def _legacy(self):
        self.cr.execute(
            f"SELECT dfe_version, dfe_environment, last_nsu, use_cron"
            f" FROM {LEGACY_TABLE} WHERE company_id = %s",
            (self.company.id,),
        )
        return self.cr.fetchone()

    def test_the_configuration_is_kept(self):
        save_legacy_company_config(self.cr)
        self.assertEqual(self._legacy(), ("1.01", "2", "000000000000123", True))

    def _legacy_cron(self, active):
        cron = self.env["ir.cron"].create(
            {
                "name": "DF-e - Search Documents",
                "model_id": self.env.ref("base.model_res_company").id,
                "state": "code",
                "code": "model.browse()",
                "active": active,
            }
        )
        self.env["ir.model.data"].create(
            {
                "module": LEGACY_CRON_XMLID[0],
                "name": LEGACY_CRON_XMLID[1],
                "model": "ir.cron",
                "res_id": cron.id,
            }
        )
        self.env.flush_all()

    def _cron_active(self):
        self.cr.execute(
            f"SELECT cron_active FROM {LEGACY_TABLE} WHERE company_id = %s",
            (self.company.id,),
        )
        return self.cr.fetchone()[0]

    def test_the_state_of_the_scheduled_action_is_kept(self):
        self._legacy_cron(active=False)
        save_legacy_company_config(self.cr)
        self.assertIs(self._cron_active(), False)

    def test_an_active_scheduled_action_is_kept(self):
        self._legacy_cron(active=True)
        save_legacy_company_config(self.cr)
        self.assertIs(self._cron_active(), True)

    def test_the_log_counts_the_companies_kept(self):
        """All the companies are kept, not only the ones with a monitor."""
        self.cr.execute("SELECT count(*) FROM res_company")
        companies = self.cr.fetchone()[0]
        self.assertGreater(companies, 1)
        with self.assertLogs(
            "odoo.addons.l10n_br_fiscal_dfe.tools.legacy", level="INFO"
        ) as logs:
            save_legacy_company_config(self.cr)
        self.assertIn(f"of {companies} company(ies) kept", logs.output[0])
        self.assertIn("1 of them with a DF-e monitor", logs.output[0])

    def test_a_kept_copy_is_never_overwritten(self):
        save_legacy_company_config(self.cr)
        self.cr.execute("UPDATE res_company SET dfe_environment = '1'")
        save_legacy_company_config(self.cr)
        self.assertEqual(self._legacy()[1], "2")

    def test_nothing_to_keep_on_a_new_database(self):
        self.cr.execute(
            "ALTER TABLE res_company DROP COLUMN dfe_version,"
            " DROP COLUMN dfe_environment"
        )
        save_legacy_company_config(self.cr)
        self.cr.execute("SELECT 1 FROM pg_class WHERE relname = %s", (LEGACY_TABLE,))
        self.assertFalse(self.cr.fetchone())
