# Copyright (C) 2022-Today - Engenere (<https://engenere.one>).
# @author Antônio S. Pereira Neto <neto@engenere.one>
# @author Felipe Motter Pereira <felipe@engenere.one>
# Copyright (C) 2022-Today - Akretion (<https://akretion.com/pt-BR>).
# @author Magno Costa <magno.costa@akretion.com.br>
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import fields, models
from odoo.exceptions import UserError

from odoo.addons.l10n_br_fiscal_edi.tools import EdiCard
from odoo.addons.l10n_br_nfe.constants.nfe import FISCAL_PAYMENT_MODE

# tPag that may carry the card group: credit and debit card, and Pix
FISCAL_PAYMENT_MODE_CARD = ("03", "04", "17")

CARD_INTEGRATED = "1"
CARD_INTEGRATION = [
    (CARD_INTEGRATED, "Integrated to the sale (TEF, e-commerce)"),
    ("2", "Not integrated (POS)"),
]

# tBand
CARD_BRAND = [
    ("01", "Visa"),
    ("02", "Mastercard"),
    ("03", "American Express"),
    ("04", "Sorocred"),
    ("05", "Diners Club"),
    ("06", "Elo"),
    ("07", "Hipercard"),
    ("08", "Aura"),
    ("09", "Cabal"),
    ("99", "Others"),
]


class AccountPaymentMode(models.Model):
    _inherit = "account.payment.mode"

    fiscal_payment_mode = fields.Selection(
        selection=FISCAL_PAYMENT_MODE,
        string="Meio de Pagamento da NF",
        help="Obrigatório o preenchimento do Grupo Informações de Pagamento"
        " para NF-e e NFC-e. Para as notas com finalidade de Ajuste"
        " ou Devolução o campo Forma de Pagamento deve ser preenchido"
        " com 90 - Sem Pagamento.",
    )
    fiscal_payment_description = fields.Char(
        size=60,
        help="Description of the payment in the NF-e (xPag), when the means of "
        "payment is 99 - Outros.",
    )
    fiscal_card_integration = fields.Selection(
        selection=CARD_INTEGRATION,
        string="Card Integration",
        help="Whether the card or Pix payment is integrated to the sale "
        "(tpIntegra). Empty leaves the card group out of the NF-e.",
    )
    fiscal_card_acquirer_id = fields.Many2one(
        comodel_name="res.partner",
        string="Card Acquirer",
        help="Payment institution whose CNPJ goes in the card group.",
    )
    fiscal_card_brand = fields.Selection(selection=CARD_BRAND, string="Card Brand")

    def _get_edi_card(self, authorization="", brand=""):
        """The card data an invoice paid by this mode declares, or None."""
        self.ensure_one()
        if (
            self.fiscal_payment_mode not in FISCAL_PAYMENT_MODE_CARD
            or not self.fiscal_card_integration
        ):
            return None
        vat = self.fiscal_card_acquirer_id.cnpj_cpf_stripped or ""
        if self.fiscal_card_integration == CARD_INTEGRATED and not (
            vat and authorization
        ):
            raise UserError(
                self.env._(
                    "The payment mode %(mode)s is integrated to the sale: inform "
                    "its card acquirer, with CNPJ, and the authorization number in "
                    "the payments of the invoice.",
                    mode=self.name,
                )
            )
        return EdiCard(
            integration=self.fiscal_card_integration,
            vat=vat,
            brand=brand or self.fiscal_card_brand or "",
            authorization=authorization or "",
        )
