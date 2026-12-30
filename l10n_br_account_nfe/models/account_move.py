# Copyright 2025-TODAY Akretion - Raphaẽl Valyi <raphael.valyi@akretion.com.br>
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from dataclasses import replace

from odoo import api, fields, models

from odoo.addons.l10n_br_nfe.constants.nfe import SEM_PAGAMENTO


class AccountMove(models.Model):
    _inherit = "account.move"

    fiscal_payment_ids = fields.One2many(
        comodel_name="l10n_br_account_nfe.move.payment",
        inverse_name="move_id",
        string="Payments of the NF-e",
        help="To declare more than one means of payment, or the authorization of "
        "a card. Empty, the NF-e declares the payment mode of the invoice.",
    )

    @api.depends(
        "payment_mode_id",
        "fiscal_payment_ids.payment_mode_id",
        "fiscal_payment_ids.amount",
    )
    def _compute_edi_payment_summary(self):
        """The means of payment comes from the payment mode, so the preview of
        the payment has to follow it as it is chosen or cleared."""
        return super()._compute_edi_payment_summary()

    def _edi_payment_means(self):
        """The means of payment of the NF-e is the one of the payment mode, and
        an invoice without a payment mode is not paid."""
        self.ensure_one()
        if not self.payment_mode_id:
            return SEM_PAGAMENTO
        return self.payment_mode_id.fiscal_payment_mode or ""

    def _edi_payments(self):
        """An invoice without a payment mode is not paid: the NF-e declares no
        payment for it, and so does what the invoice shows before it is posted."""
        payments = super()._edi_payments()
        if self.fiscal_payment_ids:
            return [
                replace(
                    payments[0],
                    means=line.payment_mode_id.fiscal_payment_mode or "",
                    amount=line.amount,
                    description=line.payment_mode_id.fiscal_payment_description or "",
                )
                for line in self.fiscal_payment_ids
            ]
        if self._edi_payment_means() != SEM_PAGAMENTO:
            description = self.payment_mode_id.fiscal_payment_description or ""
            return [replace(payment, description=description) for payment in payments]
        return [replace(payment, amount=0.0, term="cash") for payment in payments]

    def _edi_payment_cards(self):
        """The card data of each payment of ``_edi_payments``, in its order."""
        self.ensure_one()
        if self.fiscal_payment_ids:
            return [
                line.payment_mode_id._get_edi_card(
                    line.card_authorization, line.card_brand
                )
                for line in self.fiscal_payment_ids
            ]
        return [self.payment_mode_id._get_edi_card() if self.payment_mode_id else None]

    def _reverse_moves(self, default_values_list=None, cancel=False):
        new_moves = super()._reverse_moves(
            default_values_list=default_values_list, cancel=cancel
        )
        if self.env.context.get("payment_mode_id"):
            payment_mode = self.env["account.payment.mode"].browse(
                self.env.context.get("payment_mode_id")
            )
            for move in new_moves:
                if move.company_id.country_id.code == "BR":
                    move.payment_mode_id = payment_mode

        return new_moves
