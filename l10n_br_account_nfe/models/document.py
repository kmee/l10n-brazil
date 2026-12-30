# Copyright (C) 2022-Today - Engenere (<https://engenere.one>).
# @author Antônio S. Pereira Neto <neto@engenere.one>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from contextlib import contextmanager
from dataclasses import replace

from odoo import _, api, models
from odoo.exceptions import UserError

from odoo.addons.l10n_br_fiscal.constants.fiscal import DOCUMENT_STATE_DRAFT
from odoo.addons.l10n_br_nfe.constants.nfe import SEM_PAGAMENTO


class DocumentNfe(models.Model):
    _inherit = "l10n_br_fiscal.document"

    @api.constrains("nfe40_detPag", "state_edoc")
    def _check_fiscal_payment_mode(self):
        for rec in self:
            # the check runs when the document is confirmed, by who may have no
            # right on the invoices
            payment_mode = rec.sudo().move_ids.payment_mode_id
            if (
                rec.state_edoc == DOCUMENT_STATE_DRAFT
                or not rec._need_compute_nfe_tags()
                or rec._nfe_without_payment()
                or not payment_mode
                or payment_mode.fiscal_payment_mode == SEM_PAGAMENTO
            ):
                continue

            if not payment_mode.fiscal_payment_mode:
                raise UserError(
                    _(
                        "Payment Mode %(mode)s should have "
                        "a Fiscal Payment Mode filled to be used in "
                        "the Fiscal Document!",
                        mode=payment_mode.name,
                    )
                )

    def _edi_set_payments(self, payments):
        """The card data and the total are checked here, when the invoice is
        posted: a draft shows its payments while they are being filled."""
        move = self.sudo().move_ids[:1]
        if (
            move
            and payments
            and self._need_compute_nfe_tags()
            and not self._nfe_without_payment()
        ):
            if move.fiscal_payment_ids and self.currency_id.compare_amounts(
                sum(payment.amount for payment in payments), self.amount_financial_total
            ):
                raise UserError(
                    _(
                        "The payments of the NF-e must add up to %(total)s, the "
                        "total of the invoice.",
                        total=self.amount_financial_total,
                    )
                )
            payments = [
                replace(payment, card=card)
                for payment, card in zip(
                    payments, move._edi_payment_cards(), strict=True
                )
            ]
        return super()._edi_set_payments(payments)

    def _update_nfce_for_offline_contingency(self):
        res = super()._update_nfce_for_offline_contingency()
        if self.move_ids:
            copy_invoice = self.move_ids[0].copy()
            copy_invoice.action_post()
        return res

    ################################
    # Invoice in a foreign currency
    #
    # The fiscal document of the invoice keeps its amounts in the currency of the
    # invoice. The NF-e only accepts BRL, so it is exported from a copy of the
    # document, in memory, with the amounts in the currency of the company.
    ################################

    def _nfe_foreign_currency_rate(self):
        """How much a unit of the currency of the invoice is worth in the currency
        of the company, or False when there is nothing to convert."""
        self.ensure_one()
        if not isinstance(self.id, int) or self.imported_document:
            # the copy in memory is already converted, and an imported document
            # holds the amounts of its XML
            return False
        # whoever sends the NF-e may have no access to the invoices
        move = self.sudo().move_ids.filtered(
            lambda move: (
                move.currency_id != move.company_currency_id
                and move.invoice_currency_rate
            )
        )[:1]
        return move and 1 / move.invoice_currency_rate

    @contextmanager
    def _nfe_in_company_currency(self):
        """The document to export: itself or, for an invoice in a foreign currency,
        a copy in memory with the amounts in the currency of the company.

        The taxes are computed again from the converted prices: converting amounts
        that are already rounded would break the ``base x rate = tax`` check of the
        SEFAZ. The totals are the sums of the converted lines.

        All the copies in memory of a record share the same cache. It is cleared
        before and after, so that the copy starts from the amounts of the invoice
        and nobody else reads the converted ones.
        """
        self.ensure_one()
        rate = self._nfe_foreign_currency_rate()
        if not rate:
            yield self
            return
        self.env.invalidate_all()
        try:
            yield self._nfe_convert_to_company_currency(rate)
        finally:
            self.env.invalidate_all()

    def _nfe_convert_to_company_currency(self, rate):
        document = self.new(origin=self)
        payment_fields = [self._fields["nfe40_dup"], self._fields["nfe40_detPag"]]
        with self.env.protecting(payment_fields, document):
            for line in document.fiscal_line_ids:
                line._nfe_convert_to_company_currency(rate)
            if (
                document.company_id.delivery_costs == "total"
                or document.force_compute_delivery_costs_by_total
            ):
                # these totals are not computed from the lines
                for name in ("freight_value", "insurance_value", "other_value"):
                    document[f"amount_{name}"] = sum(
                        document.fiscal_line_ids.mapped(name)
                    )
            document._nfe_convert_payments(self, rate)
        return document

    def _nfe_convert_payments(self, origin, rate):
        """Convert the payment and make the installments add up to the total."""
        self.ensure_one()
        currency = self.currency_id
        total = self.amount_financial_total
        for payment in self.nfe40_detPag:
            if not currency.compare_amounts(
                payment.nfe40_vPag, origin.amount_financial_total
            ):
                payment.nfe40_vPag = total
            else:
                payment.nfe40_vPag = currency.round(payment.nfe40_vPag * rate)
        if len(self.nfe40_detPag) > 1:
            self.nfe40_detPag[-1].nfe40_vPag += currency.round(
                total - sum(self.nfe40_detPag.mapped("nfe40_vPag"))
            )
        if not self.nfe40_dup:
            return
        # The installments are taken from the receivable lines, in the currency of
        # the company, or filled in the currency of the invoice.
        amounts = self.nfe40_dup.mapped("nfe40_vDup")
        if not currency.compare_amounts(sum(amounts), origin.amount_financial_total):
            for installment in self.nfe40_dup:
                installment.nfe40_vDup = currency.round(installment.nfe40_vDup * rate)
        # The rounding of each amount may leave a few cents of difference.
        self.nfe40_dup[-1].nfe40_vDup += currency.round(
            total - sum(self.nfe40_dup.mapped("nfe40_vDup"))
        )

    def _build_binding(
        self, spec_schema=None, spec_version=None, class_name=None, field_name=None
    ):
        if spec_schema != "nfe":
            return super()._build_binding(
                spec_schema=spec_schema,
                spec_version=spec_version,
                class_name=class_name,
                field_name=field_name,
            )
        with self._nfe_in_company_currency() as document:
            return super(DocumentNfe, document)._build_binding(
                spec_schema=spec_schema,
                spec_version=spec_version,
                class_name=class_name,
                field_name=field_name,
            )

    def _document_comment(self):
        """The comments printed on the NF-e show its amounts, in BRL."""
        foreign = self.filtered(
            lambda document: (
                document._need_compute_nfe_tags()
                and document._nfe_foreign_currency_rate()
            )
        )
        for document in foreign:
            with document._nfe_in_company_currency() as converted:
                # a copy in memory computes the comments again from the operation
                converted.comment_ids = document.comment_ids
                for line in converted.fiscal_line_ids:
                    line.comment_ids = line._origin.comment_ids
                super(DocumentNfe, converted)._document_comment()
                values = {
                    name: converted[name]
                    for name in ("fiscal_additional_data", "customer_additional_data")
                }
                line_values = [
                    (line._origin, line.additional_data)
                    for line in converted.fiscal_line_ids
                ]
            document.write(values)
            for line, additional_data in line_values:
                line.additional_data = additional_data
        return super(DocumentNfe, self - foreign)._document_comment()
