# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import datetime
from unittest import mock

from odoo import fields
from odoo.tests import tagged

from .common import TestBrPickingInvoicingCommon

T_DELIVERY = datetime(2026, 12, 30, 15, 0, 0)  # 12:00 BRT
T_2027 = datetime(2027, 1, 1, 15, 0, 0)


@tagged("post_install", "-at_install")
class TestRemapInvoiceOfDecemberDelivery(TestBrPickingInvoicingCommon):
    """The invoice of a delivery of December created in January is mapped
    again on the rules of January when it is posted."""

    def test_invoice_of_a_delivery_of_december_posted_in_2027(self):
        self._change_user_company(self.env.ref("l10n_br_base.empresa_lucro_presumido"))
        picking = self.env.ref("l10n_br_stock_account.lucro_presumido-picking_1")
        self.picking_move_state(picking)
        invoice = self.create_invoice_wizard(picking)
        self.assertTrue(invoice.invoice_line_ids.move_line_ids)
        # create_date comes from the transaction, not from a mocked clock:
        # the delivery was written in December, the invoice in January
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE stock_move SET create_date = %s WHERE id IN %s",
            (T_DELIVERY, tuple(invoice.invoice_line_ids.move_line_ids.ids)),
        )
        for table, ids in (
            ("account_move", invoice.ids),
            ("account_move_line", invoice.line_ids.ids),
            ("l10n_br_fiscal_document", invoice.fiscal_document_id.ids),
            (
                "l10n_br_fiscal_document_line",
                invoice.invoice_line_ids.fiscal_document_line_id.ids,
            ),
        ):
            self.env.cr.execute(
                f"UPDATE {table} SET create_date = %s WHERE id IN %s",  # noqa: S608
                (T_2027, tuple(ids) or (0,)),
            )
        self.env.invalidate_all()
        self.assertEqual(invoice._fiscal_mapping_date(), T_DELIVERY)
        invoice.fiscal_document_id.document_date = False
        with (
            mock.patch.object(fields.Datetime, "now", staticmethod(lambda *a: T_2027)),
            mock.patch.object(
                type(invoice), "_remap_fiscal_lines", autospec=True
            ) as remap,
        ):
            invoice._remap_fiscal_lines_on_post()
        remap.assert_called_once()
