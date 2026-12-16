# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).

from datetime import date

from odoo.tests.common import TransactionCase

from ..tools import datetime_columns_to_company_date

TABLE = "l10n_br_fiscal_tax_definition"


class TestTaxDefinitionValidityMigration(TransactionCase):
    """The update from a datetime validity turns it into the calendar date of
    the company, not the UTC date the ORM cast gives. The datetime columns of
    the former version are rebuilt inside the test transaction, which is
    rolled back at the end."""

    def setUp(self):
        super().setUp()
        self.cr = self.env.cr
        self.env.flush_all()
        self.company = self.env.company
        self.company.partner_id.tz = "America/Sao_Paulo"
        self.env.flush_all()
        self.cr.execute(
            f"ALTER TABLE {TABLE} ALTER COLUMN date_start TYPE timestamp,"
            " ALTER COLUMN date_end TYPE timestamp"
        )

    def _set(self, record_id, company_id, start, end):
        self.cr.execute(
            f"UPDATE {TABLE} SET company_id = %s, date_start = %s, date_end = %s"
            " WHERE id = %s",
            (company_id, start, end, record_id),
        )

    def _get(self, record_id):
        self.cr.execute(
            f"SELECT date_start, date_end FROM {TABLE} WHERE id = %s", (record_id,)
        )
        return self.cr.fetchone()

    def _column_type(self, column):
        self.cr.execute(
            "SELECT data_type FROM information_schema.columns"
            " WHERE table_name = %s AND column_name = %s",
            (TABLE, column),
        )
        return self.cr.fetchone()[0]

    def test_validity_becomes_the_date_of_the_company(self):
        definitions = self.env["l10n_br_fiscal.tax.definition"].search([], limit=3)
        self.assertEqual(len(definitions), 3)
        local, written, odd = definitions.ids
        # 2027-01-01 00:00 and 2027-12-31 23:59:59 in Brasilia
        self._set(local, self.company.id, "2027-01-01 03:00:00", "2028-01-01 02:59:59")
        # dates written into the datetime (a script): kept as such
        self._set(
            written, self.company.id, "2027-01-01 00:00:00", "2027-12-31 00:00:00"
        )
        # no company: the default time zone; 15:00 local is logged
        self._set(odd, None, "2027-01-01 18:00:00", None)
        with self.assertLogs("odoo.addons.l10n_br_fiscal.tools", "WARNING") as logs:
            converted = datetime_columns_to_company_date(
                self.cr, TABLE, ("date_start", "date_end")
            )
        self.assertEqual(converted, ["date_start", "date_end"])
        self.assertEqual(self._column_type("date_start"), "date")
        self.assertEqual(self._column_type("date_end"), "date")
        self.assertEqual(self._get(local), (date(2027, 1, 1), date(2027, 12, 31)))
        self.assertEqual(self._get(written), (date(2027, 1, 1), date(2027, 12, 31)))
        self.assertEqual(self._get(odd), (date(2027, 1, 1), None))
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"{TABLE} {odd}:", logs.output[0])

    def test_already_a_date_is_left_alone(self):
        datetime_columns_to_company_date(self.cr, TABLE, ("date_start", "date_end"))
        self.assertEqual(
            datetime_columns_to_company_date(
                self.cr, TABLE, ("date_start", "date_end")
            ),
            [],
        )
        self.assertEqual(self._column_type("date_end"), "date")
