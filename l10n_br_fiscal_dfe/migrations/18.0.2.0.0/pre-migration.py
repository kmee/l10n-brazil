# Copyright 2026 KMEE
# License AGPL-3 or later (http://www.gnu.org/licenses/agpl)

from odoo.addons.l10n_br_fiscal_dfe.tools.legacy import save_legacy_company_config


def migrate(cr, version):
    """Keep the company DF-e configuration of 18.0.1 (environment, version,
    NSU, automatic query): the update drops its columns and table."""
    if version:
        save_legacy_company_config(cr)
