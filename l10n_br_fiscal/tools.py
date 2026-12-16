# Copyright (C) 2020  Renato Lima - Akretion <renato.lima@akretion.com.br>
# Copyright (C) 2014  KMEE - www.kmee.com.br
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

import logging
import os
import re
from datetime import datetime
from unicodedata import normalize

import pytz
from erpbrasil.base.misc import punctuation_rm

from odoo import SUPERUSER_ID, _, api, fields, tools
from odoo.tools import SQL

from .constants.fiscal import EVENT_ENV_HML, EVENT_ENV_PROD

_logger = logging.getLogger(__name__)


DEFAULT_COMPANY_TIMEZONE = "America/Sao_Paulo"


def company_timezone(company):
    """Return the time zone (``pytz``) the fiscal facts of ``company`` live in.

    The emission date and the month of the access key of a document are civil
    facts of the company that issues it, so they must be read in its time zone
    and never in the one of whoever is logged in, which differs from user to
    user (and may be empty).

    :param company: res.company (falls back to America/Sao_Paulo when the
        company/partner has no timezone set, or when there is no company).
        A res.partner is also accepted: res.company only carries a timezone
        through its partner_id, while res.partner carries it directly.
    :return: a ``pytz`` timezone.
    """
    partner = getattr(company, "partner_id", company) if company else None
    return pytz.timezone((partner and partner.tz) or DEFAULT_COMPANY_TIMEZONE)


def company_datetime(company, value=None):
    """Return ``value`` as an aware datetime in the time zone of the company.

    :param company: res.company used to resolve the timezone, see
        :func:`company_timezone`.
    :param value: Optional datetime (naive datetimes are assumed to be in
        UTC, as stored by Odoo); defaults to now().
    :return: An aware ``datetime`` in the company's local timezone.
    """
    if not value:
        value = fields.Datetime.now()
    if value.tzinfo is None:
        value = pytz.utc.localize(value)
    return value.astimezone(company_timezone(company))


def fiscal_reference_date(company, reference_date=None):
    """Return the civil (calendar) date, in the company's timezone, that
    ``reference_date`` falls on.

    Validity windows of fiscal data (``date_start``/``date_end`` as
    ``fields.Date``) are calendar dates of the legislation (e.g. "from
    January 1st, 2027"), so a UTC datetime is first turned into the local
    date of the company.
    """
    if not reference_date:
        reference_date = fields.Datetime.now()
    if not isinstance(reference_date, datetime):
        return reference_date
    partner = getattr(company, "partner_id", company) if company else None
    tz_name = (partner and partner.tz) or "America/Sao_Paulo"
    utc_dt = reference_date
    if utc_dt.tzinfo is None:
        utc_dt = pytz.utc.localize(utc_dt)
    return utc_dt.astimezone(pytz.timezone(tz_name)).date()


