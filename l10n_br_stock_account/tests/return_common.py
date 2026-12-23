# Copyright (C) 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.tests import Form, TransactionCase


class ReturnInvoiceCommon(TransactionCase):
    """A Lucro Presumido company with ICMS on a reduced base (CST 20), IBS and
    CBS, and the helpers to return an invoiced picking."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        ref = cls.env.ref
        cls.company = cls.env["res.company"].create(
            {
                "name": "Devolução LP",
                "legal_name": "Devolução LP",
                "country_id": ref("base.br").id,
                "currency_id": ref("base.BRL").id,
                "state_id": ref("base.state_br_sp").id,
                "city_id": ref("l10n_br_base.city_3550308").id,
                "zip": "01311-000",
                "vat": "37.402.925/0001-79",
                "l10n_br_ie_code": "078.016.350.838",
                "tax_framework": "3",
                "profit_calculation": "presumed",
                "document_type_id": ref("l10n_br_fiscal.document_55").id,
                "tax_classification_id": ref(
                    "l10n_br_fiscal.tax_classification_000001"
                ).id,
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=cls.company.ids)
        )
        cls.env["account.chart.template"].try_loading(
            "generic_coa", company=cls.company, install_demo=False
        )
        cls.env["account.chart.template"].load_fiscal_taxes(companies=[cls.company])
        cls.company.icms_regulation_id = False

        # 2 x R$ 100,00: ICMS base of R$ 42,11 and R$ 8,00 of ICMS
        icms = cls.env.ref("l10n_br_fiscal.tax_icms_12_red_26_57").copy(
            {
                "name": "ICMS 19% com base reduzida (teste)",
                "percent_amount": 19.0,
                "percent_reduction": 78.945,
            }
        )
        cls.env["l10n_br_fiscal.tax.definition"].search(
            [("company_id", "=", cls.company.id)]
        ).unlink()
        cls.env["l10n_br_fiscal.tax.definition"].create(
            {
                "company_id": cls.company.id,
                "tax_group_id": cls.env.ref("l10n_br_fiscal.tax_group_icms").id,
                "is_taxed": True,
                "is_debit_credit": True,
                "custom_tax": True,
                "tax_id": icms.id,
                "cst_id": cls.env.ref("l10n_br_fiscal.cst_icms_20").id,
                "state": "approved",
            }
        )
        cls.env["l10n_br_fiscal.document.serie"].create(
            {
                "code": "1",
                "name": "Série 1",
                "document_type_id": cls.env.ref("l10n_br_fiscal.document_55").id,
                "company_id": cls.company.id,
            }
        )
        cls.partner = cls.env["res.partner"].create(
            {
                "name": "Parceiro Devolução",
                "legal_name": "Parceiro Devolução",
                "is_company": True,
                "country_id": cls.env.ref("base.br").id,
                "state_id": cls.env.ref("base.state_br_sp").id,
                "city_id": cls.env.ref("l10n_br_base.city_3550308").id,
                "zip": "01311-000",
                "vat": "49.190.159/0001-05",
                "ind_ie_dest": "1",
                "tax_framework": "3",
                "fiscal_profile_id": cls.env.ref(
                    "l10n_br_fiscal.partner_fiscal_profile_snc"
                ).id,
            }
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Produto Devolução",
                "type": "consu",
                "is_storable": True,
                "invoice_policy": "order",
                "purchase_method": "receive",
                "list_price": 100.0,
                "standard_price": 50.0,
                "fiscal_type": "04",
                "ncm_id": cls.env.ref("l10n_br_fiscal.ncm_00000000").id,
                "taxes_id": False,
                "supplier_taxes_id": False,
            }
        )
        cls.warehouse = cls.env["stock.warehouse"].search(
            [("company_id", "=", cls.company.id)], limit=1
        )

    @classmethod
    def _set_journal(cls, operation_xmlid, journal_type="sale"):
        operation = cls.env.ref(f"l10n_br_fiscal.{operation_xmlid}")
        journal = cls.env["account.journal"].search(
            [("type", "=", journal_type), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        if journal_type == "purchase" and "l10n_latam_use_documents" in journal._fields:
            journal.l10n_latam_use_documents = False
        operation.with_company(cls.company).journal_id = journal
        operation.deductible_taxes = False
        return operation

    def _validate(self, picking):
        picking.action_confirm()
        picking.action_assign()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, "done")

    def _invoice_picking(self, picking):
        wizard = (
            self.env["stock.invoice.onshipping"]
            .with_context(active_ids=picking.ids, active_model=picking._name)
            .create({})
        )
        wizard.action_generate()
        invoice = picking.invoice_ids
        invoice.action_post()
        return invoice

    def _return_picking(self, picking, quantity):
        wizard_form = Form(
            self.env["stock.return.picking"].with_context(
                active_id=picking.id, active_model="stock.picking"
            )
        )
        wizard_form.invoice_state = "2binvoiced"
        wizard = wizard_form.save()
        wizard.product_return_moves.quantity = quantity
        action = wizard.action_create_returns()
        picking_return = self.env["stock.picking"].browse(action["res_id"])
        self._validate(picking_return)
        return picking_return

    def _reverse(self, invoice):
        action = (
            self.env["account.move.reversal"]
            .with_context(active_model="account.move", active_ids=invoice.ids)
            .create({"journal_id": invoice.journal_id.id})
            .reverse_moves()
        )
        refund = self.env["account.move"].browse(action["res_id"])
        refund.action_post()
        return refund

    def _set_access_key(self, invoice):
        """Access key of the NF-e of an invoice, as the transmission gives it."""
        document = invoice.fiscal_document_id
        if not document.document_key:
            document.document_key = "35261237402925000179550010000000011000000017"

    def _check_reference(self, refund, invoice):
        related = refund.fiscal_document_id.document_related_ids
        self.assertEqual(related.document_related_id, invoice.fiscal_document_id)
        self.assertEqual(related.document_key, invoice.fiscal_document_id.document_key)
        self.assertEqual(related.document_type_id.code, "55")

    def _summary(self, move):
        """What the NF-e and the journal entry of an invoice say."""
        line = move.invoice_line_ids
        entry = {}
        for aml in move.line_ids:
            entry[aml.account_id.code] = round(
                entry.get(aml.account_id.code, 0.0) + aml.balance, 2
            )
        return {
            "total": move.amount_total,
            "document_total": move.fiscal_document_id.fiscal_amount_total,
            "icms_base": round(line.icms_base, 2),
            "icms_value": round(line.icms_value, 2),
            "ibs_base": round(line.ibs_base, 2),
            "ibs_value": round(line.ibs_value, 2),
            "cbs_value": round(line.cbs_value, 2),
            "amount_tax_included": round(line.amount_tax_included, 2),
            "product_line": round(abs(line.balance), 2),
            "receivable_payable": round(
                abs(
                    sum(
                        move.line_ids.filtered(
                            lambda ln: ln.display_type == "payment_term"
                        ).mapped("balance")
                    )
                ),
                2,
            ),
            "entry": {code: abs(value) for code, value in entry.items()},
        }
