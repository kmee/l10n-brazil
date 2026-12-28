# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.pdf import merge_pdf

from .payment_provider import BRBANK

# Context key: a boleto whose write-off waits to reach the bank still counts as the
# live boleto of its installment.
KEEP_WAITING_WRITE_OFF = "brbank_keep_waiting_write_off"


class AccountMove(models.Model):
    _inherit = "account.move"

    brbank_boleto_printable = fields.Boolean(compute="_compute_brbank_boleto_printable")
    brbank_hide_capture = fields.Boolean(
        compute="_compute_brbank_hide_capture",
        help="Every authorized transaction is a brbank title: the core Capture and "
        "Void buttons give way to Check at the bank and Write off at the bank.",
    )
    brbank_can_generate_boletos = fields.Boolean(
        compute="_compute_brbank_can_generate_boletos",
        help="A confirmed invoice with open installments without a live boleto.",
    )

    def _compute_brbank_hide_capture(self):
        for move in self:
            txs = move.authorized_transaction_ids
            move.brbank_hide_capture = bool(txs) and all(
                tx.provider_code == BRBANK for tx in txs
            )

    def _brbank_printable_transactions(self):
        """Live boletos of the invoice (Pix-only charges have no boleto)."""
        self.ensure_one()
        return self._boleto_report_transactions().filtered(
            lambda t: t.provider_code == BRBANK and (t.barcode or t.digitable_line)
        )

    def _compute_brbank_boleto_printable(self):
        for move in self:
            move.brbank_boleto_printable = bool(
                move.move_type == "out_invoice"
                and move.state == "posted"
                and move._brbank_printable_transactions()
            )

    def action_brbank_print_boletos(self):
        """One PDF with every live boleto of the invoice, attached to it."""
        self.ensure_one()
        pdfs = [
            base64.b64decode(tx.boleto_pdf)
            for tx in self._brbank_printable_transactions()
            if tx.boleto_pdf or tx._brbank_fetch_pdf(raise_reason=True)
        ]
        if not pdfs:
            raise UserError(_("No boleto of this invoice can be printed yet."))
        content = pdfs[0] if len(pdfs) == 1 else merge_pdf(pdfs)
        name = _("Boleto %s.pdf", self.name.replace("/", "-"))
        Attachment = self.env["ir.attachment"]
        attachment = Attachment.search(
            [
                ("res_model", "=", self._name),
                ("res_id", "=", self.id),
                ("name", "=", name),
            ],
            limit=1,
        )
        values = {"datas": base64.b64encode(content), "mimetype": "application/pdf"}
        if attachment:
            attachment.write(values)
        else:
            attachment = Attachment.create(
                dict(values, name=name, res_model=self._name, res_id=self.id)
            )
        return {
            "type": "ir.actions.act_url",
            "url": f"/web/content/{attachment.id}",
            "target": "new",
        }

    def _compute_invoice_date_due(self):
        """Core reads the payment term: an extended boleto would go back on the
        next reconciliation."""
        res = super()._compute_invoice_date_due()
        for move in self.filtered(lambda m: m.state == "posted" and m.transaction_ids):
            dates = move.due_line_ids.filtered("date_maturity").mapped("date_maturity")
            if dates:
                move.invoice_date_due = max(dates)
        return res

    def write(self, vals):
        """The bank instructions follow the payment mode of the invoice."""
        if "payment_mode_id" not in vals:
            return super().write(vals)
        with self.transaction_ids._brbank_keep_send_control():
            return super().write(vals)

    def button_draft(self):
        """A draft or canceled invoice charges nothing: its boletos leave the bank.
        Core's `button_cancel` of a posted invoice passes here too."""
        transactions = (
            self.sudo()
            .mapped("transaction_ids")
            .filtered(
                lambda t: t.provider_code == BRBANK
                and t.state in ("draft", "pending", "authorized")
            )
        )
        res = super().button_draft()
        transactions._brbank_queue_write_off(_("Invoice reset to draft or canceled."))
        return res

    def _boleto_get_active_transactions(self, moveline):
        """A boleto with its write-off queued no longer charges the installment:
        posting again issues a new one. With `KEEP_WAITING_WRITE_OFF` it still
        does: the write-off may be refused, and the boleto can be paid until the
        bank writes it off."""
        active = super()._boleto_get_active_transactions(moveline)
        if self.env.context.get(KEEP_WAITING_WRITE_OFF):
            return active
        return active.filtered(
            lambda t: t.provider_code != BRBANK or not t._brbank_pending_write_off()
        )

    def _brbank_waiting_write_off_transactions(self, installment):
        """Boletos of the installment whose write-off (held for a release, or
        queued) has not reached the bank: still payable."""
        self.ensure_one()
        return self.with_context(
            **{KEEP_WAITING_WRITE_OFF: True}
        )._boleto_get_active_transactions(
            installment
        ) - self._boleto_get_active_transactions(installment)

    def _brbank_without_queued_write_off(self, transactions):
        return transactions.filtered(
            lambda t: t.provider_code != BRBANK
            or not t.sudo()._brbank_pending_write_off()
        )

    def _boleto_portal_transactions(self):
        """A boleto waiting for its write-off (the BB refuses it in the first 30
        minutes) is no longer offered to the customer."""
        return self._brbank_without_queued_write_off(
            super()._boleto_portal_transactions()
        )

    def _boleto_report_transactions(self):
        return self._brbank_without_queued_write_off(
            super()._boleto_report_transactions()
        )

    def _boleto_prepare_transaction_values(self, installment, index):
        """Stable keys of the bank title: the idempotency key and the seu numero
        follow the installment and the attempt."""
        values = super()._boleto_prepare_transaction_values(installment, index)
        if self.payment_mode_id.payment_provider_id.sudo().code != BRBANK:
            return values
        attempt = len(
            self.transaction_ids.filtered(
                lambda t: t.move_line_id == installment and t.provider_code == BRBANK
            )
        )
        values.update(
            {
                "brbank_idempotency_key": self.env[
                    "payment.transaction"
                ]._brbank_new_idempotency_key(f"aml{installment.id}-{attempt}"),
                "brbank_seu_numero": f"{installment.id}{attempt:02d}",
            }
        )
        return values

    # === QUESTION BEFORE ISSUING === #

    def _brbank_asks_before_issue(self):
        self.ensure_one()
        mode = self.payment_mode_id
        return bool(
            mode.brbank_ask_before_issue
            and mode.generate_boletos_on_invoice
            and self._boleto_is_chargeable()
        )

    def _boleto_generate_on_post(self):
        """A payment mode that asks before issuing issues only with the answer
        (the form's question): posted from a batch, code or the API, the invoice
        waits for the Generate boletos button."""
        if not self.payment_mode_id.brbank_ask_before_issue:
            return super()._boleto_generate_on_post()
        return bool(
            super()._boleto_generate_on_post()
            and self.env.context.get("brbank_issue_boletos")
        )

    def action_post(self):
        """The form's Confirm button asks first when the payment mode says so.
        Other callers (sale, automations) get the invoice posted, as before."""
        context = self.env.context
        if context.get("brbank_ask_on_post") and not context.get(
            "brbank_issue_decided"
        ):
            asking = self.filtered(lambda m: m._brbank_asks_before_issue())
            if asking:
                return self._brbank_post_question_action(asking)
        return super().action_post()

    def _brbank_post_question_action(self, asking):
        question = self.env["l10n_br.boleto.post.question"].create(
            {
                "move_ids": [Command.set(self.ids)],
                "installment_count": len(
                    asking.line_ids.filtered(
                        lambda line: line.display_type == "payment_term"
                    )
                ),
            }
        )
        forwarded = ("validate_analytic", "disable_abnormal_invoice_detection")
        return {
            "name": _("Issue the boletos"),
            "type": "ir.actions.act_window",
            "res_model": question._name,
            "res_id": question.id,
            "view_mode": "form",
            "target": "new",
            "context": {
                key: self.env.context[key]
                for key in forwarded
                if key in self.env.context
            },
        }

    @api.depends(
        "state",
        "move_type",
        "payment_mode_id",
        "due_line_ids.reconciled",
        "transaction_ids.state",
    )
    def _compute_brbank_can_generate_boletos(self):
        for move in self:
            # A boleto waiting for its write-off can still be paid: no second one.
            keeping = move.with_context(**{KEEP_WAITING_WRITE_OFF: True})
            move.brbank_can_generate_boletos = bool(
                move.state == "posted"
                and move._boleto_is_chargeable()
                and move.payment_mode_id.generate_boletos_on_invoice
                and move.payment_mode_id.payment_provider_id.sudo().code == BRBANK
                and any(
                    not line.reconciled
                    and not keeping._boleto_get_active_transactions(line)
                    for line in move.due_line_ids
                )
            )

    def _brbank_check_no_waiting_write_off(self):
        """Refuse when every installment left without a boleto still has one
        waiting for its write-off: issuing would leave two payable boletos."""
        for move in self:
            missing = move.due_line_ids.filtered(
                lambda line, move=move: not line.reconciled
                and not move._boleto_get_active_transactions(line)
            )
            waiting = move.env["payment.transaction"]
            for line in missing:
                waiting |= move._brbank_waiting_write_off_transactions(line)
            if missing and len(waiting.move_line_id) == len(missing):
                raise UserError(
                    _(
                        "The boleto %(ref)s waits for its write-off to reach the "
                        "bank. Send or refuse the write-off first.",
                        ref=waiting[0].reference,
                    )
                )

    def action_brbank_generate_boletos(self):
        """Issue the boletos of the open installments that have none: an
        installment with a live boleto, or one waiting for its write-off, is
        skipped, so a second click issues nothing again."""
        self._brbank_check_no_waiting_write_off()
        transactions = self.env["payment.transaction"]
        for move in self.with_context(**{KEEP_WAITING_WRITE_OFF: True}):
            transactions |= move.generate_boletos()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "message": _("%s boletos issued.", len(transactions)),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }
