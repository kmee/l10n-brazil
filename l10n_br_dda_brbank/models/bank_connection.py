# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import inspect
import logging
import re
from datetime import timedelta

import httpx
from brbank import registro
from brbank.dda import CapacidadeDda
from brbank.erros import AdapterNaoEncontrado, ErroBrbank

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.l10n_br_bank_connection.models.connection import (
    GENERIC_FIELDS,
    _normalize_cnpj,
)
from odoo.addons.l10n_br_bank_connection.utils import config as bank_config
from odoo.addons.l10n_br_bank_connection.utils.runner import run_in_dedicated_loop
from odoo.addons.l10n_br_dda.constants import OPEN_STATES, STATUS_CANCELLED
from odoo.addons.l10n_br_dda.utils import normalize_digitable_line

from ..utils import debit_to_vals, same_payer, source_key
from .dda_event import CRON_XMLID

_logger = logging.getLogger(__name__)

INCREMENTAL_CRON_XMLID = "l10n_br_dda_brbank.ir_cron_dda_incremental"
ADMIN_GROUP = "l10n_br_bank_connection.group_bank_connection_admin"
# The listing filters by due date, so the incremental pull goes back a week.
INCREMENTAL_LOOKBACK_DAYS = 7
# Pages read looking for a boleto the bank says was paid.
LOOKUP_PAGES = 20
# Guard against a bank whose cursor never ends.
MAX_PAGES = 1000
# States in which a boleto left out of a full listing is taken as cancelled.
UNLISTED_STATES = (*OPEN_STATES, "linked")
# Keys of the DDA configuration filled from the DDA account of the connection.
ACCOUNT_KEYS = ("agencia", "conta_corrente", "digito_conta", "conta_com_digito")


