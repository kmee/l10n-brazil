# Copyright (C) 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import base64
import os
import re

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, tagged

from odoo.addons import l10n_br_account_nfe

COMPANY_CNPJ = "81583054000129"
PARTNER_CNPJ = "04712500000107"
SAMPLE_KEY = "35231149647316000169550010000661061151600085"


def access_key(cnpj, number):
    """A NF-e access key with its check digit."""
    key = f"352311{cnpj}55001{number:09d}1{number:08d}"
    weights = [2, 3, 4, 5, 6, 7, 8, 9]
    total = sum(int(d) * weights[i % 8] for i, d in enumerate(reversed(key)))
    rest = total % 11
    return key + str(0 if rest < 2 else 11 - rest)


@tagged("post_install", "-at_install")
class NFeImportReturnTest(TransactionCase):
    """Import of the NF-e of a return, issued by the customer or by the
    company."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.env.user.groups_id |= cls.env.ref(
            "l10n_br_fiscal.group_manager"
        ) | cls.env.ref("l10n_br_nfe.group_manager")
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=[cls.company.id])
        )
        # the documents are not transmitted
        cls.company.processador_edoc = "nenhum"
        cls.partner = cls.env["res.partner"].create(
            {
                "name": "Parceiro da devolução",
                "legal_name": "Parceiro da devolução",
                "is_company": True,
                "vat": PARTNER_CNPJ,
                "country_id": cls.env.ref("base.br").id,
                "state_id": cls.env.ref("base.state_br_sp").id,
                "city_id": cls.env.ref("l10n_br_base.city_3550308").id,
                "zip": "01136-000",
                "ind_ie_dest": "9",
            }
        )
        path = os.path.join(
            l10n_br_account_nfe.__path__[0], "tests", "nfe", f"{SAMPLE_KEY}-nfe.xml"
        )
        with open(path, encoding="utf-8") as file:
            # a return has no installments to pay
            cls.xml = re.sub(r"<cobr>.*</cobr>", "", file.read(), flags=re.DOTALL)

    def _return_xml(self, issuer_cnpj, number, referenced_key, cfop, tp_nf="1"):
        xml = self.xml
        if issuer_cnpj == COMPANY_CNPJ:
            # the company issues and the partner receives
            swap = {PARTNER_CNPJ: COMPANY_CNPJ, COMPANY_CNPJ: PARTNER_CNPJ}
            xml = re.sub(
                f"<CNPJ>({PARTNER_CNPJ}|{COMPANY_CNPJ})</CNPJ>",
                lambda m: f"<CNPJ>{swap[m.group(1)]}</CNPJ>",
                xml,
            )
        key = access_key(issuer_cnpj, number)
        xml = xml.replace(SAMPLE_KEY, key)
        xml = xml.replace("<nNF>66106</nNF>", f"<nNF>{number}</nNF>")
        xml = xml.replace("<finNFe>1</finNFe>", "<finNFe>4</finNFe>")
        xml = xml.replace("<tpNF>1</tpNF>", f"<tpNF>{tp_nf}</tpNF>")
        xml = xml.replace("<CFOP>6101</CFOP>", f"<CFOP>{cfop}</CFOP>")
        if referenced_key:
            xml = xml.replace(
                "</ide>", f"<NFref><refNFe>{referenced_key}</refNFe></NFref></ide>"
            )
        return key, xml

    def _import(self, xml, operation=None):
        wizard = self.env["l10n_br_fiscal.document.import.wizard"].create({})
        with Form(wizard) as form:
            form.file = base64.b64encode(xml.encode())
            if operation:
                form.fiscal_operation_id = self.env.ref(f"l10n_br_fiscal.{operation}")
            form.allow_product_creation = True
        action = wizard.action_import_and_open_move()
        return self.env["account.move"].browse(action["res_id"])

    def _sale_invoice(self, number):
        operation = self.env.ref("l10n_br_fiscal.fo_venda")
        invoice = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "document_type_id": self.env.ref("l10n_br_fiscal.document_55").id,
                "fiscal_operation_id": operation.id,
                "invoice_line_ids": [
                    Command.create(
                        {
                            "product_id": self.env.ref("product.product_product_6").id,
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "fiscal_operation_id": operation.id,
                        }
                    )
                ],
            }
        )
        invoice.fiscal_document_id.document_key = access_key(COMPANY_CNPJ, number)
        invoice.action_post()
        return invoice

    def _assert_credit_note(self, move, move_type):
        self.assertEqual(move.move_type, move_type)
        self.assertEqual(
            move.journal_id.type, "sale" if move_type == "out_refund" else "purchase"
        )
        self.assertEqual(move.document_type_id.code, "55")
        term = move.line_ids.filtered(lambda ln: ln.display_type == "payment_term")
        # the customer is owed less, or the company owes the supplier less. The
        # amount of the entry follows the computed taxes, not the ones of the
        # XML (OCA/l10n-brazil#6056), so only its side is checked here
        field = "credit" if move_type == "out_refund" else "debit"
        self.assertTrue(sum(term.mapped(field)))

    def test_customer_return_of_a_known_sale(self):
        invoice = self._sale_invoice(10)
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 901, invoice.fiscal_document_id.document_key, "6202"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "out_refund")
        self.assertEqual(move.reversed_entry_id, invoice)
        self.assertEqual(
            move.fiscal_operation_id,
            invoice.fiscal_operation_id.return_fiscal_operation_id,
        )
        self.assertEqual(
            move.fiscal_document_id.document_related_ids.document_key,
            invoice.fiscal_document_id.document_key,
        )
        move.action_post()
        self.assertEqual(move.state, "posted")
        # the same XML does not credit the customer twice
        with self.assertRaises(UserError):
            self._import(xml)

    def test_customer_return_of_an_unknown_sale(self):
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 902, access_key(COMPANY_CNPJ, 999), "6202"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "out_refund")
        self.assertFalse(move.reversed_entry_id)
        self.assertEqual(move.fiscal_operation_id.fiscal_type, "sale_refund")

    def test_own_return_of_a_purchase(self):
        bill = self._import(self.xml, "fo_compras")
        self.assertEqual(bill.move_type, "in_invoice")
        bill.action_post()
        _key, xml = self._return_xml(
            COMPANY_CNPJ, 903, bill.fiscal_document_id.document_key, "6202"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "in_refund")
        self.assertEqual(move.reversed_entry_id, bill)

    def test_supplier_entry_is_a_purchase_return(self):
        """The supplier registers the entry of the goods it got back (tpNF 0,
        CFOP 2202, referencing its own sale): a credit of the supplier, never a
        credit note to a customer."""
        bill = self._import(self.xml, "fo_compras")
        bill.action_post()
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 904, bill.fiscal_document_id.document_key, "2202", "0"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "in_refund")
        self.assertEqual(move.reversed_entry_id, bill)
        self.assertEqual(move.fiscal_operation_id.fiscal_type, "purchase_refund")

    def test_supplier_entry_of_an_unknown_purchase(self):
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 905, access_key(PARTNER_CNPJ, 999), "1202", "0"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "in_refund")
        self.assertFalse(move.reversed_entry_id)
        self.assertEqual(move.fiscal_operation_id.fiscal_type, "purchase_refund")

    def test_customer_return_of_use_and_consumption_goods(self):
        """CFOP 6556 of the customer says why it bought the goods: it is still a
        return of our sale, not a purchase of the company."""
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 906, access_key(COMPANY_CNPJ, 999), "6556"
        )
        move = self._import(xml)
        self._assert_credit_note(move, "out_refund")
        self.assertEqual(move.fiscal_operation_id.fiscal_type, "sale_refund")

    def test_supplier_entry_with_returned_tax_group(self):
        """The group impostoDevol without IPI to give back does not break the
        import."""
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 908, access_key(PARTNER_CNPJ, 999), "2202", "0"
        )
        xml = xml.replace(
            "</imposto>",
            "</imposto><impostoDevol><pDevol>100.00</pDevol>"
            "<IPI><vIPIDevol>0.00</vIPIDevol></IPI></impostoDevol>",
        )
        move = self._import(xml)
        self._assert_credit_note(move, "in_refund")

    def test_return_without_value(self):
        _key, xml = self._return_xml(
            PARTNER_CNPJ, 907, access_key(COMPANY_CNPJ, 999), "6556"
        )
        xml = re.sub(r"<(v[A-Za-z]+)>[0-9.]+</", r"<\1>0.00</", xml)
        move = self._import(xml)
        self.assertEqual(move.move_type, "out_refund")
        self.assertEqual(move.amount_total, 0.0)

    def test_purchase_is_still_a_vendor_bill(self):
        move = self._import(self.xml, "fo_compras")
        self.assertEqual(move.move_type, "in_invoice")
        self.assertFalse(move.reversed_entry_id)
