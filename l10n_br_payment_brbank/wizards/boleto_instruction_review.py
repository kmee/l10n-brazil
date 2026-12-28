# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import api, fields, models

APPROVER_GROUP = "l10n_br_payment_brbank.group_brbank_instruction_approver"


class BoletoInstructionReview(models.TransientModel):
    """Shown right after an action held boleto instructions: who approves sends or
    refuses them at once; anyone else sees when they go to the bank."""

    _name = "l10n_br.boleto.instruction.review"
    _description = "Review of the Held Boleto Instructions"

    instruction_ids = fields.Many2many(
        comodel_name="l10n_br.boleto.instruction",
        relation="l10n_br_boleto_instruction_review_rel",
        column1="review_id",
        column2="instruction_id",
        string="Instructions",
    )
    send_mode = fields.Selection(
        selection=lambda self: self.env["account.payment.mode"]
        ._fields["brbank_instruction_send_mode"]
        ._description_selection(self.env),
        compute="_compute_send_mode",
    )
    release_time_text = fields.Char(compute="_compute_send_mode")
    can_decide = fields.Boolean(compute="_compute_can_decide")

    @api.depends("instruction_ids")
    def _compute_send_mode(self):
        now = fields.Datetime.now()
        for review in self:
            mode = review.instruction_ids[:1].payment_mode_id
            review.send_mode = mode.brbank_instruction_send_mode or "auto"
            review.release_time_text = (
                mode._brbank_next_release_text(now)
                if review.send_mode == "daily"
                else False
            )

    def _compute_can_decide(self):
        can_decide = self.env.user.has_group(APPROVER_GROUP)
        for review in self:
            review.can_decide = can_decide

    def _decide(self, method):
        held = self.instruction_ids.filtered(lambda i: i.state == "held")
        result = getattr(held, method)()
        result["params"]["next"] = {"type": "ir.actions.act_window_close"}
        return result

    def action_release(self):
        return self._decide("action_release")

    def action_refuse(self):
        return self._decide("action_refuse")