def datetime_columns_to_company_date(cr, table, columns):
    """Turn UTC datetime columns into the calendar date of the company.

    For the update that changes a ``fields.Datetime`` into a ``fields.Date``:
    the ORM casts the column with ``::date``, the date in UTC, so the end of a
    day in Brasilia (2026-12-31 23:59:59, stored 2027-01-01 02:59:59) would
    become the next day. Here a value is read in the time zone of the company
    of the row (``company_id``, the default one when the table has no such
    column or the row no company), except a value at exactly 00:00:00 UTC:
    that is a date written into the datetime (a script, a data file), its
    date is kept. A value that is neither the start nor the end of a local
    day (nor a date written) is logged, it may need a look.

    A column that is already a date is left alone, so the update can run
    again.

    :return: the columns converted.
    """
    cr.execute(
        """SELECT column_name FROM information_schema.columns
        WHERE table_name = %s AND column_name IN %s
        AND data_type = 'timestamp without time zone'""",
        (table, tuple(columns)),
    )
    found = {row[0] for row in cr.fetchall()}
    todo = [column for column in columns if column in found]
    if not todo:
        return []
    table_sql = SQL.identifier(table)
    tz_sql = SQL.identifier("_l10n_br_fiscal_tz")
    cr.execute(
        SQL(
            "ALTER TABLE %s ADD COLUMN %s varchar DEFAULT %s",
            table_sql,
            tz_sql,
            DEFAULT_COMPANY_TIMEZONE,
        )
    )
    cr.execute(
        "SELECT 1 FROM information_schema.columns"
        " WHERE table_name = %s AND column_name = 'company_id'",
        (table,),
    )
    if cr.fetchone():
        # the time zone of the company is the one of its partner (see
        # company_timezone), when PostgreSQL knows it
        cr.execute(
            SQL(
                """UPDATE %s rec SET %s = partner.tz
                FROM res_company company
                JOIN res_partner partner ON partner.id = company.partner_id
                WHERE company.id = rec.company_id
                AND partner.tz IN (SELECT name FROM pg_timezone_names)""",
                table_sql,
                tz_sql,
            )
        )
    for column in todo:
        column_sql = SQL.identifier(column)
        local = SQL("(%s AT TIME ZONE 'UTC' AT TIME ZONE %s)", column_sql, tz_sql)
        cr.execute(
            SQL(
                """SELECT id, %s, %s, %s FROM %s
                WHERE %s IS NOT NULL AND %s::time <> '00:00:00'
                AND %s::time NOT IN ('00:00:00', '23:59:59')
                ORDER BY id""",
                column_sql,
                local,
                tz_sql,
                table_sql,
                column_sql,
                column_sql,
                local,
            )
        )
        for rec_id, value, local_value, tz in cr.fetchall():
            _logger.warning(
                "%s %s: %s %s UTC is %s in %s, neither the start nor the end of"
                " a day: kept as the date %s, check it.",
                table,
                rec_id,
                column,
                value,
                local_value,
                tz,
                local_value.date(),
            )
        cr.execute(
            SQL(
                """ALTER TABLE %s ALTER COLUMN %s TYPE date USING
                CASE WHEN %s::time = '00:00:00' THEN %s::date ELSE %s::date END""",
                table_sql,
                column_sql,
                column_sql,
                column_sql,
                local,
            )
        )
        _logger.info(
            "%s.%s: datetime turned into the date of the company", table, column
        )
    cr.execute(SQL("ALTER TABLE %s DROP COLUMN %s", table_sql, tz_sql))
    return todo


def domain_field_codes(
    field_codes,
    field_name="code_unmasked",
    delimiter=",",
    operator1="=",
    operator2="=ilike",
    code_size=8,
):
    field_codes = field_codes.replace(" ", "").replace(".", "")
    if delimiter == ",":
        field_codes = field_codes.replace(";", ",")
    list_codes = [c for c in field_codes.split(delimiter) if c]

    domain = []

    if (
        len(list_codes) > 1
        and operator1 not in ("!=", "not ilike")
        and operator2 not in ("!=", "not ilike")
    ):
        domain += ["|"] * (len(list_codes) - 1)

    for n in list_codes:
        if "_" in n:
            code_part, exception_part = n.split("_", 1)
            domain += [
                "&",
                (field_name, operator1, code_part),
                ("exception", operator1, exception_part),
            ]
        elif len(n) == code_size:
            domain.append((field_name, operator1, n))
        elif len(n) < code_size:
            domain.append((field_name, operator2, n + "%"))

    return domain


def date_validity_domain(
    reference_date, date_start_field="date_start", date_end_field="date_end"
):
    """Domain fragment matching records valid on `reference_date`.

    A record is considered valid when it has no start date or the start
    date is not after `reference_date`, and it has no end date or the end
    date is not before `reference_date`.
    """
    return [
        "|",
        (date_start_field, "=", False),
        (date_start_field, "<=", reference_date),
        "|",
        (date_end_field, "=", False),
        (date_end_field, ">=", reference_date),
    ]


def path_edoc_company(company_id):
    db_name = company_id._cr.dbname
    filestore = tools.config.filestore(db_name)
    return "/".join([filestore, "edoc", punctuation_rm(company_id.vat)])


def build_edoc_path(
    company_id, ambiente, tipo_documento, ano, mes, serie=False, numero=False
):
    caminho = path_edoc_company(company_id)

    if ambiente not in (EVENT_ENV_PROD, EVENT_ENV_HML):
        _logger.error("Ambiente não informado, salvando na pasta de Homologação!")

    if ambiente == EVENT_ENV_PROD:
        caminho = os.path.join(caminho, "producao/")
    else:
        caminho = os.path.join(caminho, "homologacao/")

    caminho = os.path.join(caminho, tipo_documento)
    caminho = os.path.join(caminho, str(ano) + "-" + str(mes) + "/")

    if serie and numero:
        caminho = os.path.join(caminho, str(serie) + "-" + str(numero) + "/")
    try:
        os.makedirs(caminho, exist_ok=True)
    except Exception as e:
        _logger.error(f"Falha de permissão ao acessar diretorio do e-doc {e}")
    return caminho


# Control characters (TAB etc.) are rejected by the NF-e XSD text patterns,
# which only accept characters from space (0x20) upward.
_CONTROL_CHARS_RE = re.compile(r" *[\x00-\x1f\x7f][\x00-\x1f\x7f ]*")


def remove_non_ascii_characters(value):
    result = ""
    if value and isinstance(value, str):
        result = (
            normalize("NFKD", value)
            .encode("ASCII", "ignore")
            .decode("ASCII")
            .replace("\n", "")
            .replace("\r", "")
        )
        # Remaining control characters (e.g. TABs pasted from a spreadsheet)
        # become a single space; plain spaces are left untouched.
        result = _CONTROL_CHARS_RE.sub(" ", result).strip()

    return result


def set_journal_in_fiscal_operation(cr, company, values):
    """
    Set Journal in Fiscal Operation by updating the company-dependent journal_id field.
    :param company: Company Object
    :param values: Dict with Journal and Fiscal Operation
    """
    _logger.info(f"Setting Journal in Fiscal Operation for {company.name}...")
    env = api.Environment(cr, SUPERUSER_ID, {})
    for value in values:
        fiscal_operation = value.get("fiscal_operation")
        journal = value.get("journal")
        operation = env.ref(fiscal_operation)
        journal_record = env.ref(journal)
        operation.with_company(company).journal_id = journal_record


def cfop_geography_warning(cfop_code, issuer_partner, company):
    """Warn when a declared CFOP scope contradicts the real geography.

    CFOP first digit: 1/5 = intrastate, 2/6 = interstate,
    3/7 = foreign trade. Returns a translated message or False.
    """
    if not cfop_code:
        return False
    declared = cfop_code[0]
    issuer_country = issuer_partner.country_id
    company_country = company.country_id
    if declared in ("3", "7"):
        if issuer_country and company_country and issuer_country == company_country:
            return _(
                "Declared CFOP %(cfop)s is a foreign trade CFOP but issuer "
                "and company are both in %(country)s."
            ) % {"cfop": cfop_code, "country": company_country.name}
        return False
    if issuer_country and company_country and issuer_country != company_country:
        return _(
            "Declared CFOP %(cfop)s is a domestic CFOP but issuer "
            "(%(issuer)s) and company (%(company)s) are in different "
            "countries."
        ) % {
            "cfop": cfop_code,
            "issuer": issuer_country.name,
            "company": company_country.name,
        }
    issuer_state = issuer_partner.state_id
    company_state = company.state_id
    if not issuer_state or not company_state:
        return False
    same_state = issuer_state == company_state
    if declared in ("1", "5") and not same_state:
        return _(
            "Declared CFOP %(cfop)s is intrastate but issuer (%(issuer)s) "
            "and company (%(company)s) are in different states."
        ) % {
            "cfop": cfop_code,
            "issuer": issuer_state.code,
            "company": company_state.code,
        }
    if declared in ("2", "6") and same_state:
        return _(
            "Declared CFOP %(cfop)s is interstate but issuer and company "
            "are both in %(state)s."
        ) % {"cfop": cfop_code, "state": company_state.code}
    return False
