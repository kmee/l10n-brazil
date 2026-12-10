# Copyright 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import Command, api, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _is_financial_only_line(self):
        """The line deducting a down payment is not part of the fiscal document
        (the invoice carries the full value of the goods), but it must lower
        the amount to pay and the accounting entry."""
        res = super()._is_financial_only_line()
        if res or self.display_type != "product" or self.fiscal_document_line_id:
            return res
        return any(self.sale_line_ids.mapped("is_downpayment"))

    @api.model
    def _is_fiscal_product_line_vals(self, values, move):
        """The line deducting a down payment does not get the fiscal operation of
        the invoice: it is not part of the fiscal document."""
        res = super()._is_fiscal_product_line_vals(values, move)
        if not res:
            return res
        sale_line_ids = []
        for command in values.get("sale_line_ids") or []:
            if command[0] == Command.LINK:
                sale_line_ids.append(command[1])
            elif command[0] == Command.SET:
                sale_line_ids.extend(command[2])
        sale_lines = self.env["sale.order.line"].browse(sale_line_ids)
        return not any(sale_lines.mapped("is_downpayment"))
