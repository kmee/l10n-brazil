# Copyright (C) 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import logging

from odoo import Command
from odoo.tests import tagged

from odoo.addons.l10n_br_stock_account.tests.return_common import ReturnInvoiceCommon

_logger = logging.getLogger(__name__)


@tagged("post_install", "-at_install")
class TestPurchaseReturnInvoice(ReturnInvoiceCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.purchase_operation = cls._set_journal("fo_compras", "purchase")
        cls._set_journal("fo_devolucao_compras", "purchase")

    def _check_return(self, quantity):
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.partner.id,
                "company_id": self.company.id,
                "picking_type_id": self.warehouse.in_type_id.id,
                "fiscal_operation_id": self.purchase_operation.id,
                "order_line": [
                    Command.create(
                        {
                            "name": self.product.name,
                            "product_id": self.product.id,
                            "product_qty": 2,
                            "price_unit": 100.0,
                            "fiscal_operation_id": self.purchase_operation.id,
                        }
                    )
                ],
            }
        )
        order.button_confirm()
        picking = order.picking_ids
        picking.set_to_be_invoiced()
        self._validate(picking)
        bill = self._invoice_picking_bill(picking)
        by_stock = self._invoice_picking(self._return_picking(picking, quantity))
        result = self._summary(by_stock)
        _logger.info("SUMMARY purchase bill %s", self._summary(bill))
        _logger.info("SUMMARY purchase return qty=%s %s", quantity, result)
        if quantity == 2:
            refund = self._reverse(bill)
            self._check_reference(refund, bill)
            reversal = self._summary(refund)
            _logger.info("SUMMARY purchase reversal %s", reversal)
            self.assertEqual(result, reversal)
        else:
            self.assertEqual(result["total"], 100.0)
            self.assertEqual(result["icms_base"], 21.06)
            self.assertEqual(result["icms_value"], 4.0)
            self.assertEqual(result["receivable_payable"], 100.0)
        self._check_reference(by_stock, bill)

    def _invoice_picking_bill(self, picking):
        wizard = (
            self.env["stock.invoice.onshipping"]
            .with_context(active_ids=picking.ids, active_model=picking._name)
            .create({})
        )
        wizard.action_generate()
        bill = picking.invoice_ids
        bill.invoice_date = bill.date
        bill.document_number = "123"
        bill.document_key = "35261249190159000105550010000001231000001239"
        bill.action_post()
        return bill

    def test_return_of_purchase_total(self):
        self._check_return(2)

    def test_return_of_purchase_partial(self):
        self._check_return(1)
