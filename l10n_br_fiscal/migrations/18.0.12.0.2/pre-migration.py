# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The validity of the tax definitions (and so of the ICMS rules, which are
tax definitions) changes from a UTC datetime to the calendar date of the
company: convert the columns before the ORM casts them to the UTC date."""

from odoo.addons.l10n_br_fiscal.tools import datetime_columns_to_company_date


def migrate(cr, version):
    if not version:
        return
    datetime_columns_to_company_date(
        cr, "l10n_br_fiscal_tax_definition", ("date_start", "date_end")
    )
