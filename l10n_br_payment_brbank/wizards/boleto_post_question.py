# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class BoletoPostQuestion(models.TransientModel):
    """Asked when an invoice is confirmed in a payment mode that asks before
    issuing: issue its boletos now, or confirm it and issue them later with the
    Generate boletos button."""

    _name = "l10n_br.boleto.post.question"
    _description = "Question Before Issuing the Boletos of an Invoice"

    move_ids = fields.Many2many(
        comodel_name="account.move",
        relation="l10n_br_boleto_post_question_move_rel",
        column1="question_id",
        column2="move_id",
        string="Invoices",
    )
    installment_count = fields.Integer()

    def _post(self, issue):
        result = self.move_ids.with_context(
            brbank_issue_decided=True, brbank_issue_boletos=issue
        ).action_post()
        if isinstance(result, dict) and result.get("type") == "ir.actions.act_window":
            # Another confirmation step (core's abnormal invoice check): it posts
            # with the answer given here.
            result["context"] = dict(
                result.get("context") or {},
                brbank_issue_decided=True,
                brbank_issue_boletos=issue,
            )
            return result
        return result or {"type": "ir.actions.act_window_close"}

    def action_post_and_issue(self):
        return self._post(True)

    def action_post_only(self):
        return self._post(False)
