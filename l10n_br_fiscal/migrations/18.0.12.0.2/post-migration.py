# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from openupgradelib import openupgrade


@openupgrade.migrate()
def migrate(env, version):
    # the data file is noupdate, so an existing database only gets the date here
    openupgrade.load_data(
        env, "l10n_br_fiscal", "data/l10n_br_fiscal_tax_group_price_exclude.xml"
    )
