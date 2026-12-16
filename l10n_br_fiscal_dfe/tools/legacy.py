# Copyright 2026 KMEE
# License AGPL-3 or later (http://www.gnu.org/licenses/agpl)
"""Company DF-e configuration of the 18.0.1 series of this module.

Up to 18.0.1 the DF-e configuration was ``res.company.dfe_version`` and
``res.company.dfe_environment``, and the NSU and the automatic query lived in
the records of ``l10n_br_fiscal.dfe`` (one per company). From 18.0.2 on the
configuration is typed per fiscal document (``nfe_dfe_version``,
``nfe_last_nsu``, ``nfe_auto_fetch`` in ``l10n_br_nfe_dfe``) and the
environment is the one of the fiscal document (``nfe_environment``).

The update drops the old columns and table, so the values are kept in
``LEGACY_TABLE`` before the update and given to the typed fields when the
module of the fiscal document is installed.

The automatic query is given back only when it really ran: the monitor had it
and the scheduled action of 18.0.1 (``LEGACY_CRON_XMLID``) was active. A copy
of a database whose automatic query runs (a test or staging copy of the
production) would query SEFAZ after the update: set the system parameter
``LEGACY_AUTO_FETCH_PARAM`` to ``False`` before the update to never give it
back, and deactivate the scheduled actions of the DF-e on such copies.
"""

import logging

from odoo.tools import SQL

_logger = logging.getLogger(__name__)

LEGACY_TABLE = "l10n_br_fiscal_dfe_legacy_company"
# scheduled action of the automatic query up to 18.0.1 (dropped by the update)
LEGACY_CRON_XMLID = ("l10n_br_fiscal_dfe", "ir_cron_search_dfe_documents")
# "False" (or "0") before the update: the automatic query is never given back
LEGACY_AUTO_FETCH_PARAM = "l10n_br_fiscal_dfe.legacy_restore_auto_fetch"


def _table_exists(cr, table):
    cr.execute("SELECT 1 FROM pg_class WHERE relname = %s AND relkind = 'r'", (table,))
    return bool(cr.fetchone())


def _columns(cr, table):
    cr.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = %s",
        (table,),
    )
    return {row[0] for row in cr.fetchall()}


def save_legacy_company_config(cr):
    """Keep the DF-e configuration of the companies before the update drops it.

    Runs once: an existing copy is never overwritten.
    """
    if _table_exists(cr, LEGACY_TABLE):
        return
    company_columns = _columns(cr, "res_company")
    if not {"dfe_version", "dfe_environment"} & company_columns:
        return
    version, environment = (
        SQL.identifier(column) if column in company_columns else SQL("NULL")
        for column in ("dfe_version", "dfe_environment")
    )
    cr.execute(
        SQL(
            """
        CREATE TABLE %s (
            company_id integer PRIMARY KEY,
            dfe_version varchar,
            dfe_environment varchar,
            last_nsu varchar,
            use_cron boolean,
            cron_active boolean
        )""",
            SQL.identifier(LEGACY_TABLE),
        )
    )
    cr.execute(
        """
        SELECT cron.active FROM ir_model_data imd
        JOIN ir_cron cron ON cron.id = imd.res_id
        WHERE imd.module = %s AND imd.name = %s AND imd.model = 'ir.cron'""",
        LEGACY_CRON_XMLID,
    )
    row = cr.fetchone()
    cron_active = bool(row and row[0])
    cr.execute(
        SQL(
            """
            INSERT INTO %s (company_id, dfe_version, dfe_environment, cron_active)
            SELECT id, %s, %s, %s FROM res_company""",
            SQL.identifier(LEGACY_TABLE),
            version,
            environment,
            cron_active,
        )
    )
    companies = cr.rowcount
    monitors = 0
    if _table_exists(cr, "l10n_br_fiscal_dfe") and {
        "company_id",
        "last_nsu",
        "use_cron",
    } <= _columns(cr, "l10n_br_fiscal_dfe"):
        # several monitors of a company: the highest NSU, and the automatic
        # query when any of them had it
        cr.execute(
            SQL(
                """
            UPDATE %s legacy
            SET last_nsu = dfe.last_nsu, use_cron = dfe.use_cron
            FROM (
                SELECT company_id,
                    (array_agg(last_nsu ORDER BY COALESCE(NULLIF(
                        regexp_replace(last_nsu, '[^0-9]', '', 'g'), ''), '0'
                    )::numeric DESC))[1] AS last_nsu,
                    bool_or(use_cron) AS use_cron
                FROM l10n_br_fiscal_dfe
                WHERE company_id IS NOT NULL
                GROUP BY company_id
            ) dfe
            WHERE legacy.company_id = dfe.company_id""",
                SQL.identifier(LEGACY_TABLE),
            )
        )
        monitors = cr.rowcount
    _logger.info(
        "DF-e configuration of %s company(ies) kept in %s, %s of them with a"
        " DF-e monitor; scheduled action of the automatic query active: %s",
        companies,
        LEGACY_TABLE,
        monitors,
        cron_active,
    )


