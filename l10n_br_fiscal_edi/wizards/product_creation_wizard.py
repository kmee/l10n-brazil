# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import _, api, fields, models

from odoo.addons.l10n_br_fiscal.constants.fiscal import (
    PRODUCT_FISCAL_TYPE,
    PRODUCT_FISCAL_TYPE_SERVICE,
)
from odoo.addons.l10n_br_fiscal.constants.icms import ICMS_ORIGIN

PRODUCT_KIND = [
    ("storable", "Goods with inventory control"),
    ("consumable", "Goods without inventory control"),
    ("service", "Service"),
]

# What the CFOP of the line says about the product bought: its kind and its
# fiscal type. They are only suggestions, which the person reviews in the list.
KIND_BY_CFOP_MOVE = {
    "purchase_commerce": ("storable", "00"),
    "purchase_industry": ("storable", "01"),
    "purchase_asset": ("consumable", "08"),
    "purchase_ownuse": ("consumable", "07"),
    "purchase_service": ("service", PRODUCT_FISCAL_TYPE_SERVICE),
    "sale_commerce": ("storable", "00"),
    "sale_industry": ("storable", "04"),
    "sale_asset": ("consumable", "08"),
    "sale_ownuse": ("consumable", "07"),
    "sale_service": ("service", PRODUCT_FISCAL_TYPE_SERVICE),
}
KIND_DEFAULT = ("consumable", "99")


