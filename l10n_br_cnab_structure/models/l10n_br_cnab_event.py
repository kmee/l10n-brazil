# Copyright (C) 2022-Today - Engenere (<https://engenere.one>).
# @author Antônio S. Pereira Neto <neto@engenere.one>
# @author Felipe Motter Pereira <felipe@engenere.one>
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from erpbrasil.base.fiscal import cnpj_cpf

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError

from odoo.addons.l10n_br_account_payment_order.barcode_utils import clean_digits


class CNABReturnEvent(models.Model):
    _inherit = "l10n_br_cnab.return.event"

    # BASE FIELDS #

    occurrence_code_1 = fields.Char()
    occurrence_code_2 = fields.Char()
    occurrence_code_3 = fields.Char()
    occurrence_code_4 = fields.Char()
    occurrence_code_5 = fields.Char()
    bank_code = fields.Char()
    batch_code = fields.Char()
    record_type = fields.Char()
    seq_number = fields.Char()
    move_type_code = fields.Char()
    partner_bank_code = fields.Char()
    # código da câmera centralizadora
    centralizing_chamber_code = fields.Char()
    partner_bank_branch = fields.Char()
    partner_name = fields.Char()
    partner_document = fields.Char(
        help="Partners's document number, it can be a CNPJ or CPF."
    )
    partner_bank_account = fields.Char()
    partner_bank_account_dac = fields.Char()
    partner_notification = fields.Char()
    expected_payment_date = fields.Date()
    additional_info = fields.Char()
    ted_purpose = fields.Char()
    doc_purpose = fields.Char()

    gen_liquidation_move = fields.Boolean(
        string="Generate Liquidation Move",
        help="If check, this CNAB Event will generate a liquidity move line.",
    )
    generated_move_id = fields.Many2one(comodel_name="account.move")

    cnab_structure_id = fields.Many2one(
        comodel_name="l10n_br_cnab.structure",
        related="cnab_return_log_id.cnab_structure_id",
    )

    balance = fields.Float(
        compute="_compute_balance",
        help="Balance = Payment Value + Discount Value + Rebate Value - Fees",
    )

    move_line_ids = fields.Many2many(
        comodel_name="account.move.line", ondelete="restrict"
    )
    journal_id = fields.Many2one(
        comodel_name="account.journal", related="cnab_return_log_id.journal_id"
    )
    state = fields.Selection(
        selection=[
            ("error", "Error"),
            ("ignored", "Ignored"),
            ("ready", "Ready to Genereta Move"),
            ("confirmed", "Confirmed"),
        ]
    )

    @api.depends(
        "gen_liquidation_move",
        "payment_value",
        "discount_value",
        "rebate_value",
        "interest_fee_value",
    )
    def _compute_balance(self):
        for record in self:
            if record.gen_liquidation_move:
                record.balance = (
                    record.payment_value
                    + record.discount_value
                    + record.rebate_value
                    - record.interest_fee_value
                )
            else:
                record.balance = 0

    @api.model_create_multi
    def create(self, vals_list):
        """Override Create Method"""
        events = super().create(vals_list)
        for event in events:
            if not event.cnab_return_log_id.cnab_structure_id:
                # if there is no cnab_structure_id it is because the return file is
                # not being processed by this module, so there is nothing to do here.
                continue
            event.load_description_occurrences()
            event.load_bank_payment_line()
            event._release_lines_claimed_by_own_record()
            event.check_gen_liquidation_move()
            event.set_move_line_ids()
            event.set_occurrence_date()
            if event.state != "error":
                if event.gen_liquidation_move or event.tariff_charge > 0:
                    event.state = "ready"
                else:
                    event.state = "confirmed"
        return events

    def confirm_event(self):
        if self.state != "ignored":
            if self.state == "error":
                raise UserError(
                    _(
                        f"Event {self.seq_number}: You cannot comfirm an "
                        f"Return Log with events with state error."
                    )
                )
            if self.gen_liquidation_move:
                self.create_liq_move()
            elif self.tariff_charge > 0:
                self.create_tariff_move()
            self._update_outbound_cnab_state()
            self.state = "confirmed"

    def _get_occurrences(self):
        codes = [
            code
            for code in (
                self.occurrence_code_1,
                self.occurrence_code_2,
                self.occurrence_code_3,
                self.occurrence_code_4,
                self.occurrence_code_5,
            )
            if code
        ]
        return self.env["cnab.occurrence"].search(
            [
                ("cnab_structure_id", "=", self.cnab_structure_id.id),
                ("code", "in", codes),
            ]
        )

    def _update_outbound_cnab_state(self):
        """Keep the CNAB state of the paid journal items in sync with the return.

        Outbound journal items stay as "exported" after the payment order is
        uploaded, so a liquidated line could still be proposed by the payment
        line wizard and a rejected one could never be proposed again. The
        occurrence tells which case it is.
        """
        if self.cnab_return_log_id.type != "outbound" or not self.move_line_ids:
            return
        if self.gen_liquidation_move:
            self.move_line_ids.write({"cnab_state": "done"})
        elif any(self._get_occurrences().mapped("not_accepted")):
            self.move_line_ids.write({"cnab_state": "not_accepted"})

    def set_occurrence_date(self):
        if not self.occurrence_date:
            self.occurrence_date = self.cnab_return_log_id.cnab_date_file

    def set_move_line_ids(self):
        payment_lines = self.payment_line_ids
        for payment_line in payment_lines.filtered("move_line_id"):
            self.move_line_ids = [Command.link(payment_line.move_line_id.id)]

    def check_gen_liquidation_move(self):
        codes = [
            self.occurrence_code_1,
            self.occurrence_code_2,
            self.occurrence_code_3,
            self.occurrence_code_4,
            self.occurrence_code_5,
        ]
        occurrence_obj = self.env["cnab.occurrence"]

        self.gen_liquidation_move = False
        for code in codes:
            occurrence_id = occurrence_obj.search(
                [
                    ("cnab_structure_id", "=", self.cnab_structure_id.id),
                    ("code", "=", code),
                ]
            )
            if occurrence_id.gen_liquidation_move:
                self.gen_liquidation_move = True

    def load_bank_payment_line(self):
        """
        When for cnab outbound payment processed by this module the
        bank_payment_line_id is filled based on your_number field
        """
        for event in self:
            if event.cnab_return_log_id.type == "outbound":
                payment_lines = self.env["account.payment.line"].search(
                    [("name", "=", event.your_number)]
                )
                payment_lines |= event._get_grouped_payment_lines(payment_lines)
                if not payment_lines:
                    event.state = "error"
                    event.occurrences = "PAYMENT LINES NOT FOUND"
                event.payment_line_ids = payment_lines.ids

    def _get_grouped_payment_lines(self, payment_lines):
        """Siblings paid by the same record of a grouped boleto.

        One boleto paying several bills leaves as one record named after the
        first line. Siblings are the other lines of the same order with the same
        barcode and partner that are not reconciled yet. A return of a file
        generated before the grouping (one record per line) must not link the
        siblings, see ``_release_lines_claimed_by_own_record``.
        """
        self.ensure_one()
        siblings = self.env["account.payment.line"]
        for line in payment_lines:
            code = clean_digits(line.barcode or line.digitable_line)
            if not code:
                continue
            group = line.order_id.payment_line_ids.filtered(
                lambda x, c=code, p=line.partner_id, ln=line: (
                    clean_digits(x.barcode or x.digitable_line) == c
                    and x.partner_id == p
                    and (x == ln or not x.move_line_id.reconciled)
                )
            )
            # a sibling that has its own record in this return (file generated
            # before the grouping) is paid by that record, not by this one
            own = self.cnab_return_log_id.event_ids.mapped("your_number")
            group = group.filtered(lambda x, o=own, ln=line: x == ln or x.name not in o)
            siblings |= group
        return siblings

    def _release_lines_claimed_by_own_record(self):
        """Undo the grouping of earlier events of the same return.

        When this event's "seu numero" is the name of a line that an earlier
        event of the same return took as sibling, the file was generated
        before the grouping: that line belongs to this record only.
        """
        self.ensure_one()
        earlier = self.cnab_return_log_id.event_ids - self
        for event in earlier.filtered(lambda e: e.your_number != self.your_number):
            claimed = event.payment_line_ids.filtered(
                lambda x: x.name == self.your_number
            )
            if claimed:
                event.payment_line_ids -= claimed
                event.move_line_ids -= claimed.move_line_id

    def get_description_occurrence(self, event_code):
        """Get occurrence description by occurrence code"""
        occurrence_id = (
            self.cnab_return_log_id.cnab_structure_id.cnab_occurrence_ids.filtered(
                lambda a: a.code == event_code
            )
        )
        if occurrence_id:
            description = occurrence_id.name
        else:
            self.state = "error"
            description = event_code + "-" + "DESCRIPTION CODE NOT FOUND"
        return description

    def load_description_occurrences(self):
        """Generate occurrence description for all occurrences"""
        for event in self:
            occurrences = []
            event_codes = (
                event.occurrence_code_1,
                event.occurrence_code_2,
                event.occurrence_code_3,
                event.occurrence_code_4,
                event.occurrence_code_5,
            )
            for code in event_codes:
                if not code:
                    continue
                occurrences.append(event.get_description_occurrence(code))
            event.occurrences = "\n".join(occurrences)

    def _get_return_acc_number(self):
        """Bank account shown in the return description (log, else journal)."""
        self.ensure_one()
        return (
            self.cnab_return_log_id.bank_account_id.acc_number
            or self.journal_id.bank_account_id.acc_number
            or ""
        )

    def _get_beneficiary_partner(self):
        self.ensure_one()
        partner = self.move_line_ids[:1].partner_id
        return partner.commercial_partner_id or partner

    @staticmethod
    def _format_cnpj_cpf(digits):
        """CNPJ as 00.000.000/0000-00, CPF as 000.000.000-00, as the bank
        prints them in the statement description."""
        digits = "".join(c for c in (digits or "") if c.isdigit())
        if len(digits) == 14:
            return (
                f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}"
                f"-{digits[12:]}"
            )
        if len(digits) == 11:
            return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
        return digits

    @staticmethod
    def _normalize_document(raw):
        """Digits of a CPF/CNPJ read from the return file, or '' if invalid.

        The numeric field is parsed to int, so leading zeros are lost
        (02468135000101 becomes 2468135000101): restore them by trying CPF
        (11 digits) and CNPJ (14 digits) and keeping the one whose check
        digits are valid. Blank inscriptions ("0") and garbage give ''.
        """
        digits = "".join(c for c in (raw or "") if c.isdigit())
        if not digits.strip("0") or len(digits) > 14:
            return ""
        candidates = [
            (14, cnpj_cpf.validar_cnpj),
            (11, cnpj_cpf.validar_cpf),
        ]
        if len(digits) <= 11:
            candidates.reverse()
        for size, validate in candidates:
            if len(digits) <= size and validate(digits.zfill(size)):
                return digits.zfill(size)
        return ""

    @staticmethod
    def _cnpj_head_office(digits):
        """CNPJ of the head office (branch 0001) of the same root.

        The bank prints the document of the branch it paid, which may differ
        from the registered one; the head office is the usual alternative and
        its check digits are computable from the 8-digit root.
        """
        digits = "".join(c for c in (digits or "") if c.isdigit())
        if len(digits) != 14:
            return ""

        def check_digit(base):
            weights = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
            if len(base) == 13:
                weights = [6] + weights
            rest = sum(int(c) * w for c, w in zip(base, weights)) % 11
            return "0" if rest < 2 else str(11 - rest)

        base = digits[:8] + "0001"
        base += check_digit(base)
        return base + check_digit(base)

    def _get_transit_line_label(self):
        """Deterministic label for the in-transit line of the return.

        '<your number> <beneficiary name> <CNPJ/CPF formatted> [<head office CNPJ>]': the reconcile
        rules match the statement line (which carries the beneficiary document
        in its description) with this label by the numeric tokens. The document
        sent in the return file wins over the partner one: the bank prints the
        beneficiary it paid, which can be another branch than the registered one.
        """
        self.ensure_one()
        partner = self._get_beneficiary_partner()
        document = self._format_cnpj_cpf(
            self._normalize_document(self.partner_document)
            or partner.cnpj_cpf_stripped
            or partner.vat
        )
        head_office = self._format_cnpj_cpf(self._cnpj_head_office(document))
        parts = [self.your_number, partner.name or self.partner_name, document]
        if head_office and head_office != document:
            # the statement may print the head office instead of the branch
            parts.append(head_office)
        return " ".join(part for part in parts if part)

    def _get_return_move_ref(self):
        """Reference of the journal entry generated by the CNAB return.

        The entry name is left to the journal sequence, otherwise a free text
        name would also break the sequence of the next entries of the journal.
        """
        self.ensure_one()
        return _(
            "CNAB Return %(bank)s - %(account)s - REF: %(your_number)s",
            bank=self.cnab_return_log_id.bank_id.short_name,
            account=self._get_return_acc_number(),
            your_number=self.your_number,
        )

    def _get_liq_move_vals(self):
        return {
            "ref": self._get_return_move_ref(),
            "is_cnab": True,
            "journal_id": self.journal_id.id,
            "currency_id": self.journal_id.currency_id.id
            or self.cnab_return_log_id.company_id.currency_id.id,
            "date": self.real_payment_date,
            "cnab_return_log_id": self.cnab_return_log_id.id,
        }

    def _get_outstanding_account(self, payment_type):
        """Outstanding payments account, which left res.company in 18.0.

        The account configured on the payment method lines of the journal
        comes first, as it does for the payments themselves; the chart
        template account is only a fallback.
        """
        self.ensure_one()
        method_lines = (
            self.journal_id.inbound_payment_method_line_ids
            if payment_type == "inbound"
            else self.journal_id.outbound_payment_method_line_ids
        )
        account = method_lines.filtered("payment_account_id")[:1].payment_account_id
        if account:
            return account
        company = self.journal_id.company_id
        account_ref = (
            "account_journal_payment_debit_account_id"
            if payment_type == "inbound"
            else "account_journal_payment_credit_account_id"
        )
        chart_template = self.env["account.chart.template"].with_context(
            allowed_company_ids=company.root_id.ids
        )
        account = (
            chart_template.ref(account_ref, raise_if_not_found=False)
            or company.transfer_account_id
        )
        if not account:
            raise UserError(
                _("No outstanding account could be found for journal %s.")
                % self.journal_id.display_name
            )
        return account

    def _get_reconciliation_items(self, move_id):
        move_line_obj = self.env["account.move.line"]
        to_reconcile_amls = []
        balance = self.balance
        # If it is an outbound payment, the counterpart will be an debit.
        # If inbound will be a credit
        debit_or_credit = "debit" if self.move_line_ids[0].balance < 0 else "credit"
        move_lines = self.move_line_ids.sorted(key=lambda line: line.date_maturity)
        for index, move_line in enumerate(move_lines):
            line_balance = abs(move_line.balance)
            # the total value of counterpart move lines must be equal to balance
            # in return event
            if index != len(self.move_line_ids) - 1:
                if balance > line_balance:
                    value = line_balance
                    balance -= line_balance
                elif balance < 0:
                    value = 0
                else:
                    value = balance
            else:
                value = balance if balance >= 0 else 0

            # TODO ver a logica para fazer o tratamento do multicurrency
            if value > 0:
                name = move_line.move_id.name or ""
                if self.company_title_identification:
                    name += f" - {self.company_title_identification}"
                vals = {
                    "name": name,
                    "account_id": move_line.account_id.id,
                    "partner_id": move_line.partner_id.id,
                    "move_id": move_id.id,
                    debit_or_credit: value,
                }

                liq_move_line = move_line_obj.with_context(
                    check_move_validity=False
                ).create(vals)
                to_reconcile_amls.append(liq_move_line + move_line)
        self._create_counterpart_move_line(move_id, move_lines[0].partner_id)
        return to_reconcile_amls

    def _create_counterpart_move_line(self, move_id, partner_id):
        if self.move_line_ids[0].balance < 0:
            debit_or_credit = "credit"
            account_id = self._get_outstanding_account("outbound")
        else:
            debit_or_credit = "debit"
            account_id = self._get_outstanding_account("inbound")
        move_line_obj = self.env["account.move.line"]
        counterpart_vals = {
            "name": self._get_transit_line_label(),
            "move_id": move_id.id,
            "partner_id": partner_id.id,
            "account_id": account_id.id,
            debit_or_credit: self.balance,
        }
        aml = move_line_obj.with_context(check_move_validity=False).create(
            counterpart_vals
        )
        return aml

    def _create_tariff_move_lines(self, move_id):
        if self.tariff_charge > 0:
            move_line_obj = self.env["account.move.line"]
            move_vals_list = []
            move_vals_list.append(
                {
                    "name": "Bank Tariff: " + self.your_number,
                    "credit": self.tariff_charge,
                    "account_id": (self._get_outstanding_account("outbound").id),
                    "partner_id": self.move_line_ids[0].partner_id.id,
                    "move_id": move_id.id,
                }
            )

            move_vals_list.append(
                {
                    "name": "Bank Tariff: " + self.your_number,
                    "debit": self.tariff_charge,
                    "account_id": self.journal_id.tariff_charge_account_id.id,
                    "partner_id": self.move_line_ids[0].partner_id.id,
                    "move_id": move_id.id,
                }
            )
            move_line_obj.with_context(check_move_validity=False).create(move_vals_list)

    def _get_tariff_move_vals(self):
        return {
            "ref": _(
                "%(ref)s - TARIFF: %(occurrences)s",
                ref=self._get_return_move_ref(),
                occurrences=self.occurrences,
            ),
            "is_cnab": True,
            "journal_id": self.journal_id.id,
            "currency_id": self.journal_id.currency_id.id
            or self.cnab_return_log_id.company_id.currency_id.id,
            "date": self.occurrence_date,
            "cnab_return_log_id": self.cnab_return_log_id.id,
        }

    def create_tariff_move(self):
        move_obj = self.env["account.move"]
        move_vals = self._get_tariff_move_vals()
        move_id = move_obj.create(move_vals)
        self._create_tariff_move_lines(move_id)
        move_id.action_post()
        self.generated_move_id = move_id

    def _create_rebate_move_lines(self, move_id):
        if self.rebate_value > 0:
            move_line_obj = self.env["account.move.line"]
            credit_move_line = {
                "name": "Rebate: " + self.your_number,
                "credit": self.rebate_value,
                "partner_id": self.move_line_ids[0].partner_id.id,
                "move_id": move_id.id,
            }
            debit_move_line = {
                "name": "Rebate: " + self.your_number,
                "debit": self.rebate_value,
                "partner_id": self.move_line_ids[0].partner_id.id,
                "move_id": move_id.id,
            }
            if self.cnab_return_log_id.type == "inbound":
                account_id = self._get_outstanding_account("outbound")
                credit_move_line["account_id"] = account_id.id
                debit_move_line["account_id"] = (
                    self.journal_id.inbound_rebate_account_id.id
                )
            else:
                credit_move_line["account_id"] = (
                    self.journal_id.outbound_rebate_account_id.id
                )
                debit_move_line["account_id"] = self._get_outstanding_account("inbound")

            move_line_obj.with_context(check_move_validity=False).create(
                [credit_move_line, debit_move_line]
            )

    def _create_discount_move_lines(self, move_id):
        if self.discount_value > 0:
            move_line_obj = self.env["account.move.line"]
            credit_move_line = {
                "name": "Discount: " + self.your_number,
                "credit": self.discount_value,
                "partner_id": self.move_line_ids[0].partner_id.id,
                "move_id": move_id.id,
            }
            debit_move_line = {
                "name": "Discount: " + self.your_number,
                "debit": self.discount_value,
                "partner_id": self.move_line_ids[0].partner_id.id,
                "move_id": move_id.id,
            }
            if self.cnab_return_log_id.type == "inbound":
                account_id = self._get_outstanding_account("outbound")
                credit_move_line["account_id"] = account_id.id
                debit_move_line["account_id"] = (
                    self.journal_id.inbound_discount_account_id.id
                )
            else:
                credit_move_line["account_id"] = (
                    self.journal_id.outbound_discount_account_id.id
                )
                debit_move_line["account_id"] = self._get_outstanding_account("inbound")

            move_line_obj.with_context(check_move_validity=False).create(
                [credit_move_line, debit_move_line]
            )

    def _create_fees_move_lines(self, move_id):
        if self.interest_fee_value <= 0:
            return  # skip

        move_line_obj = self.env["account.move.line"]
        credit_move_line = {
            "name": "Interest and Fees: " + self.your_number,
            "credit": self.interest_fee_value,
            "partner_id": self.move_line_ids[0].partner_id.id,
            "move_id": move_id.id,
        }
        debit_move_line = {
            "name": "Interest and Fees: " + self.your_number,
            "debit": self.interest_fee_value,
            "partner_id": self.move_line_ids[0].partner_id.id,
            "move_id": move_id.id,
        }
        if self.cnab_return_log_id.type == "inbound":
            credit_move_line["account_id"] = (
                self.journal_id.inbound_interest_fee_account_id.id
            )
            debit_move_line["account_id"] = self._get_outstanding_account("inbound")
        else:
            credit_move_line["account_id"] = self._get_outstanding_account(
                "outbound"
            ).id
            debit_move_line["account_id"] = (
                self.journal_id.outbound_interest_fee_account_id.id
            )

        move_line_obj.with_context(check_move_validity=False).create(
            [credit_move_line, debit_move_line]
        )

    def create_liq_move(self):
        move_obj = self.env["account.move"]
        move_vals = self._get_liq_move_vals()
        move_id = move_obj.create(move_vals)
        to_reconcile_items = self._get_reconciliation_items(move_id)
        self._create_rebate_move_lines(move_id)
        self._create_discount_move_lines(move_id)
        self._create_fees_move_lines(move_id)
        self._create_tariff_move_lines(move_id)
        move_id.action_post()
        self.generated_move_id = move_id
        for to_reconcile in to_reconcile_items:
            to_reconcile.reconcile()

    def action_ignore_event(self):
        self.write({"state": "ignored"})
