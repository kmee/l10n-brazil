# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _get_billed_stock_moves(self):
        # An order invoiced before the delivery has no link with the move
        return super()._get_billed_stock_moves() or self.sale_line_ids.move_ids
