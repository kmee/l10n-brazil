# Copyright (C) 2016-Today - KMEE (<http://kmee.com.br>).
#  Luis Felipe Miléo - mileo@kmee.com.br
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).


import re

from erpbrasil.base import misc

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import formatLang

from .. import barcode_utils
from ..constants import (
    AVISO_FAVORECIDO,
    CODIGO_FINALIDADE_TED,
    COMPLEMENTO_TIPO_SERVICO,
    TIPO_MOVIMENTO,
    TIPO_SERVICO,
)


class AccountPaymentLine(models.Model):
    _inherit = "account.payment.line"

    PIX_TRANSFER_TYPES = [
        ("checking", "Checking Account (Conta Corrente)"),
        ("saving", "Saving Account (Conta Poupança)"),
        ("payment", "Prepaid Payment Account (Conta Pagamento)"),
        ("pix_key", "Instant Payment Key (Chave Pix)"),
    ]

    digitable_line = fields.Char(
        string="Linha Digitável",
    )

    percent_interest = fields.Float(
        string="Percentual de Juros",
        digits="Account",
    )

    amount_interest = fields.Float(
        string="Valor Juros",
        compute="_compute_interest",
        digits="Account",
    )

    own_number = fields.Char(
        string="Nosso Numero",
    )

    document_number = fields.Char(
        string="Número documento",
    )

    barcode = fields.Char(
        help="Boleto barcode (44 digits) used in the payment of supplier slips. "
        "A 47/48 digits linha digitavel is converted to the 44 digits barcode "
        "when saved."
    )

    company_title_identification = fields.Char(
        string="Identificação Titulo Empresa",
    )

    doc_finality_code = fields.Selection(
        selection=COMPLEMENTO_TIPO_SERVICO,
        string="Complemento do Tipo de Serviço",
        help="Campo P005 do CNAB",
    )

    ted_finality_code = fields.Selection(
        selection=CODIGO_FINALIDADE_TED,
        string="Código Finalidade da TED",
        help="Campo P011 do CNAB",
    )

    partner_pix_id = fields.Many2one(
        string="Pix Key",
        comodel_name="res.partner.pix",
    )

    pix_transfer_type = fields.Selection(
        selection=PIX_TRANSFER_TYPES,
        help="Pix transfer type identification",
        compute="_compute_pix_transfer_type",
    )

    service_type = fields.Selection(
        selection=TIPO_SERVICO,
        string="Tipo de Serviço",
        help="Campo G025 do CNAB",
        default="30",
    )

    complementary_finality_code = fields.Char(
        string="Código de finalidade complementar",
        size=2,
        help="Campo P013 do CNAB",
    )

    favored_warning = fields.Selection(
        selection=AVISO_FAVORECIDO,
        string="Aviso ao Favorecido",
        help="Campo P006 do CNAB",
        default="0",
    )

    rebate_value = fields.Monetary(
        string="Valor do Abatimento",
        help="Campo G045 do CNAB",
    )

    discount_value = fields.Monetary(
        string="Valor do Desconto",
        help="Campo G046 do CNAB",
    )

    interest_value = fields.Monetary(
        string="Valor da Mora",
        help="Campo G047 do CNAB",
    )

    fee_value = fields.Monetary(
        string="Valor da Multa",
        help="Campo G048 do CNAB",
    )

    payment_mode_id = fields.Many2one(
        comodel_name="account.payment.mode",
        related="order_id.payment_mode_id",
    )

    payment_mode_domain = fields.Selection(
        related="payment_mode_id.payment_mode_domain",
    )

    # Campo não usado no BRCobranca
    movement_type = fields.Selection(
        selection=TIPO_MOVIMENTO,
        string="Tipo de Movimento",
        help="Campo G060 do CNAB",
        default="0",
    )

    instruction_move_code_id = fields.Many2one(
        comodel_name="l10n_br_cnab.code",
        string="Código da Instrução para Movimento",
        help="Campo G061 do CNAB",
    )

    # Usados para deixar invisiveis/somente leitura
    # os campos relacionados ao CNAB
    payment_method_id = fields.Many2one(
        comodel_name="account.payment.method",
        related="payment_mode_id.payment_method_id",
        string="Payment Method",
    )

    payment_method_code = fields.Char(
        related="payment_method_id.code",
        store=True,
        string="Payment Method Code",
    )

    communication_type = fields.Selection(
        selection_add=[
            ("cnab", "CNAB"),
        ],
        ondelete={"cnab": "set default"},
    )

    # No caso de Ordens de Pagto vinculadas devido o
    # ondelete=restrict no campo move_line_id do account.payment.line
    # não é possível apagar uma move que já tenha uma Ordem de
    # Pagto confirmada ( processo chamado pelo action_cancel objeto
    # account.invoice ), acontece o erro abaixo de constraint:
    # psycopg2.IntegrityError: update or delete on table
    # "account_move_line" violates foreign key constraint
    # "account_payment_line_move_line_id_fkey" on table
    # "account_payment_line"
    # TODO: Verificar a possibilidade de alteração no
    #  modulo account_payment_order na v14
    move_line_id = fields.Many2one(ondelete=None)
    ml_maturity_date = fields.Date(related=None)
    # Para manter a rastreabilidade está sendo adicionado uma relação
    # com a account.invoice referente, já que a AML pode ser apagada
    move_id = fields.Many2one(comodel_name="account.move", string="Fatura")

    @api.depends("percent_interest", "amount_currency", "currency_id")
    def _compute_interest(self):
        for record in self:
            record.amount_interest = record.currency_id.round(
                record.amount_currency * (record.percent_interest / 100)
            )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        cnab_config = (
            self.env["account.payment.order"]
            .browse(self.env.context.get("order_id"))
            .payment_mode_id.cnab_config_id
        )
        if cnab_config.doc_finality_code:
            res.update({"doc_finality_code": cnab_config.doc_finality_code})
        if cnab_config.ted_finality_code:
            res.update({"ted_finality_code": cnab_config.ted_finality_code})
        if cnab_config.complementary_finality_code:
            res.update(
                {"complementary_finality_code": cnab_config.complementary_finality_code}
            )
        if cnab_config.favored_warning:
            res.update({"favored_warning": cnab_config.favored_warning})

        return res

    def _is_cnab_instruction_on_registered_title(self):
        """Linha de remessa de cobrança que não é o registro do boleto novo.

        O registro usa o código de envio (``sending_code_id``) da configuração
        CNAB; qualquer outro código de instrução (protesto, baixa, alteração
        de vencimento etc.) refere-se a um título já registrado no banco.
        """
        self.ensure_one()
        cnab_config = self.order_id.payment_mode_id.cnab_config_id
        return bool(
            self.order_id.payment_type == "inbound"
            and self.instruction_move_code_id
            and cnab_config.sending_code_id
            and self.instruction_move_code_id != cnab_config.sending_code_id
        )

    @api.model
    def _normalize_barcode_vals(self, vals):
        """Normalize ``barcode``/``digitable_line`` keys of create/write values.

        Accepts the 44 digits barcode or the 47/48 digits linha digitavel (with
        spaces, dots or hyphens) in either field. A valid code is stored as the
        44 digits barcode and ``digitable_line`` is kept filled. Invalid codes are
        only cleaned (never raise on save), the boleto check blocks them later.
        """
        vals = dict(vals)
        source = None
        if vals.get("barcode"):
            source = vals["barcode"]
        elif vals.get("digitable_line") and not vals.get("barcode"):
            source = vals["digitable_line"]
        if not source:
            return vals
        if barcode_utils.is_pix_qr_payload(source):
            # PIX QR Code (copia-e-cola): keep it verbatim, it is not a boleto
            return vals
        barcode, digitable_line, valid = barcode_utils.normalize_barcode(source)
        vals["barcode"] = barcode
        if valid and digitable_line:
            vals["digitable_line"] = digitable_line
        elif vals.get("digitable_line"):
            vals["digitable_line"] = barcode_utils.clean_digits(vals["digitable_line"])
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._normalize_barcode_vals(vals) for vals in vals_list]
        return super().create(vals_list)

    def write(self, vals):
        if vals.get("barcode") or vals.get("digitable_line"):
            vals = self._normalize_barcode_vals(vals)
        return super().write(vals)

    def _check_boleto_barcode(self):
        """Block boleto lines without a valid 44 digits barcode.

        Lines saved before the normalization existed may hold the 47 digits
        linha digitavel in ``barcode``: they are converted (and saved) here, so
        the CNAB export always reads the 44 digits barcode.
        """
        for line in self:
            if line.payment_mode_domain != "boleto":
                continue
            if barcode_utils.is_pix_qr_payload(line.barcode):
                continue
            barcode, digitable_line, valid = barcode_utils.normalize_barcode(
                line.barcode or line.digitable_line
            )
            if not valid:
                if barcode_utils.has_wrong_block_dv(
                    line.barcode or line.digitable_line
                ):
                    raise UserError(
                        self.env._(
                            "The 48 digits linha digitavel of the utility boleto on "
                            "payment line %(line)s (partner: %(partner)s, amount: "
                            "%(amount)s) has a wrong check digit in one of its four "
                            "blocks. Review the typed digits instead of letting the "
                            "system recalculate them, and inform the linha digitavel "
                            "exactly as printed on the bill.",
                            line=line.name or line.display_name,
                            partner=line.partner_id.display_name or "-",
                            amount=formatLang(
                                self.env,
                                line.amount_currency,
                                currency_obj=line.currency_id,
                            ),
                        )
                    )
                raise UserError(
                    self.env._(
                        "Boleto barcode missing or invalid on payment line "
                        "%(line)s (partner: %(partner)s, amount: %(amount)s). "
                        "Inform the 44 digits barcode or the 47/48 digits "
                        "linha digitavel of the boleto, with a valid check digit.",
                        line=line.name or line.display_name,
                        partner=line.partner_id.display_name or "-",
                        amount=formatLang(
                            self.env,
                            line.amount_currency,
                            currency_obj=line.currency_id,
                        ),
                    )
                )
            new_vals = {}
            if line.barcode != barcode:
                new_vals["barcode"] = barcode
            if digitable_line and line.digitable_line != digitable_line:
                new_vals["digitable_line"] = digitable_line
            if new_vals:
                line.write(new_vals)

    def _cnab_line_requires_bank_account(self):
        """Whether the payment form of the line credits a bank account.

        TED, DOC and PIX transfers without PIX key need the favored bank,
        agency and account. Boleto and PIX by key do not. Hook extended by
        l10n_br_cnab_structure with the CNAB payment way.
        """
        self.ensure_one()
        if self.payment_mode_domain in ("ted", "doc"):
            return True
        return self.payment_mode_domain == "pix_transfer" and not self.partner_pix_id

    def _check_bank_account_required(self):
        """Block TED/DOC/credit in account lines without the favored account.

        Without it the CNAB segment A would leave with bank, agency and account
        filled with zeros and the bank would reject (or misroute) the payment.
        """
        for line in self:
            if not line._cnab_line_requires_bank_account():
                continue
            bank = line.partner_bank_id
            if (
                bank
                and bank.bank_id.code_bc
                and (bank.bra_number or "").strip()
                and (bank.acc_number or "").strip()
            ):
                continue
            raise UserError(
                self.env._(
                    "Bank account of the favored missing or incomplete on payment "
                    "line %(line)s (partner: %(partner)s, amount: %(amount)s). "
                    "TED, DOC and credit in account payments need the partner bank "
                    "account with bank, agency and account number.",
                    line=line.name or line.display_name,
                    partner=line.partner_id.display_name or "-",
                    amount=formatLang(
                        self.env,
                        line.amount_currency,
                        currency_obj=line.currency_id,
                    ),
                )
            )

    def _cnab_line_requires_favored_inscription(self):
        """Whether the CNAB layout of the line needs the CPF/CNPJ of the partner.

        TED, DOC and PIX transfers (segments A/B, BACEN rule) and banking boletos
        (segment J-52 beneficiary). Utility boletos do not carry it. Hook
        extended by l10n_br_cnab_structure with the CNAB payment way.
        """
        self.ensure_one()
        if self.payment_mode_domain in ("ted", "doc", "pix_transfer"):
            return True
        if self.payment_mode_domain == "boleto":
            code = barcode_utils.clean_digits(self.barcode or self.digitable_line)
            return not code.startswith("8")
        return False

    def _check_favored_inscription(self):
        """Block lines whose favored party has no CPF/CNPJ when the layout needs it.

        Without it the CNAB segments A/B (TED, PIX, credit) and J-52 (boleto
        beneficiary) leave with the inscription zeroed and the bank rejects the
        payment.
        """
        for line in self:
            if not line._cnab_line_requires_favored_inscription():
                continue
            digits = re.sub(r"\D", "", line.partner_id.vat or "")
            if digits.strip("0"):
                continue
            raise UserError(
                self.env._(
                    "CPF/CNPJ of the favored party missing on payment line "
                    "%(line)s (partner: %(partner)s, amount: %(amount)s). The "
                    "bank requires the inscription of the favored party (or of "
                    "the boleto beneficiary) in this payment form: fill the "
                    "CPF/CNPJ in the partner.",
                    line=line.name or line.display_name,
                    partner=line.partner_id.display_name or "-",
                    amount=formatLang(
                        self.env,
                        line.amount_currency,
                        currency_obj=line.currency_id,
                    ),
                )
            )

    def draft2open_payment_line_check(self):
        """
        Override to add brazilian validations
        """
        res = super().draft2open_payment_line_check()
        self._check_pix_transfer_type()
        self._check_boleto_barcode()
        self._check_bank_account_required()
        self._check_favored_inscription()
        return res

    @api.onchange("partner_id")
    def partner_id_change(self):
        res = super().partner_id_change()
        partner_pix = False
        if self.partner_id.pix_key_ids:
            partner_pix = self.partner_id.pix_key_ids[0]
        self.partner_pix_id = partner_pix
        return res

    @api.depends(
        "payment_mode_domain",
        "partner_pix_id",
        "partner_bank_id.transactional_acc_type",
    )
    def _compute_pix_transfer_type(self):
        for line in self:
            line.pix_transfer_type = False
            if line.payment_mode_domain != "pix_transfer":
                continue
            if line.partner_pix_id:
                line.pix_transfer_type = "pix_key"
            elif line.partner_bank_id:
                acc_type = line.partner_bank_id.transactional_acc_type
                line.pix_transfer_type = acc_type

    def _check_pix_transfer_type(self):
        for rec in self:
            if (
                rec.payment_mode_domain == "pix_transfer"
                and not rec.partner_pix_id
                and not rec.partner_bank_id.transactional_acc_type
            ):
                raise UserError(
                    self.env._(
                        "When the payment method is pix transfer, a pix key must be"
                        " informed, or the bank account with the type of account.\n"
                        "Payment Line: %(rec_name)s",
                        rec_name=rec.name,
                    )
                )

    # TODO: Implementar métodos para outros tipos cnab.
    #   _prepare_pagamento_line_vals
    #   _prepare_debito_automatico_line_vals
    #   _prepare_[...]_line_vals

    def _prepare_boleto_line_vals(self):
        return {
            "valor": self.amount_currency,
            "data_vencimento": self.date.strftime("%Y/%m/%d"),
            "nosso_numero": self.own_number,
            "documento_sacado": misc.punctuation_rm(self.partner_id.vat),
            "nome_sacado": self.partner_id.legal_name.strip()[:40],
            "numero": self.document_number,
            "endereco_sacado": str(
                self.partner_id.street_name + ", " + str(self.partner_id.street_number)
            )[:40],
            "bairro_sacado": self.partner_id.district.strip(),
            "cep_sacado": misc.punctuation_rm(self.partner_id.zip),
            "cidade_sacado": self.partner_id.city_id.name,
            "uf_sacado": self.partner_id.state_id.code,
            # Codigo da Ocorrencia usado pode variar por Banco, CNAB e operação
            # ex.: UNICRED 240/400 é 01 - Remessa*, 02 - Pedido de Baixa e
            # 06 - Alteração de vencimento . Veja que está sendo informado
            # o campo Code do objeto.
            "identificacao_ocorrencia": self.instruction_move_code_id.code,
        }
