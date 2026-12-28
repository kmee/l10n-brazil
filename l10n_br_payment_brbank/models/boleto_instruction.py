# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import json
import logging
from datetime import timedelta
from decimal import Decimal

from brbank import Instrucao, TipoInstrucao
from brbank.erros import Duplicado, ErroBrbank, Indisponivel, NaoSuportado, Validacao
from psycopg2.errors import LockNotAvailable

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date
from odoo.tools.misc import format_amount

from .payment_provider import BRBANK, CREDENTIAL_ERRORS, TXID_CONTEXT

_logger = logging.getLogger(__name__)

COMMANDS = {
    "prorrogacao": TipoInstrucao.PRORROGACAO,
    "abatimento": TipoInstrucao.ABATIMENTO,
    "protesto": TipoInstrucao.PROTESTO,
    "baixa": TipoInstrucao.BAIXA,
}
# What a held, refused or approved instruction sends or records: only an approver
# changes it.
DECISION_FIELDS = (
    "state",
    "transaction_id",
    "command",
    "amount",
    "new_due_date",
    "paid_by_other_means",
    "idempotency_key",
    "decided_by_id",
    "decided_on",
)
APPROVER_GROUP = "l10n_br_payment_brbank.group_brbank_instruction_approver"


class BoletoInstruction(models.Model):
    """A command sent to the bank about a registered title, with its answer."""

    _name = "l10n_br.boleto.instruction"
    _description = "Boleto Bank Instruction"
    _order = "id desc"

    name = fields.Char(compute="_compute_name", store=True)
    transaction_id = fields.Many2one(
        comodel_name="payment.transaction",
        string="Transaction",
        required=True,
        ondelete="cascade",
        index=True,
        domain=[("provider_code", "=", BRBANK)],
    )
    provider_id = fields.Many2one(related="transaction_id.provider_id", store=True)
    company_id = fields.Many2one(related="transaction_id.company_id", store=True)
    currency_id = fields.Many2one(related="transaction_id.currency_id")
    command = fields.Selection(selection="_selection_command", required=True)
    new_due_date = fields.Date()
    amount = fields.Monetary(string="Rebate Amount", currency_field="currency_id")
    paid_by_other_means = fields.Boolean(
        readonly=True,
        copy=False,
        help="Rebate of what was settled on the installment by other means (a "
        "payment, a credit note): the open amount is already lower, so no credit "
        "note is posted.",
    )
    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("held", "Awaiting release"),
            ("refused", "Refused"),
            ("done", "Accepted"),
            ("rejected", "Rejected"),
            ("error", "Error"),
            ("cancel", "Not Needed"),
        ],
        default="draft",
        required=True,
        readonly=True,
        copy=False,
    )
    payment_mode_id = fields.Many2one(
        comodel_name="account.payment.mode",
        compute="_compute_payment_mode_id",
        store=True,
        help="Payment mode of the invoice: its send mode decides whether the "
        "automatic instructions go to the bank at once or wait for a release.",
    )
    decided_by_id = fields.Many2one(
        comodel_name="res.users", string="Decided By", readonly=True, copy=False
    )
    decided_on = fields.Datetime(readonly=True, copy=False)
    idempotency_key = fields.Char(readonly=True, copy=False, index=True)
    result_message = fields.Char(string="Result", readonly=True, copy=False)
    credential_refusals = fields.Integer(
        string="Refused Credentials",
        readonly=True,
        copy=False,
        help="Times the bank refused the credentials of the connection while "
        "sending this instruction. The instruction stays queued until the limit, "
        "then stops in Error and a person is asked to check the connection.",
    )
    bank_response = fields.Text(
        readonly=True,
        copy=False,
        groups="base.group_no_one",
        help="Answer of the bank, masked: no personal data, no secret.",
    )

    _sql_constraints = [
        (
            "idempotency_key_unique",
            "unique(idempotency_key)",
            "The idempotency key of a bank instruction must be unique.",
        )
    ]

    @api.model
    def _selection_command(self):
        return [
            ("prorrogacao", _("Due date extension")),
            ("abatimento", _("Rebate")),
            ("protesto", _("Protest")),
            ("baixa", _("Write-off")),
        ]

    @api.depends("transaction_id.reference", "command")
    def _compute_name(self):
        labels = dict(self._fields["command"]._description_selection(self.env))
        for instruction in self:
            instruction.name = "{} - {}".format(
                instruction.transaction_id.reference or "",
                labels.get(instruction.command, ""),
            )

    @api.depends(
        "transaction_id.move_line_id.move_id.payment_mode_id",
        "transaction_id.invoice_ids.payment_mode_id",
    )
    def _compute_payment_mode_id(self):
        for instruction in self:
            transaction = instruction.transaction_id
            instruction.payment_mode_id = (
                transaction._brbank_invoice().payment_mode_id if transaction else False
            )

    @api.constrains("command", "new_due_date", "amount")
    def _check_command_values(self):
        for instruction in self:
            if instruction.command == "prorrogacao" and not instruction.new_due_date:
                raise ValidationError(_("A due date extension needs the new date."))
            if instruction.command == "abatimento" and (
                instruction.currency_id.compare_amounts(instruction.amount, 0) <= 0
                or instruction.currency_id.compare_amounts(
                    instruction.amount, instruction.transaction_id.amount
                )
                >= 0
            ):
                raise ValidationError(
                    _("The rebate must be above zero and below the boleto amount.")
                )

    @api.model_create_multi
    def create(self, vals_list):
        """Only an approver creates an instruction already decided, or already in
        the queue of a payment mode that asks for a release."""
        instructions = super().create(vals_list)
        # On the records, not on the values: the context may bring defaults.
        if not self.env.su and any(
            i.state != "draft"
            or i.decided_by_id
            or i.decided_on
            or i._brbank_is_queued_for_release()
            for i in instructions
        ):
            self._brbank_check_approver()
        return instructions

    def write(self, vals):
        """Only an approver records a decision, or changes what was decided or what
        the queue sends: the views are not the only way in. The module itself holds
        and sends as superuser."""
        if self.env.su:
            return super().write(vals)
        if any(i._brbank_write_needs_approver(vals) for i in self):
            self._brbank_check_approver()
        res = super().write(vals)
        if "transaction_id" in vals and any(
            i._brbank_is_queued_for_release() for i in self
        ):
            # Moved from a boleto of an automatic payment mode.
            self._brbank_check_approver()
        return res

    def _brbank_write_needs_approver(self, vals):
        self.ensure_one()
        if any(n in vals for n in ("decided_by_id", "decided_on", "payment_mode_id")):
            return True
        if self.state in ("held", "refused") or self._brbank_is_queued_for_release():
            return any(name in vals for name in DECISION_FIELDS)
        # The reconciliation cron sends every draft that has an idempotency key.
        return self._brbank_send_mode() != "auto" and (
            "state" in vals or "idempotency_key" in vals
        )

    def _brbank_is_queued_for_release(self):
        """In the queue of the cron, in a payment mode that asks for a release."""
        self.ensure_one()
        return bool(
            self.state == "draft"
            and self.idempotency_key
            and self._brbank_send_mode() != "auto"
        )

    def _prepare_instrucao(self):
        self.ensure_one()
        return Instrucao(
            chave_idempotencia=self.idempotency_key,
            tipo=COMMANDS[self.command],
            nova_data_vencimento=self.new_due_date or None,
            valor=Decimal(f"{self.amount:.2f}") if self.amount else None,
        )

    def _check_can_send(self):
        """Refuse before the call: what the bank accepts cannot be undone here."""
        self.ensure_one()
        if self.state != "draft":
            raise UserError(_("Only a draft instruction can be sent."))
        transaction = self.transaction_id
        if (
            transaction.provider_code != BRBANK
            or not transaction.provider_reference
            or transaction.state != "authorized"
        ):
            raise UserError(_("The boleto is not registered at the bank."))
        if self.command not in transaction._brbank_available_commands():
            raise UserError(
                _("The bank of this provider does not accept this instruction.")
            )
        installment = transaction.move_line_id
        if self.command == "abatimento" and installment and self.paid_by_other_means:
            residual = abs(transaction._boleto_installment_residual(installment))
            if self.currency_id.compare_amounts(
                transaction.amount - self.amount, residual
            ):
                raise UserError(
                    _(
                        "The open amount of the installment changed since the "
                        "rebate was queued."
                    )
                )
        elif self.command == "abatimento" and installment:
            provider = transaction.provider_id.sudo()
            if not provider.brbank_rebate_account_id:
                raise UserError(
                    _(
                        "Set the rebate account of the payment provider %s before "
                        "sending a rebate.",
                        provider.name,
                    )
                )
            residual = abs(
                self.transaction_id._boleto_installment_residual(installment)
            )
            if self.currency_id.compare_amounts(self.amount, residual) >= 0:
                raise UserError(
                    _("The rebate must be below the open amount of the installment.")
                )

    def action_send(self):
        """Send the instruction to the bank and record its answer."""
        self.ensure_one()
        self._brbank_check_may_send()
        self._check_can_send()
        transaction = self.transaction_id
        if not self.idempotency_key:
            self.idempotency_key = transaction._brbank_new_idempotency_key(
                f"instr{self.id}"
            )
        reference = transaction.provider_reference
        provider = transaction.provider_id.sudo().with_context(
            **{TXID_CONTEXT: {reference: transaction.txid}}
        )
        registered = None
        try:
            if self.command == "baixa":
                registered = provider._brbank_run(
                    lambda adapter: adapter.baixar_titulo(reference)
                )
            else:
                instrucao = self._prepare_instrucao()
                registered = provider._brbank_run(
                    lambda adapter: adapter.enviar_instrucao(reference, instrucao)
                )
        except Duplicado:
            # Accepted by an earlier call whose answer never reached Odoo.
            self.write(
                {
                    "state": "done",
                    "result_message": _("The bank had already applied it."),
                }
            )
        except CREDENTIAL_ERRORS as error:
            # Before Validacao: a refused token says nothing about the boleto.
            return self._postpone_for_credentials(error)
        except Indisponivel as error:
            self.result_message = _(
                "Bank unavailable, Odoo sends it again by itself: %s", error
            )
            return self._notify(self.result_message, "warning")
        except (NaoSuportado, Validacao) as error:
            self._record_failure("rejected", error)
            return self._notify(self.result_message, "danger")
        except ErroBrbank as error:
            self._record_failure("error", error)
            return self._notify(self.result_message, "danger")
        else:
            self.write({"state": "done", "result_message": _("Accepted by the bank.")})
            self.sudo().bank_response = json.dumps(
                registered.resposta_bruta, default=str, sort_keys=True
            )
        return self._apply_acceptance(registered)

    def _postpone_for_credentials(self, error):
        """The bank refused the credentials of the connection, not the instruction:
        keep it queued (the reconciliation cron sends it again) and, after the
        limit, stop in Error and ask a person to check the connection."""
        self.ensure_one()
        transaction = self.transaction_id
        provider = transaction.provider_id.sudo()
        reason = provider._brbank_credential_refusal_reason(error)
        refusals = self.credential_refusals + 1
        limit = provider._brbank_credential_refusal_limit()
        _logger.info(
            "brbank: instruction %s: credentials refused (%s of %s)",
            self.id,
            refusals,
            limit,
        )
        self.sudo().bank_response = json.dumps(
            getattr(error, "resposta_bruta", None), default=str
        )
        if refusals < limit:
            self.write(
                {
                    "credential_refusals": refusals,
                    "result_message": _(
                        "%(reason)s The instruction stays queued and Odoo sends it "
                        "again by itself (attempt %(count)s of %(limit)s).",
                        reason=reason,
                        count=refusals,
                        limit=limit,
                    ),
                }
            )
            return self._notify(self.result_message, "warning")
        message = _(
            "%(reason)s Odoo tried the instruction %(name)s %(count)s times and "
            "stopped. Check the credentials of the bank connection (client id, "
            "secret, certificate, consent), then send the instruction again from "
            "its form.",
            reason=reason,
            name=self.name,
            count=refusals,
        )
        if self.command == "baixa":
            message += " " + _(
                "Until then the boleto %s stays open at the bank and can still be "
                "paid.",
                transaction.reference,
            )
        self.write(
            {
                "state": "error",
                "credential_refusals": refusals,
                "result_message": message,
            }
        )
        try:
            with self.env.cr.savepoint():
                transaction._brbank_ask_a_person(
                    message, _("Bank connection credentials refused")
                )
        except Exception as report_error:
            _logger.warning(
                "brbank: instruction %s not reported on the invoice: %s",
                self.id,
                report_error,
            )
        return self._notify(message, "danger")

    def _stopped_for_credentials(self):
        """Stopped after the refused credentials: a person was already asked."""
        self.ensure_one()
        return self.state == "error" and self.credential_refusals >= (
            self.transaction_id.provider_id.sudo()._brbank_credential_refusal_limit()
        )

    def action_send_again(self):
        """Send again an instruction stopped by refused credentials, once a person
        fixed the bank connection: same idempotency key, so never applied twice."""
        self.ensure_one()
        self._brbank_check_may_send()
        if self.state != "error" or not self.credential_refusals:
            raise UserError(
                _(
                    "Only an instruction stopped by refused credentials can be "
                    "sent again."
                )
            )
        self.write({"state": "draft", "credential_refusals": 0})
        return self.action_send()

    def _apply_acceptance(self, registered):
        """The bank already did it: a local failure is reported, never raised."""
        self.ensure_one()
        transaction = self.transaction_id
        try:
            with self.env.cr.savepoint():
                if self.command == "prorrogacao":
                    transaction.due_date = self.new_due_date
                elif self.command == "abatimento":
                    transaction.amount -= self.amount
                if self.command in ("prorrogacao", "abatimento"):
                    # The stored PDF shows the old due date or amount: the next
                    # print fetches it from the bank or draws it again.
                    transaction.boleto_pdf = False
        except Exception as error:
            return self._report_local_failure(error)
        # Invoice effect first: a title answered as paid would close the installment
        # before the rebate credit note.
        invoice_error = None
        try:
            with self.env.cr.savepoint():
                self._apply_to_invoice()
        except Exception as error:
            invoice_error = error
        try:
            with self.env.cr.savepoint():
                if registered:
                    transaction._brbank_apply_registered(registered)
        except Exception as error:
            return self._report_local_failure(error)
        if invoice_error:
            return self._report_local_failure(invoice_error)
        if not registered:
            transaction._brbank_cron_step(lambda tx: tx._brbank_sync_from_bank())
        if self.command == "baixa" and transaction.state == "authorized":
            # Some banks (the BB) report the write-off only on the next day: the
            # boleto leaves the invoice and the portal now, as the bank accepted it.
            transaction.sudo().with_context(payment_backend_action=True)._set_canceled(
                _("Write-off accepted by the bank.")
            )
            transaction._brbank_post_written_off()
        return True

    def _apply_to_invoice(self):
        self.ensure_one()
        installment = self.transaction_id.move_line_id
        if not installment:
            return
        if self.command == "prorrogacao":
            self._apply_due_date(installment)
        elif self.command == "abatimento" and self.paid_by_other_means:
            installment.move_id.message_post(
                body=_(
                    "The bank accepted a rebate of %(amount)s on the boleto %(ref)s: "
                    "it now charges %(charged)s, the open amount of the installment.",
                    amount=format_amount(self.env, self.amount, self.currency_id),
                    ref=self.transaction_id.reference,
                    charged=format_amount(
                        self.env, self.transaction_id.amount, self.currency_id
                    ),
                )
            )
        elif self.command == "abatimento":
            self._post_rebate_credit_note(installment)

    def _apply_due_date(self, installment):
        old_date = installment.date_maturity
        installment._brbank_set_due_date(self.new_due_date)
        installment.move_id.message_post(
            body=_(
                "The bank accepted the new due date of the boleto %(ref)s: "
                "%(old)s -> %(new)s.",
                ref=self.transaction_id.reference,
                old=format_date(self.env, old_date),
                new=format_date(self.env, self.new_due_date),
            )
        )

    def _prepare_rebate_credit_note(self, installment):
        """A plain entry, not a reversal: no fiscal operation, no taxes, and core
        would reconcile a reversal with the oldest installment."""
        invoice = installment.move_id
        transaction = self.transaction_id
        reference = transaction.reference
        account = transaction.provider_id.sudo().brbank_rebate_account_id
        return {
            "move_type": "out_refund",
            "partner_id": invoice.partner_id.id,
            "journal_id": invoice.journal_id.id,
            "currency_id": transaction.currency_id.id,
            "invoice_date": fields.Date.context_today(self),
            "invoice_origin": invoice.name,
            "ref": _("Rebate of the boleto %s", reference),
            "fiscal_position_id": False,
            "invoice_payment_term_id": False,
            # A payment mode that issues boletos would charge the credit note.
            "payment_mode_id": False,
            "invoice_line_ids": [
                Command.create(
                    {
                        "name": _("Rebate of the boleto %s", reference),
                        "account_id": account.id,
                        "quantity": 1,
                        "price_unit": self.amount,
                        "tax_ids": [Command.clear()],
                    }
                )
            ],
        }

    def _post_rebate_credit_note(self, installment):
        invoice = installment.move_id
        credit_note = (
            self.env["account.move"]
            .with_company(invoice.company_id)
            .create(self._prepare_rebate_credit_note(installment))
        )
        receivable = credit_note.line_ids.filtered(
            lambda line: line.display_type == "payment_term"
        )
        receivable.account_id = installment.account_id
        credit_note.action_post()
        (receivable + installment).with_context(
            **self.transaction_id._boleto_reconcile_context(installment)
        ).reconcile()
        invoice.message_post(
            body=_(
                "The bank accepted a rebate of %(amount)s on the boleto %(ref)s: "
                "credit note %(note)s.",
                amount=format_amount(self.env, self.amount, self.currency_id),
                ref=self.transaction_id.reference,
                note=credit_note.name,
            )
        )
        return credit_note

    def _report_local_failure(self, error):
        """Keep the record of the acceptance and ask a person to finish the job."""
        _logger.warning(
            "brbank: instruction %s accepted by the bank, not applied here: %s",
            self.id,
            error,
        )
        message = _(
            "The bank accepted the instruction %(name)s, but Odoo could not apply "
            "it to the invoice: %(error)s. Apply it by hand.",
            name=self.name,
            error=error,
        )
        self.result_message = message
        try:
            with self.env.cr.savepoint():
                self.transaction_id._brbank_ask_a_person(
                    message, _("Bank instruction not applied to the invoice")
                )
        except Exception as report_error:
            _logger.warning(
                "brbank: instruction %s not reported on the invoice: %s",
                self.id,
                report_error,
            )
        return self._notify(message, "danger")

    def _record_failure(self, state, error):
        self.write({"state": state, "result_message": str(error)})
        self.sudo().bank_response = json.dumps(
            getattr(error, "resposta_bruta", None), default=str
        )

    def _notify(self, message, kind):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"message": message, "type": kind, "sticky": False},
        }

    # === RELEASE === #

    def _brbank_check_approver(self):
        """Only who approves boleto instructions releases or refuses them."""
        if not self.env.user.has_group(APPROVER_GROUP):
            raise AccessError(
                _("Only who approves boleto instructions can send or refuse them.")
            )

    def _brbank_check_may_send(self):
        """Outside the automatic send mode, only an approver, or Odoo itself
        (crons, the release), sends: the buttons are not the only way in."""
        if not self.env.su and any(i._brbank_send_mode() != "auto" for i in self):
            self._brbank_check_approver()

    def _brbank_held_to_decide(self):
        held = self.filtered(lambda i: i.state == "held")
        if not held:
            raise UserError(_("Only an instruction awaiting release can be decided."))
        return held

    def action_release(self):
        """Send the held instructions now: the queue checks the bank first and
        cancels what is no longer needed."""
        self._brbank_check_approver()
        held = self._brbank_held_to_decide()._brbank_release(self.env.user)
        failed = held.filtered(lambda i: i.state not in ("done", "cancel"))
        if failed:
            last = failed[-1]
            return self._notify(
                last.result_message or _("The instruction %s was not sent.", last.name),
                "warning" if last.state == "draft" else "danger",
            )
        sent = held.filtered(lambda i: i.state == "done")
        message = _("%s instructions sent to the bank.", len(sent))
        not_needed = held - sent
        if not_needed:
            message += " " + _(
                "%s no longer needed: the boleto already left the bank.",
                len(not_needed),
            )
        return self._notify(message, "success")

    def _brbank_release(self, user, decided_on=None):
        """Take the held instructions out of held, as decided by `user`, and send
        them: the queue checks the bank first and cancels what is no longer
        needed. Return them, oldest first."""
        self._brbank_lock_for_decision()
        # Oldest first: the list is shown, and selected, newest first.
        held = self.filtered(lambda i: i.state == "held").sorted("id")
        held.write(
            {
                "state": "draft",
                "decided_by_id": user.id,
                "decided_on": decided_on or fields.Datetime.now(),
            }
        )
        held.flush_recordset()
        held._send_queued()
        return held

    def _brbank_lock_for_decision(self):
        """Lock the instructions being decided, before any bank call: a second
        decision at the same time (a refuse, a double Send now, the cron) fails
        here instead of sending or refusing them twice."""
        if not self:
            return
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    "SELECT id FROM l10n_br_boleto_instruction "
                    "WHERE id IN %s FOR UPDATE NOWAIT",
                    [tuple(self.ids)],
                )
        except LockNotAvailable as error:
            raise UserError(
                _(
                    "Another user is deciding these instructions right now; try "
                    "again."
                )
            ) from error
        # Decided by someone else since they were read?
        self.invalidate_recordset(["state"])

    def action_refuse(self):
        """Refuse the held instructions: nothing goes to the bank and nothing is
        undone here; a person is asked to settle the boleto by hand."""
        self._brbank_check_approver()
        self._brbank_lock_for_decision()
        held = self._brbank_held_to_decide()
        user = self.env.user
        held.write(
            {
                "state": "refused",
                "decided_by_id": user.id,
                "decided_on": fields.Datetime.now(),
                "result_message": _("Refused by %s.", user.name),
            }
        )
        for instruction in held:
            instruction.transaction_id._brbank_ask_a_person(
                instruction._brbank_refusal_message(user),
                _("Boleto instruction refused"),
            )
        return self._notify(
            _(
                "%s instructions refused: the boletos stay open at the bank.",
                len(held),
            ),
            "warning",
        )

    def _brbank_refusal_message(self, user):
        """What was refused and what stays as it was: nothing went to the bank."""
        self.ensure_one()
        transaction = self.transaction_id
        values = {"ref": transaction.reference, "user": user.name}
        if self.command == "baixa":
            installment = transaction.move_line_id
            newer = (
                installment.move_id.sudo()._boleto_get_active_transactions(installment)
                - transaction
                if installment
                else transaction.browse()
            )
            if newer:
                return _(
                    "The write-off of the boleto %(ref)s was refused by %(user)s: "
                    "the boleto is still open at the bank, and the installment also "
                    "has the newer boleto %(new)s, so both boletos can be paid.",
                    new=", ".join(newer.mapped("reference")),
                    **values,
                )
            return _(
                "The write-off of the boleto %(ref)s was refused by %(user)s: the "
                "boleto is still open at the bank and can be paid.",
                **values,
            )
        if self.command == "abatimento":
            return _(
                "The rebate of %(amount)s on the boleto %(ref)s was refused by "
                "%(user)s: the boleto still charges %(charged)s.",
                amount=format_amount(self.env, self.amount, self.currency_id),
                charged=format_amount(
                    self.env, transaction.amount, transaction.currency_id
                ),
                **values,
            )
        if self.command == "prorrogacao":
            return _(
                "The new due date %(new)s of the boleto %(ref)s was refused by "
                "%(user)s: the boleto still falls due on %(old)s.",
                new=format_date(self.env, self.new_due_date),
                old=format_date(self.env, transaction.due_date),
                **values,
            )
        if self.command == "protesto":
            return _(
                "The protest of the boleto %(ref)s was refused by %(user)s: the "
                "boleto was not sent to protest and is still open at the bank.",
                **values,
            )
        labels = dict(self._fields["command"]._description_selection(self.env))
        return _(
            "The instruction %(command)s of the boleto %(ref)s was refused by "
            "%(user)s: nothing went to the bank, and the boleto is as it was.",
            command=labels.get(self.command, self.command),
            **values,
        )

    # === END OF THE DAY === #

    @api.model
    def _cron_brbank_held_instructions(self, now=None):
        """Send at the end of the day what the `daily` payment modes held before
        their sending time, and remind the approvers of what is still held, in the
        `approval` payment modes too.
        Every day, weekends and holidays included."""
        now = now or fields.Datetime.now()
        user = self.env.user
        # The cron user is not an approver: the release is the configured one.
        Instruction = self.sudo()
        modes = (
            self.env["account.payment.mode"]
            .sudo()
            .search([("brbank_instruction_send_mode", "in", ("daily", "approval"))])
        )
        for mode in modes:
            try:
                # One payment mode failing leaves the others and their reminders.
                with self.env.cr.savepoint():
                    if mode.brbank_instruction_send_mode == "daily":
                        Instruction._brbank_release_end_of_day(mode, user, now)
                    Instruction._brbank_remind_held(mode, now)
            except Exception:
                _logger.exception(
                    "brbank: held instructions of the payment mode %s not "
                    "processed at the end of the day",
                    mode.id,
                )

    def _brbank_release_end_of_day(self, mode, user, now):
        """Send what `mode` held before its last sending time."""
        # The last sending time that passed: a run missed between the sending
        # time and midnight (or a cron down for days) still sends.
        cutoff = mode._brbank_release_cutoff(now)
        if now < cutoff:
            cutoff = mode._brbank_release_cutoff(now - timedelta(days=1))
        released = self.search(
            [
                ("payment_mode_id", "=", mode.id),
                ("state", "=", "held"),
                ("create_date", "<", cutoff),
            ]
        )._brbank_release(user, decided_on=now)
        sent = released.filtered(lambda i: i.state == "done")
        for instruction in sent:
            instruction.result_message = "{} {}".format(
                _("Sent at the end of the day."),
                instruction.result_message or "",
            ).strip()

    def _brbank_remind_held(self, mode, now):
        """Remind the approvers of what `mode` still holds."""
        count = self.search_count(
            [("payment_mode_id", "=", mode.id), ("state", "=", "held")]
        )
        if count:
            mode._brbank_remind_approvers(count, now)

    # === QUEUE === #

    def _brbank_send_mode(self):
        """How the automatic instructions of this payment mode reach the bank:
        `auto` without a payment mode."""
        self.ensure_one()
        return self.payment_mode_id.brbank_instruction_send_mode or "auto"

    def _brbank_dispatch(self):
        """Send the automatic instructions after the commit, or hold them for a
        release when the send mode asks for it. Return the held ones."""
        held = self.filtered(lambda i: i._brbank_send_mode() != "auto")
        (self - held)._send_after_commit()
        if held:
            # Whoever acted holds it: only the release needs an approver.
            held.sudo().write({"state": "held"})
            held._brbank_announce_held()
        return held

    def _brbank_send_or_hold(self):
        """Send an instruction a person asked for, or hold it for an approver when
        the send mode asks for one and the person is not an approver."""
        self.ensure_one()
        self._brbank_check_not_waiting()
        if self._brbank_send_mode() == "auto" or self.env.user.has_group(
            APPROVER_GROUP
        ):
            return self.action_send()
        values = {"state": "held"}
        if not self.idempotency_key:
            values["idempotency_key"] = self.transaction_id._brbank_new_idempotency_key(
                f"instr{self.id}"
            )
        self.sudo().write(values)
        self._brbank_announce_held()
        return self._notify(
            _("The instruction waits for an approver before going to the bank."),
            "info",
        )

    def _brbank_check_not_waiting(self):
        """One waiting instruction per command and boleto: releasing two would
        apply both at the bank."""
        self.ensure_one()
        waiting = self.transaction_id.brbank_instruction_ids.filtered(
            lambda i: i != self
            and i.command == self.command
            and (i.state == "held" or (i.state == "draft" and i.idempotency_key))
        )
        if not waiting:
            return
        labels = dict(self._fields["command"]._description_selection(self.env))
        values = {"ref": self.transaction_id.reference, "command": labels[self.command]}
        if waiting.filtered(lambda i: i.state == "held"):
            raise UserError(
                _(
                    "The boleto %(ref)s already has a %(command)s awaiting release. "
                    "Send or refuse it in Invoicing > Customers > Instructions to "
                    "release, or ask an approver to.",
                    **values,
                )
            )
        raise UserError(
            _(
                "The boleto %(ref)s already has a %(command)s queued for the bank: "
                "Odoo sends it by itself when the bank is available again.",
                **values,
            )
        )

    def _brbank_announce_held(self):
        """Tell who acted that instructions are held: one bus message per
        transaction, with all of them, which opens the review wizard."""
        key = "l10n_br_payment_brbank.held"
        data = self.env.cr.precommit.data
        if key not in data:
            data[key] = []
            # Under sudo, env.user is still the acting user.
            user = self.env.user
            Instruction = self.sudo()

            @self.env.cr.precommit.add
            def announce_held():
                # A savepoint rolled back or a release in the same transaction
                # leaves nothing to announce.
                held = (
                    Instruction.browse(data.pop(key, []))
                    .exists()
                    .filtered(lambda i: i.state == "held")
                )
                if held:
                    user._bus_send(
                        "l10n_br_payment_brbank.instructions_held",
                        {"instruction_ids": held.ids},
                    )

        data[key].extend(i for i in self.ids if i not in data[key])

    def _send_after_commit(self):
        """Send the queued instructions once the decision that queued them is
        committed; the reconciliation cron sends what this misses."""
        if not self:
            return
        ids = self.ids
        uid = self.env.uid
        context = dict(self.env.context)
        registry = self.env.registry

        @self.env.cr.postcommit.add
        def send_queued():
            with registry.cursor() as cr:
                env = api.Environment(cr, uid, context)
                env[self._name].browse(ids).exists()._send_queued()

    def _send_queued(self):
        """Send each queued instruction, unless the boleto already left the bank."""
        for instruction in self.filtered(
            lambda i: i.state == "draft" and i.idempotency_key
        ):
            transaction = instruction.transaction_id
            if instruction.command == "baixa" and (
                transaction._brbank_is_live() or transaction._brbank_registering()
            ):
                # Paid at the bank in the meantime? Then there is nothing to write off.
                error = transaction._brbank_cron_step(
                    lambda tx: tx._brbank_sync_from_bank()
                )
                if isinstance(error, Indisponivel):
                    continue
            if transaction._brbank_registering():
                # Not registered yet: the cron sends the write-off once it is.
                continue
            if instruction.paid_by_other_means and (
                transaction.move_line_id.reconciled
                or transaction._brbank_pending_write_off()
            ):
                # Paid in full in the meantime: the write-off takes the boleto off.
                instruction._cancel_not_needed()
                continue
            if not transaction._brbank_is_live():
                instruction._cancel_not_needed()
                continue
            try:
                with self.env.cr.savepoint():
                    instruction.action_send()
            except (ErroBrbank, UserError) as error:
                _logger.info(
                    "brbank: queued instruction %s not sent (%s)",
                    instruction.id,
                    type(error).__name__,
                )
                instruction._record_failure("error", error)
            if (
                instruction.paid_by_other_means
                and instruction.state in ("rejected", "error")
                and not instruction._stopped_for_credentials()
            ):
                transaction._brbank_ask_a_person(
                    _(
                        "The bank did not accept the rebate of %(amount)s on the "
                        "boleto %(ref)s (%(error)s): it still charges %(charged)s, "
                        "more than the open amount of the installment. Issue a new "
                        "boleto from the boleto actions.",
                        amount=format_amount(
                            self.env, instruction.amount, instruction.currency_id
                        ),
                        ref=transaction.reference,
                        error=instruction.result_message,
                        charged=format_amount(
                            self.env, transaction.amount, transaction.currency_id
                        ),
                    ),
                    _("Boleto above the open amount"),
                )
            if (
                instruction.command == "baixa"
                and instruction.state in ("rejected", "error")
                and not instruction._stopped_for_credentials()
            ):
                transaction._brbank_ask_a_person(
                    _(
                        "The bank did not write off the boleto %(ref)s (%(error)s): "
                        "it can still be paid. Write it off at the bank.",
                        ref=transaction.reference,
                        error=instruction.result_message,
                    ),
                    _("Boleto still open at the bank"),
                )

    def _cancel_not_needed(self):
        """The boleto left the bank before the instruction: record why, and ask a
        person when an invoice paid by other means was also paid at the bank."""
        self.ensure_one()
        transaction = self.transaction_id
        self.write(
            {
                "state": "cancel",
                "result_message": _("The boleto is no longer open at the bank."),
            }
        )
        installment = transaction.move_line_id
        if (
            self.command == "baixa"
            and transaction.state == "done"
            and installment.reconciled
            and transaction.payment_id
            not in installment.matched_credit_ids.credit_move_id.payment_id
        ):
            transaction._brbank_ask_a_person(
                _(
                    "The boleto %s was paid at the bank, and the installment had "
                    "already been paid by other means: the customer paid twice. "
                    "Refund the customer or keep the amount as a credit.",
                    transaction.reference,
                ),
                _("Installment paid twice"),
            )
