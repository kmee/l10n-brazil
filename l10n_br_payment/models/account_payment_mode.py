# Copyright 2025 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models


class AccountPaymentMode(models.Model):
    _inherit = "account.payment.mode"

    generate_boletos_on_invoice = fields.Boolean(
        string="Generate boletos on invoice?",
        help=(
            "If true, when confirming the invoice with this payment method, "
            "the boletos will be automatically generated using the associated "
            "payment provider"
        ),
    )

    payment_boleto_penalty = fields.Float(
        string="Penalty",
        help=(
            "Penalty fee for overdue payments. "
            "This value will be added to the total amount of the invoice."
        ),
    )

    payment_boleto_interest = fields.Float(
        string="Interest",
        help=(
            "Interest fee for overdue payments. "
            "This value will be added to the total amount of the invoice."
        ),
    )
    payment_boleto_protest_days = fields.Integer(
        string="Protest After (Days)",
        help="Days after the due date for the bank to protest an unpaid boleto, "
        "when the bank takes the protest at the registration. 0: no protest.",
    )
    boleto_interest_account_id = fields.Many2one(
        comodel_name="account.account",
        string="Interest Received Account",
        check_company=True,
        domain="[('account_type', 'in', ('income', 'income_other'))]",
        help=(
            "Account that receives the interest and penalty the bank charged on top "
            "of the boleto. Without it, the excess of a boleto paid with a larger "
            "amount stays open on the invoice."
        ),
    )
    boleto_discount_account_id = fields.Many2one(
        comodel_name="account.account",
        string="Discount Granted Account",
        check_company=True,
        domain=(
            "[('account_type', 'not in', ('asset_receivable', 'liability_payable'))]"
        ),
        help=(
            "Account that receives the discount granted when the boleto is paid "
            "with a smaller amount within the early payment discount of the "
            "payment term. Empty uses the cash discount account of the company."
        ),
    )
    payment_boleto_instructions = fields.Text(
        string="Instructions",
        help=(
            "Instructions to be printed on the boleto. "
            "This field is used to provide additional information to the payer."
        ),
    )

    payment_provider_id = fields.Many2one(
        comodel_name="payment.provider", string="Payment provider"
    )
