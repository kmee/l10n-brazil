# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import models


class PurchaseAdvancePaymentInv(models.TransientModel):
    _inherit = "purchase.advance.payment.inv"

    def _prepare_advance_purchase_line(self, order, product, tax_ids, amount):
        vals = super()._prepare_advance_purchase_line(order, product, tax_ids, amount)
        if order.fiscal_operation_id:
            # Taxes are on the fiscal document of the goods, not on the deposit
            vals["taxes_id"] = [(5, 0, 0)]
        return vals

    def _prepare_deposit_val(self, order, po_line, amount):
        vals = super()._prepare_deposit_val(order, po_line, amount)
        if order.fiscal_operation_id:
            for command in vals.get("invoice_line_ids", []):
                command[2]["tax_ids"] = [(5, 0, 0)]
        return vals