class ProductCreationWizard(models.TransientModel):
    """List of the products that an imported document lacks, for a person to
    check before they are created: nothing is created without this review."""

    _name = "l10n_br_fiscal_edi.product.creation.wizard"
    _description = "Review of the Products to Create from an Imported Document"

    document_ids = fields.Many2many(
        comodel_name="l10n_br_fiscal.document",
        relation="edi_product_creation_wizard_document_rel",
        column1="wizard_id",
        column2="document_id",
        string="Documents",
        readonly=True,
    )
    line_ids = fields.One2many(
        comodel_name="l10n_br_fiscal_edi.product.creation.wizard.line",
        inverse_name="wizard_id",
        string="Products",
    )
    state = fields.Selection(
        selection=[("review", "Review"), ("done", "Done")],
        default="review",
        readonly=True,
    )
    reused_count = fields.Integer(readonly=True)
    summary = fields.Text(readonly=True)

    @api.model
    def _suggest_kind(self, line):
        """Kind and fiscal type suggested by the CFOP of the line."""
        kind, fiscal_type = KIND_BY_CFOP_MOVE.get(line.cfop_id.type_move, KIND_DEFAULT)
        if (
            kind == "storable"
            and "is_storable" not in self.env["product.template"]._fields
        ):
            # with no inventory installed there is nothing to control
            kind = "consumable"
        return kind, fiscal_type

    @api.model
    def _prepare_line_vals(self, document, code, lines):
        """Values of the row of the list for one code of a document."""
        first = lines[0]
        vals = first._edi_import_product_vals()
        kind, fiscal_type = self._suggest_kind(first)
        return {
            "document_id": document.id,
            "document_line_ids": [fields.Command.set(lines.ids)],
            "partner_code": code,
            "name": vals.get("name"),
            "uom_id": vals.get("uom_id"),
            "ncm_id": vals.get("ncm_id"),
            "cest_id": vals.get("cest_id"),
            "icms_origin": vals.get("icms_origin"),
            "barcode": vals.get("barcode"),
            "categ_id": vals.get("categ_id")
            or self.env["product.template"].default_get(["categ_id"]).get("categ_id"),
            "product_kind": kind,
            "fiscal_type": fiscal_type,
            "quantity": sum(lines.mapped("quantity")),
            "price_unit": first.price_unit,
        }

    def _reopen(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Products to Create"),
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_confirm(self):
        """Create the products of the rows kept in the list, with what the person
        reviewed, record the supplier info with the price of the note and resolve
        the lines of the documents."""
        self.ensure_one()
        overrides = {
            (row.document_id.id, row.partner_code): (
                row._product_vals() if row.create_product else False
            )
            for row in self.line_ids
        }
        created, reused, blocked, suggested = (
            self.document_ids._edi_import_create_products(
                overrides=overrides, record_price=True
            )
        )
        for row in self.line_ids:
            row.product_id = row.document_line_ids[:1].product_id
        summary = self.document_ids._edi_import_products_summary(
            created, reused, blocked, suggested
        )
        skipped = self.line_ids.filtered(lambda row: not row.create_product)
        if skipped:
            summary += " " + _(
                "%(count)s product(s) of the list were left out and their lines "
                "stay for the review."
            ) % {"count": len(skipped)}
        self.write({"summary": summary, "state": "done"})
        return self._reopen()

    def action_close(self):
        return {"type": "ir.actions.client", "tag": "soft_reload"}


class ProductCreationWizardLine(models.TransientModel):
    _name = "l10n_br_fiscal_edi.product.creation.wizard.line"
    _description = "Product to Create from an Imported Document"

    wizard_id = fields.Many2one(
        comodel_name="l10n_br_fiscal_edi.product.creation.wizard",
        required=True,
        ondelete="cascade",
    )
    document_id = fields.Many2one(
        comodel_name="l10n_br_fiscal.document", required=True, readonly=True
    )
    document_line_ids = fields.Many2many(
        comodel_name="l10n_br_fiscal.document.line",
        relation="edi_product_creation_wizard_line_rel",
        column1="wizard_line_id",
        column2="document_line_id",
        readonly=True,
    )
    create_product = fields.Boolean(string="Create", default=True)
    partner_code = fields.Char(string="Code in the File", readonly=True)
    name = fields.Char(string="Description", required=True)
    uom_id = fields.Many2one(comodel_name="uom.uom", string="Unit")
    ncm_id = fields.Many2one(comodel_name="l10n_br_fiscal.ncm", string="NCM")
    cest_id = fields.Many2one(comodel_name="l10n_br_fiscal.cest", string="CEST")
    icms_origin = fields.Selection(selection=ICMS_ORIGIN, string="Origin")
    barcode = fields.Char(string="Barcode (GTIN)")
    quantity = fields.Float(readonly=True, digits="Product Unit of Measure")
    price_unit = fields.Float(
        string="Price in the Note", readonly=True, digits="Product Price"
    )
    product_kind = fields.Selection(
        selection=PRODUCT_KIND, string="Product Type", required=True
    )
    fiscal_type = fields.Selection(selection=PRODUCT_FISCAL_TYPE, required=True)
    categ_id = fields.Many2one(
        comodel_name="product.category", string="Category", required=True
    )
    product_id = fields.Many2one(
        comodel_name="product.product", string="Product", readonly=True
    )

    @api.onchange("product_kind")
    def _onchange_product_kind(self):
        """A service has the fiscal type of the services, and nothing else has it."""
        for row in self:
            if row.product_kind == "service":
                row.fiscal_type = PRODUCT_FISCAL_TYPE_SERVICE
            elif row.fiscal_type == PRODUCT_FISCAL_TYPE_SERVICE:
                row.fiscal_type = KIND_DEFAULT[1]

    def _product_vals(self):
        """What the person reviewed, over the values the file declares."""
        self.ensure_one()
        vals = {
            "name": self.name,
            "type": "service" if self.product_kind == "service" else "consu",
            "fiscal_type": self.fiscal_type,
            "categ_id": self.categ_id.id,
            "ncm_id": self.ncm_id.id,
            "cest_id": self.cest_id.id,
            "icms_origin": self.icms_origin,
            "barcode": self.barcode or False,
        }
        if self.uom_id:
            vals.update(uom_id=self.uom_id.id, uom_po_id=self.uom_id.id)
        if "is_storable" in self.env["product.template"]._fields:
            vals["is_storable"] = self.product_kind == "storable"
        return vals

    def action_open_product(self):
        """Open the product just created, to finish what the list does not cover."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "product.product",
            "res_id": self.product_id.id,
            "view_mode": "form",
            "target": "current",
        }
