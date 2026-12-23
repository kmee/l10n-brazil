# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import models
from odoo.fields import Command
from odoo.tools import float_compare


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

    def _post_import_move_link(self, fiscal_document):
        res = super()._post_import_move_link(fiscal_document)
        if self.move_type in ("out_refund", "in_refund") and self.reversed_entry_id:
            self._link_returned_stock_moves()
        return res

    def _link_returned_stock_moves(self):
        """Bill, with an imported credit note, the return transfers waiting to be
        invoiced, so they are not credited again."""
        self.ensure_one()
        billed = self.reversed_entry_id.invoice_line_ids._get_billed_stock_moves()
        pending = billed.returned_move_ids.filtered(
            lambda m: m.state != "cancel" and m.invoice_state == "2binvoiced"
        ).sorted("id")
        linked = pending.browse()
        for line in self.invoice_line_ids.filtered(lambda ln: ln.product_id):
            uom = line.product_id.uom_id
            remaining = line._get_product_quantity()
            for stock_move in pending.filtered(
                lambda m, line=line: m.product_id == line.product_id
            ):
                quantity = stock_move.product_uom._compute_quantity(
                    stock_move.product_uom_qty, uom
                )
                if (
                    float_compare(quantity, remaining, precision_rounding=uom.rounding)
                    > 0
                ):
                    continue
                line.move_line_ids = [Command.link(stock_move.id)]
                remaining -= quantity
                pending -= stock_move
                linked |= stock_move
        if not linked:
            return
        linked._set_as_invoiced()
        pickings = linked.picking_id.filtered(
            lambda p: all(m.invoice_state != "2binvoiced" for m in p.move_ids)
        )
        if pickings:
            pickings._set_as_invoiced()

    def _get_imported_return_pickings(self):
        return self.filtered(
            lambda m: m.move_type in ("out_refund", "in_refund") and m.imported_document
        ).invoice_line_ids.move_line_ids.picking_id

    def button_cancel(self):
        pickings = self._get_imported_return_pickings()
        result = super().button_cancel()
        if pickings:
            pickings._set_as_2binvoiced()
        return result

    def button_draft(self):
        result = super().button_draft()
        pickings = self._get_imported_return_pickings()
        if pickings:
            pickings._set_as_invoiced()
        return result

    def unlink(self):
        pickings = self._get_imported_return_pickings()
        result = super().unlink()
        if pickings:
            pickings._set_as_2binvoiced()
        return result
