# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import date
from unittest import mock

from odoo import Command, fields
from odoo.tests import Form, tagged

from odoo.addons.l10n_br_purchase_edi.tests.common import PurchaseEdiCase


@tagged("post_install", "-at_install")
class TestImportedBillDeposit(PurchaseEdiCase):
    """The bill of an imported document linked to an order deducts its
    deposits, and the fiscal document keeps the full value of the goods."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.advance_account = cls.env["account.account"].create(
            {
                "code": "1.1.9.9.97",
                "name": "Vendor deposits",
                "account_type": "asset_prepayments",
                "reconcile": True,
                "company_ids": [Command.set(cls.company.ids)],
            }
        )
        cls.deposit_product = (
            cls.env["product.product"]
            .with_company(cls.company)
            .create(
                {
                    "name": "Vendor deposit",
                    "type": "service",
                    "purchase_method": "purchase",
                    "company_id": False,
                    "supplier_taxes_id": [Command.clear()],
                    "property_account_expense_id": cls.advance_account.id,
                }
            )
        )
        cls.company.purchase_deposit_product_id = cls.deposit_product

    def _order_with_deposit(self, amount):
        order = self._order(quantity=10.0, confirm=False)
        order.fiscal_operation_id = self.operation
        order.order_line.write(
            {
                "fiscal_operation_id": self.operation.id,
                "fiscal_operation_line_id": self.env.ref(
                    "l10n_br_fiscal.fo_compras_compras"
                ).id,
            }
        )
        order.button_confirm()
        ctx = {
            "active_id": order.id,
            "active_ids": order.ids,
            "active_model": "purchase.order",
        }
        wizard = Form(self.env["purchase.advance.payment.inv"].with_context(**ctx))
        wizard.advance_payment_method = "fixed"
        wizard.amount = amount
        wizard.save().create_invoices()
        deposit_bill = order.invoice_ids
        deposit_bill.invoice_date = fields.Date.today()
        deposit_bill.action_post()
        return order, deposit_bill

    def _imported_bill(self, order):
        self.line.quantity = 10.0
        self._resolve_product()
        self.line.import_purchase_line_id = order.order_line.filtered(
            lambda line: not line.is_deposit
        )
        action = self.document.action_generate_invoice()
        return self.env["account.move"].browse(action["res_id"])

    def _deduction(self, bill):
        return bill.invoice_line_ids.filtered(
            lambda line: line.purchase_line_id.is_deposit
        )

    def _terms(self, bill):
        return bill.line_ids.filtered(lambda line: line.display_type == "payment_term")

    def _payable(self, bill):
        return -sum(self._terms(bill).mapped("balance"))

    def _advance_balance(self, moves):
        return sum(
            moves.line_ids.filtered(
                lambda line: line.account_id == self.advance_account
            ).mapped("balance")
        )

    def test_imported_bill_deducts_the_deposit(self):
        order, deposit_bill = self._order_with_deposit(500.0)
        bill = self._imported_bill(order)

        deduction = self._deduction(bill)
        self.assertEqual(len(deduction), 1)
        self.assertFalse(deduction.fiscal_document_line_id)
        self.assertEqual(deduction.account_id, self.advance_account)
        self.assertAlmostEqual(deduction.balance, -500.0, 2)
        self.assertEqual(len(bill.fiscal_document_id.fiscal_line_ids), 1)
        financial = bill.amount_financial_total
        self.assertAlmostEqual(self._payable(bill), financial - 500.0, 2)

        bill.invoice_date = fields.Date.today()
        bill.action_post()
        self.assertEqual(bill.move_type, "in_invoice")
        self.assertAlmostEqual(bill.amount_residual, financial - 500.0, 2)
        self.assertAlmostEqual(self._advance_balance(deposit_bill | bill), 0.0, 2)
        self.assertEqual(order.order_line.filtered("is_deposit").qty_to_invoice, 0.0)

    def test_installments_of_the_document_share_the_net_amount(self):
        order, _deposit_bill = self._order_with_deposit(500.0)
        document_model = type(self.env["l10n_br_fiscal.document"])

        def installments(document):
            half = document.amount_financial_total / 2
            return [(date(2026, 2, 10), half), (date(2026, 3, 10), half)]

        with mock.patch.object(
            document_model, "_get_imported_installments", installments
        ):
            bill = self._imported_bill(order)
            net = bill.amount_financial_total - 500.0
            terms = self._terms(bill).sorted("date_maturity")
            self.assertEqual(len(terms), 2)
            self.assertAlmostEqual(-terms[0].balance, net / 2, 2)
            self.assertAlmostEqual(-terms[1].balance, net / 2, 2)
            bill.invoice_date = fields.Date.today()
            bill.action_post()
        self.assertAlmostEqual(bill.amount_residual, net, 2)

    def test_deposit_larger_than_the_bill_is_capped(self):
        order, _deposit_bill = self._order_with_deposit(5000.0)
        bill = self._imported_bill(order)

        financial = bill.amount_financial_total
        self.assertLess(financial, 5000.0)
        self.assertAlmostEqual(self._deduction(bill).balance, -financial, 2)
        self.assertAlmostEqual(self._payable(bill), 0.0, 2)
        bill.invoice_date = fields.Date.today()
        bill.action_post()
        self.assertEqual(bill.move_type, "in_invoice")
        deposit_line = order.order_line.filtered("is_deposit")
        self.assertAlmostEqual(
            deposit_line._get_deposit_remaining_amount(), 5000.0 - financial, 2
        )
        self.assertEqual(deposit_line.qty_to_invoice, -1.0)
