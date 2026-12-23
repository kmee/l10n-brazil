# Copyright (C) 2026 KMEE
# License AGPL-3 - See http://www.gnu.org/licenses/agpl-3.0.html

from odoo import Command
from odoo.tests import Form, tagged

from .common import AccountMoveBRCommon


@tagged("post_install", "-at_install")
class TestChooseFiscalDocument(AccountMoveBRCommon):
    """Choose, on the form of a saved credit note, the fiscal document of the
    partner and import it."""

    def test_choose_fiscal_document_on_credit_note(self):
        partner = self.env.ref("l10n_br_base.res_partner_cliente1_sp")
        product = self.env.ref("product.product_product_6")
        operation = self.env.ref("l10n_br_fiscal.fo_devolucao_venda")
        document = self.env["l10n_br_fiscal.document"].create(
            {
                "partner_id": partner.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "fiscal_operation_id": operation.id,
                "issuer": "partner",
                "document_number": "901",
                "document_serie": "1",
                "fiscal_line_ids": [
                    Command.create(
                        {
                            "name": product.name,
                            "product_id": product.id,
                            "uom_id": product.uom_id.id,
                            "quantity": 1,
                            "price_unit": 100.0,
                            "fiscal_operation_id": operation.id,
                        }
                    )
                ],
            }
        )
        # LATAM document types are not what is tested here
        journals = self.env["account.journal"].search(
            [("type", "=", "sale"), ("company_id", "=", self.env.company.id)]
        )
        if "l10n_latam_use_documents" in journals._fields:
            journals.l10n_latam_use_documents = False
        form = Form(
            self.env["account.move"].with_context(default_move_type="out_refund")
        )
        form.partner_id = partner
        form.invoice_date = "2019-01-01"
        move = form.save()

        with Form(move) as form:
            form.fiscal_document_id = document

        self.assertEqual(move.fiscal_document_id, document)
        self.assertEqual(move.document_serie, "1")
        move.button_import_fiscal_document()
        self.assertEqual(
            move.invoice_line_ids.fiscal_document_line_id, document.fiscal_line_ids
        )
