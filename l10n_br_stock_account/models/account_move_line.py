# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _get_billed_stock_moves(self):
        """Stock moves billed by these invoice lines."""
        return self.move_line_ids

    def _get_returned_document_date(self):
        date = super()._get_returned_document_date()
        if date or self.move_id.move_type not in ("out_refund", "in_refund"):
            return date
        invoiced_lines = self.env["account.move.line"].sudo()
        # only a date: the sale may be of another salesperson
        for stock_move in self.sudo().move_line_ids.origin_returned_move_id:
            invoiced_lines |= stock_move._get_invoiced_lines()
        dates = invoiced_lines.move_id.filtered(
            lambda move: move.state == "posted"
            and move.move_type in ("out_invoice", "in_invoice")
        ).mapped("document_date")
        return max((date for date in dates if date), default=False)
