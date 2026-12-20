# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import api, models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _is_financial_only_line(self):
        """The line deducting a vendor deposit is not part of the fiscal
        document (the bill carries the full value of the goods), but it must
        lower the amount to pay and the accounting entry."""
        res = super()._is_financial_only_line()
        if res or self.display_type != "product" or self.fiscal_document_line_id:
            return res
        return bool(self.purchase_line_id.is_deposit)

    @api.model
    def _is_fiscal_product_line_vals(self, values, move):
        """The deposit deduction does not get the fiscal operation of the
        bill: with it the line would become a fiscal item with its own taxes
        and the entry would no longer balance."""
        purchase_line = self.env["purchase.order.line"].browse(
            values.get("purchase_line_id")
        )
        if purchase_line.is_deposit:
            return False
        return super()._is_fiscal_product_line_vals(values, move)
