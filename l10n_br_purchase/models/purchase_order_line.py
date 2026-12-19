# Copyright (C) 2009  Renato Lima - Akretion, Gabriel C. Stabel
# Copyright (C) 2012  Raphaël Valyi - Akretion
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import api, fields, models

from odoo.addons.l10n_br_fiscal.constants.fiscal import (
    CFOP_DESTINATION_EXPORT,
    FISCAL_IN,
)


class PurchaseOrderLine(models.Model):
    _name = "purchase.order.line"
    _inherit = [_name, "l10n_br_fiscal.document.line.mixin"]
    _fiscal_operation_parent_field = "order_id"

    @api.model
    def _fiscal_operation_domain(self):
        domain = [
            ("state", "=", "approved"),
            ("fiscal_type", "in", ("purchase", "other", "purchase_refund")),
        ]
        return domain

    # Adapt Mixin's fields
    fiscal_operation_id = fields.Many2one(
        comodel_name="l10n_br_fiscal.operation",
        domain=lambda self: self._fiscal_operation_domain(),
    )

    # This redundancy is necessary for the system to be able to load the report
    fiscal_operation_line_id = fields.Many2one(
        comodel_name="l10n_br_fiscal.operation.line",
        string="Operation Line",
        domain="[('fiscal_operation_id', '=', fiscal_operation_id), "
        "('state', '=', 'approved')]",
    )

    quantity = fields.Float(
        string="Mixin Quantity",
        related="product_qty",
    )

    uom_id = fields.Many2one(
        string="Mixin UOM",
        related="product_uom",
    )

    tax_framework = fields.Selection(
        related="order_id.company_id.tax_framework",
        string="Tax Framework",
    )

    comment_ids = fields.Many2many(
        comodel_name="l10n_br_fiscal.comment",
        relation="purchase_order_line_comment_rel",
        column1="purchase_line_id",
        column2="comment_id",
        string="Comments",
    )

    # Usado para tornar Somente Leitura os campos totais dos custos
    # de entrega quando a definição for por Linha
    delivery_costs = fields.Selection(
        related="company_id.delivery_costs",
    )

    # adapted for _compute_find_final:
    def _get_document(self):
        self.ensure_one()
        return self.order_id

    def _get_lines_with_parent_fiscal_operation(self):
        # Sections and notes are not fiscal items.
        return (
            super()
            ._get_lines_with_parent_fiscal_operation()
            .filtered(lambda line: not line.display_type)
        )

    @api.depends("product_id", "fiscal_operation_id")
    def _compute_price_unit_fiscal(self):
        # The core purchase module already computes price_unit from seller
        # info (or standard_price fallback) in
        # _compute_price_unit_and_date_planned_and_name. The fiscal mixin's
        # default implementation would blindly overwrite price_unit with
        # standard_price, discarding any value set by the seller pricelist
        # or manually by the user. In purchase, price_unit is entered by the
        # buyer and the fiscal mixin must NOT override it.
        pass

    @api.depends(
        "product_uom_qty",
        "price_unit",
        "fiscal_price",
        "fiscal_quantity",
        "discount_value",
        "freight_value",
        "insurance_value",
        "other_value",
        "taxes_id",
        "order_id.currency_id",
        "cfop_id",
        "fiscal_operation_id",
    )
    def _compute_amount(self):
        """Compute the amounts of the PO line."""
        result = super()._compute_amount()
        for line in self:
            if line.fiscal_operation_id:
                subtotal, tax, total = line._get_po_amounts()
                line.update(
                    {
                        "price_subtotal": subtotal,
                        "price_tax": tax,
                        "price_total": total,
                    }
                )
        return result

    def _is_foreign_import(self):
        """Import operation on a PO in a currency other than the company's.

        The PO total is what is owed to the foreign supplier. ICMS, II, PIS,
        COFINS and IPI of the import are paid to the government (DI, in BRL)
        and must not be added to the PO amounts.
        """
        self.ensure_one()
        return bool(
            self.fiscal_operation_id
            and self.order_id.currency_id != self.company_id.currency_id
            and self.cfop_id.destination == CFOP_DESTINATION_EXPORT
            and self.fiscal_operation_id.fiscal_operation_type == FISCAL_IN
        )

    @api.depends(
        "discount_value",
        "amount_tax_not_included",
        "amount_tax_withholding",
        "price_unit",
        "quantity",
        "fiscal_operation_line_id",
        "cfop_id",
        "icms_relief_value",
        "insurance_value",
        "other_value",
        "freight_value",
        "pis_value",
        "cofins_value",
        "icms_value",
        "ii_value",
        "ii_customhouse_charges",
        "ii_declared_value",
        "order_id.currency_id",
    )
    def _compute_fiscal_amounts(self):
        # The predicate of _is_foreign_import depends on the PO currency,
        # which the mixin does not know about: redeclare the dependencies.
        return super()._compute_fiscal_amounts()

    def _add_fields_to_amount(self):
        fields_to_amount = super()._add_fields_to_amount()
        # Called as @api.model by the mixin: tolerate empty/multi recordsets.
        if (
            len(self) == 1
            and self._is_foreign_import()
            and "icms_value" in fields_to_amount
        ):
            fields_to_amount.remove("icms_value")
        return fields_to_amount

    def _rm_fields_to_amount(self):
        fields_to_rm = super()._rm_fields_to_amount()
        if len(self) == 1 and self._is_foreign_import():
            # ICMS relief does not change what is owed to the supplier.
            return [f for f in fields_to_rm if f != "icms_relief_value"]
        return fields_to_rm

    def _get_po_amounts(self):
        """Return (untaxed, tax, total) of the line for the PO totals.

        Withholdings (amount_tax_withholding) are not considered in the
        foreign import case: there are none on the import of goods.
        """
        self.ensure_one()
        if self._is_foreign_import():
            return (
                self.fiscal_amount_untaxed,
                0.0,
                self.fiscal_amount_untaxed,
            )
        return (
            self.fiscal_amount_untaxed,
            self.fiscal_amount_tax,
            self.fiscal_amount_total,
        )

    def _compute_tax_id(self):
        res = super()._compute_tax_id()
        for line in self.filtered("fiscal_operation_line_id"):
            line.taxes_id = line.fiscal_tax_ids.account_taxes(
                user_type="purchase",
                fiscal_operation=line.fiscal_operation_id,
                company=line.company_id,
                fiscal_operation_line=line.fiscal_operation_line_id,
            )
        return res

    @api.onchange("fiscal_tax_ids", "fiscal_operation_line_id")
    def _onchange_fiscal_tax_ids(self):
        if self.fiscal_operation_line_id:
            self.taxes_id = self.fiscal_tax_ids.account_taxes(
                user_type="purchase",
                fiscal_operation=self.fiscal_operation_id,
                company=self.company_id,
                fiscal_operation_line=self.fiscal_operation_line_id,
            )

    def _prepare_account_move_line(self, move=False):
        values = super()._prepare_account_move_line(move)
        if values.get("purchase_line_id"):
            line = self.env["purchase.order.line"].browse(
                values.get("purchase_line_id")
            )
            if (
                line.fiscal_operation_id
                and not line.order_id._is_foreign_import_order()
            ):
                # O caso Brasil se caracteriza por ter a Operação Fiscal
                fiscal_values = line._prepare_br_fiscal_dict()
                # fiscal_quantity must not be copied from PO line because
                # the invoice quantity may differ (e.g. partial receipt).
                # Let _compute_fiscal_quantity recompute it from the
                # invoice line quantity, same approach as l10n_br_sale.
                fiscal_values.pop("fiscal_quantity", None)
                invoice_qty = values.get("quantity")
                if invoice_qty is not None and invoice_qty != fiscal_values.get(
                    "quantity"
                ):
                    # The tax values of the order line are the ones of the
                    # ordered quantity: recompute them for the billed one, as
                    # l10n_br_sale does for the invoiced quantity.
                    virtual = self.env["l10n_br_fiscal.document.line"].new(
                        fiscal_values
                    )
                    virtual.quantity = invoice_qty
                    fiscal_values = {
                        fname: virtual._fields[fname].convert_to_write(
                            virtual[fname], virtual
                        )
                        for fname in fiscal_values
                    }
                fiscal_values.update(values)
                values.update(fiscal_values)
            elif line.fiscal_operation_id and line._is_foreign_import():
                values.update(line._get_foreign_import_bill_price())

        return values

    def _get_foreign_import_bill_price(self):
        """Fold freight, insurance and other expenses of the PO line into the
        unit price of the financial vendor bill, so the bill owes the PO total.

        Without it these amounts, which the PO total owes to the supplier,
        would be lost: the bill has no fiscal data. The discount is folded in
        too, as the extra amounts must not be discounted again.
        """
        self.ensure_one()
        extras = self.freight_value + self.insurance_value + self.other_value
        if not extras or not self.product_qty:
            return {}
        amount = self.price_gross - self.discount_value + extras
        return {
            "price_unit": amount / self.product_qty,
            "discount": 0.0,
        }

    def _get_fiscal_partner(self):
        self.ensure_one()
        partner = super()._get_fiscal_partner()
        if partner.id != partner.address_get(["invoice"]).get("invoice"):
            partner = self.env["res.partner"].browse(
                partner.address_get(["invoice"]).get("invoice")
            )
        return partner

    def _setup_complete(self):
        # /!\ LOW-LEVEL OVERRIDE (registry setup) /!\
        # The BR fiscal mixin uses many fields with precompute=True,
        # but purchase does not have all dependencies ready at create time.
        # Since we have hundreds of fields, instead of overriding each one,
        # we set precompute=False dynamically here.
        res = super()._setup_complete()
        mixin = self.env["l10n_br_fiscal.document.line.mixin"]
        mixin_fields = mixin._fields
        for name, field in self._fields.items():
            mixin_field = mixin_fields.get(name)
            if not mixin_field:
                continue
            if mixin_field.compute in (
                "_compute_price_unit_fiscal",
                "_compute_product_fiscal_fields",
                "_compute_service_type_id",
                "_compute_city_taxation_code_id",
                "_compute_fiscal_quantity",
                "_compute_fiscal_price",
                "_compute_fiscal_tax_ids",
                "_compute_tax_fields",
                "_compute_fiscal_operation_line_id",
                "_compute_comment_ids",
                "_compute_issqn_fg_city_id",
                "_compute_uot_id",
            ) and getattr(mixin_field, "precompute", False):
                field.precompute = False
        # related to the city taxation code, which is not precomputed here
        self._fields["cnae_id"].precompute = False
        return res

    @api.model
    def _get_total_for_tax_totals(self):
        # Not order_id.amount_total: the tax totals are also computed inside
        # the computation of the order amounts, where reading that field gives
        # back its old value (0 on a new order) and it ends up as the amount
        # of the order, for ever. Orders without fiscal operation have nothing
        # to adjust: their total is the standard one.
        order = self.order_id
        if not order.fiscal_operation_id:
            return None
        # The lines of a foreign currency import owe the supplier without the
        # import taxes (_get_po_amounts), as the order total does.
        return sum(line._get_po_amounts()[2] for line in order.order_line)
