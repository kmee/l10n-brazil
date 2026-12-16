# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).

from datetime import date, datetime

from odoo import Command
from odoo.tests import TransactionCase

from odoo.addons.l10n_br_fiscal import tools
from odoo.addons.l10n_br_fiscal.constants.fiscal import DOCUMENT_ISSUER_PARTNER

# The user time zones of PROD (America/Sao_Paulo, America/Belem, none) plus
# the ones that would show the dependency more violently.
USER_TZS = (False, "America/Sao_Paulo", "America/Belem", "UTC", "Asia/Tokyo")

# (label, naive UTC document date, civil date in Brazil): Brazil is UTC-3 all
# year, so 23:30 of December 31st is already January 1st in UTC.
INSTANTS = (
    ("31/12 00:00 BRT", datetime(2026, 12, 31, 3, 0, 0), date(2026, 12, 31)),
    ("31/12 23:30 BRT", datetime(2027, 1, 1, 2, 30, 0), date(2026, 12, 31)),
    ("01/01 00:00 BRT", datetime(2027, 1, 1, 3, 0, 0), date(2027, 1, 1)),
)


class TestAccountCompanyTimezone(TransactionCase):
    """The civil dates the invoice derives from the emission date, and the
    emission date it derives from the civil dates, use the time zone of the
    company: the one the fiscal rules are looked up with."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        # PROD: the company has no time zone of its own, the default applies
        cls.company.partner_id.tz = False
        companies = cls.env["res.company"].search([])
        cls.env.user.company_ids = [Command.set(companies.ids)]
        cls.env.user.company_id = cls.company
        cls.invoice_journal = cls.env["account.journal"].create(
            {
                "company_id": cls.company.id,
                "name": "Invoice Journal - (test)",
                "code": "INVTZ",
                "type": "sale",
            }
        )
        cls.invoice_line_account = cls.env["account.account"].create(
            {
                "company_ids": [Command.set(cls.company.ids)],
                "account_type": "income",
                "code": "705071",
                "name": "Product revenue account (time zone test)",
            }
        )
        cls.fiscal_operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.fiscal_operation.deductible_taxes = True
        cls.move = (
            cls.env["account.move"]
            .with_context(check_move_validity=False)
            .create(
                {
                    "company_id": cls.company.id,
                    "partner_id": cls.env.ref("base.res_partner_3").id,
                    "document_type_id": cls.env.ref("l10n_br_fiscal.document_55").id,
                    "document_serie_id": cls.env.ref(
                        "l10n_br_fiscal.empresa_lc_document_55_serie_1"
                    ).id,
                    "journal_id": cls.invoice_journal.id,
                    "invoice_user_id": cls.env.user.id,
                    "fiscal_operation_id": cls.fiscal_operation.id,
                    "move_type": "out_invoice",
                    "currency_id": cls.company.currency_id.id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "account_id": cls.invoice_line_account.id,
                                "fiscal_operation_line_id": cls.env.ref(
                                    "l10n_br_fiscal.fo_venda_revenda"
                                ).id,
                                "product_id": cls.env.ref(
                                    "product.product_product_7"
                                ).id,
                                "quantity": 1,
                                "price_unit": 1000.0,
                            }
                        )
                    ],
                }
            )
        )

    def _as_user_with_tz(self, record, tz):
        """What the web client does: the tz of the user goes to the context."""
        self.env.user.sudo().tz = tz
        return record.with_context(tz=tz)

    def test_remap_writes_the_civil_date_of_the_company(self):
        for label, document_date, civil_date in INSTANTS:
            for tz in USER_TZS:
                with self.subTest(instant=label, user_tz=tz):
                    move = self._as_user_with_tz(self.move, tz)
                    move.invoice_date = date(2026, 12, 15)
                    move._remap_fiscal_lines(document_date)
                    self.assertEqual(
                        move.fiscal_document_id.document_date, document_date
                    )
                    self.assertEqual(move.invoice_date, civil_date)

    def test_remap_wizard_writes_the_civil_date_of_the_company(self):
        for label, document_date, civil_date in INSTANTS:
            for tz in USER_TZS:
                with self.subTest(instant=label, user_tz=tz):
                    move = self._as_user_with_tz(self.move, tz)
                    move.invoice_date = date(2026, 12, 15)
                    wizard = self.env[
                        "l10n_br_account.fiscal.remap.wizard"
                    ].with_context(tz=tz, active_ids=move.ids)
                    wizard.create({"document_date": document_date}).action_remap()
                    self.assertEqual(move.invoice_date, civil_date)

    def test_remap_follows_a_company_in_another_zone(self):
        """2027-01-01 03:30 UTC is 23:30 of December 31st in Manaus (UTC-4)."""
        self.company.partner_id.tz = "America/Manaus"
        for tz in (False, "America/Sao_Paulo"):
            with self.subTest(user_tz=tz):
                move = self._as_user_with_tz(self.move, tz)
                move.invoice_date = date(2026, 12, 15)
                move._remap_fiscal_lines(datetime(2027, 1, 1, 3, 30, 0))
                self.assertEqual(move.invoice_date, date(2026, 12, 31))

    def test_vendor_document_date_is_midnight_of_the_company(self):
        """The civil date typed on the vendor bill starts the document in the
        company zone: from January 1st on, whoever types it. A user without
        time zone got midnight UTC, still December 31st for the fiscal rules."""
        self.move.issuer = DOCUMENT_ISSUER_PARTNER
        for tz in USER_TZS:
            with self.subTest(user_tz=tz):
                move = self._as_user_with_tz(self.move, tz)
                move.invoice_date = date(2027, 1, 1)
                document = move.fiscal_document_id
                self.assertEqual(document.document_date, datetime(2027, 1, 1, 3, 0, 0))
                self.assertEqual(
                    tools.fiscal_reference_date(self.company, document.document_date),
                    date(2027, 1, 1),
                )
                move.invoice_date = date(2026, 12, 31)
                self.assertEqual(
                    document.document_date, datetime(2026, 12, 31, 3, 0, 0)
                )
                self.assertEqual(
                    tools.fiscal_reference_date(self.company, document.document_date),
                    date(2026, 12, 31),
                )

    def test_vendor_document_date_in_out_is_midnight_of_the_company(self):
        self.move.issuer = DOCUMENT_ISSUER_PARTNER
        for tz in USER_TZS:
            with self.subTest(user_tz=tz):
                move = self._as_user_with_tz(self.move, tz)
                move.date = date(2027, 1, 1)
                self.assertEqual(
                    move.fiscal_document_id.date_in_out, datetime(2027, 1, 1, 3, 0, 0)
                )

    def test_vendor_invoice_date_round_trip_whatever_the_user_zone(self):
        """The date typed on the vendor bill comes back unchanged through the
        document date: computed and written back in the same zone."""
        self.move.issuer = DOCUMENT_ISSUER_PARTNER
        for tz in USER_TZS:
            with self.subTest(user_tz=tz):
                move = self._as_user_with_tz(self.move, tz)
                move.invoice_date = date(2027, 1, 1)
                document = move.fiscal_document_id
                self.assertEqual(
                    document._get_local_date(document.document_date), date(2027, 1, 1)
                )
                document.document_date = document.document_date
                self.assertEqual(move.invoice_date, date(2027, 1, 1))
