# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import fields, models

from .account_payment_mode import CARD_BRAND


class AccountMoveFiscalPayment(models.Model):
    _name = "l10n_br_account_nfe.move.payment"
    _description = "Payment Declared in the NF-e of an Invoice"
    _order = "move_id, sequence, id"

    move_id = fields.Many2one(
        comodel_name="account.move", required=True, index=True, ondelete="cascade"
    )
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one(related="move_id.company_id", store=True)
    currency_id = fields.Many2one(related="move_id.currency_id")
    payment_mode_id = fields.Many2one(
        comodel_name="account.payment.mode",
        required=True,
        domain="[('company_id', '=', company_id), ('payment_type', '=', 'inbound'),"
        " ('fiscal_payment_mode', '!=', False)]",
    )
    amount = fields.Monetary(required=True)
    card_brand = fields.Selection(selection=CARD_BRAND)
    card_authorization = fields.Char(string="Authorization", size=128)
