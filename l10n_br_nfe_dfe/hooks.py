# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo.addons.l10n_br_fiscal_dfe.tools.legacy import restore_legacy_company_config


def post_init_hook(env):
    """A database updated from l10n_br_fiscal_dfe 18.0.1 gets back the DF-e
    configuration of its companies (version, NSU, automatic query)."""
    restore_legacy_company_config(env, "nfe")
