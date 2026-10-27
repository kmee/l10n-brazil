# Copyright (C) 2022-Today - Engenere (<https://engenere.one>).
# @author Antônio S. Pereira Neto <neto@engenere.one>
# @author Felipe Motter Pereira <felipe@engenere.one>
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

import operator
import re
import time as _time
from datetime import datetime

import pytz

from unidecode import unidecode

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.safe_eval import safe_eval

DEFAULT_CNAB_TZ = "America/Sao_Paulo"


class _LocalTime:
    """``time`` for CNAB expressions: ``strftime`` uses the local time zone.

    The server runs in UTC, so ``time.strftime`` wrote the generation date and
    hour of the file header 3 hours ahead of the Brazilian clock (and the wrong
    day after 21h). Anything else is delegated to the standard ``time`` module.
    """

    def __init__(self, tz_name):
        self._tz = pytz.timezone(tz_name or DEFAULT_CNAB_TZ)

    def strftime(self, fmt, t=None):
        if t is not None:
            return _time.strftime(fmt, t)
        return datetime.now(self._tz).strftime(fmt)

    def __getattr__(self, name):
        return getattr(_time, name)


class CNABField(models.Model):
    _name = "l10n_br_cnab.line.field"
    _description = "Fields in CNAB lines."
    _order = "cnab_line_id, start_pos"

    name = fields.Char()

    computed_name = fields.Char(string="Field", compute="_compute_name")

    ref_name = fields.Char(
        string="Reference Name",
        help="Unique reference name to identify the cnab field, can be used to search"
        " the field content in python expressions in 'Dynamic Content'. "
        "It is generated automatically by aggregating the field name, starting "
        "position and ending position. ex:. 'field_name_001-015'",
        compute="_compute_ref_name",
    )

    meaning = fields.Char()
    cnab_line_id = fields.Many2one(
        "l10n_br_cnab.line", ondelete="cascade", required=True
    )
    cnab_group_id = fields.Many2one("cnab.line.field.group")
    start_pos = fields.Integer(string="Start Position")
    end_pos = fields.Integer(string="End Position")
    assumed_comma = fields.Integer(
        help="indicates the position of the comma within a numeric field."
    )
    type = fields.Selection(
        [
            ("alpha", "Alphanumeric"),
            ("raw", "Alphanumeric (verbatim)"),
            ("num", "Numeric"),
        ]
    )

    related_field_id = fields.Many2one("ir.model.fields")
    default_value = fields.Char()
    notes = fields.Char()
    raise_on_overflow = fields.Boolean(
        string="Strict Value Validation",
        default=False,
        help="When generating the CNAB file, raise an error instead of silently "
        "truncating or zero-filling: empty values, non-digit characters and "
        "values longer than the field size are rejected. Only applies to "
        "numeric fields. It is not applied to the preview.",
    )
    size = fields.Integer(compute="_compute_size")

    state = fields.Selection(
        selection=[("draft", "Draft"), ("review", "Review"), ("approved", "Approved")],
        readonly=True,
        default="draft",
    )
    content_source_model_id = fields.Many2one(
        comodel_name="ir.model", related="cnab_line_id.content_source_model_id"
    )
    content_source_field = fields.Char(
        help="Inform the field with the origin of the content, expressed with"
        " dot notation."
    )

    preview_field = fields.Char(compute="_compute_preview_field")

    resource_ref = fields.Reference(
        string="Reference",
        related="cnab_line_id.resource_ref",
    )

    sending_dynamic_content = fields.Char(
        help="Expression in Python to define the final value of the content,"
        "you can use the following predefined words:\n\n"
        "'content' returns the value of the mapped content source field.\n"
        "'time' class to handle date.\n"
        "'seq_batch' returns the batch sequence.\n"
        "'seq_record_detail' returns the sequence for detail record in the batch.\n"
        "'payment_way_code' return the batch payment way\n"
        "'payment_type_code' return the batch payment type\n"
        "'qty_batches' returns the number of batches\n"
        "'qty_records' returns the number of records\n"
        "'batch_detail_lines' returns a list of batch detail records."
        "'segment_code' returns the code of the segment defined in the header"
        " of the line."
    )

    content_dest_model_id = fields.Many2one(
        comodel_name="ir.model", related="cnab_line_id.content_dest_model_id"
    )
    content_dest_field = fields.Char(
        string="Content Destination Field",
        help="Inform the field with the origin of the content, expressed with"
        " dot notation.",
    )
    return_dynamic_content = fields.Char()

    def action_change_field(self):
        """
        Action for open select field wizard"
        """
        mapping_type = self.cnab_line_id.current_view
        return self._open_select_field_wizard(mapping_type)

    def action_change_field_sending(self):
        """
        Action for open select field wizard
        for mapping sending content
        """
        return self._open_select_field_wizard("sending")

    def action_change_field_return(self):
        """
        Action for open select field wizard
        for mapping return content
        """
        return self._open_select_field_wizard("return")

    def _open_select_field_wizard(self, mapping_type):
        if mapping_type == "sending":
            notation_field = self.content_source_field
            model_id = self.content_source_model_id
        if mapping_type == "return":
            notation_field = self.content_dest_field
            model_id = self.content_dest_model_id
        return {
            "name": _("Change Dot Notation Field"),
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "view_type": "form",
            "res_model": "field.select.wizard",
            "target": "new",
            "context": {
                "default_cnab_field_id": self.id,
                "default_notation_field": notation_field,
                "default_model_id": model_id.id,
                "default_current_view": mapping_type,
            },
        }

    def _compute_ref_name(self):
        for rec in self:
            name = rec.name or ""
            name = unidecode(name.replace(" ", "_").lower())
            rec.ref_name = f"{rec.start_pos}_{rec.end_pos}_{name}"

    @api.depends("resource_ref", "content_source_field", "sending_dynamic_content")
    def _compute_preview_field(self):
        for rec in self:
            preview = ""
            if rec.resource_ref:
                try:
                    ref_name, preview = rec.output(rec.resource_ref)
                    preview = preview.replace(" ", "⎵")
                except (ValueError, SyntaxError, UserError) as exc:
                    preview = str(exc)
            rec.preview_field = preview

    def output(self, resource_ref, **kwargs):
        "Compute output value for this field"
        strict = kwargs.pop("strict", False)
        for rec in self:
            value = rec.default_value or ""
            if rec.content_source_field and resource_ref:
                value = (
                    operator.attrgetter(rec.content_source_field)(resource_ref) or ""
                )
            if rec.sending_dynamic_content:
                value = rec.eval_compute_value(
                    value, rec.sending_dynamic_content, **kwargs
                )
            if strict and rec.raise_on_overflow:
                rec._check_strict_value(value, resource_ref)
            value = self.format(rec.size, rec.type, value)
            return self.ref_name, value

    def _check_strict_value(self, value, resource_ref=None):
        """Reject empty, non digit or oversized values (numeric fields only)."""
        self.ensure_one()
        if self.type != "num":
            return
        if isinstance(value, float):
            # amounts: the decimal separator is dropped by the formatting
            value = f"{value:.{self.assumed_comma}f}".replace(".", "")
        raw = str(value).strip()
        reason = False
        if not raw:
            reason = _("empty value")
        elif not raw.isdigit():
            reason = _("only digits are allowed (no separators or letters)")
        elif len(raw.lstrip("0")) > self.size:
            reason = _("value has more significant digits than the field size")
        if not reason:
            return
        payment_line = (
            resource_ref.name if resource_ref and "name" in resource_ref._fields else ""
        ) or ""
        partner = (
            resource_ref.partner_id.name
            if resource_ref and "partner_id" in resource_ref._fields
            else ""
        ) or ""
        hint = ""
        if (self.content_source_field or "").startswith("partner_bank_id"):
            hint = _(
                "\nFix the beneficiary's bank account (branch, account number "
                "and check digit) in the partner form."
            )
        raise UserError(
            _(
                "Invalid value for CNAB field '%(field)s' (positions "
                "%(start)s-%(end)s).\n"
                "Payment line: %(line)s\n"
                "Beneficiary: %(partner)s\n"
                "Value received: '%(value)s'\n"
                "Reason: %(reason)s. Expected up to %(size)s digit(s).%(hint)s"
            )
            % {
                "field": self.name,
                "start": self.start_pos,
                "end": self.end_pos,
                "line": payment_line,
                "partner": partner,
                "value": raw,
                "reason": reason,
                "size": self.size,
                "hint": hint,
            }
        )

    def format(self, size, value_type, value):
        """formats the value according to the specification"""
        if isinstance(value, float):
            value = f"{value:.{self.assumed_comma}f}"
        value = str(value)
        if value_type == "num":
            value = re.sub(r"[^0-9]", "", value)
            if self.raise_on_overflow and len(value) > size:
                # Itau strict fields only: leading zeros must not push
                # significant digits out of the field. Other layouts keep the
                # legacy behaviour (truncation of the value).
                stripped = value.lstrip("0")
                if len(stripped) <= size:
                    value = stripped
            value = value.zfill(size)
        if value_type == "raw":
            # verbatim content (PIX key or QR Code URL): keeps the case and
            # the "@", ".", "/", "-" and "+"; only accents are removed
            value = unidecode(value).strip()
            if len(value) > size:
                # a cut PIX key or QR Code URL is a different (invalid) one
                raise UserError(
                    _(
                        "The verbatim content '%(value)s' has %(length)s "
                        "characters and does not fit the %(size)s positions "
                        "of the CNAB field."
                    )
                    % {"value": value, "length": len(value), "size": size}
                )
            value = value.ljust(size)
        if value_type == "alpha":
            value = unidecode(value).upper()
            value = re.sub(r"[^A-Z0-9\s]", "", value)
            value = value.ljust(size)
        value = value[:size]
        return value

    def _cnab_tz_name(self):
        """Time zone of the file: context, user, company partner, else Brazil."""
        tz_name = (
            self.env.context.get("tz")
            or self.env.user.tz
            or self.env.company.partner_id.tz
        )
        return tz_name if tz_name in pytz.all_timezones_set else DEFAULT_CNAB_TZ

    def eval_compute_value(self, content, python_expression, **kwargs):
        "Execute python code and return computed value"
        self.ensure_one()
        safe_eval_dict = {
            "content": content,
            "time": _LocalTime(self._cnab_tz_name()),
            "datetime": datetime,
            "seq_batch": kwargs.get("seq_batch", ""),
            "seq_record_detail": kwargs.get("seq_record_detail", ""),
            "payment_way_code": kwargs.get("payment_way_code", ""),
            "payment_type_code": kwargs.get("payment_type_code", ""),
            "qty_batches": kwargs.get("qty_batches", ""),
            "qty_records": kwargs.get("qty_records", ""),
            "batch_detail_lines": kwargs.get("batch_detail_lines", []),
            "segment_code": self.cnab_line_id.segment_code or "",
        }
        return safe_eval(python_expression, safe_eval_dict)

    def _compute_name(self):
        for fld in self:
            fld.computed_name = (
                f"{fld.name} - Meaning: {fld.meaning} - Pos: "
                f"{fld.start_pos}:{fld.end_pos} - Type: {fld.type}"
            )

    @api.depends("start_pos", "end_pos")
    def _compute_size(self):
        for f in self:
            f.size = f.end_pos - f.start_pos + 1

    def unlink(self):
        lines = self.filtered(lambda line: line.state != "draft")
        if lines:
            raise UserError(_("You cannot delete an CNAB Field which is not draft !"))
        return super().unlink()

    def action_review(self):
        self.write({"state": "review"})

    def action_approve(self):
        self.write({"state": "approved"})

    def action_draft(self):
        self.write({"state": "draft"})

    def check_field(self):
        if self.start_pos > self.end_pos:
            raise UserError(
                _(
                    f"{self.name} in {self.cnab_line_id}: Start position is greater"
                    " than end position."
                )
            )
