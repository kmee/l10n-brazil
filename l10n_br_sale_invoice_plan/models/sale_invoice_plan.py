# Copyright 2022 - TODAY, Marcel Savegnago <marcel.savegnago@escodoo.com.br>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import models


class SaleInvoicePlan(models.Model):
    _inherit = "sale.invoice.plan"

    def _compute_new_invoice_quantity(self, invoice_move):
        result = super()._compute_new_invoice_quantity(invoice_move=invoice_move)

        if invoice_move:
            for line in invoice_move.invoice_line_ids:
                line.write({"fiscal_quantity": line.quantity})
            if self.last and self.sale_id.fiscal_operation_id:
                self._deduct_downpayment_left(invoice_move)
        return result

    def _deduct_downpayment_left(self, invoice_move):
        """The last installment is left to the standard computation, which
        deducts the whole down payment again: the down payment line counts as
        invoiced while any part of it is still to deduct. Deduct only what the
        previous installments left."""
        move = invoice_move.with_context(check_move_validity=False)
        for line in move.invoice_line_ids.filtered(
            lambda ln: ln.display_type == "product" and ln.quantity < 0
        ):
            order_line = line.sale_line_ids[:1]
            if not order_line.is_downpayment:
                continue
            left = 0.0
            for inv_line in order_line.invoice_lines:
                other_move = inv_line.move_id
                if other_move == invoice_move or other_move.state == "cancel":
                    continue
                sign = 1 if other_move.move_type == "out_invoice" else -1
                left += sign * inv_line.price_subtotal
            line.write({"quantity": -1.0, "price_unit": left})
