# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_payment_preview_in_form import TestPaymentPreviewInForm


@tagged("post_install", "-at_install")
class TestInvoicePayments(TestPaymentPreviewInForm):
    """The payments an invoice declares in the NF-e: the card data, the
    description of the other means and more than one means of payment."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.acquirer = cls.env["res.partner"].create(
            {"name": "Acquirer", "is_company": True, "vat": "01.027.058/0001-91"}
        )
        cls.card_mode = cls.payment_mode.copy(
            {
                "name": "Card",
                "fiscal_payment_mode": "03",
                "fiscal_card_integration": "2",
                "fiscal_card_acquirer_id": cls.acquirer.id,
                "fiscal_card_brand": "01",
            }
        )

    def _posted(self, **values):
        move = self._draft()
        move.write(values)
        move.action_post()
        return move

    def test_card_data_comes_from_the_payment_mode(self):
        move = self._posted(payment_mode_id=self.card_mode.id)
        card = move.nfe40_detPag.nfe40_card
        self.assertEqual(
            (card.nfe40_tpIntegra, card.nfe40_CNPJ, card.nfe40_tBand),
            ("2", "01027058000191", "01"),
        )
        self.assertFalse(card.nfe40_cAut)

    def test_a_mode_without_card_data_declares_no_card(self):
        move = self._posted(payment_mode_id=self.payment_mode.id)
        self.assertFalse(move.nfe40_detPag.nfe40_card)

    def test_description_comes_from_the_payment_mode(self):
        self.payment_mode.write(
            {"fiscal_payment_mode": "99", "fiscal_payment_description": "Barter"}
        )
        move = self._posted(payment_mode_id=self.payment_mode.id)
        self.assertEqual(move.nfe40_detPag.nfe40_xPag, "Barter")

    def _split(self, total, amount):
        return [
            Command.create(
                {
                    "payment_mode_id": self.card_mode.id,
                    "amount": amount,
                    "card_authorization": "A1B2C3",
                }
            ),
            Command.create(
                {"payment_mode_id": self.payment_mode.id, "amount": total - amount}
            ),
        ]

    def test_split_payment(self):
        move = self._draft()
        total = move.amount_financial_total
        move.fiscal_payment_ids = self._split(total, 100.0)
        move.action_post()
        payments = move.nfe40_detPag
        self.assertEqual(payments.mapped("nfe40_tPag"), ["03", "15"])
        self.assertAlmostEqual(sum(payments.mapped("nfe40_vPag")), total)
        self.assertEqual(payments[0].nfe40_card.nfe40_cAut, "A1B2C3")
        self.assertFalse(payments[1].nfe40_card)

    def test_split_payment_must_add_up_to_the_total(self):
        move = self._draft()
        move.fiscal_payment_ids = self._split(move.amount_financial_total - 1, 100.0)
        with self.assertRaisesRegex(UserError, "add up"):
            move.action_post()

    def test_integrated_card_needs_the_authorization(self):
        """tpIntegra 1 asks for the acquirer and the authorization."""
        self.card_mode.fiscal_card_integration = "1"
        move = self._draft()
        move.payment_mode_id = self.card_mode
        with self.assertRaisesRegex(UserError, "authorization"):
            move.action_post()

    def test_card_group_is_exported(self):
        move = self._posted(payment_mode_id=self.card_mode.id)
        xml = move.fiscal_document_id.serialize()[0].to_xml()
        card = etree.fromstring(xml.encode()).find(".//{*}detPag/{*}card")
        self.assertEqual(
            [(etree.QName(tag).localname, tag.text) for tag in card],
            [("tpIntegra", "2"), ("CNPJ", "01027058000191"), ("tBand", "01")],
        )
