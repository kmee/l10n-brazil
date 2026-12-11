# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl-3.0.html)

from odoo import models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _fiscal_mapping_date(self):
        """The fiscal values of an invoice line created from a delivery are
        copied from the stock move, mapped when the delivery was written: the
        invoice of a delivery of December created in January was not mapped
        in January."""
        mapping_date = super()._fiscal_mapping_date()
        stock_moves = self.invoice_line_ids.move_line_ids
        if stock_moves:
            mapping_date = min([mapping_date] + stock_moves.mapped("create_date"))
        return mapping_date