def restore_legacy_company_config(env, fiscal_type):
    """Give the kept DF-e configuration to the typed fields of ``fiscal_type``.

    The version is restored, the NSU only when it is ahead of the current
    one. The automatic query only when it ran (see the module docstring). The
    environment is the one of the fiscal document: a different DF-e
    environment is reported, not applied.
    """
    cr = env.cr
    if not _table_exists(cr, LEGACY_TABLE):
        return
    Company = env["res.company"].sudo().with_context(active_test=False)
    cron_active = (
        "cron_active" if "cron_active" in _columns(cr, LEGACY_TABLE) else "NULL"
    )
    param = env["ir.config_parameter"].sudo().get_param(LEGACY_AUTO_FETCH_PARAM)
    auto_fetch_allowed = not param or param.strip().lower() not in ("false", "0")
    cr.execute(
        SQL(
            "SELECT company_id, dfe_version, dfe_environment, last_nsu, use_cron, "
            "%s FROM %s",
            SQL.identifier(cron_active) if cron_active != "NULL" else SQL("NULL"),
            SQL.identifier(LEGACY_TABLE),
        )
    )
    rows = cr.fetchall()
    for company_id, version, environment, last_nsu, use_cron, cron_on in rows:
        company = Company.browse(company_id).exists()
        if not company:
            continue
        vals = {}
        version_field = Company._fields.get(f"{fiscal_type}_dfe_version")
        if version and version_field:
            if version in dict(version_field._description_selection(env)):
                vals[version_field.name] = version
        nsu_field = Company._fields.get(f"{fiscal_type}_last_nsu")
        if nsu_field and last_nsu and last_nsu.isdigit():
            current = company[nsu_field.name] or "0"
            if int(last_nsu) > int(current if current.isdigit() else 0):
                vals[nsu_field.name] = last_nsu
        fetch_field = Company._fields.get(f"{fiscal_type}_auto_fetch")
        if fetch_field and use_cron:
            if cron_on and auto_fetch_allowed:
                vals[fetch_field.name] = True
                _logger.warning(
                    "Company %s: the automatic DF-e query of %s is ON again,"
                    " as before the update. On a copy of the production,"
                    " turn it off.",
                    company.display_name,
                    fiscal_type,
                )
            else:
                _logger.warning(
                    "Company %s had the automatic DF-e query, not given back: %s.",
                    company.display_name,
                    "its scheduled action was not seen active"
                    if auto_fetch_allowed
                    else f"the system parameter {LEGACY_AUTO_FETCH_PARAM} is off",
                )
        if vals:
            company.write(vals)
        environment_field = f"{fiscal_type}_environment"
        if (
            environment
            and environment_field in Company._fields
            and company[environment_field] != environment
        ):
            _logger.warning(
                "Company %s had the DF-e environment %s and the %s environment %s:"
                " the DF-e now uses the %s environment, check it.",
                company.display_name,
                environment,
                fiscal_type,
                company[environment_field],
                fiscal_type,
            )
        _logger.info(
            "DF-e configuration of company %s restored for %s: %s",
            company.display_name,
            fiscal_type,
            vals,
        )
