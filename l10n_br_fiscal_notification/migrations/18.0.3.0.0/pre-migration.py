# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from openupgradelib import openupgrade


@openupgrade.migrate()
def migrate(env, version):
    # The name is no longer unique: the definitions of each company repeat
    # it. Odoo drops the removed constraint only at the end of the update,
    # after the recomputed names already collided.
    openupgrade.logged_query(
        env.cr,
        """
        ALTER TABLE l10n_br_fiscal_document_email
        DROP CONSTRAINT IF EXISTS l10n_br_fiscal_document_email_name_company_unique
        """,
    )