class BankConnection(models.Model):
    _name = "l10n_br_bank_connection.connection"
    _inherit = ["l10n_br_bank_connection.connection", "mail.activity.mixin"]

    dda_enabled = fields.Boolean(
        string="DDA Enabled",
        readonly=True,
        copy=False,
        tracking=True,
        help="The connection captures the boletos registered against its CNPJ.",
    )
    dda_available = fields.Boolean(compute="_compute_dda_available")
    dda_own_access = fields.Boolean(
        compute="_compute_dda_available",
        help="The DDA of this bank is an API apart from the charge one: it works "
        "even if the charge side is not connected.",
    )
    dda_needs_account = fields.Boolean(compute="_compute_dda_available")
    dda_bank_account_id = fields.Many2one(
        comodel_name="res.partner.bank",
        string="DDA Account",
        domain="[('partner_id', '=', dda_company_partner_id)]",
        copy=False,
        tracking=True,
        help="Account the bank reads the DDA boletos of.",
    )
    dda_company_partner_id = fields.Many2one(related="company_id.partner_id")
    dda_account_with_digit = fields.Boolean(
        string="Account With Digit",
        help="Send the account number followed by its check digit. Turn it on if the "
        "bank refuses the account without the digit.",
    )
    dda_last_cursor = fields.Char(
        readonly=True,
        copy=False,
        help="Where an interrupted pull resumes: mode, due date filter and "
        "cursor of the page.",
    )
    dda_last_incremental = fields.Datetime(
        string="Last Incremental Pull", readonly=True
    )
    dda_last_full = fields.Datetime(string="Last Full Reconciliation", readonly=True)
    dda_event_ids = fields.One2many(
        comodel_name="l10n_br_dda.event",
        inverse_name="connection_id",
        string="DDA Events",
        readonly=True,
    )
    dda_pending_events = fields.Integer(compute="_compute_dda_pending_events")
    dda_sync_status_ids = fields.One2many(
        comodel_name="l10n_br_bank_connection.sync_status",
        inverse_name="connection_id",
        domain=[("domain", "=", "dda")],
        string="DDA Synchronization",
        readonly=True,
    )

    # === COMPUTE METHODS === #

    @api.depends("adapter")
    def _compute_dda_available(self):
        for connection in self:
            adapter_class = connection._dda_adapter_class()
            own = connection._dda_own_class()
            connection.dda_available = bool(adapter_class)
            connection.dda_own_access = bool(own)
            connection.dda_needs_account = "conta_corrente" in (
                connection._dda_config_keys(own)
            )

    def _compute_adapter_info(self):
        """Show the credentials the DDA API needs besides the charge ones."""
        res = super()._compute_adapter_info()
        for connection in self:
            own = connection._dda_own_class()
            if not own:
                continue
            keys = connection._dda_config_keys(own)
            for field_name, key in (
                ("uses_client_id", "client_id"),
                ("uses_client_secret", "client_secret"),
                ("uses_certificate", "certificado_pem"),
            ):
                connection[field_name] = connection[field_name] or key in keys
            if not connection._l10n_br_bank_dda_capable(
                connection._l10n_br_bank_adapter_class()
            ):
                labels = [
                    connection.capability_labels,
                    _("DDA (authorized direct debits)"),
                ]
                connection.capability_labels = ", ".join(filter(None, labels))
        return res

    def _compute_dda_pending_events(self):
        counts = {
            connection.id: count
            for connection, count in self.env["l10n_br_dda.event"]
            .sudo()
            ._read_group(
                [
                    ("connection_id", "in", self.ids),
                    ("state", "in", ("new", "error", "quarantine")),
                ],
                ["connection_id"],
                ["__count"],
            )
        }
        for connection in self:
            connection.dda_pending_events = counts.get(connection.id, 0)

    # === CONSTRAINTS === #

    @api.constrains("dda_bank_account_id", "company_id")
    def _check_dda_bank_account(self):
        for connection in self.sudo():
            account = connection.dda_bank_account_id
            if account and account.partner_id != connection.company_id.partner_id:
                raise ValidationError(
                    _(
                        "The DDA account of the connection %(name)s must be of the "
                        "company %(company)s.",
                        name=connection.name,
                        company=connection.company_id.name,
                    )
                )

    # === ADAPTER === #

    def _dda_own_class(self):
        """Adapter class of the banks whose DDA is apart from the charge, or None."""
        self.ensure_one()
        try:
            return registro.obter_classe_dda(self.adapter)
        except AdapterNaoEncontrado:
            return None

    def _dda_adapter_class(self):
        """Class that answers the DDA calls: the one of its own, or the charge one."""
        self.ensure_one()
        own = self._dda_own_class()
        if own:
            return own
        adapter_class = self._l10n_br_bank_adapter_class()
        if self._l10n_br_bank_dda_capable(adapter_class):
            return adapter_class
        return None

    @api.model
    def _dda_config_keys(self, adapter_class):
        """Configuration keys of a DDA adapter, by name."""
        if not adapter_class:
            return {}
        config_cls = bank_config.config_class(adapter_class)
        return {key["name"]: key for key in bank_config.describe(config_cls)}

    def _dda_config(self, adapter_class):
        """Configuration of the DDA adapter: credentials of the connection and the
        DDA account."""
        self.ensure_one()
        # Without bin_size, and from the database: the cache of a binary is per
        # bin_size.
        connection = self.sudo().with_context(bin_size=False)
        connection.invalidate_recordset(["certificate", "private_key"])
        keys = self._dda_config_keys(adapter_class)
        account = connection.dda_bank_account_id
        if "conta_corrente" in keys and not account:
            raise UserError(
                _("Choose the DDA account of the connection %s first.", self.name)
            )
        generic = {
            "conta": f"odoo-connection-{connection.id}",
            "ambiente": "sandbox" if connection.environment == "test" else "producao",
            "cnpj_empresa": _normalize_cnpj(connection.cnpj),
            "documento_pagador": _normalize_cnpj(connection.cnpj),
            "agencia": re.sub(r"\D", "", account.bra_number or ""),
            "conta_corrente": re.sub(r"\D", "", account.acc_number or ""),
            "digito_conta": (account.acc_number_dig or "").strip().upper(),
            "conta_com_digito": connection.dda_account_with_digit,
        }
        for field_name, key in GENERIC_FIELDS.items():
            value = connection[field_name]
            if value and connection._fields[field_name].type == "binary":
                value = base64.b64decode(value)
            generic[key] = value
        if connection.certificate_id:
            generic["certificado_pem"], generic["chave_pem"] = (
                connection._l10n_br_bank_certificate_record_pems()
            )

        def known(field_name, secret):
            # The settings are of the charge API: the DDA one has fewer.
            settings = connection._l10n_br_bank_load_json(field_name)
            return {
                name: value
                for name, value in settings.items()
                if name in keys
                and name not in ACCOUNT_KEYS
                and keys[name]["secret"] == secret
            }

        try:
            return bank_config.build(
                bank_config.config_class(adapter_class),
                generic,
                known("extra_config", False),
                known("secret_config", True),
            )
        except bank_config.ConfigError as error:
            details = ", ".join(error.missing + error.unknown + error.misplaced)
        except ErroBrbank as error:
            details = str(error)
        raise UserError(
            _(
                "Incomplete DDA configuration of the connection %(name)s: %(details)s",
                name=self.name,
                details=details,
            )
        )

    def _dda_run(self, operation, record=True):
        """Call the bank through the DDA adapter.

        A failure of a DDA apart from the charge says nothing about the state of the
        connection, which is of the charge side.
        """
        self.ensure_one()
        own = self._dda_own_class()
        if not own:
            return self._l10n_br_bank_run(operation, record=record)
        if not self.active:
            raise UserError(_("The bank connection %s is archived.", self.name))
        config = self._dda_config(own)
        transport = self._l10n_br_bank_http_transport()

        async def call():
            kwargs = {}
            if transport is not None:
                kwargs["client"] = httpx.AsyncClient(transport=transport)
            adapter = own(config, **kwargs)
            try:
                result = operation(adapter)
                if inspect.isawaitable(result):
                    result = await result
                return result
            finally:
                await adapter.aclose()

        try:
            return run_in_dedicated_loop(call)
        except ErroBrbank as error:
            raise UserError(
                _(
                    "The DDA query of the connection %(name)s failed: " "%(error)s",
                    name=self.name,
                    error=error,
                )
            ) from error

    def _dda_supports(self, capability=None):
        """Whether the adapter takes part in DDA (and has `capability`)."""
        self.ensure_one()
        adapter_class = self._dda_adapter_class()
        if not adapter_class:
            return False
        if capability is None:
            return True
        return getattr(CapacidadeDda, capability) in adapter_class.capacidades_dda

    def _dda_require(self, capability):
        if not self._dda_supports(capability):
            raise UserError(
                _(
                    "The bank adapter of %s does not support this DDA operation.",
                    self.name,
                )
            )

    # === WEBHOOK === #

    def _l10n_br_bank_handle_webhook(self, body, headers):
        """DDA side of the webhook: store the events, process them in a cron."""
        counts = super()._l10n_br_bank_handle_webhook(body, headers)
        if not self._dda_supports("WEBHOOK"):
            return counts
        # Parsing is local work: it must not flip the state of the connection.
        events = self._dda_run(
            lambda adapter: adapter.parse_webhook_dda(body, headers), record=False
        )
        created = self.env["l10n_br_dda.event"].sudo()._dda_store(self, events)
        if created:
            self.env.ref(CRON_XMLID).sudo()._trigger()
        counts["dda"] = counts.get("dda", 0) + len(events)
        counts["dda_new"] = counts.get("dda_new", 0) + len(created)
        return counts

    # === TEST === #

    def _l10n_br_bank_test_connection(self):
        lines = super()._l10n_br_bank_test_connection()
        if self.dda_enabled and self._dda_supports("RESUMO"):
            cnpj = self.cnpj
            summary = self._dda_run(lambda adapter: adapter.resumo_debitos(cnpj))
            total = f"{summary.valor_total:.2f}"
            lines.append(
                _(
                    "DDA: %(count)s boletos, total %(total)s.",
                    count=summary.quantidade,
                    total=total,
                )
            )
        return lines

    # === ACTIONS === #

    def _dda_notification(self, message, kind="success"):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.name,
                "message": message,
                "type": kind,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }

    def action_enable_dda(self):
        """Turn DDA on at the bank and start capturing the boletos.

        A bank without that operation is asked for a page of boletos instead: the
        DDA is turned on there by the company, and a refusal shows up here.
        """
        self.ensure_one()
        self.check_access("write")
        cnpj = self.cnpj
        if self._dda_supports("ATIVACAO"):
            self._dda_run(lambda adapter: adapter.ativar_dda(cnpj))
        else:
            self._dda_require("CONSULTA")
            self._dda_run(lambda adapter: adapter.listar_debitos(cnpj))
        self.write({"dda_enabled": True})
        self._l10n_br_bank_sync_report(
            "dda", "warning", _("DDA enabled, waiting for the first synchronization.")
        )
        # The first pull is a full one (no full reconciliation yet).
        self.env.ref(INCREMENTAL_CRON_XMLID).sudo()._trigger()
        return self._dda_notification(_("DDA enabled."))

    def action_disable_dda(self):
        """Stop capturing, and turn DDA off at the bank if its API does it.

        The boletos already captured stay.
        """
        self.ensure_one()
        self.check_access("write")
        cnpj = self.cnpj
        if self._dda_supports("ATIVACAO"):
            self._dda_run(lambda adapter: adapter.desativar_dda(cnpj))
        self.write({"dda_enabled": False, "dda_last_cursor": False})
        self._l10n_br_bank_sync_report("dda", "warning", _("DDA disabled."))
        return self._dda_notification(_("DDA disabled."))

    def action_dda_sync_now(self):
        """Pull the listing now (a full one while there was none)."""
        self.ensure_one()
        self.check_access("write")
        if not self.dda_enabled:
            raise UserError(_("Enable DDA on this connection first."))
        total = self._dda_pull(full=not self.dda_last_full)
        status = self.dda_sync_status_ids[:1]
        if status.state == "warning":
            return self._dda_notification(status.message, "warning")
        return self._dda_notification(_("%s boletos synchronized.", total))

    # === BANK SIDE CHANGES === #

    def _dda_bank_enabled(self):
        """The bank says DDA was turned on."""
        self.ensure_one()
        if not self.dda_enabled:
            self.sudo().write({"dda_enabled": True})
        self._l10n_br_bank_sync_report("dda", True, _("DDA enabled at the bank."))

    def _dda_bank_disabled(self):
        """The bank says DDA was turned off: stop pulling and warn an admin."""
        self.ensure_one()
        message = _("DDA was disabled at the bank.")
        self.sudo().write({"dda_enabled": False, "dda_last_cursor": False})
        self._l10n_br_bank_sync_report("dda", False, message)
        self._dda_schedule_admin_activity(
            message,
            _("No new boleto arrives until DDA is enabled again on the connection."),
        )

    def _dda_schedule_admin_activity(self, summary, note):
        self.ensure_one()
        if self.activity_ids.filtered(lambda activity: activity.summary == summary):
            return
        group = self.env.ref(ADMIN_GROUP).sudo()
        admins = group.users.filtered(lambda user: user.active and not user.share)
        user = self.create_uid if self.create_uid in admins else admins[:1]
        if not user:
            _logger.warning("DDA connection %s: no administrator to warn", self.id)
            return
        self.activity_schedule(
            "mail.mail_activity_data_todo",
            summary=summary,
            note=note,
            user_id=user.id,
        )

    # === LOOKUP === #

    def _dda_lookup(self, debits):
        """Find boletos (vals of the event) in the listing of the bank."""
        self.ensure_one()
        wanted = {debit["digitable_line"] for debit in debits}
        due_dates = [debit.get("date_due") for debit in debits]
        since = (
            fields.Date.to_date(min(due_dates))
            if all(due_dates) and due_dates
            else None
        )
        cnpj = self.cnpj

        async def look(adapter):
            found = {}
            cursor = None
            for _page in range(LOOKUP_PAGES):
                page = await adapter.listar_debitos(cnpj, desde=since, cursor=cursor)
                for item in page.itens:
                    if item.linha_digitavel in wanted:
                        found[item.linha_digitavel] = debit_to_vals(item)
                following = page.cursor_proximo
                if len(found) == len(wanted) or not following or following == cursor:
                    break
                cursor = following
            return found

        return self._dda_run(look)

    # === PULL === #

    @api.model
    def _dda_pack_cursor(self, mode, since, cursor):
        return "|".join((mode, since.isoformat() if since else "", cursor))

    def _dda_resume_cursor(self, mode, since):
        """Cursor of an interrupted pull of the same kind and filter, or None."""
        self.ensure_one()
        parts = (self.dda_last_cursor or "").split("|")
        if (
            len(parts) == 3
            and parts[0] == mode
            and parts[1] == (since.isoformat() if since else "")
            and parts[2]
        ):
            return parts[2]
        return None

    def _dda_since(self):
        """Due date filter of the incremental pull."""
        self.ensure_one()
        last = self.dda_last_incremental or self.dda_last_full
        if not last:
            return None
        return last.date() - timedelta(days=INCREMENTAL_LOOKBACK_DAYS)

    def _dda_pull(self, full=False):
        """Read the listing of the bank into the DDA inbox, committing page by page."""
        self.ensure_one()
        self._dda_require("CONSULTA")
        mode = "full" if full else "inc"
        since = None if full else self._dda_since()
        cursor = self._dda_resume_cursor(mode, since)
        cnpj = self.cnpj
        started = fields.Datetime.now()
        key = source_key(self)
        debit_model = self.env["l10n_br_dda.debit"]
        event_model = self.env["l10n_br_dda.event"]
        total = skipped = unreadable = 0
        unstable = False
        period = None
        resumed = bool(cursor)
        complete = False
        listed = debit_model.browse()
        for _page in range(MAX_PAGES):

            async def read(adapter, c=cursor):
                page = await adapter.listar_debitos(cnpj, desde=since, cursor=c)
                return page, adapter.periodo_dda(since)

            page, covered = self._dda_run(read)
            unreadable += page.ignorados
            unstable = unstable or page.instavel
            if period and covered:
                # A pass over midnight: only the days every page covered.
                covered = max(period[0], covered[0]), min(period[1], covered[1])
            period = covered
            vals_list = [
                debit_to_vals(debit)
                for debit in page.itens
                if same_payer(cnpj, debit.cnpj_pagador)
            ]
            with self.env.cr.savepoint():
                stored = debit_model._dda_upsert(vals_list, "api", key)
            stored_lines = set(stored.sudo().mapped("digitable_line"))
            missing = [
                vals
                for vals in vals_list
                if normalize_digitable_line(vals["digitable_line"]) not in stored_lines
            ]
            total += len(vals_list) - len(missing)
            skipped += len(missing)
            listed |= stored
            following = page.cursor_proximo
            complete = not following
            if following == cursor:
                following = None
            self.sudo().write(
                {
                    "dda_last_cursor": self._dda_pack_cursor(mode, since, following)
                    if following
                    else False
                }
            )
            event_model._dda_commit()
            if not following:
                break
            cursor = following
        gone = unlisted = debit_model.browse()
        only_open = self._dda_adapter_class().so_abertos
        # A resumed or cut pass did not read every page; an empty one proves nothing.
        if full and complete and not resumed and listed:
            if not only_open:
                gone = self._dda_cancel_unlisted(listed, started)
            elif not unstable:
                unlisted = self._dda_flag_unlisted(listed, started, period)
        done = {"dda_last_incremental": started}
        if full:
            done["dda_last_full"] = started
        self.sudo().write(done)
        mode_label = _("full") if full else _("incremental")
        message = _(
            "%(count)s boletos listed (%(mode)s).", count=total, mode=mode_label
        )
        if skipped:
            message += " " + _(
                "%(skipped)s boletos skipped: no company has the payer CNPJ "
                "%(cnpj)s, or the boleto has no digitable line or amount.",
                skipped=skipped,
                cnpj=cnpj,
            )
        if gone:
            message += " " + _(
                "%s boletos left the listing and were cancelled.", len(gone)
            )
        if unlisted:
            message += " " + _(
                "%s boletos are no longer listed: check before paying.", len(unlisted)
            )
        if unreadable:
            message += " " + _("%s unreadable boletos skipped.", unreadable)
        silent = only_open and complete and not (resumed or total or skipped)
        silent = silent and not unreadable
        if silent:
            waiting = self._dda_unlisted(listed, started)
            message += " " + _(
                "The bank listed no open boleto: check the registration of the account "
                "as an electronic payer. %s boletos are still open in the inbox.",
                len(waiting),
            )
        self._l10n_br_bank_sync_report(
            "dda", "warning" if skipped or unreadable or silent else True, message
        )
        event_model._dda_commit()
        return total

    def _dda_unlisted(self, listed, started):
        """Open and linked boletos of the connection a full listing left out.

        Boletos seen after `started` (a webhook during the pass) are kept.
        """
        self.ensure_one()
        return (
            self.env["l10n_br_dda.debit"]
            .sudo()
            .search(
                [
                    (
                        "source_ids",
                        "any",
                        [
                            ("source_key", "=", source_key(self)),
                            ("last_seen", "<", started),
                        ],
                    ),
                    ("state", "in", UNLISTED_STATES),
                    ("id", "not in", listed.ids),
                ]
            )
        )

    def _dda_cancel_unlisted(self, listed, started):
        """Cancel the boletos a full listing left out.

        The bank has no cancelled status: a boleto the beneficiary cancels just
        leaves the listing.
        """
        gone = self._dda_unlisted(listed, started)
        for debit in gone:
            debit._dda_apply_status(STATUS_CANCELLED)
        return gone

    def _dda_flag_unlisted(self, listed, started, period):
        """Warn of the boletos left out by a bank that lists only the open ones.

        They were paid or cancelled, and the bank does not say which. A boleto due
        out of `period` was not asked for, and one whose installment is in a payment
        order leaves the listing because of that payment.
        """

        def unexplained(debit):
            if period and not (
                debit.date_due and period[0] <= debit.date_due <= period[1]
            ):
                return False
            paylines = debit.allocation_ids.move_line_id.payment_line_ids
            return all(payline.order_id.state == "cancel" for payline in paylines)

        unlisted = self._dda_unlisted(listed, started).filtered(unexplained)
        return unlisted._dda_mark_unlisted(started)

    @api.model
    def _dda_connections(self):
        connections = self.sudo().search(
            [("dda_enabled", "=", True), ("active", "=", True)]
        )
        return connections.filtered(
            lambda connection: connection.dda_own_access
            or connection.state in ("connected", "error")
        )

    @api.model
    def _dda_run_cron(self, full):
        event_model = self.env["l10n_br_dda.event"]
        for connection in self._dda_connections():
            try:
                connection._dda_pull(full=full or not connection.dda_last_full)
            except Exception as error:  # pylint: disable=broad-except
                # One connection failing must not stop the others; the
                # transaction may be aborted, so drop what it did not commit.
                event_model._dda_rollback()
                _logger.warning(
                    "DDA connection %s: pull failed (%s)",
                    connection.id,
                    type(error).__name__,
                )
                connection._l10n_br_bank_sync_report(
                    "dda", False, f"{type(error).__name__}: {error}"[:200]
                )
            event_model._dda_commit()

    @api.model
    def _cron_dda_incremental(self):
        self._dda_run_cron(full=False)

    @api.model
    def _cron_dda_reconcile(self):
        self._dda_run_cron(full=True)
