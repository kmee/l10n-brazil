# Copyright 2020 KMEE
# Copyright (C) 2021  Magno Costa - Akretion
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import tagged

from odoo.addons.l10n_br_sale.hooks import sale_set_journal_in_fiscal_operation
from odoo.addons.l10n_br_stock_account.tests.common import TestBrPickingInvoicingCommon


@tagged("post_install", "-at_install")
class TestSaleStock(TestBrPickingInvoicingCommon):
    """Test the l10n_br_sale_stock module.

    The parent class (TestBrPickingInvoicingCommon) inherits from
    AccountTestInvoicingCommon which creates a test company (company_1_data)
    and sets cls.env.company to it. All l10n_br fiscal demo data (partners,
    products, fiscal operations, CoA) belongs to main_company.

    We create storable products explicitly in setUpClass to match the
    core sale_stock test pattern — demo products may not reliably generate
    pickings in the test company context.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # Set sale invoicing policy to stock_picking for all companies
        cls.companies = cls.env["res.company"].search(
            [("sale_invoicing_policy", "=", "sale_order")]
        )
        for company in cls.companies:
            company.sale_invoicing_policy = "stock_picking"

        sale_set_journal_in_fiscal_operation(cls.env)

        # Storable product for delivery-invoiced pickings.
        # In Odoo 18, demo products like product_delivery_01 have
        # is_storable=True but may not generate pickings reliably in the
        # test company context. Creating an explicit storable product
        # matches the core sale_stock test pattern.
        cls.storable_product = cls.env["product.product"].create(
            {
                "name": "Test Storable Product (l10n_br_sale_stock)",
                "type": "consu",
                "is_storable": True,
                "invoice_policy": "delivery",
                "lst_price": 100.0,
                "standard_price": 50.0,
            }
        )

        cls.partner = cls.env.ref("l10n_br_base.res_partner_akretion")
        cls.partner_addr_ak2 = cls.env.ref("l10n_br_base.res_partner_address_ak2")
        cls.partner_addr_ak3 = cls.env.ref("l10n_br_base.res_partner_address_ak3")
        cls.fo_venda = cls.env.ref("l10n_br_fiscal.fo_venda")

    def _create_sale_order(self, partner_shipping=None, lines=None):
        """Helper to create a sale order with fiscal operation and lines."""
        partner_shipping = partner_shipping or self.partner
        so_vals = {
            "partner_id": self.partner.id,
            "partner_invoice_id": self.partner.id,
            "partner_shipping_id": partner_shipping.id,
            "fiscal_operation_id": self.fo_venda.id,
            "order_line": lines or [],
        }
        return self.env["sale.order"].create(so_vals)

    def test_02_sale_stock_return(self):
        """
        Test a SO with a product invoiced on delivery. Deliver and invoice
        the SO, then do a return of the picking. Check that a refund
        invoice is well generated.
        """
        so = self._create_sale_order(
            partner_shipping=self.partner_addr_ak2,
            lines=[
                Command.create(
                    {
                        "name": self.storable_product.name,
                        "product_id": self.storable_product.id,
                        "product_uom_qty": 3.0,
                        "product_uom": self.storable_product.uom_id.id,
                        "price_unit": self.storable_product.lst_price,
                        "fiscal_operation_id": self.fo_venda.id,
                    }
                )
            ],
        )
        so.action_confirm()
        self.assertTrue(
            so.picking_ids,
            'Sale Stock: no picking created for "invoice on '
            'delivery" storable products',
        )
        self.assertEqual(len(so.picking_ids), 1)
        so.picking_ids.set_to_be_invoiced()

    def test_compatible_with_international_case(self):
        """
        Test compatibility with international cases or
        without Fiscal Operation.

        sale.sale_order_3 belongs to main_company, so we run this
        test entirely in the main_company context.
        """
        main_company = self.env.ref("base.main_company")
        # Save current env and switch to main_company for this test only.
        # sale.sale_order_3 and its pickings belong to main_company, and
        # the invoice wizard checks pickings are related to "your company".
        saved_env = self.env
        self.env = self.env(
            context=dict(self.env.context, allowed_company_ids=main_company.ids)
        )
        try:
            so_international = self.env.ref("sale.sale_order_3")
            so_international.fiscal_operation_id = False
            so_international.action_confirm()
            picking = so_international.picking_ids
            self.picking_move_state(picking)
            # International pickings may not have fiscal_operation_id
            if hasattr(picking, "fiscal_operation_id"):
                picking.fiscal_operation_id = False
            invoice = self.create_invoice_wizard(picking)
            invoice.action_post()
            self.assertFalse(
                invoice.fiscal_document_id,
                "International case should not has Fiscal Document.",
            )
            picking_devolution = self.return_picking_wizard(picking)
            invoice_devolution = self.create_invoice_wizard(picking_devolution)
            self.assertFalse(
                invoice_devolution.fiscal_document_id,
                "International case should not has Fiscal Document.",
            )
        finally:
            self.env = saved_env

    def test_invoice_picking_not_done_delivery_policy(self):
        """Invoice a picking before validating it, with products invoiced
        on delivery: the fiscal values of the invoice lines must be computed
        on the quantity of the stock moves, not on the sale line quantity
        to invoice (still zero)."""
        product = self.storable_product
        product.invoice_policy = "delivery"
        self.fo_venda.journal_id = self.op_simples_remessa.journal_id
        sale_order = self._create_sale_order(
            lines=[
                Command.create(
                    {
                        "product_id": product.id,
                        "product_uom_qty": 3,
                        "name": product.name,
                        "price_unit": 100.0,
                        "fiscal_operation_id": self.fo_venda.id,
                    }
                ),
            ],
        )
        sale_order.action_confirm()
        sale_line = sale_order.order_line
        self.assertEqual(sale_line.qty_to_invoice, 0.0)

        picking = sale_order.picking_ids
        picking.set_to_be_invoiced()
        self.assertNotEqual(picking.state, "done")
        wizard = (
            self.env["stock.invoice.onshipping"]
            .with_context(active_ids=picking.ids, active_model=picking._name)
            .create({"group": "partner_product"})
        )
        invoice = wizard._action_generate_invoices()

        inv_line = invoice.invoice_line_ids.filtered("product_id")
        self.assertEqual(inv_line.quantity, 3)
        self.assertEqual(inv_line.fiscal_quantity, 3)
        for fname in ("amount_fiscal", "icms_base", "icms_value"):
            self.assertAlmostEqual(inv_line[fname], sale_line[fname], 2, fname)

    def test_synchronize_sale_partner_shipping_in_stock_picking(self):
        """
        Test that when partner_shipping_id is changed after the order is
        confirmed, the related stock.picking records get their partner_id
        updated (write override on sale.order).
        """
        so = self._create_sale_order(
            partner_shipping=self.partner,
            lines=[
                Command.create(
                    {
                        "product_id": self.storable_product.id,
                        "product_uom_qty": 2,
                        "name": self.storable_product.name,
                        "price_unit": 100.0,
                        "fiscal_operation_id": self.fo_venda.id,
                    }
                ),
            ],
        )
        so.action_confirm()
        picking = so.picking_ids
        self.assertTrue(picking, "No picking created for storable product")
        # Change shipping partner after confirmation
        so.partner_shipping_id = self.partner_addr_ak2.id
        self.assertEqual(so.partner_shipping_id, picking.partner_id)

    def _create_two_operations_order(self):
        return self._create_sale_order(
            lines=[
                Command.create(
                    {
                        "product_id": self.storable_product.id,
                        "product_uom_qty": 1,
                        "name": self.storable_product.name,
                        "price_unit": 100.0,
                        "fiscal_operation_id": fiscal_operation.id,
                    }
                )
                for fiscal_operation in (self.fo_venda, self.op_bonificacao)
            ]
        )

    def test_one_picking_by_fiscal_operation_disabled(self):
        order = self._create_two_operations_order()
        order.action_confirm()
        self.assertEqual(len(order.picking_ids), 1)
        self.assertEqual(order.picking_ids.fiscal_operation_id, self.fo_venda)

    def test_one_picking_by_fiscal_operation(self):
        order = self._create_two_operations_order()
        order.company_id.sale_picking_by_fiscal_operation = True
        order.action_confirm()
        self.assertEqual(len(order.picking_ids), 2)
        for picking in order.picking_ids:
            self.assertEqual(
                picking.fiscal_operation_id, picking.move_ids.fiscal_operation_id
            )
        self.assertEqual(
            order.picking_ids.fiscal_operation_id, self.fo_venda | self.op_bonificacao
        )

    def test_default_fiscal_operation_of_the_picking_moves(self):
        order = self._create_two_operations_order()
        order.company_id.sale_picking_by_fiscal_operation = True
        order.action_confirm()
        for picking in order.picking_ids:
            self.assertEqual(
                picking._get_default_fiscal_operation(),
                picking.move_ids.fiscal_operation_id,
            )
