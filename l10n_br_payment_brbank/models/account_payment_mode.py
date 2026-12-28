# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .payment_provider import BRBANK

# From the least to the most control over what goes to the bank.
SEND_MODE_CONTROL = {"auto": 0, "daily": 1, "approval": 2}


class AccountPaymentMode(models.Model):
    """The payment mode reaches the bank through `payment_provider_id` of
    the base, the single link; this module only shows what the bank does."""

    _inherit = "account.payment.mode"

    payment_provider_code = fields.Selection(related="payment_provider_id.code")
    brbank_capabilities = fields.Char(related="payment_provider_id.brbank_capabilities")
    brbank_sandbox_validated = fields.Boolean(
        related="payment_provider_id.brbank_sandbox_validated"
    )
    brbank_instruction_send_mode = fields.Selection(
        selection=[
            ("auto", "Automatic"),
            ("daily", "At the end of the day"),
            ("approval", "Only after approval"),
        ],
        string="Send bank instructions",
        default="auto",
        required=True,
        help="When the write-off and the rebate of a boleto go to the bank.",
    )
    brbank_release_time = fields.Float(
        string="Sending time",
        default=18.0,
        help="Time of the day, in the timezone of the company, when the pending "
        "instructions are sent to the bank.",
    )
    brbank_reminder_minutes = fields.Integer(
        string="Reminder interval (minutes)",
        default=60,
        help="How often the approvers are warned of the pending instructions.",
    )
    brbank_last_reminder = fields.Datetime(
        string="Last reminder", readonly=True, copy=False
    )
    brbank_ask_before_issue = fields.Boolean(string="Ask before issuing boletos")

    def _brbank_release_cutoff(self, now):
        """The sending time of the day of `now`, both naive UTC."""
        self.ensure_one()
        tz = pytz.timezone(self.company_id.partner_id.tz or "America/Sao_Paulo")
        day = pytz.utc.localize(now).astimezone(tz).date()
        # 23.999 would round up to the next day.
        minutes = min(round(self.brbank_release_time * 60), 24 * 60 - 1)
        cutoff = tz.localize(
            datetime.combine(day, time.min) + timedelta(minutes=minutes)
        )
        return cutoff.astimezone(pytz.utc).replace(tzinfo=None)

    def _brbank_next_release_text(self, now):
        """When the held instructions go to the bank: at today's sending time, or
        tomorrow's once it passed."""
        self.ensure_one()
        day_minutes = min(round(self.brbank_release_time * 60), 24 * 60 - 1)
        hhmm = "{:02d}:{:02d}".format(*divmod(day_minutes, 60))
        if now < self._brbank_release_cutoff(now):
            return self.env._("today at %s", hhmm)
        return self.env._("tomorrow at %s", hhmm)

    def _brbank_remind_approvers(self, count, now):
        """Warn the approvers of the company of the instructions held for the end
        of the day or for their approval, once per reminder interval."""
        self.ensure_one()
        last = self.brbank_last_reminder
        if last and now - last < timedelta(minutes=self.brbank_reminder_minutes):
            return
        approvers = self.env.ref(
            "l10n_br_payment_brbank.group_brbank_instruction_approver"
        ).users.filtered(lambda user: self.company_id in user.company_ids)
        for approver in approvers:
            mode = self.with_context(lang=approver.lang)
            env = mode.env
            if mode.brbank_instruction_send_mode == "approval":
                message = env._(
                    "%(count)s boleto instructions wait for an approver. "
                    "Send or refuse them in Invoicing > Customers > "
                    "Instructions to release.",
                    count=count,
                )
            else:
                message = env._(
                    "%(count)s boleto instructions go to the bank %(when)s. "
                    "Review or refuse them in Invoicing > Customers > "
                    "Instructions to release.",
                    count=count,
                    when=mode._brbank_next_release_text(now),
                )
            approver._bus_send(
                "simple_notification",
                {
                    "title": env._("Boleto instructions"),
                    "message": message,
                    "sticky": True,
                    "type": "warning",
                },
            )
        self.brbank_last_reminder = now

    @api.constrains("brbank_release_time", "brbank_reminder_minutes")
    def _check_brbank_release_settings(self):
        for mode in self:
            if not 0 <= mode.brbank_release_time < 24:
                raise ValidationError(_("The sending time must be within the day."))
            if mode.brbank_reminder_minutes < 5:
                raise ValidationError(
                    _("The reminder interval must be at least 5 minutes.")
                )

    @api.constrains("payment_boleto_protest_days", "payment_provider_id")
    def _check_brbank_protest_days(self):
        for mode in self.filtered("payment_boleto_protest_days"):
            provider = mode.payment_provider_id.sudo()
            if provider.code != BRBANK or provider._brbank_protests_on_registration():
                continue
            raise ValidationError(
                _(
                    "The bank of the payment provider %s does not take the protest "
                    "at the registration of the boleto: leave the protest days at 0.",
                    provider.name,
                )
            )

    @api.constrains("payment_boleto_negativation_days", "payment_provider_id")
    def _check_brbank_negativation_days(self):
        for mode in self.filtered("payment_boleto_negativation_days"):
            provider = mode.payment_provider_id.sudo()
            if (
                provider.code != BRBANK
                or provider._brbank_negativates_on_registration()
            ):
                continue
            raise ValidationError(
                _(
                    "The bank of the payment provider %s does not take the "
                    "negativation at the registration of the boleto: leave the "
                    "negativation days at 0.",
                    provider.name,
                )
            )

    def _brbank_send_control(self):
        """How much the send mode controls; no payment mode sends at once."""
        return SEND_MODE_CONTROL[self.brbank_instruction_send_mode or "auto"]
