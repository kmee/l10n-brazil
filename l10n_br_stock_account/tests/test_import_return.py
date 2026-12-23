# Copyright (C) 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from .return_common import ReturnInvoiceCommon


@tagged("post_install", "-at_install")
class TestImportedReturnStock(ReturnInvoiceCommon):
    """The goods returned with the NF-e of the customer are also received with a
    return of the delivery: they are credited only once."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sale_operation = cls._set_journal("fo_venda")
        cls.return_operation = cls._set_journal("fo_devolucao_venda")

    def _sale(self):
        customers = self.env.ref("stock.stock_location_customers")
        picking = self.env["stock.picking"].create(
            {
                "partner_id": self.partner.id,
                "picking_type_id": self.warehouse.out_type_id.id,
                "location_id": self.warehouse.lot_stock_id.id,
                "location_dest_id": customers.id,
                "fiscal_operation_id": self.sale_operation.id,
                "move_ids": [
                    Command.create(
                        {
                            "name": self.product.name,
                            "product_id": self.product.id,
                            "product_uom": self.product.uom_id.id,
                            "product_uom_qty": 2,
                            "price_unit": 100.0,
                            "fiscal_operation_id": self.sale_operation.id,
                            "location_id": self.warehouse.lot_stock_id.id,
                            "location_dest_id": customers.id,
                        }
                    )
                ],
            }
        )
        picking.set_to_be_invoiced()
        self._validate(picking)
        invoice = self._invoice_picking(picking)
        self._set_access_key(invoice)
        return picking, invoice

    def _import_customer_return(self, invoice, quantity, number="901"):
        operation = self.return_operation
        document = self.env["l10n_br_fiscal.document"].create(
            {
                "company_id": self.company.id,
                "partner_id": self.partner.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "fiscal_operation_id": operation.id,
                "issuer": "partner",
                "imported_document": True,
                "document_serie": "1",
                "document_number": number,
                "document_date": invoice.fiscal_document_id.document_date,
                "fiscal_line_ids": [
                    Command.create(
                        {
                            "name": self.product.name,
                            "product_id": self.product.id,
                            "uom_id": self.product.uom_id.id,
                            "quantity": quantity,
                            "price_unit": 100.0,
                            "fiscal_operation_id": operation.id,
                            "fiscal_operation_line_id": operation.line_ids[0].id,
                        }
                    )
                ],
            }
        )
        move_type = document._get_import_move_type(invoice)
        self.assertEqual(move_type, "out_refund")
        form = self.env["account.move"].import_fiscal_document(
            document, move_type=move_type, reversed_entry=invoice
        )
        return self.env["account.move"].browse(form.id)

    def _pending_return(self, picking, quantity):
        return self._return_picking(picking, quantity)

    def test_imported_return_bills_the_pending_return(self):
        picking, invoice = self._sale()
        returned = self._pending_return(picking, 2)
        self.assertEqual(returned.invoice_state, "2binvoiced")

        refund = self._import_customer_return(invoice, 2)

        self.assertEqual(refund.reversed_entry_id, invoice)
        self.assertEqual(refund.invoice_line_ids.move_line_ids, returned.move_ids)
        self.assertEqual(returned.invoice_state, "invoiced")
        self.assertEqual(returned.move_ids.invoice_state, "invoiced")
        # a draft that is deleted releases the transfer
        refund.unlink()
        self.assertEqual(returned.invoice_state, "2binvoiced")

    def test_imported_return_of_a_credited_return_is_refused(self):
        picking, invoice = self._sale()
        self._invoice_picking(self._pending_return(picking, 2))
        with self.assertRaises(UserError):
            self._import_customer_return(invoice, 2)

    def test_return_of_an_imported_credit_is_not_invoiced_again(self):
        picking, invoice = self._sale()
        self._import_customer_return(invoice, 2)
        returned = self._pending_return(picking, 2)
        with self.assertRaises(UserError):
            self._invoice_picking(returned)

    def test_two_partial_returns(self):
        picking, invoice = self._sale()
        first = self._pending_return(picking, 1)
        refund = self._import_customer_return(invoice, 1)
        self.assertEqual(first.invoice_state, "invoiced")
        self.assertEqual(refund.invoice_line_ids.move_line_ids, first.move_ids)
        second = self._invoice_picking(self._pending_return(picking, 1))
        self.assertEqual(second.move_type, "out_refund")
