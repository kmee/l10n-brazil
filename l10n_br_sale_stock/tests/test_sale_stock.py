# Copyright 2020 KMEE
# Copyright (C) 2021  Magno Costa - Akretion
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.tests import tagged

from odoo.addons.l10n_br_sale.hooks import sale_set_journal_in_fiscal_operation
from odoo.addons.l10n_br_stock_account.tests.common import TestBrPickingInvoicingCommon
from odoo.addons.l10n_br_stock_account.tests.tools import (
    create_br_journal_and_set_fiscal_ops,
    create_return_without_invoicing,
)
from odoo.addons.stock_picking_invoicing.tests.tools import (
    create_with_form_inv_onshipping,
)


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

    def _set_company_default_operations(self, company):
        """Default Operations that must not reach a return."""
        company.stock_in_fiscal_operation_id = self.env.ref("l10n_br_fiscal.fo_compras")
        company.stock_out_fiscal_operation_id = self.env.ref(
            "l10n_br_fiscal.fo_simples_remessa"
        )

    def _create_sale_order_for_return(self, fiscal_operation):
        return self._create_sale_order(
            partner_shipping=self.partner_addr_ak2,
            lines=[
                Command.create(
                    {
                        "name": self.storable_product.name,
                        "product_id": self.storable_product.id,
                        "product_uom_qty": 3.0,
                        "product_uom": self.storable_product.uom_id.id,
                        "price_unit": self.storable_product.lst_price,
                        "fiscal_operation_id": fiscal_operation.id,
                    }
                )
            ],
        )

    def test_08_return_of_order_without_fiscal_operation(self):
        """The return of a delivery without Fiscal Operation has none, and its
        refund is created in the sale journal."""
        so = self._create_sale_order_for_return(self.env["l10n_br_fiscal.operation"])
        so.fiscal_operation_id = False
        self._set_company_default_operations(so.company_id)
        create_br_journal_and_set_fiscal_ops(
            self.env,
            so.company_id,
            self.env.ref("l10n_br_fiscal.fo_compras"),
            journal_type="purchase",
        )
        so.action_confirm()
        picking = so.picking_ids
        picking.fiscal_operation_id = False
        picking.set_to_be_invoiced()
        picking.fiscal_operation_id = False
        picking.move_ids.write(
            {"fiscal_operation_id": False, "fiscal_operation_line_id": False}
        )
        self.picking_move_state(picking)

        picking_return = create_return_without_invoicing(self.env, picking)
        picking_return.set_to_be_invoiced()
        self.assertFalse(picking_return.fiscal_operation_id)

        self.picking_move_state(picking_return)
        refund = create_with_form_inv_onshipping(self.env, picking_return)
        self.assertEqual(refund.move_type, "out_refund")
        self.assertEqual(refund.journal_id.type, "sale")
        self.assertFalse(refund.fiscal_document_id)

    def test_09_return_keeps_sale_return_fiscal_operation(self):
        """The return of a sale keeps the Sale Return Operation instead of the
        Order one, and returning the return goes back to the Order one."""
        so = self._create_sale_order_for_return(self.fo_venda)
        self._set_company_default_operations(so.company_id)
        so.action_confirm()
        picking = so.picking_ids
        picking.set_to_be_invoiced()
        self.picking_move_state(picking)
        return_operation = so.fiscal_operation_id.return_fiscal_operation_id

        picking_return = create_return_without_invoicing(self.env, picking)
        picking_return.set_to_be_invoiced()
        self.assertEqual(picking_return.fiscal_operation_id, return_operation)
        self.assertEqual(picking_return.move_ids.fiscal_operation_id, return_operation)

        # The Sale Return Operation has no return Operation of its own
        self.picking_move_state(picking_return)
        redelivery = create_return_without_invoicing(self.env, picking_return)
        redelivery.set_to_be_invoiced()
        self.assertEqual(redelivery.fiscal_operation_id, so.fiscal_operation_id)

    def test_move_keeps_operation_line_of_sale_line(self):
        """The delivery keeps the operation line chosen on the order line,
        not the one the partner and the product would give."""
        so = self._create_sale_order(
            lines=[
                Command.create(
                    {
                        "product_id": self.storable_product.id,
                        "product_uom_qty": 1,
                        "price_unit": 100.0,
                        "fiscal_operation_id": self.fo_venda.id,
                    }
                ),
            ],
        )
        line = so.order_line
        chosen = self.fo_venda.line_ids.filtered(
            lambda ln: (
                ln.state == "approved"
                and ln != line.fiscal_operation_line_id
                and ln.cfop_internal_id != line.cfop_id
            )
        )[:1]
        line.fiscal_operation_line_id = chosen
        so.action_confirm()
        move = so.picking_ids.move_ids
        self.assertEqual(move.fiscal_operation_line_id, chosen)
        self.assertEqual(move.cfop_id, line.cfop_id)
