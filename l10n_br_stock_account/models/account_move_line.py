# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _get_billed_stock_moves(self):
        """Stock moves billed by these invoice lines."""
        return self.move_line_ids

    def _get_returned_lines(self):
        returned_lines = super()._get_returned_lines()
        if returned_lines or self.move_id.move_type not in ("out_refund", "in_refund"):
            return returned_lines
        invoiced_lines = self.env["account.move.line"].sudo()
        # only for the taxes: the sale may be of another salesperson
        for stock_move in self.sudo().move_line_ids.origin_returned_move_id:
            invoiced_lines |= stock_move._get_invoiced_lines()
        return invoiced_lines.filtered(
            lambda line: line.move_id.state == "posted"
            and line.move_id.move_type in ("out_invoice", "in_invoice")
        )

    def _get_returned_document_date(self):
        date = super()._get_returned_document_date()
        if date:
            return date
        dates = [
            move._get_fiscal_reference_date()
            for move in self._get_returned_lines().move_id
        ]
        return max((date for date in dates if date), default=False)
