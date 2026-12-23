# Copyright (C) 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import logging

from odoo import Command
from odoo.tests import tagged

from odoo.addons.l10n_br_stock_account.tests.return_common import ReturnInvoiceCommon

_logger = logging.getLogger(__name__)


@tagged("post_install", "-at_install")
class TestSaleReturnInvoice(ReturnInvoiceCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sale_operation = cls._set_journal("fo_venda")
        cls._set_journal("fo_devolucao_venda")

    def _sale(self, policy, validate=True):
        self.company.sale_invoicing_policy = policy
        line = self.env.ref("l10n_br_fiscal.fo_venda_venda")
        order = self.env["sale.order"].create(
            {
                "partner_id": self.partner.id,
                "company_id": self.company.id,
                "warehouse_id": self.warehouse.id,
                "fiscal_operation_id": self.sale_operation.id,
                "order_line": [
                    Command.create(
                        {
                            "product_id": self.product.id,
                            "product_uom_qty": 2,
                            "price_unit": 100.0,
                            "fiscal_operation_id": self.sale_operation.id,
                            "fiscal_operation_line_id": line.id,
                        }
                    )
                ],
            }
        )
        order.action_confirm()
        picking = order.picking_ids
        if validate:
            self._validate(picking)
        return order, picking

    def _check_return(self, policy, quantity):
        order, picking = self._sale(policy)
        if policy == "sale_order":
            invoice = order._create_invoices()
            invoice.action_post()
        else:
            picking.set_to_be_invoiced()
            invoice = self._invoice_picking(picking)
        self._set_access_key(invoice)
        sale = self._summary(invoice)
        _logger.info("SUMMARY %s sale %s", policy, sale)
        self.assertEqual(sale["icms_base"], 42.11)
        self.assertEqual(sale["icms_value"], 8.0)
        self.assertEqual(sale["ibs_value"], 0.19)
        self.assertEqual(sale["cbs_value"], 1.73)
        self.assertEqual(sale["product_line"], 190.08)
        self.assertEqual(sale["receivable_payable"], 200.0)

        by_stock = self._invoice_picking(self._return_picking(picking, quantity))
        result = self._summary(by_stock)
        self._check_reference(by_stock, invoice)
        _logger.info("SUMMARY %s return qty=%s %s", policy, quantity, result)
        if quantity == 2:
            # The return from the invoice is the reference
            refund = self._reverse(invoice)
            self._check_reference(refund, invoice)
            reversal = self._summary(refund)
            _logger.info("SUMMARY %s reversal %s", policy, reversal)
            self.assertEqual(result, reversal)
        else:
            self.assertEqual(result["total"], 100.0)
            self.assertEqual(result["icms_base"], 21.06)
            self.assertEqual(result["icms_value"], 4.0)
            self.assertEqual(result["receivable_payable"], 100.0)
            self.assertAlmostEqual(
                result["product_line"],
                100.0 - 4.0 - result["ibs_value"] - result["cbs_value"],
                2,
            )

    def test_return_of_sale_invoiced_from_order_total(self):
        self._check_return("sale_order", 2)

    def test_return_of_sale_invoiced_from_order_partial(self):
        self._check_return("sale_order", 1)

    def test_return_of_sale_invoiced_from_delivery_total(self):
        self._check_return("stock_picking", 2)

    def test_return_of_sale_invoiced_from_delivery_partial(self):
        self._check_return("stock_picking", 1)

    def test_return_references_invoice_issued_before_delivery(self):
        self.company.sale_invoicing_policy = "sale_order"
        order, picking = self._sale("sale_order", validate=False)
        invoice = order._create_invoices()
        invoice.action_post()
        self._set_access_key(invoice)
        self._validate(picking)
        refund = self._invoice_picking(self._return_picking(picking, 2))
        self._check_reference(refund, invoice)

    def test_shipment_invoiced_from_delivery(self):
        """An outgoing shipment without order (Simples Remessa)."""
        self._check_shipment(100.0, 42.11, 8.0, 200.0)

    def test_shipment_without_price_invoiced_from_delivery(self):
        """A shipment without price is invoiced at the cost price."""
        self._check_shipment(0.0, 21.06, 4.0, 100.0)

    def _check_shipment(self, price_unit, icms_base, icms_value, total):
        operation = self._set_journal("fo_simples_remessa")
        picking = self.env["stock.picking"].create(
            {
                "partner_id": self.partner.id,
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.warehouse.lot_stock_id.id,
                "location_dest_id": self.env.ref("stock.stock_location_customers").id,
                "fiscal_operation_id": operation.id,
                "move_ids": [
                    Command.create(
                        {
                            "name": self.product.name,
                            "product_id": self.product.id,
                            "product_uom": self.product.uom_id.id,
                            "product_uom_qty": 2,
                            "price_unit": price_unit,
                            "fiscal_operation_id": operation.id,
                            "location_id": self.warehouse.lot_stock_id.id,
                            "location_dest_id": self.env.ref(
                                "stock.stock_location_customers"
                            ).id,
                        }
                    )
                ],
            }
        )
        picking.set_to_be_invoiced()
        self._validate(picking)
        result = self._summary(self._invoice_picking(picking))
        _logger.info("SUMMARY shipment %s", result)
        self.assertEqual(result["document_total"], total)
        self.assertEqual(result["icms_base"], icms_base)
        self.assertEqual(result["icms_value"], icms_value)
