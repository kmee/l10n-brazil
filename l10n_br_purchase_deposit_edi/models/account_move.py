# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import Command, models


class AccountMove(models.Model):
    _inherit = "account.move"

    def _link_purchase_lines_from_import(self):
        res = super()._link_purchase_lines_from_import()
        self._add_purchase_deposit_deductions()
        return res

    def _add_purchase_deposit_deductions(self):
        """The bill of an imported document linked to purchase orders deducts
        what is left of their vendor deposits, as the bill created from the
        order does. The deduction stays out of the fiscal document; the
        installments of the document share the net amount to pay."""
        self.ensure_one()
        if self.move_type != "in_invoice" or not self.fiscal_operation_id:
            return
        billed = self.invoice_line_ids.purchase_line_id
        deposits = billed.order_id.order_line.filtered(
            lambda line: line._is_br_deposit()
            and line not in billed
            and line.qty_to_invoice < 0
        )
        if not deposits:
            return
        self.write(
            {
                "invoice_line_ids": [
                    Command.create(line._prepare_account_move_line(self))
                    for line in deposits
                ]
            }
        )
        self._cap_financial_only_deductions()
