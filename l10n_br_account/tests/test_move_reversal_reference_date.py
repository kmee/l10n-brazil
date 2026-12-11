# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import tagged

from .common import AccountMoveBRCommon


@tagged("post_install", "-at_install")
class TestMoveReversalReferenceDate(AccountMoveBRCommon):
    """Reversing an invoice of 2026 in 2027 keeps the rules of the invoice
    date (LC 214/2025 art. 17), for sales and for purchases (vendor bill)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.configure_normal_company_taxes()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.product = cls.product_a
        cls.tax_pis = cls.env.ref("l10n_br_fiscal.tax_pis_outros")
        cls.tax_cofins = cls.env.ref("l10n_br_fiscal.tax_cofins_outros")
        cls.ncm = cls.env["l10n_br_fiscal.ncm"].sudo().create(
            {"code": "99999997", "name": "Reversal reference date test NCM"}
        )
        cls.product.ncm_id = cls.ncm
        cls.env["l10n_br_fiscal.tax.pis.cofins"].sudo().create(
            {
                "code": "test-reversal-old",
                "name": "Test reversal, PIS/COFINS until 2026",
                "piscofins_type": "ncm",
                "tax_pis_id": cls.tax_pis.id,
                "tax_cofins_id": cls.tax_cofins.id,
                "ncms": cls.ncm.code,
                "date_end": "2026-12-31",
            }
        )
        # company level definition (see configure_normal_company_taxes)
        cls.fallback_pis = cls.env.ref("l10n_br_fiscal.tax_pis_0_65")
        cls.journal = cls.company_data["default_journal_sale"]
        cls.income = cls.company_data["default_account_revenue"]

    def _invoice(self, date):
        operation = self.env.ref("l10n_br_fiscal.fo_venda")
        with freeze_time(f"{date} 18:00:00"):
            invoice = self.env["account.move"].create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner.id,
                    "journal_id": self.journal.id,
                    "invoice_date": date,
                    "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                    "document_serie_id": self.empresa_lc_document_55_serie_1.id,
                    "fiscal_operation_id": operation.id,
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "quantity": 1.0,
                                "price_unit": 100.0,
                                "account_id": self.income.id,
                                "name": "Item",
                                "fiscal_operation_id": operation.id,
                                "fiscal_operation_line_id": self.env.ref(
                                    "l10n_br_fiscal.fo_venda_venda"
                                ).id,
                            }
                        )
                    ],
                }
            )
            invoice.action_post()
        return invoice

    def _reverse(self, invoice, date):
        with freeze_time(f"{date} 18:00:00"):
            wizard = (
                self.env["account.move.reversal"]
                .with_context(active_model="account.move", active_ids=invoice.ids)
                .create({"date": date, "journal_id": self.journal.id})
            )
            action = wizard.reverse_moves()
        return self.env["account.move"].browse(action["res_id"])

    def test_control_sale_2026_maps_old_rule(self):
        invoice = self._invoice("2026-12-30")
        self.assertEqual(invoice.invoice_line_ids.pis_tax_id, self.tax_pis)
        sale_2027 = self._invoice("2027-01-05")
        self.assertEqual(sale_2027.invoice_line_ids.pis_tax_id, self.fallback_pis)

    def test_reversal_in_2027_keeps_2026_rules(self):
        invoice = self._invoice("2026-12-30")
        reversal = self._reverse(invoice, "2027-01-05")
        self.assertEqual(reversal.fiscal_document_id.edoc_purpose, "4")
        line = reversal.invoice_line_ids
        self.assertEqual(line.pis_tax_id, self.tax_pis)
        self.assertEqual(line.cofins_tax_id, self.tax_cofins)
        self.assertEqual(line.pis_value, invoice.invoice_line_ids.pis_value)
        self.assertEqual(line.cofins_value, invoice.invoice_line_ids.cofins_value)

    def test_sunset_block_uses_the_date_of_the_original(self):
        """With the PIS/COFINS block on, the 2027 reversal of a 2026 invoice
        carries the PIS/COFINS of 2026 and must still post; a 2027 sale
        with PIS/COFINS stays blocked (control)."""
        invoice = self._invoice("2026-12-30")
        self.company.pis_cofins_sunset_block = True
        with freeze_time("2027-01-05 18:00:00"):
            reversal = self._reverse(invoice, "2027-01-05")
            self.assertEqual(reversal.invoice_line_ids.pis_tax_id, self.tax_pis)
            reversal._check_pis_cofins_sunset_block()
            reversal.action_post()
            self.assertEqual(reversal.state, "posted")
        with freeze_time("2027-01-05 18:00:00"):
            with self.assertRaises(UserError):
                self._invoice("2027-01-05")

    def test_reversal_in_2027_of_2027_invoice_keeps_2027_rules(self):
        invoice = self._invoice("2027-01-05")
        reversal = self._reverse(invoice, "2027-02-10")
        self.assertEqual(reversal.invoice_line_ids.pis_tax_id, self.fallback_pis)

    def test_vendor_bill_return_in_2027_keeps_2026_rules(self):
        """Purchase return: the only kind issued in 2026 (finNFe 4, 5202)."""
        operation = self.env.ref("l10n_br_fiscal.fo_compras")
        journal = self.company_data["default_journal_purchase"]
        expense = self.company_data["default_account_expense"]
        with freeze_time("2026-12-20 18:00:00"):
            bill = self.env["account.move"].create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.partner.id,
                    "journal_id": journal.id,
                    "invoice_date": "2026-12-20",
                    "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                    "fiscal_operation_id": operation.id,
                    "issuer": "partner",
                    "document_serie": "1",
                    "document_number": "889001",
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "quantity": 1.0,
                                "price_unit": 100.0,
                                "account_id": expense.id,
                                "name": "Item",
                                "fiscal_operation_id": operation.id,
                                "fiscal_operation_line_id": self.env.ref(
                                    "l10n_br_fiscal.fo_compras_compras_comercializacao"
                                ).id,
                            }
                        )
                    ],
                }
            )
            bill.action_post()
        origin_pis = bill.invoice_line_ids.pis_tax_id
        self.assertEqual(origin_pis, self.tax_pis)
        with freeze_time("2027-01-05 18:00:00"):
            wizard = (
                self.env["account.move.reversal"]
                .with_context(active_model="account.move", active_ids=bill.ids)
                .create({"date": "2027-01-05", "journal_id": journal.id})
            )
            action = wizard.reverse_moves()
        reversal = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(reversal.invoice_line_ids.pis_tax_id, origin_pis)
