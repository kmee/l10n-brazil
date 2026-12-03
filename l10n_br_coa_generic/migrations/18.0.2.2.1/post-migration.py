# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""Corrige o tipo das contas de despesa do grupo 5 nas empresas já criadas.

Dez contas de despesa do plano estavam com o tipo Outras receitas. O
carregamento do plano não altera o tipo de uma conta que já existe, então a
correção do modelo só vale para empresas novas. Aqui as contas criadas pelo
plano passam para Despesas, desde que ainda estejam com Outras receitas: uma
conta cujo tipo o usuário já trocou fica como está.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

XMLIDS = (
    "coa_generic_511701",  # Depreciação
    "coa_generic_511702",  # Amortização
    "coa_generic_511801",  # Perdas por Insolvência
    "coa_generic_512101",  # Multas de Trânsito
    "coa_generic_512102",  # Multas Fiscais
    "coa_generic_512103",  # Gastos com Festividades
    "coa_generic_512104",  # Brindes (CFOP 5910)
    "coa_generic_512105",  # Brindes (CFOP 6910)
    "coa_generic_512201",  # Valor residual de Ativo Permanente Vendido
    "coa_generic_512202",  # Valor residual de Ativo Permanente Baixado
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    companies = env["res.company"].with_context(active_test=False).search([])
    names = [f"{company.id}_{xmlid}" for company in companies for xmlid in XMLIDS]
    account_ids = (
        env["ir.model.data"]
        .search(
            [
                ("module", "=", "account"),
                ("model", "=", "account.account"),
                ("name", "in", names),
            ]
        )
        .mapped("res_id")
    )
    accounts = (
        env["account.account"]
        .browse(account_ids)
        .exists()
        .filtered(lambda account: account.account_type == "income_other")
    )
    accounts.write({"account_type": "expense"})
    _logger.info(
        "l10n_br_coa_generic: %s contas de despesa passaram para o tipo Despesas",
        len(accounts),
    )
