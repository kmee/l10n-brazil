# Copyright (C) 2009 - TODAY Renato Lima - Akretion
# Copyright (C) 2019 - TODAY Raphaël Valyi - Akretion
# Copyright (C) 2020 - TODAY Luis Felipe Mileo - KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from contextlib import contextmanager
from datetime import datetime, time

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tools import float_compare, frozendict

from odoo.addons.l10n_br_fiscal.constants.fiscal import (
    DOCUMENT_ISSUER_COMPANY,
    DOCUMENT_ISSUER_PARTNER,
    DOCUMENT_STATE_CANCEL,
    DOCUMENT_STATE_DRAFT,
    EDOC_PURPOSE_DEVOLUCAO,
    FISCAL_IN_OUT_ALL,
    FISCAL_OUT,
    MODELO_FISCAL_NFCE,
    MODELO_FISCAL_NFE,
    SITUACAO_EDOC_DENEGADA,
)
from odoo.addons.l10n_br_fiscal.models.document_line import IMPORT_REVIEW_CONTEXT_KEY

from .constants import (
    MOVE_TO_OPERATION,
)


class AccountMove(models.Model):
    _name = "account.move"
    _fiscal_decorator_model = "l10n_br_fiscal.document"
    _inherit = [
        _name,
        "l10n_br_account.decorator.mixin",
        "l10n_br_fiscal.report.filter.mixin",
    ]

    # an account.move has normally 0 or 1 related fiscal document:
    # - 0 when it is not related to a Brazilian company for instance.
    # - 1 otherwise (usually). In this case the _inherits system
    # makes it easy to edit all the fiscal document (lines) fields
    # through the account.move form.
    # in some rare cases an account.move may have several fiscal
    # documents (1 on each account.move.line). In this case
    # fiscal_document_id might be used only to sync the "main" fiscal
    # document (or the one currently imported or edited). In this case,
    # fiscal_document_ids contains all the line fiscal documents.
    _inherits = {_fiscal_decorator_model: "fiscal_document_id"}

    _order = "date DESC, name DESC"

    document_electronic = fields.Boolean(
        related="document_type_id.electronic",
        string="Electronic?",
    )

    fiscal_document_id = fields.Many2one(
        comodel_name="l10n_br_fiscal.document",
        string="Fiscal Document",
        copy=False,
        ondelete="cascade",
        store=True,
        readonly=False,
        index="btree_not_null",
    )

    fiscal_document_ids = fields.One2many(
        comodel_name="l10n_br_fiscal.document",
        string="Fiscal Documents",
        compute="_compute_fiscal_document_ids",
        help="""In some rare cases (NFS-e, CT-e...) a single account.move
        may have several different fiscal documents related to its account.move.lines.
        """,
    )

    show_update_fiscal_operation = fields.Boolean(
        string="Fiscal Operation Changed",
        store=False,
        help="Technical field: the fiscal operation of the invoice was changed "
        "and some product lines keep another one.",
    )

    fiscal_operation_type = fields.Selection(
        selection=FISCAL_IN_OUT_ALL,
        related=None,
        compute="_compute_fiscal_operation_type",
    )

    @api.onchange("partner_id")
    def _inverse_partner_id(self):
        for move in self:
            move.proxy_partner_id = move.partner_id

    @api.onchange("partner_shipping_id")
    def _inverse_partner_shipping_id(self):
        for move in self:
            move.proxy_partner_shipping_id = move.partner_shipping_id

    @api.onchange("company_id")
    def _inverse_company_id(self):
        for move in self:
            move.proxy_company_id = move.company_id

    # account.move.user_id is a related field pointing to invoice_user_id,
    # so it may not be present in create/write vals. We sync from
    # invoice_user_id directly to ensure proxy_user_id gets the value.
    @api.onchange("invoice_user_id")
    def _inverse_user_id(self):
        for move in self:
            move.proxy_user_id = move.invoice_user_id

    @api.model
    def _sync_proxy_fields_vals(self, vals):
        if "proxy_partner_id" not in vals and "partner_id" in vals:
            vals["proxy_partner_id"] = vals["partner_id"]
        if "proxy_partner_shipping_id" not in vals and "partner_shipping_id" in vals:
            vals["proxy_partner_shipping_id"] = vals["partner_shipping_id"]
        if "proxy_company_id" not in vals and "company_id" in vals:
            vals["proxy_company_id"] = vals["company_id"]
        if "proxy_user_id" not in vals and "invoice_user_id" in vals:
            vals["proxy_user_id"] = vals["invoice_user_id"]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._sync_proxy_fields_vals(vals)
            # Prevent Odoo's tax_totals widget from obliterating the fiscal
            # tax values: it adds every tax on top of the base, while ICMS, II,
            # PIS and COFINS are already inside the price of a fiscal document.
            if "tax_totals" in vals and (
                vals.get("fiscal_operation_id")
                or vals.get("imported_document")
                or self.env.context.get("force_fiscal_amount_recompute")
            ):
                vals.pop("tax_totals")
        moves = super().create(vals_list)
        moves._cap_financial_only_deductions()
        return moves

    def _create_missing_fiscal_document(self, vals):
        """Give a draft move that has no fiscal document the one it now needs.

        An invoice may be saved without a fiscal document type (no fiscal
        document is created for it, see l10n_br_fiscal.document#create). When
        the type (or the serie) is chosen later, the delegated fields would be
        written to an empty record and the constraint on document_type_id
        would refuse the save. So, as the create does, the fiscal document is
        created now, from the move.

        Posted moves are left alone: they keep the constraint, a posted
        invoice cannot become a fiscal one. The opposite way (clearing the
        type of a draft that already has a fiscal document) is not handled
        here on purpose: the document stays, only its type is cleared.
        """
        if not (vals.get("document_type_id") or vals.get("document_serie_id")):
            return
        if vals.get("fiscal_document_id"):
            return
        FiscalDocument = self.env["l10n_br_fiscal.document"].with_context(
            create_from_account=True, allow_fiscal_access=True
        )
        for move in self.filtered(
            lambda m: (
                m.state == "draft"
                and not m.fiscal_document_id
                and m.move_type != "entry"
            )
        ):
            document = FiscalDocument.create(
                {
                    "document_type_id": vals.get("document_type_id"),
                    "document_serie_id": vals.get("document_serie_id"),
                    "proxy_company_id": move.company_id.id,
                    "proxy_partner_id": move.partner_id.id,
                    "proxy_partner_shipping_id": move.partner_shipping_id.id,
                    "proxy_user_id": move.invoice_user_id.id,
                    "issuer": (
                        DOCUMENT_ISSUER_COMPANY
                        if MOVE_TO_OPERATION[move.move_type] == FISCAL_OUT
                        else DOCUMENT_ISSUER_PARTNER
                    ),
                }
            )
            move.write({"fiscal_document_id": document.id})

    def _create_missing_fiscal_lines(self, vals):
        """Create the fiscal lines of the invoice lines that have none.

        A fiscal line only exists with a fiscal operation (see
        l10n_br_fiscal.document.line#create), so the invoice lines of a draft
        saved without fiscal data get theirs when the operation is chosen.
        """
        if not vals.get("fiscal_operation_id"):
            return
        FiscalLine = self.env["l10n_br_fiscal.document.line"].with_context(
            create_from_account=True, allow_fiscal_access=True
        )
        for move in self.filtered(
            lambda m: m.state == "draft" and m.fiscal_document_id
        ):
            for line in move.invoice_line_ids.filtered(
                lambda aml: (
                    aml.display_type == "product" and not aml.fiscal_document_line_id
                )
            ):
                fiscal_line = FiscalLine.create(
                    {
                        "document_id": move.fiscal_document_id.id,
                        "fiscal_operation_id": vals["fiscal_operation_id"],
                        "proxy_name": line.name,
                        "proxy_product_id": line.product_id.id,
                        "proxy_quantity": line.quantity,
                        "proxy_price_unit": line.price_unit,
                        "uom_id": line.product_uom_id.id,
                    }
                )
                line.write({"fiscal_document_line_id": fiscal_line.id})

    def write(self, vals):
        self._sync_proxy_fields_vals(vals)
        self._create_missing_fiscal_document(vals)
        self._create_missing_fiscal_lines(vals)
        # Pop tax_totals to prevent Odoo from overriding our tax lines on save
        if "tax_totals" in vals and (
            any(self.mapped("fiscal_operation_id"))
            or any(self.mapped("imported_document"))
            or self.env.context.get("force_fiscal_amount_recompute")
        ):
            vals.pop("tax_totals")

        res = super().write(vals)
        if "partner_id" in vals:
            self._onchange_ind_final()
        return res

    def _inverse_tax_totals(self):
        # Never let the tax_totals widget override the tax values of a fiscal
        # document: the widget's total is the base plus every tax, so applying
        # it rebuilds the payment term line from a total that no longer matches
        # the fiscal one and the entry stops balancing.
        if self.env.context.get("force_fiscal_amount_recompute"):
            # Import flow: the move is still being assembled and
            # imported_document may not be written yet, so skip the
            # inverse for the whole batch.
            return
        # Regular (UI) flow: run the standard inverse only for the moves
        # that carry no fiscal document.
        moves = self.filtered(
            lambda move: not move.fiscal_operation_id and not move.imported_document
        )
        return super(AccountMove, moves)._inverse_tax_totals()

    @api.onchange("document_type_id")
    def _onchange_document_type_id_br(self):
        """Fill what the fiscal document computes on creation.

        A move saved without a document type has no fiscal document, so the
        fields delegated to it come empty when the type is chosen afterwards,
        although some of them are required for a document.
        """
        for move in self.filtered("document_type_id"):
            if not move.ind_final:
                move.ind_final = move.partner_id.ind_final or "1"
            if not move.issuer:
                move.issuer = (
                    DOCUMENT_ISSUER_COMPANY
                    if MOVE_TO_OPERATION.get(move.move_type) == FISCAL_OUT
                    else DOCUMENT_ISSUER_PARTNER
                )

    @api.onchange("company_id")
    def _onchange_company_id_br(self):
        if self.fiscal_document_id:
            self.fiscal_document_id.company_id = self.company_id

    # Also on the operation and the document type: each onchange rebuilds the
    # delegated fiscal document from the form values, without its partner, and
    # rules computed on it (ind_final of a non-contributor) need the partner.
    @api.onchange("partner_id", "fiscal_operation_id", "document_type_id")
    def _onchange_partner_id_br(self):
        if self.fiscal_document_id:
            self.fiscal_document_id.partner_id = self.partner_id

    @api.constrains("fiscal_document_id", "document_type_id")
    def _check_fiscal_document_type(self):
        for rec in self:
            if rec.document_type_id and not rec.fiscal_document_id:
                raise UserError(
                    self.env._(
                        "You cannot set a document type when the move has no"
                        " Fiscal Document!"
                    )
                )

    @api.depends("line_ids", "fiscal_document_id")
    def _compute_fiscal_document_ids(self):
        for move in self:
            docs = move.fiscal_document_id
            for line in move.invoice_line_ids:
                docs |= line.document_id
            move.fiscal_document_ids = docs

    @api.depends("move_type", "fiscal_operation_id")
    def _compute_fiscal_operation_type(self):
        for inv in self:
            if inv.move_type == "entry":
                # if it is a Journal Entry there is nothing to do.
                inv.fiscal_operation_type = False
                continue
            if inv.fiscal_operation_id:
                inv.fiscal_operation_type = (
                    inv.fiscal_operation_id.fiscal_operation_type
                )
            else:
                inv.fiscal_operation_type = MOVE_TO_OPERATION[inv.move_type]

    @api.model
    def _get_fiscal_lines_field_name(self):
        return "invoice_line_ids"

    def _get_report_fiscal_totals(self):
        # _inherits brings the fields of the fiscal document, not its methods
        self.ensure_one()
        return (
            self.fiscal_document_id._get_report_fiscal_totals()
            if self.fiscal_document_id
            else False
        )

    @api.onchange("ind_final")
    def _onchange_ind_final(self):
        """Propagate ind_final from the invoice header to its lines.

        The document mixin defines the same onchange on
        l10n_br_fiscal.document, but account.move uses _inherits (not
        _inherit) to delegate to the fiscal document, so the mixin's
        @api.onchange never fires in the account.move Form context.
        We must re-declare it here so the Form triggers it when
        ind_final changes (e.g. after a partner_id change that
        recomputes ind_final via _compute_ind_final).
        """
        for line in self.invoice_line_ids:
            if line.ind_final != self.ind_final:
                line.ind_final = self.ind_final

    @api.onchange("fiscal_operation_id")
    def _onchange_fiscal_operation_id_show_update(self):
        """Offer to give the new operation of the invoice to the product lines
        that keep another one (they are not changed silently: a refund or a
        document with several operations depends on it)."""
        self.show_update_fiscal_operation = bool(
            self.fiscal_operation_id
            and self._origin.fiscal_operation_id != self.fiscal_operation_id
            and self.invoice_line_ids.filtered(
                lambda line: line.display_type == "product"
                and line.fiscal_operation_id
                and line.fiscal_operation_id != self.fiscal_operation_id
            )
        )

    def action_update_fiscal_operation_lines(self):
        """Give the fiscal operation of the invoice to all its product lines
        and map them again (CFOP, taxes, accounts and amounts)."""
        self._remap_fiscal_lines(operation_from_header=True)
        for move in self:
            move.message_post(
                body=self.env._(
                    "The product lines got the fiscal operation %(operation)s "
                    "and their taxes were computed again.",
                    operation=move.fiscal_operation_id.display_name,
                )
            )

    def _remap_fiscal_lines(self, document_date=None, operation_from_header=False):
        """Map the lines again on the fiscal rules in force on document_date
        or, with operation_from_header, after giving them the fiscal operation
        of the invoice."""
        not_draft = self.filtered(
            lambda move: (
                move.state != "draft"
                or not move.fiscal_operation_id
                or move.imported_document
                or move.fiscal_document_id.state_edoc != DOCUMENT_STATE_DRAFT
            )
        )
        if not_draft:
            raise UserError(
                self.env._(
                    "Only draft invoices with a fiscal operation can have their "
                    "taxes computed again: %(moves)s",
                    moves=", ".join(not_draft.mapped("display_name")),
                )
            )
        container = {"records": self}
        with self._check_balanced(container), self._sync_dynamic_lines(container):
            for move in self:
                if document_date:
                    vals = {"document_date": document_date}
                    if move.date_in_out and move.date_in_out < document_date:
                        vals["date_in_out"] = document_date
                    if move.invoice_date:
                        vals["invoice_date"] = fields.Datetime.context_timestamp(
                            move, document_date
                        ).date()
                    move.write(vals)
                if operation_from_header:
                    move.invoice_line_ids.filtered(
                        lambda line: line.display_type == "product"
                    ).write({"fiscal_operation_id": move.fiscal_operation_id.id})
                move.fiscal_document_id._onchange_document_date()

    def ensure_one_doc(self):
        self.ensure_one()
        if len(self.fiscal_document_ids) > 1:
            raise UserError(
                self.env._(
                    "More than 1 fiscal document!"
                    "You should open the fiscal view"
                    "and perform the action on each document!"
                )
            )

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        move_type = self.env.context.get("default_move_type", "out_invoice")
        if move_type and move_type != "entry":
            defaults["fiscal_operation_type"] = MOVE_TO_OPERATION[move_type]
            if defaults["fiscal_operation_type"] == FISCAL_OUT:
                defaults["issuer"] = DOCUMENT_ISSUER_COMPANY
            else:
                defaults["issuer"] = DOCUMENT_ISSUER_PARTNER
        return defaults

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type="form", **options):
        """Separate cached views whose fiscal line edit mode differs."""
        key = super()._get_view_cache_key(view_id, view_type, **options)
        is_br = self.env.company.country_id.code == "BR"
        if view_type != "form" or not is_br:
            return key + (is_br,)
        return key + (
            is_br,
            self.env.user.has_group("l10n_br_account.group_line_fiscal_detail"),
            bool(self.env.context.get("force_line_fiscal_detail")),
        )

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        if self.env.company.country_id.code != "BR" or view_type != "form":
            return arch, view
        if view_type == "form" and self.env.company.country_id.code == "BR":
            arch = self.env["l10n_br_fiscal.document.line"].inject_fiscal_fields(arch)

        # The Brazilian footer already shows the document totals computed by the
        # fiscal engine. The native widget recomputes them with its own rules and
        # adds the price included taxes (ICMS, PIS, COFINS, IBS, CBS) on top of a
        # subtotal that already carries them, so it must not be displayed.
        # "attrs" was dropped in Odoo 17.0: the modifier is now a plain attribute.
        for tax_totals_node in arch.xpath(
            "//field[@name='tax_totals'][@widget='account-tax-totals-field']"
        ):
            tax_totals_node.set("invisible", "1")

        if view_type == "form" and (
            self.env.user.has_group("l10n_br_account.group_line_fiscal_detail")
            or self.env.context.get("force_line_fiscal_detail")
        ):
            for sub_tree_node in arch.xpath("//field[@name='invoice_line_ids']/list"):
                sub_tree_node.attrib["editable"] = ""

        return arch, view

    @api.depends(
        # "line_ids.matched_debit_ids.debit_move_id.move_id.payment_id.is_matched",
        "line_ids.matched_debit_ids.debit_move_id.move_id.line_ids.amount_residual",
        "line_ids.matched_debit_ids.debit_move_id.move_id.line_ids.amount_residual_currency",
        # "line_ids.matched_credit_ids.credit_move_id.move_id.payment_id.is_matched",
        "line_ids.matched_credit_ids.credit_move_id.move_id.line_ids.amount_residual",
        "line_ids.matched_credit_ids.credit_move_id.move_id.line_ids.amount_residual_currency",
        "line_ids.balance",
        "line_ids.currency_id",
        "line_ids.amount_currency",
        "line_ids.amount_residual",
        "line_ids.amount_residual_currency",
        # "line_ids.payment_id.state",
        "line_ids.full_reconcile_id",
        "state",
        "direction_sign",
        "fiscal_operation_id",
        "fiscal_line_ids.cfop_id",
        "fiscal_line_ids.fiscal_amount_untaxed",
        "fiscal_line_ids.fiscal_amount_tax",
    )
    def _compute_amount(self):
        result = super()._compute_amount()
        for move in self.filtered(lambda m: m.fiscal_operation_id):
            sign = -move.direction_sign
            inv_line_ids = move.line_ids.filtered(
                lambda line: (
                    line.display_type == "product"
                    and (not line.cfop_id or line.cfop_id.finance_move)
                )
            )
            move.amount_untaxed = sum(inv_line_ids.mapped("fiscal_amount_untaxed"))
            move.amount_tax = sum(inv_line_ids.mapped("fiscal_amount_tax"))
            move.amount_untaxed_signed = sign * sum(
                inv_line_ids.mapped("fiscal_amount_untaxed")
            )
            move.amount_untaxed_in_currency_signed = sign * sum(
                inv_line_ids.mapped("fiscal_amount_untaxed")
            )
            move.amount_tax_signed = sign * sum(
                inv_line_ids.mapped("fiscal_amount_tax")
            )
            move.amount_total = sum(inv_line_ids.mapped("fiscal_amount_total"))

            financial_only = move._get_financial_only_subtotal()
            if financial_only:
                move.amount_untaxed += financial_only
                move.amount_untaxed_signed += sign * financial_only
                move.amount_untaxed_in_currency_signed += sign * financial_only
                move.amount_total += financial_only

        return result

    def _get_financial_only_subtotal(self):
        """Sum of the lines that are not part of the fiscal document but
        weigh on the amount to pay (see account.move.line#_is_financial_only_line).
        """
        self.ensure_one()
        lines = self.line_ids.filtered(
            lambda line: line.display_type == "product"
            and line._is_financial_only_line()
        )
        return sum(lines.mapped("price_subtotal"))

    def _cap_financial_only_deductions(self):
        """A deduction that is not part of the fiscal document (down payment,
        vendor deposit) never takes the amount to pay below zero: a negative
        invoice would be turned into a refund by the sale and purchase flows,
        and a refund cannot carry the fiscal document of the goods. What is not
        deducted here is left to the next invoice of the order."""
        for move in self.filtered(
            lambda m: m.fiscal_operation_id and m.is_invoice(include_receipts=True)
        ):
            currency = move.currency_id
            deductions = move.invoice_line_ids.filtered(
                lambda line: line.display_type == "product"
                and line._is_financial_only_line()
                and line.currency_id.compare_amounts(line.price_subtotal, 0.0) < 0
                and line.quantity
            )
            if not deductions:
                continue
            available = move.amount_financial_total + sum(
                (move.invoice_line_ids - deductions)
                .filtered(lambda line: line._is_financial_only_line())
                .mapped("price_subtotal")
            )
            to_drop = self.env["account.move.line"]
            for line in deductions.sorted("id"):
                deduction = -line.price_subtotal
                take = max(min(deduction, available), 0.0)
                if currency.is_zero(take):
                    to_drop |= line
                elif currency.compare_amounts(take, deduction) < 0:
                    line.price_unit = take / abs(line.quantity)
                available -= take
            to_drop.unlink()

    @api.depends("document_type_id")
    def _compute_l10n_latam_document_type(self):
        """Override to map fiscal document_type_id to l10n_latam_document_type_id.

        Optional compatibility: this module does not depend on
        l10n_latam_invoice_document; the mapping only runs when it is installed.
        When l10n_latam_invoice_document is installed, it requires
        l10n_latam_document_type_id for posted invoices on journals that use documents.
        This override ensures that when a fiscal document_type_id is set
        (from l10n_br_fiscal), the corresponding l10n_latam_document_type_id is also
        set based on matching code.
        """
        # Store current values to avoid clearing them
        current_values = {move.id: move.l10n_latam_document_type_id for move in self}

        if hasattr(super(), "_compute_l10n_latam_document_type"):
            super()._compute_l10n_latam_document_type()

        # Only proceed if l10n_latam_invoice_document is installed
        if "l10n_latam.document.type" not in self.env:
            return

        # Restore values that were set but cleared by super()
        for move in self:
            if current_values[move.id] and not move.l10n_latam_document_type_id:
                move.l10n_latam_document_type_id = current_values[move.id]

        # The fiscal document_type_id is the source of truth: the upstream compute
        # picks the first available LATAM type (NF-e), which is wrong for any
        # other fiscal type (NFS-e, NFC-e...), so the LATAM type follows the
        # fiscal one while the invoice can still be edited.
        for move in self.filtered(
            lambda m: m.document_type_id and m.state == "draft" and not m.posted_before
        ):
            latam_doc_type = self._find_latam_document_type(
                move.document_type_id, move.company_id
            )
            if latam_doc_type and move.l10n_latam_document_type_id != latam_doc_type:
                move.l10n_latam_document_type_id = latam_doc_type

    @api.model
    def _find_latam_document_type(self, document_type, company):
        # A Brazilian company may have another fiscal country (demo data), so
        # the company country wins when it is BR.
        country = (
            company.country_id
            if company.country_id.code == "BR"
            else company.account_fiscal_country_id
        )
        return self.env["l10n_latam.document.type"].search(
            [
                ("code", "=", document_type.code),
                ("country_id", "=", country.id),
            ],
            limit=1,
        )

    @api.depends(
        "l10n_latam_document_type_id", "journal_id", "issuer", "document_type_id"
    )
    def _compute_l10n_latam_manual_document_number(self):
        # Soft dependency: only called when l10n_latam_invoice_document is
        # installed, which defines the field and this compute.
        return super()._compute_l10n_latam_manual_document_number()

    def _is_manual_document_number(self):
        # A fiscal document issued by the company is numbered by its serie,
        # also when it is booked in a purchase journal (e.g. the inbound NF-e
        # of an import): there is no vendor number to type in.
        if self.document_type_id and self.issuer == DOCUMENT_ISSUER_COMPANY:
            return False
        return super()._is_manual_document_number()

    def _compute_imported_terms(self):
        """Build the payment terms of an imported document from its file.

        Without the installments the file declares, the compute below falls
        back to a single term dated by invoice_date_due, which the importation
        never fills. The declared amounts are kept when they add up to the
        document total; otherwise the total is split by their weight, so the
        move still balances.
        """
        self.ensure_one()
        installments = self.fiscal_document_id._get_imported_installments()
        declared = sum(amount for _date, amount in installments)
        if not installments or not declared:
            return

        company_currency = self.company_id.currency_id
        if (
            self.currency_id == company_currency
            and company_currency.compare_amounts(declared, self.amount_total) == 0
        ):
            sign = 1 if self.is_inbound(include_receipts=True) else -1
            terms = {}
            for date, amount in installments:
                key = frozendict(
                    {
                        "move_id": self.id,
                        "date_maturity": fields.Date.to_date(date),
                        "discount_date": False,
                    }
                )
                balance = terms.get(key, {}).get("balance", 0.0) + sign * amount
                terms[key] = {"balance": balance, "amount_currency": balance}
            self.needed_terms = terms
            return

        balance_left = self.amount_total_signed
        amount_left = self.amount_total_in_currency_signed
        terms = {}
        for position, (date, amount) in enumerate(installments, start=1):
            if position == len(installments):
                balance, amount_currency = balance_left, amount_left
            else:
                share = amount / declared
                balance = company_currency.round(self.amount_total_signed * share)
                amount_currency = self.currency_id.round(
                    self.amount_total_in_currency_signed * share
                )
                balance_left -= balance
                amount_left -= amount_currency
            key = frozendict(
                {
                    "move_id": self.id,
                    "date_maturity": fields.Date.to_date(date),
                    "discount_date": False,
                }
            )
            if key in terms:
                terms[key]["balance"] += balance
                terms[key]["amount_currency"] += amount_currency
            else:
                terms[key] = {
                    "balance": balance,
                    "amount_currency": amount_currency,
                }
        self.needed_terms = terms

    @api.depends(
        "invoice_payment_term_id",
        "invoice_date",
        "currency_id",
        "amount_total_in_currency_signed",
        "invoice_date_due",
        "invoice_line_ids.cfop_id",
        "amount_financial_total",
    )
    def _compute_needed_terms(self):
        """
        Similar to the _compute_needed_terms super method in the account module,
        but ensure moves are balanced in Brazil when there is a fiscal_operation_id.
        """
        res = None
        invoices_with_fiscal_op = self.filtered(lambda inv: inv.fiscal_operation_id)
        invoices_without_fiscal_op = self - invoices_with_fiscal_op
        if invoices_without_fiscal_op:
            res = super(AccountMove, invoices_without_fiscal_op)._compute_needed_terms()

        for invoice in invoices_with_fiscal_op:
            is_draft = invoice.id != invoice._origin.id
            invoice.needed_terms = {}
            invoice.needed_terms_dirty = True
            sign = 1 if invoice.is_inbound(include_receipts=True) else -1
            if invoice.is_invoice(True) and invoice.invoice_line_ids:
                if invoice.imported_document:
                    invoice._compute_imported_terms()
                # the installments declared by the imported document win; without
                # them the payment term of the bill applies, as in any other bill
                if not invoice.needed_terms and invoice.invoice_payment_term_id:
                    if is_draft:
                        tax_amount_currency = 0.0
                        untaxed_amount_currency = 0.0
                        untaxed_amount = 0.0
                        for line in invoice.invoice_line_ids:
                            if line.cfop_id and not line.cfop_id.finance_move:
                                pass
                            else:
                                untaxed_amount_currency += line.price_subtotal
                                untaxed_amount += invoice.company_currency_id.round(
                                    line.price_subtotal / line.currency_rate
                                )
                        tax_amount = tax_amount_currency
                    else:
                        tax_amount_currency = tax_amount = 0.0
                        if invoice.imported_document:
                            # the lines are the ones of the file, which may not
                            # add up to the fiscal financial total (withheld
                            # value without a withholding tax, for instance):
                            # the terms split what the lines do add up to, as
                            # the single due date does
                            untaxed_amount_currency = (
                                invoice.amount_total_in_currency_signed
                            )
                            untaxed_amount = invoice.amount_total_signed
                        else:
                            financial_total = (
                                invoice.amount_financial_total
                                + invoice._get_financial_only_subtotal()
                            )
                            untaxed_amount_currency = financial_total * sign
                            # the other lines of the entry in the company currency
                            untaxed_amount = invoice.amount_total_signed
                    invoice_payment_terms = (
                        invoice.invoice_payment_term_id._compute_terms(
                            date_ref=invoice.invoice_date
                            or invoice.date
                            or fields.Date.context_today(invoice),
                            currency=invoice.currency_id,
                            tax_amount_currency=tax_amount_currency,
                            tax_amount=tax_amount,
                            untaxed_amount_currency=untaxed_amount_currency,
                            untaxed_amount=untaxed_amount,
                            company=invoice.company_id,
                            sign=sign,
                        )
                    )
                    for term in invoice_payment_terms["line_ids"]:
                        key = frozendict(
                            {
                                "move_id": invoice.id,
                                "date_maturity": fields.Date.to_date(term.get("date")),
                                "discount_date": invoice_payment_terms.get(
                                    "discount_date"
                                ),
                                # "discount_percentage": invoice_payment_terms.get(
                                #     "discount_percentage"
                                # ),
                            }
                        )
                        values = {
                            "balance": term.get("company_amount"),
                            "amount_currency": term.get("foreign_amount"),
                            "discount_amount_currency": invoice_payment_terms.get(
                                "discount_amount_currency"
                            )
                            or 0.0,
                            "discount_balance": invoice_payment_terms.get(
                                "discount_balance"
                            )
                            or 0.0,
                            "discount_date": invoice_payment_terms.get("discount_date"),
                            # "discount_percentage": invoice_payment_terms.get(
                            #     "discount_percentage"
                            # ),
                        }
                        if key not in invoice.needed_terms:
                            invoice.needed_terms[key] = values
                        else:
                            invoice.needed_terms[key]["balance"] += values["balance"]
                            invoice.needed_terms[key]["amount_currency"] += values[
                                "amount_currency"
                            ]
                if not invoice.needed_terms:
                    invoice.needed_terms = {}
                    invoice.needed_terms[
                        frozendict(
                            {
                                "move_id": invoice.id,
                                "date_maturity": fields.Date.to_date(
                                    invoice.invoice_date_due
                                ),
                                "discount_date": False,
                                # "discount_percentage": 0,
                            }
                        )
                    ] = {
                        "balance": invoice.amount_total_signed,
                        "amount_currency": invoice.amount_total_in_currency_signed,
                    }
        return res

    def _get_protected_vals(self, vals, records):
        """
        Overriden to deal with _inherits and the fiscal document(.line)
        WARNING: override is not calling the super method! (TODO fix if possible)
        """
        protected = set()
        for fname in vals:
            if fname == "tax_totals":
                # Skip protecting tax_totals since it is updated explicitly
                # after create/write, same as the native override this one
                # replaces. Protecting it here freezes the whole group of
                # computed fields sharing its @api.depends, including the
                # totals the accounting engine needs to recompute to keep the
                # entry balanced.
                continue
            if (
                records._name == "account.move"
                and records.fiscal_document_id
                and records.fiscal_document_id._fields.get(fname)
            ) or (
                records._name == "account.move.line"
                and records.fiscal_document_line_id
                and records.fiscal_document_line_id._fields.get(fname)
            ):
                continue
            field = records._fields[fname]
            if field.inverse or (field.compute and not field.readonly):
                protected.update(self.pool.field_computed.get(field, [field]))
        return [(protected, rec) for rec in records] if protected else []

    @contextmanager
    def _sync_dynamic_lines(self, container):
        with self._disable_recursion(container, "skip_invoice_sync") as disabled:
            if disabled:
                yield
                return
        with super()._sync_dynamic_lines(container):
            yield
        self.update_payment_term_number()

    def _get_rounded_base_and_tax_lines(self, round_from_tax_lines=True):
        """Recompute the taxes when the currency rate of the invoice changes.

        On a rate change the core keeps the tax lines in foreign currency and
        only applies the new rate to them. A fiscal invoice has more than one
        tax line for the same base (the tax and its deductible counterpart, the
        withholdings), and spreading the existing lines over the new tax
        details halves some of them on every change: the entry no longer
        matches the fiscal document and the receivable takes the difference.
        The fiscal taxes do not depend on the rate, so compute them again.
        """
        if round_from_tax_lines == "reapply_currency_rate" and self.fiscal_operation_id:
            round_from_tax_lines = False
        return super()._get_rounded_base_and_tax_lines(
            round_from_tax_lines=round_from_tax_lines
        )

    @contextmanager
    def _sync_tax_lines(self, container):
        with super()._sync_tax_lines(container):
            yield
        self._sync_fiscal_product_amounts(container)

    def _sync_fiscal_product_amounts(self, container):
        moves = container["records"].filtered(
            lambda move: move.fiscal_operation_id and move.is_invoice(True)
        )
        lines = moves.line_ids.filtered(lambda line: line.display_type == "product")
        amount_currency_field = lines._fields["amount_currency"]
        for line in lines:
            if self.env.is_protected(amount_currency_field, line):
                continue
            amount_currency = (
                line._fiscal_unsigned_amount_currency() * line.move_id.direction_sign
            )
            if line.currency_id.compare_amounts(line.amount_currency, amount_currency):
                line.amount_currency = amount_currency
            if line.currency_id == line.company_id.currency_id:
                if line.company_id.currency_id.compare_amounts(
                    line.balance, amount_currency
                ):
                    line.balance = amount_currency
        if lines:
            self.env.add_to_compute(lines._fields["debit"], lines)
            self.env.add_to_compute(lines._fields["credit"], lines)

    def update_payment_term_number(self):
        for move in self.filtered(
            lambda m: m.fiscal_operation_id and m.is_invoice(include_receipts=True)
        ):
            payment_term_lines_sorted = move.line_ids.filtered(
                lambda line: line.display_type == "payment_term"
            ).sorted(key=lambda line: line.date_maturity)
            total = len(payment_term_lines_sorted)
            for idx, line in enumerate(payment_term_lines_sorted, start=1):
                number = f"{idx}-{total}"
                # payment_term_number feeds the stored _compute_name of the aml;
                # only write (and re-trigger the rename) when it actually changes.
                if line.payment_term_number != number:
                    line.with_context(skip_invoice_sync=True).write(
                        {"payment_term_number": number}
                    )

    def unlink(self):
        """Allow to delete draft or cancelled invoices"""
        unlink_moves = self.env["account.move"]
        unlink_documents = self.env["l10n_br_fiscal.document"]
        for move in self:
            if not move.exists():
                continue
            if move.fiscal_document_id and move.fiscal_document_id:
                unlink_documents |= move.fiscal_document_id
            unlink_moves |= move
        result = super(AccountMove, unlink_moves).unlink()
        unlink_documents.unlink()
        return result

    @api.depends("move_type", "fiscal_operation_id")
    def _compute_journal_id(self):
        fisc_operation_driven = self.filtered(
            lambda move: (
                move.fiscal_operation_id and move.fiscal_operation_id.journal_id
            )
        )
        for move in fisc_operation_driven:
            move.journal_id = self.fiscal_operation_id.journal_id
        return super(AccountMove, self - fisc_operation_driven)._compute_journal_id()

    def open_fiscal_document(self):
        """
        If there is only 1 fiscal document (usual case), open
        the fiscal form view for it.
        Open the tree view in the case of several fiscal documents.
        """
        self.ensure_one()

        # doubt: is this in/out/all action selection relevant?
        if self.env.context.get("move_type") == "out_invoice":
            xmlid = "l10n_br_fiscal.document_out_action"
        elif self.env.context.get("move_type") == "in_invoice":
            xmlid = "l10n_br_fiscal.document_in_action"
        else:
            xmlid = "l10n_br_fiscal.document_all_action"
        action = self.env["ir.actions.act_window"]._for_xml_id(xmlid)

        if len(self.fiscal_document_ids) == 1:
            form_view = [(self.env.ref("l10n_br_fiscal.document_form").id, "form")]
            if "views" in action:
                action["views"] = form_view + [
                    (state, view) for state, view in action["views"] if view != "form"
                ]
            else:
                action["views"] = form_view
            action["res_id"] = self.fiscal_document_ids[0].id
        else:
            action["domain"] = [("id", "in", self.fiscal_document_ids.ids)]
        return action

    def button_draft(self):
        """Set the move to draft state, handling fiscal documents."""
        if self.env.context.get("in_button_cancel"):
            # Odoo 17 core button_cancel() calls button_draft() to reset posted
            # moves before cancelling them. The fiscal document has already
            # been cancelled by action_document_cancel() above, so skip the
            # back2draft to keep it in 'cancelada' (matching 16.0 behavior).
            return super().button_draft()
        # Process fiscal documents first to sync their state (the fiscal
        # document refuses back2draft when its cancellation is registered in SEFAZ)
        for move in self.filtered(lambda d: d.document_type_id):
            # Sync fiscal document state (this is idempotent)
            # Pass in_button_draft context to prevent document.py from
            # calling button_draft again (which would cause double super call)
            move.fiscal_document_ids.filtered(
                lambda d: d.state_edoc != DOCUMENT_STATE_DRAFT
            ).with_context(in_button_draft=True).action_document_back2draft()
        return super().button_draft()

    def action_document_send(self):
        for invoice in self.filtered(lambda d: d.document_type_id):
            if hasattr(invoice.fiscal_document_ids, "action_document_send"):
                invoice.fiscal_document_ids.action_document_send()
            # FIXME: na migração para a v14 foi permitido o post antes do envio
            #  para destravar a migração, mas poderia ser cogitado de obrigar a
            #  transmissão antes do post novamente como na v12.
            # for invoice in invoices:
            #     invoice.move_id.post(invoice=invoice)

    def action_document_cancel(self):
        for move in self.filtered(lambda d: d.document_type_id):
            move.ensure_one_doc()
            return move.fiscal_document_id.action_document_cancel()

    def action_document_correction(self):
        for move in self.filtered(lambda d: d.document_type_id):
            move.ensure_one_doc()
            return move.fiscal_document_id.action_document_correction()

    def action_document_invalidate(self):
        for move in self.filtered(lambda d: d.document_type_id):
            move.ensure_one_doc()
            return move.fiscal_document_id.action_document_invalidate()

    def action_document_back2draft(self):
        """Sets fiscal document to draft state and cancel and set to draft
        the related invoice for both documents remain equivalent state."""
        for move in self.filtered(lambda d: d.document_type_id):
            # Avoid recursive calls - skip button_cancel if we're already in
            # button_cancel flow (in_button_cancel context is set)
            if not self.env.context.get("in_button_cancel"):
                move.with_context(in_button_cancel=True).button_cancel()
            move.button_draft()

    def action_view_invoice(self):
        for move in self.filtered(lambda d: d.document_type_id):
            move.ensure_one_doc()
            return move.fiscal_document_id.action_view_invoice()

    def _post(self, soft=True):
        self._update_rtc_taxes()
        for move in self.with_context(skip_post=True):
            move.fiscal_document_ids.filtered(
                lambda d: d.document_type_id
            ).action_document_confirm()

        if "l10n_latam.document.type" in self.env:
            for move in self.filtered(
                lambda m: (
                    m.l10n_latam_use_documents
                    and not m.l10n_latam_document_type_id
                    and m.state == "draft"
                )
            ):
                # Try to find a matching document type by fiscal document type code
                if move.document_type_id:
                    latam_doc_type = self.env["l10n_latam.document.type"].search(
                        [
                            ("code", "=", move.document_type_id.code),
                            (
                                "country_id",
                                "=",
                                move.company_id.account_fiscal_country_id.id,
                            ),
                        ],
                        limit=1,
                    )
                    if latam_doc_type:
                        move.l10n_latam_document_type_id = latam_doc_type
                        continue
                # Fallback: search for available document types directly
                # (l10n_latam_available_document_type_ids may not be computed yet)
                internal_types = []
                if move.move_type in ["out_refund", "in_refund"]:
                    internal_types = ["credit_note"]
                elif move.move_type in ["out_invoice", "in_invoice"]:
                    internal_types = ["invoice", "debit_note"]
                if move.debit_origin_id:
                    internal_types = ["debit_note"]
                internal_types += ["all"]
                latam_doc_type = self.env["l10n_latam.document.type"].search(
                    [
                        ("internal_type", "in", internal_types),
                        (
                            "country_id",
                            "=",
                            move.company_id.account_fiscal_country_id.id,
                        ),
                    ],
                    limit=1,
                )
                if latam_doc_type:
                    move.l10n_latam_document_type_id = latam_doc_type
                else:
                    # Last resort: find ANY document type for the country
                    # If company country is BR but fiscal country is different,
                    # use BR document types
                    country = move.company_id.account_fiscal_country_id
                    if (
                        move.company_id.country_id
                        and move.company_id.country_id.code == "BR"
                    ):
                        country = move.company_id.country_id
                    latam_doc_type = self.env["l10n_latam.document.type"].search(
                        [
                            (
                                "country_id",
                                "=",
                                country.id,
                            ),
                        ],
                        limit=1,
                    )
                    if latam_doc_type:
                        move.l10n_latam_document_type_id = latam_doc_type
        return super()._post(soft=soft)

    def view_xml(self):
        self.ensure_one_doc()
        return self.fiscal_document_id.view_xml()

    def view_pdf(self):
        self.ensure_one_doc()
        return self.fiscal_document_id.view_pdf()

    def action_send_email(self):
        self.ensure_one_doc()
        return self.fiscal_document_id.action_send_email()

    def action_check_status(self):
        """Ask the SEFAZ about the fiscal documents of the selected invoices.

        Soft dependency: the consult lives in l10n_br_fiscal_edi, which this
        module does not depend on.
        """
        without_document = self.filtered(
            lambda move: not move.fiscal_document_ids
        ).mapped("display_name")
        documents = self.mapped("fiscal_document_ids")
        if not hasattr(documents, "action_check_status"):
            raise UserError(
                _(
                    "Asking the SEFAZ about a document needs the electronic "
                    "fiscal document module installed."
                )
            )
        result = documents.action_check_status()
        notes = []
        if without_document:
            notes.append(
                _("Without a fiscal document: %s") % "; ".join(without_document)
            )
        settled_by_hand = self._settled_moves_no_longer_valid()
        if settled_by_hand:
            notes.append(
                _("Paid and no longer valid at the SEFAZ, settle by hand: %s")
                % "; ".join(settled_by_hand.mapped("display_name"))
            )
            result["params"]["type"] = "warning"
            result["params"]["sticky"] = True
        if notes:
            result["params"]["message"] = "\n".join(
                filter(None, [result["params"]["message"], *notes])
            )
        return result

    def _settled_moves_no_longer_valid(self):
        void_states = (DOCUMENT_STATE_CANCEL, SITUACAO_EDOC_DENEGADA)
        settled_payment_states = ("in_payment", "paid", "partial")
        return self.filtered(
            lambda move: (
                move.payment_state in settled_payment_states
                and any(
                    document.state_edoc in void_states
                    for document in move.fiscal_document_ids
                )
            )
        )

    @api.constrains("state")
    def _check_l10n_latam_documents(self):
        """Auto-assign l10n_latam document type for Brazilian companies, then
        let upstream validation run.

        When l10n_latam_invoice_document is installed, posting invoices requires
        l10n_latam_document_type_id on journals that use documents. Instead of
        raising an error, this override auto-assigns a document type for Brazilian
        companies (where fiscal documents are electronic and numbering is automatic).

        For non-Brazilian companies, the auto-assign is skipped and the upstream
        constraint runs unchanged, preserving full validation (including document
        number checks) for other Latin American localizations in multi-localization
        databases.
        """
        if "l10n_latam.document.type" not in self.env:
            return
        for move in self.filtered(
            lambda x: (
                x.l10n_latam_use_documents
                and x.state == "posted"
                and not x.l10n_latam_document_type_id
                and x.company_id.country_id.code == "BR"
            )
        ):
            # Try to find a matching document type
            latam_doc_type = False
            if move.document_type_id:
                latam_doc_type = self.env["l10n_latam.document.type"].search(
                    [
                        ("code", "=", move.document_type_id.code),
                        (
                            "country_id",
                            "=",
                            move.company_id.account_fiscal_country_id.id,
                        ),
                    ],
                    limit=1,
                )
            if not latam_doc_type:
                internal_types = []
                if move.move_type in ["out_refund", "in_refund"]:
                    internal_types = ["credit_note"]
                elif move.move_type in ["out_invoice", "in_invoice"]:
                    internal_types = ["invoice", "debit_note"]
                if move.debit_origin_id:
                    internal_types = ["debit_note"]
                internal_types += ["all"]
                latam_doc_type = self.env["l10n_latam.document.type"].search(
                    [
                        ("internal_type", "in", internal_types),
                        (
                            "country_id",
                            "=",
                            move.company_id.account_fiscal_country_id.id,
                        ),
                    ],
                    limit=1,
                )
            if not latam_doc_type:
                # Last resort: find ANY document type for Brazil
                latam_doc_type = self.env["l10n_latam.document.type"].search(
                    [("country_id", "=", move.company_id.country_id.id)],
                    limit=1,
                )
            if latam_doc_type:
                move.l10n_latam_document_type_id = latam_doc_type

        # Let upstream validation run only for non-Brazilian companies.
        # Brazilian companies use electronic document numbering managed by
        # l10n_br_fiscal, so the upstream manual document number check would
        # raise false positives on demo data and is irrelevant for Brazil.
        # For other Latin American localizations in multi-localization databases,
        # the original validation (document type + document number) runs unchanged.
        non_br_moves = self.filtered(lambda m: m.company_id.country_id.code != "BR")
        if non_br_moves:
            super(AccountMove, non_br_moves)._check_l10n_latam_documents()

    def copy_data(self, default=None):
        res = super().copy_data(default=default)
        for move, values in zip(self, res, strict=False):
            if not values.get("fiscal_operation_id"):
                values["fiscal_operation_id"] = move.fiscal_operation_id.id
            if not values.get("document_type_id"):
                values["document_type_id"] = move.document_type_id.id
        return res

    def _reverse_moves(self, default_values_list=None, cancel=False):
        new_moves = super()._reverse_moves(
            default_values_list=default_values_list, cancel=cancel
        )
        force_fiscal_operation_id = False
        if self.env.context.get("force_fiscal_operation_id"):
            force_fiscal_operation_id = self.env["l10n_br_fiscal.operation"].browse(
                self.env.context.get("force_fiscal_operation_id")
            )
        for record in new_moves:
            if not record.document_type_id:
                continue

            source_move = record.reversed_entry_id
            if not source_move:
                continue

            # Fallback to source move's operation if not copied
            source_op = source_move.fiscal_operation_id
            if not source_op:
                raise UserError(
                    self.env._("""Document without Fiscal Operation! \n Force one!""")
                )

            if (
                not force_fiscal_operation_id
                and not source_op.return_fiscal_operation_id
            ):
                raise UserError(
                    self.env._(
                        """Document without Return Fiscal Operation! \n Force one!"""
                    )
                )

            record.fiscal_operation_id = (
                force_fiscal_operation_id or source_op.return_fiscal_operation_id
            )

            # Match lines between reversed move and source move
            # In reversal, order is usually preserved.
            if len(record.invoice_line_ids) == len(source_move.invoice_line_ids):
                matched_lines = zip(
                    record.invoice_line_ids, source_move.invoice_line_ids, strict=False
                )
            else:
                # Fallback to empty source lines if count mismatch (unlikely)
                matched_lines = [
                    (line, self.env["account.move.line"])
                    for line in record.invoice_line_ids
                ]

            for line, _source_line in matched_lines:
                # Use the line's fiscal operation if set, otherwise fallback to
                # the source move's operation (handles cases where line fiscal
                # operation is not set, e.g., when modifying posted moves)
                line_fiscal_op = line.fiscal_operation_id or source_op

                if (
                    not force_fiscal_operation_id
                    and not line_fiscal_op.return_fiscal_operation_id
                ):
                    raise UserError(
                        self.env._(
                            """Line without Return Fiscal Operation! \n
                            Please force one! \n%(name)s""",
                            name=line.name,
                        )
                    )

                line.fiscal_operation_id = (
                    force_fiscal_operation_id
                    or line_fiscal_op.return_fiscal_operation_id
                )

            record._reference_returned_documents()

        return new_moves

    def _get_fiscal_reference_date(self):
        """Date that sets the taxes of the invoice."""
        if (
            self.issuer == DOCUMENT_ISSUER_PARTNER
            and self.invoice_date
            and not self.imported_document
        ):
            # only the day is known: noon is on the same day in Brazil, whatever
            # the timezone of the user is
            return datetime.combine(self.invoice_date, time(12))
        return self.document_date

    def _get_returned_moves(self):
        """Invoices whose goods this one returns."""
        self.ensure_one()
        return self.reversed_entry_id

    def _update_fiscal_tax_lines(self):
        """Give the tax lines the values of the fiscal lines.

        The sync of the account module only does it when the account taxes change,
        and the CBS has the same one with any rate.
        """
        self.ensure_one()
        AccountTax = self.env["account.tax"]
        base_lines, tax_lines = self._get_rounded_base_and_tax_lines(
            round_from_tax_lines=False
        )
        AccountTax._add_accounting_data_in_base_lines_tax_details(
            base_lines, self.company_id, include_caba_tags=self.always_tax_exigible
        )
        result = AccountTax._prepare_tax_lines(
            base_lines, self.company_id, tax_lines=tax_lines
        )
        for tax_line, _grouping_key, values in result["tax_lines_to_update"]:
            tax_line["record"].with_context(skip_invoice_sync=True).write(values)
        for tax_line in result["tax_lines_to_delete"]:
            tax_line["record"].with_context(
                skip_invoice_sync=True, dynamic_unlink=True
            ).unlink()
        self.env["account.move.line"].with_context(skip_invoice_sync=True).create(
            [
                {**values, "display_type": "tax", "move_id": self.id}
                for values in result["tax_lines_to_add"]
            ]
        )

    def _update_rtc_taxes(self):
        """Give a draft the IBS and the CBS of the date it is confirmed with.

        The rate of a document issued by the partner is the one of the document,
        so only the taxes in the price or on top of it follow the date.
        """
        for move in self.filtered(
            lambda move: (
                move.state == "draft"
                and move.fiscal_operation_id
                and not move.imported_document
                and move.fiscal_document_id.state_edoc == DOCUMENT_STATE_DRAFT
            )
        ):
            replace_taxes = move.issuer == DOCUMENT_ISSUER_COMPANY
            lines = move.invoice_line_ids.fiscal_document_line_id.filtered(
                lambda line, replace_taxes=replace_taxes: line._is_rtc_outdated(
                    replace_taxes=replace_taxes
                )
            )
            if not lines:
                continue
            container = {"records": move}
            with (
                move._check_balanced(container),
                move._sync_dynamic_lines(container),
            ):
                lines._update_rtc_taxes(replace_taxes=replace_taxes)
                # before the payment terms, that come from the other lines
                move._update_fiscal_tax_lines()
            move.message_post(
                body=self.env._(
                    "The IBS and the CBS were computed again, by the date of the "
                    "document."
                )
            )

    def _reference_returned_documents(self):
        """Reference in the NF-e of a return the NF-e / NFC-e it returns."""
        for move in self:
            # The system fills the reference, whoever invoices the return: only
            # the fiscal managers may create a related document by hand
            document = move.fiscal_document_id.sudo()
            if (
                document.edoc_purpose != EDOC_PURPOSE_DEVOLUCAO
                or document.document_type_id.code != MODELO_FISCAL_NFE
            ):
                continue
            returned = (
                move._get_returned_moves()
                .sudo()
                .fiscal_document_id.filtered(
                    lambda doc: (
                        doc.document_key
                        and doc.document_type_id.code
                        in (MODELO_FISCAL_NFE, MODELO_FISCAL_NFCE)
                    )
                )
            )
            document.document_related_ids = [
                Command.create(
                    {
                        "document_related_id": origin.id,
                        "document_type_id": origin.document_type_id.id,
                        "document_key": origin.document_key,
                    }
                )
                for origin in returned
                - document.document_related_ids.document_related_id
            ]

    def _get_return_credits(self):
        """Credit notes, not cancelled, that return the goods of this invoice."""
        self.ensure_one()
        credits_of_invoice = self.sudo().reversal_move_ids
        if self.fiscal_document_id:
            credits_of_invoice |= self.sudo().search(
                [
                    (
                        "fiscal_document_id.document_related_ids.document_related_id",
                        "=",
                        self.fiscal_document_id.id,
                    )
                ]
            )
        return credits_of_invoice.filtered(
            lambda move: move.move_type in ("out_refund", "in_refund")
            and move.state != "cancel"
            and move.fiscal_document_id.edoc_purpose == EDOC_PURPOSE_DEVOLUCAO
        )

    def _get_quantities_by_product(self):
        quantities = {}
        for line in self.invoice_line_ids:
            if line.display_type != "product" or not line.product_id:
                continue
            quantities[line.product_id] = (
                quantities.get(line.product_id, 0.0) + line._get_product_quantity()
            )
        return quantities

    def _check_returned_quantities(self, imported_only=False):
        """Refuse to credit the returned goods of an invoice twice.

        :param imported_only: only when one of the other credit notes comes from
            an imported document.
        """
        for move in self.filtered(
            lambda m: m.move_type in ("out_refund", "in_refund") and m.state != "cancel"
        ):
            for origin in move._get_returned_moves():
                others = origin._get_return_credits() - move
                if imported_only:
                    others = others.filtered("imported_document")
                if not others:
                    continue
                invoiced = origin._get_quantities_by_product()
                credited = (others | move)._get_quantities_by_product()
                for product in move._get_quantities_by_product():
                    # an imported item may not have matched the product sold
                    if product in invoiced and (
                        float_compare(
                            credited[product],
                            invoiced[product],
                            precision_rounding=product.uom_id.rounding,
                        )
                        > 0
                    ):
                        raise UserError(
                            self.env._(
                                "The return of %(product)s of %(invoice)s is"
                                " already credited by %(credits)s.",
                                product=product.display_name,
                                invoice=origin.name,
                                credits=", ".join(
                                    other.display_name for other in others
                                ),
                            )
                        )

    def _cancel_keeps_fiscal_document(self):
        """An imported supplier document stays as the source left it.

        Cancelling the vendor bill must not cancel a document the partner
        issued. A document this company issued is still cancelled with the
        bill.
        """
        self.ensure_one()
        return bool(self.imported_document and self.issuer == DOCUMENT_ISSUER_PARTNER)

    def button_cancel(self):
        for doc in self.filtered(lambda d: d.document_type_id):
            if doc._cancel_keeps_fiscal_document():
                continue
            if hasattr(doc.fiscal_document_id, "action_document_cancel"):
                doc.fiscal_document_id.action_document_cancel()
        return super(
            AccountMove, self.with_context(in_button_cancel=True)
        ).button_cancel()

    def button_import_fiscal_document(self):
        """
        Import move fields and invoice lines from
        the fiscal_document_id record if there is any new line
        to import.
        You can typically set fiscal_document_id to some l10n_br_fiscal.document
        record that was imported previously and import its lines into the
        current move.
        """
        for move in self:
            if move.state != "draft":
                raise UserError(self.env._("Cannot import in non draft Account Move!"))
            elif (
                move.partner_id
                and move.partner_id != move.fiscal_document_id.partner_id
            ):
                raise UserError(self.env._("Partner mismatch!"))
            elif (
                MOVE_TO_OPERATION[move.move_type]
                != move.fiscal_document_id.fiscal_operation_type
            ):
                raise UserError(self.env._("Fiscal Operation Type mismatch!"))
            elif move.company_id != move.fiscal_document_id.company_id:
                raise UserError(self.env._("Company mismatch!"))

            move_fiscal_lines = set(
                move.invoice_line_ids.mapped("fiscal_document_line_id")
            )
            fiscal_doc_lines = set(move.fiscal_document_id.fiscal_line_ids)
            if move_fiscal_lines == fiscal_doc_lines:
                raise UserError(self.env._("No new Fiscal Document Line to import!"))

            self.import_fiscal_document(move.fiscal_document_id, move_id=move.id)

    @api.model
    def import_fiscal_document(
        self,
        fiscal_document,
        move_id=None,
        move_type="in_invoice",
        reversed_entry=None,
    ):
        """
        Import the data from an existing fiscal document into a new
        invoice or into an existing invoice.
        First it transfers the "shadowed" fields and fill the other
        mandatory invoice fields.
        The account.move onchanges of these fields are properly
        triggered as if the invoice was filled manually.
        Then it creates each account.move.line and fill them using
        their fiscal_document_id onchange.
        """
        if move_id:
            move = self.env["account.move"].browse(move_id)
        else:
            move = self.env["account.move"]
        from odoo.tests import Form

        move_form = Form(
            move.with_context(
                default_move_type=move_type,
                account_predictive_bills_disable_prediction=True,
                force_fiscal_amount_recompute=True,
                check_move_validity=False,
                # Prevent early unbalance crashes during saving
            )
        )

        if not move_id or not move.fiscal_document_id:
            move_form.partner_id = fiscal_document.partner_id
            local_date = fiscal_document._get_local_date(fiscal_document.document_date)
            move_form.invoice_date = local_date
            move_form.document_type_id = fiscal_document.document_type_id
            move_form.fiscal_document_id = fiscal_document
            move_form.fiscal_operation_id = fiscal_document.fiscal_operation_id
            for field_name, value in (
                ("date", local_date),
                ("document_serie", fiscal_document.document_serie),
            ):
                # A fiscal document without date (e.g. created from a DUIMP)
                # keeps the default accounting date of the move.
                if value and not move_form._get_modifier(field_name, "invisible"):
                    setattr(move_form, field_name, value)
            if not move_form._get_modifier("document_serie_id", "invisible"):
                move_form.document_serie_id = fiscal_document._import_document_serie()
            if (
                "l10n_latam.document.type" in self.env
                and move_form.l10n_latam_use_documents
            ):
                latam_doc_type = self._find_latam_document_type(
                    fiscal_document.document_type_id, fiscal_document.company_id
                )
                if latam_doc_type:
                    move_form.l10n_latam_document_type_id = latam_doc_type
                if move_form.l10n_latam_manual_document_number:
                    move_form.l10n_latam_document_number = (
                        fiscal_document.document_number
                    )

        unit_and_prices = []
        for line in fiscal_document.fiscal_line_ids:
            with move_form.invoice_line_ids.new() as line_form:
                line_form.cfop_id = line.cfop_id
                line_form.fiscal_operation_id = (
                    line.fiscal_operation_id or fiscal_document.fiscal_operation_id
                )
                line_form.product_id = line.product_id
                line_form.quantity = line.quantity
                line_form.fiscal_document_line_id = line

                # SEFAZ Standard: What is included in vProd?
                # IBS/CBS are "por dentro" like ICMS/PIS/COFINS until the date
                # their tax group sets, and on top of the price from it on.
                rtc_amount = (line.ibs_value or 0.0) + (line.cbs_value or 0.0)
                rtc_not_inc = line._get_rtc_on_top(
                    (reversed_entry and reversed_entry.document_date)
                    or line._get_fiscal_reference_date()
                )
                amt_inc = (
                    (line.icms_value or 0.0)
                    + (line.pis_value or 0.0)
                    + (line.cofins_value or 0.0)
                    + (line.issqn_value or 0.0)
                    + (line.icmsfcp_value or 0.0)
                    + (rtc_amount - rtc_not_inc)
                )
                amt_not_inc = (
                    (line.icmsst_value or 0.0)
                    + (line.ipi_value or 0.0)
                    + (line.ii_value or 0.0)
                    + (line.icmsfcpst_value or 0.0)
                    + rtc_not_inc
                )

                unit_and_prices.append(
                    {
                        "uot_id": line.uot_id.id if line.uot_id else False,
                        "price_unit": line.price_unit,
                        "fiscal_line_id": line.id,
                        "amt_inc": amt_inc,
                        "amt_not_inc": amt_not_inc,
                        "rtc_not_inc": rtc_not_inc,
                    }
                )

        serie = fiscal_document.document_serie
        move_form.save()
        if (
            fiscal_document.imported_document
            and fiscal_document.document_serie != serie
        ):
            # the form has no series record to give back to a document of the
            # company imported from a file: its series is the text of the file
            fiscal_document.document_serie = serie
        move = self.env["account.move"].browse(move_form.id)
        if reversed_entry:
            # before the lines: their taxes follow the date of the returned invoice
            move.reversed_entry_id = reversed_entry

        invoice_line_write_vals = []
        dummy_lines_to_unlink = self.env["l10n_br_fiscal.document.line"]

        for index, item in enumerate(unit_and_prices):
            if index < len(move.invoice_line_ids):
                aml = move.invoice_line_ids[index]
                dummy_fiscal_line = aml.fiscal_document_line_id

                if dummy_fiscal_line and dummy_fiscal_line.id != item["fiscal_line_id"]:
                    dummy_lines_to_unlink |= dummy_fiscal_line

                # Pre-populate exact tax values into the fiscal line
                # directly to bypass Form stripping
                self.env["l10n_br_fiscal.document.line"].browse(
                    item["fiscal_line_id"]
                ).write(
                    {
                        "amount_tax_included": item["amt_inc"],
                        "amount_tax_not_included": item["amt_not_inc"],
                        "amount_rtc_not_included": item["rtc_not_inc"],
                    }
                )

                # amount_tax_(not_)included are NOT repeated here: they are
                # delegated to the fiscal line through _inherits and writing
                # them along with a new fiscal_document_line_id in the same
                # vals would be ambiguous (old or new parent record?).
                invoice_line_write_vals.append(
                    (
                        1,
                        aml.id,
                        {
                            "product_uom_id": item["uot_id"],
                            "price_unit": item["price_unit"],
                            "fiscal_document_line_id": item["fiscal_line_id"],
                        },
                    )
                )

        # Write safely bypassing strict validity checks mid-loop
        # the quantity and the price come from the document, not from a person
        move.with_context(
            check_move_validity=False, **{IMPORT_REVIEW_CONTEXT_KEY: True}
        ).write({"invoice_line_ids": invoice_line_write_vals})

        if dummy_lines_to_unlink:
            dummy_lines_to_unlink.unlink()

        move._post_import_move_link(fiscal_document)
        move._check_returned_quantities()
        return move_form

    def _post_import_move_link(self, fiscal_document):
        """Link the imported move to other documents after building its lines.

        This persistent extension point is shared by the interactive wizard,
        DF-e actions and batch imports. Modules that know the source documents
        can implement the link without depending on a transient wizard.
        """
