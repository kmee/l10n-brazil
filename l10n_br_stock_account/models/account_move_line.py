# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _get_billed_stock_moves(self):
        """Stock moves billed by these invoice lines."""
        return self.move_line_ids
