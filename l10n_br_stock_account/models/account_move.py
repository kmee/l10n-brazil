# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _get_returned_moves(self):
        moves = super()._get_returned_moves()
        for stock_move in self.invoice_line_ids.move_line_ids.origin_returned_move_id:
            moves |= stock_move._get_invoiced_lines().move_id.filtered(
                lambda move: (
                    move.state == "posted"
                    and move.move_type in ("out_invoice", "in_invoice")
                )
            )
        return moves
